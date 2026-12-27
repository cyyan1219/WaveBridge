# -*- coding: utf-8 -*-
"""v0.33.0 E2E: always-block static jump + write highlights + per-process driver list.

Run:  python tests/e2e_v33_features.py [--shots DIR] [--report FILE] [--headed]

Checks:
  V01 viewer starts with v0.33.0
  D01 no-wave q: double-click jumps to the always-block header (line 40), both
      writes (42, 45) get .code-line.is-static-write, the sheet says 同一 always
      块 / 块头, lists ONE driver group (always @(posedge clk or negedge rst_n) · L40
      · 2 处写入) with 2 cards, each marked ● 写入.
  D02 「再次跳转」 keeps the header target and re-applies the write highlights.
  D03 clicking a write card jumps to that assignment (line 42).
  D04 no-wave q_next: header line 25 (always @(*)), writes 26/29/31 highlighted,
      one driver group with 3 cards.
  D05 with waveform (cursor 55000): dynamic refinement → line 45, write highlights
      cleared, ONE driver group, cards ordered by waveform verdict: 45 (★ 已执行 ·
      最近变化) then 42 (✗ 未生效) — original source order is not lost (45 > 42 here
      is the dynamic best-first order; the group head is unchanged).
  D06 crafted payload with two always blocks + one continuous assign → THREE
      driver groups in order, badges ●/✗/★ per group, card order preserved.
  D07 lazy on-demand store: static header 40 first, pending poll refines to 45;
      after refinement no static-write highlight remains and one driver group.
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
  const drv = qa('#trace-sheet-list .tsheet-driver').map(d => ({
      cls: d.className,
      blockLine: d.dataset.blockLine || '',
      head: ((d.querySelector('.tsheet-driver-head')||{}).innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
      cards: Array.from(d.querySelectorAll('.tsrc')).map(c => ({line: Number(c.dataset.line), badge: ((c.querySelector('.tsrc-badge')||{}).innerText || '').trim()})),
  }));
  return {
    file: window.__wavebridge.app.source.activeFile,
    line: (() => { const l = q('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; })(),
    writes: qa('#code-view .code-line.is-static-write').map(e => Number(e.dataset.line)),
    drivers: drv,
    cards: qa('#trace-sheet-list .tsrc').map(c => ({line: Number(c.dataset.line), badge: ((c.querySelector('.tsrc-badge')||{}).innerText || '').trim()})),
    sub: (q('#trace-sheet-sub') || {}).textContent || '',
    summary: ((q('.tsheet-summary') || {}).innerText || '').replace(/\\s+/g, ' ').slice(0, 200),
    listText: ((q('#trace-sheet-list') || {}).innerText || '').replace(/\\s+/g, ' ').slice(0, 500),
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
        check("V01 viewer starts with v0.33.0+", ver in ("v0.33.0", "v0.34.0"), ver)
        page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_selector('#code-view .tok[data-text="q"]', timeout=20000)
        page.wait_for_timeout(400)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1000)
        r = page.evaluate(SHEET_JS)
        d0 = r["drivers"][0] if r["drivers"] else {}
        check("D01 no-wave q → always-block header line 40; writes 42 & 45 highlighted (.is-static-write); ONE driver group 「always @(posedge clk or negedge rst_n) · L40 · 2 处写入」 with 2 cards marked ● 写入; sheet says 同一 always 块 / 块头",
              r["file"] == "rtl/counter.v" and r["line"] == 40 and r["writes"] == [42, 45]
              and len(r["drivers"]) == 1 and "always @(posedge clk or negedge rst_n)" in d0.get("head", "")
              and "L40" in d0.get("head", "") and "2 处写入" in d0.get("head", "")
              and d0.get("cards") == [{"line": 42, "badge": "● 写入"}, {"line": 45, "badge": "● 写入"}]
              and "同一 always 块" in r["sub"] and "块头" in r["summary"] and "块头" in r["listText"],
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
        d4 = r4["drivers"][0] if r4["drivers"] else {}
        check("D04 no-wave q_next → header line 25 (always @(*)), writes 26/29/31 highlighted, ONE driver group「always @(*) · L25 · 3 处写入」with 3 cards",
              r4["line"] == 25 and r4["writes"] == [26, 29, 31] and len(r4["drivers"]) == 1
              and "always @(*)" in d4.get("head", "") and "L25" in d4.get("head", "") and "3 处写入" in d4.get("head", "")
              and [c["line"] for c in d4.get("cards", [])] == [26, 29, 31]
              and all(c["badge"] == "● 写入" for c in d4.get("cards", [])),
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
        d5 = r5["drivers"][0] if r5["drivers"] else {}
        cards5 = r5["cards"]
        check("D05 with waveform (cursor 55000): refined to line 45; static-write highlights cleared; ONE driver group 「always @(posedge clk or negedge rst_n) · L40」; 2 cards: 45 = ★ 已执行 · 最近变化, 42 = ✗ 未生效 (verdict marks, group unchanged)",
              r5["line"] == 45 and r5["writes"] == [] and len(r5["drivers"]) == 1
              and "always @(posedge clk or negedge rst_n)" in d5.get("head", "") and "L40" in d5.get("head", "")
              and cards5 == [{"line": 45, "badge": "★ 已执行 · 最近变化"}, {"line": 42, "badge": "✗ 未生效"}],
              r5)
        shot(page, "v33-03-dynamic-grouped-drivers.png")

        # D06: crafted payload — 2 always blocks + 1 continuous assign → 3 driver groups
        page.evaluate("""() => {
          const mk = (line, block, blockLine, active, match, executed, stmt, kind) => ({
            id: 'y@rtl/m.v:' + line + ':4', file: 'rtl/m.v', line, col: 4, end_col: 8, op: '<=', rhs: "1'b1",
            rhs_known: true, rhs_value: 1, stmt_text: stmt, line_text: stmt,
            block: block, block_line: blockLine, block_clocked: !!blockLine,
            active, match, executed, kind: kind || 'nonblocking', order: line, conds: [], reasons: ['测试'],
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
        heads = [d["head"] for d in r6["drivers"]]
        clss = [d["cls"] for d in r6["drivers"]]
        check("D06 crafted 2-always + 1-assign payload → THREE driver groups in source order (proc L2, proc L4, continuous), each with its own card; verdict badges ✗ 未生效 / ★ 已执行 · 最近变化 / ✗ 未生效; card order kept [3, 5, 8]",
              len(r6["drivers"]) == 3
              and "tsheet-driver-proc" in clss[0] and "tsheet-driver-proc" in clss[1] and "tsheet-driver-cont" in clss[2]
              and "always @(posedge clk)" in heads[0] and "L2" in heads[0]
              and "always @(posedge clk)" in heads[1] and "L4" in heads[1]
              and "独立驱动" in heads[2]
              and [c["line"] for c in r6["cards"]] == [3, 5, 8]
              and [c["badge"] for c in r6["cards"]] == ["✗ 未生效", "★ 已执行 · 最近变化", "✗ 未生效"],
              {"heads": heads, "classes": clss, "cards": r6["cards"]})
        shot(page, "v33-04-multi-driver-groups.png")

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
        d7 = r7["drivers"][0] if r7["drivers"] else {}
        check("D07b lazy store: after the pending batch extraction the trace refines to line 45 (inferred), static-write highlights are cleared, ONE driver group with cards [45 ★, 42 ✗]",
              r7["line"] == 45 and r7["writes"] == [] and len(r7["drivers"]) == 1
              and "always @(posedge clk or negedge rst_n)" in d7.get("head", "")
              and [c["line"] for c in r7["cards"]] == [45, 42]
              and r7["cards"][0]["badge"] == "★ 已执行 · 最近变化" and r7["cards"][1]["badge"] == "✗ 未生效",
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
              "note": "v0.33.0: always-block static jump + write highlights + per-process driver grouping"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
