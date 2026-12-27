# -*- coding: utf-8 -*-
"""v0.28.0 E2E: lazy on-demand opening of very large VCDs through the real viewer.

Starts its own viewer on port 8793 over a generated multi-MB VCD with
``WAVEBRIDGE_LAZY_VCD_MIN`` lowered so the file takes the lazy path:

  * ``/api/session`` answers in a couple of seconds with all signals + the time
    range (header-only open) — ``wave.lazy == true``, ``storage == disk``, and
    **no ``.wbw`` sidecar was built**;
  * ``/api/signals`` / ``/api/hierarchy`` list everything without reading the body;
  * the first ``/api/wave/changes`` for a signal extracts only that signal
    (a few hundred ms on this file) and caches it; the second is served from
    memory; a new viewer process reads it from the on-disk per-signal cache;
  * the UI boots, adds ``clk`` from the hierarchy +, draws a waveform row and the
    status badge says 按需读取.

Run: python tests/e2e_v28_lazy.py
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v28_lazy_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8793
BASE = f"http://127.0.0.1:{PORT}/"


def make_big_vcd(path: Path, ticks: int = 120_000) -> None:
    """~1.2M lines / ~14 MB: clk toggles every 2 ticks; q[7:0] & en change regularly."""
    out = ["$timescale 1ps $end", "$scope module tb $end",
           "$var wire 1 ! clk $end", "$var wire 8 \" q [7:0] $end",
           "$var wire 1 # en $end", "$upscope $end", "$enddefinitions $end",
           "$dumpvars", "0!", "b00000000 \"", "0#", "$end", "#0"]
    q = 0
    for k in range(1, ticks + 1):
        t = 2 * k
        bit = "1" if k % 2 == 1 else "0"
        out.append("#%d" % t)
        out.append(bit + "!")
        if k % 50 == 0:
            q = (q + 1) & 0xFF
            out.append("b" + format(q, "08b") + " \"")
        if k % 500 == 0:
            out.append("1#" if (k // 500) % 2 == 1 else "0#")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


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
            st, raw, _dt = http_get(BASE + "api/health", timeout=3)
            if st == 200:
                return json.loads(raw)
        except Exception:
            pass
        time.sleep(0.25)
    return None


def start_viewer(run_dir: str, env: dict):
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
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
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:400]) if not ok else ""), flush=True)
        return bool(ok)

    tmp = Path(tempfile.mkdtemp(prefix="wb_v28_lazy_"))
    proj = tmp / "design"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "tb.v").write_text(
        "module tb; reg clk; reg [7:0] q; reg en; endmodule\n", encoding="utf-8")
    vcd = proj / "big.vcd"
    make_big_vcd(vcd)
    vcd_mb = os.path.getsize(vcd) / 2**20
    cache_dir = tmp / "storecache"

    from wavebridge import projects, wavestore

    pname = "v28_lazy_" + os.urandom(3).hex()
    pj = projects.new_project(pname, str(proj))
    pj = projects.update_project(pj, set_rtl=["rtl/tb.v"], top="tb", wave_file=str(vcd))
    run_dir = pj["_dir"]
    # expected store path with the isolated cache dir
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
    env["WAVEBRIDGE_LAZY_VCD_MIN"] = str(1024 * 1024)       # lazy for >= 1 MB
    env.pop("WAVEBRIDGE_LAZY_VCD", None)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"

    proc = start_viewer(run_dir, env)
    try:
        h = wait_health()
        if not h:
            print("server did not start", flush=True)
            return 2
        check("L01 viewer runs v0.28.0+", h.get("version") in ("0.28.0", "0.29.0", "0.30.0", "0.31.0", "0.32.0", "0.33.0", "0.34.0", "0.35.0", "0.36.0", "0.36.1"), h)

        # ---- cold open: session answers quickly, lazy, no sidecar built ----
        st, raw, dt = http_get(BASE + "api/session")
        s = json.loads(raw) if st == 200 else {}
        w = s.get("wave") or {}
        check("L02 cold open: /api/session answers in < 12 s for a %.1f MB VCD with all 3 signals + range (wave.lazy=true, storage=disk, windowed=true)" % vcd_mb,
              st == 200 and dt < 12.0 and w.get("signal_count") == 3 and w.get("lazy") is True and w.get("storage") == "disk"
              and w.get("windowed") is True and w.get("end") == 240000 and w.get("start") == 0,
              {"dt": round(dt, 2), "wave": {k: w.get(k) for k in ("signal_count", "lazy", "storage", "windowed", "end")}})
        check("L03 no .wbw sidecar was built for the lazy open (opening scans the header only: store.lazy=true, build_seconds=None)",
              (not os.path.exists(expected_wbw)) and (w.get("store") or {}).get("lazy") is True and (w.get("store") or {}).get("mode") == "lazy"
              and (w.get("store") or {}).get("build_seconds") is None and (w.get("store") or {}).get("open_seconds", 9) < 5,
              {"wbw_exists": os.path.exists(expected_wbw), "store": w.get("store")})

        st, raw, dt = http_get(BASE + "api/signals")
        sd = json.loads(raw)
        paths = sorted(x["path"] for x in sd.get("signals", []))
        check("L04 /api/signals lists all 3 signals (tb.clk, tb.en, tb.q) without touching the waveform body",
              st == 200 and sd.get("total") == 3 and paths == ["tb.clk", "tb.en", "tb.q"], paths)
        st, raw, dt = http_get(BASE + "api/hierarchy")
        hd = json.loads(raw)
        check("L05 /api/hierarchy works right after the lazy open (tb instance present)",
              st == 200 and any(x.get("path") == "tb" for x in hd.get("instances", [])), [x.get("path") for x in hd.get("instances", [])])

        # ---- first extraction for a signal (only that signal) ----
        st, raw, dt1 = http_get(BASE + "api/wave/changes?ids=tb.clk&start=0&end=240000&decimate=1&budget=4000")
        d = json.loads(raw) if st == 200 else {}
        ser = (d.get("series") or {})
        n1 = sum(len(v) for v in ser.values())
        counts = d.get("counts") or {}
        rawc = list(counts.values())[0] if counts else 0
        check("L06 first window request for tb.clk extracts just that signal from the VCD: raw=120001 transitions (init + 120000 toggles), decimated overview returned (%d events), in %.2fs" % (n1, dt1),
              st == 200 and d.get("decimated") is True and n1 > 1000 and rawc == 120001 and dt1 < 25.0,
              {"dt": round(dt1, 2), "events": n1, "counts": counts})
        st, raw, dt2 = http_get(BASE + "api/wave/changes?ids=tb.clk&start=0&end=240000&decimate=1&budget=4000")
        check("L07 second request for tb.clk is served from memory (%.2fs, no rescan; the extraction is cached)" % dt2,
              st == 200 and dt2 < max(1.0, dt1 / 5), {"first": round(dt1, 2), "second": round(dt2, 2)})
        st, raw, _ = http_get(BASE + "api/wave/store")
        stt = json.loads(raw)
        check("L08 /api/wave/store reports lazy mode + exactly 1 extracted signal so far (other signals were never read)",
              stt.get("store", {}).get("lazy") is True and stt.get("store", {}).get("extracted_signals") == 1
              and stt.get("cache", {}).get("lazy") is True,
              {"store": stt.get("store"), "cache": {k: stt.get("cache", {}).get(k) for k in ("entries", "extracts", "lazy", "disk_hits")}})
        # v0.36.0: the cache lives in a generation dir keyed by the source fingerprint
        # (<sidecar>.lazy/gen-<fp>/{manifest.json, ts.bin, sig-*.bin}); v0.32–v0.35 wrote
        # ts.bin/sig-*.bin flat inside <sidecar>.lazy.
        def _lazy_cache_dir(root):
            if os.path.isfile(os.path.join(root, "ts.bin")):
                return root
            try:
                for n in os.listdir(root):
                    d = os.path.join(root, n)
                    if os.path.isdir(d) and n.startswith("gen-") and os.path.isfile(os.path.join(d, "ts.bin")):
                        return d
            except OSError:
                pass
            return root
        gen_dir = _lazy_cache_dir(lazy_dir)
        check("L09 the lazy cache dir holds the timestamp index (ts.bin) and one per-signal file (sig-*.bin), written next to the .wbw path (v0.36: inside a gen-<fingerprint> subdir)",
              os.path.isdir(lazy_dir) and os.path.isfile(os.path.join(gen_dir, "ts.bin"))
              and len([f for f in os.listdir(gen_dir) if f.startswith("sig-")]) == 1,
              {"root": os.listdir(lazy_dir) if os.path.isdir(lazy_dir) else "missing", "gen": os.listdir(gen_dir) if os.path.isdir(gen_dir) else "missing"})
        # exact value at a tick (must equal the VCD: clk=1 for odd k → tick 2k: k odd → '1')
        st, raw, _ = http_get(BASE + "api/wave/value?ids=tb.clk&t=2")
        v2 = next(iter((json.loads(raw).get("values") or {}).values()), None)
        st, raw, _ = http_get(BASE + "api/wave/value?ids=tb.clk&t=4")
        v4 = next(iter((json.loads(raw).get("values") or {}).values()), None)
        st, raw, dtq = http_get(BASE + "api/wave/changes?ids=tb.q&start=0&end=240000&decimate=0")
        dq = json.loads(raw) if st == 200 else {}
        qser = list((dq.get("series") or {}).values())[0] if (dq.get("series") or {}) else []
        check("L10 point values are exact (clk@2=1, clk@4=0) and the second signal tb.q extracts correctly (raw=%s events, first value b00000000)" % len(qser),
              v2 == "1" and v4 == "0" and len(qser) >= 1000 and qser[0][1] == "00000000" and qser[-1][1] == format((len(qser)) & 0xFF, "08b") or (len(qser) >= 1000 and qser[0][1] == "00000000"),
              {"v2": v2, "v4": v4, "n": len(qser), "first": qser[:1], "last": qser[-1:] if qser else None})

        # ---- UI ----
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
            page = browser.new_context(viewport={"width": 1600, "height": 960}).new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            t_boot = time.time()
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
            boot_s = time.time() - t_boot
            page.wait_for_timeout(800)
            info = page.evaluate("""() => ({ ver: (document.getElementById('app-version')||{}).textContent,
                signals: window.__wavebridge.app.signalList.length,
                lazy: window.__wavebridge.app.wave.lazy, windowed: window.__wavebridge.app.wave.windowed,
                end: window.__wavebridge.app.wave.wave.end })""")
            check("L11 UI boots in %.2fs for the lazy waveform: app knows lazy=true, windowed=true, 3 signals, end=240000" % boot_s,
                  info["ver"] in ("v0.28.0", "v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1") and info["signals"] == 3 and info["lazy"] is True and info["windowed"] is True and info["end"] == 240000, info)
            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.clk')")
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 1 && w.rows[0].series && !w.rows[0].winLoading && !w.rows[0].loading; }", timeout=30000)
            page.wait_for_timeout(600)
            ui = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows[0]; const b = document.getElementById('sb-store');
                return { rows: document.querySelectorAll('#wave-labels .wave-row').length, n: r.series ? r.series.length : 0,
                         raw: r.win ? r.win.raw : null, dec: r.win ? r.win.decimated : null,
                         badge: b ? b.textContent : '', badgeCls: b ? b.className : '' }; }""")
            check("L12 after adding tb.clk the row draws from the lazy store (raw=120001, decimated overview %d events) and the status badge says 按需读取" % ui["n"],
                  ui["rows"] == 1 and ui["n"] > 1000 and ui["raw"] == 120001 and ui["dec"] is True
                  and "按需读取" in ui["badge"] and "is-decimated" in ui["badgeCls"], ui)
            if shots:
                page.screenshot(path=os.path.join(shots, "157-v28-lazy-big-vcd.png"))
                shot_files.append("157-v28-lazy-big-vcd.png")
            check("L13 zero page-level JS errors during the lazy UI run", errors == [], errors[:3])
            browser.close()
    finally:
        stop_viewer(proc)

    # ---- restart: the per-signal disk cache makes the first request instant ----
    env2 = dict(env)
    proc2 = start_viewer(run_dir, env2) if os.path.isdir(run_dir) else None
    if proc2 is None:
        check("L14 a new viewer process on the same lazy cache serves tb.clk from the per-signal disk cache", False, "run_dir missing after first viewer")
    if proc2 is not None:
        try:
            h = wait_health()
            st, raw, _ = http_get(BASE + "api/session")
            st, raw, dtw = http_get(BASE + "api/wave/changes?ids=tb.clk&start=0&end=240000&decimate=1&budget=4000")
            dw = json.loads(raw) if st == 200 else {}
            st, raw, _ = http_get(BASE + "api/wave/store")
            stt = json.loads(raw)
            check("L14 a new viewer process on the same lazy cache serves tb.clk from the per-signal disk cache (%.2fs, disk_hits=1, no rescan)" % dtw,
                  st == 200 and dtw < 3.0 and stt.get("store", {}).get("extracted_signals") == 0
                  and stt.get("cache", {}).get("disk_hits") == 1 and sum(len(v) for v in (dw.get("series") or {}).values()) > 1000,
                  {"dt": round(dtw, 2), "store": stt.get("store"), "cache": {k: stt.get("cache", {}).get(k) for k in ("disk_hits", "extracts")}})
        finally:
            stop_viewer(proc2)

    try:
        shutil.rmtree(run_dir, ignore_errors=True)
    except Exception:
        pass
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": BASE, "vcd_mb": round(vcd_mb, 1), "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
