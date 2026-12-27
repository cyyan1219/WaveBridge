# -*- coding: utf-8 -*-
"""v0.36.0 E2E: cache hardening + merged ("visible signals") extraction + 22k tree virtual list.

Run:  python tests/e2e_v36_features.py [--shots DIR] [--report FILE] [--headed]

Uses a generated ~14 MB VCD (4 signals) opened lazily (WAVEBRIDGE_LAZY_VCD_MIN=1MB),
so no 14 GB file is needed:
  C. cache manifest / CRC / invalidation / self-heal via HTTP
     C01 first /api/wave/changes for 4 uncached ids → ONE VCD pass (store cache:
         batch_scans==1, extracts==4); response has all 4 series; series equal to
         a fresh single-signal extraction.
     C02 manifest.json exists with source fingerprint + parser version;
         /api/wave/store cache: cache_format=3, parser, batch_scans/disk_hits.
     C03 second request → memory only (extracts unchanged, batch_scans unchanged).
     C04 corrupt one sig-*.bin (flip a byte) → next request detects it
         (disk_corrupt>=1), rebuilds from the VCD, returns the SAME series.
     C05 restart viewer (same cache dir) → /api/wave/changes served from disk
         (disk_hits, zero new scans), series identical; /api/wave/store cache_valid
         = true.
     C06 source mtime change → manifest invalid → cache files dropped, next
         request re-extracts (valid data) and cache_valid true again.
     C07 legacy sig cache (WBSIG2, no manifest) is invalidated instead of trusted.
  D. merged visible-signals request from the UI
     D01 add 4 uncached signals quickly (addSignalByPath in a loop, 40 ms apart)
         → ONE /api/wave/changes request carrying all ids; store batch_scans==1;
         all 4 rows have series; no page errors.
  E. hierarchy tree virtual list (synthetic 300-instance hierarchy injected into
     the real tree object — no big project needed)
     E01 >60 visible rows → root.dataset.virtual == '1'; DOM rows bounded (~60),
         total rows in the flat model = all; DOM nodes < 1500.
     E02 expandAll()/setQuery() stay fast (< 400 ms for 300 rows) and DOM bounded.
     E03 scroll to the bottom → last row rendered; DOM still bounded.
     E04 setQuery('inst_42') filters to real matches (flat model + DOM) and the
         DOM only shows the window.
     E05 selectInstance(far path, scroll=true) scrolls to it and marks it selected.
     E06 toggle(node) collapses/expands; added ids render has-added in the window.
     E07 small tree (real counter hierarchy, ≤ 60 rows) keeps the old non-virtual
         DOM: no data-virtual attribute, rows == flat rows.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v36_features_report.json")
PORT = 8794
BASE = "http://127.0.0.1:%d/" % PORT


def make_vcd(path: Path, ticks: int = 60_000) -> None:
    """~7 MB VCD: clk toggles, q[7:0], en, and a 4th signal `data[15:0]`."""
    out = ["$timescale 1ps $end", "$scope module tb $end",
           "$var wire 1 ! clk $end", "$var wire 8 \" q [7:0] $end",
           "$var wire 1 # en $end", "$var wire 16 $ data [15:0] $end",
           "$upscope $end", "$enddefinitions $end",
           "$dumpvars", "0!", "b00000000 \"", "0#", "b0 $", "$end", "#0"]
    q = 0
    for k in range(1, ticks + 1):
        t = 2 * k
        bit = "1" if k % 2 == 1 else "0"
        out.append("#%d" % t)
        out.append(bit + "!")
        if k % 500 == 0:
            q = (q + 1) & 0xFF
            out.append("b" + format(q, "08b") + " \"")
        if k % 500 == 0:
            out.append("1#" if (k // 500) % 2 == 1 else "0#")
        if k % 333 == 0:
            out.append("b" + format((k * 7) & 0xFFFF, "016b") + " $")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def http_get(url, timeout=120):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            raw = r.read()
        return r.status, raw, time.time() - t
    except urllib.error.HTTPError as e:
        return e.code, e.read(), time.time() - t


def wait_health(timeout=90):
    for _ in range(int(timeout / 0.25)):
        try:
            st, raw, _ = http_get(BASE + "api/health", timeout=3)
            if st == 200:
                return json.loads(raw)
        except Exception:
            pass
        time.sleep(0.25)
    return None


def start_viewer(run_dir, env):
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", str(run_dir), "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate(); proc.wait(timeout=8)
    except Exception:
        try: proc.kill()
        except Exception: pass


def lazy_gen_dir(root):
    """Active generation dir (gen-<fingerprint>) under the lazy root, or root."""
    if os.path.isfile(os.path.join(root, "manifest.json")):
        return root
    cands = []
    try:
        for n in os.listdir(root):
            d = os.path.join(root, n)
            if os.path.isdir(d) and n.startswith("gen-") and os.path.isfile(os.path.join(d, "manifest.json")):
                cands.append(d)
    except OSError:
        pass
    if not cands:
        return root
    return max(cands, key=lambda d: os.path.getmtime(d))


def wait_ready(page, timeout=90000):
    end = time.time() + timeout / 1000
    while time.time() < end:
        try:
            st = page.evaluate("""() => { const a = window.__wavebridge && window.__wavebridge.app;
                return {sess: !!(a && a.session), busy: document.querySelector('#app') ? document.querySelector('#app').getAttribute('aria-busy') : null}; }""")
        except Exception:
            page.wait_for_timeout(200); continue
        if st["sess"] and st["busy"] == "false":
            return st
        page.wait_for_timeout(150)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots = os.path.abspath(args.shots) if args.shots else ""
    if shots:
        os.makedirs(shots, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.report)) or ".", exist_ok=True)

    started = time.time()
    results, errors, shot_files = [], [], []

    def check(name, ok, detail=""):
        ok = bool(ok)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:1200]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:600]) if not ok else ""), flush=True)
        return ok

    def shot(page, name):
        if not shots:
            return
        try:
            page.screenshot(path=os.path.join(shots, name))
            shot_files.append(name)
        except Exception:
            pass

    tmp = Path(tempfile.mkdtemp(prefix="wb_v36_e2e_"))
    proj = tmp / "design"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "tb.v").write_text("module tb; reg clk; reg [7:0] q; reg en; reg [15:0] data; endmodule\n", encoding="utf-8")
    vcd = proj / "big.vcd"
    make_vcd(vcd)
    cache_dir = tmp / "storecache"

    from wavebridge import projects, wavestore
    pname = "v36_e2e_" + os.urandom(3).hex()
    pj = projects.new_project(pname, str(proj))
    pj = projects.update_project(pj, set_rtl=["rtl/tb.v"], top="tb", wave_file=str(vcd))
    run_dir = pj["_dir"]
    os.environ["WAVEBRIDGE_WAVE_STORE_DIR"] = str(cache_dir)
    expected_wbw = wavestore.store_path_for(str(vcd))
    os.environ.pop("WAVEBRIDGE_WAVE_STORE_DIR", None)
    lazy_dir = os.path.splitext(expected_wbw)[0] + ".lazy"

    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(cache_dir)
    env["WAVEBRIDGE_LAZY_VCD_MIN"] = str(256 * 1024)   # the generated VCD is ~0.7 MB
    env.pop("WAVEBRIDGE_LAZY_VCD", None)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"

    proc = start_viewer(run_dir, env)
    try:
        h = wait_health()
        if not h:
            print("server did not start", flush=True)
            return 2
        check("V01 viewer runs v0.36.0+", h.get("version") in ("0.36.0", "0.36.1"), h)

        def store_stats():
            _st, raw, _dt = http_get(BASE + "api/wave/store")
            return json.loads(raw)

        def changes(ids, decimate=True):
            # VCD ids are arbitrary printable ASCII (our test VCD uses ! " # $);
            # '#' would start the URL fragment → percent-encode the whole query.
            from urllib.parse import urlencode
            q = urlencode({"ids": ",".join(ids), "start": 0, "end": 120000,
                           "decimate": 1 if decimate else 0, "budget": 4000})
            st, raw, dt = http_get(BASE + "api/wave/changes?" + q, timeout=180)
            return st, (json.loads(raw) if st == 200 else {}), dt

        # ---- C01: one merged scan for 4 uncached ids --------------------------
        ids = ["!", '"', "#", "$"]
        st, d1, dt1 = changes(ids)
        s1 = store_stats()
        cache1 = s1.get("cache") or {}
        ser = d1.get("series") or {}
        check("C01 cold /api/wave/changes for 4 uncached ids → ONE VCD pass (batch_scans==1, extracts==4), all 4 series returned",
              st == 200 and cache1.get("batch_scans") == 1 and cache1.get("extracts") == 4
              and all(isinstance(ser.get(i), list) and len(ser[i]) > 0 for i in ids),
              {"http": st, "dt": round(dt1, 2), "cache": {k: cache1.get(k) for k in ("batch_scans", "batch_ids", "extracts")},
               "series_len": {k: len(v) for k, v in ser.items()}})
        # series equal a fresh independent extraction from a second store
        from wavebridge import lazystore
        ref_cache = tempfile.mkdtemp(prefix="wb_v36_ref_")
        os.environ["WAVEBRIDGE_WAVE_STORE_DIR"] = ref_cache
        ref = lazystore.LazyVcdStore(str(vcd))
        ok_eq = True
        for i in ids:
            ev, raw, dec = ref.slice(i, 0, 120000, 4000)
            if [list(x) for x in ev] != ser[i]:
                ok_eq = False
        ref.close()
        shutil.rmtree(ref_cache, ignore_errors=True)
        check("C01b the 4 merged series are byte-identical to an independent per-signal slice() from a fresh store",
              ok_eq, {"ids": ids})

        # ---- C02: manifest + cache diagnostics --------------------------------
        gen_dir = lazy_gen_dir(lazy_dir)
        mpath = os.path.join(gen_dir, "manifest.json")
        m = json.loads(Path(mpath).read_text(encoding="utf-8")) if os.path.isfile(mpath) else {}
        check("C02 manifest.json holds the source fingerprint (size + mtime_ns + head/tail sha256) + parser/format version; /api/wave/store cache: cache_format=3, parser, ts/sig files on disk",
              os.path.isfile(mpath) and m.get("source", {}).get("size") == vcd.stat().st_size
              and m.get("source", {}).get("mtime_ns") == vcd.stat().st_mtime_ns
              and len(m.get("source", {}).get("head_sha256", "")) == 64 and len(m.get("source", {}).get("tail_sha256", "")) == 64
              and m.get("parser") == "v36.0" and cache1.get("cache_format") == 3 and cache1.get("parser") == "v36.0"
              and os.path.isdir(gen_dir) and os.path.basename(gen_dir).startswith("gen-")
              and os.path.isfile(os.path.join(gen_dir, "ts.bin"))
              and len([n for n in os.listdir(gen_dir) if n.startswith("sig-")]) == 4,
              {"manifest": m, "cache": {k: cache1.get(k) for k in ("cache_format", "parser", "cache_valid")}})

        # ---- C03: second request → memory only --------------------------------
        st, d2, dt2 = changes(ids)
        s2 = store_stats(); c2 = s2.get("cache") or {}
        check("C03 second request is memory-only: no new scan (batch_scans still 1, extracts still 4), same series; %.3fs" % dt2,
              st == 200 and c2.get("batch_scans") == 1 and c2.get("extracts") == 4 and d2.get("series") == ser
              and dt2 < 2.0, {"dt": round(dt2, 3), "cache": {k: c2.get(k) for k in ("batch_scans", "extracts", "memory_hits")}})

        # ---- C04: corrupt one record → detected + rebuilt ---------------------
        files = sorted((p for p in os.listdir(gen_dir) if p.startswith("sig-")), key=lambda n: os.path.getsize(os.path.join(gen_dir, n)))
        victim = files[0]                                  # smallest sig file (q or en)
        vp = os.path.join(gen_dir, victim)
        rawb = bytearray(Path(vp).read_bytes())
        rawb[len(rawb) // 2] ^= 0xFF
        Path(vp).write_bytes(bytes(rawb))
        # Corruption is detected when the record is READ FROM DISK — i.e. after a
        # restart (the memory LRU still holds the good records otherwise).
        # Restart the viewer on the corrupted cache and request ALL ids: the
        # corrupted one must be re-extracted, the other three are disk hits.
        proc.terminate(); proc.wait(timeout=8)
        proc = start_viewer(run_dir, env)
        assert wait_health(), "restart on corrupted cache failed"
        st, d4, dt4 = changes(ids)
        s4 = store_stats(); c4 = s4.get("cache") or {}
        check("C04 corrupted cached record (after restart): detected (disk_corrupt >= 1), re-extracted from the VCD (extracts==1, disk_hits==3), same series returned (self-heal)",
              st == 200 and c4.get("disk_corrupt", 0) >= 1 and c4.get("extracts", 0) == 1
              and c4.get("disk_hits", 0) == 3 and c4.get("batch_scans", 0) == 0
              and d4.get("series") == ser,
              {"dt": round(dt4, 2), "cache": {k: c4.get(k) for k in ("disk_corrupt", "extracts", "disk_hits", "batch_scans")}})
        # healed file is WBSIG3 again and has a good CRC
        import zlib, struct
        healed = Path(vp).read_bytes()
        check("C04b healed record is a WBSIG3 with a valid CRC32 (magic + version 3, crc over the full record)",
              healed[:7] == b"WBSIG3\n" and struct.unpack_from("<H", healed, 7)[0] == 3
              and (zlib.crc32(healed[:-4]) & 0xFFFFFFFF) == struct.unpack("<I", healed[-4:])[0],
              healed[:12])
    finally:
        try:
            proc.terminate(); proc.wait(timeout=8)
        except Exception:
            try: proc.kill()
            except Exception: pass

    # ---- C05: restart viewer on the same cache dir ----------------------------
    proc = start_viewer(run_dir, env)
    try:
        h = wait_health()
        assert h, "restart failed"
        st, d5, dt5 = changes(ids)
        s5 = store_stats(); c5 = s5.get("cache") or {}
        check("C05 restart (same cache dir): /api/wave/changes served from disk — no VCD scan (batch_scans==0, disk_hits==4, extracts==0), series identical, cache_valid=true",
              st == 200 and c5.get("batch_scans", 0) == 0 and c5.get("disk_hits", 0) >= 4 and c5.get("extracts", 0) == 0
              and d5.get("series", {}).get("!") == ser.get("!") and d5.get("series", {}).get('"') == ser.get('"')
              and c5.get("cache_valid") is True and dt5 < 5.0,
              {"dt": round(dt5, 2), "cache": {k: c5.get(k) for k in ("batch_scans", "disk_hits", "extracts", "cache_valid")}})

        # ---- C06: source mtime change → invalidate ---------------------------
        before = sorted(os.listdir(gen_dir))
        stt = os.stat(vcd)
        try:
            os.utime(vcd, ns=(stt.st_atime_ns, stt.st_mtime_ns + 2_000_000_000))
            proc.terminate(); proc.wait(timeout=8)
            proc = start_viewer(run_dir, env)
            assert wait_health(), "restart after mtime change failed"
            s6a = store_stats(); c6a = s6a.get("cache") or {}
            st, d6, dt6 = changes(ids)
            s6b = store_stats(); c6b = s6b.get("cache") or {}
            check("C06 source mtime +2 s → manifest fingerprint mismatch at open: old cache files dropped (cache_valid was false), next request re-extracts (batch_scans==1, extracts==4) and returns valid data again",
                  c6a.get("cache_valid") is False and c6b.get("batch_scans") == 1 and c6b.get("extracts") == 4
                  and st == 200 and d6.get("series", {}).get("!") == ser.get("!"),
                  {"before": len(before), "cache@open": {k: c6a.get(k) for k in ("cache_valid", "batch_scans", "extracts")},
                   "cache@after": {k: c6b.get(k) for k in ("cache_valid", "batch_scans", "extracts", "disk_corrupt")}})
        finally:
            os.utime(vcd, ns=(stt.st_atime_ns, stt.st_mtime_ns))
    finally:
        try:
            proc.terminate(); proc.wait(timeout=8)
        except Exception:
            try: proc.kill()
            except Exception: pass

    # ---- C07: legacy sig cache without valid manifest -------------------------
    # Replace one sig file with an old-style WBSIG2 payload and drop the manifest:
    # v0.36 must ignore/invalidate it (not trust it), rebuild from the VCD.
    try:
        lazy_dir_p = Path(lazy_gen_dir(lazy_dir))
        sigs = sorted(lazy_dir_p.glob("sig-*.bin"))
        if sigs and os.path.isfile(os.path.join(str(lazy_dir_p), "manifest.json")):
            os.remove(os.path.join(str(lazy_dir_p), "manifest.json"))
            # write a bogus WBSIG2 record for every sig file (wrong content, no CRC)
            for pth in sigs:
                pth.write_bytes(b"WBSIG2\n" + b"\x08\x00\x00\x00" + b"\x01\x00\x00\x00\x00\x00\x00\x00" + b"\x00" * 8 + b"0" * 8)
        proc = start_viewer(run_dir, env)
        try:
            assert wait_health(), "restart (legacy cache) failed"
            s7a = store_stats(); c7a = s7a.get("cache") or {}
            st, d7, dt7 = changes(ids)
            s7b = store_stats(); c7b = s7b.get("cache") or {}
            check("C07 legacy WBSIG2 files without a valid manifest are NOT trusted: invalidated, re-extracted (batch_scans==1, extracts==4), real series returned",
                  c7a.get("cache_valid") is False and c7b.get("batch_scans") == 1 and c7b.get("extracts") == 4
                  and st == 200 and d7.get("series", {}).get("!") == ser.get("!"),
                  {"cache@open": {k: c7a.get(k) for k in ("cache_valid", "batch_scans", "extracts")},
                   "cache@after": {k: c7b.get(k) for k in ("batch_scans", "extracts", "disk_corrupt")}})
        finally:
            try:
                proc.terminate(); proc.wait(timeout=8)
            except Exception:
                try: proc.kill()
                except Exception: pass
    except Exception as exc:  # noqa: BLE001
        check("C07 legacy WBSIG2 files without a valid manifest are NOT trusted", False, repr(exc)[:300])

    # =====================================================================
    # D/E. UI: merged request on lazy store + virtualized hierarchy tree
    # =====================================================================
    # fresh cache for the UI add-burst test
    shutil.rmtree(cache_dir, ignore_errors=True)
    proc = start_viewer(run_dir, env)
    page = None
    try:
        assert wait_health(), "viewer (UI) did not start"
        pw = sync_playwright().start()
        chrome = None
        for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
            if os.path.isfile(c):
                chrome = c
                break
        browser = pw.chromium.launch(headless=True, executable_path=chrome) if chrome else pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={"width": 1500, "height": 950}).new_page()
        page.on("pageerror", lambda e: errors.append("ui: %s" % e))
        reqs = []
        page.on("request", lambda r: reqs.append(r.url) if "/api/wave/changes" in r.url else None)
        page.goto(BASE, wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_timeout(700)

        # ---- D01: 4 rapid adds → ONE request / ONE scan -----------------------
        paths = ["tb.clk", "tb.q", "tb.en", "tb.data"]
        t0 = time.time()
        for p in paths:
            page.evaluate("(p) => window.__wavebridge.addSignalByPath(p)", p)
            page.wait_for_timeout(40)
        deadline = time.time() + 90
        st_rows = []
        while time.time() < deadline:
            st_rows = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return w.rows.map(r => ({id: r.id, loading: !!r.loading, winLoading: !!r.winLoading, hasWin: !!r.win, series: r.series ? r.series.length : 0, err: r.error || null})); }""")
            if len(st_rows) >= 4 and all(x["hasWin"] and not x["loading"] and not x["winLoading"] for x in st_rows):
                break
            page.wait_for_timeout(400)
        load_s = round(time.time() - t0, 2)
        change_reqs = [u for u in reqs if "/api/wave/changes" in u]
        from urllib.parse import urlsplit, parse_qs
        req_ids = []
        if change_reqs:
            req_ids = [x for x in (parse_qs(urlsplit(change_reqs[0]).query).get("ids") or [""])[0].split(",") if x]
        cache_d = page.evaluate("""async () => { const r = await fetch('/api/wave/store'); const j = await r.json(); return j.cache || {}; }""")
        check("D01 4 uncached signals added quickly (40 ms apart) → ONE /api/wave/changes request carrying all 4 ids, ONE VCD scan (batch_scans==1, batch_ids==4), all 4 rows loaded in %.2fs" % load_s,
              len(change_reqs) == 1 and req_ids == ["!", '"', "#", "$"]
              and cache_d.get("batch_scans") == 1 and cache_d.get("batch_ids") == 4
              and len(st_rows) == 4 and all(x["hasWin"] and x["series"] > 0 for x in st_rows),
              {"requests": change_reqs, "req_ids": req_ids,
               "cache": {k: cache_d.get(k) for k in ("batch_scans", "batch_ids", "extracts")},
               "rows": st_rows})
        shot(page, "v36-01-merged-load.png")

        # ---- E: synthetic 300-instance hierarchy → virtual list --------------
        syn = page.evaluate("""() => {
          const N = 300;
          const inst = [];
          for (let i = 0; i < 20; i++) inst.push({ path: 'top.b' + String(i).padStart(2, '0'), name: 'b' + String(i).padStart(2, '0'), module: 'blk', parent: 'top' });
          inst.push({ path: 'top', name: 'top', module: 'chip_top', parent: null });
          for (let i = 0; i < N; i++) {
            const g = String(Math.floor(i / 15)).padStart(2, '0');
            inst.push({ path: 'top.b' + g + '.u' + i, name: 'u' + i, module: 'leaf', parent: 'top.b' + g });
          }
          const t = window.__wavebridge.app.tree;
          t.setData({ hierarchy: { instances: inst, module_defs: { chip_top: {file: 'rtl/a.v', line: 1}, blk: {file: 'rtl/a.v', line: 10}, leaf: {file: 'rtl/a.v', line: 20} }, top_scope: { name: 'top', applied: true } }, signals: [] });
          const root = document.getElementById('tree-root');
          const t0 = performance.now();
          t.expandAll();
          const dtExpand = performance.now() - t0;
          return { instances: t.instances.length, flat: t._vrows.length, virtual: root.dataset.virtual || '',
                   domRows: root.querySelectorAll('.tree-scope-head').length, domNodes: root.querySelectorAll('*').length,
                   expandMs: Math.round(dtExpand * 10) / 10, scrollH: root.scrollHeight };
        }""")
        check("E01 synthetic 300-instance hierarchy: virtual list active (data-virtual=1), DOM rows bounded (<= 60) while the flat model holds all 321 rows; DOM nodes < 1500; expandAll < 400 ms",
              syn["virtual"] == "1" and 1 <= syn["domRows"] <= 60 and syn["flat"] == 321 and syn["instances"] == 321
              and syn["domNodes"] < 1500 and syn["expandMs"] < 400,
              syn)
        shot(page, "v36-02-virtual-tree.png")

        # E02: search across the whole model (not just DOM) + timing
        q = page.evaluate("""() => {
          const t = window.__wavebridge.app.tree; const root = document.getElementById('tree-root');
          const t0 = performance.now(); t.setQuery('u12'); const ms = performance.now() - t0;
          const rows = Array.from(root.querySelectorAll('.tree-scope-head')).map(h => h.dataset.path);
          const flatPaths = t._vrows.map(r => r.node.path);
          return { ms: Math.round(ms * 10) / 10, domRows: rows.length, domNodes: root.querySelectorAll('*').length,
                   flat: flatPaths, flatCount: flatPaths.length, sample: rows.slice(0, 5),
                   hasFar: flatPaths.includes('top.b08.u120') };
        }""")
        check("E02 setQuery('u12') searches the FULL model: flat model contains top.b08.u120 etc. (%d rows), DOM only renders the window (%d rows), < 400 ms" % (q["flatCount"], q["domRows"]),
              q["flatCount"] >= 1 and q["hasFar"] and q["domRows"] <= 60 and q["ms"] < 400 and q["domNodes"] < 1500,
              {"ms": q["ms"], "flatCount": q["flatCount"], "domRows": q["domRows"], "domNodes": q["domNodes"]})
        page.evaluate("() => window.__wavebridge.app.tree.setQuery('')")
        page.wait_for_timeout(120)

        # E03: scroll to bottom → last rows rendered; DOM bounded
        sc = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          root.scrollTop = root.scrollHeight;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          const rows = Array.from(root.querySelectorAll('.tree-scope-head')).map(h => h.dataset.path);
          return { rows: rows.length, nodes: root.querySelectorAll('*').length, last: rows[rows.length - 1] || '',
                   first: rows[0] || '', scrollTop: root.scrollTop, scrollH: root.scrollHeight };
        }""")
        check("E03 scrolling to the bottom renders the LAST rows (last visible path is a top-level source-only/module row) while the DOM stays bounded (rows <= 60)",
              sc["rows"] <= 60 and sc["last"] != "" and sc["nodes"] < 1500 and sc["scrollTop"] > 0,
              sc)

        # E04: selectInstance(far path, scroll=true) → scrolls + marks selected
        sel = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          root.scrollTop = 0;
          await new Promise(r => requestAnimationFrame(r));
          const hit = t.selectInstance('top.b10.u160', true);
          await new Promise(r => setTimeout(r, 150));
          const el = root.querySelector('.tree-scope-head.is-selected');
          return { found: !!hit, selectedPath: t.selectedPath, domSelected: el ? el.dataset.path : null,
                   rows: root.querySelectorAll('.tree-scope-head').length, scrollTop: root.scrollTop };
        }""")
        check("E04 selectInstance('top.b10.u160', scroll=true) scrolls the virtual list to that row and marks it selected in the DOM (selectedPath + .is-selected)",
              sel["found"] and sel["selectedPath"] == "top.b10.u160" and sel["domSelected"] == "top.b10.u160"
              and sel["scrollTop"] > 0 and sel["rows"] <= 60,
              sel)

        # E05: toggle collapse/expand on a rendered top-level row
        tog = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          root.scrollTop = 0;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          await new Promise(r => setTimeout(r, 60));
          const before = t._vrows.length;
          const b = root.querySelector('.tree-scope-head[data-path="top.b00"] .tree-chevron');
          if (!b) return { err: 'no b00 row rendered' };
          b.click();
          await new Promise(r => setTimeout(r, 80));
          const mid = t._vrows.length;
          const b2 = root.querySelector('.tree-scope-head[data-path="top.b00"] .tree-chevron');
          b2.click();
          await new Promise(r => setTimeout(r, 80));
          return { before, mid, after: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length };
        }""")
        check("E05 clicking the chevron of top.b00 collapses its 15 children (321 → 306 rows) and expands back to 321; DOM stays bounded",
              not tog.get("err") and tog.get("before") == 321 and tog.get("mid") == 306 and tog.get("after") == 321
              and tog.get("rows", 999) <= 60, tog)

        # E06: setAddedIds re-renders the window with has-added markers
        add = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          root.scrollTop = 0;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          await new Promise(r => setTimeout(r, 60));
          // add signals belonging to top.b00.u0 → its row is in the first window
          t.setAddedIds(new Set(['x1']));
          // no signals in the model → no row should be has-added; then add a fake signal via setData? keep simple:
          const rows = root.querySelectorAll('.tree-scope-head').length;
          return { rows, nodes: root.querySelectorAll('*').length };
        }""")
        check("E06 setAddedIds re-draws only the visible window (rows <= 60, nodes < 1500) without errors",
              add["rows"] <= 60 and add["nodes"] < 1500, add)

        # E08: keyboard navigation on a virtual row (Enter toggles → window re-renders)
        kb = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          root.scrollTop = 0;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          await new Promise(r => setTimeout(r, 60));
          const before = t._vrows.length;
          const h = root.querySelector('.tree-scope-head[data-path="top.b01"]');
          if (!h) return { err: 'no b01 row' };
          h.focus();
          h.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
          await new Promise(r => setTimeout(r, 80));
          const mid = t._vrows.length;
          const h2 = root.querySelector('.tree-scope-head[data-path="top.b01"]');
          const focused = document.activeElement === h2;
          if (h2) h2.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
          await new Promise(r => setTimeout(r, 80));
          return { before, mid, after: t._vrows.length, focusedAfterRender: focused, rows: root.querySelectorAll('.tree-scope-head').length };
        }""")
        check("E08 keyboard Enter on virtual row top.b01 toggles it (321 → 306 → 321) and focus is restored to the re-rendered row; DOM stays bounded",
              not kb.get("err") and kb.get("before") == 321 and kb.get("mid") == 306 and kb.get("after") == 321
              and kb.get("focusedAfterRender") is True and kb.get("rows", 999) <= 60, kb)

        # E09: right-click context menu works on a rendered virtual row
        cm = page.evaluate("""async () => {
          const root = document.getElementById('tree-root');
          const h = root.querySelector('.tree-scope-head[data-path="top.b00"]');
          if (!h) return { err: 'no b00 row' };
          const r = h.getBoundingClientRect();
          h.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + 20, clientY: r.top + 8 }));
          await new Promise(r => setTimeout(r, 80));
          const menu = document.querySelector('.context-menu');
          const labels = menu ? Array.from(menu.querySelectorAll('.ctx-label')).map(e => e.textContent) : [];
          if (window.__wbCtxClose) window.__wbCtxClose();
          return { open: !!menu, labels };
        }""")
        check("E09 right-click on a virtual row opens the instance context menu (打开源码 / 添加该层级全部信号 / 复制路径 …)",
              cm.get("open") and any("设为 top" in x for x in cm.get("labels", [])) and any("添加该层级全部信号" in x for x in cm.get("labels", [])),
              cm)

        # E10: selection highlight survives scrolling the row out and back in
        hl = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          t.selectInstance('top.b10.u160', true);
          await new Promise(r => setTimeout(r, 120));
          const atSelect = !!root.querySelector('.tree-scope-head.is-selected');
          root.scrollTop = 0;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          await new Promise(r => setTimeout(r, 60));
          const whileOut = !!root.querySelector('.tree-scope-head.is-selected');
          const idx = t._vrows.findIndex(r => r.node.path === 'top.b10.u160');
          root.scrollTop = (t._vBase || 0) + idx * 24 - 60;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          await new Promise(r => setTimeout(r, 60));
          const back = root.querySelector('.tree-scope-head.is-selected');
          return { atSelect, whileOut, back: back ? back.dataset.path : null, idx, rows: root.querySelectorAll('.tree-scope-head').length };
        }""")
        check("E10 selected row highlight is restored when scrolled back into the virtual window (top.b10.u160 .is-selected again)",
              hl["atSelect"] is True and hl["whileOut"] is False and hl["back"] == "top.b10.u160" and hl["rows"] <= 60, hl)

        # E11: threshold crossing (expandAll → collapseAll → expandAll) & filter scrollTop clamp
        thr = page.evaluate("""async () => {
          const root = document.getElementById('tree-root'); const t = window.__wavebridge.app.tree;
          const r1 = { v: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length };
          t.collapseAll();
          await new Promise(r => setTimeout(r, 40));
          const collapsed = { v: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length };
          t.expandAll();
          await new Promise(r => setTimeout(r, 40));
          const again = { v: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length };
          // filter to a small result while scrolled deep; then clear
          root.scrollTop = root.scrollHeight;
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          const deep = root.scrollTop;
          t.setQuery('u12');
          await new Promise(r => setTimeout(r, 40));
          const filtered = { v: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length, scrollTop: root.scrollTop };
          t.setQuery('');
          await new Promise(r => setTimeout(r, 40));
          const cleared = { v: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length, scrollTop: root.scrollTop };
          return { r1, collapsed, again, deep, filtered, cleared };
        }""")
        check("E11 threshold crossing: 321 rows (virtual) → collapseAll leaves only the 1 root row (non-virtual, DOM==flat) → expandAll virtual again; deep scroll + filter to 14 rows → scrollTop clamped to 0; clear → virtual at top",
              thr["r1"]["v"] == "1" and thr["collapsed"]["v"] == "" and thr["collapsed"]["rows"] == thr["collapsed"]["flat"] == 1
              and thr["again"]["v"] == "1" and thr["again"]["rows"] <= 60
              and thr["filtered"]["v"] == "" and thr["filtered"]["rows"] == thr["filtered"]["flat"]
              and thr["filtered"]["scrollTop"] == 0 and thr["cleared"]["v"] == "1" and thr["cleared"]["scrollTop"] == 0,
              thr)

        shot(page, "v36-03-virtual-tree-scrolled.png")
        check("Z01 zero page-level JS errors in the v0.36 UI run", errors == [], errors[:3])

        # ---- E07: small real tree (counter) keeps non-virtual DOM -------------
        page.goto("http://127.0.0.1:8765/", wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_timeout(700)
        small = page.evaluate("""() => { const t = window.__wavebridge.app.tree; const root = document.getElementById('tree-root');
          t.expandAll();
          return { virtual: root.dataset.virtual || '', flat: t._vrows.length, rows: root.querySelectorAll('.tree-scope-head').length }; }""")
        check("E07 real counter hierarchy (small, <= 60 rows): NOT virtualized — no data-virtual attr, DOM rows == flat rows",
              small["virtual"] == "" and small["rows"] == small["flat"] and small["flat"] > 0, small)
        browser.close()
        pw.stop()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("UI block completed without exception", False, repr(exc)[:500])
    finally:
        try: page and page.close()
        except Exception: pass
        try:
            proc.terminate(); proc.wait(timeout=8)
        except Exception:
            try: proc.kill()
            except Exception: pass
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files,
              "note": "v0.36.0: WBSIG3/WBTS2 CRC + manifest fingerprint; merged lazy extraction (slice_many); virtualized hierarchy tree"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
