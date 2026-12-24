# -*- coding: utf-8 -*-
"""v0.11 waveform E2E (task-24 / wave11).

Covers the three waveform requirements of v0.11 on the REAL backends:
  1. Ctrl/⌘+click multi-select (selectedIds Set, .is-selected / .is-multi-selected,
     no source jump) + right-click batch configuration (radix, signed, analog
     on/off, analog style/height, offset step/reset, hide/show, remove) — the
     「全部信号」 submenu and 「跟随全部信号默认进制」 are gone, and batched actions
     never touch unselected rows;
  2. the 逻辑运算 entry lives only in the row context menu (label exactly 逻辑运算;
     the toolbar #btn-logic is gone) and pre-checks the selected non-derived rows
     in #logic-modal; a derived row's entry is disabled;
  3. value search keeps ALL matches but paginates the list (20 per page, injected
     #search-pager / #search-page-prev / #search-page-next / #search-page-info);
     clicking a result and 上一处/下一处 flip pages automatically.

Usage:
    python tests/e2e_v11_wave.py [--url http://127.0.0.1:8765/]
                                 [--xz-url http://127.0.0.1:8767/]
                                 [--shots DIR] [--report FILE] [--headed]

`--shots` is optional: when given, the two new screenshots
71-wave-multiselect.png / 72-search-pages.png are written into DIR.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime

from playwright.sync_api import sync_playwright

try:  # the default Windows console is GBK; never let a ▸ / ⌘ / — char abort the run
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v11_wave_report.json")

# known transient: /api/arrays is served by a teammate's newer backend; older
# running viewer processes log a 404. Recorded separately, never hidden.
KNOWN_PENDING_CONSOLE = ("/api/arrays",)


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def rect(page, sel):
    return page.evaluate(
        "(s) => { const n = document.querySelector(s); if (!n) return null; const b = n.getBoundingClientRect(); return { l: b.left, t: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom }; }",
        sel,
    )


def wait_ready(page, timeout=20000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(500)


def wait_loaded(page, timeout=12000):
    page.wait_for_function(
        """() => { const w = window.__wavebridge && window.__wavebridge.app.wave;
          if (!w || !w.rows.length) return false;
          return w.rows.every(r => !!(r.series || r.error)); }""",
        timeout=timeout,
    )
    page.wait_for_timeout(280)


def row_sel(path):
    return '#wave-labels .wave-row[data-path="%s"]' % path


def name_sel(path):
    return row_sel(path) + " .row-name"


def click_name(page, path, ctrl=False, wait=90):
    """Click the row NAME (never the value pill / bit toggle)."""
    if ctrl:
        page.click(name_sel(path), modifiers=["Control"])
    else:
        page.click(name_sel(path))
    page.wait_for_timeout(wait)


def row_menu(page, path, wait=350):
    page.click(name_sel(path), button="right")
    page.wait_for_timeout(wait)


def close_menu(page, wait=220):
    # Esc closes one submenu level at a time; press until the root menu is gone.
    for _ in range(5):
        if page.locator(".context-menu").count() == 0:
            break
        page.keyboard.press("Escape")
        page.wait_for_timeout(wait)


def ctx_cmd(page, cmd, wait=380):
    page.click('.context-menu > .ctx-item[data-cmd="%s"]' % cmd)
    page.wait_for_timeout(wait)


def sub_cmd(page, cmd, wait=420):
    page.click('.ctx-submenu .ctx-item[data-cmd="%s"]' % cmd)
    page.wait_for_timeout(wait)


def hover_cmd(page, cmd, root=".context-menu > ", wait=430):
    page.hover('%s.ctx-item[data-cmd="%s"]' % (root, cmd))
    page.wait_for_timeout(wait)


def menu_items(page, root=".context-menu > "):
    return page.evaluate(
        """(root) => Array.from(document.querySelectorAll(root + ' .ctx-item')).map(n => ({
            cmd: n.dataset.cmd || null,
            label: n.querySelector('.ctx-label') ? n.querySelector('.ctx-label').textContent : null,
            hint: n.querySelector('.ctx-hint') ? n.querySelector('.ctx-hint').textContent : null,
            disabled: !!n.disabled,
            checked: n.getAttribute('aria-checked') }))""",
        root.rstrip(),
    )


def menu_of(page, root=".context-menu > "):
    return {i["cmd"]: i for i in menu_items(page, root) if i["cmd"]}


def menu_headers(page):
    return page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-header')).map(n => n.textContent)")


def sub_items(page):
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('.ctx-submenu .ctx-item')).map(n => ({
            cmd: n.dataset.cmd || null,
            label: n.querySelector('.ctx-label') ? n.querySelector('.ctx-label').textContent : null,
            disabled: !!n.disabled, checked: n.getAttribute('aria-checked'),
            hint: n.querySelector('.ctx-hint') ? n.querySelector('.ctx-hint').textContent : null }))"""
    )


def sub_of(page):
    return {i["cmd"]: i for i in sub_items(page) if i["cmd"]}


def selection(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave;
          return { primary: w.selectedId, ids: Array.from(w.selectedIds || []), timer: w._clickTimer || 0,
            pending: w._pendingActivate ? w._pendingActivate.id : null,
            rows: Array.from(document.querySelectorAll('#wave-labels .wave-row')).map(e => ({
                id: e.dataset.id, path: e.dataset.path, sel: e.classList.contains('is-selected'),
                multi: e.classList.contains('is-multi-selected'), dataMulti: e.dataset.multi || null })) }; }"""
    )


def rows_state(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave; return w.rows.map(r => ({
            id: r.id, path: r.sig.path, width: r.sig.width, radix: r.radix || null, expr: r.expr ? r.expr.text : null,
            analog: !!r.analog, analogH: r.analogH, analogMode: r.analogMode, offset: r.offset, hidden: !!r.hidden })); }"""
    )


def by_path(rows, path):
    return next((r for r in rows if r["path"] == path), None)


def rid(page, path):
    return page.evaluate("(p) => { const r = window.__wavebridge.app.wave.rows.find(r => r.sig.path === p); return r ? r.id : null; }", path)


def dom_row(page, path):
    return page.evaluate(
        """(p) => { const e = document.querySelector('#wave-labels .wave-row[data-path="' + p + '"]'); if (!e) return null;
            const v = e.querySelector('.row-val'); const b = e.querySelector('.row-offset-badge'); const r = e.getBoundingClientRect();
            return { cls: e.className, val: v ? v.textContent : null, h: Math.round(r.height), badge: b ? b.textContent : null,
              sel: e.classList.contains('is-selected'), multi: e.classList.contains('is-multi-selected'),
              dataMulti: e.dataset.multi || null, hidden: e.classList.contains('is-hidden-row') }; }""",
        path,
    )


def set_cursor(page, tick):
    page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", tick)
    page.wait_for_timeout(150)


def top_cmds(page):
    return [i["cmd"] for i in menu_items(page) if i["cmd"]]


def logic_checked(page):
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('#logic-signals .logic-sig-check')).filter(n => n.checked).map(n => n.dataset.path)"
    )


def derived_info(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => r.expr).map(r => ({
            id: r.id, text: r.expr.text, width: r.sig.width, name: r.sig.name,
            paths: r.expr.inputs.map(i => i.path), n: r.series ? r.series.length : 0, err: r.error || null })); }"""
    )


def search_state(page):
    return page.evaluate(
        """() => { const q = (s) => document.querySelector(s); const w = window.__wavebridge.app.wave;
          const qa = (s) => Array.from(document.querySelectorAll(s));
          return { open: q('#search-modal') ? !q('#search-modal').hidden : false,
            count: q('#search-count') ? q('#search-count').textContent : '',
            err: q('#search-error') ? q('#search-error').textContent : '',
            errHidden: q('#search-error') ? q('#search-error').hidden : true,
            pager: q('#search-pager') ? { exists: true, hidden: q('#search-pager').hidden, info: q('#search-page-info').textContent,
                prevDisabled: q('#search-page-prev').disabled, nextDisabled: q('#search-page-next').disabled,
                size: q('#search-page-size').textContent } : { exists: false },
            results: qa('#search-results .search-result').map(n => ({ idx: Number(n.dataset.index), tick: Number(n.dataset.tick),
                sidx: (n.querySelector('.sr-idx') || {}).textContent || '', cur: n.classList.contains('is-current') })),
            current: qa('#search-results .search-result.is-current').map(n => Number(n.dataset.index)),
            cursor: w ? w.cursor : null,
            search: w && w._search ? { page: w._search.page, pageSize: w._search.pageSize, index: w._search.index,
                n: w._search.matches.length, total: w._search.total, ticks: w._search.matches.map(m => m.tick) } : null,
            marks: w && w._searchMarks ? { ticks: w._searchMarks.ticks.slice(), index: w._searchMarks.index } : null }; }"""
    )


def search_fill(page, text, wait=520):
    page.fill("#search-value", text)
    page.wait_for_timeout(wait)


def top_menu_absent(page):
    """True when the current row/canvas menu has no 全部信号 / all-* / follow-default entries."""
    items = menu_items(page)
    cmds = [i["cmd"] or "" for i in items]
    labels = [i["label"] or "" for i in items]
    bad = [c for c in cmds if c == "all-signals" or c.startswith("all-") or c == "row-follow-default"]
    bad += [l for l in labels if l.startswith("全部信号") or l.startswith("跟随全部信号")]
    return bad


def snap(page, shots_dir, files, name):
    """Take a screenshot when --shots was given; returns the absolute path (or None)."""
    if not shots_dir:
        return None
    p = os.path.join(shots_dir, name)
    page.screenshot(path=p)
    files.append(name)
    return p


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--xz-url", default="http://127.0.0.1:8767/")
    ap.add_argument("--shots", default=None)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots_dir = os.path.abspath(args.shots) if args.shots else None
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
    base = args.url.rstrip("/") + "/"
    xz_url = args.xz_url.rstrip("/") + "/"

    started = datetime.now()
    results: list[dict] = []
    console_errors: list[str] = []
    known_console: list[str] = []
    page_errors: list[str] = []
    xz_console_errors: list[str] = []
    xz_page_errors: list[str] = []
    shot_files: list[str] = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:400]) if detail != "" else ""), flush=True)
        return bool(ok)

    def note_console(bucket, msg):
        if msg.type != "error":
            return
        loc = (msg.location or {}).get("url", "") or ""
        blob = msg.text + " @ " + loc
        if any(k in blob for k in KNOWN_PENDING_CONSOLE) or "favicon" in blob:
            known_console.append(blob)
            return
        bucket.append(blob)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("console", lambda m: note_console(console_errors, m))
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        try:
            # =================================================================
            # A. boot, toolbar cleanup, add signals, menus without 全部信号
            # =================================================================
            print("\n--- A. boot / entry cleanup / add signals ---", flush=True)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
            page.reload(wait_until="domcontentloaded")
            wait_ready(page)

            check("A01 boot: app ready (aria-busy=false), no #btn-logic in the toolbar",
                  page.get_attribute("#app", "aria-busy") == "false" and page.locator("#btn-logic").count() == 0,
                  "btn-logic count=%d" % page.locator("#btn-logic").count())
            check("A02 #btn-logic is gone from the whole document (v0.11 moved 逻辑运算 to the row menu)",
                  page.evaluate("() => !document.querySelector('#btn-logic') && !document.querySelector('.wave-head .tool-btn-logic')"))

            page.evaluate(
                "() => { for (const p of ['tb.dut.q', 'tb.en', 'tb.dut.load_value', 'tb.dut.q_next']) window.__wavebridge.addSignalByPath(p); }"
            )
            wait_loaded(page)
            paths0 = [r["path"] for r in rows_state(page)]
            Q, EN, LV, QN = "tb.dut.q", "tb.en", "tb.dut.load_value", "tb.dut.q_next"
            check("A03 add 4 real signals via addSignalByPath (q, en, load_value, q_next)",
                  paths0 == [Q, EN, LV, QN], paths0)

            # single-row menu: 逻辑运算 label, no 全部信号, no 跟随全部信号默认进制
            row_menu(page, Q)
            mi = menu_of(page)
            bad = top_menu_absent(page)
            lbl = mi.get("row-logic", {}).get("label")
            check("A04 row menu (single): row-logic label is exactly 逻辑运算 and enabled; no multi header",
                  lbl == "逻辑运算" and mi.get("row-logic") and not mi["row-logic"]["disabled"] and not menu_headers(page), (lbl, menu_headers(page)))
            check("A05 row menu (single): no 全部信号 / all-* / 跟随全部信号默认进制 entries remain",
                  not bad, bad)
            check("A06 row menu (single): common items intact in order (搜索数值 / 逻辑运算 / 进制 / 有符号·无符号 / 模拟显示 / 时间偏移 / 隐藏 / 移除 / 清除所有)",
                  all(c in top_cmds(page) for c in ["jump-src", "copy-path", "row-search", "row-logic", "row-radix", "row-sign",
                                                    "row-analog", "row-analog-opts", "row-bits-expand", "row-offset", "move-up", "move-down",
                                                    "toggle-hidden", "remove-row", "clear-all"])
                  and len([i for i in menu_items(page) if i["cmd"]]) == 15,
                  [i["cmd"] for i in menu_items(page) if i["cmd"]])
            check("A07 single-row remove-row label is 移除信号 (unchanged)",
                  mi.get("remove-row", {}).get("label") == "移除信号" and mi.get("toggle-hidden", {}).get("label") == "隐藏信号",
                  (mi.get("remove-row", {}).get("label"), mi.get("toggle-hidden", {}).get("label")))
            close_menu(page)

            # canvas blank-area menu: no 全部信号 submenu either
            canv = rect(page, "#wave-canvas")
            last_bottom = page.evaluate("() => { const e = document.querySelector('#wave-labels .wave-row:last-child'); return e ? e.getBoundingClientRect().bottom : 0; }")
            empty_y = int(min(canv["h"] - 24, max(last_bottom - canv["t"] + 60, 260)))
            page.click("#wave-canvas", button="right", position={"x": 90, "y": empty_y})
            page.wait_for_timeout(350)
            canvas_items = menu_items(page)
            canvas_cmds = [i["cmd"] for i in canvas_items if i["cmd"]]
            bad_c = top_menu_absent(page)
            check("A08 canvas blank-area menu: no 全部信号 / all-* entries; Fit / 缩放 / 隐藏所有 / 显示所有 / 清除所有 intact",
                  not bad_c and all(c in canvas_cmds for c in ["fit", "zoom-in", "zoom-out", "hide-all", "show-all", "clear-all"]) and "all-signals" not in canvas_cmds,
                  (canvas_cmds, bad_c))
            close_menu(page)
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(120)

            # =================================================================
            # B. Ctrl+click multi-selection
            # =================================================================
            print("\n--- B. Ctrl+click multi-select ---", flush=True)
            src_before = page.evaluate(
                "() => ({ active: window.__wavebridge.app.source.activeFile || null, tabs: document.querySelectorAll('.source-tab').length })"
            )
            click_name(page, Q, ctrl=True)
            s = selection(page)
            dq, de, dl, dqn = dom_row(page, Q), dom_row(page, EN), dom_row(page, LV), dom_row(page, QN)
            check("B01 Ctrl+click q (from no selection): selectedIds=[q], primary=q, .is-selected on q only",
                  s["ids"] == ["2"] and s["primary"] == "2" and dq["sel"] and not dq["multi"] and not de["sel"] and not de["multi"],
                  (s["ids"], s["primary"]))
            check("B02 Ctrl+click is additive and does not schedule activation: no timer / pending row, no source jump/tab change",
                  s["timer"] == 0 and s["pending"] is None
                  and page.evaluate("() => ({ active: window.__wavebridge.app.source.activeFile || null, tabs: document.querySelectorAll('.source-tab').length })") == src_before,
                  (s["timer"], s["pending"], src_before))

            click_name(page, EN, ctrl=True)
            s = selection(page)
            dq, de, dl = dom_row(page, Q), dom_row(page, EN), dom_row(page, LV)
            check("B03 Ctrl+click en: selectedIds={q,en}, primary=en; q .is-multi-selected + data-multi=1, en .is-selected (not multi)",
                  s["ids"] == ["2", "*"] and s["primary"] == "*"
                  and dq["multi"] and dq["dataMulti"] == "1" and not dq["sel"]
                  and de["sel"] and not de["multi"] and de["dataMulti"] is None,
                  (s["ids"], s["primary"], dq["cls"], de["cls"]))
            check("B04 multi-select ctrl+click still does not jump to source (source active file / tab count unchanged, timer cleared)",
                  s["timer"] == 0 and s["pending"] is None
                  and page.evaluate("() => ({ active: window.__wavebridge.app.source.activeFile || null, tabs: document.querySelectorAll('.source-tab').length })") == src_before,
                  (s["timer"], s["pending"]))

            click_name(page, LV, ctrl=True)
            s = selection(page)
            check("B05 Ctrl+click load_value: 3 selected {q,en,load_value}, primary=load_value; exactly 2 .is-multi-selected rows",
                  s["ids"] == ["2", "*", "/"] and s["primary"] == "/"
                  and sum(1 for r in s["rows"] if r["multi"]) == 2 and sum(1 for r in s["rows"] if r["sel"]) == 1
                  and sum(1 for r in s["rows"] if r["multi"] and r["dataMulti"] == "1") == 2,
                  (s["ids"], s["primary"], [r["path"] for r in s["rows"] if r["multi"]]))
            click_name(page, LV, ctrl=True)
            s = selection(page)
            check("B06 Ctrl+click an already-selected row toggles it off (size 3 → 2): load_value removed, primary falls back to en",
                  s["ids"] == ["2", "*"] and s["primary"] == "*" and not dom_row(page, LV)["multi"] and not dom_row(page, LV)["sel"],
                  (s["ids"], s["primary"]))
            click_name(page, EN, ctrl=True)
            s = selection(page)
            check("B07 Ctrl+click en again removes it (size 2 → 1): only q stays primary/.is-selected, no .is-multi-selected left",
                  s["ids"] == ["2"] and s["primary"] == "2"
                  and sum(1 for r in s["rows"] if r["multi"]) == 0 and dom_row(page, Q)["sel"],
                  (s["ids"], s["primary"]))

            click_name(page, QN)  # plain click → collapses to single selection
            page.wait_for_timeout(60)
            s = selection(page)
            check("B08 plain click q_next collapses the selection to that one row (selectedIds=[q_next], primary=q_next, no multi)",
                  s["ids"] == ["3"] and s["primary"] == "3" and dom_row(page, QN)["sel"] and not dom_row(page, Q)["sel"]
                  and sum(1 for r in s["rows"] if r["multi"]) == 0,
                  (s["ids"], s["primary"]))
            click_name(page, Q, ctrl=True)  # must cancel q_next's pending delayed activation
            page.wait_for_timeout(60)
            s = selection(page)
            check("B09 Ctrl+click q while q_next had a pending single-click activation: selection={q_next,q}, primary=q, timer cancelled",
                  s["ids"] == ["3", "2"] and s["primary"] == "2" and s["timer"] == 0 and s["pending"] is None,
                  (s["ids"], s["primary"], s["timer"], s["pending"]))
            click_name(page, LV, ctrl=True)
            s = selection(page)
            check("B10 Ctrl+click load_value → 3 selected again {q_next,q,load_value}, primary=load_value",
                  len(s["ids"]) == 3 and set(s["ids"]) == {"3", "2", "/"} and s["primary"] == "/", s["ids"])

            # right-click inside the multi-selection keeps the set and makes the clicked row primary
            row_menu(page, Q)
            s = selection(page)
            hdr = menu_headers(page)
            mi = menu_of(page)
            bad = top_menu_absent(page)
            check("B11 right-click an already-selected row keeps the 3-row selection; clicked row q becomes primary",
                  s["ids"] == ["3", "2", "/"] and s["primary"] == "2"
                  and dom_row(page, Q)["sel"] and dom_row(page, QN)["multi"] and dom_row(page, LV)["multi"],
                  (s["ids"], s["primary"]))
            check("B12 multi menu header: 已选 3 行 — 以下配置同时生效（右键主行：tb.dut.q）",
                  len(hdr) == 1 and "已选 3 行" in hdr[0] and "以下配置同时生效" in hdr[0] and Q in hdr[0], hdr)
            check("B13 multi menu labels: 移除 3 个信号 / 隐藏信号 / 逻辑运算 enabled; no 全部信号 / all-* / follow-default",
                  mi.get("remove-row", {}).get("label") == "移除 3 个信号" and mi.get("toggle-hidden", {}).get("label") == "隐藏信号"
                  and mi.get("row-logic", {}).get("label") == "逻辑运算" and not mi["row-logic"]["disabled"] and not bad,
                  (mi.get("remove-row", {}).get("label"), bad))
            snap(page, shots_dir, shot_files, "71-wave-multiselect.png")
            close_menu(page)

            # right-click a row OUTSIDE the selection → back to single selection, no header
            row_menu(page, EN)
            s = selection(page)
            hdr = menu_headers(page)
            check("B14 right-click a row outside the selection collapses to that one row (selectedIds=[en], no multi header)",
                  s["ids"] == ["*"] and s["primary"] == "*" and not hdr and sum(1 for r in s["rows"] if r["multi"]) == 0,
                  (s["ids"], s["primary"], hdr))
            close_menu(page)

            # right-click on the PLOT of an already-selected row also keeps the multi-selection
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            click_name(page, Q)
            click_name(page, QN, ctrl=True)
            canvas_r = rect(page, "#wave-canvas")
            row_r = rect(page, row_sel(QN))
            rcy = int(round(row_r["t"] + row_r["h"] / 2))
            page.mouse.click(int(canvas_r["l"] + 220), rcy, button="right")
            page.wait_for_timeout(380)
            s = selection(page)
            hdr = menu_headers(page)
            check("B15 right-click the PLOT of a selected row keeps the selection (still 2 rows, plot row becomes primary) and opens the multi menu",
                  set(s["ids"]) == {"2", "3"} and s["primary"] == "3" and any("已选 2 行" in h for h in hdr),
                  (s["ids"], s["primary"], hdr))
            close_menu(page)

            # =================================================================
            # C. batch configuration on q + q_next
            # =================================================================
            print("\n--- C. batch configuration (radix / sign / analog / offset / hide) ---", flush=True)
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            click_name(page, Q)
            click_name(page, QN, ctrl=True)
            s = selection(page)
            check("C01 select q then Ctrl+click q_next: {q, q_next}, primary=q_next (both 8-bit rows)",
                  set(s["ids"]) == {"2", "3"} and s["primary"] == "3"
                  and by_path(rows_state(page), Q)["width"] == 8 and by_path(rows_state(page), QN)["width"] == 8,
                  (s["ids"], s["primary"]))

            # --- radix BIN for both -----------------------------------------
            row_menu(page, Q)  # keeps selection, primary → q
            s = selection(page)
            check("C02 right-click q (selected): primary switches to q, selection still 2 rows; header 已选 2 行",
                  s["primary"] == "2" and set(s["ids"]) == {"2", "3"} and any("已选 2 行" in h for h in menu_headers(page)),
                  (s["primary"], menu_headers(page)))
            target_ids = page.evaluate("() => { const w = window.__wavebridge.app.wave; return w._targetIds('2'); }")
            check("C03 _targetIds(q) returns both selected row ids; _targetIds(en) returns just ['*']",
                  set(target_ids) == {"2", "3"} and page.evaluate("() => window.__wavebridge.app.wave._targetIds('*')") == ["*"], target_ids)
            hover_cmd(page, "row-radix")
            sub = sub_of(page)
            check("C04 进制 submenu offers HEX/BIN/ASCII; HEX is checked before (both rows follow the default hex), BIN is not",
                  all(c in sub for c in ["row-radix-hex", "row-radix-bin", "row-radix-ascii"])
                  and sub["row-radix-hex"]["checked"] == "true" and sub["row-radix-bin"]["checked"] == "false",
                  {k: (v["checked"], v["disabled"]) for k, v in sub.items() if k.startswith("row-radix")})
            sub_cmd(page, "row-radix-bin")
            rs = rows_state(page)
            dq, dqn, de, dl = dom_row(page, Q), dom_row(page, QN), dom_row(page, EN), dom_row(page, LV)
            check("C05 batch 进制 ▸ BIN: BOTH q and q_next radix='bin' (values 8'b…), unselected en/load_value radix stay null",
                  by_path(rs, Q)["radix"] == "bin" and by_path(rs, QN)["radix"] == "bin"
                  and by_path(rs, EN)["radix"] is None and by_path(rs, LV)["radix"] is None,
                  [(r["path"], r["radix"]) for r in rs])
            check("C06 batch BIN reflected in the value column for both rows: 8'b00000000 at cursor 0, unselected rows unchanged (8'h00)",
                  dq["val"] == "8'b00000000" and dqn["val"] == "8'b00000000" and len(dq["val"]) == 11
                  and (dl["val"] or "").startswith("8'h") and de["val"] == "0",
                  (dq["val"], dqn["val"], de["val"], dl["val"]))

            row_menu(page, Q)
            hover_cmd(page, "row-radix")
            sub = sub_of(page)
            check("C07 reopening 进制 on the multi-selection: BIN is checked (every target is bin), HEX not checked",
                  sub["row-radix-bin"]["checked"] == "true" and sub["row-radix-hex"]["checked"] != "true",
                  {k: v["checked"] for k, v in sub.items() if k.startswith("row-radix")})
            close_menu(page)

            # --- signed / unsigned ------------------------------------------
            row_menu(page, Q)
            hover_cmd(page, "row-sign")
            sub = sub_of(page)
            check("C08 有符号 / 无符号 submenu offers UNSIGNED + SIGNED, both unchecked before",
                  all(c in sub for c in ["row-sign-dec", "row-sign-signed"]) and sub["row-sign-signed"]["checked"] != "true",
                  {k: v["checked"] for k, v in sub.items() if k.startswith("row-sign")})
            sub_cmd(page, "row-sign-signed")
            set_cursor(page, 115000)
            rs = rows_state(page)
            dq = dom_row(page, Q)
            check("C09 batch 有符号: both q and q_next radix='signed'; unselected en/load_value stay null",
                  by_path(rs, Q)["radix"] == "signed" and by_path(rs, QN)["radix"] == "signed"
                  and by_path(rs, EN)["radix"] is None and by_path(rs, LV)["radix"] is None,
                  [(r["path"], r["radix"]) for r in rs])
            check("C10 batch SIGNED value: q at 115000 ps (0xFF) renders -1 while unselected load_value still shows hex",
                  dq["val"] == "-1" and (dom_row(page, LV)["val"] or "").startswith("8'h"),
                  (dq["val"], dom_row(page, LV)["val"]))

            row_menu(page, Q)
            hover_cmd(page, "row-sign")
            sub = sub_of(page)
            check("C11 reopening 有符号 / 无符号: SIGNED checked for the multi-selection",
                  sub["row-sign-signed"]["checked"] == "true" and sub["row-sign-dec"]["checked"] != "true",
                  {k: v["checked"] for k, v in sub.items() if k.startswith("row-sign")})
            sub_cmd(page, "row-sign-dec")
            rs = rows_state(page)
            check("C12 batch 无符号 (UNSIGNED): both rows radix='dec'; q at 115000 ps shows 255",
                  by_path(rs, Q)["radix"] == "dec" and by_path(rs, QN)["radix"] == "dec" and dom_row(page, Q)["val"] == "255",
                  [(by_path(rs, Q)["radix"], by_path(rs, QN)["radix"]), dom_row(page, Q)["val"]])
            set_cursor(page, 0)

            # --- analog on / off / style / height ---------------------------
            row_menu(page, Q)
            mi = menu_of(page)
            check("C13 analog toggle on a multi-selection of two digital 8-bit rows: label 显示为模拟波形, unchecked, enabled",
                  mi["row-analog"]["label"] == "显示为模拟波形" and mi["row-analog"]["checked"] == "false" and not mi["row-analog"]["disabled"],
                  (mi["row-analog"]["label"], mi["row-analog"]["checked"]))
            ctx_cmd(page, "row-analog")
            rs = rows_state(page)
            dq, dqn, de, dl = dom_row(page, Q), dom_row(page, QN), dom_row(page, EN), dom_row(page, LV)
            check("C14 batch 显示为模拟波形: BOTH q and q_next analog=true, analogH=72, analogMode='line'; unselected rows stay digital",
                  by_path(rs, Q)["analog"] and by_path(rs, QN)["analog"] and by_path(rs, Q)["analogH"] == 72 and by_path(rs, QN)["analogH"] == 72
                  and not by_path(rs, EN)["analog"] and not by_path(rs, LV)["analog"],
                  [(r["path"], r["analog"], r["analogH"]) for r in rs])
            check("C15 batch analog DOM: both rows are 72px tall with .is-analog / .is-analog-line; unselected rows keep 36px (v0.13: 1-bit = 36 too)",
                  dq["h"] == 72 and dqn["h"] == 72 and "is-analog" in dq["cls"] and "is-analog-line" in dq["cls"]
                  and "is-analog" in dqn["cls"] and de["h"] == 36 and dl["h"] == 36,
                  (dq["h"], dqn["h"], de["h"], dl["h"]))

            row_menu(page, Q)
            mi = menu_of(page)
            check("C16 reopening on the analog multi-selection: label 切回数字波形, checked, 模拟显示 submenu enabled",
                  mi["row-analog"]["label"] == "切回数字波形" and mi["row-analog"]["checked"] == "true"
                  and not mi["row-analog-opts"]["disabled"],
                  (mi["row-analog"]["label"], mi["row-analog"]["checked"]))
            hover_cmd(page, "row-analog-opts")
            sub = sub_of(page)
            check("C17 模拟显示 submenu: toggle checked, 样式 / 高度 enabled for analog targets",
                  sub["row-analog-opts-toggle"]["checked"] == "true" and not sub["row-analog-style"]["disabled"] and not sub["row-analog-height"]["disabled"],
                  {k: (v["checked"], v["disabled"]) for k, v in sub.items() if k.startswith("row-analog")})
            hover_cmd(page, "row-analog-style", root=".ctx-submenu ")
            sub = sub_of(page)
            check("C18 样式 submenu lists all 5 modes, enabled, 折线（line） checked for both",
                  all(("row-analog-mode-" + m) in sub for m in ["line", "step", "dots", "line-dots", "bars"])
                  and all(not sub["row-analog-mode-" + m]["disabled"] for m in ["line", "step", "dots", "line-dots", "bars"])
                  and sub["row-analog-mode-line"]["checked"] == "true" and sub["row-analog-mode-step"]["checked"] != "true",
                  {k: (v["checked"], v["disabled"]) for k, v in sub.items() if k.startswith("row-analog-mode")})
            sub_cmd(page, "row-analog-mode-step")
            rs = rows_state(page)
            dq, dqn = dom_row(page, Q), dom_row(page, QN)
            check("C19 batch 模拟样式 ▸ 阶梯: BOTH rows analogMode='step', DOM .is-analog-step; unselected load_value still 'line'",
                  by_path(rs, Q)["analogMode"] == "step" and by_path(rs, QN)["analogMode"] == "step"
                  and "is-analog-step" in dq["cls"] and "is-analog-step" in dqn["cls"]
                  and by_path(rs, LV)["analogMode"] == "line",
                  (by_path(rs, Q)["analogMode"], by_path(rs, QN)["analogMode"], by_path(rs, LV)["analogMode"]))

            row_menu(page, Q)
            hover_cmd(page, "row-analog-opts")
            hover_cmd(page, "row-analog-style", root=".ctx-submenu ")
            sub = sub_of(page)
            check("C20 reopening 模拟显示 ▸ 样式: only 阶梯（step） checked for the multi-selection",
                  sub["row-analog-mode-step"]["checked"] == "true" and sub["row-analog-mode-line"]["checked"] != "true",
                  {k: v["checked"] for k, v in sub.items() if k.startswith("row-analog-mode")})
            hover_cmd(page, "row-analog-height", root=".ctx-submenu ")
            sub = sub_of(page)
            check("C21 高度 submenu lists 48/72/96/128, enabled, 72 px checked for both",
                  all(("row-analog-height-%d" % h) in sub for h in [48, 72, 96, 128])
                  and all(not sub["row-analog-height-%d" % h]["disabled"] for h in [48, 72, 96, 128])
                  and sub["row-analog-height-72"]["checked"] == "true",
                  {k: (v["checked"], v["disabled"]) for k, v in sub.items() if k.startswith("row-analog-height")})
            sub_cmd(page, "row-analog-height-48")
            rs = rows_state(page)
            dq, dqn = dom_row(page, Q), dom_row(page, QN)
            check("C22 batch 模拟高度 ▸ 48: BOTH rows analogH=48 and DOM height 48px; unselected rows unchanged",
                  by_path(rs, Q)["analogH"] == 48 and by_path(rs, QN)["analogH"] == 48 and dq["h"] == 48 and dqn["h"] == 48
                  and by_path(rs, LV)["analogH"] is None,
                  (dq["h"], dqn["h"], by_path(rs, LV)["analogH"]))

            row_menu(page, Q)
            hover_cmd(page, "row-analog-opts")
            hover_cmd(page, "row-analog-height", root=".ctx-submenu ")
            sub_cmd(page, "row-analog-height-96")
            rs = rows_state(page)
            dq, dqn = dom_row(page, Q), dom_row(page, QN)
            check("C23 batch 模拟高度 ▸ 96: BOTH rows analogH=96 and DOM height 96px",
                  by_path(rs, Q)["analogH"] == 96 and by_path(rs, QN)["analogH"] == 96 and dq["h"] == 96 and dqn["h"] == 96,
                  (dq["h"], dqn["h"]))

            # --- offset step / reset / custom (primary only) ---------------
            row_menu(page, Q)
            hover_cmd(page, "row-offset")
            sub = sub_of(page)
            hdr = page.evaluate("() => Array.from(document.querySelectorAll('.ctx-submenu .ctx-header')).map(n => n.textContent)")
            check("C24 时间偏移 submenu on multi-selection: header mentions 已选 2 行 + 主行偏移; step/half/custom/reset items present, reset disabled at 0",
                  any("已选 2 行" in h and "主行偏移" in h for h in hdr)
                  and all(c in sub for c in ["row-offset-left-step", "row-offset-right-step", "row-offset-left-half", "row-offset-right-half", "row-offset-custom", "row-offset-reset"])
                  and sub["row-offset-reset"]["disabled"] is True,
                  (hdr, list(sub.keys())))
            step = page.evaluate("() => window.__wavebridge.app.wave.offsetStep()")
            sub_cmd(page, "row-offset-right-step")
            rs = rows_state(page)
            check("C25 batch 右移（延后）: BOTH q and q_next offset == offsetStep (%s); unselected rows stay at 0" % step,
                  by_path(rs, Q)["offset"] == step and by_path(rs, QN)["offset"] == step
                  and by_path(rs, EN)["offset"] == 0 and by_path(rs, LV)["offset"] == 0,
                  [(r["path"], r["offset"]) for r in rs])
            check("C26 offset DOM badges appear on both selected rows",
                  bool(dom_row(page, Q)["badge"]) and bool(dom_row(page, QN)["badge"]) and dom_row(page, Q)["badge"] == dom_row(page, QN)["badge"],
                  (dom_row(page, Q)["badge"], dom_row(page, QN)["badge"]))
            row_menu(page, Q)
            hover_cmd(page, "row-offset")
            sub = sub_of(page)
            check("C27 after offset: 重置偏移 (0) is enabled in the multi-selection offset submenu",
                  sub["row-offset-reset"]["disabled"] is False, sub["row-offset-reset"])
            sub_cmd(page, "row-offset-reset")
            rs = rows_state(page)
            check("C28 batch 重置偏移 (0): BOTH offsets back to 0, badges gone",
                  by_path(rs, Q)["offset"] == 0 and by_path(rs, QN)["offset"] == 0
                  and dom_row(page, Q)["badge"] is None and dom_row(page, QN)["badge"] is None,
                  [(r["path"], r["offset"]) for r in rs])

            row_menu(page, Q)
            hover_cmd(page, "row-offset")
            sub_cmd(page, "row-offset-custom")
            page.wait_for_timeout(250)
            off_state = page.evaluate(
                "() => { const m = document.querySelector('#offset-modal'); const w = window.__wavebridge.app.wave; return { open: m && !m.hidden, id: w._offsetRowId, targetPath: w._offsetRowId ? (w.rowById(w._offsetRowId) || {}).sig && w.rowById(w._offsetRowId).sig.path : null }; }"
            )
            check("C29 自定义偏移… stays primary-only: opens #offset-modal for q (not for q_next)",
                  off_state["open"] and off_state["id"] == "2" and off_state["targetPath"] == Q, off_state)
            page.click("#offset-cancel")
            page.wait_for_timeout(300)
            rs = rows_state(page)
            check("C30 closing the custom-offset dialog leaves both offsets at 0 and the selection intact",
                  by_path(rs, Q)["offset"] == 0 and by_path(rs, QN)["offset"] == 0
                  and set(selection(page)["ids"]) == {"2", "3"},
                  [(by_path(rs, Q)["offset"], by_path(rs, QN)["offset"]), selection(page)["ids"]])

            # --- hide / show ------------------------------------------------
            row_menu(page, Q)
            mi = menu_of(page)
            check("C31 multi hide label 隐藏信号 when any target is visible; enabled",
                  mi["toggle-hidden"]["label"] == "隐藏信号" and not mi["toggle-hidden"]["disabled"], mi["toggle-hidden"])
            ctx_cmd(page, "toggle-hidden")
            rs = rows_state(page)
            dq, dqn = dom_row(page, Q), dom_row(page, QN)
            check("C32 batch 隐藏信号: BOTH q and q_next hidden=true + DOM .is-hidden-row; unselected en/load_value stay visible",
                  by_path(rs, Q)["hidden"] and by_path(rs, QN)["hidden"]
                  and not by_path(rs, EN)["hidden"] and not by_path(rs, LV)["hidden"]
                  and dq["hidden"] and dqn["hidden"] and not dom_row(page, EN)["hidden"] and not dom_row(page, LV)["hidden"],
                  [(r["path"], r["hidden"]) for r in rs])
            row_menu(page, Q)
            mi = menu_of(page)
            check("C33 reopening on the hidden multi-selection: label becomes 显示信号",
                  mi["toggle-hidden"]["label"] == "显示信号", mi["toggle-hidden"])
            ctx_cmd(page, "toggle-hidden")
            rs = rows_state(page)
            check("C34 batch 显示信号: BOTH rows hidden=false, no .is-hidden-row left",
                  not by_path(rs, Q)["hidden"] and not by_path(rs, QN)["hidden"]
                  and not dom_row(page, Q)["hidden"] and not dom_row(page, QN)["hidden"],
                  [(r["path"], r["hidden"]) for r in rs])

            # =================================================================
            # D. 逻辑运算 from the row menu, pre-checked from the selection
            # =================================================================
            print("\n--- D. 逻辑运算 (row menu only) with selection-aware preselect ---", flush=True)
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            click_name(page, Q)
            click_name(page, EN, ctrl=True)
            row_menu(page, Q)
            mi = menu_of(page)
            check("D01 multi-selection row menu: 逻辑运算 enabled, label exactly 逻辑运算; header 已选 2 行",
                  mi["row-logic"]["label"] == "逻辑运算" and not mi["row-logic"]["disabled"] and any("已选 2 行" in h for h in menu_headers(page)),
                  (mi["row-logic"], menu_headers(page)))
            ctx_cmd(page, "row-logic")
            page.wait_for_timeout(200)
            dlg = page.evaluate(
                "() => { const m = document.querySelector('#logic-modal'); return { open: !!m && !m.hidden && m.classList.contains('is-open'), title: (document.querySelector('#logic-title') || {}).textContent || '' }; }"
            )
            pre = logic_checked(page)
            check("D02 row menu ▸ 逻辑运算 opens #logic-modal and pre-checks BOTH selected non-derived rows (q + en), in row order",
                  dlg["open"] and dlg["title"] == "信号逻辑运算" and pre == [Q, EN], (dlg, pre))
            page.fill("#logic-expr", "q & en")
            page.wait_for_timeout(320)
            prev = (page.text_content("#logic-preview") or "").strip()
            dis = page.is_disabled("#logic-apply")
            check("D03 formula q & en (from the pre-checked selection) validates: 结果位宽：8 bit, apply enabled",
                  "结果位宽：8 bit" in prev and not dis, (prev, dis))
            page.click("#logic-apply")
            page.wait_for_timeout(650)
            wait_loaded(page)
            dinfo = derived_info(page)
            d1 = next((d for d in dinfo if d["text"] == "q & en"), None)
            check("D04 apply from the row menu creates the derived row ƒ q & en (8 bit, inputs tb.dut.q + tb.en, series computed)",
                  d1 is not None and d1["width"] == 8 and d1["paths"] == [Q, EN] and d1["n"] > 0 and d1["err"] is None
                  and len(rows_state(page)) == 5,
                  (d1, [r["path"] for r in rows_state(page)]))
            check("D05 derived row DOM exists with .row-expr-badge and data-expr=1 (ƒ q & en)",
                  page.locator('.wave-row[data-expr="1"]').count() == 1
                  and (page.text_content('.wave-row[data-expr="1"] .row-expr-badge') or "").strip() == "逻辑",
                  page.locator('.wave-row[data-expr="1"]').count())

            # single selection → only that row is pre-checked
            close_menu(page) if page.locator(".context-menu").count() else None
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            click_name(page, Q)
            row_menu(page, Q)
            ctx_cmd(page, "row-logic")
            page.wait_for_timeout(200)
            pre_single = logic_checked(page)
            check("D06 single-selected q → row menu ▸ 逻辑运算 pre-checks only tb.dut.q",
                  pre_single == [Q], pre_single)
            page.keyboard.press("Escape")
            page.wait_for_timeout(320)

            # derived row: row-logic disabled with hint
            derived_path = page.evaluate("() => { const r = window.__wavebridge.app.wave.rows.find(r => r.expr); return r ? r.sig.path : null; }")
            page.click('#wave-labels .wave-row[data-expr="1"] .row-name', button="right")
            page.wait_for_timeout(360)
            mi = menu_of(page)
            check("D07 derived row menu: 逻辑运算 disabled with hint 派生信号不能作为输入; 搜索数值 still enabled",
                  mi["row-logic"]["label"] == "逻辑运算" and mi["row-logic"]["disabled"] is True
                  and mi["row-logic"]["hint"] == "派生信号不能作为输入" and not mi["row-search"]["disabled"],
                  (mi["row-logic"], mi["row-search"]["disabled"]))
            close_menu(page)

            # selection q + derived: the dialog pre-checks only the non-derived rows
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            click_name(page, Q)
            page.click('#wave-labels .wave-row[data-expr="1"] .row-name', modifiers=["Control"])
            page.wait_for_timeout(160)
            s = selection(page)
            check("D08 Ctrl+click also multi-selects a derived row (2 selected: q + derived); header counts both",
                  len(s["ids"]) == 2 and any(r["multi"] or r["sel"] for r in s["rows"] if r["path"] == derived_path),
                  (s["ids"], s["primary"]))
            row_menu(page, Q)
            hdr = menu_headers(page)
            ctx_cmd(page, "row-logic")
            page.wait_for_timeout(220)
            pre_mixed = logic_checked(page)
            check("D09 multi-selection q + derived → 逻辑运算 pre-checks ONLY the non-derived row q (derived rows are never logic inputs)",
                  pre_mixed == [Q] and any("已选 2 行" in h for h in hdr), (pre_mixed, hdr))
            page.keyboard.press("Escape")
            page.wait_for_timeout(320)

            # a second formula through the menu on a 1-bit row
            click_name(page, EN)
            page.wait_for_timeout(220)
            row_menu(page, EN)
            ctx_cmd(page, "row-logic")
            page.wait_for_timeout(220)
            pre_en = logic_checked(page)
            page.fill("#logic-expr", "~en")
            page.wait_for_timeout(320)
            page.click("#logic-apply")
            page.wait_for_timeout(650)
            wait_loaded(page)
            d2 = next((d for d in derived_info(page) if d["text"] == "~en"), None)
            check("D10 single-selected en → menu ▸ 逻辑运算 pre-checks only tb.en; applying ~en adds the 1-bit derived row (2 derived rows)",
                  pre_en == [EN] and d2 is not None and d2["width"] == 1 and d2["paths"] == [EN] and d2["n"] > 0
                  and len(derived_info(page)) == 2,
                  (pre_en, d2))

            # =================================================================
            # E1. value search pagination on the counter demo (single page)
            # =================================================================
            print("\n--- E1. value search pagination: counter demo (1-page + empty) ---", flush=True)
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(100)
            set_cursor(page, 0)
            row_menu(page, Q)
            ctx_cmd(page, "row-search")
            page.wait_for_timeout(420)
            search_fill(page, "8'h00")
            st = search_state(page)
            check("E01 search 8'h00 in q → 共 2 处匹配, 2 results at 0 / 125000 ps, pager visible with 第 1 / 1 页",
                  st["count"] == "共 2 处匹配" and [r["tick"] for r in st["results"]] == [0, 125000]
                  and st["pager"]["exists"] and st["pager"]["hidden"] is False and st["pager"]["info"] == "第 1 / 1 页",
                  (st["count"], [(r["tick"], r["sidx"]) for r in st["results"]], st["pager"]))
            check("E02 single-page pager: 上一页/下一页 both disabled, 每页 20 处, _search.page=0, pageSize=20, total kept=2",
                  st["pager"]["prevDisabled"] is True and st["pager"]["nextDisabled"] is True and st["pager"]["size"] == "每页 20 处"
                  and st["search"]["page"] == 0 and st["search"]["pageSize"] == 20 and st["search"]["n"] == 2,
                  (st["pager"], st["search"]))
            search_fill(page, "8'h7F")
            st_empty = search_state(page)
            check("E03 no match 8'h7F: 没有找到匹配, no results, pager hidden, prev/next (match) disabled, marks cleared",
                  st_empty["count"] == "没有找到匹配" and not st_empty["results"] and st_empty["pager"]["hidden"] is True
                  and st_empty["marks"] is None and st_empty["search"] is not None and st_empty["search"]["n"] == 0,
                  (st_empty["count"], st_empty["pager"], st_empty["search"]))
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            closed_pager = page.evaluate("() => { const p = document.querySelector('#search-pager'); return p ? p.hidden : null; }")
            check("E04 Esc closes the search: modal hidden, marks null, pager hidden (#search-pager[hidden])",
                  page.evaluate("() => document.querySelector('#search-modal').hidden && window.__wavebridge.app.wave._searchMarks === null")
                  and closed_pager is True, closed_pager)

            # =================================================================
            # E2. value search pagination on xz_demo tb.clk (34 '1' matches → 2 pages)
            # =================================================================
            print("\n--- E2. value search pagination: xz_demo tb.clk (34 matches / 2 pages) ---", flush=True)
            xp = ctx.new_page()
            xp.on("console", lambda m: note_console(xz_console_errors, m))
            xp.on("pageerror", lambda e: xz_page_errors.append(str(e)))
            xp.goto(xz_url, wait_until="domcontentloaded")
            wait_ready(xp)
            xp.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
            xp.reload(wait_until="domcontentloaded")
            wait_ready(xp)
            xp.evaluate("() => window.__wavebridge.addSignalByPath('tb.clk')")
            wait_loaded(xp)
            clk_ok = xp.evaluate("() => { const r = window.__wavebridge.app.wave.rows[0]; return !!(r && r.sig.path === 'tb.clk' && r.series && r.series.length); }")
            check("E05 xz_demo: tb.clk added and its series loaded (1-bit clock)", clk_ok, clk_ok)

            row_menu(xp, "tb.clk")
            ctx_cmd(xp, "row-search")
            xp.wait_for_timeout(420)
            search_fill(xp, "1")
            s1 = search_state(xp)
            check("E06 search '1' in tb.clk → 共 34 处匹配 (ALL kept in the model), page 1 shows exactly 20 .search-result rows",
                  s1["count"] == "共 34 处匹配" and len(s1["results"]) == 20 and s1["search"]["n"] == 34
                  and s1["search"]["total"] == 34 and s1["search"]["pageSize"] == 20 and s1["search"]["page"] == 0,
                  (s1["count"], len(s1["results"]), s1["search"] and (s1["search"]["n"], s1["search"]["page"])))
            check("E07 page 1 result rows: data-index 0..19, ordinals 01..20 (global index), no .search-result-note / no 2000-row window",
                  [r["idx"] for r in s1["results"]] == list(range(20))
                  and [r["sidx"] for r in s1["results"]] == [str(i + 1).zfill(2) for i in range(20)]
                  and xp.locator(".search-result-note").count() == 0,
                  (s1["results"][0], s1["results"][-1]))
            check("E08 pager on page 1: 第 1 / 2 页, 上一页 disabled, 下一页 enabled, 每页 20 处; no current result before jumping",
                  s1["pager"]["hidden"] is False and s1["pager"]["info"] == "第 1 / 2 页"
                  and s1["pager"]["prevDisabled"] is True and s1["pager"]["nextDisabled"] is False
                  and s1["pager"]["size"] == "每页 20 处" and not s1["current"] and s1["search"]["index"] == -1,
                  s1["pager"])

            first20_ticks = s1["search"]["ticks"]
            cursor_before = s1["cursor"]
            xp.click("#search-page-next")
            xp.wait_for_timeout(420)
            s2 = search_state(xp)
            check("E09 下一页 flips to page 2: 14 results, data-index 20..33, first ordinal 21; 第 2 / 2 页, 上一页 enabled, 下一页 disabled",
                  [r["idx"] for r in s2["results"]] == list(range(20, 34)) and [r["sidx"] for r in s2["results"]][0] == "21"
                  and s2["pager"]["info"] == "第 2 / 2 页" and s2["pager"]["prevDisabled"] is False and s2["pager"]["nextDisabled"] is True
                  and s2["search"]["page"] == 1 and len(s2["results"]) == 14,
                  ([r["idx"] for r in s2["results"]][:3], s2["pager"]))
            check("E10 page flip does NOT move the cursor or pick a match (_search.index stays -1, cursor unchanged)",
                  s2["cursor"] == cursor_before and s2["search"]["index"] == -1 and not s2["current"],
                  (s2["cursor"], cursor_before, s2["search"]["index"]))
            xp.click("#search-page-prev")
            xp.wait_for_timeout(400)
            s3 = search_state(xp)
            check("E11 上一页 returns to page 1: 20 results with data-index 0..19, 第 1 / 2 页, 上一页 disabled again",
                  [r["idx"] for r in s3["results"]] == list(range(20)) and s3["pager"]["info"] == "第 1 / 2 页"
                  and s3["pager"]["prevDisabled"] is True and s3["search"]["page"] == 0,
                  (len(s3["results"]), s3["pager"]))
            check("E12 上一页 on page 1 is a no-op (still 20 results, page 0, no error)",
                  xp.evaluate("() => { const w = window.__wavebridge.app.wave; const before = w._search.page; const r = w._searchPage(-1); return { before, after: w._search.page, r }; }") == {"before": 0, "after": 0, "r": False},
                  xp.evaluate("() => ({ page: window.__wavebridge.app.wave._search.page, n: document.querySelectorAll('#search-results .search-result').length })"))

            # click the last result of page 1 → jumps; 下一处 then crosses to page 2
            xp.click("#search-results .search-result[data-index='19']")
            xp.wait_for_timeout(420)
            s4 = search_state(xp)
            check("E13 clicking the 20th result (data-index 19) jumps cursor A to matches[19].tick; index=19, page 1, .is-current index 19",
                  s4["cursor"] == first20_ticks[19] and s4["search"]["index"] == 19 and s4["search"]["page"] == 0
                  and s4["current"] == [19] and s4["marks"]["ticks"] == first20_ticks and s4["marks"]["index"] == 19,
                  (s4["cursor"], first20_ticks[19], s4["search"], s4["current"]))
            xp.click("#search-next")
            xp.wait_for_timeout(460)
            s5 = search_state(xp)
            check("E14 下一处 from index 19 crosses the page boundary: index=20, page 2, cursor A = matches[20].tick, .is-current=20 shown on page 2",
                  s5["search"]["index"] == 20 and s5["search"]["page"] == 1 and s5["cursor"] == s5["search"]["ticks"][20]
                  and s5["current"] == [20] and s5["pager"]["info"] == "第 2 / 2 页"
                  and any(r["idx"] == 20 and r["cur"] for r in s5["results"]),
                  (s5["search"]["index"], s5["search"]["page"], s5["current"], s5["pager"]["info"]))
            check("E15 count tracks the global ordinal across pages: 共 34 处匹配 · 当前 21 / 34",
                  s5["count"] == "共 34 处匹配 · 当前 21 / 34", s5["count"])
            xp.click("#search-next")
            xp.wait_for_timeout(420)
            s6 = search_state(xp)
            check("E16 下一处 again stays on page 2: index=21, cursor = matches[21].tick, current 22 / 34, .is-current=21",
                  s6["search"]["index"] == 21 and s6["search"]["page"] == 1 and s6["cursor"] == s6["search"]["ticks"][21]
                  and s6["current"] == [21] and "当前 22 / 34" in s6["count"],
                  (s6["search"]["index"], s6["current"], s6["count"]))
            xp.click("#search-prev")
            xp.wait_for_timeout(400)
            s7 = search_state(xp)
            xp.click("#search-prev")
            xp.wait_for_timeout(420)
            s8 = search_state(xp)
            check("E17 上一处 from index 20 → 19 automatically flips back to page 1; index=19, page 1, .is-current=19 visible",
                  s7["search"]["index"] == 20 and s7["search"]["page"] == 1
                  and s8["search"]["index"] == 19 and s8["search"]["page"] == 0 and s8["current"] == [19]
                  and s8["pager"]["info"] == "第 1 / 2 页" and s8["cursor"] == first20_ticks[19],
                  (s7["search"]["index"], s7["search"]["page"], s8["search"]["index"], s8["search"]["page"], s8["current"]))

            # a different query keeps pagination, a changed query resets page + index
            search_fill(xp, "0")
            s0 = search_state(xp)
            check("E18 search '0' in tb.clk → 共 35 处匹配, 20 results, page reset to 1 / 2, index=-1 (query change resets current)",
                  s0["count"] == "共 35 处匹配" and s0["search"]["n"] == 35 and s0["search"]["page"] == 0
                  and s0["search"]["index"] == -1 and len(s0["results"]) == 20 and s0["pager"]["info"] == "第 1 / 2 页"
                  and s0["current"] == [],
                  (s0["count"], s0["search"] and (s0["search"]["n"], s0["search"]["page"], s0["search"]["index"])))
            search_fill(xp, "1")
            s9 = search_state(xp)
            check("E19 back to '1' → 34 matches, page 1 / 2, 20 rows, no current (index -1)",
                  s9["count"] == "共 34 处匹配" and s9["search"]["page"] == 0 and s9["search"]["index"] == -1
                  and len(s9["results"]) == 20 and s9["current"] == [],
                  (s9["count"], s9["search"] and (s9["search"]["page"], s9["search"]["index"])))

            # screenshot 72: page 1 of the paginated search (20 results + pager)
            snap(xp, shots_dir, shot_files, "72-search-pages.png")

            # 上一处 from "no current" jumps to the LAST match → page 2
            xp.click("#search-prev")
            xp.wait_for_timeout(450)
            s10 = search_state(xp)
            check("E20 上一处 with no current match jumps to the last match (index 33): page 2, 第 2 / 2 页, cursor = matches[33].tick, .is-current=33",
                  s10["search"]["index"] == 33 and s10["search"]["page"] == 1 and s10["cursor"] == s10["search"]["ticks"][33]
                  and s10["current"] == [33] and s10["pager"]["info"] == "第 2 / 2 页" and "当前 34 / 34" in s10["count"],
                  (s10["search"]["index"], s10["search"]["page"], s10["current"], s10["count"]))
            xp.click("#search-next")
            xp.wait_for_timeout(420)
            s11 = search_state(xp)
            check("E21 下一处 from the last match wraps to index 0 and back to page 1 (第 1 / 2 页, .is-current=0)",
                  s11["search"]["index"] == 0 and s11["search"]["page"] == 0 and s11["current"] == [0]
                  and s11["cursor"] == s11["search"]["ticks"][0] and s11["pager"]["info"] == "第 1 / 2 页",
                  (s11["search"]["index"], s11["search"]["page"], s11["current"]))

            # empty match on xz → pager hidden
            search_fill(xp, "x")
            sx = search_state(xp)
            check("E22 empty match on tb.clk ('x') → 没有找到匹配, 0 results, #search-pager hidden, match prev/next disabled",
                  sx["count"] == "没有找到匹配" and not sx["results"] and sx["pager"]["hidden"] is True
                  and sx["pager"]["prevDisabled"] is True and sx["pager"]["nextDisabled"] is True
                  and sx["marks"] is None and sx["search"] is not None and sx["search"]["n"] == 0,
                  (sx["count"], sx["pager"], sx["search"] and sx["search"]["n"]))
            search_fill(xp, "zz")
            sz = search_state(xp)
            check("E23 invalid value 'zz' → parse error shown, count —, no results, pager hidden",
                  '无法解析数值 "zz"' in sz["err"] and not sz["errHidden"] and sz["count"] == "—"
                  and not sz["results"] and sz["pager"]["hidden"] is True,
                  (sz["err"], sz["count"], sz["pager"]))
            xp.keyboard.press("Escape")
            xp.wait_for_timeout(320)
            check("E24 Esc: modal hidden, marks cleared, pager hidden; reopening search starts on page 1 again",
                  xp.evaluate("() => document.querySelector('#search-modal').hidden && window.__wavebridge.app.wave._searchMarks === null")
                  and xp.evaluate("() => { const p = document.querySelector('#search-pager'); return p ? p.hidden : null; }") is True,
                  xp.evaluate("() => ({ hidden: document.querySelector('#search-pager').hidden })"))
            xp.evaluate("() => { const w = window.__wavebridge.app.wave; w.openSearchModal(w.rows[0].id); }")
            xp.wait_for_timeout(450)
            search_fill(xp, "1")
            sr = search_state(xp)
            check("E25 reopening search on tb.clk resets to page 1 / 2 with 20 results and prev disabled",
                  sr["pager"]["info"] == "第 1 / 2 页" and sr["pager"]["prevDisabled"] is True and len(sr["results"]) == 20
                  and sr["search"]["page"] == 0,
                  (sr["pager"], len(sr["results"])))
            xp.keyboard.press("Escape")
            xp.wait_for_timeout(300)

            # =================================================================
            # F. batch remove (last: removes q + q_next)
            # =================================================================
            print("\n--- F. batch remove ---", flush=True)
            page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
            page.wait_for_timeout(120)
            click_name(page, Q)
            click_name(page, QN, ctrl=True)
            row_menu(page, Q)
            mi = menu_of(page)
            hdr = menu_headers(page)
            check("F01 multi-selection remove label is 移除 2 个信号 (with 已选 2 行 header); other labels keep the single-row wording",
                  mi["remove-row"]["label"] == "移除 2 个信号" and any("已选 2 行" in h for h in hdr)
                  and mi["row-search"]["label"] == "搜索数值…" and mi["jump-src"]["label"] in ("跳转源码声明", "无源码位置"),
                  (mi["remove-row"]["label"], hdr))
            ctx_cmd(page, "remove-row", wait=520)
            paths_after = [r["path"] for r in rows_state(page)]
            rm_dom = page.evaluate("() => Array.from(document.querySelectorAll('#wave-labels .wave-row')).map(e => e.dataset.path)")
            check("F02 batch 移除 2 个信号 removes exactly q and q_next from the model and the DOM",
                  Q not in paths_after and QN not in paths_after and len(paths_after) == 4
                  and Q not in rm_dom and QN not in rm_dom and len(rm_dom) == 4,
                  (paths_after, rm_dom))
            check("F03 unselected rows are untouched by the batch remove: en + load_value remain, both derived rows remain",
                  EN in paths_after and LV in paths_after
                  and page.evaluate("() => window.__wavebridge.app.wave.rows.filter(r => r.expr).length") == 2,
                  paths_after)
            s = selection(page)
            check("F04 selection is cleared after removing the selection: selectedIds empty, selectedId null, no .is-selected / .is-multi-selected DOM classes",
                  s["ids"] == [] and s["primary"] is None
                  and sum(1 for r in s["rows"] if r["sel"] or r["multi"]) == 0,
                  (s["ids"], s["primary"]))

            # surviving derived rows now report missing inputs, not a crash
            derr = page.evaluate("() => window.__wavebridge.app.wave.rows.filter(r => r.expr).map(r => ({ text: r.expr.text, err: r.error || null }))")
            check("F05 after removing q: q & en degrades to the missing-input error state (输入信号已移除), while ~en (independent of q) stays error-free",
                  next((d for d in derr if d["text"] == "q & en"), {}).get("err") is not None
                  and "输入信号已移除" in next((d for d in derr if d["text"] == "q & en"), {}).get("err", "")
                  and next((d for d in derr if d["text"] == "~en"), {}).get("err") is None,
                  derr)

            page.wait_for_timeout(350)

            # =================================================================
            # G. console / page errors, screenshots
            # =================================================================
            print("\n--- G. errors / screenshots ---", flush=True)
            check("G01 main page: no pageerror", not [e for e in page_errors if e], page_errors[:3])
            check("G02 main page: no unexpected console errors (only known /api/arrays 404 recorded separately: %d)" % len(known_console),
                  not console_errors, console_errors[:3])
            check("G03 xz page: no pageerror", not [e for e in xz_page_errors if e], xz_page_errors[:3])
            check("G04 xz page: no unexpected console errors", not xz_console_errors, xz_console_errors[:3])

            if shots_dir:
                shot_info = []
                for f in shot_files:
                    pth = os.path.join(shots_dir, f)
                    shot_info.append((f, os.path.exists(pth), os.path.getsize(pth) if os.path.exists(pth) else 0))
                check("G05 screenshots 71-wave-multiselect.png + 72-search-pages.png written (non-trivial size)",
                      len(shot_files) == 2 and all(x[1] and x[2] > 20000 for x in shot_info), shot_info)
            else:
                check("G05 --shots not given: skipped the two optional screenshots", True)

        finally:
            browser.close()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": elapsed,
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "checks": results,
        "console_errors": console_errors,
        "known_pending_console": known_console,
        "page_errors": page_errors,
        "xz_console_errors": xz_console_errors,
        "xz_page_errors": xz_page_errors,
        "screenshots": shot_files,
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs)  report: %s" % (passed, total, elapsed, os.path.abspath(args.report)), flush=True)
    if passed != total:
        print("FAILED:", [r["name"] for r in results if not r["ok"]], flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(2)
