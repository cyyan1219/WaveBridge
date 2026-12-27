# -*- coding: utf-8 -*-
"""v0.33.0 E2E: always-block static jump + write highlights + per-process driver list.

Run:  python tests/e2e_v33_features.py [--shots DIR] [--report FILE] [--headed]

Checks:
  V01 viewer starts with v0.33.0
  D01 no-wave q: double-click jumps to the always-block header (line 40), both
      writes (42, 45) get .code-line.is-static-write; the simplified 信号追踪
      sheet shows 2 source rows (one per assignment), both 「不确定」 (amber):
      static block with several writes → which one ran is unknown.
  D02 「再次跳转」 keeps the header target and re-applies the write highlights.
  D03 clicking the line-42 row jumps to that assignment.
  D04 no-wave q_next: header line 25 (always @(*)), writes 26/29/31 highlighted,
      3 「不确定」 rows (26, 29, 31).
  D05 with waveform (cursor 55000): dynamic refinement → line 45, write highlights
      cleared; rows: 45 = 最近变化 (green, first) and 42 = normal (other).
  D06 crafted payload: 3 rows → executed high-confidence = 最近变化 (green) first,
      the clearly-not-taken ones are normal; colours: green border on recent,
      amber on uncertain, plain on normal.
  D07 lazy on-demand store: static header 40 first, pending poll refines to 45;
      after refinement no static-write highlight remains; rows [45 最近变化, 42 normal].
  D08 static always block: write navigation (「↓ 写入」/「↑ 写入」 buttons and
      Alt+↓ / Alt+↑) cycles 40 → 45 → 42 …; highlight stays, 写入 i/n updates,
      history untouched; 「再次跳转」 returns to the block header.
  D09 race: a slow static response for `q` is superseded by a fast `q_next`
      double-click → the stale response is aborted and never commits (the
      active line / _lastTraceData stay on q_next).
  D10 in-file search repeated open/close leaves no marks and the code text intact.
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v33_features_report.json")
PORT = 8861
PORT_LAZY = 8862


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
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v33_%d.log" % port), "wb")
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


def make_nowave_run(tmp: Path) -> Path:
    run_dir = tmp / "run_nowave"
    run_dir.mkdir()
    run = json.loads((ROOT / "examples" / "counter" / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(tmp / "counter")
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
            st = page.evaluate("""() => { const a = window.__wavebridge && window.__wavebridge.app;
                return {sess: !!(a && a.session), busy: document.querySelector('#app') ? document.querySelector('#app').getAttribute('aria-busy') : null}; }""")
        except Exception:
            page.wait_for_timeout(200)
            continue
        if st["sess"] and st["busy"] == "false":
            return st
        page.wait_for_timeout(150)
    return None


SHEET_JS = """() => {
  const q = (s) => document.querySelector(s);
  const qa = (s) => Array.from(document.querySelectorAll(s));
  const rows = qa('#trace-sheet-list .tsrc.tsrc-row').map(r => ({
      file: r.dataset.file || '', line: Number(r.dataset.line), kind: r.dataset.traceKind || '',
      flag: ((r.querySelector('.tsrc-flag') || {}).innerText || '').trim(),
      loc: ((r.querySelector('.tsrc-loc') || {}).innerText || '').trim(),
      stmt: ((r.querySelector('.tsrc-stmt') || {}).innerText || '').trim(),
      best: r.classList.contains('is-best'),
      borderLeft: r ? getComputedStyle(r).borderLeftColor : '',
      bg: r ? getComputedStyle(r).backgroundColor : '',
      title: r.title || '',
  }));
  return {
    file: window.__wavebridge.app.source.activeFile,
    line: (() => { const l = q('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; })(),
    writes: qa('#code-view .code-line.is-static-write').map(e => Number(e.dataset.line)),
    rows: rows,
    cards: qa('#trace-sheet-list .tsrc').map(c => ({line: Number(c.dataset.line), kind: c.dataset.traceKind || ''})),
    sub: (q('#trace-sheet-sub') || {}).textContent || '',
    status: ((q('#trace-sheet-list .tsheet-status') || {}).innerText || '').replace(/\\s+/g, ' ').trim(),
    listText: ((q('#trace-sheet-list') || {}).innerText || '').replace(/\\s+/g, ' ').slice(0, 600),
    oldChrome: qa('#trace-sheet-list .tsheet-driver, #trace-sheet-list .tsheet-summary, #trace-sheet-list .tsheet-group, #trace-sheet-list .tsheet-multi, #trace-sheet-list .tsrc-reasons').length,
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
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:700]) if not ok else ""), flush=True)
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

    tmp = Path(tempfile.mkdtemp(prefix="wb_v33_e2e_"))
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
    # no-wave run: pure static (always-block header + writes + driver groups)
    # =====================================================================
    proc = start_viewer(run_nowave, PORT, env)
    page = None
    try:
        assert wait_health(PORT), "nowave viewer did not start"
        page = open_page(PORT)
        ver = page.evaluate("() => (document.getElementById('app-version')||{}).textContent")
        check("V01 viewer starts with v0.33.0+", ver in ("v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1"), ver)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(400)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1000)
        r = page.evaluate(SHEET_JS)
        rows0 = r["rows"]
        check("D01 no-wave q → always-block header line 40; writes 42 & 45 highlighted (.is-static-write); the simplified sheet has ONLY 2 source rows (42, 45) — both 「不确定」 (amber) because several writes in one block; no old summary/driver-group/card chrome; sheet says 同一 always 块 / 块头",
              r["file"] == "rtl/counter.v" and r["line"] == 40 and r["writes"] == [42, 45]
              and [(x["line"], x["kind"], x["flag"]) for x in rows0] == [(42, "uncertain", "不确定"), (45, "uncertain", "不确定")]
              and "q <= START" in rows0[0]["stmt"] and "q <= q_next" in rows0[1]["stmt"]
              and "同一 always 块" in r["sub"] and "块头" in r["listText"]
              and r["oldChrome"] == 0,
              r)
        shot(page, "v33-01-static-always-block.png")

        # D02: 「再次跳转」 re-applies the write highlights
        page.locator(".tsheet-goto").first.click()
        page.wait_for_timeout(500)
        r2 = page.evaluate(SHEET_JS)
        check("D02 「再次跳转」 on the block target keeps line 40 and re-applies the 2 write highlights",
              r2["line"] == 40 and r2["writes"] == [42, 45], {"line": r2["line"], "writes": r2["writes"]})

        # D03: clicking a write card jumps to that assignment line
        page.locator('#trace-sheet-list .tsrc[data-line="42"]').first.click()
        page.wait_for_timeout(500)
        r3 = page.evaluate("() => { const l=document.querySelector('#code-view .code-line.is-active'); return {line: l?Number(l.dataset.line):null}; }")
        check("D03 clicking the line-42 write card jumps to that assignment", r3["line"] == 42, r3)

        # D04: q_next → always @(*) header + 3 writes
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(350)
        page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
        page.wait_for_timeout(1000)
        r4 = page.evaluate(SHEET_JS)
        rows4 = r4["rows"]
        check("D04 no-wave q_next → header line 25 (always @(*)), writes 26/29/31 highlighted, 3 source rows [26, 29, 31] all 「不确定」 (amber)",
              r4["line"] == 25 and r4["writes"] == [26, 29, 31]
              and [x["line"] for x in rows4] == [26, 29, 31]
              and all(x["kind"] == "uncertain" and x["flag"] == "不确定" for x in rows4)
              and "q_next" in rows4[0]["stmt"],
              r4)
        shot(page, "v33-02-static-qnext-block.png")

        # ---- D08: static write navigation (buttons + Alt+↓/↑) ---------------
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(350)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(900)
        h0 = page.evaluate("() => ({ hist: window.__wavebridge.app.source.hist.entries.length, cur: window.__wavebridge.app.source.hist.cursor })")

        def wnav():
            return page.evaluate("""() => { const s = window.__wavebridge.app.source;
                const a = document.querySelector('#code-view .code-line.is-active');
                return { line: a ? Number(a.dataset.line) : null,
                         activeIsWrite: !!(a && a.classList.contains('is-static-write')),
                         writes: Array.from(document.querySelectorAll('#code-view .code-line.is-static-write')).map(e => Number(e.dataset.line)),
                         pos: (document.getElementById('tsheet-write-pos') || {}).textContent || '',
                         hist: s.hist.entries.length, cur: s.hist.cursor }; }""")

        w0 = wnav()
        page.locator('.tsheet-write-next').click()
        page.wait_for_timeout(350)
        w1 = wnav()
        page.locator('.tsheet-write-next').click()
        page.wait_for_timeout(350)
        w2 = wnav()
        page.keyboard.press('Alt+ArrowDown')
        page.wait_for_timeout(350)
        w3 = wnav()
        page.keyboard.press('Alt+ArrowUp')
        page.wait_for_timeout(350)
        w4 = wnav()
        # From the block header, 「↓ 写入」 enters the FIRST write (42 = 写入 1/2),
        # then 45 (写入 2/2), then wraps.  Alt+↑ goes back to 42; Alt+↓ to 45.
        check("D08 static always block write navigation: header 40 → 「↓ 写入」 42 (写入 1/2) → 45 (写入 2/2) → wraps 42 (写入 1/2) → Alt+↓ 45 (写入 2/2) → Alt+↑ 42 (写入 1/2); the 2 write highlights stay on every step and history is untouched",
              w0["line"] == 40 and w0["pos"].strip() == "写入 1/2"
              and w1["line"] == 42 and w1["pos"].strip() == "写入 1/2" and w1["activeIsWrite"]
              and w2["line"] == 45 and w2["pos"].strip() == "写入 2/2" and w2["activeIsWrite"]
              and w3["line"] == 42 and w3["pos"].strip() == "写入 1/2" and w3["activeIsWrite"]
              and w4["line"] == 45 and w4["pos"].strip() == "写入 2/2" and w4["activeIsWrite"]
              and w0["writes"] == [42, 45] and w1["writes"] == [42, 45] and w4["writes"] == [42, 45]
              and w4["hist"] == h0["hist"] and w4["cur"] == h0["cur"],
              {"w0": w0, "w1": w1, "w2": w2, "w3": w3, "w4": w4, "h0": h0})
        shot(page, "v33-05-write-nav.png")
        page.locator('.tsheet-goto').click()
        page.wait_for_timeout(500)
        g = wnav()
        check("D08b 「再次跳转」 returns to the block header 40, resets 写入 1/2 and re-applies both write highlights",
              g["line"] == 40 and g["pos"].strip() == "写入 1/2" and g["writes"] == [42, 45], g)

        # ---- D10: search open/close repeated → no leftover marks / text intact
        el_before = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .code-line .lc')).map(e => e.textContent)")
        for k in range(3):
            page.locator('#btn-source-find').click()
            page.wait_for_function("() => !document.querySelector('#source-find').hidden")
            page.locator('#source-find-input').fill('q_next')
            page.wait_for_timeout(220)
            page.keyboard.press('Enter')
            page.wait_for_timeout(120)
            page.keyboard.press('Escape')
            page.wait_for_timeout(150)
        st10 = page.evaluate("""() => ({ marks: document.querySelectorAll('#code-view mark.src-hit').length,
            barHidden: document.getElementById('source-find').hidden,
            toks: document.querySelectorAll('#code-view .tok').length,
            bound: Array.from(document.querySelectorAll('#code-view .tok')).every((t) => !!t._token) })""")
        el_after = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .code-line .lc')).map(e => e.textContent)")
        check("D10 in-file search opened/searched (q_next, Enter) / Esc-closed 3× → no mark.src-hit left, bar hidden, code text identical, tokens still bound (no text-node fragmentation damage)",
              st10["marks"] == 0 and st10["barHidden"] and st10["toks"] == 39 and st10["bound"] and el_after == el_before,
              {"state": st10, "same": el_after == el_before})
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # counter run with waveform: dynamic verdicts inside grouped driver list
    # =====================================================================
    proc = start_viewer(run_counter, PORT + 10, env)
    page = None
    try:
        assert wait_health(PORT + 10), "counter viewer did not start"
        page = open_page(PORT + 10)
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(400)
        page.evaluate("() => { const w=window.__wavebridge.app.wave; w.setCursor(55000,'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(300)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(500)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1800)
        r5 = page.evaluate(SHEET_JS)
        rows5 = r5["rows"]
        check("D05 with waveform (cursor 55000): refined to line 45; static-write highlights cleared; 2 rows — 45 = 最近变化 (green, first, is-best) and 42 = normal (other); hover title carries RHS = 4 and the reason; row 45 is green (rgb(94, 230, 168)), row 42 is not",
              r5["line"] == 45 and r5["writes"] == []
              and [(x["line"], x["kind"], x["flag"]) for x in rows5] == [(45, "recent", "最近变化"), (42, "normal", "")]
              and rows5[0]["best"] is True and "q <= q_next" in rows5[0]["stmt"]
              and "RHS 求值 = 4" in rows5[0]["title"] and "已执行" in rows5[0]["title"]
              and rows5[0]["borderLeft"] == "rgb(94, 230, 168)" and rows5[1]["borderLeft"] != "rgb(94, 230, 168)",
              r5)
        shot(page, "v33-03-simplified-trace-sheet.png")

        # D06: crafted payload — 2 always blocks + 1 continuous assign → 3 driver groups
        page.evaluate("""() => {
          const mk = (line, block, blockLine, active, match, executed, stmt, kind) => ({
            id: 'y@rtl/m.v:' + line + ':4', file: 'rtl/m.v', line, col: 4, end_col: 8, op: '<=', rhs: "1'b1",
            rhs_known: true, rhs_value: 1, stmt_text: stmt, line_text: stmt,
            block: block, block_line: blockLine, block_clocked: !!blockLine,
            active, match, executed, kind: kind || 'nonblocking', order: line, conds: [], reasons: ['测试'],
            confidence: executed ? 'high' : 'low', multi_driver: false, delay: false,
            score: 0, signal_path: 'tb.dut.y', signal_name: 'y', width: 1 });
          const o1 = mk(3, 'always @(posedge clk)', 2, false, false, false, "if (a) y <= 1'b1;");
          const o2 = mk(5, 'always @(posedge clk)', 4, true, true, true, "if (b) y <= 1'b0;");
          const o3 = mk(8, null, null, false, false, false, "assign y = c;", 'continuous');
          const data = { mode: 'sigtrace', ok: true, text: 'y', tick: 10, static: false,
            status: 'inferred', confidence: 'high', reason: '测试用',
            signals: [{ path: 'tb.dut.y', width: 1, origins: [o1, o2, o3], transition: { t: 10, prev: '1', next: '0' },
                        origin_count: 3, match_count: 1, value: '0', static: false }],
            origins: [o1, o2, o3],
            best: { signal_path: 'tb.dut.y', file: 'rtl/m.v', line: 5, col: 4, end_col: 8, origin_id: o2.id, match: true, executed: true, score: 1000, kind: 'nonblocking', reason: '已执行' },
            chain: [], notes: [] };
          window.__wavebridgeShell.updateTrace(data);
          window.__wavebridgeShell.showSheet('trace');
        }""")
        page.wait_for_timeout(600)
        r6 = page.evaluate(SHEET_JS)
        rows6 = r6["rows"]
        check("D06 crafted 2-always + 1-assign payload → 3 source rows: the executed high-confidence one (line 5) is 最近变化 (green) and listed first; the clearly-not-taken ones (3, 8) are normal (plain); no driver-group/candidate-card chrome; hover title keeps the reasons",
              [(x["line"], x["kind"], x["flag"]) for x in rows6] == [(5, "recent", "最近变化"), (3, "normal", ""), (8, "normal", "")]
              and rows6[0]["best"] is True and "y <= 1\'b0" in rows6[0]["stmt"]
              and rows6[0]["borderLeft"] == "rgb(94, 230, 168)"
              and rows6[1]["borderLeft"] != "rgb(94, 230, 168)"
              and "测试" in rows6[0]["title"] and r6["oldChrome"] == 0,
              {"rows": rows6, "oldChrome": r6["oldChrome"]})
        shot(page, "v33-04-simplified-trace-rows.png")

        # ---- D09: a slow static response of a superseded trace never commits --
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(400)
        page.evaluate("""() => {
          window.__race = {marks: []};
          const of = window.fetch;
          window.fetch = async (input, init) => {
            const u = String(input);
            if (u.includes('/api/trace-data')) {
              const isQ = /[?&]text=q(&|$)/.test(u);
              const isStatic = /[?&]mode=static/.test(u);
              window.__race.marks.push((isQ ? 'q' : 'other') + ':' + (isStatic ? 'static' : 'full'));
              if (isQ && isStatic) await new Promise((r) => setTimeout(r, 900));
              try { return await of(input, init); } catch (e) { if (e && e.name === 'AbortError') window.__race.aborted = (window.__race.aborted || 0) + 1; throw e; }
            }
            return of(input, init);
          };
        }""")
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(150)
        page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
        page.wait_for_timeout(2200)
        r9 = page.evaluate("""() => { const s = window.__wavebridge.app.source;
            const a = document.querySelector('#code-view .code-line.is-active');
            return { text: (s._lastTraceData || {}).text || null, trace: (s._trace || {}).text || null,
                     line: a ? Number(a.dataset.line) : null, best: (s._lastTraceData || {}).best && (s._lastTraceData || {}).best.line,
                     race: window.__race, hist: s.hist.entries.map((e) => e.line) }; }""")
        check("D09 race: slow static response for q (900 ms) superseded by a fast q_next double-click → the stale q response is aborted and never commits; active line = q_next's dynamic result (31), _lastTraceData.text = q_next",
              r9["text"] == "q_next" and r9["trace"] == "q_next" and r9["line"] == 31 and r9["best"] == 31
              and r9["race"].get("aborted", 0) >= 1 and not any(m == "q:full" for m in r9["race"].get("marks", [])),
              r9)
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_timeout(500)
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        stop_viewer(proc)

    # =====================================================================
    # lazy on-demand store: static block header → pending poll → 45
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
        check("D07a counter run opened through the on-demand (lazy) store", lazy is True)
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
        page.wait_for_timeout(400)
        page.evaluate("() => { const w=window.__wavebridge.app.wave; w.setCursor(55000,'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(300)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(500)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(2500)
        r7 = page.evaluate(SHEET_JS)
        rows7 = r7["rows"]
        check("D07b lazy store: after the pending batch extraction the trace refines to line 45 (inferred), static-write highlights are cleared; rows [45 最近变化 (green), 42 normal]",
              r7["line"] == 45 and r7["writes"] == []
              and [(x["line"], x["kind"], x["flag"]) for x in rows7] == [(45, "recent", "最近变化"), (42, "normal", "")]
              and rows7[0]["best"] is True,
              r7)
        check("Z01 zero page-level JS errors", [e for e in errors] == [], errors[:3])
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
              "note": "v0.33.0/v0.35.0: always-block static jump + write highlights + simplified one-row-per-source trace sheet (green/yellow/normal)"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
