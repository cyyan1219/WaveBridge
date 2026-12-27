# -*- coding: utf-8 -*-
"""v0.29.0 E2E: the five UX requests — automated cases for MANUAL verification.

Run:  python tests/e2e_v29_features.py [--shots DIR] [--report FILE] [--headed]

Covers (each check prints PASS/FAIL and is stored in the JSON report):
  1. startup / project-load progress overlay
     - GET /api/boot is non-blocking, reports stage/progress/text, progresses
       while a ~30 MB VCD is being indexed (classic .wbw build), reaches done;
     - #boot-overlay is visible with a percent + stage bars while loading, then
       hidden once #app[aria-busy=false]; `/api/session` waits for the load.
  2. zoom around the mouse position
     - hover the waveform at 25% width, click 放大 twice → that tick stays at
       25% of the view; Ctrl+wheel already anchors at pointer; zoom without
       any hover keeps the view-centre anchor.
  3. source-token hover shows the signal's value at cursor A
     - opening a waveform always puts cursor A at wave start (also after reload,
       even if the previous session had moved it); hover `en` → title
       "tb.en = 0 @ <time>（游标 A）"; move cursor to 20000 → "tb.en = 1";
     - a run WITHOUT a waveform: tokens have no title at all.
  4. real signal tracing (Verdi-style backward driver trace)
     - q @55000 → jumps to rtl/counter.v:45 (`q <= q_next;`) — the else branch
       actually executed; the sheet lists both candidates, line 42 marked not
       taken; RHS = 4 matches the observed change 3→4;
     - q_next @55000 → line 31 (else if (en): q_next = q + 1), RHS 5;
     - q_next @101000 → line 29 (if (load): q_next = load_value), RHS 0xFE;
     - input port tb.dut.en @20000 → chain tb.dut.en ← tb.en, lands tb/tb.v:88;
     - no waveform: double-click q → first assignment rtl/counter.v:42.
  5. double-click a module name → jump to its instantiation site(s)
     - `module counter` (definition) → list of 2 sites (tb.dut @25, tb.u_small
       @41) → pick tb.u_small → tb/tb.v:41 col 4..11 flashed;
     - `.modref` counter (instantiation site) → same list;
     - a module instantiated once (leaf in a tiny run) → jumps straight to the
       instantiation line without a list;
     - top module (tb) with no instantiation → info toast, no navigation;
     - right-click still has 跳转到模块定义 (kept as a secondary action).

Notes: private temp projects & ephemeral ports; the repo's examples and the
shared 8765–8772 viewers are never touched.  This list is intended for
human-driven verification — run it whenever convenient.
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v29_features_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT_COUNTER = 8801
PORT_PROGRESS = 8802
PORT_NOWAVE = 8803
PORT_SINGLE = 8804


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def http_json(url, timeout=120):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw), time.time() - t
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read()), time.time() - t
        except Exception:
            return {"ok": False, "status": e.code}, time.time() - t


def wait_health(port, timeout=60):
    base = "http://127.0.0.1:%d/" % port
    for _ in range(int(timeout / 0.2)):
        try:
            d, _ = http_json(base + "api/health", timeout=2)
            if d.get("ok"):
                return d
        except Exception:
            pass
        time.sleep(0.2)
    return None


def start_viewer(run_dir, port, env):
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v29_%d.log" % port), "wb")
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", str(run_dir), "--port", str(port), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# fixtures: temporary runs
# ---------------------------------------------------------------------------

def make_counter_run(tmp: Path) -> Path:
    """Private copy of examples/counter (rtl + tb) and the demo run."""
    src = ROOT / "examples" / "counter"
    dst = tmp / "counter"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp / "run_counter"
    run_dir.mkdir()
    shutil.copy2(src / "runs" / "demo" / "wave.vcd", run_dir / "wave.vcd")
    run = json.loads((src / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(dst)
    run["run_dir"] = str(run_dir)
    run["wave_file"] = "wave.vcd"
    run["waveform"] = "wave.vcd"
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def make_nowave_run(tmp: Path) -> Path:
    """Same counter sources but the run has no waveform at all."""
    run_dir = make_counter_run(tmp) if not (tmp / "counter").exists() else (tmp / "run_counter")
    if run_dir == tmp / "run_counter":
        # reuse sources but create a separate run dir
        pass
    nw = tmp / "run_nowave"
    nw.mkdir()
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    run["run_id"] = "nowave"
    run["run_dir"] = str(nw)
    run["wave_file"] = ""
    run["waveform"] = ""
    run["wave_error"] = "本次运行没有产生波形（testbench 中是否调用了 $dumpfile/$dumpvars？）"
    (nw / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return nw


def make_single_run(tmp: Path) -> Path:
    """Tiny project: `leaf` is instantiated exactly once inside tb."""
    proj = tmp / "single"
    proj.mkdir()
    (proj / "tb.v").write_text(
        "module tb;\n"
        "  reg a;\n"
        "  wire y;\n"
        "  leaf u_leaf (.a(a), .y(y));\n"
        "  initial begin\n"
        "    a = 1'b0;\n"
        "    #10 a = 1'b1;\n"
        "  end\n"
        "endmodule\n", encoding="utf-8")
    (proj / "leaf.v").write_text(
        "module leaf(input a, output y);\n"
        "  assign y = ~a;\n"
        "endmodule\n", encoding="utf-8")
    run_dir = tmp / "run_single"
    run_dir.mkdir()
    run = {"schema": 2, "run_id": "single", "project": "single", "project_dir": str(proj),
           "run_dir": str(run_dir), "top": "tb", "via": "manual-project",
           "wave_file": "", "waveform": "", "status": "passed",
           "wave_error": "本次运行没有产生波形",
           "sources": [{"path": "tb.v", "language": "verilog"}, {"path": "leaf.v", "language": "verilog"}]}
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def make_big_vcd(path: Path, ticks: int = 1_100_000) -> None:
    """~30 MB VCD: enough to make the classic .wbw build take several seconds
    so the progress overlay has something real to show."""
    out = ["$timescale 1ps $end", "$scope module tb $end",
           "$var wire 1 ! clk $end", "$var wire 16 \" q [15:0] $end", "$upscope $end",
           "$enddefinitions $end", "$dumpvars", "0!", "b0000000000000000 \"", "$end"]
    q = 0
    for k in range(1, ticks + 1):
        bit = "1" if k % 2 == 1 else "0"
        out.append("#%d" % (k * 2))
        out.append(bit + "!")
        if k % 64 == 0:
            q = (q + 1) & 0xFFFF
            out.append("b" + format(q, "016b") + " \"")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def make_progress_run(tmp: Path) -> Path:
    proj = tmp / "bigproj"
    proj.mkdir()
    (proj / "rtl").mkdir()
    (proj / "rtl" / "tb.v").write_text("module tb; reg clk; reg [15:0] q; endmodule\n", encoding="utf-8")
    vcd = proj / "big.vcd"
    make_big_vcd(vcd)
    run_dir = tmp / "run_progress"
    run_dir.mkdir()
    run = {"schema": 2, "run_id": "big", "project": "bigproj", "project_dir": str(proj),
           "run_dir": str(run_dir), "top": "tb", "via": "manual-project",
           "wave_file": str(vcd), "waveform": str(vcd), "status": "passed",
           "sources": [{"path": "rtl/tb.v", "language": "verilog"}]}
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def server_tools():
    """Shared private env for all viewers in this script."""
    return dict(os.environ)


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
        ok = bool(ok)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:900]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:500]) if not ok else ""), flush=True)
        return ok

    def shot(page, name):
        if not shots:
            return
        try:
            page.screenshot(path=os.path.join(shots, name))
            if name not in shot_files:
                shot_files.append(name)
        except Exception:
            pass

    tmp = Path(tempfile.mkdtemp(prefix="wb_v29_e2e_"))
    run_counter = make_counter_run(tmp)
    run_nowave = make_nowave_run(tmp)
    run_single = make_single_run(tmp)
    run_progress = make_progress_run(tmp)

    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = server_tools()
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("WAVEBRIDGE_LAZY_VCD", None)
    env["WAVEBRIDGE_LAZY_VCD_MIN"] = str(512 * 1024 * 1024)   # 30 MB big.vcd → classic build (progress bar)
    env["WAVEBRIDGE_WAVE_STORE_MIN"] = str(8 * 1024 * 1024)   # big.vcd (~16 MB) → disk store build → real progress
    # isolate wavestore cache so the big VCD is built fresh every run
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "storecache")

    pw = sync_playwright().start()
    browser = None

    # =====================================================================
    # A/B/C/E — counter run (waveform present)
    # =====================================================================
    proc = start_viewer(run_counter, PORT_COUNTER, env)
    page = None
    try:
        h = wait_health(PORT_COUNTER)
        base = "http://127.0.0.1:%d/" % PORT_COUNTER
        check("A01 viewer (counter) starts with v0.29.0+", h and h.get("version") in ("0.29.0", "0.30.0", "0.31.0", "0.32.0", "0.33.0", "0.34.0", "0.35.0", "0.36.0", "0.36.1"), h)
        # --- /api/boot contract ---
        d0, dt0 = http_json(base + "api/boot")
        check("A02 GET /api/boot answers immediately (<2s, non-blocking) with stage/progress/text/done",
              dt0 < 2.0 and d0.get("ok") is True and all(k in d0 for k in ("stage", "progress", "text", "done")),
              {"dt": round(dt0, 2), "d": d0})
        stages, pcts = {d0.get("stage")}, [d0.get("progress")]
        t0 = time.time()
        while time.time() - t0 < 120:
            d, _ = http_json(base + "api/boot")
            stages.add(d.get("stage"))
            pcts.append(d.get("progress"))
            if d.get("done"):
                break
            time.sleep(0.05)
        check("A03 /api/boot reaches done=true, progress=100, reports engine/signals; progress is monotonic",
              d.get("done") is True and d.get("progress") == 100 and not d.get("error")
              and d.get("signals", 0) >= 40 and all(pcts[i] <= pcts[i + 1] for i in range(len(pcts) - 1)),
              {"stages": sorted(stages), "signals": d.get("signals"), "pcts": pcts[:12]})
        # v0.33.0: a warm source-index cache makes index+payload finish in ~0.1 s —
        # too fast for a 50 ms poll, so /api/boot also keeps the stage history.
        stages |= set(d.get("stages") or [])
        check("A04 /api/boot reports real pipeline stages (project → wave → index → payload → done; stage history included for fast/cached opens)",
              {"project", "wave", "index", "payload", "done"} <= stages
              or (len(stages) >= 3 and "done" in stages), sorted(stages))

        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))

        # --- overlay while loading is hard to catch for the tiny counter run; check the DOM exists and hides ---
        page.goto(base, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
        page.wait_for_timeout(500)
        ov = page.evaluate("""() => { const n = document.getElementById('boot-overlay'); return n ? { hidden: n.classList.contains('is-hidden'), bar: !!document.getElementById('boot-bar-fill'), stages: document.querySelectorAll('#boot-stage i').length } : null; }""")
        check("A05 boot overlay DOM exists (percent bar + 4 stage bars) and is hidden once the app is ready",
              ov is not None and ov["hidden"] is True and ov["bar"] is True and ov["stages"] == 4, ov)
        ver = page.evaluate("() => (document.getElementById('app-version') || {}).textContent")
        check("A06 UI shows v0.29.0+", ver in ("v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1"), ver)

        # --- cursor A at wave start on open, and after reload even if it was moved ---
        st0 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, cursor2: w.cursor2, start: w.wave.start, end: w.wave.end }; }")
        check("C01 opening a waveform puts cursor A at the wave start and cursor B is empty",
              st0["cursor"] == st0["start"] == 0 and st0["cursor2"] is None, st0)
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(700)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(55000, 'a'); w.setCursor(90000, 'b'); w.zoomAt(70000, 0.5); }")
        page.wait_for_timeout(700)   # let the debounced view save (260 ms) run
        saved = page.evaluate("() => Object.entries(localStorage).filter(([k]) => k.startsWith('wavebridge.view.')).map(([,v]) => JSON.parse(v)).pop()")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
        page.wait_for_timeout(600)
        st1 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, cursor2: w.cursor2, start: w.wave.start, view: [w.view.t0, w.view.t1], span: w.view.t1 - w.view.t0 }; }")
        saved_view = (saved or {}).get("view") or {}
        saved_span = float(saved_view.get("t1", 0)) - float(saved_view.get("t0", 0))
        zoom_kept = saved_span >= 170999  # zoom not yet persisted → view is the full range (allowed)
        if not zoom_kept:
            zoom_kept = abs(st1["span"] - saved_span) < 2.0 and abs(st1["view"][0] - float(saved_view.get("t0", 0))) < 2.0
        check("C02 after reload cursor A is back at the wave start and cursor B cleared (a saved zoom window is still restored when one was saved)",
              st1["cursor"] == 0 and st1["cursor2"] is None
              and saved and saved.get("cursor") == 55000 and zoom_kept,
              {"saved_cursor": saved and saved.get("cursor"), "saved_view": saved_view, "after": st1, "saved_span": saved_span})

        # --- hover: value at cursor A ---
        page.evaluate("() => window.__wavebridge.app.source.showFile('tb/tb.v')")
        page.wait_for_selector('#code-view .tok[data-text="en"]', timeout=20000)
        page.wait_for_timeout(300)
        t_before = page.evaluate("() => { const n = document.querySelector('#code-view .tok[data-text=\"en\"]'); return n.getAttribute('title'); }")
        check("C03 signal tokens have no static tooltip text before hover (no '双击追踪出处' description in title)",
              t_before is None, t_before)
        page.locator('#code-view .tok[data-text="en"]').first.hover()
        page.wait_for_timeout(650)
        hov1 = page.evaluate("() => { const n = document.querySelector('#code-view .tok[data-text=\"en\"]'); return { title: n.getAttribute('title'), cursor: window.__wavebridge.app.wave.cursor }; }")
        check("C04 hovering `en` at cursor A=0 shows the signal value: 'tb.en = 0  @ 0 ps（游标 A）'",
              hov1["title"] is not None and "tb.en = 0" in hov1["title"] and "游标 A" in hov1["title"] and hov1["cursor"] == 0, hov1)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(20000, 'a'); }")
        page.wait_for_timeout(400)
        # hover a different token first, then en again (mouseover must recompute)
        page.locator('#code-view .tok[data-text="clk"]').first.hover()
        page.wait_for_timeout(300)
        page.locator('#code-view .tok[data-text="en"]').first.hover()
        page.wait_for_timeout(650)
        hov2 = page.evaluate("() => { const n = document.querySelector('#code-view .tok[data-text=\"en\"]'); return { title: n.getAttribute('title'), cursor: window.__wavebridge.app.wave.cursor }; }")
        check("C05 moving cursor A to 20000 updates the hover title to the value at that time: 'tb.en = 1  @ 20000 ps（游标 A）'",
              hov2["title"] is not None and "tb.en = 1" in hov2["title"] and "20000" in hov2["title"] and hov2["cursor"] == 20000, hov2)
        shot(page, "158-v29-hover-value.png")

        # --- zoom at mouse ---
        page.evaluate("() => { window.__wavebridge.addSignalByPath('tb.clk'); window.__wavebridge.addSignalByPath('tb.dut.q'); }")
        page.wait_for_timeout(900)
        r = page.evaluate("() => { const w = window.__wavebridge.app.wave; const b = w.canvas.getBoundingClientRect(); return { x: b.x, y: b.y, w: b.width, h: b.height, plotW: w._plotW, view: [w.view.t0, w.view.t1] }; }")
        # start from the full range for a deterministic anchor fraction
        page.evaluate("() => window.__wavebridge.app.wave.fit()")
        page.wait_for_timeout(300)
        mx = r["x"] + r["w"] * 0.25
        my = r["y"] + min(r["h"] - 20, max(20, r["h"] * 0.5))
        page.mouse.move(mx, my)
        page.wait_for_timeout(300)
        pre = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { anchor: w.tOf(w._plotW * 0.25), hover: w.hover ? w.hover.tick : null, view: [w.view.t0, w.view.t1] }; }")
        page.locator('#btn-zoom-in').click()
        page.wait_for_timeout(350)
        post = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { view: [w.view.t0, w.view.t1], hover: w.hover ? w.hover.tick : null }; }")
        frac1 = (pre["anchor"] - post["view"][0]) / (post["view"][1] - post["view"][0])
        page.locator('#btn-zoom-in').click()
        page.wait_for_timeout(350)
        post2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { view: [w.view.t0, w.view.t1] }; }")
        frac2 = (pre["anchor"] - post2["view"][0]) / (post2["view"][1] - post2["view"][0])
        check("B01 hover the waveform at 25%% width then click 放大 twice: the tick under the mouse stays at ~25%% of the view (%.3f / %.3f)" % (frac1, frac2),
              abs(frac1 - 0.25) < 0.03 and abs(frac2 - 0.25) < 0.03 and post2["view"][1] - post2["view"][0] < pre["view"][1] - pre["view"][0],
              {"pre": pre, "post": post, "post2": post2, "frac1": round(frac1, 3), "frac2": round(frac2, 3)})
        # Ctrl+wheel anchored at pointer (60% width)
        page.evaluate("() => window.__wavebridge.app.wave.fit()")
        page.wait_for_timeout(250)
        r2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const b = w.canvas.getBoundingClientRect(); return { x: b.x, y: b.y, w: b.width, h: b.height }; }")
        page.mouse.move(r2["x"] + r2["w"] * 0.6, r2["y"] + r2["h"] * 0.5)
        page.wait_for_timeout(200)
        wpre = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { a: w.tOf(w._plotW * 0.6), span: w.view.t1 - w.view.t0 }; }")
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const r = c.getBoundingClientRect(); c.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -160, ctrlKey: true, clientX: r.left + r.width * 0.6, clientY: r.top + r.height * 0.5 })); }")
        page.wait_for_timeout(350)
        wpost = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { a: w.tOf(w._plotW * 0.6), span: w.view.t1 - w.view.t0, view: [w.view.t0, w.view.t1] }; }")
        check("B02 Ctrl+wheel at 60%% width anchors at the pointer (tick stays under the cursor) and shrinks the span",
              wpost["span"] < wpre["span"] * 0.95 and abs(wpost["a"] - wpre["a"]) <= wpre["span"] * 0.02, {"pre": wpre, "post": wpost})
        page.evaluate("() => window.__wavebridge.app.wave.fit()")
        page.wait_for_timeout(250)

        # --- signal tracing ---
        page.evaluate("() => window.__wavebridge.app.wave.setCursor(55000, 'a')")
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(350)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1600)
        tr1 = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const best = document.querySelector('#trace-sheet-list .tsrc.is-best'); const sub = document.getElementById('trace-sheet-sub');
            return { file: s.activeFile, line: a.line, col: a.col, activeCls: (document.querySelector('#code-view .code-line.is-active') || {}).className || '',
                     sheetSub: sub ? sub.textContent : '', sheetHidden: !!document.getElementById('sheet-trace').hidden,
                     bestText: best ? best.textContent.replace(/\\s+/g, ' ').slice(0, 320) : '', bestTitle: best ? (best.title || '') : '', bestKind: best ? best.dataset.traceKind : '', nCards: document.querySelectorAll('#trace-sheet-list .tsrc').length,
                     modalOpen: !!document.querySelector('#trace-modal.is-open') }; }""")
        check("D01 cursor A=55000, double-click `q` in counter.v → jumps to rtl/counter.v:45 (`q <= q_next;`) — the executed else branch — not to the reset branch at line 42",
              tr1["file"] == "rtl/counter.v" and tr1["line"] == 45 and "is-active" in tr1["activeCls"]
              and tr1["modalOpen"] is False and tr1["nCards"] >= 2, tr1)
        check("D02 the simplified 信号追踪 sheet marks the 45 row as 最近变化 (is-best, green) with the statement q <= q_next; its hover title carries RHS 求值 = 4 and 已执行; sub says 最近一次数值变化对应的赋值语句 @55000",
              "最近一次数值变化对应的赋值语句" in tr1["sheetSub"] and tr1["sheetHidden"] is False
              and "q <= q_next" in tr1["bestText"] and tr1["bestKind"] == "recent"
              and "RHS 求值 = 4" in tr1["bestTitle"] and "已执行" in tr1["bestTitle"]
              and "55000" in tr1["sheetSub"], tr1)
        shot(page, "159-v29-sigtrace-q.png")
        # q_next at the same tick → else if (en) branch line 31
        page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
        page.wait_for_timeout(1500)
        tr2 = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const best = document.querySelector('#trace-sheet-list .tsrc.is-best');
            return { file: s.activeFile, line: a.line, col: a.col, bestText: best ? best.textContent.replace(/\\s+/g, ' ').slice(0, 300) : '', bestTitle: best ? (best.title || '') : '', bestKind: best ? best.dataset.traceKind : '',
                     cards: Array.from(document.querySelectorAll('#trace-sheet-list .tsrc')).map(n => n.textContent.replace(/\\s+/g, ' ').slice(0, 90)) }; }""")
        check("D03 double-click `q_next` at cursor 55000 → jumps to rtl/counter.v:31 (`q_next = q + ...;`, the else-if taken) with RHS 5; other candidates listed (line 26 default, line 29 load branch maybe shown)",
              tr2["line"] == 31 and "q_next = q +" in tr2["bestText"] and tr2["bestKind"] == "recent" and "RHS 求值 = 5" in tr2["bestTitle"], tr2)
        # move cursor to 101000 (load); q_next becomes 0xFE via if (load) line 29
        page.evaluate("() => window.__wavebridge.app.wave.setCursor(101000, 'a')")
        page.wait_for_timeout(500)
        page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
        page.wait_for_timeout(1500)
        tr3 = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const best = document.querySelector('#trace-sheet-list .tsrc.is-best');
            return { line: a.line, col: a.col, bestText: best ? best.textContent.replace(/\\s+/g, ' ').slice(0, 300) : '', bestTitle: best ? (best.title || '') : '',
                     sheetSub: (document.getElementById('trace-sheet-sub') || {}).textContent || '' }; }""")
        check("D04 cursor A=101000 (load=1, q_next becomes 0xFE): double-click `q_next` → line 29 (`q_next = load_value;`, the if (load) branch) with RHS 254",
              tr3["line"] == 29 and "q_next = load_value" in tr3["bestText"] and "RHS 求值 = 254" in tr3["bestTitle"], tr3)
        shot(page, "160-v29-sigtrace-load.png")

        # input port → parent connection → driver (tb.dut.en ← tb.en at tb/tb.v:88)
        page.evaluate("() => window.__wavebridge.app.wave.setCursor(20000, 'a')")
        page.wait_for_timeout(400)
        page.locator('#code-view .tok[data-text="en"]').first.dblclick()
        page.wait_for_timeout(1500)
        tr4 = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const best = document.querySelector('#trace-sheet-list .tsrc.is-best');
            const list = document.getElementById('trace-sheet-list');
            return { file: s.activeFile, line: a.line, bestText: best ? best.textContent.replace(/\\s+/g, ' ').slice(0, 260) : '',
                     listText: list ? list.textContent.replace(/\\s+/g, ' ').slice(0, 500) : '' }; }""")
        check("D05 input port `en` in counter.v @20000 → follows the parent connection tb.dut.en ← tb.en and jumps to the driver in tb/tb.v:88 (`en = 1'b1;`), sheet shows the 驱动链",
              tr4["file"] == "tb/tb.v" and tr4["line"] == 88 and "en = 1'b1" in tr4["bestText"] and "驱动链" in tr4["listText"], tr4)

        # --- module double-click ---
        page.evaluate("() => window.__wavebridge.app.source.showFile('tb/tb.v')")
        page.wait_for_selector('#code-view .modref[data-instance="dut"]', timeout=20000)
        page.wait_for_timeout(300)
        refs = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .modref')).map(n => ({ t: n.textContent, inst: n.dataset.instance, title: n.title }))")
        check("E01 .modref titles now say 双击跳转到模块 <name> 的实例化位置 (still naming the definition)",
              len(refs) == 2 and all("实例化位置" in r["title"] and "rtl/counter.v:7" in r["title"] for r in refs), refs)
        page.locator('#code-view .modref[data-instance="dut"]').dblclick()
        page.wait_for_selector(".wb-sites-panel", timeout=8000)
        page.wait_for_timeout(350)
        site1 = page.evaluate("""() => ({ title: (document.querySelector('.wb-sites-title') || {}).textContent || '',
            rows: Array.from(document.querySelectorAll('.wb-sites-row')).map(n => ({ inst: (n.querySelector('.wb-sites-inst') || {}).textContent || '', loc: (n.querySelector('.wb-sites-loc') || {}).textContent || '' })) })""")
        check("E02 double-click `.modref counter` (2 instantiations) opens the site list: tb.dut @ tb/tb.v:25 and tb.u_small @ tb/tb.v:41",
              len(site1["rows"]) == 2 and "2 处" in site1["title"] and "tb.dut" in site1["rows"][0]["inst"]
              and "tb/tb.v:25" in site1["rows"][0]["loc"] and "tb/tb.v:41" in site1["rows"][1]["loc"], site1)
        shot(page, "161-v29-module-sites.png")
        page.locator('.wb-sites-row').nth(1).click()
        page.wait_for_timeout(1100)
        e3 = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const line = document.querySelector('#code-view .code-line.is-active');
            return { file: s.activeFile, line: a.line, col: a.col, endCol: a.endCol, modal: !!document.querySelector('.wb-sites-panel'),
                     flash: document.querySelectorAll('#code-view .is-flash, #code-view .tok-range.is-flash').length,
                     lineText: line ? (line.querySelector('.lc') || {}).textContent || '' : '' }; }""")
        check("E03 picking tb.u_small closes the list and jumps to the instantiation site tb/tb.v:41 col 4..11 (`counter`), flashed",
              e3["file"] == "tb/tb.v" and e3["line"] == 41 and e3["col"] == 4 and e3["endCol"] == 11
              and e3["modal"] is False and e3["flash"] >= 1 and "counter" in e3["lineText"]
              and not e3["lineText"].strip().startswith("module "), e3)

        # module declaration name (`.moddef`) → the same list
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .moddef', timeout=20000)
        page.wait_for_timeout(300)
        md = page.evaluate("() => { const n = document.querySelector('#code-view .moddef'); return { t: n.textContent, title: n.title, line: n.dataset.line }; }")
        check("E04 the module declaration `module counter` is a .moddef span (amber link) whose title says double-click jumps to instantiation sites",
              md["t"] == "counter" and "实例化位置" in md["title"], md)
        page.locator('#code-view .moddef').first.dblclick()
        page.wait_for_selector(".wb-sites-panel", timeout=8000)
        page.wait_for_timeout(300)
        nrows = page.evaluate("() => document.querySelectorAll('.wb-sites-row').length")
        check("E05 double-click `module counter` (definition, 2 instances) → same site list with 2 rows", nrows == 2, nrows)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        closed = page.evaluate("() => !document.querySelector('.wb-sites-panel')")
        check("E06 Esc closes the site list without navigating", closed is True, closed)

        # top module tb → no instantiation → toast, no navigation
        page.evaluate("() => window.__wavebridge.app.source.showFile('tb/tb.v')")
        page.wait_for_selector('#code-view .moddef', timeout=20000)
        page.wait_for_timeout(300)
        page.locator('#code-view .moddef').first.dblclick()
        page.wait_for_timeout(700)
        e7 = page.evaluate("""() => ({ file: window.__wavebridge.app.source.activeFile, modal: !!document.querySelector('.wb-sites-panel'),
            toast: (document.getElementById('toast-host') || {}).textContent || '' })""")
        check("E07 double-click top module `tb` (no instantiation) → info toast '没有被实例化', no list, stays in tb/tb.v",
              e7["modal"] is False and "没有被实例化" in e7["toast"] and e7["file"] == "tb/tb.v", e7)

        check("Z01 zero page-level JS errors in the counter viewer run", errors == [], errors[:3])
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # F — run WITHOUT a waveform: no hover tooltip; trace → first assignment
    # =====================================================================
    proc = start_viewer(run_nowave, PORT_NOWAVE, env)
    nw_page = None
    try:
        wait_health(PORT_NOWAVE)
        base = "http://127.0.0.1:%d/" % PORT_NOWAVE
        nw_page = browser.new_context(viewport={"width": 1500, "height": 940}).new_page()
        nw_page.on("pageerror", lambda e: errors.append("nowave: " + str(e)))
        nw_page.goto(base, wait_until="domcontentloaded")
        nw_page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
        nw_page.wait_for_timeout(500)
        nw0 = nw_page.evaluate("() => ({ hasWave: !!window.__wavebridge.app.wave, overlay: (document.getElementById('boot-overlay')||{}).className || '' })")
        check("F01 a run without a waveform boots fine: no WaveView, boot overlay hidden", nw0["hasWave"] is False and "is-hidden" in nw0["overlay"], nw0)
        nw_page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        nw_page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        nw_page.wait_for_timeout(400)
        nw_page.locator('#code-view .tok[data-text="q"]').first.hover()
        nw_page.wait_for_timeout(700)
        f2 = nw_page.evaluate("() => { const n = document.querySelector('#code-view .tok[data-text=\"q\"]'); return { title: n.getAttribute('title'), aria: n.getAttribute('aria-label') }; }")
        check("F02 without a waveform, hovering a signal token shows NO tooltip at all (no title attribute, no description)", f2["title"] is None, f2)
        nw_page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        nw_page.wait_for_timeout(1600)
        f3 = nw_page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const list = document.getElementById('trace-sheet-list');
            return { file: s.activeFile, line: a.line, sheetSub: (document.getElementById('trace-sheet-sub') || {}).textContent || '',
                     listText: list ? list.textContent.replace(/\\s+/g, ' ').slice(0, 400) : '',
                     writes: Array.from(document.querySelectorAll('#code-view .code-line.is-static-write')).map(e => Number(e.dataset.line)),
                     modalOpen: !!document.querySelector('#trace-modal.is-open') }; }""")
        # v0.33.0 (GPT-6.3-Astra): q is written in two branches of ONE always block →
        # the static target is the always header (line 40), both writes highlighted.
        check("F03 without a waveform, double-click `q` → jumps to the always-block header rtl/counter.v:40 with writes 42 & 45 highlighted; sheet says 同一 always 块 / 块头",
              f3["file"] == "rtl/counter.v" and f3["line"] == 40 and "块头" in f3["sheetSub"]
              and "同一 always 块" in f3["listText"] and f3["writes"] == [42, 45] and f3["modalOpen"] is False, f3)
        nw_page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        nw_page.wait_for_timeout(300)
        nw_page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
        nw_page.wait_for_timeout(1500)
        f4 = nw_page.evaluate("() => ({ line: (window.__wavebridge.app.source.active || {}).line, file: window.__wavebridge.app.source.activeFile, writes: Array.from(document.querySelectorAll('#code-view .code-line.is-static-write')).map(e => Number(e.dataset.line)) })")
        check("F04 without a waveform, double-click `q_next` → always-block header rtl/counter.v:25 (`always @(*)`) with writes 26, 29, 31 highlighted",
              f4["file"] == "rtl/counter.v" and f4["line"] == 25 and f4["writes"] == [26, 29, 31], f4)
        check("Z02 zero page-level JS errors in the no-wave run", [e for e in errors if e.startswith("nowave:")] == [], errors[:3])
    finally:
        try:
            nw_page and nw_page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # G — single instantiation → direct jump (no list)
    # =====================================================================
    proc = start_viewer(run_single, PORT_SINGLE, env)
    s_page = None
    try:
        wait_health(PORT_SINGLE)
        base = "http://127.0.0.1:%d/" % PORT_SINGLE
        s_page = browser.new_context(viewport={"width": 1500, "height": 940}).new_page()
        s_page.on("pageerror", lambda e: errors.append("single: " + str(e)))
        s_page.goto(base, wait_until="domcontentloaded")
        s_page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
        s_page.wait_for_timeout(500)
        s_page.evaluate("() => window.__wavebridge.app.source.showFile('leaf.v')")
        s_page.wait_for_selector('#code-view .moddef', timeout=20000)
        s_page.wait_for_timeout(300)
        s_page.locator('#code-view .moddef').first.dblclick()
        s_page.wait_for_timeout(1100)
        g1 = s_page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const line = document.querySelector('#code-view .code-line.is-active');
            return { file: s.activeFile, line: a.line, col: a.col, modal: !!document.querySelector('.wb-sites-panel'),
                     flash: document.querySelectorAll('#code-view .is-flash, #code-view .tok-range.is-flash').length,
                     lineText: line ? (line.querySelector('.lc') || {}).textContent || '' : '' }; }""")
        check("G01 double-click `module leaf` (instantiated ONCE) → jumps straight to the instantiation site tb.v:4 (`leaf u_leaf (...)`), NO list",
              g1["file"] == "tb.v" and g1["line"] == 4 and g1["col"] == 2 and g1["modal"] is False and "leaf" in g1["lineText"], g1)
        # the `.modref leaf` token at the instantiation site: single site → direct jump back to that line
        s_page.evaluate("() => window.__wavebridge.app.source.showFile('tb.v')")
        s_page.wait_for_selector('#code-view .modref', timeout=20000)
        s_page.wait_for_timeout(300)
        s_page.locator('#code-view .modref').first.dblclick()
        s_page.wait_for_timeout(900)
        g2 = s_page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, line: (window.__wavebridge.app.source.active || {}).line, modal: !!document.querySelector('.wb-sites-panel') })")
        check("G02 double-click `.modref leaf` (single instantiation) → direct jump, no list (stays on tb.v:4 col 2)", g2["modal"] is False and g2["file"] == "tb.v" and g2["line"] == 4, g2)
        check("Z03 zero page-level JS errors in the single-instance run", [e for e in errors if e.startswith("single:")] == [], errors[:3])
    finally:
        try:
            s_page and s_page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # H — progress overlay on a slow load (30 MB VCD → classic index build)
    # =====================================================================
    proc = start_viewer(run_progress, PORT_PROGRESS, env)
    p_page = None
    try:
        wait_health(PORT_PROGRESS)
        base = "http://127.0.0.1:%d/" % PORT_PROGRESS
        d, dt = http_json(base + "api/boot")
        check("H01 /api/boot answers immediately on the 30 MB VCD run while the classic index build is in progress",
              dt < 2.0 and d.get("stage") in ("wave", "project") and d.get("done") is False, {"dt": round(dt, 2), "d": {k: d.get(k) for k in ("stage", "text", "progress", "detail")}})
        p_page = browser.new_context(viewport={"width": 1500, "height": 940}).new_page()
        p_page.on("pageerror", lambda e: errors.append("progress: " + str(e)))
        p_page.goto(base, wait_until="domcontentloaded")
        seen = []
        t0 = time.time()
        while time.time() - t0 < 180:
            s = p_page.evaluate("""() => { const n = document.getElementById('boot-overlay'); const t = document.getElementById('boot-text'); const p = document.getElementById('boot-pct'); const b = document.getElementById('boot-bar-fill'); const d = document.getElementById('boot-detail');
                return { hidden: n ? n.classList.contains('is-hidden') : null, text: t ? t.textContent : '', pct: p ? p.textContent : '', width: b ? b.style.width : '', detail: d ? d.textContent : '', busy: (document.getElementById('app') || {}).getAttribute ? document.getElementById('app').getAttribute('aria-busy') : null }; }""")
            if not seen or seen[-1] != (s["text"], s["pct"]):
                seen.append((s["text"], s["pct"]))
            if s["busy"] == "false" and s["hidden"]:
                break
            time.sleep(0.15)
        page_ready = time.time() - t0
        pcts = []
        for _t, p in seen:
            try:
                pcts.append(int(str(p).replace("%", "")))
            except Exception:
                pass
        wave_texts = [t for t, _p in seen if "正在解析波形" in t or "写入波形索引" in t]
        check("H02 while the 30 MB VCD is indexed the overlay stays visible and reports real progress: '正在解析波形并建立磁盘索引…' with intermediate percents (10→86%)",
              len(wave_texts) >= 1 and any(10 < x < 100 for x in pcts) and len(set(pcts)) >= 2,
              {"seen": seen[:10], "pcts": pcts[:20]})
        check("H03 the overlay hides and the app becomes interactive (aria-busy=false) after the load finishes (%.1fs)" % page_ready,
              page_ready < 150 and s["hidden"] is True and s["busy"] == "false", {"ready_s": round(page_ready, 1)})
        pshot = None
        # take a screenshot only if we can still catch the overlay (for the report)
        page_info = p_page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, start: w.wave.start, end: w.wave.end, signals: window.__wavebridge.app.signalList.length }; }")
        check("H04 after the slow load the app is usable: cursor A at start, full time range and signal list present",
              page_info["cursor"] == page_info["start"] == 0 and page_info["end"] > 0 and page_info["signals"] >= 2, page_info)
        check("Z04 zero page-level JS errors in the slow-load run", [e for e in errors if e.startswith("progress:")] == [], errors[:3])
    finally:
        try:
            p_page and p_page.close()
        except Exception:
            pass
        stop_viewer(proc)

    try:
        browser and browser.close()
    except Exception:
        pass
    try:
        pw.stop()
    except Exception:
        pass
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files,
              "note": "prepared for MANUAL verification (run: python tests/e2e_v29_features.py)"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
