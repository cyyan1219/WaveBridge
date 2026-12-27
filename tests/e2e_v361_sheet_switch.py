# -*- coding: utf-8 -*-
"""v0.36.1 E2E: log sheet → other sheet must NOT flash the log page.

Bug (v0.36.0): the docked 日志 sheet was closed with the overlay drawer's
220 ms timer.  Clicking 编译 (or 波形 / 信号追踪) while 日志 was open removed the
`is-sheet-log` class immediately, so the log drawer stayed a flex child of
#wave-panel next to the new sheet for ~220 ms (compile pane 137 px + log page
349 px) and then vanished → the "log sheet flashes inside the compile sheet".

Fix: a DOCKED drawer is hidden synchronously (no transition applies to it) and
a CSS backstop `#wave-panel:not(.is-sheet-log) > #log-drawer.is-docked{display:none}`
makes it unpaintable the moment the panel leaves the log sheet.

Run:  python tests/e2e_v361_sheet_switch.py [--shots DIR] [--report FILE]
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
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v361_sheet_switch_report.json")
PORT = 8877
BASE = "http://127.0.0.1:%d/" % PORT


def wait_health(timeout=90):
    for _ in range(int(timeout / 0.25)):
        try:
            with urllib.request.urlopen(BASE + "api/health", timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def start_viewer(run_dir, env):
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", str(run_dir), "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate(); proc.wait(timeout=8)
    except Exception:
        try: proc.kill()
        except Exception: pass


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


def make_run(tmp: Path):
    src = ROOT / "examples" / "counter"
    dst = tmp / "counter"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp / "run_demo"
    run_dir.mkdir()
    run = json.loads((src / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(dst)
    run["run_dir"] = str(run_dir)
    shutil.copy2(src / "runs" / "demo" / "wave.vcd", run_dir / "wave.vcd")
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


# Snapshot of the bottom-panel geometry: is the docked log drawer painted over /
# next to the active sheet?  `logVisible` uses real layout height (a hidden or
# display:none drawer has height 0).
SNAP_JS = """() => {
  const d = document.getElementById('log-drawer');
  const c = document.getElementById('sheet-compile');
  const t = document.getElementById('sheet-trace');
  const p = document.getElementById('wave-panel');
  const wb = document.getElementById('wave-body');
  const dr = d.getBoundingClientRect(), cr = c.getBoundingClientRect(), tr = t.getBoundingClientRect();
  const pr = p.getBoundingClientRect(), wr = wb ? wb.getBoundingClientRect() : {height:0, top:0, bottom:0};
  return {
    sheet: p.getAttribute('data-sheet'),
    dc: p.className,
    tab: (document.querySelector('.dock-tab.is-active') || {}).id || '',
    logHidden: d.hidden, logCls: d.className, logParent: d.parentElement ? (d.parentElement.id || d.parentElement.tagName) : '',
    logVisible: !d.hidden && dr.height > 0 && getComputedStyle(d).display !== 'none',
    logRect: [Math.round(dr.top), Math.round(dr.bottom), Math.round(dr.height)],
    compHidden: c.hidden, compDisplay: getComputedStyle(c).display, compRect: [Math.round(cr.top), Math.round(cr.bottom), Math.round(cr.height)],
    traceHidden: t.hidden, traceRect: [Math.round(tr.top), Math.round(tr.bottom), Math.round(tr.height)],
    waveDisplay: wb ? getComputedStyle(wb).display : '', waveRect: [Math.round(wr.top), Math.round(wr.bottom), Math.round(wr.height)],
    panelRect: [Math.round(pr.top), Math.round(pr.bottom), Math.round(pr.height)],
    scrimHidden: document.getElementById('drawer-scrim').hidden,
  };
}"""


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

    tmp = Path(tempfile.mkdtemp(prefix="wb_v361_e2e_"))
    run_dir = make_run(tmp)
    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "storecache")
    env["WAVEBRIDGE_SOURCE_INDEX_CACHE"] = str(tmp / "idxcache")
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"

    proc = start_viewer(run_dir, env)
    page = None
    try:
        assert wait_health(), "viewer did not start"
        pw = sync_playwright().start()
        chrome = None
        for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
            if os.path.isfile(c):
                chrome = c
                break
        browser = pw.chromium.launch(headless=True, executable_path=chrome) if chrome else pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={"width": 1500, "height": 950}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE, wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_timeout(700)

        # ---- open the log sheet ------------------------------------------------
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(800)
        a = page.evaluate(SNAP_JS)
        check("S01 baseline: 日志 sheet open — #log-drawer docked inside #wave-panel (visible, is-open+is-docked), 日志 tab active, compile/trace panes hidden",
              a["sheet"] == "log" and a["logVisible"] and "is-docked" in a["logCls"] and "is-open" in a["logCls"]
              and a["logParent"] == "wave-panel" and a["tab"] == "dock-tab-log"
              and a["compHidden"] and a["traceHidden"] and a["logRect"][2] > 200,
              a)
        if shots:
            page.screenshot(path=os.path.join(shots, "v361-01-log-sheet.png"))
            shot_files.append("v361-01-log-sheet.png")

        # ---- the bug: 日志 → 编译 ---------------------------------------------
        # sample synchronously right after the click, then every animation frame
        # for ~400 ms: the docked log drawer must never be painted again.
        s2 = page.evaluate("""async () => {
          const snap = () => (""" + SNAP_JS + """)();
          const out = { sync: null, frames: [] };
          document.getElementById('dock-tab-compile').click();
          out.sync = snap();
          const t0 = performance.now();
          while (performance.now() - t0 < 420) {
            await new Promise(r => requestAnimationFrame(r));
            const s = snap();
            out.frames.push({ t: Math.round(performance.now() - t0), sheet: s.sheet, logVisible: s.logVisible, logHidden: s.logHidden,
                              logH: s.logRect[2], compH: s.compRect[2], compHidden: s.compHidden, waveH: s.waveRect[2], waveDisplay: s.waveDisplay });
          }
          out.last = snap();
          return out;
        }""")
        sync = s2["sync"]
        last = s2["last"]
        bad = [f for f in s2["frames"] if f["logVisible"] or f["logH"] > 0]
        check("S02 日志 → 编译: synchronously after the click the docked log drawer is already hidden (hidden=true, is-docked/is-open removed, back in <body>); compile pane fills the whole bottom panel (486 px), log rect height 0 — no side-by-side",
              sync["sheet"] == "compile" and sync["tab"] == "dock-tab-compile"
              and sync["logHidden"] is True and sync["logVisible"] is False and sync["logRect"][2] == 0
              and "is-docked" not in sync["logCls"] and "is-open" not in sync["logCls"] and sync["logParent"] == "BODY"
              and sync["compHidden"] is False and sync["compDisplay"] != "none" and sync["compRect"][2] >= 400
              and 24 <= (sync["compRect"][0] - sync["panelRect"][0]) <= 40   # top: directly under the dock tab bar
              and sync["compRect"][1] == sync["panelRect"][1]                 # bottom: same as the panel
              and sync["compRect"][2] >= sync["panelRect"][2] - 40
              and last["logVisible"] is False and last["compHidden"] is False and last["compRect"][2] >= 400,
              {"sync": sync, "last": last})
        check("S03 日志 → 编译: over the next 420 ms (every animation frame) the log drawer is NEVER visible while sheet=compile; compile pane keeps the full height (no flash, no layout jump)",
              len(s2["frames"]) >= 5 and not bad and all(f["sheet"] == "compile" and f["compH"] >= 400 and f["compHidden"] is False for f in s2["frames"]),
              {"frames": len(s2["frames"]), "bad": bad[:5], "first": s2["frames"][:2]})
        if shots:
            page.screenshot(path=os.path.join(shots, "v361-02-compile-after-log.png"))
            shot_files.append("v361-02-compile-after-log.png")

        # ---- 日志 → 波形 -----------------------------------------------------
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(700)
        s3 = page.evaluate("""async () => {
          const snap = () => (""" + SNAP_JS + """)();
          const out = { sync: null, frames: [] };
          document.getElementById('dock-tab-wave').click();
          out.sync = snap();
          const t0 = performance.now();
          while (performance.now() - t0 < 360) { await new Promise(r => requestAnimationFrame(r)); out.frames.push(snap()); }
          return out;
        }""")
        bad3 = [f for f in s3["frames"] if f["logVisible"] or f["logRect"][2] > 0]
        check("S04 日志 → 波形: the log drawer is hidden synchronously; wave body is visible full-height (log never painted again in the 360 ms after)",
              s3["sync"]["sheet"] == "wave" and s3["sync"]["logHidden"] is True and s3["sync"]["logVisible"] is False
              and s3["sync"]["waveDisplay"] != "none" and s3["sync"]["waveRect"][2] >= 400
              and not bad3, {"sync": s3["sync"], "bad": bad3[:2]})

        # ---- 日志 → 信号追踪 -------------------------------------------------
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(700)
        s4 = page.evaluate("""async () => {
          const snap = () => (""" + SNAP_JS + """)();
          const out = { sync: null, frames: [] };
          document.getElementById('dock-tab-trace').click();
          out.sync = snap();
          const t0 = performance.now();
          while (performance.now() - t0 < 360) { await new Promise(r => requestAnimationFrame(r)); out.frames.push(snap()); }
          return out;
        }""")
        bad4 = [f for f in s4["frames"] if f["logVisible"] or f["logRect"][2] > 0]
        check("S05 日志 → 信号追踪: the log drawer is hidden synchronously; trace pane visible full-height (no flash)",
              s4["sync"]["sheet"] == "trace" and s4["sync"]["logHidden"] is True and s4["sync"]["logVisible"] is False
              and s4["sync"]["traceHidden"] is False and s4["sync"]["traceRect"][2] >= 400 and not bad4,
              {"sync": s4["sync"], "bad": bad4[:2]})

        # ---- 编译 → 日志 (reopen), then Esc → 波形 (immediate) ---------------
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(700)
        r5 = page.evaluate(SNAP_JS)
        check("S06 编译 → 日志 reopens the docked log sheet: visible, is-open+is-docked, parent #wave-panel, compile pane hidden; 日志 tab active",
              r5["sheet"] == "log" and r5["logVisible"] and "is-docked" in r5["logCls"] and "is-open" in r5["logCls"]
              and r5["logParent"] == "wave-panel" and r5["compHidden"] is True and r5["tab"] == "dock-tab-log",
              r5)
        esc = page.evaluate("""async () => {
          const snap = () => (""" + SNAP_JS + """)();
          document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
          const sync = snap();
          await new Promise(r => setTimeout(r, 80));
          return { sync, later: snap() };
        }""")
        check("S07 Esc on the docked log sheet closes it immediately (sync: hidden, is-docked removed, sheet=wave, wave body visible) — no 220 ms linger, no page error",
              esc["sync"]["sheet"] == "wave" and esc["sync"]["logHidden"] is True and esc["sync"]["logVisible"] is False
              and "is-docked" not in esc["sync"]["logCls"] and esc["sync"]["waveDisplay"] != "none"
              and esc["later"]["sheet"] == "wave" and esc["later"]["logVisible"] is False,
              esc)
        page.wait_for_timeout(300)

        # ---- L key still toggles the log sheet; then log → compile is clean again
        page.evaluate("() => { const sh = window.__wavebridgeShell; sh.showSheet('wave'); }")
        page.wait_for_timeout(200)
        page.keyboard.press("l")
        page.wait_for_timeout(700)
        l1 = page.evaluate(SNAP_JS)
        page.keyboard.press("l")
        page.wait_for_timeout(150)
        l2 = page.evaluate(SNAP_JS)
        check("S08 L key still opens (docked, visible) and closes (hidden, back to 波形) the log sheet",
              l1["sheet"] == "log" and l1["logVisible"] and l1["logParent"] == "wave-panel"
              and l2["sheet"] == "wave" and l2["logHidden"] is True and l2["logVisible"] is False,
              {"open": l1, "closed": l2})

        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(700)
        page.locator("#dock-tab-compile").click()
        page.wait_for_timeout(120)
        s9 = page.evaluate(SNAP_JS)
        check("S09 second 日志 → 编译 switch (tab click path) is clean as well: compile full height, log hidden in <body>",
              s9["sheet"] == "compile" and s9["logHidden"] is True and s9["logVisible"] is False
              and "is-docked" not in s9["logCls"] and s9["logParent"] == "BODY"
              and s9["compHidden"] is False and s9["compRect"][2] >= 400,
              s9)
        check("Z01 zero page-level JS errors", errors == [], errors[:3])

        browser.close()
        pw.stop()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("test block completed without exception", False, repr(exc)[:500])
    finally:
        try: page and page.close()
        except Exception: pass
        try:
            proc.terminate(); proc.wait(timeout=8)
        except Exception:
            try: proc.kill()
            except Exception: pass
        try: shutil.rmtree(tmp, ignore_errors=True)
        except Exception: pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files,
              "note": "v0.36.1: docked log sheet 日志→编译/波形/信号追踪 must not flash; sync hide + CSS backstop"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
