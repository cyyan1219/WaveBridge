# -*- coding: utf-8 -*-
"""v0.32.0 E2E: static-first (instant) jump + waveform refinement, memory fixes.

Run:  python tests/e2e_v32_features.py [--shots DIR] [--report FILE] [--headed]

Checks:
  V01 viewer starts with v0.32.0
  S01 counter: double-click q @55000 → the FIRST visible jump is the static
      answer (v0.33.0: q is written in one always block → the block header
      line 40, < ~500 ms, before the dynamic answer is used); the dynamic replay
      then refines to the executed else branch (line 45); history stays [16, 45];
      sheet ends in the dynamic verdict.
  S02 the network order is STATIC first, then FULL (full trace is NOT on the jump path).
  S03 simulated slow dynamic refinement (FULL delayed 1.6 s in-page): the static
      jump (42) stays; the late dynamic result does NOT steal the viewport; the
      sheet shows 「跳到实际执行的赋值」 and clicking it moves to 45 (history replaced).
  S04 no-waveform run: double-click q → always-block header line 40 (static)
      with only a static request (no FULL request at all) and no pending /
      extraction toast; all writes (42, 45) are highlighted in the code view.
  S05 tiny lazy-threshold run (WAVEBRIDGE_LAZY_VCD_MIN=100): two-phase still ends
      at 45 with history [16, 45] and zero JS errors (pending poll path works).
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v32_features_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8851
PORT_NOWAVE = 8852
PORT_LAZY = 8853


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def wait_health(port, timeout=90):
    base = "http://127.0.0.1:%d/" % port
    for _ in range(int(timeout / 0.2)):
        try:
            with urllib.request.urlopen(base + "api/health", timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def start_viewer(run_dir, port, env):
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v32_%d.log" % port), "wb")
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


def make_counter_run(tmp: Path, name="counter") -> Path:
    src = ROOT / "examples" / "counter"
    dst = tmp / name
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp / ("run_" + name)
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
    run_dir = tmp / "run_nowave"
    run_dir.mkdir()
    src = tmp / "counter"
    run = json.loads((ROOT / "examples" / "counter" / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(src)
    run["run_dir"] = str(run_dir)
    run["wave_file"] = ""
    run["waveform"] = ""
    run["wave_error"] = "本次运行没有产生波形"
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def wait_ready(page, timeout=90000):
    end = time.time() + timeout / 1000
    while time.time() < end:
        try:
            st = page.evaluate("""() => { const w=window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.session;
                return {sess: !!w, busy: document.querySelector('#app') ? document.querySelector('#app').getAttribute('aria-busy') : null}; }""")
        except Exception:
            page.wait_for_timeout(200)
            continue
        if st["sess"] and st["busy"] == "false":
            return st
        page.wait_for_timeout(150)
    return None


INSTR = """() => {
  window.__t = {marks: [], t0: 0};
  const of = window.fetch;
  window.fetch = async (input, init) => {
    const u = String(input);
    const t = performance.now();
    try {
      const r = await of(input, init);
      let kind = '';
      if (u.includes('/api/trace-data')) kind = /[?&]mode=static/.test(u) ? 'STATIC' : 'FULL';
      if (kind) window.__t.marks.push({u: kind, ms: Math.round(performance.now() - t)});
      return r;
    } catch (e) { throw e; }
  };
  window.__t.t0 = performance.now();
  window.__lines = [];
  window.__iv = setInterval(() => {
    const l = document.querySelector('#code-view .code-line.is-active');
    window.__lines.push({t: Math.round(performance.now() - window.__t.t0), line: l ? Number(l.dataset.line) : null});
  }, 8);
}"""


def collect(page):
    return page.evaluate("""() => { clearInterval(window.__iv); const s=window.__wavebridge.app.source; const l=document.querySelector('#code-view .code-line.is-active');
        const st=document.querySelector('#trace-sheet-list .tsheet-status');
        return {marks: window.__t.marks,
                seq: window.__lines.filter((x,i,a)=> i===0 || x.line !== a[i-1].line).slice(0,10),
                line: l ? Number(l.dataset.line) : null,
                hist: s.hist.entries.map(e=>e.line), cursor: s.hist.cursor,
                status: st ? st.innerText.replace(/\\s+/g,' ').slice(0,140) : '',
                cards: document.querySelectorAll('#trace-sheet-list .tsrc').length,
                refineBtn: !!document.querySelector('.tsheet-apply-refine')}; }""")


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

    tmp = Path(tempfile.mkdtemp(prefix="wb_v32_e2e_"))
    run_counter = make_counter_run(tmp)
    run_nowave = make_nowave_run(tmp)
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

    def open_page(port):
        ctx = browser.new_context(viewport={"width": 1500, "height": 950})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append("p%d: %s" % (port, e)))
        page.goto("http://127.0.0.1:%d/" % port, wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_timeout(700)
        return page

    def prep_counter(page):
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(400)
        page.evaluate("() => { const w=window.__wavebridge.app.wave; w.setCursor(55000,'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(300)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(500)

    # =====================================================================
    # S01 / S02 / S03 — counter run
    # =====================================================================
    proc = start_viewer(run_counter, PORT, env)
    page = None
    try:
        assert wait_health(PORT), "counter viewer did not start"
        page = open_page(PORT)
        ver = page.evaluate("() => (document.getElementById('app-version')||{}).textContent")
        check("V01 viewer starts with v0.32.0+", ver in ("v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1"), ver)
        prep_counter(page)

        page.evaluate(INSTR)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1800)
        r = collect(page)
        first = next((s for s in r["seq"] if s["line"]), None)
        check("S01 double-click q @55000: the FIRST jump is the static always-block header (line 40) quickly (~<500 ms), then the waveform replay refines it to the executed else branch (line 45)",
              first is not None and first["line"] == 40 and first["t"] <= 600
              and r["line"] == 45 and r["hist"] == [16, 45] and r["cursor"] == 1, r)
        check("S01b the sheet ends in the dynamic verdict (inferred, RHS 4) with 2 source rows (45 最近变化 + 42)",
              "推断（波形回放）" in r["status"] and r["cards"] == 2, {"status": r["status"], "cards": r["cards"]})
        kinds = [m["u"] for m in r["marks"]]
        st_i = kinds.index("STATIC") if "STATIC" in kinds else -1
        fu_i = kinds.index("FULL") if "FULL" in kinds else -1
        check("S02 network order is STATIC first, then FULL (the waveform trace is not on the jump path)",
              st_i == 0 and fu_i == 1 and r["marks"][0]["ms"] < 200, r["marks"][:4])
        shot(page, "v32-01-static-first-then-refine.png")

        # ---- S03: delayed dynamic answer must NOT steal the viewport ------
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(400)
        page.evaluate("() => { const of = window.fetch; window.fetch = async (input, init) => { const u = String(input); if (u.includes('/api/trace-data') && !/[?&]mode=static/.test(u)) await new Promise(r => setTimeout(r, 1600)); return of(input, init); }; }")
        page.evaluate(INSTR)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(700)
        mid = collect(page)
        page.wait_for_timeout(1800)          # the delayed FULL has arrived by now
        late = collect(page)
        check("S03 delayed dynamic refinement (FULL +1.6 s): static jump stays on the always-block header (line 40) after 700 ms AND after the late FULL arrives (no viewport stealing)",
              mid["line"] == 40 and late["line"] == 40 and late["refineBtn"] is True, {"mid": mid, "late": late})
        rtext = page.evaluate("() => (document.querySelector('.tsheet-refine')||{}).innerText || ''")
        check("S03b the sheet offers 「跳到实际执行的赋值」 and reports the dynamic target (line 45)",
              late["refineBtn"] is True and "45" in rtext and "跳到实际执行的赋值" in rtext, {"refine": rtext[:200], "btn": late["refineBtn"]})
        shot(page, "v32-02-slow-refine-button.png")
        page.locator(".tsheet-apply-refine").click()
        page.wait_for_timeout(900)
        fin = collect(page)
        check("S03c clicking 跳到实际执行的赋值 moves to line 45 and replaces the history entry → ← still returns to the clicked token (…, 16, 45)",
              fin["line"] == 45 and fin["hist"][-2:] == [16, 45] and fin["cursor"] == len(fin["hist"]) - 1, fin)
        check("S03d the refine button disappears after applying", fin["refineBtn"] is False)
        check("Z01 zero page-level JS errors in the counter run", [e for e in errors if e.startswith("p%d:" % PORT)] == [], errors[:3])
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # S04 — no-waveform run: static only, no FULL request
    # =====================================================================
    proc = start_viewer(run_nowave, PORT_NOWAVE, env)
    page = None
    try:
        assert wait_health(PORT_NOWAVE), "nowave viewer did not start"
        page = open_page(PORT_NOWAVE)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(400)
        page.evaluate(INSTR)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1200)
        r = collect(page)
        kinds = [m["u"] for m in r["marks"]]
        first = next((s for s in r["seq"] if s["line"]), None)
        sw = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .code-line.is-static-write')).map(e => Number(e.dataset.line))")
        check("S04 no waveform: double-click q → always-block header line 40 (static) with ONLY a static request (no FULL), no pending/extraction wait; the 2 writes (42, 45) are highlighted",
              r["line"] == 40 and kinds == ["STATIC"] and first is not None and first["t"] <= 600
              and r["status"].startswith("判定 候选") and sw == [42, 45],
              {"line": r["line"], "marks": r["marks"], "seq": r["seq"], "status": r["status"], "writes": sw})
        check("Z02 zero page-level JS errors in the no-wave run", [e for e in errors if e.startswith("p%d:" % PORT_NOWAVE)] == [], errors[:3])
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # S05 — tiny lazy threshold: pending poll path with two-phase jump
    # =====================================================================
    env_lazy = dict(env)
    env_lazy["WAVEBRIDGE_LAZY_VCD_MIN"] = "100"
    env_lazy["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "storecache_lazy")
    proc = start_viewer(run_counter, PORT_LAZY, env_lazy)
    page = None
    try:
        assert wait_health(PORT_LAZY), "lazy viewer did not start"
        page = open_page(PORT_LAZY)
        lazy = page.evaluate("() => !!((window.__wavebridge.app.session.wave||{}).lazy)")
        check("S05a counter run opened through the on-demand (lazy) store", lazy is True)
        prep_counter(page)
        page.evaluate(INSTR)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(2500)
        r = collect(page)
        first = next((s for s in r["seq"] if s["line"]), None)
        check("S05b on-demand store: static jump first (always header 40, ≤600 ms), pending poll then refines to 45; history [16, 45]",
              first is not None and first["line"] == 40 and first["t"] <= 600 and r["line"] == 45 and r["hist"] == [16, 45], r)
        check("Z03 zero page-level JS errors in the lazy run", [e for e in errors if e.startswith("p%d:" % PORT_LAZY)] == [], errors[:3])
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
              "note": "v0.32.0: static-first instant jump + waveform refinement / lazy pending poll"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
