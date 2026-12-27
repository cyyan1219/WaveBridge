# -*- coding: utf-8 -*-
"""v0.36.0 performance comparison: v0.35.0 baseline vs v0.36.0 on the 14.65 GB
e203_coremark.vcd / 22,891-signal project.

    python tests/bench_v36_compare.py --baseline <v0.35 tree> [--reps 3] [--out report.json]

Both trees are run in separate subprocesses (so each imports its own
wavebridge) on the SAME machine, SAME VCD, with fresh per-run cache dirs.
Measured (median of --reps where the scenario is repeated):

  Store-level (tests/_bench_v36_worker.py)
    single     1 uncached signal (v410, 315k changes), decimated window request
    cold6      6 uncached signals in ONE visible-set request
               v0.35 handler: for id: slice() → 6 full scans
               v0.36 handler: slice_many() → 1 full scan + disk hits on re-run
    restart6   same 6 signals after a simulated restart (new store instance,
               empty memory LRU, same cache dir) → disk hits, zero VCD scans
    corrupt    flip one byte in a cached WBSIG3/WBSIG2 record → reload
    srccheck   source mtime +2 s (same size) → is the cache invalidated?

  UI-level (tests/_bench_v36_tree.py against a live viewer per tree)
    hierarchy tree expandAll() / setQuery() / DOM nodes on coremark_full
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKER = os.path.join(ROOT, "tests", "_bench_v36_worker.py")
TREE_BENCH = os.path.join(ROOT, "tests", "_bench_v36_tree.py")
VCD = r"D:\dsh\riscv\runs\coremark_full\e203_coremark.vcd"
PROJECT = os.path.expanduser(r"~\.wavebridge\projects\coremark_full-a6f994")


def run_worker(tree, scenario, keep_cache=None, timeout=900):
    cmd = [sys.executable, "-u", "-X", "utf8", WORKER, "--tree", tree, "--scenario", scenario]
    if keep_cache:
        cmd += ["--keep-cache", keep_cache]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    line = [x for x in (p.stdout or "").splitlines() if x.strip().startswith("{")]
    if not line:
        raise RuntimeError("worker failed for %s/%s: %s\n%s" % (tree, scenario, p.returncode, (p.stderr or "")[-800:]))
    return json.loads(line[-1])


def wait_health(port, timeout=90):
    for _ in range(int(timeout / 0.3)):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def start_viewer(tree, port, cache):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(tree, "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = cache
    log = open(os.path.join(tempfile.gettempdir(), "wb_bench_v36_v%s_%d.log" % (os.path.basename(tree), port)), "wb")
    return subprocess.Popen([sys.executable, "-u", "-X", "utf8", "-m", "wavebridge", "view", PROJECT,
                             "--port", str(port), "--no-browser"], cwd=tree, env=env, stdout=log, stderr=subprocess.STDOUT)


def stop(proc):
    try:
        proc.terminate(); proc.wait(timeout=8)
    except Exception:
        try: proc.kill()
        except Exception: pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default=os.path.join(tempfile.gettempdir(), "wb_v35_baseline"))
    ap.add_argument("--current", default=ROOT)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--out", default=os.path.join(ROOT, "tests", "bench_v36_compare_report.json"))
    ap.add_argument("--skip-store", action="store_true")
    ap.add_argument("--skip-tree", action="store_true")
    args = ap.parse_args()
    baseline = os.path.abspath(args.baseline)
    current = os.path.abspath(args.current)
    started = time.time()
    report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "vcd": VCD,
              "vcd_mb": round(os.path.getsize(VCD) / 1048576.0, 1),
              "baseline": baseline, "current": current, "reps": args.reps,
              "store": {}, "tree": {}}
    print("vcd %.1f MB; baseline=%s current=%s" % (report["vcd_mb"], baseline, current), flush=True)

    if not args.skip_store:
        for tree_name, tree in (("v0.35.0", baseline), ("v0.36.0", current)):
            st = report["store"][tree_name] = {}
            print("== store", tree_name, flush=True)
            # single: reps
            runs = []
            for _ in range(args.reps):
                runs.append(run_worker(tree, "single"))
            st["single"] = {"runs": runs, "total_s": round(statistics.median([r["total_s"] for r in runs]), 2),
                            "scans": runs[0]["scans"], "rss_mb": runs[-1]["rss_mb"], "cache_mb": runs[-1]["cache_mb"]}
            print("  single", st["single"]["total_s"], "s", flush=True)
            # cold6 + restart6 + corrupt on a shared cache per rep
            cold_runs, restart_runs, corrupt_runs = [], [], []
            for rep in range(args.reps):
                cache = tempfile.mkdtemp(prefix="wb_v36_bench6_")
                try:
                    c = run_worker(tree, "cold6", keep_cache=cache)
                    cold_runs.append(c)
                    r = run_worker(tree, "restart6", keep_cache=cache)
                    restart_runs.append(r)
                    k = run_worker(tree, "corrupt", keep_cache=cache)
                    corrupt_runs.append(k)
                finally:
                    shutil.rmtree(cache, ignore_errors=True)
                print("  rep%d cold6=%.1fs scans=%d | restart6=%.2fs scans=%d | corrupt detected=%s values_equal=%s (%.1fs)" % (
                    rep, c["total_s"], c["scans"], r["total_s"], r["scans"], k.get("detected"), k.get("values_equal"), k["total_s"]), flush=True)
            st["cold6"] = {"runs": cold_runs, "total_s": round(statistics.median([r["total_s"] for r in cold_runs]), 2),
                           "scans": cold_runs[0]["scans"], "rss_mb": cold_runs[-1]["rss_mb"],
                           "cache_mb": cold_runs[-1]["cache_mb"], "events": cold_runs[-1]["events"]}
            st["restart6"] = {"runs": restart_runs, "total_s": round(statistics.median([r["total_s"] for r in restart_runs]), 2),
                              "scans": restart_runs[0]["scans"], "rss_mb": restart_runs[-1]["rss_mb"],
                              "events": restart_runs[-1]["events"]}
            st["corrupt"] = {"runs": corrupt_runs, "detected": corrupt_runs[-1].get("detected"),
                             "ticks_equal": corrupt_runs[-1].get("ticks_equal"),
                             "values_equal": corrupt_runs[-1].get("values_equal"),
                             "scans": corrupt_runs[-1].get("scans"), "total_s": corrupt_runs[-1]["total_s"]}
            # srccheck: once per tree (mutates mtime then restores)
            try:
                sc = run_worker(tree, "srccheck")
            except Exception as exc:  # noqa: BLE001
                sc = {"error": str(exc)[:300]}
            st["srccheck"] = sc
            print("  srccheck", json.dumps({k: sc.get(k) for k in ("cache_status", "has_cached_v29", "scans", "reopen_s", "error")}, ensure_ascii=False)[:300], flush=True)

    if not args.skip_tree:
        print("== tree benchmark", flush=True)
        import statistics as _s
        try:
            import psutil  # noqa: F401
        except Exception:
            pass
        tree_res = {}
        for i, (tree_name, tree) in enumerate((("v0.35.0", baseline), ("v0.36.0", current))):
            port = 8896 + i
            cache = tempfile.mkdtemp(prefix="wb_v36_treecache_")
            proc = start_viewer(tree, port, cache)
            try:
                assert wait_health(port), "viewer %s did not start" % tree_name
                out_json = os.path.join(tempfile.gettempdir(), "wb_bench_v36_tree_%s.json" % ("base" if i == 0 else "cur"))
                p = subprocess.run([sys.executable, "-u", "-X", "utf8", TREE_BENCH, "--port", str(port), "--json", out_json,
                                    "--rounds", str(args.reps)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=600)
                lines = [x for x in (p.stdout or "").splitlines() if x.strip().startswith("{")]
                if not lines:
                    raise RuntimeError("tree bench failed: %s %s" % (p.returncode, (p.stderr or "")[-500:]))
                tree_res[tree_name] = json.loads(lines[-1])
                print("  %s expand=%.1f ms nodes=%d" % (tree_name, tree_res[tree_name]["expand_ms"]["median"], tree_res[tree_name]["after_expand"]["nodes"]), flush=True)
            finally:
                stop(proc)
                shutil.rmtree(cache, ignore_errors=True)
        report["tree"] = tree_res

    # markdown summary
    lines = []
    lines.append("# WaveBridge v0.36.0 vs v0.35.0 — performance comparison\n")
    lines.append("VCD: `%s` (%.1f MB, 22,891 signals) · machine: same host · cache: fresh temp dir per run\n" % (VCD, report["vcd_mb"]))
    if report.get("store"):
        b = report["store"].get("v0.35.0", {})
        c = report["store"].get("v0.36.0", {})
        lines.append("| scenario | v0.35.0 | v0.36.0 | delta |")
        lines.append("|---|---|---|---|")

        def row(label, bv, cv):
            try:
                bt = float(bv); ct = float(cv)
                d = ("%.0f%% faster" % ((1 - ct / bt) * 100)) if bt > 0 and ct < bt else (("%.0f%% slower" % ((ct / bt - 1) * 100)) if bt > 0 and ct > bt else "same")
            except Exception:
                d = ""
            lines.append("| %s | %s | %s | %s |" % (label, bv, cv, d))
        if b.get("single") and c.get("single"):
            row("single uncached signal (v410) — s", b["single"]["total_s"], c["single"]["total_s"])
        if b.get("cold6") and c.get("cold6"):
            row("cold6: 6 uncached signals, one request — s", b["cold6"]["total_s"], c["cold6"]["total_s"])
            row("cold6: full VCD scans", b["cold6"]["scans"], c["cold6"]["scans"])
            row("cold6: peak RSS — MB", b["cold6"].get("rss_mb"), c["cold6"].get("rss_mb"))
            row("cold6: new cache size — MB", b["cold6"].get("cache_mb"), c["cold6"].get("cache_mb"))
        if b.get("restart6") and c.get("restart6"):
            row("restart6: 6 cached signals after restart — s", b["restart6"]["total_s"], c["restart6"]["total_s"])
            row("restart6: VCD scans", b["restart6"]["scans"], c["restart6"]["scans"])
        if b.get("corrupt") and c.get("corrupt"):
            row("corrupt: corrupted cached record detected? (1=yes)", 1 if b["corrupt"].get("detected") else 0, 1 if c["corrupt"].get("detected") else 0)
            row("corrupt: data still equal to fresh scan? (1=yes)", 1 if b["corrupt"].get("values_equal") else 0, 1 if c["corrupt"].get("values_equal") else 0)
        if b.get("srccheck") and c.get("srccheck"):
            row("srccheck: source mtime +2s → cache invalidated? (1=yes)", 1 if b["srccheck"].get("cache_status") is not None else 0, 1 if c["srccheck"].get("cache_status") and not c["srccheck"]["cache_status"].get("valid") else 0)
    if report.get("tree"):
        b = report["tree"].get("v0.35.0", {})
        c = report["tree"].get("v0.36.0", {})
        lines.append("\n| tree metric (22,891 signals / 739 instances) | v0.35.0 | v0.36.0 |")
        lines.append("|---|---|---|")
        if b and c:
            lines.append("| expandAll — ms | %.1f | %.1f |" % (b["expand_ms"]["median"], c["expand_ms"]["median"]))
            lines.append("| rows in DOM after expand | %d | %d |" % (b["after_expand"]["rows"], c["after_expand"]["rows"]))
            lines.append("| DOM nodes after expand | %d | %d |" % (b["after_expand"]["nodes"], c["after_expand"]["nodes"]))
            for q in ("a", "d", "core", "uart", "zzz", ""):
                if q in b.get("query_ms", {}) and q in c.get("query_ms", {}):
                    lines.append("| setQuery(%r) — ms | %.1f | %.1f |" % (q, b["query_ms"][q]["median"], c["query_ms"][q]["median"]))
    md = "\n".join(lines)
    report["markdown"] = md
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    md_path = os.path.splitext(args.out)[0] + ".md"
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md + "\n")
    print("\n" + md, flush=True)
    print("\nwritten:", args.out, md_path, "in %.1fs" % (time.time() - started), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
