# -*- coding: utf-8 -*-
"""v0.25.0 E2E: waveform pan buttons + flat-VCD hierarchy + project compile context.

Starts its own viewer on port 8797 over a TEMP manual project (no dependency on
the shared example viewers):

  * flat VCD (only $scope tb) + design with tb → dut/u_small → /api/hierarchy
    keeps the full RTL instance tree (flat_waveform=true), the hierarchy panel
    shows the amber 平铺 notice, no root-level 仅源码 rows, instances absent
    from the waveform have their ＋ disabled (waveform_absent)
  * waveform toolbar ← / → buttons (next to zoom in/out) pan the view by 30% of
    the span per click, are disabled at the waveform boundary / full range
  * project settings → 编译上下文 (include dirs / macros) saves incdirs/defines
    into project.json + run.json and they show up in /api/session

Run: python tests/e2e_v25_ui.py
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v25_ui_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8797
BASE = f"http://127.0.0.1:{PORT}/"

FLAT_VCD = """$date
    flat vcd for v0.25 e2e
$end
$version
    hand-written
$end
$timescale
    1ps
$end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " en $end
$var wire 8 # q [7:0] $end
$var wire 1 $ wrap $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
b00000000 #
0$
$end
#10000
1!
0"
b00000001 #
0$
#20000
0!
1"
b00000010 #
0$
#30000
1!
1"
b00000100 #
0$
#40000
0!
0"
b00001000 #
0$
#50000
1!
0"
b00010000 #
1$
#60000
0!
0"
b00100000 #
0$
#70000
1!
0"
b01000000 #
0$
#80000
0!
0"
b10000000 #
1$
#90000
1!
0"
b00000000 #
0$
"""


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def api_get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_ready(page, timeout=30000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(500)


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
    results = []
    errors = []
    shot_files = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:360]) if not ok else ""), flush=True)
        return bool(ok)

    def shot(page, name):
        if shots:
            p = os.path.join(shots, name)
            page.screenshot(path=p)
            shot_files.append(name)

    # ---------------------------------------------------------------- temp project
    tmp = Path(tempfile.mkdtemp(prefix="wb_v25_ui_"))
    proj = tmp / "design"
    (proj / "rtl").mkdir(parents=True)
    (proj / "tb").mkdir(parents=True)
    (proj / "inc").mkdir(parents=True)
    (proj / "inc" / "defs.vh").write_text("`define WIDTH 8\n", encoding="utf-8")
    for rel in ("rtl/counter.v", "tb/tb.v"):
        shutil.copy2(ROOT / "examples" / "counter" / rel, proj / rel)
    (proj / "flat.vcd").write_text(FLAT_VCD, encoding="utf-8")

    # NOTE: a manual project must live under the real ~/.wavebridge/projects
    # (is_manual_run() checks that), exactly like e2e_v14's temp projects.  Use
    # a unique name and remove only that project dir in the cleanup below.
    from wavebridge import projects

    pname = "v25_ui_flat_" + os.urandom(3).hex()
    pj = projects.new_project(pname, str(proj))
    pj = projects.update_project(
        pj, set_rtl=["rtl/counter.v", "tb/tb.v"], top="tb", wave_file=str(proj / "flat.vcd"),
    )
    run_dir = pj["_dir"]

    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        ok = False
        for _ in range(80):
            try:
                if api_get(BASE + "api/health").get("ok"):
                    ok = True
                    break
            except Exception:
                time.sleep(0.25)
        if not ok:
            print("server did not start", flush=True)
            return 2

        # ------------------------------------------------------------ A. flat hierarchy API
        h = api_get(BASE + "api/hierarchy")
        by = {i["path"]: i for i in h.get("instances", [])}
        check("H01 flat VCD (only $scope tb): /api/hierarchy keeps the RTL tree tb → tb.dut / tb.u_small (flat_waveform=true, not collapsed to 1 instance)",
              h.get("flat_waveform") is True and set(by) == {"tb", "tb.dut", "tb.u_small"}
              and h.get("roots") == ["tb"] and len(h.get("module_defs", {})) == 2, {"flat": h.get("flat_waveform"), "paths": sorted(by)})
        check("H02 flat_note explains the situation; tb has signals, tb.dut/tb.u_small are waveform_absent=True with 0 signals",
              "平铺" in (h.get("flat_note") or "") and by["tb"]["waveform_absent"] is False and by["tb"]["signals"] == 4
              and by["tb.dut"]["waveform_absent"] is True and by["tb.dut"]["signals"] == 0
              and by["tb.u_small"]["waveform_absent"] is True and by["tb.u_small"]["subtree_signals"] == 0,
              {k: (v["waveform_absent"], v["signals"]) for k, v in by.items()})

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
            page = browser.new_context(viewport={"width": 1600, "height": 960}).new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="domcontentloaded")
            wait_ready(page)
            page.wait_for_timeout(700)

            # ---------------------------------------------------------- B. flat hierarchy UI
            ui = page.evaluate("""() => { const rows = Array.from(document.querySelectorAll('#tree-root .tree-scope-head'));
                const note = document.getElementById('tree-flat-note');
                return { note: note ? note.textContent : null, noteVisible: note ? (note.offsetHeight > 0 && getComputedStyle(note).display !== 'none') : false,
                         rows: rows.map(r => ({ path: r.dataset.path, srcOnly: r.classList.contains('is-src-only'), absent: r.classList.contains('wave-absent'),
                              hasMini: !!r.querySelector('.tree-mini'), miniAbsent: !!r.querySelector('.tree-mini.is-absent'), miniDisabled: !!(r.querySelector('.tree-mini') || {}).disabled,
                              tags: Array.from(r.querySelectorAll('.hier-scope-tag, .hier-src-only')).map(t => t.textContent) })),
                         srcOnly: document.querySelectorAll('#tree-root .is-src-only').length, topTag: document.querySelectorAll('#tree-root .hier-top-tag').length,
                         count: (document.getElementById('tree-count') || {}).textContent || '' }; }""")
            check("H03 hierarchy panel shows the amber flat notice (#tree-flat-note visible, mentions 平铺) and 3 instance rows — NO root-level 仅源码 rows",
                  ui["noteVisible"] and "平铺" in (ui["note"] or "") and len(ui["rows"]) == 3 and ui["srcOnly"] == 0
                  and all(not r["srcOnly"] for r in ui["rows"]) and not any("仅源码" in " ".join(r["tags"]) for r in ui["rows"]),
                  {"note": (ui["note"] or "")[:60], "rows": ui["rows"], "srcOnly": ui["srcOnly"]})
            rmap = {r["path"]: r for r in ui["rows"]}
            check("H04 the ＋ of instances absent from this waveform (tb.dut, tb.u_small) is disabled with .is-absent; the top tb's ＋ stays enabled",
                  rmap["tb"]["hasMini"] and not rmap["tb"]["miniDisabled"]
                  and rmap["tb.dut"]["miniDisabled"] and rmap["tb.dut"]["miniAbsent"]
                  and rmap["tb.u_small"]["miniDisabled"], {k: (v["miniDisabled"], v["miniAbsent"]) for k, v in rmap.items()})
            check("H05 TOP tag is on the tb root; the tree count says 3 实例 and 4 信号",
                  ui["topTag"] == 1 and "3" in ui["count"] and "4" in ui["count"], ui["count"])
            shot(page, "150-v25-flat-vcd-hierarchy.png")

            # add tb.clk from the tree's ＋ (adds all signals under tb = the 4 flat signals)
            page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-mini').click()
            page.wait_for_timeout(1000)
            rows = page.locator("#wave-labels .wave-row").count()
            check("H06 clicking ＋ on tb adds the 4 flat TB signals to the waveform", rows == 4, rows)
            # selecting an absent instance still works without error
            page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').click()
            page.wait_for_timeout(500)
            sel = page.evaluate("() => ({ sel: document.querySelectorAll('#tree-root .tree-scope-head.is-selected').length, rows: document.querySelectorAll('#wave-labels .wave-row').length })")
            check("H07 selecting the waveform-absent instance tb.dut is harmless (selection applies, rows unchanged)", sel["sel"] >= 1 and sel["rows"] == 4, sel)

            # ---------------------------------------------------------- C. pan buttons
            tools = page.evaluate("""() => Array.from(document.querySelectorAll('.wave-tools .tool-btn')).map(b => ({ id: b.id, title: b.title, aria: b.getAttribute('aria-label'), disabled: b.disabled }))""")
            ids = [t["id"] for t in tools]
            check("P01 wave toolbar = zoom-out, zoom-in, pan-left, pan-right, fit(100), clear, close-wave — the ← / → buttons sit next to 放大/缩小",
                  ids == ["btn-zoom-out", "btn-zoom-in", "btn-pan-left", "btn-pan-right", "btn-fit", "btn-clear-waves", "btn-close-wave"], ids)
            tmap = {t["id"]: t for t in tools}
            check("P02 pan buttons are icon buttons with titles 左移 30%… / 右移 30%…; both disabled while the whole range is visible",
                  tmap["btn-pan-left"]["title"].startswith("左移 30%") and tmap["btn-pan-right"]["title"].startswith("右移 30%")
                  and tmap["btn-pan-left"]["disabled"] and tmap["btn-pan-right"]["disabled"], tmap)

            def state():
                return page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, start: w.wave.start, end: w.wave.end,
                    L: document.getElementById('btn-pan-left').disabled, R: document.getElementById('btn-pan-right').disabled }; }""")

            for _ in range(3):
                page.locator("#btn-zoom-in").click()
                page.wait_for_timeout(150)
            z = state()
            check("P03 after zooming in (span < full) both pan buttons become enabled",
                  z["L"] is False and z["R"] is False and (z["t1"] - z["t0"]) < (z["end"] - z["start"]) * 0.5, z)
            page.locator("#btn-pan-left").click()
            page.wait_for_timeout(300)
            l1 = state()
            shift = (l1["t0"] - z["t0"]) / (z["t1"] - z["t0"]) * 100
            check("P04 clicking ← shifts the view to earlier time by exactly 30% of the current span (span unchanged)",
                  abs(shift + 30.0) < 0.05 and abs((l1["t1"] - l1["t0"]) - (z["t1"] - z["t0"])) < 1e-6, {"shift_pct": round(shift, 3), "before": [z["t0"], z["t1"]], "after": [l1["t0"], l1["t1"]]})
            page.screenshot(path=os.path.join(shots, "151-v25-pan-left.png")) if shots else None
            page.locator("#btn-pan-right").click()
            page.wait_for_timeout(300)
            r1 = state()
            check("P05 clicking → from there comes back to the original window (+30%)",
                  abs(r1["t0"] - z["t0"]) < 1e-6 and abs(r1["t1"] - z["t1"]) < 1e-6, {"t0": r1["t0"], "expected": z["t0"]})
            # go right until the end: the → button becomes disabled, ← stays enabled
            for _ in range(10):
                if page.evaluate("() => document.getElementById('btn-pan-right').disabled"):
                    break
                page.locator("#btn-pan-right").click()
                page.wait_for_timeout(140)
            e1 = state()
            check("P06 repeated → stops at the waveform end (t1 == end), spans unchanged, → disabled while ← still enabled",
                  abs(e1["t1"] - e1["end"]) < 0.01 and abs((e1["t1"] - e1["t0"]) - (z["t1"] - z["t0"])) < 1e-6
                  and e1["R"] is True and e1["L"] is False, e1)
            # and back to the start: ← disabled
            for _ in range(12):
                if page.evaluate("() => document.getElementById('btn-pan-left').disabled"):
                    break
                page.locator("#btn-pan-left").click()
                page.wait_for_timeout(140)
            s1 = state()
            check("P07 repeated ← stops at waveform start (t0 == start), ← disabled, → enabled",
                  abs(s1["t0"] - s1["start"]) < 0.01 and s1["L"] is True and s1["R"] is False, s1)
            shot(page, "152-v25-pan-at-start.png")
            page.locator("#btn-fit").click()
            page.wait_for_timeout(300)
            f1 = state()
            check("P08 Fit restores the full range and disables both pan buttons again",
                  abs(f1["t0"] - f1["start"]) < 1e-6 and abs(f1["t1"] - f1["end"]) < 1e-6 and f1["L"] and f1["R"], f1)
            # keyboard F still fits after zoom
            page.locator("#btn-zoom-in").click()
            page.wait_for_timeout(200)
            page.keyboard.press("f")
            page.wait_for_timeout(250)
            check("P09 F shortcut still fits the whole range", state()["t0"] == f1["t0"] and state()["t1"] == f1["t1"])

            # help + i18n strings
            page.locator("#btn-help").click()
            page.wait_for_timeout(500)
            ht = page.locator("#help-modal").inner_text()
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            check("P10 the help modal mentions the ← / → toolbar pan (30%)", "平移 30%" in ht, ht[:80])
            en = api_get(BASE + "api/language?code=en-US").get("strings", {})
            check("P11 English translations exist for the pan titles/aria (Pan left 30% / Pan right 30%) and the help line",
                  en.get("左移 30%（更早的时间）") == "Pan left 30% (earlier time)"
                  and en.get("右移 30%（更晚的时间）") == "Pan right 30% (later time)"
                  and en.get("左移 30%") == "Pan left 30%" and en.get("右移 30%") == "Pan right 30%"
                  and "pan by 30%" in (en.get("游标：左键 = 主游标 A，中键 / Shift+单击 = 副游标 B；滚轮滚动，Ctrl+滚轮缩放；工具栏 ← / → 每次平移 30%") or ""),
                  {k: en.get(k) for k in ("左移 30%", "右移 30%")})

            # ---------------------------------------------------------- D. project compile context
            page.evaluate("() => window.__wbOpenProject()")
            page.wait_for_selector("#project-modal.is-open", timeout=8000)
            page.wait_for_timeout(500)
            ctx = page.evaluate("""() => ({ inc: !!document.getElementById('pm-incdirs'), def: !!document.getElementById('pm-defines'),
                incVal: (document.getElementById('pm-incdirs') || {}).value, defVal: (document.getElementById('pm-defines') || {}).value,
                apply: !!document.getElementById('pm-ctx-apply'), info: (document.getElementById('pm-ctx-info') || {}).textContent || '' })""")
            check("C01 项目设置 modal has the 编译上下文 fields (#pm-incdirs / #pm-defines / #pm-ctx-apply) with an info line",
                  ctx["inc"] and ctx["def"] and ctx["apply"] and ctx["info"] != "", ctx)
            page.fill("#pm-incdirs", "inc")
            page.fill("#pm-defines", "FOO=1; WIDTH=8")
            page.locator("#pm-ctx-apply").click()
            # apply() reloads with ?project=1 and re-opens the modal
            page.wait_for_timeout(2500)
            page.wait_for_selector("#project-modal.is-open", timeout=15000)
            page.wait_for_timeout(500)
            s2 = api_get(BASE + "api/session")
            rr = json.loads((Path(run_dir) / "run.json").read_text(encoding="utf-8"))
            pj2 = json.loads((Path(run_dir) / "project.json").read_text(encoding="utf-8"))
            check("C02 保存编译上下文 persists incdirs/defines to project.json + run.json and /api/session reflects them",
                  pj2.get("incdirs") == ["inc"] and pj2.get("defines") == ["FOO=1", "WIDTH=8"]
                  and rr.get("incdirs") == ["inc"] and rr.get("defines") == ["FOO=1", "WIDTH=8"]
                  and s2.get("incdirs") == ["inc"] and s2.get("defines") == ["FOO=1", "WIDTH=8"],
                  {"project": {k: pj2.get(k) for k in ("incdirs", "defines")}, "session": {k: s2.get(k) for k in ("incdirs", "defines")}})
            ctx2 = page.evaluate("""() => ({ incVal: (document.getElementById('pm-incdirs') || {}).value, defVal: (document.getElementById('pm-defines') || {}).value,
                engine: (window.__wavebridge.app.session || {}).index_engine, notes: (window.__wavebridge.app.session || {}).index_notes || [] })""")
            check("C03 after the reload the modal is pre-filled with the saved context, engine is still pyslang and there are no index notes",
                  ctx2["incVal"] == "inc" and ctx2["defVal"] == "FOO=1; WIDTH=8" and ctx2["engine"] == "pyslang" and ctx2["notes"] == [], ctx2)
            shot(page, "153-v25-project-compile-context.png")
            page.locator("#pm-done").click()
            page.wait_for_timeout(400)
            # hierarchy still flat after the session reload
            h2 = api_get(BASE + "api/hierarchy")
            check("C04 after the project update the flat hierarchy is still intact (3 instances, flat_waveform=true)",
                  h2.get("flat_waveform") is True and len(h2.get("instances", [])) == 3, len(h2.get("instances", [])))

            check("E01 zero page-level JS errors during the whole v25 UI run", errors == [], errors[:3])
            browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        # remove only the project record we created (never the shared dir)
        try:
            if run_dir and os.path.basename(run_dir) == pj.get("id"):
                shutil.rmtree(run_dir, ignore_errors=True)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": BASE, "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:80] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
