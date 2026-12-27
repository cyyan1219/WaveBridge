# -*- coding: utf-8 -*-
"""v0.36 benchmark worker: run ONE store-level scenario against ONE tree (v0.35 or v0.36).

Invoked by tests/bench_v36_compare.py as:
    python tests/_bench_v36_worker.py --tree <tree-root> --scenario <name> [--json out.json]

The worker imports wavebridge from <tree-root>/src, uses a fresh temp cache dir
and the 14.65 GB e203_coremark.vcd, and prints a JSON line.

Scenarios
  cold6      — 6 uncached signals in ONE visible-set request (what the UI sends):
               v0.35 = handler loop `for id: store.slice(...)`  → N full scans
               v0.36 = `store.slice_many(ids, ...)`             → ONE full scan
  restart6   — same 6 signals after a simulated restart (new store instance,
               same cache dir, empty memory LRU): expect zero VCD scans.
  single     — one uncached signal (cold) via slice() (both versions; baseline).
  corrupt    — corrupt one cached record (flip a byte) → reload: does the store
               detect it (v0.36 CRC) or silently serve wrong data (v0.35)?
  srccheck   — source mtime_ns +1 s (same-second edit, size unchanged): is the
               cache treated as stale (v0.36 manifest fingerprint) or reused?
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import tempfile
import time

VCD = r"D:\dsh\riscv\runs\coremark_full\e203_coremark.vcd"
SIX = ["v29", "v410", "v31", "v4237", "v4244", "v4249"]


def rss_mb():
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 1048576.0, 1)
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--keep-cache", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--end", type=int, default=10 ** 15)
    ap.add_argument("--budget", type=int, default=4000)
    args = ap.parse_args()

    tree = os.path.abspath(args.tree)
    sys.path.insert(0, os.path.join(tree, "src"))
    os.environ["WAVEBRIDGE_ONBOARDING"] = "0"
    cache = args.keep_cache or tempfile.mkdtemp(prefix="wb_v36_bench_")
    os.environ["WAVEBRIDGE_WAVE_STORE_DIR"] = cache
    os.environ["WAVEBRIDGE_LAZY_VCD_MIN"] = "1"

    import wavebridge
    from wavebridge import lazystore

    version = getattr(wavebridge, "__version__", "?")
    out = {"scenario": args.scenario, "tree_version": version, "tree": tree,
           "cache_dir": cache if args.keep_cache else "(temp)"}

    # count VCD scans (_scan_ids calls) regardless of version
    scan_calls = {"n": 0, "ids": []}
    orig_scan_ids = lazystore.LazyVcdStore._scan_ids

    def counting_scan_ids(self, vcd_ids):
        scan_calls["n"] += 1
        scan_calls["ids"].append(list(vcd_ids))
        return orig_scan_ids(self, vcd_ids)

    lazystore.LazyVcdStore._scan_ids = counting_scan_ids

    t0 = time.time()
    st = lazystore.LazyVcdStore(VCD, sidecar_path=os.path.join(cache, "e203_coremark.wbw"))
    out["open_s"] = round(time.time() - t0, 2)

    def old_path(ids):
        """v0.35 /api/wave/changes handler: one slice() per id (N scans for N misses)."""
        res = {}
        for i in ids:
            ev, raw, dec = st.slice(i, args.start, args.end, max_points=args.budget)
            res[i] = (ev, raw, dec)
        return res

    def new_path(ids):
        """v0.36 handler: slice_many = ensure_many (ONE scan) + slice."""
        if hasattr(st, "slice_many"):
            return st.slice_many(ids, args.start, args.end, max_points=args.budget)
        return old_path(ids)

    def cache_file_bytes():
        # v0.35: <cache>/<name>.wbw.lazy/{ts.bin,sig-*.bin}
        # v0.36: <cache>/<name>.wbw.lazy/gen-<fp>/{manifest.json,ts.bin,sig-*.bin}
        total = 0
        for root_dir, _dirs, files in os.walk(cache):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root_dir, fn))
                except OSError:
                    pass
        return total

    if args.scenario == "cold6":
        t0 = time.time()
        res = new_path(SIX)
        out["total_s"] = round(time.time() - t0, 2)
        out["scans"] = scan_calls["n"]
        out["scan_ids"] = [len(x) for x in scan_calls["ids"]]
        out["events"] = {k: len(v[0]) for k, v in res.items()}
        out["rss_mb"] = rss_mb()
        out["cache_mb"] = round(cache_file_bytes() / 1048576.0, 1)
        out["stats"] = {k: st.stats.get(k) for k in ("extracts", "disk_hits", "batch_scans", "batch_ids", "disk_corrupt") if k in st.stats}
        out["_cache_for_restart"] = cache
    elif args.scenario == "restart6":
        # Populate the cache in BOTH trees via extract_many (one batch scan in
        # v0.35 and v0.36 alike — populating is not what restart6 measures).
        # Then simulate a restart: close, drop in-memory LRU, reopen, slice 6.
        st.extract_many(SIX)
        st.close()
        lazystore.reset_lazy_cache()
        scan_calls["n"] = 0
        lazystore.LazyVcdStore._scan_ids = counting_scan_ids
        t1 = time.time()
        st2 = lazystore.LazyVcdStore(VCD, sidecar_path=os.path.join(cache, "e203_coremark.wbw"))
        out["reopen_s"] = round(time.time() - t1, 2)
        t0 = time.time()
        if hasattr(st2, "slice_many"):
            res = st2.slice_many(SIX, args.start, args.end, max_points=args.budget)
        else:
            res = old_path(SIX)
        out["total_s"] = round(time.time() - t0, 2)
        out["scans"] = scan_calls["n"]
        out["events"] = {k: len(v[0]) for k, v in res.items()}
        out["rss_mb"] = rss_mb()
        out["stats"] = {k: st2.stats.get(k) for k in ("extracts", "disk_hits", "batch_scans", "batch_ids", "disk_corrupt") if k in st2.stats}
        st2.close()
    elif args.scenario == "single":
        t0 = time.time()
        res = old_path(["v410"])
        out["total_s"] = round(time.time() - t0, 2)
        out["scans"] = scan_calls["n"]
        out["events"] = {k: len(v[0]) for k, v in res.items()}
        out["rss_mb"] = rss_mb()
        out["cache_mb"] = round(cache_file_bytes() / 1048576.0, 1)
        st.close()
    elif args.scenario == "corrupt":
        rec = st._load_series("v410")
        good = list(rec[0])
        good_vals = [rec[1][i] for i in range(len(good))]
        st.close()
        # v0.36: <cache>/<name>.wbw.lazy/gen-<fp>/sig-*.bin ; v0.35: .../<name>.wbw.lazy/sig-*.bin
        files = glob.glob(os.path.join(cache, "**", "sig-*.bin"), recursive=True)
        out["cache_files"] = len(files)
        p = ""
        want = "sig-" + __import__("hashlib").sha1(b"v410").hexdigest()[:20] + ".bin"
        for f in files:
            if os.path.basename(f) == want:
                p = f
                break
        if not p:
            # fall back: the largest sig file (v410 has 315k changes)
            p = max(files, key=os.path.getsize) if files else ""
        if not p:
            out["error"] = "no sig files found"
            raise SystemExit(3)
        raw = bytearray(open(p, "rb").read())
        # Flip a byte inside the TICKS region (right after the record header):
        # v0.35 (no CRC) then silently serves wrong timestamps; v0.36 detects the
        # CRC mismatch and rebuilds the record from the VCD.
        flip_at = min(len(raw) - 1, 23 + 100)
        raw[flip_at] ^= 0xFF
        open(p, "wb").write(bytes(raw))
        out["corrupted_file"] = os.path.basename(p)
        out["flip_offset"] = flip_at
        t0 = time.time()
        st2 = lazystore.LazyVcdStore(VCD, sidecar_path=os.path.join(cache, "e203_coremark.wbw"))
        out["reopen_s"] = round(time.time() - t0, 2)
        t0 = time.time()
        try:
            rec2 = st2._load_series("v410")
            tick2 = list(rec2[0])
            vals2 = [rec2[1][i] for i in range(len(tick2))]
        except Exception as exc:  # noqa: BLE001
            tick2 = None
            vals2 = None
            out["exc"] = "%s: %s" % (type(exc).__name__, exc)
        out["total_s"] = round(time.time() - t0, 2)
        out["scans"] = scan_calls["n"]
        out["ticks_equal"] = (tick2 == good) if tick2 is not None else False
        out["values_equal"] = (vals2 == good_vals) if vals2 is not None else False
        out["good_ticks"] = len(good)
        out["got_ticks"] = len(tick2) if tick2 is not None else None
        out["disk_corrupt"] = st2.stats.get("disk_corrupt")
        out["detected"] = bool(out["disk_corrupt"]) if out["disk_corrupt"] is not None else None
        out["stats"] = {k: st2.stats.get(k) for k in ("extracts", "disk_hits", "disk_corrupt", "batch_scans") if k in st2.stats}
        st2.close()
    elif args.scenario == "srccheck":
        st.slice("v29", args.start, args.end, max_points=args.budget)
        st.close()
        # simulate a same-size, same-int-mtime edit: bump mtime by +2 s (seconds change)
        # OR by +1s while int(st_mtime) unchanged? Keep it simple: +2 s.
        stt = os.stat(VCD)
        out["orig_mtime"] = stt.st_mtime_ns
        # NOTE: never touch the real 14 GB file; we only modify its mtime and restore it.
        try:
            os.utime(VCD, ns=(stt.st_atime_ns, stt.st_mtime_ns + 2_000_000_000))
            t0 = time.time()
            st2 = lazystore.LazyVcdStore(VCD, sidecar_path=os.path.join(cache, "e203_coremark.wbw"))
            out["reopen_s"] = round(time.time() - t0, 2)
            out["scans"] = scan_calls["n"]
            out["cache_status"] = getattr(st2, "cache_status", None)
            out["has_cached_v29"] = st2.has_cached("v29")
            st2.close()
        finally:
            os.utime(VCD, ns=(stt.st_atime_ns, stt.st_mtime_ns))
        out["restored_mtime"] = os.stat(VCD).st_mtime_ns
    elif args.scenario == "tree":
        pass
    else:
        raise SystemExit("unknown scenario " + args.scenario)

    # best-effort cleanup (keep cache when asked)
    if not args.keep_cache:
        try:
            shutil.rmtree(cache, ignore_errors=True)
        except Exception:
            pass
    text = json.dumps(out, ensure_ascii=False)
    print(text, flush=True)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            fh.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
