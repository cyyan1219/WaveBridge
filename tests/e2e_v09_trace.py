"""End-to-end browser test for WaveBridge v0.9/v0.10 — live edit highlight + data-aware tracing.

Usage:
    python tests/e2e_v09_trace.py [--shots DIR] [--report FILE] [--headed]

What it covers
--------------
A. API baselines (private counter + xz_demo backends on ephemeral ports)
   * GET /api/trace-data semantics: q @25000 with signal=tb.dut.q → best
     rtl/counter.v:45, 2 origins (1 match); without signal → 3 signals / 4
     origins; q @60000 → transition at 55000 (at=false); q @65000 → prev 4→5;
     q_next @25000 → line 31; tick omitted → empty (best null).
   * xz_demo: parity @130000 → best null (no origins); meta_q → 1 origin.
B. Data-aware token double-click (counter)
   * getTraceContext(text) contract: q → {tick:25000, signalPath:'tb.dut.q',
     signalName:'q'}; q_next → signalPath '' (old path).
   * double-click q token → auto-jump to rtl/counter.v:45 (active line, .is-flash),
     NO #trace-modal; bottom 信号追踪 sheet auto-shows 4 .tsrc cards (best 45 ★),
     发现 4 个候选源头（2 个匹配）; _trace.mode 'data'; multi toast hints the sheet.
   * the legacy "信号追踪（数据）" modal view is still reachable ONLY via the
     explicit debug entry showTraceData(data): 2 tabs, summary, 4 cards
     grouped by tb.dut.q / tb.u_small.q / tb.q, ★ 最佳来源 on one card,
     candidate card (line 42), tb.q "未找到…" hint, right-hand signal list,
     keyboard ↑↓/Home/End/Enter, "在全部出处中查看" → 26 occurrences, no XSS.
   * Shift+double-click = forced old "全部出处" view, no auto-jump.
   * tick=null context → old view; q_next token (not in wave) → old view.
   * row double-click (1-bit tb.en) → traceDataAt → auto-jump tb/tb.v:88 + sheet
     with 2 origins (NO modal).
   * traceDataAt without signalPath → wide (all instances), jump best + sheet,
     never opens the modal; no-tick → old 全部出处 modal (v0.7 fallback).
   * q @60000 non-jump summary text.
C. xz_demo: single-source toast (meta_q) + no-best fallback (parity → old modal)
D. Edit-mode live syntax highlight (v0.10: windowed overlay, NO line limit)
   * overlay #code-editor-hl exists/visible, same metrics/box as textarea,
     textarea transparent + visible caret; only the visible line window
     (+24 buffer) is in the DOM as .eh-line rows whose text == textarea lines;
     syn-kw/type/num/comment/str/macro/sys spans, colours == read-only view.
   * typing (comment / number / keyword / Chinese) updates overlay window +
     gutter + dirty marker immediately; Tab inserts 2 spaces and repaints.
   * scroll sync: overlay.scrollTop/Left == textarea, heights equal, gutter moves;
     the painted window follows the viewport (4002-line file: scroll to line 2001).
   * selection: ::selection has a visible tinted background; text stays readable.
   * HTML injection: `<img onerror>` / `<b>` in source stays literal text, no
     elements created, window.__xss undefined.
   * IME/Chinese via fill → overlay shows Chinese comment.
   * NO degradation: 4002-line and 20002-line files stay live-highlighted; the
     overlay updates in a few ms per keystroke (measured in-page).
   * Esc cancels: overlay removed, original text restored, disk untouched.
   * Ctrl+S saves: overlay removed, read-only view shows new lines/tokens,
     /api/code + temp file contain the edit.
E. Screenshots 56–59 (+57b sheet), no pageerror / console error.

The counter + xz_demo projects are copied to temp dirs and served by PRIVATE
backends (ephemeral ports); no repository example is modified and the shared
8765–8772 viewers are never touched.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from wavebridge.server import make_server  # noqa: E402

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
APPEND = "\n// hi 中文 note\nreg [3:0] x = 4'd9;"
XSS = "\n// <img src=x onerror=\"window.__xss=1\">\n/* <b>bold?</b> */"


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def http_json(url: str, data=None, timeout: float = 15.0):
    headers = {}
    body = None
    method = "GET"
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def copy_project(src_rel: str, prefix: str):
    """Copy a project (rtl/tb + runs/demo) to a temp dir, rewrite run.json."""
    tmp_root = tempfile.mkdtemp(prefix=prefix)
    src = os.path.join(ROOT, "examples", src_rel)
    proj = os.path.join(tmp_root, src_rel)
    run_dir = os.path.join(proj, "runs", "demo")
    os.makedirs(os.path.join(proj, "runs"), exist_ok=True)
    for name in os.listdir(src):
        if name == "runs":
            continue
        sp = os.path.join(src, name)
        dp = os.path.join(proj, name)
        if os.path.isdir(sp):
            shutil.copytree(sp, dp)
        else:
            shutil.copy2(sp, dp)
    shutil.copytree(os.path.join(src, "runs", "demo"), run_dir)
    rj_path = os.path.join(run_dir, "run.json")
    with open(rj_path, "r", encoding="utf-8") as fh:
        rj = json.load(fh)
    rj["project_dir"] = proj
    rj["run_dir"] = run_dir
    with open(rj_path, "w", encoding="utf-8") as fh:
        json.dump(rj, fh, ensure_ascii=False, indent=2)
    srv = make_server(run_dir, port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    return tmp_root, proj, run_dir, srv, f"http://127.0.0.1:{port}"


def norm(s: str) -> str:
    return (s or "").replace("\r\n", "\n")


def token_sel(text: str, line=None):
    sel = f'#code-view .tok[data-text="{text}"]'
    if line is not None:
        sel = f'#code-view .code-line[data-line="{line}"] .tok[data-text="{text}"]'
    return sel


CARDS_JS = """() => Array.from(document.querySelectorAll('#trace-body .trace-src')).map((n) => ({
  cls: n.className, originId: n.dataset.originId || '', file: n.dataset.file || '',
  line: n.dataset.line || '', col: n.dataset.col || '', endCol: n.dataset.endCol || '',
  match: n.dataset.match || '', active: n.dataset.active || '', signalPath: n.dataset.signalPath || '',
  index: Number(n.dataset.index), score: n.dataset.score || '',
  isBest: n.classList.contains('is-best'), isMatch: n.classList.contains('is-match'),
  isActive: n.classList.contains('is-active'), isCand: n.classList.contains('is-cand'),
  badge: (n.querySelector('.trace-src-badge') || {}).textContent || '',
  loc: (n.querySelector('.trace-src-loc') || {}).textContent || '',
  op: (n.querySelector('.trace-src-op') || {}).textContent || '',
  stmt: (n.querySelector('.trace-src-stmt') || {}).textContent || '',
  rhs: (n.querySelector('.trace-src-rhs') || {}).textContent || '',
  block: (n.querySelector('.trace-src-block-code') || {}).textContent || '',
  blockLine: (n.querySelector('.trace-src-block-line') || {}).textContent || '',
  conds: Array.from(n.querySelectorAll('.trace-cond')).map((c) => ({
    cls: c.className, mark: (c.querySelector('.trace-cond-mark') || {}).textContent || '',
    text: (c.querySelector('.trace-cond-text') || {}).textContent || '',
    val: (c.querySelector('.trace-cond-val') || {}).textContent || '', ok: c.dataset.ok || '' })),
  rhsval: (n.querySelector('.trace-src-rhsval-main') || {}).textContent || '',
  evalTick: (n.querySelector('.trace-src-evaltick') || {}).textContent || '',
  reasons: Array.from(n.querySelectorAll('.trace-src-reason')).map((r) => r.textContent),
  buttons: Array.from(n.querySelectorAll('.trace-src-actions button')).map((b) => b.textContent),
}))"""

GROUPS_JS = """() => Array.from(document.querySelectorAll('#trace-body .trace-src-group')).map((g) => ({
  path: g.dataset.signalPath || '', originCount: Number(g.dataset.originCount || 0),
  matchCount: Number(g.dataset.matchCount || 0),
  head: (g.querySelector('.trace-src-group-head') || {}).textContent || '',
  pathText: (g.querySelector('.trace-src-group-path') || {}).textContent || '',
  widthText: (g.querySelector('.trace-src-group-width') || {}).textContent || '',
  transText: (g.querySelector('.trace-src-group-trans') || {}).textContent || '',
  countText: (g.querySelector('.trace-src-group-count') || {}).textContent || '',
  none: (g.querySelector('.trace-src-none') || {}).textContent || '',
  cards: g.querySelectorAll('.trace-src').length,
}))"""

SIGS_JS = """() => Array.from(document.querySelectorAll('#trace-data-sig-list .trace-data-sig')).map((n) => ({
  path: n.dataset.path || '', originCount: Number(n.dataset.originCount || 0),
  matchCount: Number(n.dataset.matchCount || 0), value: n.dataset.value || '',
  text: n.textContent || '', isFocus: n.classList.contains('is-focus'),
  hasMatch: n.classList.contains('has-match'),
  valText: (n.querySelector('.trace-data-sig-val') || {}).textContent || '',
  transText: (n.querySelector('.trace-data-sig-trans') || {}).textContent || '',
  countText: (n.querySelector('.trace-data-sig-counts') || {}).textContent || '',
}))"""


EH_ROWS_JS = """() => Array.from(document.querySelectorAll('#code-editor-hl .eh-line')).map((n) => ({ line: Number(n.dataset.line), text: n.textContent }))"""


def main() -> int:
    # v0.29.0: signal tracing was replaced by a real backward driver trace
    # (see sigtrace.py + tests/e2e_v29_features.py).  This file exercises the
    # old v0.9 "same-name occurrence search" behaviour, which is no longer the
    # default (kept only behind /api/trace-data?legacy=1).  Skip it unless
    # explicitly requested with WAVEBRIDGE_LEGACY_TRACE_E2E=1.
    if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") != "1":
        print("SKIP e2e_v09_trace: legacy v0.9 same-name trace suite (set WAVEBRIDGE_LEGACY_TRACE_E2E=1 to run); "
              "the current signal trace is covered by e2e_v29_features.py / test_v29_sigtrace.py", flush=True)
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default=os.path.join(ROOT, "docs", "screenshots"))
    ap.add_argument("--report", default=os.path.join(ROOT, "tests", "e2e_v09_trace_report.json"))
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.shots, exist_ok=True)
    t_start = time.time()

    results = []

    def check(name: str, cond, detail: str = ""):
        ok = bool(cond)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:600]})
        print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"  [{str(detail)[:320]}]"), flush=True)
        return ok

    srv = srv2 = None
    tmp1 = tmp2 = None
    page = None
    page2 = None
    page_errors, console_errors, xz_page_errors, xz_console_errors = [], [], [], []
    screenshots = []
    section = "boot"

    def section_head(name):
        nonlocal section
        section = name
        print(f"\n--- {name} ---", flush=True)

    try:
        tmp1, proj, run_dir, srv, base = copy_project("counter", "wb-v09-counter-")
        tmp2, proj_xz, run_xz, srv2, base_xz = copy_project("xz_demo", "wb-v09-xz-")
        code0 = http_json(f"{base}/api/code?file=rtl/counter.v")
        orig_text = norm(code0.get("text", ""))
        orig_lines = len(orig_text.split("\n"))

        # ==================================================================== A
        section_head("A. API baselines (trace-data semantics)")

        def td(tick, text="q", signal="tb.dut.q", f="rtl/counter.v", line=16, col=28):
            params = {"text": text, "file": f, "line": line, "col": col}
            if tick is not None:
                params["tick"] = tick
            if signal:
                params["signal"] = signal
            return http_json(f"{base}/api/trace-data?" + urllib.parse.urlencode(params))

        raw_q = td(25000)
        s_q = raw_q["signals"][0] if raw_q.get("signals") else {}
        tr_q = s_q.get("transition") or {}
        check("A01 trace-data q@25000 with signal=tb.dut.q → best rtl/counter.v:45:12, match, score 135",
              raw_q.get("ok") is True and raw_q.get("best", {}).get("file") == "rtl/counter.v"
              and raw_q["best"]["line"] == 45 and raw_q["best"]["col"] == 12 and raw_q["best"]["match"] is True
              and raw_q["best"]["score"] == 135,
              raw_q.get("best"))
        check("A02 trace-data q@25000: 1 signal (2 origins, 1 match) → origins line 45 ✓ / line 42 ✗",
              len(raw_q["signals"]) == 1 and s_q.get("origin_count") == 2 and s_q.get("match_count") == 1
              and [o["line"] for o in raw_q["origins"]] == [45, 42]
              and [o["match"] for o in raw_q["origins"]] == [True, False],
              [(o.get("line"), o.get("match")) for o in raw_q.get("origins", [])])
        check("A03 transition q@25000: prev 00000000 → next 00000001 @25000, at=true",
              tr_q.get("prev") == "00000000" and tr_q.get("next") == "00000001" and tr_q.get("t") == 25000
              and tr_q.get("at") is True,
              tr_q)
        check("A04 origin 45 detail: op <=, rhs q_next, block line 40, cond !rst_n(negate,value 0,ok), RHS=1@24999, reasons",
              raw_q["origins"][0]["op"] == "<=" and raw_q["origins"][0]["rhs"] == "q_next"
              and raw_q["origins"][0]["stmt_text"] == "q <= q_next" and raw_q["origins"][0]["block_line"] == 40
              and raw_q["origins"][0]["conds"] == [{"text": "!rst_n", "negate": True, "value": 0, "ok": True}]
              and raw_q["origins"][0]["rhs_value"] == 1 and raw_q["origins"][0]["rhs_width"] == 8
              and raw_q["origins"][0]["rhs_known"] is True and raw_q["origins"][0]["eval_tick"] == 24999
              and raw_q["origins"][0]["reasons"] == ["RHS 求值 = 1，与游标处新值一致", "分支条件成立"],
              raw_q["origins"][0])

        wide = td(25000, signal="")
        check("A05 trace-data q@25000 without signal → 3 signals tb.dut.q / tb.u_small.q / tb.q, 4 origins, 2 matches",
              [s["path"] for s in wide["signals"]] == ["tb.dut.q", "tb.u_small.q", "tb.q"]
              and [s["origin_count"] for s in wide["signals"]] == [2, 2, 0]
              and [s["match_count"] for s in wide["signals"]] == [1, 1, 0]
              and len(wide["origins"]) == 4 and sum(1 for o in wide["origins"] if o["match"]) == 2,
              [(s["path"], s["origin_count"], s["match_count"]) for s in wide["signals"]])
        check("A06 trace-data q@60000: transition at 55000, at=false, prev 3→4; best still line 45 / RHS 4",
              td(60000)["signals"][0]["transition"]["t"] == 55000
              and td(60000)["signals"][0]["transition"]["at"] is False
              and td(60000)["signals"][0]["transition"]["prev"] == "00000011"
              and td(60000)["signals"][0]["transition"]["next"] == "00000100"
              and td(60000)["best"]["line"] == 45 and td(60000)["origins"][0]["rhs_value"] == 4,
              td(60000)["signals"][0]["transition"])
        check("A07 trace-data q@65000: prev 00000100 → next 00000101, best line 45 RHS 5",
              td(65000)["signals"][0]["transition"]["prev"] == "00000100"
              and td(65000)["signals"][0]["transition"]["next"] == "00000101"
              and td(65000)["signals"][0]["transition"]["t"] == 65000
              and td(65000)["best"]["line"] == 45 and td(65000)["origins"][0]["rhs_value"] == 5)
        r_qn = td(25000, text="q_next", signal="tb.dut.q_next", line=28, col=12)
        check("A08 trace-data q_next@25000 → best line 31 (`q_next = q + ...`), 3 origins; q_next is NOT the selected-row signal",
              r_qn["best"]["line"] == 31 and r_qn["origins"][0]["match"] is True
              and r_qn["origins"][0]["rhs_value"] == 2 and r_qn["signals"][0]["origin_count"] == 3
              and r_qn["signals"][0]["path"] == "tb.dut.q_next",
              r_qn.get("best"))
        r_none = td(None)
        check("A09 trace-data without tick → ok, empty signals/origins, best null (app falls back to v0.7)",
              r_none.get("ok") is True and r_none.get("signals") == [] and r_none.get("origins") == []
              and r_none.get("best") is None, r_none)
        r_par = http_json(f"{base_xz}/api/trace-data?text=parity&file=tb.sv&tick=130000&signal=tb.parity")
        check("A10 xz parity@130000 → signal present with origin_count 0, best null (no data source → old modal)",
              r_par.get("best") is None and r_par["origins"] == []
              and [(s["path"], s["origin_count"]) for s in r_par["signals"]] == [("tb.parity", 0)],
              r_par.get("signals"))
        r_mq = http_json(f"{base_xz}/api/trace-data?text=meta_q&file=tb.sv&tick=130000&signal=tb.meta_q")
        check("A11 xz meta_q@130000 → 1 origin tb.sv:176, match false, score 45 (single-source toast path)",
              r_mq["best"]["file"] == "tb.sv" and r_mq["best"]["line"] == 176
              and r_mq["best"]["match"] is False and r_mq["best"]["score"] == 45
              and len(r_mq["origins"]) == 1 and r_mq["origins"][0]["stmt_text"] == "meta_q = 1'b0",
              r_mq.get("best"))
        tr_par = http_json(f"{base_xz}/api/trace?" + urllib.parse.urlencode({"text": "parity", "file": "tb.sv"}))
        check("A12 xz /api/trace parity → 1 occurrence (tb.sv:95 decl) + signal tb.parity",
              len(tr_par["occurrences"]) == 1 and tr_par["occurrences"][0]["line"] == 95
              and tr_par["occurrences"][0]["role"] == "decl"
              and [s["path"] for s in tr_par["signals"]] == ["tb.parity"],
              tr_par.get("occurrences"))

        # ==================================================================== boot
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                        args=["--force-device-scale-factor=1", "--hide-scrollbars"])
            ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
            page = ctx.new_page()
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            def toast_texts(pg):
                return [t.strip() for t in pg.locator("#toast-host .toast .toast-msg").all_inner_texts()]

            def dismiss_toasts(pg):
                try:
                    pg.evaluate("() => document.querySelectorAll('#toast-host .toast .toast-x').forEach(b => b.click())")
                    pg.wait_for_timeout(200)
                except Exception:
                    pass

            def wait_toast(pg, needle, timeout=8000):
                pg.wait_for_function(
                    """(needle) => Array.from(document.querySelectorAll('#toast-host .toast .toast-msg'))
                                      .some((n) => (n.textContent || '').includes(needle))""",
                    arg=needle, timeout=timeout)

            def modal_open(pg):
                return pg.evaluate("""() => { const m = document.querySelector('#trace-modal');
                    return !!m && !m.hidden && m.classList.contains('is-open'); }""")

            def wait_modal_open(pg, timeout=8000):
                pg.wait_for_function("""() => { const m = document.querySelector('#trace-modal');
                    return !!m && !m.hidden && m.classList.contains('is-open'); }""", timeout=timeout)

            def wait_modal_closed(pg, timeout=5000):
                pg.wait_for_function("""() => { const m = document.querySelector('#trace-modal');
                    return !m || m.hidden || !m.classList.contains('is-open'); }""", timeout=timeout)

            def active_line(pg):
                return pg.evaluate("""() => { const n = document.querySelector('#code-view .code-line.is-active');
                    return n ? Number(n.dataset.line) : null; }""")

            def wait_active_line(pg, line, timeout=8000):
                pg.wait_for_function("""(line) => { const n = document.querySelector('#code-view .code-line.is-active');
                    return !!n && Number(n.dataset.line) === line; }""", arg=line, timeout=timeout)

            def wait_tok(pg, text, line=None, timeout=8000):
                pg.wait_for_function("""(sel) => !!document.querySelector(sel)""",
                                     arg=token_sel(text, line), timeout=timeout)

            def wait_source(pg, file, timeout=8000):
                pg.wait_for_function("""(file) => { const s = window.__wavebridge.app.source;
                    return s.activeFile === file && !!document.querySelector('#code-view .code-line .tok'); }""",
                    arg=file, timeout=timeout)

            section_head("B. boot / trace context contract (counter)")
            page.goto(base + "/", wait_until="domcontentloaded")
            page.wait_for_function(
                """() => window.__wavebridge && !!window.__wavebridge.app.session
                         && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                timeout=25000)
            page.wait_for_timeout(350)
            check("B01 boot: no page errors, debug hook window.__wavebridgeTrace present (traceDataAt/showTraceData/lastData)",
                  not page_errors and not console_errors
                  and page.evaluate("""() => { const t = window.__wavebridgeTrace;
                      return !!t && typeof t.traceDataAt === 'function' && typeof t.showTraceData === 'function'
                             && typeof t.traceToken === 'function' && 'lastData' in t; }"""),
                  (page_errors[:2], console_errors[:2]))
            check("B02 boot: source panel starts empty, source.js injected /src/editlive.css + trace sheet shell present",
                  page.locator("#code-empty").is_visible()
                  and page.evaluate("""() => !!document.querySelector('link[data-wb-css="/src/editlive.css"]')""")
                  and page.evaluate("""() => !!document.querySelector('#dock-tab-trace') && !!document.querySelector('#sheet-trace')"""),
                  page.evaluate("""() => Array.from(document.querySelectorAll('link[rel=stylesheet]')).map(l => l.getAttribute('href'))"""))

            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
            page.wait_for_function("""() => window.__wavebridge.app.wave.rows.some(r => r.sig.path === 'tb.dut.q')""", timeout=8000)
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(25000, 'a')")
            page.wait_for_timeout(120)
            page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
            wait_source(page, "rtl/counter.v")
            page.wait_for_timeout(250)
            page.evaluate("""() => { const w = window.__wavebridge.app.wave;
                const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.selectRow(r.id); }""")
            page.wait_for_timeout(150)
            ctx_q = page.evaluate("() => window.__wavebridge.app.source.getTraceContext('q')")
            ctx_qn = page.evaluate("() => window.__wavebridge.app.source.getTraceContext('q_next')")
            check("B03 getTraceContext('q') with tb.dut.q selected @25000 → {tick:25000, signalPath:'tb.dut.q', signalName:'q'}",
                  ctx_q == {"tick": 25000, "signalPath": "tb.dut.q", "signalName": "q"}, ctx_q)
            check("B04 getTraceContext('q_next') → signalPath '' (row name mismatch → old v0.7 path)",
                  ctx_qn.get("signalPath") == "" and ctx_qn.get("signalName") == "", ctx_qn)
            check("B05 wave row tb.dut.q selected, cursor A = 25000 ps, source active rtl/counter.v with 39 tokens",
                  page.evaluate("() => window.__wavebridge.app.wave.cursor") == 25000
                  and page.evaluate("() => window.__wavebridge.app.wave.selectedId") == "2"
                  and page.locator("#code-view .tok").count() == 39
                  and page.locator("#code-view .code-line").count() == orig_lines,
                  page.locator("#code-view .tok").count())
            dismiss_toasts(page)

            # ================================================================ C
            section_head("C. data-aware double-click on token q → auto-jump best + 信号追踪 bottom sheet (NO modal)")
            page.locator(token_sel("q", 16)).first.dblclick()
            wait_active_line(page, 45)
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#sheet-trace .tsrc').length === 4; }""", timeout=8000)
            page.wait_for_timeout(260)
            check("C01 double-click q token (line 16) → auto-jumped to rtl/counter.v:45 (active line + .is-flash on line & token q)",
                  active_line(page) == 45
                  and page.evaluate("""() => !!document.querySelector('#code-view .code-line[data-line="45"].is-active')""")
                  and page.evaluate("""() => !!document.querySelector('#code-view .code-line[data-line="45"] .tok.is-flash')""")
                  and page.evaluate("""() => !!document.querySelector('#code-view .code-line[data-line="45"].is-flash')"""),
                  (active_line(page), page.evaluate("""() => document.querySelector('#code-view .code-line[data-line="45"]').className""")))
            sheet_flow = page.evaluate("""() => ({ modal: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                dataSheet: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                sheetHidden: (() => { const s = document.querySelector('#sheet-trace'); return !s || s.hidden; })(),
                cards: Array.from(document.querySelectorAll('#sheet-trace .tsrc')).map((n) => ({ best: n.classList.contains('is-best'), file: n.dataset.file, line: n.dataset.line })),
                sheetText: (document.querySelector('#sheet-trace') || {}).textContent || '',
                mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null,
                bestLine: window.__wavebridgeTrace.lastData ? window.__wavebridgeTrace.lastData.best.line : null,
                badge: document.querySelector('#dock-trace-badge') ? document.querySelector('#dock-trace-badge').textContent : '',
                toasts: Array.from(document.querySelectorAll('#toast-host .toast .toast-msg')).map((n) => n.textContent) })""")
            check("C01a double-click q → #trace-modal stays hidden; _trace.mode 'data' (best 45); bottom 信号追踪 sheet auto-shown (data-sheet=trace) with 4 .tsrc cards, first ★ best rtl/counter.v:45, badge 4",
                  sheet_flow["modal"] is False and sheet_flow["dataSheet"] == "trace" and sheet_flow["sheetHidden"] is False
                  and len(sheet_flow["cards"]) == 4 and sheet_flow["cards"][0]["best"] is True
                  and sheet_flow["cards"][0]["file"] == "rtl/counter.v" and sheet_flow["cards"][0]["line"] == "45"
                  and "已自动跳转到最佳来源 rtl/counter.v:45" in sheet_flow["sheetText"]
                  and "发现 4 个候选源头（2 个匹配）" in sheet_flow["sheetText"]
                  and "tb.u_small.q" in sheet_flow["sheetText"] and "tb.q" in sheet_flow["sheetText"]
                  and sheet_flow["mode"] == "data" and sheet_flow["bestLine"] == 45 and sheet_flow["badge"] == "4",
                  {k: (v[:200] if isinstance(v, str) else v) for k, v in sheet_flow.items()})
            check("C01b multi-source toast: '已跳转到最佳来源 rtl/counter.v:45（…另 3 个候选已列在「信号追踪」）'",
                  any(("已跳转到最佳来源 rtl/counter.v:45" in t) and ("另 3 个候选已列在「信号追踪」" in t) for t in sheet_flow["toasts"]),
                  sheet_flow["toasts"])
            # screenshot 58: bottom 信号追踪 sheet with all 4 candidate cards (auto-shown, no modal)
            dismiss_toasts(page)
            page.wait_for_timeout(150)
            page.screenshot(path=os.path.join(args.shots, "58-trace-sheet-candidates.png"))
            shot58 = os.path.join(args.shots, "58-trace-sheet-candidates.png")
            screenshots.append("58-trace-sheet-candidates.png")
            check("C01c screenshot 58-trace-sheet-candidates.png saved (>30KB, 1600×960: no modal, jump to line 45, bottom 信号追踪 sheet with 4 candidate cards)",
                  os.path.exists(shot58) and os.path.getsize(shot58) > 30000,
                  os.path.getsize(shot58) if os.path.exists(shot58) else "missing")
            # The data view of #trace-modal is no longer reached from any user flow; it
            # stays as an explicit debug entry (showTraceData).  The checks below drive
            # it through that call so the modal's keyboard / 全部出处 coverage is kept.
            opened = page.evaluate("() => window.__wavebridgeTrace.showTraceData(window.__wavebridgeTrace.lastData)")
            wait_modal_open(page)
            page.wait_for_function("""() => !!document.querySelector('#trace-body .trace-src')""", timeout=8000)
            page.wait_for_timeout(200)
            check("C01d explicit debug entry showTraceData(data) opens #trace-modal 信号追踪（数据） view: 4 cards, title 信号追踪 · q",
                  opened is True and modal_open(page) and page.locator("#trace-title").inner_text() == "信号追踪 · q"
                  and len(page.evaluate(CARDS_JS)) == 4,
                  (opened, modal_open(page), page.locator("#trace-title").inner_text() if modal_open(page) else ""))
            check("C02 modal open on 信号追踪 view: title '信号追踪 · q', two tabs, data tab active",
                  modal_open(page) and page.locator("#trace-title").inner_text() == "信号追踪 · q"
                  and page.locator("#trace-tabs").is_visible()
                  and page.locator("#trace-tab-data").inner_text().strip().endswith("信号追踪（数据）")
                  and page.locator("#trace-tab-occ").inner_text().strip().endswith("全部出处")
                  and "is-active" in (page.locator("#trace-tab-data").get_attribute("class") or "")
                  and page.locator("#trace-tab-data").get_attribute("aria-selected") == "true"
                  and page.locator("#trace-tab-occ").get_attribute("aria-selected") == "false",
                  page.locator("#trace-tabs").inner_text() if page.locator("#trace-tabs").count() else "no tabs")
            summary = page.evaluate("() => document.querySelector('#trace-data-summary').textContent || ''")
            check("C03 #trace-data-summary: 游标 A = 25000 ps · q 由 00000000 → 00000001 @25000 · 信号 tb.dut.q · 找到 4 个候选源头，2 个匹配",
                  "游标 A = 25000 ps" in summary and "q 由 00000000 → 00000001" in summary
                  and "变化于 25000 ps" in summary and "信号 tb.dut.q" in summary
                  and "找到 4 个候选源头，2 个匹配" in summary, summary)
            multi_note = page.locator("#trace-multi-note").inner_text()
            check("C04 #trace-multi-note (debug modal, not auto-jumped): 发现 4 个候选源头（2 个匹配）——最佳来源为 rtl/counter.v:45；其余来源如下",
                  "发现 4 个候选源头（2 个匹配）" in multi_note and "最佳来源为 rtl/counter.v:45" in multi_note,
                  multi_note)
            cards = page.evaluate(CARDS_JS)
            groups = page.evaluate(GROUPS_JS)
            check("C05 4 .trace-src cards in backend order: 45(★) / 42 / u_small 45 / u_small 42; data-origin-id/file/line/col/match/active",
                  len(cards) == 4
                  and [(c["line"], c["match"], c["active"], c["isBest"], c["isMatch"], c["signalPath"]) for c in cards]
                  == [("45", "1", "1", True, True, "tb.dut.q"), ("42", "0", "0", False, False, "tb.dut.q"),
                      ("45", "1", "1", False, True, "tb.u_small.q"), ("42", "0", "0", False, False, "tb.u_small.q")]
                  and [c["originId"] for c in cards] == ["tb.dut.q@rtl/counter.v:45:12", "tb.dut.q@rtl/counter.v:42:12",
                                                           "tb.u_small.q@rtl/counter.v:45:12", "tb.u_small.q@rtl/counter.v:42:12"]
                  and all(c["file"] == "rtl/counter.v" for c in cards)
                  and cards[0]["col"] == "12" and cards[0]["endCol"] == "13",
                  [(c["originId"], c["isBest"], c["isMatch"]) for c in cards])
            check("C06 exactly one ★ 最佳来源 (`.is-best`): first card; sibling tb.u_small.q:45 is ✓ 匹配 but NOT best",
                  sum(1 for c in cards if c["isBest"]) == 1 and cards[0]["badge"] == "★ 最佳来源"
                  and cards[0]["isActive"] is True and cards[1]["badge"] == "候选"
                  and cards[2]["badge"] == "✓ 匹配" and cards[2]["isBest"] is False
                  and cards[3]["badge"] == "候选",
                  [(c["badge"], c["isBest"], c["isActive"]) for c in cards])
            c0, c1 = cards[0], cards[1]
            check("C07 best card: loc rtl/counter.v:45:12, op '<= 非阻塞', score 135, stmt 'q <= q_next' with RHS span 'q_next'",
                  c0["loc"] == "rtl/counter.v:45:12" and c0["op"] == "<= 非阻塞" and c0["score"] == "135"
                  and c0["stmt"] == "q <= q_next" and c0["rhs"] == "q_next",
                  (c0["loc"], c0["op"], c0["score"], c0["stmt"], c0["rhs"]))
            check("C08 best card block: always @(posedge clk or negedge rst_n) … L40; cond '✓ 成立' '!rst_n（else 分支）' = 0; RHS 求值 = 1（8 bit）@24999",
                  "always @(posedge clk or negedge rst_n)" in c0["block"] and c0["blockLine"] == "L40"
                  and len(c0["conds"]) == 1 and c0["conds"][0]["cls"].endswith("is-ok")
                  and c0["conds"][0]["mark"] == "✓ 成立"
                  and c0["conds"][0]["text"] == "!rst_n（else 分支）" and c0["conds"][0]["val"] == "= 0"
                  and c0["rhsval"] == "RHS 求值 = 1（8 bit）" and "24999 ps" in c0["evalTick"],
                  (c0["block"], c0["blockLine"], c0["conds"], c0["rhsval"], c0["evalTick"]))
            check("C09 best card reasons: 'RHS 求值 = 1，与游标处新值一致' + '分支条件成立'; buttons 跳转到此处 / 在全部出处中查看",
                  c0["reasons"] == ["RHS 求值 = 1，与游标处新值一致", "分支条件成立"]
                  and c0["buttons"] == ["跳转到此处", "在全部出处中查看"],
                  (c0["reasons"], c0["buttons"]))
            check("C10 candidate card (line 42): loc :42:12, op '<= 非阻塞', stmt 'q <= START', RHS 'START', '✗ 不成立' '!rst_n', RHS 求值 = 0（8 bit）",
                  c1["loc"] == "rtl/counter.v:42:12" and c1["op"] == "<= 非阻塞" and c1["stmt"] == "q <= START"
                  and c1["rhs"] == "START" and c1["isCand"] is True
                  and c1["conds"][0]["cls"].endswith("is-bad") and c1["conds"][0]["mark"] == "✗ 不成立"
                  and c1["conds"][0]["text"] == "!rst_n" and c1["conds"][0]["val"] == "= 0"
                  and c1["rhsval"] == "RHS 求值 = 0（8 bit）",
                  (c1["loc"], c1["stmt"], c1["rhs"], c1["conds"], c1["rhsval"]))
            check("C11 candidate card reasons: 'RHS 求值 = 0，与游标处新值 1 不一致' + '分支条件不成立（该赋值此刻不会执行）'; score -45",
                  c1["reasons"] == ["RHS 求值 = 0，与游标处新值 1 不一致", "分支条件不成立（该赋值此刻不会执行）"]
                  and c1["score"] == "-45", (c1["reasons"], c1["score"]))
            check("C12 groups: tb.dut.q (2/1), tb.u_small.q (2/1), tb.q (0/0) with 过渡 … @25000 ps and 匹配 x / 候选 y headers",
                  [g["path"] for g in groups] == ["tb.dut.q", "tb.u_small.q", "tb.q"]
                  and [(g["originCount"], g["matchCount"], g["cards"]) for g in groups] == [(2, 1, 2), (2, 1, 2), (0, 0, 0)]
                  and "过渡 00000000 → 00000001 @ 25000 ps" in groups[0]["transText"]
                  and "过渡 0000 → 0001 @ 25000 ps" in groups[1]["transText"]
                  and "过渡 00000000 → 00000001 @ 25000 ps" in groups[2]["transText"]
                  and "匹配 1 / 候选 2" in groups[0]["countText"] and "匹配 0 / 候选 0" in groups[2]["countText"],
                  [(g["path"], g["transText"], g["countText"]) for g in groups])
            check("C13 tb.q group (0 origins): hint '未找到针对该信号的赋值语句（可能是 testbench 直接驱动 / 端口 / 数组 / 不支持语法）'",
                  "未找到针对该信号的赋值语句" in groups[2]["none"]
                  and "testbench 直接驱动" in groups[2]["none"]
                  and "不支持语法" in groups[2]["none"], groups[2]["none"])
            sigs = page.evaluate(SIGS_JS)
            check("C14 right column: 3 signal cards tb.dut.q/tb.u_small.q/tb.q; values 8'h01 / 4'h1 / 8'h01; counts & focus",
                  [s["path"] for s in sigs] == ["tb.dut.q", "tb.u_small.q", "tb.q"]
                  and [s["valText"] for s in sigs] == ["8'h01", "4'h1", "8'h01"]
                  and [s["value"] for s in sigs] == ["00000001", "0001", "00000001"]
                  and sigs[0]["isFocus"] is True and sigs[0]["hasMatch"] is True
                  and "候选源头 2 · 匹配 1" in sigs[0]["countText"] and "候选源头 0 · 匹配 0" in sigs[2]["countText"]
                  and "00000000 → 00000001 @ 25000 ps" in sigs[0]["transText"],
                  [(s["path"], s["valText"], s["countText"]) for s in sigs])
            check("C15 tab meta '2 个匹配 / 4 个候选', src head count '4 候选 · 2 匹配', sig count 3 个",
                  page.locator("#trace-tab-meta").inner_text() == "2 个匹配 / 4 个候选"
                  and page.locator("#trace-src-count").inner_text() == "4 候选 · 2 匹配"
                  and page.locator("#trace-sig-count").inner_text() == "3 个",
                  (page.locator("#trace-tab-meta").inner_text(), page.locator("#trace-src-count").inner_text()))

            # debug-only screenshot of the legacy data modal (not a deliverable: the
            # user-facing 58 screenshot is the bottom sheet above)
            dismiss_toasts(page)
            dbg58 = os.path.join(tempfile.gettempdir(), "wb-trace-data-modal-debug.png")
            page.screenshot(path=dbg58)
            check("C16 (debug entry only) legacy 信号追踪（数据） modal renders 4 cards with best highlighted",
                  os.path.exists(dbg58) and os.path.getsize(dbg58) > 30000 and len(page.evaluate(CARDS_JS)) == 4,
                  os.path.getsize(dbg58) if os.path.exists(dbg58) else "missing")

            # ================================================================ D
            section_head("D. keyboard nav, tabs (全部出处), jump buttons")
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(80)
            c_after_down = page.evaluate(CARDS_JS)
            check("D01 ArrowDown moves active .trace-src from card 0 → card 1 (line 42); exactly one .is-active",
                  sum(1 for c in c_after_down if c["isActive"]) == 1 and c_after_down[1]["isActive"] is True,
                  [(c["line"], c["isActive"]) for c in c_after_down])
            page.keyboard.press("End")
            page.wait_for_timeout(80)
            c_after_end = page.evaluate(CARDS_JS)
            end_ok = c_after_end[3]["isActive"] is True and sum(1 for c in c_after_end if c["isActive"]) == 1
            page.keyboard.press("Home")
            page.wait_for_timeout(80)
            home_cards = page.evaluate(CARDS_JS)
            check("D02 End → last card (index 3, tb.u_small.q:42); Home → first (index 0, ★ best)",
                  end_ok and home_cards[0]["isActive"] is True
                  and sum(1 for c in home_cards if c["isActive"]) == 1,
                  ([(c["line"], c["isActive"]) for c in c_after_end], [(c["line"], c["isActive"]) for c in home_cards]))
            # click card 1 (not a button) selects it
            page.locator("#trace-body .trace-src").nth(1).click(position={"x": 16, "y": 12})
            page.wait_for_timeout(80)
            check("D03 clicking a card body (not a button) selects it as keyboard-active (index 1)",
                  page.evaluate(CARDS_JS)[1]["isActive"] is True
                  and sum(1 for c in page.evaluate(CARDS_JS) if c["isActive"]) == 1)

            # "在全部出处中查看" on candidate card (index 1 → line 42)
            page.locator("#trace-body .trace-src").nth(1).locator(".trace-src-occ").click()
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(180)
            occ_infos = page.evaluate("""() => Array.from(document.querySelectorAll('#trace-occ-list .trace-occ')).map((n) => ({
                idx: Number(n.dataset.index), file: n.dataset.file, line: Number(n.dataset.line), col: Number(n.dataset.col),
                role: n.dataset.role, active: n.classList.contains('is-active'), current: n.classList.contains('is-current') }))""")
            check("D04 在全部出处中查看 → occ tab loads /api/trace lazily: 26 occurrences, A stays on the data tab (aria-selected), title '代码追踪 · q'",
                  len(occ_infos) == 26 and page.locator("#trace-tab-occ").get_attribute("aria-selected") == "true"
                  and page.locator("#trace-tab-data").get_attribute("aria-selected") == "false"
                  and page.locator("#trace-title").inner_text() == "代码追踪 · q"
                  and page.locator("#trace-tabs").is_visible(),
                  (len(occ_infos), page.locator("#trace-title").inner_text()))
            act = [o for o in occ_infos if o["active"]]
            check("D05 occ view locates the clicked origin: active .trace-occ is rtl/counter.v:42 (index 10), current marker on the declaration (line 16)",
                  len(act) == 1 and act[0]["file"] == "rtl/counter.v" and act[0]["line"] == 42
                  and any(o["current"] and o["line"] == 16 and o["role"] == "decl" for o in occ_infos),
                  act)
            page.locator("#trace-tab-data").click()
            page.wait_for_timeout(150)
            cards_back = page.evaluate(CARDS_JS)
            check("D06 click 信号追踪（数据） tab → data view restored (4 cards, ★ best active, title 信号追踪 · q, multi note)",
                  len(cards_back) == 4 and cards_back[0]["isBest"] is True and cards_back[0]["isActive"] is True
                  and page.locator("#trace-title").inner_text() == "信号追踪 · q"
                  and page.locator("#trace-multi-note").is_visible()
                  and page.locator("#trace-data-summary").is_visible())
            # ArrowDown + Enter on candidate (line 42) → jump + close
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(60)
            page.keyboard.press("Enter")
            wait_modal_closed(page)
            wait_active_line(page, 42)
            page.wait_for_timeout(120)
            check("D07 ArrowDown + Enter on candidate card → jumps to rtl/counter.v:42, closes modal, token q@42 flashes",
                  active_line(page) == 42
                  and page.evaluate("""() => !!document.querySelector('#code-view .code-line[data-line="42"] .tok.is-flash')""")
                  and not modal_open(page),
                  (active_line(page), modal_open(page)))

            # ✓ 跳转到此处 button on the best card (debug modal, opened explicitly) → back to line 45
            page.evaluate("() => window.__wavebridgeTrace.showTraceData(window.__wavebridgeTrace.lastData)")
            wait_modal_open(page)
            page.wait_for_function("""() => !!document.querySelector('#trace-body .trace-src')""", timeout=8000)
            page.wait_for_timeout(150)
            page.locator("#trace-body .trace-src").nth(0).locator(".trace-src-jump").click()
            wait_modal_closed(page)
            wait_active_line(page, 45)
            check("D08 跳转到此处 button on ★ best card → modal closes, active line = 45 (rtl/counter.v)",
                  active_line(page) == 45 and not modal_open(page) and page.locator("#code-view .code-line.is-flash").count() == 1,
                  (active_line(page), modal_open(page)))
            page.wait_for_timeout(150)
            check("D09 after jump modal body is cleared, tabs hidden; source panel has no modal residue",
                  page.locator("#trace-body .trace-src").count() == 0
                  and page.locator("#trace-body *").count() == 0
                  and page.locator("#trace-tabs").is_hidden()
                  and page.evaluate("() => window.__wavebridge.app.source._trace === null"),
                  page.locator("#trace-body").inner_text()[:80])

            # ================================================================ E
            section_head("E. screenshots 57/57b, no-modal flow, Shift+double-click, fallbacks, row double-click")
            # Reset source scroll to line 16 area for the screenshot flow
            dismiss_toasts(page)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(250)
            page.locator(token_sel("q", 16)).first.dblclick()
            wait_active_line(page, 45)
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#sheet-trace .tsrc').length === 4; }""", timeout=8000)
            page.wait_for_timeout(250)
            e1 = page.evaluate("""() => ({ modal: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                sheet: (() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden; })(),
                ds: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                flash: !!document.querySelector('#code-view .code-line[data-line="45"] .tok.is-flash'),
                mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null })""")
            check("E01 double-click q → auto-jump line 45 (token flash stays on), #trace-modal NOT opened, bottom 信号追踪 sheet auto-shown with 4 candidates; _trace.mode 'data'",
                  e1["modal"] is False and e1["sheet"] is True and e1["ds"] == "trace" and e1["active"] == 45
                  and e1["flash"] is True and e1["mode"] == "data",
                  e1)
            badge = page.evaluate("""() => { const b = document.querySelector('#dock-trace-badge'); return b ? {hidden: b.hidden, text: b.textContent} : null; }""")
            check("E02 bottom dock 信号追踪 tab badge shows 4 candidates after onTraceData(data, meta) (shell sheet fed)",
                  badge and badge["hidden"] is False and badge["text"] == "4"
                  and page.evaluate("""() => { const t = window.__wavebridgeTrace.lastData; return !!t && t.origins.length === 4 && t.best.line === 45; }"""),
                  badge)
            dismiss_toasts(page)
            page.screenshot(path=os.path.join(args.shots, "57-trace-data-jump.png"))
            shot57 = os.path.join(args.shots, "57-trace-data-jump.png")
            screenshots.append("57-trace-data-jump.png")
            check("E03 screenshot 57-trace-data-jump.png saved (>30KB): q token flash at line 45 + bottom 信号追踪 sheet (4 candidates, no modal)",
                  os.path.exists(shot57) and os.path.getsize(shot57) > 30000,
                  os.path.getsize(shot57) if os.path.exists(shot57) else "missing")
            # open the bottom trace sheet (lists all sources) → extra shot 57b
            if page.locator("#sheet-trace").is_hidden():
                page.locator("#dock-tab-trace").click()
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden; }""", timeout=5000)
            page.wait_for_timeout(350)
            sheet_txt = page.locator("#sheet-trace").inner_text()
            check("E04 信号追踪 bottom sheet lists the 4 sources: best rtl/counter.v:45, candidate :42, tb.u_small.q group, tb.q no-source hint",
                  "已自动跳转到最佳来源 rtl/counter.v:45" in sheet_txt and "rtl/counter.v:42" in sheet_txt
                  and "tb.u_small.q" in sheet_txt and "tb.q" in sheet_txt
                  and "发现 4 个候选源头（2 个匹配）" in sheet_txt,
                  sheet_txt[:220])
            page.screenshot(path=os.path.join(args.shots, "57b-trace-data-sheet.png"))
            screenshots.append("57b-trace-data-sheet.png")
            # sheet 「全部出处…」 button → old all-occurrences modal (payload._tok.forceOcc)
            page.locator("#trace-sheet-occ").click()
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(200)
            e04b = page.evaluate("""() => { const m = document.querySelector('#trace-modal');
                return { open: !!m && !m.hidden, title: document.querySelector('#trace-title').textContent,
                         occ: document.querySelectorAll('#trace-occ-list .trace-occ').length,
                         mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null,
                         isCur: (() => { const n = document.querySelector('#trace-occ-list .trace-occ.is-current'); return n ? { file: n.dataset.file, line: n.dataset.line } : null; })(),
                         active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })() }; }""")
            check("E04b 信号追踪 sheet 「全部出处…」 → old 代码追踪 · q modal: 26 occurrences, mode 'occ', current marker on the clicked decl rtl/counter.v:16, jump stays at line 45",
                  e04b["open"] and e04b["title"] == "代码追踪 · q" and e04b["occ"] == 26 and e04b["mode"] == "occ"
                  and e04b["isCur"] == {"file": "rtl/counter.v", "line": "16"} and e04b["active"] == 45,
                  e04b)
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(150)
            page.locator("#dock-tab-wave").click()
            page.wait_for_timeout(300)

            # Shift+double-click → forced old view (no auto jump)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(250)
            check("E05 precondition: active line 16, cursor 25000, tb.dut.q still selected",
                  active_line(page) == 16 and page.evaluate("() => window.__wavebridge.app.wave.cursor") == 25000
                  and page.evaluate("() => window.__wavebridge.app.wave.selectedId") == "2")
            page.locator(token_sel("q", 16)).first.dblclick(modifiers=["Shift"])
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(200)
            occ_shift = page.locator("#trace-occ-list .trace-occ").count()
            check("E06 Shift+double-click q token → forced old 全部出处 view: title 代码追踪 · q, tabs hidden, 26 occurrences, NO auto-jump (line stays 16)",
                  modal_open(page) and page.locator("#trace-title").inner_text() == "代码追踪 · q"
                  and page.locator("#trace-tabs").is_hidden() and occ_shift == 26
                  and active_line(page) == 16 and page.locator("#trace-body .trace-src").count() == 0
                  and page.evaluate("() => window.__wavebridge.app.source._trace.mode") == "occ",
                  (active_line(page), occ_shift, page.locator("#trace-tabs").is_hidden()))
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(150)

            # tick=null context → old view
            page.evaluate("""() => { const s = window.__wavebridge.app.source; window.__origCtx = s.getTraceContext;
                s.getTraceContext = () => ({ tick: null, signalPath: 'tb.dut.q', signalName: 'q' }); }""")
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(200)
            page.locator(token_sel("q", 16)).first.dblclick()
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(180)
            check("E07 tick=null context → v0.7 old view (tabs hidden, 26 occurrences, line stays 16, _trace.mode === 'occ')",
                  page.locator("#trace-title").inner_text() == "代码追踪 · q"
                  and page.locator("#trace-tabs").is_hidden() and page.locator("#trace-occ-list .trace-occ").count() == 26
                  and active_line(page) == 16
                  and page.evaluate("() => window.__wavebridge.app.source._trace.mode") == "occ",
                  active_line(page))
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.evaluate("""() => { const s = window.__wavebridge.app.source; if (window.__origCtx) s.getTraceContext = window.__origCtx; }""")
            page.wait_for_timeout(120)

            # q_next token while only tb.dut.q in wave → row mismatch → old view
            page.locator('#code-view .tok[data-text="q_next"]').first.dblclick()
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(180)
            qnext_occ = len(http_json(f"{base}/api/trace?text=q_next&file=rtl/counter.v").get("occurrences", []))
            check("E08 q_next token with tb.dut.q selected → signalName mismatch → old view: title 代码追踪 · q_next, tabs hidden, occurrences listed",
                  page.locator("#trace-title").inner_text() == "代码追踪 · q_next"
                  and page.locator("#trace-tabs").is_hidden()
                  and qnext_occ > 0 and page.locator("#trace-occ-list .trace-occ").count() == qnext_occ
                  and page.evaluate("() => window.__wavebridge.app.source._trace.mode") == "occ",
                  (page.locator("#trace-title").inner_text(), page.locator("#trace-occ-list .trace-occ").count(), qnext_occ))
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(120)

            # traceDataAt without signalPath → wide result (4 origins) → jump best + sheet, NO modal
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(200)
            res = page.evaluate("""async () => { const r = await window.__wavebridgeTrace.traceDataAt({
                text: 'q', file: 'rtl/counter.v', line: 16, col: 28, tick: 25000, signalPath: '' });
                return { best: r.best, n: r.data ? r.data.origins.length : -1, sigs: r.data ? r.data.signals.length : -1,
                         multi: r.multi, fallback: r.fallback, tick: r.data ? r.data.tick : null }; }""")
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#sheet-trace .tsrc').length === 4 && !!document.querySelector('#sheet-trace .tsrc.is-best'); }""", timeout=8000)
            wait_active_line(page, 45)
            page.wait_for_timeout(200)
            e09 = page.evaluate("""() => ({ modal: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                ds: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                cards: document.querySelectorAll('#sheet-trace .tsrc').length,
                best: (document.querySelector('#sheet-trace .tsrc.is-best') || {}).dataset ? document.querySelector('#sheet-trace .tsrc.is-best').dataset.line : null,
                mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null,
                active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                sheetText: (document.querySelector('#sheet-trace') || {}).textContent || '' })""")
            check("E09 traceDataAt({...tick:25000, signalPath:''}) → wide data: best 45, 4 origins, 3 signals, multi; auto-jump line 45, NO modal, 信号追踪 sheet auto-shown with 4 candidates (best 45)",
                  res["best"]["line"] == 45 and res["n"] == 4 and res["sigs"] == 3 and res["multi"] is True
                  and res["fallback"] is False and res["tick"] == 25000
                  and e09["modal"] is False and e09["ds"] == "trace" and e09["cards"] == 4
                  and e09["best"] == "45" and e09["mode"] == "data" and e09["active"] == 45
                  and "已自动跳转到最佳来源 rtl/counter.v:45" in e09["sheetText"],
                  (res, e09))
            page.wait_for_timeout(120)

            # traceDataAt with tick null → old modal
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(200)
            res_null = page.evaluate("""async () => { const r = await window.__wavebridgeTrace.traceDataAt({
                text: 'q', file: 'rtl/counter.v', line: 16, col: 28, tick: null, signalPath: 'tb.dut.q' });
                return { best: r.best, fallback: r.fallback, hasData: !!r.data }; }""")
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(150)
            check("E10 traceDataAt with tick:null → fallback:true, best null, old 全部出处 modal (26 occ), line unchanged 16",
                  res_null["best"] is None and res_null["fallback"] is True and res_null["hasData"] is False
                  and page.locator("#trace-occ-list .trace-occ").count() == 26
                  and page.locator("#trace-tabs").is_hidden() and active_line(page) == 16,
                  res_null)
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(120)

            # row double-click on the 1-bit row tb.en (after adding it) → traceDataAt → jump best + sheet, NO modal
            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.en')")
            page.wait_for_function("""() => window.__wavebridge.app.wave.rows.some(r => r.sig.path === 'tb.en')""", timeout=8000)
            page.wait_for_timeout(350)
            dismiss_toasts(page)
            # The bottom 信号追踪 sheet replaces the wave body while it is active — go
            # back to the wave sheet so the 1-bit row labels are visible again.
            page.locator("#dock-tab-wave").click()
            page.wait_for_timeout(300)
            en_row_id = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.en'); return r ? r.id : null; }""")
            en_row = page.locator(f'.wave-row:has(.row-name[title*="tb.en"])').first
            row_name = page.locator('#wave-labels .wave-row .row-name[title="tb.en"]').first
            # Real gesture: double-click the 1-bit row's name label.  (The first
            # click also fires the v0.7 jump-to-source; the dblclick handler then
            # runs traceFromRow — if that race swallowed the dblclick, retry once.)
            en_trace_opened = False
            for attempt in range(3):
                row_name.dblclick()
                try:
                    page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); if (!s || s.hidden) return false;
                        const cs = Array.from(document.querySelectorAll('#sheet-trace .tsrc'));
                        return cs.length === 2 && cs.some((n) => n.classList.contains('is-best') && n.dataset.file === 'tb/tb.v' && n.dataset.line === '88'); }""", timeout=4000)
                    en_trace_opened = True
                    break
                except Exception:
                    page.wait_for_timeout(250)
            check("E11a row-name dblclick on tb.en reaches the data-trace flow (traceFromRow → traceDataAt → bottom 信号追踪 sheet, 2 candidates)",
                  en_trace_opened, f"attempts={attempt + 1}")
            page.wait_for_timeout(250)
            en_cards = page.evaluate("""() => Array.from(document.querySelectorAll('#sheet-trace .tsrc')).map((n) => ({
                file: n.dataset.file || '', line: n.dataset.line || '', best: n.classList.contains('is-best'),
                match: n.classList.contains('is-match'), originId: n.dataset.originId || '',
                signalPath: (n.closest('.tsheet-group') || {}).textContent || '' }))""")
            en_active = active_line(page)
            en_file = page.evaluate("() => window.__wavebridge.app.source.activeFile")
            check("E11 double-click 1-bit waveform row tb.en (label) → traceDataAt → auto-jump tb/tb.v:88, NO modal, bottom 信号追踪 sheet lists 2 origins of tb.en (best tb/tb.v:88)",
                  modal_open(page) is False and en_active == 88 and en_file == "tb/tb.v"
                  and len(en_cards) == 2 and en_cards[0]["best"] is True and en_cards[0]["file"] == "tb/tb.v"
                  and en_cards[0]["line"] == "88" and en_cards[0]["match"] is True
                  and all("tb.en" in c["signalPath"] for c in en_cards)
                  and page.evaluate("() => window.__wavebridge.app.source._trace && window.__wavebridge.app.source._trace.mode") == "data",
                  (active_line(page), en_file, [(c["file"], c["line"], c["originId"], c["best"]) for c in en_cards]))
            page.wait_for_timeout(150)

            # non-jump summary: cursor 60000 (q = 4, last transition 55000)
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(60000, 'a')")
            page.wait_for_timeout(200)
            page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.selectRow(r.id); }""")
            page.wait_for_timeout(120)
            page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
            wait_source(page, "rtl/counter.v")
            page.wait_for_timeout(200)
            page.locator(token_sel("q", 16)).first.dblclick()
            wait_active_line(page, 45)
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && (s.textContent || '').includes('最近跳变；游标 60000 ps'); }""", timeout=8000)
            page.wait_for_timeout(240)
            e12 = page.evaluate("""() => ({ modal: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                text: (document.querySelector('#sheet-trace') || {}).textContent || '',
                active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })() })""")
            check("E12 cursor 60000 (q=4, last change 55000, at=false) → auto-jump 45, NO modal; sheet: '游标处 tb.dut.q … 00000011 → 00000100 @ 55000 ps（最近跳变；游标 60000 ps 在其后 5000 ps）' + group '过渡 00000011 → 00000100 @ 55000 ps'",
                  e12["modal"] is False and e12["active"] == 45
                  and "游标处" in e12["text"] and "tb.dut.q" in e12["text"]
                  and "00000011 → 00000100 @ 55000 ps" in e12["text"]
                  and "最近跳变；游标 60000 ps 在其后 5000 ps" in e12["text"]
                  and "过渡 00000011 → 00000100 @ 55000 ps" in e12["text"],
                  e12["text"][:300])
            page.wait_for_timeout(150)

            # tick=0 guard (v0.7 compatibility): no previous value → token dblclick
            # keeps the old all-occurrences view even with a matching selected row.
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(0, 'a')")
            page.wait_for_timeout(150)
            page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.selectRow(r.id); }""")
            page.wait_for_timeout(120)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(220)
            ctx0 = page.evaluate("() => window.__wavebridge.app.source.getTraceContext('q')")
            page.locator(token_sel("q", 16)).first.dblclick()
            page.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ')""", timeout=8000)
            page.wait_for_timeout(220)
            check("E13 cursor 0 (tb.dut.q selected, ctx valid) → token double-click keeps old v0.7 view (no prev value at t=0 → fallback; tabs hidden, 26 occ, line stays 16)",
                  ctx0 == {"tick": 0, "signalPath": "tb.dut.q", "signalName": "q"}
                  and page.locator("#trace-title").inner_text() == "代码追踪 · q"
                  and page.locator("#trace-tabs").is_hidden()
                  and page.locator("#trace-occ-list .trace-occ").count() == 26
                  and active_line(page) == 16
                  and page.evaluate("() => window.__wavebridge.app.source._trace.mode") == "occ",
                  (ctx0, active_line(page), page.locator("#trace-occ-list .trace-occ").count()))
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(150)
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(25000, 'a')")
            page.wait_for_timeout(150)

            # showTraceData(data): render an already-fetched payload, no request, no jump
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(200)
            shown = page.evaluate("""async () => { const data = await window.__wavebridge.api.traceData('q', 'rtl/counter.v', 16, 28, 25000, 'tb.dut.q');
                const before = (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })();
                const r = window.__wavebridgeTrace.showTraceData(data);
                return { r, before, n: data.origins.length, best: data.best.line, hasSetCursor: false }; }""")
            page.wait_for_function("""() => !!document.querySelector('#trace-body .trace-src')""", timeout=5000)
            page.wait_for_timeout(220)
            sd = page.evaluate("""() => ({ title: document.querySelector('#trace-title').textContent,
                cards: document.querySelectorAll('#trace-body .trace-src').length,
                best: document.querySelectorAll('#trace-body .trace-src.is-best').length,
                active: document.querySelectorAll('#trace-body .trace-src.is-active').length,
                tabsHidden: document.querySelector('#trace-tabs').hidden,
                dataTab: document.querySelector('#trace-tab-data').getAttribute('aria-selected'),
                multi: !!document.querySelector('#trace-multi-note'),
                summary: (document.querySelector('#trace-data-summary') || {}).textContent || '',
                activeLine: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                dataAttr: document.querySelector('#trace-body .trace-src').dataset.match + '/' + document.querySelector('#trace-body .trace-src').dataset.active,
                bestOrigin: document.querySelector('#trace-body .trace-src.is-best').dataset.originId,
                occ: document.querySelectorAll('#trace-occ-list .trace-occ').length })""")
            check("E14 showTraceData(data) (narrow payload: 1 signal, 2 origins → multi) → opens 信号追踪 view without jumping: title 信号追踪 · q, 2 cards (1 best), multi note, line stays 16, no occ list",
                  shown["r"] is True and shown["before"] == 16 and sd["title"] == "信号追踪 · q" and sd["cards"] == 2
                  and sd["best"] == 1 and sd["active"] == 1 and sd["tabsHidden"] is False
                  and sd["dataTab"] == "true" and sd["multi"] is True and sd["occ"] == 0
                  and sd["activeLine"] == 16 and sd["dataAttr"] == "1/1" and sd["bestOrigin"] == "tb.dut.q@rtl/counter.v:45:12"
                  and "游标 A = 25000 ps" in sd["summary"] and "找到 2 个候选源头，1 个匹配" in sd["summary"],
                  (shown, sd))
            page.keyboard.press("Escape")
            wait_modal_closed(page)
            page.wait_for_timeout(150)

            # shell "追踪选中行" → traceDataAt({openModal:false}) → no modal popup even when multi;
            # the 信号追踪 bottom sheet is the surface.  (tb.dut.q selected, cursor 25000, line 16.)
            page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.selectRow(r.id); }""")
            page.wait_for_timeout(120)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(220)
            page.locator("#dock-tab-trace").click()
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden; }""", timeout=5000)
            page.wait_for_timeout(300)
            if page.locator("#toast-host .toast").count():
                dismiss_toasts(page)
            page.locator("#trace-sheet-track").click()
            wait_active_line(page, 45)
            page.wait_for_function("""() => { const l = document.querySelector('#trace-sheet-list'); return !!l && l.textContent.includes('已自动跳转到最佳来源'); }""", timeout=8000)
            page.wait_for_timeout(300)
            track = page.evaluate("""() => ({ modalOpen: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                cards: document.querySelectorAll('#trace-body .trace-src').length, tabsHidden: (() => { const t = document.querySelector('#trace-tabs'); return !t || t.hidden; })(),
                sheetText: (document.querySelector('#sheet-trace') || {}).textContent || '',
                sheetHidden: (() => { const s = document.querySelector('#sheet-trace'); return !s || s.hidden; })(),
                active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                title: document.querySelector('#trace-title').textContent,
                badge: (() => { const b = document.querySelector('#dock-trace-badge'); return b ? b.textContent : ''; })(),
                lastBest: window.__wavebridgeTrace.lastData && window.__wavebridgeTrace.lastData.best ? window.__wavebridgeTrace.lastData.best.line : null })""")
            check("E15 信号追踪 sheet 「追踪选中行」→ traceDataAt({openModal:false}): auto-jumps to rtl/counter.v:45, NO modal popup (cards 0), sheet lists 4 candidates + 已自动跳转到最佳来源, badge 4",
                  track["modalOpen"] is False and track["cards"] == 0 and track["tabsHidden"] is True
                  and track["active"] == 45 and track["lastBest"] == 45 and track["badge"] == "4"
                  and "已自动跳转到最佳来源 rtl/counter.v:45" in track["sheetText"]
                  and "发现 4 个候选源头（2 个匹配）" in track["sheetText"] and "tb.u_small.q" in track["sheetText"],
                  {k: (v[:160] if isinstance(v, str) else v) for k, v in track.items()})
            page.locator("#dock-tab-wave").click()
            page.wait_for_timeout(300)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(220)

            # ================================================================ i18n
            section_head("I. edit-mode live syntax highlight — windowed overlay, NO line limit")
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(25000, 'a')")
            page.wait_for_timeout(150)
            page.evaluate("() => window.__wavebridge.app.source.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 })")
            page.wait_for_timeout(250)
            ro_colors = page.evaluate("""() => {
                const g = (sel) => { const n = document.querySelector(sel); return n ? getComputedStyle(n).color : null; };
                return { kw: g('#code-view .syn-kw'), type: g('#code-view .syn-type'), num: g('#code-view .syn-num'),
                         comment: g('#code-view .syn-comment') }; }""")
            page.locator("#btn-source-edit").click()
            page.wait_for_function("""() => window.__wavebridge.app.source.editing && !!document.querySelector('#code-editor-hl')""", timeout=5000)
            page.wait_for_timeout(250)
            hl = page.evaluate("""() => {
                const ta = document.querySelector('#code-editor');
                const pre = document.querySelector('#code-editor-hl');
                const code = pre.querySelector('code');
                const cs = getComputedStyle(ta); const ps = getComputedStyle(pre);
                const a = ta.getBoundingClientRect(); const b = pre.getBoundingClientRect();
                const cnt = (c) => pre.querySelectorAll(c).length;
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                return {
                  editing: window.__wavebridge.app.source.editing,
                  wrapLive: document.querySelector('#code-editor-wrap').classList.contains('is-live'),
                  wrapDegraded: document.querySelector('#code-editor-wrap').classList.contains('is-degraded'),
                  preId: pre.id, inWrap: pre.parentElement.id, preVisible: !pre.hidden && b.width > 0 && b.height > 0,
                  prePointer: ps.pointerEvents, prePos: ps.position, preZ: ps.zIndex, taZ: cs.zIndex,
                  box: { ta: [a.x, a.y, a.width, a.height], pre: [b.x, b.y, b.width, b.height] },
                  taColor: cs.color, taFill: cs.webkitTextFillColor, taCaret: cs.caretColor, taBg: cs.backgroundColor,
                  taFont: cs.fontFamily + '|' + cs.fontSize + '|' + cs.lineHeight + '|' + cs.whiteSpace + '|' + cs.tabSize,
                  preFont: ps.fontFamily + '|' + ps.fontSize + '|' + ps.lineHeight + '|' + ps.whiteSpace + '|' + ps.tabSize,
                  prePad: ps.padding, taPad: cs.padding,
                  rows: rows.length, total: ta.value.split('\\n').length,
                  firstLine: rows.length ? Number(rows[0].dataset.line) : 0,
                  lastLine: rows.length ? Number(rows[rows.length - 1].dataset.line) : 0,
                  rowH: rows.length ? rows[0].getBoundingClientRect().height : 0,
                  kw: cnt('.syn-kw'), type: cnt('.syn-type'), num: cnt('.syn-num'), comment: cnt('.syn-comment'),
                  str: cnt('.syn-str'), macro: cnt('.syn-macro'), sys: cnt('.syn-sys'),
                  tokInOverlay: cnt('.tok'), scopeCss: !!document.querySelector('link[data-wb-css="/src/editlive.css"]'),
                  editable: !ta.readOnly && !ta.disabled && document.activeElement === ta,
                  colors: { kw: getComputedStyle(pre.querySelector('.syn-kw')).color, type: getComputedStyle(pre.querySelector('.syn-type')).color,
                            num: getComputedStyle(pre.querySelector('.syn-num')).color, comment: getComputedStyle(pre.querySelector('.syn-comment')).color },
                }; }""")
            check("I01 编辑 → #code-editor-wrap.is-live (no is-degraded), overlay <pre id=code-editor-hl><code> inside wrap, visible, pointer-events none, z-index below textarea",
                  hl["editing"] and hl["wrapLive"] and not hl["wrapDegraded"] and hl["preId"] == "code-editor-hl" and hl["inWrap"] == "code-editor-wrap"
                  and hl["preVisible"] and hl["prePointer"] == "none" and hl["prePos"] == "absolute"
                  and int(hl["preZ"]) < int(hl["taZ"]) and hl["scopeCss"],
                  (hl["preVisible"], hl["prePointer"], hl["prePos"], hl["preZ"], hl["taZ"], hl["scopeCss"]))
            check("I02 overlay & textarea boxes coincide (±3px), same font/size/line-height/white-space/tab-size/padding",
                  all(abs(hl["box"]["ta"][i] - hl["box"]["pre"][i]) <= 3 for i in range(4))
                  and hl["taFont"] == hl["preFont"] and hl["prePad"] == hl["taPad"],
                  (hl["box"], hl["taFont"], hl["preFont"], hl["prePad"], hl["taPad"]))
            check("I03 textarea glyphs transparent (color alpha 0 + -webkit-text-fill-color transparent), caret visible accent, textarea editable & focused",
                  hl["taColor"].replace(" ", "") == "rgba(0,0,0,0)" and hl["taFill"].replace(" ", "") == "rgba(0,0,0,0)"
                  and hl["taCaret"] == "rgb(94, 230, 168)" and hl["editable"] is True,
                  (hl["taColor"], hl["taFill"], hl["taCaret"], hl["editable"]))
            rows0 = page.evaluate(EH_ROWS_JS)
            ta_lines0 = orig_text.split("\n")
            check("I04 windowed overlay: only visible lines (+24 buffer) are in the DOM — 37 rows of 59, .eh-line rows carry the exact textarea line text; syn-kw/type/num/comment spans, NO .tok",
                  hl["total"] == orig_lines and 0 < hl["rows"] < hl["total"] and rows0[0]["line"] == 1
                  and rows0[-1]["line"] == hl["lastLine"]
                  and all(r["text"] == L for r, L in zip(rows0, ta_lines0))
                  and hl["rowH"] == 20 and hl["kw"] > 0 and hl["type"] > 0 and hl["num"] > 0
                  and hl["comment"] > 0 and hl["tokInOverlay"] == 0,
                  (hl["rows"], hl["total"], len(rows0), hl["kw"], hl["type"], hl["num"], hl["comment"], hl["tokInOverlay"]))
            check("I05 overlay token colours equal the read-only view colours (kw/type/num/comment)",
                  hl["colors"] == ro_colors, (ro_colors, hl["colors"]))
            check("I06 initial overlay window has str / macro / sys spans too (string / `timescale macro / $display if present in counter.v)",
                  hl["str"] + hl["macro"] + hl["sys"] > 0,
                  (hl["str"], hl["macro"], hl["sys"]))

            # typing: append comment + number + keyword (textarea auto-scrolls to the end → overlay window follows)
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }")
            page.keyboard.insert_text(APPEND)
            page.wait_for_timeout(260)
            rows_typed = page.evaluate(EH_ROWS_JS)
            typed = page.evaluate("""() => {
                const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const comments = Array.from(pre.querySelectorAll('.syn-comment')).map(n => n.textContent);
                const nums = Array.from(pre.querySelectorAll('.syn-num')).map(n => n.textContent);
                const types = Array.from(pre.querySelectorAll('.syn-type')).map(n => n.textContent);
                return { val: ta.value, rows: rows.length,
                         comments, nums, types,
                         ln: (document.querySelector('#code-editor-ln-inner').textContent || '').split('\\n').length,
                         dirtyVisible: !document.querySelector('#source-dirty').hidden,
                         dirtyCls: document.querySelector('#code-editor-wrap').classList.contains('is-dirty'),
                         saveDirty: document.querySelector('#btn-source-save').classList.contains('is-dirty'),
                         saveDisabled: document.querySelector('#btn-source-save').disabled,
                         valEnds: ta.value.endsWith("\\n// hi 中文 note\\nreg [3:0] x = 4'd9;"),
                         scrollTop: ta.scrollTop, preScroll: pre.scrollTop, scrollLeft: ta.scrollLeft, preScrollLeft: pre.scrollLeft,
                         taSh: ta.scrollHeight, preSh: pre.scrollHeight,
                         gutter: document.querySelector('#code-editor-ln-inner').style.transform || '',
                         activeIsTa: document.activeElement && document.activeElement.id === 'code-editor' };
            }""")
            typed_lines = typed["val"].split("\n")
            check("I07 insert_text appends '\\n// hi 中文 note\\nreg [3:0] x = 4'd9;' → overlay window around the caret immediately gains syn-comment '// hi 中文 note', syn-num \"4'd9\", syn-type 'reg'; every painted row equals its textarea line",
                  typed["valEnds"] and typed["val"] == orig_text + APPEND
                  and rows_typed[-1]["line"] == len(typed_lines) and all(r["text"] == typed_lines[r["line"] - 1] for r in rows_typed)
                  and any("hi 中文 note" in c for c in typed["comments"])
                  and any(n == "4'd9" for n in typed["nums"]) and "reg" in typed["types"],
                  (typed["valEnds"], typed["comments"][-2:], typed["nums"][-3:], typed["types"][-3:]))
            check("I08 gutter grew to 61 lines, dirty marker + is-dirty on wrap/save, save enabled; caret stays in textarea",
                  typed["ln"] == orig_lines + 2 and typed["dirtyVisible"] and typed["dirtyCls"] and typed["saveDirty"]
                  and not typed["saveDisabled"] and typed["activeIsTa"],
                  (typed["ln"], orig_lines, typed["dirtyVisible"], typed["dirtyCls"], typed["activeIsTa"]))
            check("I09 typing auto-scrolls textarea & overlay in lock-step (scrollTop equal, scrollHeight equal, gutter translateY = -scrollTop)",
                  typed["scrollTop"] == typed["preScroll"] and typed["scrollLeft"] == typed["preScrollLeft"]
                  and typed["taSh"] == typed["preSh"]
                  and typed["gutter"] == f"translateY(-{typed['scrollTop']}px)",
                  (typed["scrollTop"], typed["preScroll"], typed["taSh"], typed["preSh"], typed["gutter"]))
            check("I10 overlay window followed the caret: scrollTop > 0 after appending at end, last painted row = new last line (reg [3:0] x = 4'd9;)",
                  typed["scrollTop"] > 0 and rows_typed[-1]["text"] == "reg [3:0] x = 4'd9;",
                  (typed["scrollTop"], rows_typed[-1] if rows_typed else None))
            dismiss_toasts(page)
            page.screenshot(path=os.path.join(args.shots, "56-edit-live-highlight.png"))
            shot56 = os.path.join(args.shots, "56-edit-live-highlight.png")
            screenshots.append("56-edit-live-highlight.png")
            check("I11 screenshot 56-edit-live-highlight.png saved (>30KB, 1600×960): edit mode, coloured keywords/numbers/comment incl. new lines, caret in editor",
                  os.path.exists(shot56) and os.path.getsize(shot56) > 30000,
                  os.path.getsize(shot56) if os.path.exists(shot56) else "missing")

            # explicit scroll sync (set ta.scrollTop, dispatch scroll) → overlay window repaints for that viewport
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.scrollTop = 150; ta.dispatchEvent(new Event('scroll')); }")
            page.wait_for_timeout(180)
            sc = page.evaluate("""() => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const r = rows.find((n) => Number(n.dataset.line) === 8);
                const tr = ta.getBoundingClientRect(); const rr = r ? r.getBoundingClientRect() : null;
                return { ta: ta.scrollTop, pre: pre.scrollTop, taX: ta.scrollLeft, preX: pre.scrollLeft,
                         vh: ta.clientHeight,
                         taSh: ta.scrollHeight, preSh: pre.scrollHeight, rows: rows.length,
                         first: rows.length ? Number(rows[0].dataset.line) : 0,
                         last: rows.length ? Number(rows[rows.length - 1].dataset.line) : 0,
                         row8: r ? r.textContent : null, row8Offset: rr ? (rr.top - tr.top) : null,
                         gutter: document.querySelector('#code-editor-ln-inner').style.transform || '' }; }""")
            sc_lines = (orig_text + APPEND).split("\n")
            exp_first = 1
            # v0.18.1: window = visible rows + 24 buffer lines above/below (editlive.js windowRange).
            exp_last = min(len(sc_lines), math.ceil((150 + sc["vh"] - 6) / 20) + 24 + 1)
            check("I12 ta.scrollTop=150 + scroll event → overlay.scrollTop=150, equal scroll heights, gutter translateY(-150px); window starts at line 1 (line 8 repainted at top = 6+7*20-150 = -4px) and reaches the last visible line + 24 buffer",
                  sc["ta"] == 150 and sc["pre"] == 150
                  and sc["taSh"] == sc["preSh"] and sc["gutter"] == "translateY(-150px)"
                  and sc["first"] == exp_first and sc["last"] == exp_last and sc["rows"] == sc["last"]
                  and sc["row8"] == sc_lines[7]
                  and sc["row8Offset"] is not None and abs(sc["row8Offset"] - (6 + 7 * 20 - 150)) <= 1.5,
                  (sc, "exp_last", exp_last))
            # horizontal sync: add a 400-char line at the end so the textarea really overflows
            # horizontally, scrollLeft = 120, and check the overlay mirrors it (window + long row).
            hz = page.evaluate("""async () => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                const add = '\\n// ' + 'z'.repeat(400);
                ta.setRangeText(add, ta.value.length, ta.value.length, 'end');
                ta.dispatchEvent(new Event('input', { bubbles: true }));
                ta.scrollTop = ta.scrollHeight; ta.scrollLeft = 120; ta.dispatchEvent(new Event('scroll'));
                await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const rl = rows.find((n) => Number(n.dataset.line) === ta.value.split('\\n').length);
                const tr = ta.getBoundingClientRect(); const rr = rl ? rl.getBoundingClientRect() : null;
                const out = { taX: ta.scrollLeft, preX: pre.scrollLeft, taSw: ta.scrollWidth, preSw: pre.scrollWidth,
                              taSh: ta.scrollHeight, preSh: pre.scrollHeight,
                              taLeft: tr.left, rowLeft: rr ? rr.left : null, padLeft: parseFloat(getComputedStyle(ta).paddingLeft),
                              rowEndsZ: rl ? rl.textContent.endsWith('z'.repeat(400)) : false, lastLine: ta.value.split('\\n').length,
                              hasRow: !!rl };
                // restore: drop the long line, back to top/left, dispatch input
                const n = ta.value.length; ta.setRangeText('', n - add.length, n, 'end');
                ta.dispatchEvent(new Event('input', { bubbles: true }));
                ta.scrollTop = 0; ta.scrollLeft = 0; ta.dispatchEvent(new Event('scroll'));
                await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                out.restored = ta.value.endsWith("reg [3:0] x = 4'd9;") && ta.value.length > 0;
                out.restoredLen = ta.value.length;
                return out; }""")
            sc_len = len((orig_text + APPEND).encode("utf-8"))
            check("I12b horizontal sync: long (400-char) line → textarea scrollLeft=120, overlay.scrollLeft=120, same scrollWidth; painted long row text ends with 400 z's and its left edge = textarea left + padding-left − 120",
                  hz["taX"] == 120 and hz["preX"] == 120 and hz["taSw"] == hz["preSw"] and hz["taSw"] > 120
                  and hz["hasRow"] and hz["rowEndsZ"] and hz["taSh"] == hz["preSh"]
                  and hz["rowLeft"] is not None and abs((hz["rowLeft"] - hz["taLeft"]) - (hz["padLeft"] - 120)) <= 1.5
                  and hz["restored"],
                  hz)
            page.wait_for_timeout(150)
            # Tab inserts 2 spaces and repaints overlay
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.setSelectionRange(0, 0); ta.scrollTop = 0; ta.dispatchEvent(new Event('scroll')); }")
            page.wait_for_timeout(100)
            page.keyboard.press("Tab")
            page.wait_for_timeout(200)
            tab_chk = page.evaluate("""() => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                return { starts: ta.value.startsWith('  // ---'), row1: rows.length ? rows[0].textContent : '',
                         first: rows.length ? Number(rows[0].dataset.line) : 0,
                         activeIsTa: document.activeElement && document.activeElement.id === 'code-editor' }; }""")
            check("I13 Tab inserts two spaces (focus stays in textarea) and repaints overlay row 1 to match the edited line ('  // ---')",
                  tab_chk["starts"] and tab_chk["row1"] == ("  " + sc_lines[0]) and tab_chk["first"] == 1
                  and tab_chk["activeIsTa"], (tab_chk["row1"][:40], tab_chk["activeIsTa"]))
            # undo the Tab via setRangeText + input event to keep text clean for next checks
            page.evaluate("""() => { const ta = document.querySelector('#code-editor'); ta.setRangeText('', 0, 2, 'start'); ta.dispatchEvent(new Event('input', { bubbles: true })); ta.scrollTop = 0; ta.dispatchEvent(new Event('scroll')); }""")
            page.wait_for_timeout(180)

            # selection visibility
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.focus(); ta.setSelectionRange(5, 30); }")
            page.wait_for_timeout(120)
            sel = page.evaluate("""() => { const ta = document.querySelector('#code-editor'); const s = getComputedStyle(ta, '::selection'); const pre = document.querySelector('#code-editor-hl');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                return { bg: s.backgroundColor, color: s.color, start: ta.selectionStart, end: ta.selectionEnd,
                         preStillVisible: !pre.hidden && pre.getBoundingClientRect().height > 0,
                         row1: rows.length ? rows[0].textContent : '' }; }""")
            sel_alpha = 0.0
            try:
                if sel["bg"].startswith("rgba("):
                    sel_alpha = float(sel["bg"].split(",")[-1].strip(" )"))
            except Exception:
                sel_alpha = 0.0
            check("I14 selection (5..30): textarea ::selection background is a visible tint (rgba alpha > 0), overlay stays visible with the selected row text underneath",
                  sel["start"] == 5 and sel["end"] == 30 and sel_alpha > 0 and sel["preStillVisible"]
                  and sel["row1"] == sc_lines[0],
                  sel)
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.setSelectionRange(ta.value.length, ta.value.length); }")
            page.wait_for_timeout(80)

            # HTML injection
            page.keyboard.insert_text(XSS)
            page.wait_for_timeout(260)
            xss = page.evaluate("""() => { const pre = document.querySelector('#code-editor-hl'); const ta = document.querySelector('#code-editor');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const rowTexts = rows.map((n) => n.textContent);
                return { img: pre.querySelectorAll('img').length, b: pre.querySelectorAll('b').length, script: pre.querySelectorAll('script').length,
                         xss: window.__xss === undefined ? null : window.__xss,
                         hasText: rowTexts.some((t) => t.includes('<img src=x onerror="window.__xss=1">')),
                         hasB: rowTexts.some((t) => t.includes('<b>bold?</b>')),
                         lastRow: rows.length ? rows[rows.length - 1].textContent : '',
                         valEnds: ta.value.endsWith('/* <b>bold?</b> */'),
                         comments: Array.from(pre.querySelectorAll('.syn-comment')).map(n => n.textContent) }; }""")
            check("I15 XSS: typing `// <img src=x onerror=...>` + `/* <b>bold?</b> */` stays literal overlay text — 0 img/b/script elements, window.__xss undefined, last painted row = edited line",
                  xss["img"] == 0 and xss["b"] == 0 and xss["script"] == 0 and xss["xss"] is None
                  and xss["hasText"] and xss["hasB"] and xss["valEnds"] and xss["lastRow"] == "/* <b>bold?</b> */",
                  (xss["img"], xss["b"], xss["script"], xss["xss"], xss["hasText"], xss["hasB"], xss["lastRow"]))
            check("I16 XSS text is still highlighted as comments (syn-comment spans contain <img…> / <b>… literal text)",
                  any("<img src=x onerror" in c for c in xss["comments"]) and any("<b>bold?</b>" in c for c in xss["comments"]),
                  xss["comments"][-2:])

            # IME / Chinese via fill (replaces the whole value + input event) — 3-line file: whole file fits the window
            ime_text = "// 中文注释：计数寄存器\nreg [3:0] x = 4'd9;\n"
            page.locator("#code-editor").fill(ime_text)
            page.wait_for_timeout(260)
            ime_rows = page.evaluate(EH_ROWS_JS)
            ime = page.evaluate("""() => { const pre = document.querySelector('#code-editor-hl'); const ta = document.querySelector('#code-editor');
                return { val: ta.value, comments: Array.from(pre.querySelectorAll('.syn-comment')).map(n => n.textContent),
                         nums: Array.from(pre.querySelectorAll('.syn-num')).map(n => n.textContent),
                         types: Array.from(pre.querySelectorAll('.syn-type')).map(n => n.textContent),
                         ln: (document.querySelector('#code-editor-ln-inner').textContent || '').split('\\n').length,
                         editing: window.__wavebridge.app.source.editing, dirty: !document.querySelector('#source-dirty').hidden,
                         xss: window.__xss === undefined ? null : window.__xss }; }""")
            check("I17 IME/中文 via fill('// 中文注释：计数寄存器\\nreg [3:0] x = 4'd9;') → overlay rows (3 lines, joined with newlines) == textarea value; Chinese comment + syn-num 4'd9 + syn-type reg; gutter 3 lines; dirty",
                  ime["val"] == ime_text and "\n".join(r["text"] for r in ime_rows) == ime_text
                  and [r["line"] for r in ime_rows] == [1, 2, 3]
                  and ime["comments"] == ["// 中文注释：计数寄存器"] and "4'd9" in ime["nums"] and "reg" in ime["types"]
                  and ime["ln"] == 3 and ime["dirty"] and ime["editing"] and ime["xss"] is None,
                  (ime["comments"], ime["nums"], ime["types"], ime["ln"], ime["dirty"], [r["text"] for r in ime_rows]))

            # ------------------------------------------------------------------
            # v0.10: NO line limit.  4002-line file (≫ old 3000 cap) stays live;
            # 20k-line file too.  Overlay paints only the viewport window.
            # ------------------------------------------------------------------
            big_parts = []
            for i in range(4002):
                if i % 4 == 0:
                    big_parts.append(f"// line {i} block comment-ish note")
                elif i % 4 == 1:
                    big_parts.append(f"module m{i}; reg [3:0] x = 4'd{i % 10}; wire y; always @(posedge clk) y <= x; endmodule")
                elif i % 4 == 2:
                    big_parts.append("")
                else:
                    big_parts.append(f"    assign out_{i} = in_{i} + 8'h{i % 16:x}; // tail {i}")
            big = "\n".join(big_parts)
            big_lines = big.split("\n")
            big_fill = page.evaluate("""(v) => { const ta = document.querySelector('#code-editor'); const t = performance.now();
                ta.value = v; ta.dispatchEvent(new Event('input', { bubbles: true }));
                return { ms: performance.now() - t, perf: window.__wavebridge.app.source._hl.lastPerf }; }""", big)
            page.wait_for_timeout(320)
            big0 = page.evaluate("""() => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl'); const wrap = document.querySelector('#code-editor-wrap');
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const cs = getComputedStyle(ta); const ps = getComputedStyle(pre);
                return { lines: ta.value.split('\\n').length, degraded: wrap.classList.contains('is-degraded'), live: wrap.classList.contains('is-live'),
                         preHidden: pre.hidden, preDisplay: ps.display, rows: rows.length,
                         first: rows.length ? Number(rows[0].dataset.line) : 0, last: rows.length ? Number(rows[rows.length - 1].dataset.line) : 0,
                         rowTexts: rows.map((n) => n.textContent),
                         taColor: cs.color, taFill: cs.webkitTextFillColor,
                         kw: pre.querySelectorAll('.syn-kw').length, num: pre.querySelectorAll('.syn-num').length,
                         comment: pre.querySelectorAll('.syn-comment').length, type: pre.querySelectorAll('.syn-type').length,
                         taSh: ta.scrollHeight, preSh: pre.scrollHeight, taSw: ta.scrollWidth, preSw: pre.scrollWidth,
                         dirty: !document.querySelector('#source-dirty').hidden, editing: window.__wavebridge.app.source.editing }; }""")
            check("I18a 4002 lines (no cap): wrap is-live, NOT is-degraded; overlay visible, textarea glyphs stay transparent; DOM paints only the window (first 1..~38 of 4002 rows), every row == textarea line; syn-kw/num/comment/type all present; heights equal",
                  big0["lines"] == 4002 and big0["live"] and not big0["degraded"] and not big0["preHidden"] and big0["preDisplay"] != "none"
                  and 0 < big0["rows"] < 120 and big0["first"] == 1
                  and all(t == big_lines[i] for i, t in enumerate(big0["rowTexts"]))
                  and big0["taColor"].replace(" ", "") == "rgba(0,0,0,0)" and big0["taFill"].replace(" ", "") == "rgba(0,0,0,0)"
                  and big0["kw"] > 0 and big0["num"] > 0 and big0["comment"] > 0 and big0["type"] > 0
                  and big0["last"] == big0["rows"]
                  and big0["taSh"] == big0["preSh"] and big0["taSw"] == big0["preSw"]
                  and big0["editing"] and big0["dirty"],
                  (big0["lines"], big0["degraded"], big0["rows"], big0["first"], big0["last"], big0["kw"], big0["num"], big0["comment"], big0["type"], big0["taSh"], big0["preSh"]))

            # scroll to the middle of the big file → window follows, rows align with textarea lines
            big_sc = page.evaluate("""async () => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                ta.scrollTop = 2000 * 20; ta.dispatchEvent(new Event('scroll'));
                await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                const lines = ta.value.split('\\n');
                const r2001 = rows.find((n) => Number(n.dataset.line) === 2001);
                const r2002 = rows.find((n) => Number(n.dataset.line) === 2002);
                return { taTop: ta.scrollTop, preTop: pre.scrollTop, rows: rows.length, vh: ta.clientHeight,
                         first: rows.length ? Number(rows[0].dataset.line) : 0, last: rows.length ? Number(rows[rows.length - 1].dataset.line) : 0,
                         row2001: r2001 ? r2001.textContent : null, line2001: lines[2000],
                         row2002: r2002 ? r2002.textContent : null, line2002: lines[2001],
                         kw: pre.querySelectorAll('.syn-kw').length, num: pre.querySelectorAll('.syn-num').length, comment: pre.querySelectorAll('.syn-comment').length,
                         taSh: ta.scrollHeight, preSh: pre.scrollHeight }; }""")
            # v0.18.1: window = visible rows + 24 buffer lines above/below (editlive.js windowRange).
            exp_first_18 = math.floor((40000 - 6) / 20) - 24 + 1   # windowRange: floor((st - padTop)/lh) - 24
            exp_rows_18 = math.ceil((40000 + big_sc["vh"] - 6) / 20) + 24 - (math.floor((40000 - 6) / 20) - 24) + 1
            check("I18b scroll to line 2001 of 4002: overlay.scrollTop == textarea.scrollTop (40000), window = visible rows + 24 buffer lines (contiguous), painted line 2001/2002 text == textarea lines, colours still painted",
                  big_sc["taTop"] == 40000 and big_sc["preTop"] == 40000
                  and big_sc["first"] == exp_first_18 and big_sc["rows"] == exp_rows_18
                  and big_sc["last"] == big_sc["first"] + big_sc["rows"] - 1
                  and big_sc["row2001"] == big_sc["line2001"] and big_sc["row2002"] == big_sc["line2002"]
                  and big_sc["row2001"].startswith("// line 2000 block comment") and big_sc["row2002"].startswith("module m2001;")
                  and big_sc["kw"] > 0 and big_sc["num"] > 0 and big_sc["comment"] > 0
                  and big_sc["taSh"] == big_sc["preSh"],
                  (big_sc["taTop"], big_sc["preTop"], big_sc["first"], big_sc["last"], big_sc["rows"], big_sc["row2001"], big_sc["row2002"], big_sc["kw"], big_sc["num"], big_sc["comment"]))

            # typing latency on the 4002-line file (overlay update only — measured in-page around the input handler)
            lat = page.evaluate("""async () => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl'); const hl = window.__wavebridge.app.source._hl;
                ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
                ta.scrollTop = ta.scrollHeight; ta.dispatchEvent(new Event('scroll'));
                await new Promise((r) => setTimeout(r, 150));
                const sync = []; const perf = [];
                for (let k = 0; k < 5; k++) {
                  const t0 = performance.now();
                  ta.setRangeText('x', ta.value.length, ta.value.length, 'end');
                  ta.dispatchEvent(new Event('input', { bubbles: true }));
                  sync.push(performance.now() - t0);
                  perf.push(hl.lastPerf);
                }
                await new Promise((r) => setTimeout(r, 200));
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                return { sync, perf, lastRow: rows.length ? rows[rows.length - 1].textContent : '',
                         taEnds: ta.value.slice(-40), scrollTop: ta.scrollTop, preScroll: pre.scrollTop,
                         taSh: ta.scrollHeight, preSh: pre.scrollHeight }; }""")
            lat_max = max(lat["sync"])
            check("I18c 4002-line file typing at the end: input dispatch → overlay update ≤ 200ms (5 inserts, in-page handler time); overlay last painted row == edited last textarea line; scroll heights still equal",
                  lat_max < 250 and all(p["total"] < 200 for p in lat["perf"])
                  and lat["lastRow"].endswith("xxxxx") and lat["taEnds"].endswith("xxxxx")
                  and lat["taSh"] == lat["preSh"] and lat["preScroll"] == lat["scrollTop"],
                  (lat["sync"], [round(p["total"], 2) for p in lat["perf"]], lat["lastRow"], lat["taEnds"], lat["taSh"], lat["preSh"]))

            # screenshot 56 (deliverable): big 4002-line file in edit mode, scrolled to the middle — coloured tokens + gutter + dirty marker
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.scrollTop = 2000 * 20; ta.dispatchEvent(new Event('scroll')); }")
            page.evaluate("() => { document.querySelectorAll('#toast-host .toast .toast-x').forEach(b => b.click()); }")
            page.wait_for_timeout(350)
            page.screenshot(path=os.path.join(args.shots, "56-edit-live-highlight.png"))
            check("I18d screenshot 56-edit-live-highlight.png retaken on the 4002-line file (middle of file, coloured syntax, gutter, dirty marker, >30KB)",
                  os.path.exists(shot56) and os.path.getsize(shot56) > 30000,
                  os.path.getsize(shot56) if os.path.exists(shot56) else "missing")

            # ---- 20k-line file: still highlighted, typing stays fast -----------
            big20 = "\n".join((f"// line {i} note" if i % 3 == 0 else f"module m{i}; reg [3:0] x = 4'd{i % 10}; always @(posedge clk) x <= x + 1'b1; endmodule") for i in range(20002))
            fill20 = page.evaluate("""(v) => { const ta = document.querySelector('#code-editor'); const t = performance.now();
                ta.value = v; ta.dispatchEvent(new Event('input', { bubbles: true }));
                return { ms: performance.now() - t, perf: window.__wavebridge.app.source._hl.lastPerf }; }""", big20)
            page.wait_for_timeout(260)
            b20 = page.evaluate("""async () => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl'); const hl = window.__wavebridge.app.source._hl;
                const rows = Array.from(pre.querySelectorAll('.eh-line'));
                ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
                ta.scrollTop = ta.scrollHeight; ta.dispatchEvent(new Event('scroll'));
                await new Promise((r) => setTimeout(r, 250));
                const sync = []; const perf = [];
                for (let k = 0; k < 3; k++) {
                  const t0 = performance.now();
                  ta.setRangeText('y', ta.value.length, ta.value.length, 'end');
                  ta.dispatchEvent(new Event('input', { bubbles: true }));
                  sync.push(performance.now() - t0);
                  perf.push(hl.lastPerf);
                }
                await new Promise((r) => setTimeout(r, 200));
                const rows2 = Array.from(pre.querySelectorAll('.eh-line'));
                return { lines: ta.value.split('\\n').length, rows: rows.length, kw: pre.querySelectorAll('.syn-kw').length,
                         num: pre.querySelectorAll('.syn-num').length, degraded: document.querySelector('#code-editor-wrap').classList.contains('is-degraded'),
                         sync, perf, lastRow: rows2.length ? rows2[rows2.length - 1].textContent : '', taEnds: ta.value.slice(-20),
                         hasScrollbar: ta.scrollHeight > ta.clientHeight, preSh: pre.scrollHeight, taSh: ta.scrollHeight }; }""")
            check("I18e 20002-line file: no cap / no is-degraded, overlay windowed (rows < 120) with coloured tokens; typing at end → overlay update (input dispatch → update done) ≤ 200ms; last painted row = edited last line",
                  b20["lines"] == 20002 and not b20["degraded"] and 0 < b20["rows"] < 120
                  and b20["kw"] > 0 and b20["num"] > 0
                  and all(p["total"] < 200 for p in b20["perf"]) and max(b20["sync"]) < 500
                  and b20["lastRow"].endswith("yyy") and b20["taEnds"].endswith("yyy")
                  and b20["taSh"] == b20["preSh"],
                  (b20["lines"], b20["rows"], b20["kw"], b20["num"], b20["degraded"], b20["sync"], [round(p["total"], 2) for p in b20["perf"]], b20["lastRow"], fill20))

            # Esc cancels: overlay removed, original restored, disk untouched
            page.keyboard.press("Escape")
            page.wait_for_function("""() => !window.__wavebridge.app.source.editing""", timeout=5000)
            page.wait_for_timeout(250)
            cancel = page.evaluate("""() => { const s = window.__wavebridge.app.source;
                return { editing: s.editing, dirty: s.dirty, hlCount: document.querySelectorAll('#code-editor-hl').length,
                         wrapHidden: document.querySelector('#code-editor-wrap').hidden, wrapLive: document.querySelector('#code-editor-wrap').classList.contains('is-live'),
                         wrapDegraded: document.querySelector('#code-editor-wrap').classList.contains('is-degraded'),
                         viewHidden: document.querySelector('#code-view').hidden, viewLines: document.querySelectorAll('#code-view .code-line').length,
                         viewText: Array.from(document.querySelectorAll('#code-view .code-line .lc')).map(n => n.textContent).join('\\n'),
                         taVal: document.querySelector('#code-editor').value, activeIsTa: document.activeElement && document.activeElement.id === 'code-editor',
                         saveHidden: document.querySelector('#btn-source-save').hidden, dirtyVisible: !document.querySelector('#source-dirty').hidden }; }""")
            check("I19 Esc cancels edit (even from a 20k-line dirty buffer): editing false, overlay removed, wrap hidden & is-live/is-degraded cleared, read-only view restored with original text (59 lines), textarea emptied, no dirty",
                  cancel["editing"] is False and cancel["hlCount"] == 0 and cancel["wrapHidden"] and not cancel["wrapLive"]
                  and not cancel["wrapDegraded"] and not cancel["viewHidden"] and cancel["viewLines"] == orig_lines
                  and cancel["viewText"] == orig_text and cancel["taVal"] == "" and cancel["saveHidden"] and not cancel["dirtyVisible"],
                  (cancel["hlCount"], cancel["wrapHidden"], cancel["viewLines"], len(cancel["viewText"]), len(orig_text), cancel["viewText"] == orig_text))
            check("I20 cancel toast '已取消编辑' shown; disk file unchanged (GET /api/code == original, no wb-edit-test / hi 中文 note)",
                  any("已取消编辑" in t for t in toast_texts(page))
                  and norm(http_json(f"{base}/api/code?file=rtl/counter.v").get("text", "")) == orig_text,
                  toast_texts(page))
            page.wait_for_timeout(150)

            # re-enter edit → append clean text → Ctrl+S save
            page.locator("#btn-source-edit").click()
            page.wait_for_function("""() => window.__wavebridge.app.source.editing && !!document.querySelector('#code-editor-hl')""", timeout=5000)
            page.wait_for_timeout(200)
            page.evaluate("() => { const ta = document.querySelector('#code-editor'); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }")
            page.keyboard.insert_text(APPEND)
            page.wait_for_timeout(260)
            check("I21 re-enter edit: fresh overlay created (is-live), text starts from original; APPEND typed once more → dirty, overlay window follows caret and its painted rows equal the textarea lines incl. syn-comment 'hi 中文 note'",
                  page.evaluate("""() => { const ta = document.querySelector('#code-editor'); const pre = document.querySelector('#code-editor-hl');
                      const lines = ta.value.split('\\n'); const rows = Array.from(pre.querySelectorAll('.eh-line'));
                      return ta.value === %s && rows.length > 0 && rows[rows.length - 1].textContent === lines[lines.length - 1]
                             && rows.every((n) => n.textContent === lines[Number(n.dataset.line) - 1])
                             && Array.from(pre.querySelectorAll('.syn-comment')).some(n => n.textContent.includes('hi 中文 note')); }""" % json.dumps(orig_text + APPEND)))
            page.keyboard.press("Control+s")
            page.wait_for_function("""() => !window.__wavebridge.app.source.editing && !window.__wavebridge.app.source._saving""", timeout=10000)
            page.wait_for_function("""() => window.__wavebridge.app.source._trace === null || true""", timeout=2000)
            page.wait_for_timeout(500)
            saved_ctx = page.evaluate("""() => { const s = window.__wavebridge.app.source;
                return { editing: s.editing, dirty: s.dirty, saving: s._saving, hlCount: document.querySelectorAll('#code-editor-hl').length,
                         wrapHidden: document.querySelector('#code-editor-wrap').hidden, wrapLive: document.querySelector('#code-editor-wrap').classList.contains('is-live'),
                         viewHidden: document.querySelector('#code-view').hidden, lines: document.querySelectorAll('#code-view .code-line').length,
                         comments: Array.from(document.querySelectorAll('#code-view .syn-comment')).map(n => n.textContent).filter(t => t.includes('hi 中文')),
                         nums: Array.from(document.querySelectorAll('#code-view .syn-num')).map(n => n.textContent).filter(t => t === "4'd9"),
                         kws: Array.from(document.querySelectorAll('#code-view .code-line .syn-kw')).map(n => n.textContent).filter(t => t === 'module' || t === 'always'),
                         types: Array.from(document.querySelectorAll('#code-view .code-line .syn-type')).map(n => n.textContent).filter(t => t === 'reg'),
                         lastLine: (() => { const ls = document.querySelectorAll('#code-view .code-line .lc'); return ls.length ? ls[ls.length-1].textContent : ''; })(),
                         dirtyVisible: !document.querySelector('#source-dirty').hidden, editBtnVisible: !document.querySelector('#btn-source-edit').hidden,
                         saveHidden: document.querySelector('#btn-source-save').hidden }; }""")
            check("I22 Ctrl+S saves: edit mode closed, overlay removed, read-only view shows 61 lines with new syn-comment '// hi 中文 note' + syn-num \"4'd9\" + syn-type reg; edit button back, dirty cleared",
                  saved_ctx["editing"] is False and saved_ctx["saving"] is False and saved_ctx["hlCount"] == 0
                  and saved_ctx["wrapHidden"] and not saved_ctx["wrapLive"] and not saved_ctx["viewHidden"]
                  and saved_ctx["lines"] == orig_lines + 2
                  and any("hi 中文 note" in c for c in saved_ctx["comments"])
                  and "4'd9" in saved_ctx["nums"] and "reg" in saved_ctx["types"] and len(saved_ctx["kws"]) > 0
                  and not saved_ctx["dirtyVisible"] and saved_ctx["editBtnVisible"] and saved_ctx["saveHidden"],
                  (saved_ctx["editing"], saved_ctx["hlCount"], saved_ctx["lines"], saved_ctx["comments"][-2:], saved_ctx["nums"][-2:], saved_ctx["types"][-2:]))
            saved_disk = norm(http_json(f"{base}/api/code?file=rtl/counter.v").get("text", ""))
            import io
            with io.open(os.path.join(proj, "rtl", "counter.v"), "r", encoding="utf-8") as fh:
                saved_file = norm(fh.read())
            check("I23 saved content persisted: /api/code & temp rtl/counter.v == original + APPEND; toast '已保存 rtl/counter.v（61 行…'",
                  saved_disk == orig_text + APPEND and saved_file == orig_text + APPEND
                  and any("已保存 rtl/counter.v" in t for t in toast_texts(page)),
                  (len(saved_disk), len(saved_file), toast_texts(page)[-2:]))
            # read-only view still interactive after save (tokens re-rendered; trace still works)
            page.evaluate("() => { const s = window.__wavebridge.app.source; s.reveal({ file: 'rtl/counter.v', line: 16, col: 28, endCol: 30 }); }")
            page.wait_for_timeout(250)
            page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.selectRow(r.id); w.setCursor(25000, 'a'); }")
            page.wait_for_timeout(150)
            page.locator(token_sel("q", 16)).first.dblclick()
            wait_active_line(page, 45)
            page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#sheet-trace .tsrc').length === 4; }""", timeout=8000)
            page.wait_for_timeout(250)
            check("I24 after save the rebuilt index still traces: double-click q → auto-jump rtl/counter.v:45, NO modal, bottom 信号追踪 sheet lists 4 candidates (best 45); no overlay residue",
                  modal_open(page) is False and active_line(page) == 45
                  and len(page.evaluate("""() => Array.from(document.querySelectorAll('#sheet-trace .tsrc')).map((n) => ({ best: n.classList.contains('is-best'), line: n.dataset.line }))""")) == 4
                  and page.evaluate("""() => { const n = document.querySelector('#sheet-trace .tsrc.is-best'); return !!n && n.dataset.line === '45'; }""")
                  and page.locator("#code-editor-hl").count() == 0,
                  (active_line(page), modal_open(page)))
            page.wait_for_timeout(150)

            # ================================================================ F (xz)
            section_head("F. xz_demo: single-source toast (meta_q) + no-best fallback (parity → old all-occurrences modal)")
            page2 = ctx.new_page()
            page2.on("pageerror", lambda e: xz_page_errors.append(str(e)))
            page2.on("console", lambda m: xz_console_errors.append(m.text) if m.type == "error" else None)
            page2.goto(base_xz + "/", wait_until="domcontentloaded")
            page2.wait_for_function(
                """() => window.__wavebridge && !!window.__wavebridge.app.session
                         && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                timeout=25000)
            page2.wait_for_timeout(350)
            page2.evaluate("() => { for (const p of ['tb.meta_q', 'tb.parity', 'tb.data_x']) window.__wavebridge.addSignalByPath(p); }")
            page2.wait_for_function("""() => { const w = window.__wavebridge.app.wave; return ['tb.meta_q','tb.parity','tb.data_x'].every(p => w.rows.some(r => r.sig.path === p)); }""", timeout=8000)
            page2.evaluate("() => window.__wavebridge.app.wave.setCursor(130000, 'a')")
            page2.wait_for_timeout(120)
            page2.evaluate("() => window.__wavebridge.app.source.showFile('tb.sv')")
            page2.wait_for_function("""() => window.__wavebridge.app.source.activeFile === 'tb.sv' && !!document.querySelector('#code-view .tok')""", timeout=8000)
            page2.wait_for_timeout(300)
            page2.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.meta_q'); w.selectRow(r.id); }""")
            page2.wait_for_timeout(150)
            xz_ctx = page2.evaluate("() => window.__wavebridge.app.source.getTraceContext('meta_q')")
            check("F01 xz boot ok; meta_q row selected + cursor 130000 → getTraceContext('meta_q') = {tick:130000, signalPath:'tb.meta_q', signalName:'meta_q'}",
                  not xz_page_errors and not xz_console_errors
                  and xz_ctx == {"tick": 130000, "signalPath": "tb.meta_q", "signalName": "meta_q"},
                  (xz_ctx, xz_page_errors[:2], xz_console_errors[:2]))
            page2.evaluate("() => window.__wavebridgeTrace.lastData === null && (window.__wavebridgeTrace.lastData || true)")
            dismiss_toasts(page2)
            page2.locator(token_sel("meta_q")).first.dblclick()
            page2.wait_for_function("""() => { const n = document.querySelector('#code-view .code-line.is-active'); return !!n && Number(n.dataset.line) === 176; }""", timeout=8000)
            wait_toast(page2, "已跳转到数据来源")
            page2.wait_for_timeout(200)
            mq_toast = toast_texts(page2)
            mq_data = page2.evaluate("""() => { const t = window.__wavebridgeTrace.lastData; const s = window.__wavebridge.app.source;
                return { n: t ? t.origins.length : -1, best: t ? t.best : null, mode: s._trace ? s._trace.mode : null,
                         srcCards: document.querySelectorAll('#trace-body .trace-src').length }; }""")
            check("F02 single-source meta_q: auto-jump to tb.sv:176 (active line), NO modal (data view not opened), no .trace-src in body",
                  modal_open(page2) is False and mq_data["srcCards"] == 0
                  and page2.evaluate("""() => { const n = document.querySelector('#code-view .code-line.is-active'); return n && Number(n.dataset.line); }""") == 176
                  and mq_data["n"] == 1 and mq_data["best"]["line"] == 176 and mq_data["best"]["match"] is False,
                  (mq_data, modal_open(page2)))
            check("F03 toast: '已跳转到数据来源：tb.sv:176（meta_q = 1'b0，RHS 求值 = 0 …不一致）' — includes file:line + statement + reason",
                  any(("已跳转到数据来源：tb.sv:176" in t) and ("meta_q = 1'b0" in t) and ("不一致" in t) for t in mq_toast),
                  mq_toast)
            # no-best fallback: parity at 130000 (signal exists, 0 origins → best null)
            page2.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.parity'); w.selectRow(r.id); }""")
            page2.wait_for_timeout(180)
            dismiss_toasts(page2)
            page2.locator(token_sel("parity")).first.dblclick()
            page2.wait_for_function("""() => !!document.querySelector('#trace-occ-list .trace-occ') || !!document.querySelector('#trace-occ-empty')""", timeout=8000)
            page2.wait_for_timeout(300)
            fb = page2.evaluate("""() => { const s = window.__wavebridge.app.source; const m = document.querySelector('#trace-modal');
                return { open: !!m && !m.hidden, title: document.querySelector('#trace-title').textContent,
                         tabsHidden: (() => { const t = document.querySelector('#trace-tabs'); return !t || t.hidden; })(), occ: document.querySelectorAll('#trace-occ-list .trace-occ').length,
                         srcCards: document.querySelectorAll('#trace-body .trace-src').length,
                         mode: s._trace ? s._trace.mode : null, lastOrigins: window.__wavebridgeTrace.lastData ? window.__wavebridgeTrace.lastData.origins.length : -1,
                         active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                         occFirst: (() => { const n = document.querySelector('#trace-occ-list .trace-occ'); return n ? {file: n.dataset.file, line: n.dataset.line, role: n.dataset.role} : null; })() }; }""")
            check("F04 no-best parity@130000 → v0.7 fallback: old modal opens (title 代码追踪 · parity, tabs hidden, 1 occurrence tb.sv:95 decl), no .trace-src, _trace.mode 'occ', no auto-jump (active stays 176)",
                  fb["open"] and fb["title"] == "代码追踪 · parity" and fb["tabsHidden"] and fb["occ"] == 1
                  and fb["srcCards"] == 0 and fb["mode"] == "occ" and fb["lastOrigins"] >= 0
                  and fb["occFirst"] == {"file": "tb.sv", "line": "95", "role": "decl"}
                  and fb["active"] == 176,
                  fb)
            page2.screenshot(path=os.path.join(args.shots, "59-trace-data-xz-or-fallback.png"))
            shot59 = os.path.join(args.shots, "59-trace-data-xz-or-fallback.png")
            screenshots.append("59-trace-data-xz-or-fallback.png")
            check("F05 screenshot 59-trace-data-xz-or-fallback.png saved (>30KB): xz_demo fallback old 全部出处 modal",
                  os.path.exists(shot59) and os.path.getsize(shot59) > 30000,
                  os.path.getsize(shot59) if os.path.exists(shot59) else "missing")
            page2.keyboard.press("Escape")
            wait_modal_closed(page2)
            page2.wait_for_timeout(150)
            # xz data trace with a real match: data_x @130000 → best tb.sv:198, 3 origins → jump best + bottom sheet, NO modal
            page2.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.data_x'); w.selectRow(r.id); }""")
            page2.wait_for_timeout(150)
            page2.locator(token_sel("data_x")).first.dblclick()
            page2.wait_for_function("""() => { const n = document.querySelector('#code-view .code-line.is-active'); return !!n && Number(n.dataset.line) === 198; }""", timeout=8000)
            page2.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#sheet-trace .tsrc').length === 3; }""", timeout=8000)
            page2.wait_for_timeout(260)
            dx_cards = page2.evaluate("""() => Array.from(document.querySelectorAll('#sheet-trace .tsrc')).map((n) => ({
                file: n.dataset.file || '', line: n.dataset.line || '', best: n.classList.contains('is-best'),
                match: n.classList.contains('is-match') }))""")
            dx = page2.evaluate("""() => ({ modal: (() => { const m = document.querySelector('#trace-modal'); return !!m && !m.hidden; })(),
                ds: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                text: (document.querySelector('#sheet-trace') || {}).textContent || '',
                active: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null,
                badge: (document.querySelector('#dock-trace-badge') || {}).textContent || '' })""")
            check("F06 xz data_x@130000 (X/Z mixed bus) → auto-jump tb.sv:198, NO modal; 信号追踪 sheet auto-shown (data-sheet=trace) with 3 .tsrc (first ★ best tb.sv:198 matched, exactly 1 match), text mentions tb.data_x, 已自动跳转到最佳来源 tb.sv:198 and 发现 3 个候选源头（1 个匹配）",
                  dx["modal"] is False and dx["ds"] == "trace" and dx["active"] == 198 and dx["mode"] == "data"
                  and len(dx_cards) == 3 and dx_cards[0]["best"] is True and dx_cards[0]["line"] == "198"
                  and dx_cards[0]["match"] is True and sum(1 for c in dx_cards if c["match"]) == 1
                  and "tb.data_x" in dx["text"] and "已自动跳转到最佳来源 tb.sv:198" in dx["text"]
                  and "发现 3 个候选源头（1 个匹配）" in dx["text"],
                  (dx, dx_cards))
            page2.wait_for_timeout(150)

            check("F07 no pageerror / console error on counter page",
                  not page_errors and not console_errors, (page_errors[:4], console_errors[:4]))
            check("F08 no pageerror / console error on xz page",
                  not xz_page_errors and not xz_console_errors, (xz_page_errors[:4], xz_console_errors[:4]))
            shots_ok = all(os.path.exists(os.path.join(args.shots, s)) and os.path.getsize(os.path.join(args.shots, s)) > 30000
                           for s in ["56-edit-live-highlight.png", "57-trace-data-jump.png", "58-trace-sheet-candidates.png", "59-trace-data-xz-or-fallback.png"])
            check("F09 all four documentation screenshots exist and are >30KB in docs/screenshots", shots_ok, screenshots)

            browser.close()
    except Exception:
        traceback.print_exc()
        results.append({"name": "EXCEPTION", "ok": False, "detail": traceback.format_exc()[-2000:]})
    finally:
        for s in (srv, srv2):
            try:
                if s is not None:
                    s.shutdown()
                    s.server_close()
            except Exception:
                pass
        for d in (tmp1, tmp2):
            try:
                if d and os.path.isdir(d):
                    shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass

    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    elapsed = round(time.time() - t_start, 1)
    report = {
        "suite": "e2e_v09_trace", "total": len(results), "passed": passed, "failed": failed,
        "elapsed_s": elapsed, "screenshots": screenshots,
        "page_errors": page_errors, "console_errors": console_errors,
        "xz_page_errors": xz_page_errors, "xz_console_errors": xz_console_errors,
        "results": results,
    }
    try:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        print(f"\n[report] {args.report}")
    except Exception as e:
        print(f"could not write report: {e}")
    print(f"\n===== e2e_v09_trace: {passed} / {len(results)} PASS, {failed} FAIL, {elapsed}s =====")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
