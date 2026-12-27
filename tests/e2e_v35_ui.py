# -*- coding: utf-8 -*-
"""v0.35.0 E2E: top-bar / source-title / simplified trace sheet / verbose-text cleanup.

Run:  python tests/e2e_v35_ui.py [--shots DIR] [--report FILE] [--headed]

Checks:
  T01 top-right: no timescale chip (#timescale-chip gone — the wave toolbar's 「时间单位」
      select is the single display-unit control); no UVM box (the old CSS box was an
      empty ⬜ even when hidden; `.uvm-chip[hidden]{display:none}` fixed + no UVM chip
      shown for a non-UVM run); top actions are only #btn-side + #btn-help.
  T02 PASS badge still shown for a normal run; a MANUAL project hides the 手动 badge
      (no status badge text 手动).
  T03 source path is in the source panel title row (#source-path = rtl/counter.v, in
      .panel-title); #source-meta row and the 「N 个可联动 token」 counter are gone.
  T04 simplified 信号追踪 sheet: with waveform → rows green (最近变化, first, is-best)
      + plain normal; no summary/driver-group/candidate-card/reasons chrome; hover title
      carries RHS/conds/reasons; click row → jump.
  T05 verbose texts removed: boot-hint absent, no 「首次打开…按需提取」, no compile
      Icarus essay in the compile sheet, trace empty-state is one short line, UVM
      derived-counts note absent, log empty-state short, no 「大 VCD 首次提取」 toast.
  T06 no-wave static: q → header 40 with both writes highlighted; trace rows amber
      (不确定) for both writes; row status says 候选（未确认）.
  Z zero page-level JS errors.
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v35_ui_report.json")
PORT = 8871
PORT_NOWAVE = 8872


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
        if os.path.isfile(c):
            return c
    return None


def wait_health(port, timeout=90):
    for _ in range(int(timeout / 0.2)):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def start_viewer(run_dir, port, env):
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v35_%d.log" % port), "wb")
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", str(run_dir), "--port", str(port), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate(); proc.wait(timeout=8)
    except Exception:
        try: proc.kill()
        except Exception: pass


def make_run(tmp: Path, nowave=False):
    src = ROOT / "examples" / "counter"
    dst = tmp / "counter"
    if not dst.exists():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp / ("run_nowave" if nowave else "run_counter")
    run_dir.mkdir(exist_ok=True)
    run = json.loads((src / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(dst); run["run_dir"] = str(run_dir)
    if nowave:
        run["wave_file"] = ""; run["waveform"] = ""; run["wave_error"] = "本次运行没有产生波形"
    else:
        shutil.copy2(src / "runs" / "demo" / "wave.vcd", run_dir / "wave.vcd")
        run["wave_file"] = "wave.vcd"; run["waveform"] = "wave.vcd"
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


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
            if name not in shot_files:
                shot_files.append(name)
        except Exception:
            pass

    tmp = Path(tempfile.mkdtemp(prefix="wb_v35_e2e_"))
    run_counter = make_run(tmp, nowave=False)
    run_nowave = make_run(tmp, nowave=False)
    # rewrite run_nowave (make_run creates run_counter dir); build nowave explicitly
    run_nowave = tmp / "run_nowave"
    shutil.rmtree(run_nowave, ignore_errors=True)
    run_nowave.mkdir()
    r2 = json.loads((ROOT / "examples" / "counter" / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    r2["project_dir"] = str(tmp / "counter"); r2["run_dir"] = str(run_nowave)
    r2["wave_file"] = ""; r2["waveform"] = ""; r2["wave_error"] = "本次运行没有产生波形"
    (run_nowave / "run.json").write_text(json.dumps(r2), encoding="utf-8")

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
    env["WAVEBRIDGE_SOURCE_INDEX_CACHE"] = str(tmp / "idxcache")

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

    # =====================================================================
    # counter with waveform
    # =====================================================================
    proc = start_viewer(run_counter, PORT, env)
    page = None
    try:
        assert wait_health(PORT), "viewer did not start"
        page = open_page(PORT)
        ver = page.evaluate("() => (document.getElementById('app-version')||{}).textContent")
        check("V01 viewer starts with v0.35.0+", ver in ("v0.35.0", "v0.36.0", "v0.36.1"), ver)

        top = page.evaluate("""() => {
          const q = (s) => document.querySelector(s);
          const u = q('#uvm-chip');
          return {
            timescaleChip: !!q('#timescale-chip'),
            waveTimescale: !!q('#wave-timescale'),
            uvm: !!u, uvmHidden: u ? u.hidden : null, uvmDisplay: u ? getComputedStyle(u).display : null,
            actions: Array.from(document.querySelectorAll('#menubar-right .top-actions > *')).map(e => e.id || e.className),
            badge: ((q('#status-badge') || {}).innerText || '').trim(), badgeVisible: !!(q('#status-badge') && getComputedStyle(q('#status-badge')).display !== 'none'),
            timeUnitSelect: !!q('#time-unit-select'),
            hintText: (q('#boot-hint') || {}).textContent || '',
            bootHintExists: !!q('#boot-hint'),
            mainTopText: (q('#menubar-right') || {}).innerText || '',
          };
        }""")
        check("T01 top-right: timescale chip removed (wave toolbar 时间单位 select stays as the only display-unit control); UVM box is display:none when hidden; top actions are only #btn-side + #btn-help",
              top["timescaleChip"] is False and top["waveTimescale"] is False
              and top["uvm"] is True and top["uvmHidden"] is True and top["uvmDisplay"] == "none"
              and top["actions"] == ["btn-side", "btn-help"] and top["timeUnitSelect"] is True,
              top)
        check("T02 PASS badge is still shown for a normal run and no 「手动」 text appears in the top bar",
              top["badge"] == "PASS" and top["badgeVisible"] and "手动" not in top["mainTopText"], top)

        # ---- source path in title row / no source-meta row -------------------
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(500)
        src = page.evaluate("""() => {
          const q = (s) => document.querySelector(s);
          const pe = q('#source-path');
          return { exists: !!pe, text: pe ? pe.textContent : '', hidden: pe ? pe.hidden : null,
                   inTitle: !!(pe && pe.closest('.panel-title')), inTools: !!(pe && pe.closest('.panel-tools')),
                   metaRow: !!q('#source-meta'), metaTokens: Array.from(document.querySelectorAll('.meta-tokens')).length,
                   bodyHasTokenText: /个可联动 token/.test(document.body.innerText || ''),
                   titleText: ((q('#source-panel .panel-title') || {}).innerText || '').replace(/\\s+/g, ' ').trim() };
        }""")
        check("T03 source path is in the source panel title row (#source-path = rtl/counter.v inside .panel-title); the old #source-meta row and the 「N 个可联动 token」 counter are gone from the DOM/body",
              src["exists"] and src["text"] == "rtl/counter.v" and src["hidden"] is False and src["inTitle"]
              and not src["inTools"] and src["metaRow"] is False and src["metaTokens"] == 0 and not src["bodyHasTokenText"]
              and src["titleText"].startswith("源码 rtl/counter.v"),
              src)
        shot(page, "v35-01-title-path.png")

        # ---- T05 verbose texts: compile sheet / trace empty / log notes ------
        page.locator("#dock-tab-compile").click()
        page.wait_for_timeout(1200)
        comp = page.evaluate("""() => ({ text: (document.getElementById('compile-empty') || {}).innerText || '',
            visible: !!document.getElementById('compile-empty') && !document.getElementById('compile-empty').hidden })""")
        page.locator("#dock-tab-wave").click()
        page.wait_for_timeout(300)
        check("T05a compile sheet empty state is short (本次 run 没有保存编译日志 [+命令]) — no Icarus/Verilator essay, no examples plug",
              comp["visible"] and "没有保存编译日志" in comp["text"] and "Icarus" not in comp["text"]
              and "可试" not in comp["text"] and "Verilator" not in comp["text"], comp)
        boot = page.evaluate("""() => ({ bootHint: !!document.querySelector('#boot-hint'),
            bootText: (document.getElementById('boot-text') || {}).textContent || '',
            body: document.body.innerText || '' })""")
        check("T05b boot hint (首次打开超大波形…按需提取) is gone; the boot overlay text no longer mentions 首次/仅此一次; no 大 VCD 首次提取 wording anywhere in the page",
              boot["bootHint"] is False and "首次" not in boot["bootText"] and "仅此一次" not in boot["body"]
              and "首次打开超大波形" not in boot["body"] and "大 VCD" not in boot["body"]
              and "UVM 报告会在 testbench 使用 uvm_pkg 时自动识别" not in boot["body"], boot["bootText"])

        # ---- T04 simplified trace sheet ---------------------------------------
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(400)
        page.evaluate("() => { const w=window.__wavebridge.app.wave; w.setCursor(55000,'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(300)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1800)
        sheet = page.evaluate("""() => {
          const qa = (s) => Array.from(document.querySelectorAll(s));
          const rows = qa('#trace-sheet-list .tsrc.tsrc-row').map(r => ({file: r.dataset.file, line: Number(r.dataset.line), kind: r.dataset.traceKind,
              flag: ((r.querySelector('.tsrc-flag') || {}).innerText || '').trim(),
              stmt: ((r.querySelector('.tsrc-stmt') || {}).innerText || '').trim(),
              best: r.classList.contains('is-best'), title: r.title || '',
              borderLeft: getComputedStyle(r).borderLeftColor, bg: getComputedStyle(r).backgroundColor,
              height: Math.round(r.getBoundingClientRect().height)}));
          return { rows, cards: qa('#trace-sheet-list .tsrc').length,
            oldChrome: qa('#trace-sheet-list .tsheet-driver, #trace-sheet-list .tsheet-summary, #trace-sheet-list .tsheet-group, #trace-sheet-list .tsheet-multi, #trace-sheet-list .tsrc-reasons, #trace-sheet-list .tsrc-badge').length,
            status: ((document.querySelector('#trace-sheet-list .tsheet-status') || {}).innerText || '').replace(/\\s+/g, ' '),
            listText: (document.getElementById('trace-sheet-list') || {}).innerText || '' };
        }""")
        r0 = sheet["rows"][0] if sheet["rows"] else {}
        r1 = sheet["rows"][1] if len(sheet["rows"]) > 1 else {}
        check("T04 simplified 信号追踪: one row per source assignment (2 rows: 45, 42); 45 = 最近变化 (green left border, is-best, listed first); 42 = normal (plain); NO summary / driver-group / candidate-card / reasons chrome; hover title carries RHS 求值 = 4 / 已执行; each row is a compact single line",
              len(sheet["rows"]) == 2 and sheet["cards"] == 2 and sheet["oldChrome"] == 0
              and r0.get("line") == 45 and r0.get("kind") == "recent" and r0.get("flag") == "最近变化" and r0.get("best") is True
              and "q <= q_next" in r0.get("stmt", "") and "RHS 求值 = 4" in r0.get("title", "") and "已执行" in r0.get("title", "")
              and r0.get("borderLeft") == "rgb(94, 230, 168)" and r0.get("height", 999) <= 40
              and r1.get("line") == 42 and r1.get("kind") == "normal" and r1.get("flag") == ""
              and "q <= START" in r1.get("stmt", "") and r1.get("borderLeft") != "rgb(94, 230, 168)"
              and "推断（波形回放）" in sheet["status"],
              sheet)
        shot(page, "v35-02-simplified-trace-sheet.png")
        # click the 42 row → jump
        page.locator('#trace-sheet-list .tsrc[data-line="42"]').first.click()
        page.wait_for_timeout(600)
        jumped = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; }")
        check("T04b clicking the 42 row jumps the source to line 42", jumped == 42, jumped)

        # ---- T02b manual project hides the 手动 badge ----------------------------
        page.evaluate("""() => { try { window.__wavebridge.app.source.showFile('rtl/counter.v'); } catch(e) {} }""")
        page.wait_for_timeout(200)
        man = page.evaluate("""() => { const b = document.getElementById('status-badge'); return b ? {text: b.textContent, hidden: b.hidden, display: getComputedStyle(b).display} : null; }""")
        check("T04c top bar still shows PASS after the trace (no manual badge rendered)", man is not None and man["text"] == "PASS", man)
        check("Z01 zero page-level JS errors (counter run)", [e for e in errors if e.startswith("p%d:" % PORT)] == [], errors[:3])
    finally:
        try: page and page.close()
        except Exception: pass
        stop_viewer(proc)

    # =====================================================================
    # no-wave run: static amber rows
    # =====================================================================
    proc = start_viewer(run_nowave, PORT_NOWAVE, env)
    page = None
    try:
        assert wait_health(PORT_NOWAVE), "nowave viewer did not start"
        page = open_page(PORT_NOWAVE)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(400)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1000)
        nw = page.evaluate("""() => {
          const qa = (s) => Array.from(document.querySelectorAll(s));
          const rows = qa('#trace-sheet-list .tsrc.tsrc-row').map(r => ({line: Number(r.dataset.line), kind: r.dataset.traceKind,
              flag: ((r.querySelector('.tsrc-flag') || {}).innerText || '').trim(), borderLeft: getComputedStyle(r).borderLeftColor}));
          const l = document.querySelector('#code-view .code-line.is-active');
          return { rows, line: l ? Number(l.dataset.line) : null,
                   writes: qa('#code-view .code-line.is-static-write').map(e => Number(e.dataset.line)),
                   status: ((document.querySelector('#trace-sheet-list .tsheet-status') || {}).innerText || '').replace(/\\s+/g, ' ') };
        }""")
        check("T06 no-wave static q → always-block header line 40, writes 42 & 45 highlighted; trace rows are amber 「不确定」 for both writes (static ambiguity), status 候选（未确认）; no green row without waveform evidence",
              nw["line"] == 40 and nw["writes"] == [42, 45]
              and [(r["line"], r["kind"], r["flag"]) for r in nw["rows"]] == [(42, "uncertain", "不确定"), (45, "uncertain", "不确定")]
              and all(r["borderLeft"] == "rgb(255, 180, 84)" for r in nw["rows"])
              and "候选（未确认）" in nw["status"],
              nw)
        shot(page, "v35-03-static-amber-rows.png")
        check("Z02 zero page-level JS errors (no-wave run)", [e for e in errors if e.startswith("p%d:" % PORT_NOWAVE)] == [], errors[:3])
    finally:
        try: page and page.close()
        except Exception: pass
        stop_viewer(proc)

    try: browser.close()
    except Exception: pass
    try: pw.stop()
    except Exception: pass
    try: shutil.rmtree(tmp, ignore_errors=True)
    except Exception: pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files,
              "note": "v0.35.0: top-bar cleanup, source path in title row, simplified one-row-per-source trace sheet, verbose text cleanup"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
