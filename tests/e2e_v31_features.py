# -*- coding: utf-8 -*-
"""v0.31.0 E2E: source navigation history (←/→), immediate progress overlay,
trace landing on the connection line (not the instance header), 关闭波形.

Run:  python tests/e2e_v31_features.py [--shots DIR] [--report FILE] [--headed]

Covers:
  H (history)  : buttons exist in the source toolbar and start disabled;
                 trace q @55000 → line 45, history = [16, 45]; ← → line 16; → → 45;
                 Alt+← → 16; cross-file jump (module list → tb.v:41) then ←
                 returns to counter.v; disabling at the ends.
  O (overlay)  : the switch overlay shows immediately (before the POST returns)
                 when applying a project change; `/api/project/update` with
                 payload:false returns fast without "session".
  C (close)    : 关闭波形 → reload → no wave, wave_closed, 「已关闭波形」 empty
                 state with 「打开波形文件…」; run.json untouched on disk;
                 loadPath(wave.vcd) → wave back (40 signals), close button back.
  T (trace)    : `.p(1'b0)` constant binding → jumps to the `.p(1'b0)` connection
                 line (not `leaf u_c(` header), sheet says 常量;
                 `.n(~a)` expression follows `a` → lands `assign a = d;`.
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v31_features_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT_COUNTER = 8811
PORT_CONN = 8812

_DEFS_V = '`define HAVE_EXTRA 1\n'
_M_V = """\
`include "defs.v"
module leaf (
    input  wire p,
    input  wire n,
    output wire y
);
    assign y = p & n;
endmodule

module top (
    input  wire clk,
    input  wire d,
    output wire y,
    output wire z,
    output wire w
);
    wire a;
    assign a = d;
    leaf u_leaf(.p(a), .n(~a), .y(y));
    leaf u_c(
        .p(1'b0),
        .n(d),
        .y(z)
    );
    assign w = a;
`ifdef HAVE_EXTRA
    leaf u_extra(.p(d), .n(d), .y());
`endif
endmodule
"""
_TB_V = """\
module tb;
    reg clk, d;
    wire y, z, w;
    top dut(.clk(clk), .d(d), .y(y), .z(z), .w(w));
endmodule
"""
_VCD = """\
$date
\tv31
$end
$version
\tv31
$end
$timescale
\t1ns
$end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clk $end
$var wire 1 " d $end
$var wire 1 # a $end
$var wire 1 $ y $end
$var wire 1 % z $end
$var wire 1 & w $end
$scope module u_leaf $end
$var wire 1 ( p $end
$var wire 1 ) n $end
$var wire 1 * y $end
$upscope $end
$scope module u_c $end
$var wire 1 + p $end
$var wire 1 , n $end
$var wire 1 - y $end
$upscope $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
0#
0$
0%
0&
0(
1)
0*
0+
0,
1-
$end
#10
1"
1#
0$
0%
1&
1(
0)
0*
0+
1,
1-
"""


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def http_json(url, timeout=120, data=None):
    t = time.time()
    req = urllib.request.Request(url, data=(json.dumps(data).encode("utf-8") if data is not None else None),
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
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
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v31_%d.log" % port), "wb")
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


def make_counter_run(tmp: Path) -> Path:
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


def make_conn_run(tmp: Path) -> Path:
    proj = tmp / "connproj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "tb").mkdir(parents=True)
    (proj / "rtl" / "defs.v").write_text(_DEFS_V, encoding="utf-8")
    (proj / "rtl" / "m.v").write_text(_M_V, encoding="utf-8")
    (proj / "tb" / "tb.v").write_text(_TB_V, encoding="utf-8")
    run_dir = tmp / "run_conn"
    run_dir.mkdir()
    (run_dir / "wave.vcd").write_text(_VCD, encoding="utf-8")
    run = {"schema": 2, "run_id": "conn", "project": "conn", "project_dir": str(proj),
           "run_dir": str(run_dir), "top": "tb", "via": "native", "waveform": "vcd",
           "wave_file": "wave.vcd", "status": "passed",
           "sources": [{"path": "rtl/m.v", "language": "verilog"}, {"path": "tb/tb.v", "language": "verilog"}],
           "defines": ["HAVE_EXTRA"]}
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def wait_ready(page, want_wave=True, timeout=90000):
    end = time.time() + timeout / 1000
    while time.time() < end:
        try:
            st = page.evaluate("""() => { const w=window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.session;
                return {sess: !!w, wave: !!(w && w.wave), closed: !!(w && w.wave_closed),
                        busy: document.querySelector('#app') ? document.querySelector('#app').getAttribute('aria-busy') : null}; }""")
        except Exception:
            page.wait_for_timeout(200)
            continue
        if st["sess"] and st["wave"] == want_wave and st["busy"] == "false":
            return st
        page.wait_for_timeout(150)
    return None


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

    tmp = Path(tempfile.mkdtemp(prefix="wb_v31_e2e_"))
    run_counter = make_counter_run(tmp)
    run_conn = make_conn_run(tmp)
    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "storecache")

    pw = sync_playwright().start()
    chrome = find_chrome()
    browser = pw.chromium.launch(headless=not args.headed, executable_path=chrome) if chrome else pw.chromium.launch(headless=not args.headed)

    # =====================================================================
    # H / O / C — counter run
    # =====================================================================
    proc = start_viewer(run_counter, PORT_COUNTER, env)
    page = None
    try:
        h = wait_health(PORT_COUNTER)
        base = "http://127.0.0.1:%d/" % PORT_COUNTER
        check("V01 viewer (counter) starts with v0.31.0", h and h.get("version") in ("0.31.0", "0.32.0", "0.33.0", "0.34.0", "0.35.0", "0.36.0", "0.36.1"), h)
        ctx = browser.new_context(viewport={"width": 1500, "height": 950})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append("counter: " + str(e)))
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page, True)
        page.wait_for_timeout(700)

        # ---- H: history buttons -----------------------------------------
        hb = page.evaluate("""() => { const b=document.querySelector('#btn-source-back'), f=document.querySelector('#btn-source-forward');
            const tools=b && b.closest('.panel-tools'); return {b:!!b, f:!!f, bd:b&&b.disabled, fd:f&&f.disabled, inTools:!!tools,
            srcIdx: tools ? Array.from(tools.children).indexOf(b) : -1, svg:b?b.querySelectorAll('svg').length:0}; }""")
        check("H01 source toolbar has ← / → history buttons (before 源文件) and both start disabled",
              hb["b"] and hb["f"] and hb["bd"] and hb["fd"] and hb["inTools"] and hb["srcIdx"] == 0 and hb["svg"] >= 1, hb)

        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(500)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(55000, 'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(300)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(700)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_function("""() => { const l=document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 45; }""", timeout=20000)
        page.wait_for_timeout(500)
        a1 = page.evaluate("""() => { const s=window.__wavebridge.app.source, b=document.querySelector('#btn-source-back'), f=document.querySelector('#btn-source-forward');
            return {lines:s.hist.entries.map(e=>e.line), cursor:s.hist.cursor, bd:b.disabled, fd:f.disabled, bt:b.title, ft:f.title}; }""")
        check("H02 trace q@55000 → line 45; history records [16 (clicked token), 45]; ← enabled, → disabled; tooltip shows 第 2 / 2 步",
              a1["lines"] == [16, 45] and a1["cursor"] == 1 and a1["bd"] is False and a1["fd"] is True
              and "第 2 / 2 步" in a1["bt"] and "第 2 / 2 步" in (a1["ft"] or ""), a1)
        shot(page, "v31-01-trace-history.png")
        page.locator("#btn-source-back").click()
        page.wait_for_function("""() => { const l=document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 16; }""", timeout=8000)
        page.wait_for_timeout(400)
        a2 = page.evaluate("""() => { const s=window.__wavebridge.app.source, b=document.querySelector('#btn-source-back'), f=document.querySelector('#btn-source-forward');
            return {cursor:s.hist.cursor, bd:b.disabled, fd:f.disabled}; }""")
        check("H03 ← returns to the clicked token line 16; ← disabled at start, → enabled",
              a2["cursor"] == 0 and a2["bd"] is True and a2["fd"] is False, a2)
        page.locator("#btn-source-forward").click()
        page.wait_for_function("""() => { const l=document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 45; }""", timeout=8000)
        page.wait_for_timeout(300)
        check("H04 → goes forward again to line 45", True)
        page.keyboard.press("Alt+ArrowLeft")
        page.wait_for_function("""() => { const l=document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 16; }""", timeout=8000)
        check("H05 Alt+← also navigates back to line 16", True)
        shot(page, "v31-02-history-back.png")

        # cross-file: module name jump (counter → tb.v:41) → ← returns to counter.v
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(500)
        page.locator('#code-view .moddef').first.dblclick()
        page.wait_for_selector(".wb-sites-row", timeout=8000)
        page.locator(".wb-sites-row", has_text="tb.u_small").first.click()
        page.wait_for_function("""() => { const l=document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 41 && window.__wavebridge.app.source.activeFile === 'tb/tb.v'; }""", timeout=10000)
        page.wait_for_timeout(400)
        h3 = page.evaluate("""() => { const s=window.__wavebridge.app.source; return {file:s.activeFile, lines:s.hist.entries.map(e=>e.file+':'+e.line), cursor:s.hist.cursor}; }""")
        page.locator("#btn-source-back").click()
        page.wait_for_function("""() => window.__wavebridge.app.source.activeFile === 'rtl/counter.v'""", timeout=8000)
        page.wait_for_timeout(400)
        h4 = page.evaluate("""() => { const s=window.__wavebridge.app.source; return {file:s.activeFile, cursor:s.hist.cursor}; }""")
        check("H06 cross-file module-site jump is recorded (tb/tb.v:41) and ← returns to rtl/counter.v",
              h3["file"] == "tb/tb.v" and h3["lines"][-1] == "tb/tb.v:41" and h4["file"] == "rtl/counter.v", {"jump": h3, "back": h4})

        # ---- O: immediate overlay + payload:false ------------------------
        ov_src = page.evaluate("() => ({show: typeof window.__wbShowSwitchOverlay, hide: typeof window.__wbHideSwitchOverlay})")
        page.evaluate("() => window.__wbShowSwitchOverlay('正在应用项目设置…', '测试')")
        page.wait_for_timeout(120)
        ov1 = page.evaluate("""() => { const o=document.querySelector('#boot-overlay'); return {hidden:o.classList.contains('is-hidden'), title:(document.querySelector('#boot-title')||{}).textContent, text:(document.querySelector('#boot-text')||{}).textContent, pct:(document.querySelector('#boot-pct')||{}).textContent}; }""")
        page.evaluate("() => window.__wbHideSwitchOverlay()")
        page.wait_for_timeout(400)
        ov2 = page.evaluate("() => document.querySelector('#boot-overlay').classList.contains('is-hidden')")
        check("O01 switch overlay can be shown immediately / hidden again (pre-POST feedback)",
              ov_src["show"] == "function" and ov1["hidden"] is False and "正在应用项目设置" in ov1["title"] and "测试" in ov1["text"] and ov2 is True, {"src": ov_src, "ov": ov1, "hidden2": ov2})

        # real UI path with a slow POST: delay /api/project/update by 900 ms *inside
        # the page's fetch* (non-blocking, so the browser paints the overlay) →
        # the overlay must be visible during the pending POST.
        page.evaluate("""() => { const of = window.fetch; window.__origFetch = of;
            window.fetch = async (input, init) => { if (String(input).includes('/api/project/update')) await new Promise(r => setTimeout(r, 900)); return of(input, init); }; }""")
        page.evaluate("() => window.__wavebridge.project.open()")
        page.wait_for_selector("#pm-wave", timeout=8000)
        page.wait_for_timeout(300)
        cur_wave = page.locator("#pm-wave").input_value()
        page.evaluate("() => { window.__ovSamples = []; window.__ovT0 = performance.now(); window.__ovTimer = setInterval(() => { const o = document.querySelector('#boot-overlay'); if (o) window.__ovSamples.push({t: Math.round(performance.now() - window.__ovT0), hidden: o.classList.contains('is-hidden'), title: (document.querySelector('#boot-title')||{}).textContent}); }, 20); }")
        page.locator("#pm-wave-apply").click()
        page.wait_for_timeout(350)
        samples = page.evaluate("() => window.__ovSamples || []")
        visible_early = [s for s in samples if s["hidden"] is False and s["t"] <= 350]
        ov3 = visible_early[0] if visible_early else None
        check("O02 clicking 应用波形 shows the overlay BEFORE the slow POST returns (visible within ~350 ms, while the POST is still pending)",
              bool(visible_early) and "正在应用项目设置" in (ov3 or {}).get("title", ""), {"samples": samples[:14], "wave": cur_wave})
        shot(page, "v31-03-switch-overlay.png")
        wait_ready(page, True, timeout=60000)
        page.wait_for_timeout(700)
        check("O03 after the reload the app is ready again with the wave loaded and the overlay hidden",
              page.evaluate("""() => ({wave: !!window.__wavebridge.app.session.wave, ov: document.querySelector('#boot-overlay').classList.contains('is-hidden')})""") == {"wave": True, "ov": True})
        # API contract: payload:false → no session, fast
        r_fast, dt_fast = http_json(base + "api/project/update", data={"wave_file": str(run_counter / "wave.vcd"), "payload": False})
        check("O04 POST /api/project/update with payload:false returns fast without building 'session'",
              r_fast.get("ok") is True and r_fast.get("reload") is True and "session" not in r_fast and dt_fast < 4.0,
              {"dt": round(dt_fast, 2), "keys": list(r_fast)[:8]})
        # restore the page for the close-wave flow
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page, True)
        page.wait_for_timeout(600)

        # ---- C: 关闭波形 --------------------------------------------------
        run_json_before = (run_counter / "run.json").read_text(encoding="utf-8")
        vis = page.evaluate("""() => { const b=document.querySelector('#btn-close-wave'); return b ? {text:b.textContent, hidden:b.hidden, w:Math.round(b.getBoundingClientRect().width)} : null; }""")
        check("C01 关闭波形 button is visible in the wave toolbar when a wave is loaded", vis and vis["hidden"] is False and "关闭波形" in vis["text"] and vis["w"] > 20, vis)
        page.locator("#btn-close-wave").click()
        wait_ready(page, False)
        page.wait_for_timeout(700)
        c1 = page.evaluate("""() => ({wave: !!window.__wavebridge.app.session.wave, closed: !!window.__wavebridge.app.session.wave_closed,
            title: (document.querySelector('#wave-empty .empty-title')||{}).textContent,
            sub: (document.querySelector('#wave-empty .empty-sub')||{}).innerText,
            openBtn: !!document.querySelector('#btn-open-wave') && !!document.querySelector('#btn-open-wave').offsetParent,
            closeHidden: document.querySelector('#btn-close-wave').hidden,
            sigs: window.__wavebridge.app.signalList.length})""")
        check("C02 关闭波形 → session has no wave (wave_closed=true), 「已关闭波形」 empty state with 打开波形文件… and 项目设置…; 关闭波形 button hidden",
              c1["wave"] is False and c1["closed"] is True and "已关闭波形" in c1["title"] and c1["openBtn"] is True
              and "打开波形文件…" in c1["sub"] and "项目设置…" in c1["sub"] and c1["closeHidden"] is True and c1["sigs"] == 0, c1)
        shot(page, "v31-04-wave-closed.png")
        check("C03 run.json on disk is untouched by 关闭波形 (file only detached in memory)",
              (run_counter / "run.json").read_text(encoding="utf-8") == run_json_before and (run_counter / "wave.vcd").is_file())

        # load another wave file (same path here) → wave is back.  Delay the
        # POST in-page by 700 ms so we can sample the overlay while it is pending.
        page.evaluate("""() => { const of = window.fetch; window.fetch = async (input, init) => { if (String(input).includes('/api/project/update')) await new Promise(r => setTimeout(r, 700)); return of(input, init); }; }""")
        t0 = time.time()
        page.evaluate("(p) => { window.__wavebridge.waveCtl.loadPath(p); }", str(run_counter / "wave.vcd"))
        page.wait_for_timeout(150)
        ov4 = page.evaluate("""() => { const o=document.querySelector('#boot-overlay'); return {hidden:o.classList.contains('is-hidden'), title:(document.querySelector('#boot-title')||{}).textContent, text:(document.querySelector('#boot-text')||{}).textContent}; }""")
        st = wait_ready(page, True, timeout=90000)
        page.wait_for_timeout(700)
        c4 = page.evaluate("""() => ({wave: !!window.__wavebridge.app.session.wave, closed: !!window.__wavebridge.app.session.wave_closed,
            sigs: window.__wavebridge.app.signalList.length, closeHidden: document.querySelector('#btn-close-wave').hidden,
            ovHidden: document.querySelector('#boot-overlay').classList.contains('is-hidden'), hasOpen: !!document.querySelector('#btn-open-wave')})""")
        check("C04 加载新波形（loadPath → /api/project/update payload:false）：wave back (40 signals), closed=false, 关闭波形 visible again, overlay hidden",
              st is not None and c4["wave"] is True and c4["closed"] is False and c4["sigs"] == 40 and c4["closeHidden"] is False
              and c4["ovHidden"] is True and c4["hasOpen"] is False, {"elapsed": round(time.time() - t0, 1), "c4": c4})
        check("C05 loading a new wave shows the progress overlay immediately (within 150 ms of the request)",
              ov4["hidden"] is False and ("正在载入波形" in ov4["title"] or "正在应用" in ov4["title"]), ov4)

        check("Z01 zero page-level JS errors in the counter run (history / overlay / close-wave)", [e for e in errors if e.startswith("counter:")] == [], errors[:3])
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # T — connection-line trace on the synthetic run
    # =====================================================================
    proc = start_viewer(run_conn, PORT_CONN, env)
    page = None
    try:
        h = wait_health(PORT_CONN)
        base = "http://127.0.0.1:%d/" % PORT_CONN
        ctx = browser.new_context(viewport={"width": 1500, "height": 950})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append("conn: " + str(e)))
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page, True)
        page.wait_for_timeout(700)

        def trace_token(text, file, tick, sigpath):
            page.evaluate("() => { const w=window.__wavebridge.app.wave; if (w && w.rows.length) { w.rows.slice().forEach(r => w.removeRow(r.id)); } }")
            page.wait_for_timeout(250)
            page.evaluate("(p) => { const w=window.__wavebridge.app.wave; w.setCursor(%d, 'a'); }" % tick)
            page.wait_for_timeout(200)
            page.evaluate("(f) => window.__wavebridge.app.source.showFile(f)", file)
            page.wait_for_timeout(700)
            page.locator('#code-view .tok[data-text="%s"]' % text).first.dblclick()
            page.wait_for_timeout(2500)
            return page.evaluate("""() => { const s=window.__wavebridge.app.source; const l=document.querySelector('#code-view .code-line.is-active');
                const tr=document.querySelector('#code-view .tok.is-flash'); const st=document.querySelector('#trace-sheet-list .tsheet-status');
                return {file:s.activeFile, line:l?Number(l.dataset.line):null, flash:tr?tr.textContent:null,
                        lineText:l?(l.innerText||'').trim():'', status:st?st.innerText.replace(/\\s+/g,' ').trim():'',
                        cards:document.querySelectorAll('#trace-sheet-list .tsrc').length,
                        summary:(document.querySelector('.tsheet-summary')||{}).innerText||''}; }""")

        # T1: constant binding: tb.dut.u_c.p — dblclick `p` in leaf module (`.p(1'b0)` connection)
        # the leaf module source is rtl/m.v (shared by u_leaf / u_c) → context matters; use the
        # waveform row double-click route via traceDataAt(signalPath) which is instance-aware.
        r = page.evaluate("""async () => { const s=window.__wavebridge.app.source; await s.showFile('rtl/m.v');
            const res = await s.traceDataAt({text:'p', file:'rtl/m.v', tick:10, signalPath:'tb.dut.u_c.p', openModal:false});
            await new Promise(r => setTimeout(r, 400));
            const l=document.querySelector('#code-view .code-line.is-active'); const st=document.querySelector('#trace-sheet-list .tsheet-status');
            return {best: res && res.best, line: l?Number(l.dataset.line):null, lineText:l?(l.innerText||'').trim():'',
                    cards:document.querySelectorAll('#trace-sheet-list .tsrc').length, status: st?st.innerText.replace(/\\s+/g,' ').trim():'',
                    titles: Array.from(document.querySelectorAll('#trace-sheet-list .tsrc')).map(n => n.title || '').join(' | ')}; }""")
        lines = _M_V.split("\n")
        ln_c = next(i for i, l in enumerate(lines, 1) if "u_c(" in l)
        ln_cp = next(i for i, l in enumerate(lines, 1) if ".p(1'b0)" in l)
        check("T01 constant binding `.p(1'b0)` jumps to the connection LINE (not the `leaf u_c(` instance header)",
              ln_cp != ln_c and r["line"] == ln_cp and ".p(1'b0)" in r["lineText"] and "leaf u_c(" not in r["lineText"],
              {"line": r["line"], "want": ln_cp, "header": ln_c, "text": r["lineText"][-80:], "best": r["best"]})
        check("T02 sheet row hover title says 父实例常量驱动 (not an assignment) with the constant expression 1'b0",
              "常量" in (r["titles"] or "") and "1'b0" in (r["titles"] or ""), {"titles": (r["titles"] or "")[:300], "status": r["status"]})
        shot(page, "v31-05-const-binding.png")

        # T3: expression connection `.n(~a)` → follows a → `assign a = d;`
        r2 = page.evaluate("""async () => { const s=window.__wavebridge.app.source; await s.showFile('rtl/m.v');
            const res = await s.traceDataAt({text:'n', file:'rtl/m.v', tick:10, signalPath:'tb.dut.u_leaf.n', openModal:false});
            await new Promise(r => setTimeout(r, 400));
            const l=document.querySelector('#code-view .code-line.is-active');
            const st=document.querySelector('#trace-sheet-list .tsheet-status');
            return {line: l?Number(l.dataset.line):null, lineText:l?(l.innerText||'').trim():'', status: st?st.innerText.replace(/\\s+/g,' ').trim():'',
                    chain: (document.querySelector('.tsheet-chain')||{}).innerText||''}; }""")
        ln_assign = next(i for i, l in enumerate(lines, 1) if l.strip() == "assign a = d;")
        check("T03 expression connection `.n(~a)` follows the changing identifier `a` to its driver `assign a = d;`",
              r2["line"] == ln_assign and "assign a = d" in r2["lineText"], {"line": r2["line"], "want": ln_assign, "text": r2["lineText"][:80]})
        check("T04 the sheet shows the expression hop (驱动链 mentions ~a → tb.dut.a)",
              "~a" in (r2["chain"] or "") and "tb.dut.a" in (r2["chain"] or ""), {"chain": (r2["chain"] or "")[:200], "status": r2["status"]})
        shot(page, "v31-06-expr-follow.png")
        check("Z02 zero page-level JS errors in the conn run (const/expression trace)", [e for e in errors if e.startswith("conn:")] == [], errors[:3])
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    try:
        browser.close()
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
              "note": "v0.31.0: history buttons / immediate overlay / connection-line trace / close-wave"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
