# -*- coding: utf-8 -*-
"""v0.7 wave-viewer E2E (task-15 / viewer8).

Covers the 4 wave-side requirements of v0.7 on the REAL backends:
  1. signal logic-expression derived waveforms (#logic-modal -> row.series recompute,
     width rules, unknown propagation, persistence, missing-input error/recovery);
  2. text legibility on the dark theme — WCAG contrast computed from computed styles
     (main text >= 7:1, secondary >= 4.5:1);
  3. the top-right GTKWave button / menu / help references are gone;
  4. value search per row (#search-modal): literal parsing, prev/next, jump + marks,
     offset handling, SIGNED two's complement, x/z search on the xz_demo run.
Plus core-interaction smoke after the changes (DnD add, time unit, cursor, wheel,
context submenu, analog toggle, layout overflow) and screenshots 42–45.

Usage:
    python tests/e2e_v07_wave.py [--url http://127.0.0.1:8765/]
                                 [--xz-url http://127.0.0.1:8767/]
                                 [--shots DIR] [--report FILE] [--headed]

Only this file is the v0.7 wave test; tests/e2e_viewer.py and web/_dev/e2e_full.py
are read-only references and are NOT touched here.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime

from playwright.sync_api import sync_playwright

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SHOTS = os.path.abspath(os.path.join(HERE, "..", "docs", "screenshots"))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v07_wave_report.json")

# v0.7 known transient: another teammate's array panel calls /api/arrays, which
# the currently-running (older) backend processes do not serve yet.  The 404 is
# logged by the browser as a console error; it is recorded separately, never
# hidden, and does not fail the wave checks.
KNOWN_PENDING_CONSOLE = ("/api/arrays",)

RECT_JS = """(s) => { const n = document.querySelector(s); if (!n) return null; const b = n.getBoundingClientRect();
  return { l: b.left, t: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom }; }"""


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def rect(page, sel):
    return page.evaluate(RECT_JS, sel)


def wait_ready(page, timeout=20000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def wait_loaded(page, timeout=9000):
    """Wait until every non-derived row has series and every derived row is settled."""
    page.wait_for_function(
        """() => { const w = window.__wavebridge && window.__wavebridge.app.wave;
          if (!w) return false;
          return w.rows.every(r => r.expr ? (r.series || r.error) : (r.series || r.error)); }""",
        timeout=timeout,
    )
    page.wait_for_timeout(250)


def dnd_to_wave(page, src_sel):
    """HTML5 DnD (DataTransfer + DragEvent) from a source token to the wave plot."""
    return page.evaluate(
        """(src) => {
          const s = document.querySelector(src);
          const d = document.querySelector('#wave-plot');
          if (!s || !d) return { error: 'missing ' + src };
          const dt = new DataTransfer();
          const fire = (el, type, extra = {}) => {
            const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra });
            el.dispatchEvent(e);
            return e.defaultPrevented;
          };
          fire(s, 'dragstart');
          const types = Array.from(dt.types);
          const payload = dt.getData('application/x-wavebridge-signal');
          const r = d.getBoundingClientRect();
          const px = r.left + r.width / 2, py = r.top + r.height / 2;
          let target = document.elementFromPoint(px, py) || d;
          fire(target, 'dragenter', { clientX: px, clientY: py });
          const over = fire(target, 'dragover', { clientX: px, clientY: py });
          fire(target, 'drop', { clientX: px, clientY: py });
          fire(s, 'dragend');
          return { types, payload, over };
        }""",
        src_sel,
    )


def set_cursor(page, tick):
    page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", tick)
    page.wait_for_timeout(120)


def row_paths(page):
    return page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")


def checked_paths(page):
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('#logic-signals .logic-sig-check')).filter(n => n.checked).map(n => n.dataset.path)"
    )


def logic_item(page, path):
    return page.evaluate(
        "(p) => { const n = document.querySelector(`#logic-signals .logic-sig[data-path=\"${p}\"]`); return n ? { text: n.textContent.replace(/\\s+/g, ' ').trim(), alias: n.querySelector('.logic-sig-alias') ? n.querySelector('.logic-sig-alias').textContent : null } : null; }",
        path,
    )


def add_logic(page, expr, paths):
    """Open the dialog via the API (the toolbar button is gone in v0.11), check exactly `paths`, type `expr`, apply."""
    page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
    page.wait_for_timeout(400)
    cur = checked_paths(page)
    for p in cur:
        if p not in paths:
            page.click('#logic-signals .logic-sig-check[data-path="%s"]' % p)
            page.wait_for_timeout(200)
    cur = checked_paths(page)
    for p in paths:
        if p not in cur:
            page.click('#logic-signals .logic-sig-check[data-path="%s"]' % p)
            page.wait_for_timeout(230)
    page.fill("#logic-expr", expr)
    page.wait_for_timeout(220)
    prev = (page.text_content("#logic-preview") or "").strip()
    disabled = page.is_disabled("#logic-apply")
    page.click("#logic-apply")
    page.wait_for_timeout(480)
    return prev, disabled


def derived_info(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => r.expr).map(r => ({
            id: r.id, text: r.expr.text, width: r.sig.width, name: r.sig.name,
            alias: r.expr.inputs.map(i => i.alias), paths: r.expr.inputs.map(i => i.path),
            n: r.series ? r.series.length : 0, err: r.error, loading: r.loading })); }"""
    )


def get_series(page, text):
    return page.evaluate(
        "(text) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.expr && r.expr.text === text); return r ? r.series : null; }",
        text,
    )


def val_at(series, tick):
    if not series:
        return None
    v = None
    for t, raw in series:
        if t <= tick:
            v = raw
        else:
            break
    return v


def series_at(page, expr, ticks):
    s = get_series(page, expr)
    return [val_at(s, t) for t in ticks]


def row_menu(page, path):
    page.click('#wave-labels .wave-row[data-path="%s"]' % path, button="right")
    page.wait_for_timeout(330)


def ctx_cmd(page, cmd):
    page.click('.context-menu .ctx-item[data-cmd="%s"]' % cmd)
    page.wait_for_timeout(300)


def search_fill(page, text, wait=430):
    page.fill("#search-value", text)
    page.wait_for_timeout(wait)


def search_state(page):
    return page.evaluate(
        """() => { const q = (s) => document.querySelector(s); const w = window.__wavebridge.app.wave;
          return { open: q('#search-modal') ? !q('#search-modal').hidden : false,
            title: q('#search-title') ? q('#search-title').textContent : '', sub: q('#search-sub') ? q('#search-sub').textContent : '',
            count: q('#search-count') ? q('#search-count').textContent : '', err: q('#search-error') ? q('#search-error').textContent : '',
            errHidden: q('#search-error') ? q('#search-error').hidden : true,
            value: q('#search-value') ? q('#search-value').value : '',
            results: Array.from(document.querySelectorAll('#search-results .search-result')).map(n => ({ idx: Number(n.dataset.index), tick: Number(n.dataset.tick), time: n.querySelector('.sr-time').textContent, val: n.querySelector('.sr-val').textContent, cur: n.classList.contains('is-current') })),
            prevDisabled: q('#search-prev') ? q('#search-prev').disabled : null,
            nextDisabled: q('#search-next') ? q('#search-next').disabled : null,
            cursor: w ? w.cursor : null, view: w ? { t0: w.view.t0, t1: w.view.t1 } : null,
            marks: w && w._searchMarks ? { ticks: w._searchMarks.ticks.slice(), index: w._searchMarks.index } : null }; }"""
    )


CONTRAST_JS = r"""
(sels) => {
  const parse = (c) => { const m = String(c).match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(',').map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const contrast = (a, b) => { const l1 = lum(a), l2 = lum(b); return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05); };
  const effBg = (el) => {
    const layers = []; let n = el;
    while (n && n.nodeType === 1) { const c = parse(getComputedStyle(n).backgroundColor); if (c && c.a > 0.001) layers.push(c); if (c && c.a >= 0.999) break; n = n.parentElement; }
    let base = { r: 10, g: 15, b: 21 };            // canvas backdrop (#0a0f15)
    for (let i = layers.length - 1; i >= 0; i--) { const l = layers[i]; base = { r: l.r * l.a + base.r * (1 - l.a), g: l.g * l.a + base.g * (1 - l.a), b: l.b * l.a + base.b * (1 - l.a) }; }
    return base;
  };
  const isVisible = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
    if (el.closest('[hidden]')) return false; const st = getComputedStyle(el); return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity) > 0.05; };
  const out = {};
  for (const sel of sels) {
    let el = null;
    for (const n of document.querySelectorAll(sel)) { if (isVisible(n)) { el = n; break; } }
    if (!el) { out[sel] = null; continue; }
    const st = getComputedStyle(el); const fg = parse(st.color); const bg = effBg(el);
    let ratio = 0; try { ratio = contrast(fg, bg); } catch (e) { ratio = 0; }
    out[sel] = { ratio: Math.round(ratio * 100) / 100, color: st.color, bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
      fontSize: st.fontSize, text: (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40) };
  }
  return out;
}
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--xz-url", default="http://127.0.0.1:8767/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots_dir = os.path.abspath(args.shots)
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
    contrast_table: dict = {}
    shot_files: list[str] = []

    def check(name: str, cond, detail: str = "") -> bool:
        ok = bool(cond)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:500]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:300]) if detail else ""), flush=True)
        return ok

    def note_console(bucket, text):
        if any(k in text for k in KNOWN_PENDING_CONSOLE):
            known_console.append(text)
        else:
            bucket.append(text)

    def contrast(page, sels):
        return page.evaluate(CONTRAST_JS, sels)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: note_console(console_errors, m.text + " @ " + str((m.location or {}).get("url", ""))) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        # =====================================================================
        # A. boot + GTKWave removal
        # =====================================================================
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)
        page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)

        check("A01 boot: app ready (aria-busy=false)", page.get_attribute("#app", "aria-busy") == "false")
        check("A02 GTKWave: #btn-gtkwave does not exist", page.locator("#btn-gtkwave").count() == 0)
        top_txt = page.text_content("#menubar") or ""
        check("A03 GTKWave: menubar text has no 'GTKWave' (v0.13: the old .topbar is gone; run meta + actions now live in #menubar)", "GTK" not in top_txt.upper() and page.locator(".topbar").count() == 0, top_txt.replace("\n", " ")[:120])
        body_txt = page.evaluate("() => document.body.innerText")
        check("A04 GTKWave: page has no visible 'GTKWave' text", "gtkwave" not in body_txt.lower())
        check("A05 GTKWave: menubar has no GTKWave item", "gtkwave" not in (page.text_content("#menubar") or "").lower())
        ver = (page.text_content("#app-version") or "").strip()
        check("A06 version chip is v0.12.0 / v0.13.0 / v0.14.0", ver in ("v0.12.0", "v0.13.0", "v0.14.0", "v0.14.1", "v0.14.2", "v0.14.3", "v0.14.4", "v0.14.5", "v0.14.6", "v0.14.7", "v0.14.8", "v0.15.0", "v0.16.0", "v0.17.0", "v0.17.1", "v0.18.0", "v0.18.1", "v0.19.0", "v0.19.1", "v0.20.0", "v0.21.0", "v0.22.0", "v0.23.0", "v0.24.0", "v0.25.0", "v0.26.0", "v0.27.0", "v0.28.0", "v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0"), ver)
        # v0.11: the toolbar 逻辑运算 button is gone; the entry lives in the row menu.
        logic_btn = page.evaluate(
            "() => { const b = document.querySelector('.wave-head #btn-logic'); return b ? { text: b.textContent.trim() } : null; }"
        )
        check("A07 toolbar: #btn-logic is gone (v0.11 moved 逻辑运算 to the row right-click menu)",
              logic_btn is None, logic_btn)

        # help modal: no GTKWave, mentions the new features
        page.click("#btn-help")
        page.wait_for_timeout(450)
        help_visible = page.evaluate("() => { const m = document.querySelector('#help-modal'); return m && !m.hidden && m.classList.contains('is-open'); }")
        help_txt = page.text_content("#help-modal") or ""
        check("A08 help modal opens and contains no GTKWave reference", help_visible and "gtkwave" not in help_txt.lower())
        check("A09 help modal documents 逻辑运算 + 搜索数值", "逻辑运算" in help_txt and "搜索数值" in help_txt)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        check("A10 help modal closes with Esc", page.evaluate("() => document.querySelector('#help-modal').hidden"))

        # =====================================================================
        # B. add signals + logic dialog UI
        # =====================================================================
        page.evaluate(
            "() => { for (const p of ['tb.dut.q', 'tb.u_small.q', 'tb.en', 'tb.dut.rst_n', 'tb.dut.load_value']) window.__wavebridge.addSignalByPath(p); }"
        )
        wait_loaded(page)
        n0 = len(row_paths(page))
        check("B01 add 5 real signals via addSignalByPath (no double-click dependency)", n0 == 5, row_paths(page))

        # v0.11: open the dialog via the API (toolbar button removed)
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(450)
        dlg = page.evaluate(
            """() => { const m = document.querySelector('#logic-modal'); return { open: m && !m.hidden && m.classList.contains('is-open'),
                role: m.getAttribute('role'), ariaModal: m.getAttribute('aria-modal'), title: document.querySelector('#logic-title').textContent.trim(),
                desc: document.querySelector('.logic-desc').textContent, sigs: Array.from(document.querySelectorAll('#logic-signals .logic-sig')).map(n => ({ path: n.dataset.path, text: n.textContent.replace(/\\s+/g, ' ').trim(), dot: !!n.querySelector('.logic-sig-dot'), width: n.querySelector('.logic-sig-width').textContent, checked: n.querySelector('input').checked })),
                aliases: document.querySelector('#logic-aliases').textContent, preview: document.querySelector('#logic-preview').textContent,
                applyDisabled: document.querySelector('#logic-apply').disabled, errorHidden: document.querySelector('#logic-error').hidden }; }"""
        )
        check("B02 logic dialog opens via openLogicDialog() (#logic-modal visible, role=dialog aria-modal=true)",
              dlg["open"] and dlg["role"] == "dialog" and dlg["ariaModal"] == "true" and dlg["title"] == "信号逻辑运算", dlg["title"])
        check("B03 dialog description lists the supported operators and literals",
              all(x in dlg["desc"] for x in ["&", "|", "^", "~", "!", "&&", "||", "==", "!=", ">=", "<=", "8'hFF", "1'b0", "0x1F"]))
        check("B04 input list = the 5 current wave rows (checkbox + colour dot + name(path) + width)",
              len(dlg["sigs"]) == 5 and all(s["dot"] and s["width"].endswith("bit") and "(" in s["text"] and ")" in s["text"] for s in dlg["sigs"]),
              [s["text"] for s in dlg["sigs"]])
        check("B05 no signal selected by default (no row selected) → hint + disabled apply",
              not any(s["checked"] for s in dlg["sigs"]) and "尚未勾选信号" in dlg["aliases"] and dlg["applyDisabled"] and "请先勾选至少一个输入信号" in dlg["desc"] + page.text_content("#logic-error"), dlg["aliases"])
        check("B06 logic dialog does NOT list derived rows (all rows are real inputs)", all(not s["path"].startswith("expr:") for s in dlg["sigs"]))

        # cancel button closes
        page.click("#logic-cancel")
        page.wait_for_timeout(300)
        check("B07 取消 closes the dialog", page.evaluate("() => document.querySelector('#logic-modal').hidden"))

        # row context menu → 逻辑运算 (v0.11 label) preselects the row
        row_menu(page, "tb.dut.q")
        cmds = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu > .ctx-item')).map(n => n.dataset.cmd)")
        logic_lbl = page.evaluate("() => { const n = document.querySelector('.context-menu > .ctx-item[data-cmd=\"row-logic\"]'); return n ? n.querySelector('.ctx-label').textContent : null; }")
        check("B08 row menu: 搜索数值… and 逻辑运算 present before 进制; row-logic label is exactly 逻辑运算",
              "row-search" in cmds and "row-logic" in cmds and cmds.index("row-search") < cmds.index("row-radix") and cmds.index("row-logic") < cmds.index("row-radix")
              and logic_lbl == "逻辑运算", (cmds[:8], logic_lbl))
        ctx_cmd(page, "row-logic")
        page.wait_for_timeout(350)
        pre = checked_paths(page)
        check("B09 row menu → dialog preselects that row (only tb.dut.q checked)", pre == ["tb.dut.q"], pre)
        it_q = logic_item(page, "tb.dut.q")
        check("B10 single selected signal uses its name as alias: 可用信号：q（tb.dut.q）",
              it_q and it_q["alias"] is None and "q（tb.dut.q）" in (page.text_content("#logic-aliases") or ""), page.text_content("#logic-aliases"))

        # duplicate names → disambiguated aliases dut_q / u_small_q
        page.click('#logic-signals .logic-sig-check[data-path="tb.u_small.q"]')
        page.wait_for_timeout(300)
        alias_txt = page.text_content("#logic-aliases") or ""
        it_du = logic_item(page, "tb.dut.q")
        it_us = logic_item(page, "tb.u_small.q")
        check("B11 duplicate signal name q → dedup aliases dut_q / u_small_q shown in 可用信号 + on the checkbox items",
              "dut_q（tb.dut.q）" in alias_txt and "u_small_q（tb.u_small.q）" in alias_txt and it_du["alias"] == "= dut_q" and it_us["alias"] == "= u_small_q",
              alias_txt + " | " + str(it_du) + " | " + str(it_us))
        page.click("#logic-cancel")
        page.wait_for_timeout(300)

        # v0.11: openLogicDialog() without a preset pre-checks the currently selected rows
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(400)
        check("B12 openLogicDialog() with no preset preselects the currently selected row", checked_paths(page) == ["tb.dut.q"], checked_paths(page))
        page.click('#logic-signals .logic-sig-check[data-path="tb.en"]')
        page.wait_for_timeout(260)
        ops = page.evaluate("() => Array.from(document.querySelectorAll('#logic-ops button[data-op]')).map(b => b.dataset.op)")
        want_ops = ["&", "|", "^", "~", "!", "&&", "||", "==", "!=", ">", "<", ">=", "<=", "(", ")", "0", "1"]
        check("B13 operator shortcut buttons: all 17 ( & | ^ ~ ! && || == != > < >= <= ( ) 0 1 ) with titles",
              all(o in ops for o in want_ops) and len(ops) == 17 and
              page.evaluate("() => ['&','|','^','~','!','&&','||','==','!=','>','<','>=','<=','(',')','0','1'].every(o => { const b = document.querySelector(`#logic-ops button[data-op=\"${o}\"]`); return b && b.title && b.title.length > 2; })"), ops)

        # insert at caret: "q" + click '&' → "q&"; then '(' ')' etc.
        page.fill("#logic-expr", "q")
        page.evaluate("() => { const i = document.querySelector('#logic-expr'); i.focus(); i.setSelectionRange(1, 1); }")
        page.click('#logic-ops button[data-op="&"]')
        page.wait_for_timeout(150)
        v1 = page.input_value("#logic-expr")
        page.fill("#logic-expr", "q & en")
        page.evaluate("() => { const i = document.querySelector('#logic-expr'); i.focus(); i.setSelectionRange(1, 1); }")
        page.click('#logic-ops button[data-op="("]')
        page.wait_for_timeout(150)
        v2 = page.input_value("#logic-expr")
        check("B14 operator buttons insert at the caret (q + & → 'q&'; q & en + ( at 1 → 'q( & en')", v1 == "q&" and v2 == "q( & en", (v1, v2))

        # validation: unknown signal
        page.fill("#logic-expr", "q & foo")
        page.wait_for_timeout(220)
        e1 = page.evaluate("() => ({ err: document.querySelector('#logic-error').textContent, hidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled, prev: document.querySelector('#logic-preview').textContent, ok: document.querySelector('#logic-preview').classList.contains('is-ok') })")
        check("B15 validation: unknown signal → 未知信号 \"foo\", red error visible, apply disabled",
              '未知信号 "foo"' in e1["err"] and not e1["hidden"] and e1["disabled"] and not e1["ok"], e1)

        page.fill("#logic-expr", "(q & en")
        page.wait_for_timeout(220)
        e2 = page.evaluate("() => ({ err: document.querySelector('#logic-error').textContent, hidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled })")
        check("B16 validation: missing right paren → 缺少右括号, apply disabled", "缺少右括号" in e2["err"] and not e2["hidden"] and e2["disabled"], e2)

        page.fill("#logic-expr", "q &&")
        page.wait_for_timeout(220)
        e3 = page.evaluate("() => ({ err: document.querySelector('#logic-error').textContent, hidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled })")
        check("B17 validation: incomplete expression → 表达式不完整, apply disabled", "表达式不完整" in e3["err"] and not e3["hidden"] and e3["disabled"], e3)

        page.fill("#logic-expr", "q @@ en")
        page.wait_for_timeout(220)
        e4 = page.evaluate("() => ({ err: document.querySelector('#logic-error').textContent, hidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled })")
        check("B18 validation: unknown character → 无法识别的字符, apply disabled", "无法识别的字符" in e4["err"] and not e4["hidden"] and e4["disabled"], e4)

        # valid: live preview + screenshot 42
        page.fill("#logic-expr", "(q == 8'h04) && en")
        page.wait_for_timeout(300)
        ok1 = page.evaluate("() => ({ errHidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled, prev: document.querySelector('#logic-preview').textContent, ok: document.querySelector('#logic-preview').classList.contains('is-ok'), aliases: document.querySelector('#logic-aliases').textContent })")
        check("B19 live preview: (q == 8'h04) && en → 结果位宽：1 bit, error hidden, apply enabled",
              ok1["errHidden"] and not ok1["disabled"] and ok1["ok"] and "结果位宽：1 bit" in ok1["prev"] and "游标处示例" in ok1["prev"], ok1["prev"])
        check("B20 alias strip lists both selected inputs with their paths",
              "q（tb.dut.q）" in ok1["aliases"] and "en（tb.en）" in ok1["aliases"], ok1["aliases"])

        page.mouse.move(5, 5)
        page.wait_for_timeout(200)
        page.screenshot(path=os.path.join(shots_dir, "42-logic-dialog.png"))
        shot_files.append("42-logic-dialog.png")

        # backdrop click closes
        page.mouse.click(8, 900)
        page.wait_for_timeout(380)
        check("B21 backdrop click closes the logic dialog", page.evaluate("() => document.querySelector('#logic-modal').hidden"))

        # reopen (via API — the toolbar button is gone in v0.11) and apply the same formula
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(400)
        curc = checked_paths(page)
        if "tb.en" not in curc:
            page.click('#logic-signals .logic-sig-check[data-path="tb.en"]')
            page.wait_for_timeout(250)
        if "tb.dut.q" not in checked_paths(page):
            page.click('#logic-signals .logic-sig-check[data-path="tb.dut.q"]')
            page.wait_for_timeout(250)
        page.fill("#logic-expr", "(q == 8'h04) && en")
        page.wait_for_timeout(250)
        page.click("#logic-apply")
        page.wait_for_timeout(500)

        info = derived_info(page)
        q_id = page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').id")
        en_id = page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.en').id")
        first = info[0] if info else None
        dom_row = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.expr); if (!r) return null;
                const e = document.querySelector('.wave-row[data-expr="1"]'); if (!e) return null;
                return { id: e.dataset.id, expr: e.dataset.expr, dataPath: e.dataset.path, badge: e.querySelector('.row-expr-badge') ? e.querySelector('.row-expr-badge').textContent : null,
                  badgeTitle: e.querySelector('.row-expr-badge') ? e.querySelector('.row-expr-badge').title : '', name: e.querySelector('.row-name').textContent,
                  title: e.title, val: e.querySelector('.row-val').textContent, scope: e.querySelector('.row-scope').textContent, width: e.querySelector('.row-width').textContent,
                  inSignalById: w.signalById.has(r.id), ids: w.ids().includes(r.id), rowById: !!w.rowById(r.id), count: document.querySelector('#dock-wave-badge').textContent,
                  rows: w.rows.length, exprRows: document.querySelectorAll('.wave-row[data-expr="1"]').length }; }"""
        )
        check("C01 apply: 添加波形 adds one derived row (rows +1, modal closed)",
              len(info) == 1 and dom_row and dom_row["rows"] == 6 and page.evaluate("() => document.querySelector('#logic-modal').hidden"), dom_row and dom_row["rows"])
        check("C02 derived row DOM: .wave-row[data-expr=1], .row-expr-badge=逻辑, data-id expr:N, not in signalById, in wave.ids()/rowById",
              dom_row and dom_row["expr"] == "1" and dom_row["badge"] == "逻辑" and dom_row["id"].startswith("expr:") and dom_row["inSignalById"] is False and dom_row["ids"] and dom_row["rowById"] and dom_row["exprRows"] == 1,
              dom_row and {k: dom_row[k] for k in ("id", "badge", "inSignalById", "ids", "rowById")})
        check("C03 derived row: name ƒ … (≤40 chars formula), full formula in title + badge title, scope expr · 派生, width 1b",
              dom_row and dom_row["name"].startswith("ƒ ") and "公式：(q == 8'h04) && en" in dom_row["title"] and "(q == 8'h04) && en" in dom_row["badgeTitle"] and dom_row["scope"] == "expr · 派生" and dom_row["width"] == "1b",
              dom_row and (dom_row["name"], dom_row["scope"], dom_row["width"]))
        check("C04 row.expr metadata: text / inputs aliases [q, en] → paths [tb.dut.q, tb.en] / width 1 / sig.direction derived",
              first and first["text"] == "(q == 8'h04) && en" and first["alias"] == ["q", "en"] and first["paths"] == ["tb.dut.q", "tb.en"] and first["width"] == 1 and page.evaluate("() => { const r = window.__wavebridge.app.wave.rows.find(r => r.expr); return r.sig.direction; }") == "derived",
              first)
        toast_txt = page.evaluate("() => Array.from(document.querySelectorAll('.toast-msg')).map(n => n.textContent).join(' | ')")
        check("C05 toast: 已添加派生波形：ƒ (q == 8'h04) && en  [1 bit]", "已添加派生波形" in toast_txt and "ƒ (q == 8'h04) && en" in toast_txt and "[1 bit]" in toast_txt, toast_txt[:140])

        ser = get_series(page, "(q == 8'h04) && en")
        ticks = [0, 55000, 60000, 65000, 95000, 110000]
        vals = [val_at(ser, t) for t in ticks]
        check("C06 derived series: starts at wave.start, fixed-width raw strings, non-empty",
              bool(ser) and ser[0][0] == 0 and all(len(v) == 1 and v in "01xz" for _, v in ser), ser)
        check("C07 evaluation at real ticks: 0→0, 55000→1, 60000→1, 65000→0, 95000→0, 110000→0 (q==4 only while en=1)",
              vals == ["0", "1", "1", "0", "0", "0"], vals)

        # cursor value column
        set_cursor(page, 60000)
        v60000 = page.evaluate("() => document.querySelector('.wave-row[data-expr=\"1\"] .row-val').textContent")
        set_cursor(page, 65000)
        v65000 = page.evaluate("() => document.querySelector('.wave-row[data-expr=\"1\"] .row-val').textContent")
        check("C08 row value column follows cursor A (60000 → 1, 65000 → 0)", v60000 == "1" and v65000 == "0", (v60000, v65000))

        # =====================================================================
        # C2. more operators: & | ^ ~ ! == != > < >= <=, widths, literal parsing
        # =====================================================================
        prev, dis = add_logic(page, "q & 8'h0F", ["tb.dut.q"])
        check("C09 width rule: q & 8'h0F → preview 结果位宽：8 bit (max width of sized operands), apply enabled", "结果位宽：8 bit" in prev and not dis, prev)
        info = derived_info(page)
        d_and = info[-1]
        check("C10 q & 8'h0F: width 8, values 0→00, 55000→04, 95000→08, 110000→0e (q=0xfe at 110000)",
              d_and["width"] == 8 and series_at(page, "q & 8'h0F", [0, 55000, 95000, 110000]) == ["00000000", "00000100", "00001000", "00001110"],
              series_at(page, "q & 8'h0F", [0, 55000, 95000, 110000]))
        set_cursor(page, 95000)
        hexval = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.expr && r.expr.text === \"q & 8'h0F\"); return document.querySelector(`.wave-row[data-id=\"${CSS.escape(r.id)}\"] .row-val`).textContent; }")
        check("C11 q & 8'h0F value pill at 95000 ps is 8'h08 (formatCursorValue hex, same as real signals)", hexval == "8'h08", hexval)

        prev, dis = add_logic(page, "~en", ["tb.en"])
        check("C12 ~en: preview 1 bit; bitwise NOT width unchanged, 0→1, 60000→0, 151000→1",
              "结果位宽：1 bit" in prev and series_at(page, "~en", [0, 60000, 151000]) == ["1", "0", "1"],
              (prev, series_at(page, "~en", [0, 60000, 151000])))

        prev, dis = add_logic(page, "q != 8'h00", ["tb.dut.q"])
        check("C13 q != 8'h00: 1 bit; 0→0, 55000→1, 125000→0 (q=0 only at 0 and 125000)",
              "结果位宽：1 bit" in prev and series_at(page, "q != 8'h00", [0, 55000, 110000, 125000]) == ["0", "1", "1", "0"],
              series_at(page, "q != 8'h00", [0, 55000, 110000, 125000]))

        prev, dis = add_logic(page, "!en", ["tb.en"])
        check("C14 !en: logical NOT → 1 bit, identical to ~en on a 1-bit signal", "结果位宽：1 bit" in prev and series_at(page, "!en", [0, 60000, 151000]) == ["1", "0", "1"])

        prev, dis = add_logic(page, "q | 8'hF0", ["tb.dut.q"])
        check("C15 q | 8'hF0: 8 bit; 0→f0, 55000→f4, 95000→f8 (OR sets the high nibble)",
              "结果位宽：8 bit" in prev and series_at(page, "q | 8'hF0", [0, 55000, 95000]) == ["11110000", "11110100", "11111000"],
              series_at(page, "q | 8'hF0", [0, 55000, 95000]))

        prev, dis = add_logic(page, "q > 8'h07", ["tb.dut.q"])
        check("C16 q > 8'h07: unsigned compare → 1 bit; 60000→0 (q=4), 95000→1 (q=8), 115000→1 (0xff), 125000→0",
              "结果位宽：1 bit" in prev and series_at(page, "q > 8'h07", [60000, 95000, 115000, 125000]) == ["0", "1", "1", "0"],
              series_at(page, "q > 8'h07", [60000, 95000, 115000, 125000]))

        prev, dis = add_logic(page, "(q & 8'h0F) == 8'h08", ["tb.dut.q"])
        check("C17 precedence + parens: (q & 8'h0F) == 8'h08 → 1 bit; 1 only at 95000 (q=8); 0 at 105000 (0xfe & 0x0f = 0x0e)",
              "结果位宽：1 bit" in prev and series_at(page, "(q & 8'h0F) == 8'h08", [95000, 105000]) == ["1", "0"],
              series_at(page, "(q & 8'h0F) == 8'h08", [95000, 105000]))

        info = derived_info(page)
        ids = [d["id"] for d in info]
        check("C18 8 derived rows are listed with stable expr:N ids and no error", len(info) == 8 and all(x.startswith("expr:") for x in ids) and len(set(ids)) == 8 and all(not d["err"] for d in info), ids)
        widths = {d["text"]: d["width"] for d in info}
        check("C19 result widths recorded on each row: compare/logic 1 bit, bitwise max operand width",
              widths.get("q & 8'h0F") == 8 and widths.get("q | 8'hF0") == 8 and widths.get("(q == 8'h04) && en") == 1 and widths.get("q > 8'h07") == 1, widths)
        name_long = page.evaluate("() => { const r = window.__wavebridge.app.wave.rows.find(r => r.expr && r.expr.text === \"(q & 8'h0F) == 8'h08\"); return { name: r.sig.name, len: r.sig.name.length }; }")
        check("C20 derived display name = 'ƒ ' + formula, bounded (≤ 42 chars incl. prefix)", name_long["name"] == "ƒ (q & 8'h0F) == 8'h08" and name_long["len"] <= 42, name_long)

        # =====================================================================
        # D. derived-row behaviours: hide, analog, menu, source jump, reorder, counts
        # =====================================================================
        first_id = info[0]["id"]
        set_cursor(page, 60000)
        page.mouse.move(5, 5)
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(shots_dir, "43-logic-result.png"))
        shot_files.append("43-logic-result.png")

        hid = page.evaluate(
            """(id) => { const w = window.__wavebridge.app.wave; w.toggleHidden(id); const e = document.querySelector(`.wave-row[data-id="${CSS.escape(id)}"]`); const a = e.classList.contains('is-hidden-row'); w.toggleHidden(id); const e2 = document.querySelector(`.wave-row[data-id="${CSS.escape(id)}"]`); return { a, b: e2.classList.contains('is-hidden-row'), series: w.rowById(id).series.length }; }""",
            first_id,
        )
        check("D01 derived row can be hidden/shown (is-hidden-row toggles; series untouched)", hid["a"] and not hid["b"] and hid["series"] > 0, hid)

        # hiding an input does not affect derived rows
        page.evaluate("(id) => window.__wavebridge.app.wave.toggleHidden(id)", en_id)
        page.wait_for_timeout(250)
        page.evaluate("(id) => window.__wavebridge.app.wave.toggleHidden(id)", en_id)
        page.wait_for_timeout(250)
        check("D02 hiding an input row does not change derived results (still computed from its series)", series_at(page, "~en", [0, 60000, 151000]) == ["1", "0", "1"])

        analog = page.evaluate(
            """([id8, id1]) => { const w = window.__wavebridge.app.wave; const ok8 = w.setRowAnalog(id8, true); const e = document.querySelector(`.wave-row[data-id="${CSS.escape(id8)}"]`); const h = e.getBoundingClientRect().height; const wasAnalog = !!w.rowById(id8).analog; const ok1 = w.setRowAnalog(id1, true); w.setRowAnalog(id8, false); return { ok8, ok1, analog: wasAnalog, h, cls: e.classList.contains('is-analog'), hAfterOff: w.rowHeight(w.rowById(id8)) }; }""",
            [[d for d in info if d["width"] == 8][0]["id"], first_id],
        )
        check("D03 derived multi-bit row supports analog rendering (72px is-analog; toggled back to 36px); 1-bit derived rejects analog",
              analog["ok8"] and analog["analog"] and analog["cls"] and abs(analog["h"] - 72) < 1.5 and analog["ok1"] is False and analog["hAfterOff"] == 36, analog)

        # derived row context menu: row-logic disabled, row-search enabled; click row → toast no source
        id8 = [d for d in info if d["width"] == 8][0]["id"]
        page.click('#wave-labels .wave-row[data-id="%s"]' % id8, button="right")
        page.wait_for_timeout(350)
        dm = page.evaluate(
            """() => { const g = (cmd) => { const n = document.querySelector(`.context-menu .ctx-item[data-cmd="${cmd}"]`); return n ? { disabled: n.disabled, hint: n.querySelector('.ctx-hint') ? n.querySelector('.ctx-hint').textContent : '', title: n.title } : null; }; return { logic: g('row-logic'), search: g('row-search'), jump: g('jump-src'), remove: g('remove-row'), analog: g('row-analog') }; }"""
        )
        check("D04 derived 8-bit row menu: 逻辑运算 disabled with hint, 搜索数值 enabled, 跳转源码 disabled (no src), analog enabled",
              dm["logic"] and dm["logic"]["disabled"] and "派生" in dm["logic"]["hint"] and dm["search"] and not dm["search"]["disabled"] and dm["jump"] and dm["jump"]["disabled"] and dm["analog"] and not dm["analog"]["disabled"], dm)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)

        # click the derived row label → info toast, no source file opened
        page.click('#wave-labels .wave-row[data-id="expr:1"] .row-name')
        page.wait_for_timeout(500)
        no_src = page.evaluate(
            """() => { const w = window.__wavebridge.app.source; const t = Array.from(document.querySelectorAll('.toast-msg')).map(n => n.textContent).join(' | '); return { toast: t, files: w ? w.openFiles.slice() : null, active: w ? w.activeFile : null, cursor: window.__wavebridge.app.wave.cursor }; }"""
        )
        check("D05 clicking a derived row → toast 派生信号没有源码位置, no source tab opened",
              "派生信号没有源码位置" in no_src["toast"] and no_src["files"] == [] and no_src["active"] is None, no_src)

        # reorder derived row
        order0 = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.id)")
        moved = page.evaluate(
            """(id) => { const w = window.__wavebridge.app.wave; const ok = w.swapRows(id, -1); const order = w.rows.map(r => r.id); w.swapRows(id, 1); return { ok, order, back: w.rows.map(r => r.id) }; }""",
            first_id,
        )
        check("D06 derived row participates in reorder (swapRows) and returns to its position", moved["ok"] and moved["order"].index(first_id) == order0.index(first_id) - 1 and moved["back"] == order0, moved["ok"])

        # row heights v0.13: 1-bit and multi-bit derived rows are both 36px
        heights = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => r.expr).map(r => [r.expr.text, w.rowHeight(r), Math.round(document.querySelector(`.wave-row[data-id="${CSS.escape(r.id)}"]`).getBoundingClientRect().height)]); }"""
        )
        check("D07 derived row heights (v0.13): 1-bit 36px, 8-bit 36px (DOM matches rowHeight)",
              all(h == 36 and dh == h for _, h, dh in heights for w in [next((d["width"] for d in info if d["text"] == _), 1)]), heights)

        # =====================================================================
        # E. persistence: reload keeps derived rows and recomputes them
        # =====================================================================
        page.wait_for_timeout(900)
        saved = page.evaluate(
            """() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); if (!k) return null; const v = JSON.parse(localStorage.getItem(k)); return { key: k, rows: v.rows, raw: localStorage.getItem(k) }; } catch (e) { return null; } }"""
        )
        saved_expr = [r for r in (saved["rows"] if saved else []) if r.get("expr")]
        check("E01 localStorage view state persists 8 derived rows with expr {text, inputs[{id,alias,path}], width} and NO series",
              saved and len(saved_expr) == 8 and all(("expr" in r) and ("series" not in r) and r["expr"]["text"] and len(r["expr"]["inputs"]) >= 1 and all(set(i.keys()) >= {"id", "alias", "path"} for i in r["expr"]["inputs"]) and "width" in r["expr"] for r in saved_expr)
              and "series" not in (saved["raw"] if saved else ""),
              saved and [(r["expr"]["text"], r["expr"]["width"]) for r in saved_expr][:3])
        first_saved = saved_expr[0] if saved_expr else {}
        check("E02 persisted derived row keeps id/colour/hidden/radix/analog/offset and formula",
              first_saved.get("id", "").startswith("expr:") and first_saved["expr"]["text"] in ("(q == 8'h04) && en", "q & 8'h0F") and "color" in first_saved and "hidden" in first_saved and "offset" in first_saved, first_saved.get("id"))

        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        wait_loaded(page)
        page.wait_for_timeout(500)
        info2 = derived_info(page)
        texts2 = [d["text"] for d in info2]
        all_paths = row_paths(page)
        check("E03 reload: all 5 input rows + 8 derived rows restored (13 rows), in original order",
              len(all_paths) == 13 and len(info2) == 8 and texts2 == [d["text"] for d in info] and all_paths[:5] == ["tb.dut.q", "tb.u_small.q", "tb.en", "tb.dut.rst_n", "tb.dut.load_value"],
              (len(all_paths), len(info2)))
        check("E04 reload: derived ids preserved (expr:1 … expr:8), each row has expr.inputs aliases/paths/width",
              [d["id"] for d in info2] == ids and all(d["alias"] and d["paths"] and d["width"] >= 1 for d in info2), [d["id"] for d in info2])
        check("E05 reload: recomputed values still correct — (q == 8'h04) && en at [0,55000,60000,65000] = 0,1,1,0",
              series_at(page, "(q == 8'h04) && en", [0, 55000, 60000, 65000]) == ["0", "1", "1", "0"],
              series_at(page, "(q == 8'h04) && en", [0, 55000, 60000, 65000]))
        check("E06 reload: q & 8'h0F at 95000 → 00001000 (8 bit), ~en at 60000 → 0, q > 8'h07 at 95000 → 1",
              series_at(page, "q & 8'h0F", [95000]) == ["00001000"] and series_at(page, "~en", [60000]) == ["0"] and series_at(page, "q > 8'h07", [95000]) == ["1"])
        check("E07 reload: DOM still shows 8 .row-expr-badge rows, row-val at cursor 0 = 0, #dock-wave-badge = 13 行",
              page.locator(".wave-row[data-expr='1']").count() == 8 and page.text_content("#dock-wave-badge").strip() == "13 行", page.text_content("#dock-wave-badge"))

        # =====================================================================
        # F. missing input → error state → re-add recovers
        # =====================================================================
        row_menu(page, "tb.en")
        ctx_cmd(page, "remove-row")
        page.wait_for_timeout(450)
        errs = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const rows = w.rows.filter(r => r.expr); const bad = rows.filter(r => r.error); return { n: rows.length, bad: bad.map(r => ({ text: r.expr.text, err: r.error, series: r.series, loading: r.loading })),
                domBad: document.querySelectorAll('.wave-row[data-expr="1"].has-error').length, val: (document.querySelector('.wave-row[data-expr="1"].has-error .row-val') || {}).textContent || null,
                okStill: rows.filter(r => !r.error).map(r => r.expr.text) }; }"""
        )
        dependent = ["(q == 8'h04) && en", "~en", "!en"]
        independent = ["q & 8'h0F", "q != 8'h00", "q | 8'hF0", "q > 8'h07", "(q & 8'h0F) == 8'h08"]
        check("F01 removing input tb.en → the 3 derived rows that use en get error '输入信号已移除…', series=null, loading=false",
              len(errs["bad"]) == 3 and sorted(b["text"] for b in errs["bad"]) == sorted(dependent) and all("输入信号已移除" in b["err"] and "tb.en" in b["err"] and b["series"] is None and b["loading"] is False for b in errs["bad"]),
              [b["text"] for b in errs["bad"]])
        check("F02 the 5 derived rows not using en keep working", sorted(errs["okStill"]) == sorted(independent), errs["okStill"])
        check("F03 error rows are grey/marked: .has-error on 3 rows, value column shows —", errs["domBad"] == 3 and errs["val"] == "—", (errs["domBad"], errs["val"]))

        page.wait_for_timeout(300)
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.en')")
        wait_loaded(page)
        page.wait_for_timeout(450)
        info3 = derived_info(page)
        check("F04 re-adding tb.en auto-recovers all derived rows (no error, series recomputed)",
              len(info3) == 8 and all(not d["err"] and d["n"] > 0 for d in info3) and series_at(page, "~en", [0, 60000, 151000]) == ["1", "0", "1"]
              and page.locator(".wave-row[data-expr='1'].has-error").count() == 0,
              [(d["text"], d["err"], d["n"]) for d in info3 if d["err"]])
        en_id = page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.en').id")

        # =====================================================================
        # G. value search
        # =====================================================================
        set_cursor(page, 60000)
        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(400)
        st = search_state(page)
        check("G01 row menu → 搜索数值… opens #search-modal titled 在 q 中搜索数值 with path/width/radix subtitle",
              st["open"] and st["title"] == "在 q 中搜索数值" and "tb.dut.q" in st["sub"] and "8 bit" in st["sub"] and "HEX" in st["sub"], (st["title"], st["sub"]))
        check("G02 prefill = current cursor value in the row radix: at 60000 ps q=8'h04 → '8'h04'; auto search finds the 1 match at 55000 ps",
              st["value"] == "8'h04" and st["count"] == "共 1 处匹配" and len(st["results"]) == 1 and st["results"][0]["tick"] == 55000 and "55000 ps" in st["results"][0]["time"] and st["results"][0]["val"] == "8'h04",
              (st["value"], st["count"], st["results"]))
        check("G03 result row shows ordinal, formatted time (current time unit) and value",
              st["results"][0]["idx"] == 0 and st["results"][0]["time"] == "55000 ps" and st["results"][0]["val"] == "8'h04", st["results"][0])

        page.keyboard.press("Escape")
        page.wait_for_timeout(350)
        check("G04 Esc closes the search modal and clears match marks", page.evaluate("() => document.querySelector('#search-modal').hidden && window.__wavebridge.app.wave._searchMarks === null"))

        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(350)
        search_fill(page, "8'h08")
        st = search_state(page)
        check("G05 search 8'h08 → 共 1 处匹配 at 95000 ps (value 8'h08)", st["count"] == "共 1 处匹配" and len(st["results"]) == 1 and st["results"][0]["tick"] == 95000 and st["results"][0]["val"] == "8'h08", (st["count"], st["results"]))
        page.click("#search-results .search-result[data-index='0']")
        page.wait_for_timeout(400)
        st = search_state(page)
        full_span = page.evaluate("() => window.__wavebridge.app.wave.wave.end - window.__wavebridge.app.wave.wave.start")
        check("G06 clicking the result jumps: cursor A = 95000, view centred on it (inside view, span < full), current row highlighted, count shows 当前 1 / 1",
              st["cursor"] == 95000 and st["view"]["t0"] <= 95000 <= st["view"]["t1"] and (st["view"]["t1"] - st["view"]["t0"]) < full_span and "当前 1 / 1" in st["count"] and any(r["cur"] for r in st["results"]),
              st["count"])
        check("G07 match marks recorded for the row: _searchMarks.ticks == [95000], index 0",
              st["marks"] and st["marks"]["ticks"] == [95000] and st["marks"]["index"] == 0, st["marks"])

        for literal in ["0x08", "8", "8'b00001000", "8'd8", "0b1000", "0o10", "'\\x08'"]:
            if literal == "'\\x08'":
                continue
            search_fill(page, literal)
            s2 = search_state(page)
            ok = s2["count"].startswith("共 1 处匹配") and len(s2["results"]) == 1 and s2["results"][0]["tick"] == 95000
            check("G08 literal %s → 1 match at 95000 ps" % literal, ok, (s2["count"], s2["results"][:1], s2["err"]))

        # invalid / out of range
        search_fill(page, "-1")
        s3 = search_state(page)
        check("G09 UNSIGNED 8-bit row + '-1' → error mentions 超出 8 bit 范围, count —, prev/next disabled, 0 results",
              "超出 8 bit 范围" in s3["err"] and not s3["errHidden"] and s3["count"] == "—" and s3["prevDisabled"] and s3["nextDisabled"] and not s3["results"], (s3["err"], s3["count"]))
        search_fill(page, "0x1FF")
        s3b = search_state(page)
        check("G10 0x1FF > 8 bit → 数值超出 8 bit 范围 error", "超出 8 bit 范围" in s3b["err"] and not s3b["errHidden"], s3b["err"])
        search_fill(page, "zz")
        s4 = search_state(page)
        check("G11 unparsable 'zz' → 无法解析数值 \"zz\" error, count —, no results",
              '无法解析数值 "zz"' in s4["err"] and not s4["errHidden"] and s4["count"] == "—" and not s4["results"], s4["err"])

        # no match
        search_fill(page, "8'h7F")
        s5 = search_state(page)
        check("G12 no match → 没有找到匹配 (is-empty), no results, prev/next disabled, marks cleared",
              s5["count"] == "没有找到匹配" and not s5["results"] and s5["prevDisabled"] and s5["nextDisabled"] and s5["marks"] is None and page.evaluate("() => document.querySelector('#search-count').classList.contains('is-empty')"),
              s5["count"])

        # multiple matches + prev/next wrap
        search_fill(page, "8'h00")
        s6 = search_state(page)
        check("G13 8'h00 → 共 2 处匹配 at 0 ps and 125000 ps; no current index before jumping",
              s6["count"] == "共 2 处匹配" and [r["tick"] for r in s6["results"]] == [0, 125000] and not any(r["cur"] for r in s6["results"]), s6["results"])
        page.click("#search-next")
        page.wait_for_timeout(350)
        s7 = search_state(page)
        c1 = s7["cursor"]
        page.click("#search-next")
        page.wait_for_timeout(350)
        s8 = search_state(page)
        c2 = s8["cursor"]
        page.click("#search-next")
        page.wait_for_timeout(350)
        s9 = search_state(page)
        c3 = s9["cursor"]
        page.click("#search-prev")
        page.wait_for_timeout(350)
        s10 = search_state(page)
        c4 = s10["cursor"]
        check("G14 下一处 / 上一处 cycle through matches: next → 0, next → 125000, next wraps → 0, prev → 125000",
              (c1, c2, c3, c4) == (0, 125000, 0, 125000), (c1, c2, c3, c4))
        check("G15 count tracks the current ordinal (1 / 2 ↔ 2 / 2) and marks.index follows",
              "当前 1 / 2" in s7["count"] and "当前 2 / 2" in s8["count"] and s8["marks"]["index"] == 1 and s10["marks"]["index"] == 1,
              (s7["count"], s8["count"]))

        page.click("#search-close")
        page.wait_for_timeout(350)
        check("G16 close button closes modal and clears marks", page.evaluate("() => document.querySelector('#search-modal').hidden && window.__wavebridge.app.wave._searchMarks === null"))

        # screenshot 44: search modal with result list + current match + match marks
        # (the marks sit on the canvas behind the dialog; for this capture only the
        #  backdrop is lightened so both the dialog and the marks are visible)
        page.click("#btn-fit")
        page.wait_for_timeout(250)
        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(380)
        search_fill(page, "8'h00")
        page.click("#search-results .search-result[data-index='1']")
        page.wait_for_timeout(500)
        # pan so the current match mark (125000 ps) sits to the right of the dialog
        page.evaluate("() => window.__wavebridge.app.wave.panByPixels(330)")
        page.wait_for_timeout(300)
        style44 = page.add_style_tag(content="#search-modal { background: rgba(2, 5, 9, 0.30) !important; backdrop-filter: none !important; }")
        page.mouse.move(5, 5)
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(shots_dir, "44-value-search.png"))
        shot_files.append("44-value-search.png")
        page.evaluate("(el) => el.remove()", style44)
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)
        page.click("#btn-fit")
        page.wait_for_timeout(250)

        # SIGNED: -1 matches 0xFF (t=115000)
        page.evaluate("(id) => window.__wavebridge.app.wave.setRowRadix(id, 'signed')", q_id)
        page.wait_for_timeout(250)
        set_cursor(page, 60000)
        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(350)
        st_s = search_state(page)
        check("G17 SIGNED radix: prefill at 60000 ps is '4' (q=4), subtitle shows 当前进制 SIGNED, auto-search finds the 1 match", st_s["value"] == "4" and "SIGNED" in st_s["sub"] and st_s["count"] == "共 1 处匹配", (st_s["value"], st_s["sub"]))
        search_fill(page, "-1")
        st_s2 = search_state(page)
        check("G18 SIGNED row: '-1' → matches the 0xFF segment at 115000 ps (two's complement); result value shown as -1",
              st_s2["count"] == "共 1 处匹配" and len(st_s2["results"]) == 1 and st_s2["results"][0]["tick"] == 115000 and st_s2["results"][0]["val"] == "-1", (st_s2["count"], st_s2["results"], st_s2["err"]))
        page.click("#search-results .search-result[data-index='0']")
        page.wait_for_timeout(400)
        st_s3 = search_state(page)
        check("G19 clicking the -1 match jumps cursor A to 115000 ps and marks [115000]",
              st_s3["cursor"] == 115000 and st_s3["marks"]["ticks"] == [115000] and st_s3["view"]["t0"] <= 115000 <= st_s3["view"]["t1"], (st_s3["cursor"], st_s3["marks"]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        page.evaluate("(id) => window.__wavebridge.app.wave.setRowRadix(id, 'hex')", q_id)
        page.wait_for_timeout(250)

        # offset: display tick = original tick + offset
        page.evaluate("(id) => window.__wavebridge.app.wave.setRowOffset(id, 5000, { silent: true })", q_id)
        page.wait_for_timeout(250)
        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(350)
        search_fill(page, "8'h08")
        s_off = search_state(page)
        check("G20 row offset +5000: search matches at DISPLAY tick 100000 ps (95000 + 5000)",
              s_off["count"] == "共 1 处匹配" and len(s_off["results"]) == 1 and s_off["results"][0]["tick"] == 100000 and "100000 ps" in s_off["results"][0]["time"], s_off["results"])
        page.click("#search-results .search-result[data-index='0']")
        page.wait_for_timeout(350)
        s_off2 = search_state(page)
        check("G21 offset jump sets cursor A = 100000 and view contains it", s_off2["cursor"] == 100000 and s_off2["view"]["t0"] <= 100000 <= s_off2["view"]["t1"] and s_off2["marks"]["ticks"] == [100000], (s_off2["cursor"], s_off2["marks"]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        page.evaluate("(id) => window.__wavebridge.app.wave.setRowOffset(id, 0, { silent: true })", q_id)
        page.wait_for_timeout(250)

        # open search on another row resets state
        row_menu(page, "tb.en")
        ctx_cmd(page, "row-search")
        page.wait_for_timeout(380)
        s_en = search_state(page)
        check("G22 opening search on another row (tb.en) resets title/prefill: 在 en 中搜索数值, prefill '1' (cursor 100000, en=1) → 1 match",
              s_en["title"] == "在 en 中搜索数值" and "tb.en" in s_en["sub"] and s_en["value"] == "1" and s_en["count"] == "共 1 处匹配" and s_en["results"][0]["tick"] == 20000,
              (s_en["title"], s_en["value"], s_en["count"], s_en["results"]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # =====================================================================
        # H. contrast (computed WCAG ratios on the real rendered UI)
        # =====================================================================
        # open the source panel by clicking a real row (v0.6 on-demand)
        page.click('#wave-labels .wave-row[data-path="tb.dut.rst_n"] .row-name')
        page.wait_for_timeout(1000)
        # open a row context menu for .ctx-item / .ctx-header / .ctx-hint
        page.click('#wave-labels .wave-row[data-path="tb.dut.q"]', button="right")
        page.wait_for_timeout(380)

        main_sels = [".row-name", ".row-val", ".panel-title", ".code-line .lc", ".ctx-item", ".ctx-header", ".ctx-hint",
                     ".row-scope", ".row-width", ".row-l2", ".panel-hint", ".tree-foot .hint-text", ".source-meta", ".bottombar",
                     ".sb-hint", ".sb-k", ".colh-sub", ".colh-val", ".code-line .ln", ".syn-comment",
                     ".cur-k", ".ts-k", ".bb-engine", ".bb-brand", ".source-tab"]
        c1 = contrast(page, main_sels)
        contrast_table.update({("main", k): v for k, v in c1.items()})

        main7 = [".row-name", ".row-val", ".panel-title", ".code-line .lc", ".ctx-item"]
        main45 = [".row-scope", ".row-width", ".row-l2", ".panel-hint", ".tree-foot .hint-text", ".source-meta", ".bottombar",
                  ".sb-hint", ".sb-k", ".colh-sub", ".colh-val", ".code-line .ln", ".syn-comment", ".cur-k", ".ts-k", ".bb-engine", ".bb-brand", ".source-tab"]
        bad7 = {k: (c1[k]["ratio"] if c1.get(k) else None) for k in main7 if not c1.get(k) or c1[k]["ratio"] < 7}
        # v0.11 提示精简（shell11）CSS-hides the long inline hints (.panel-hint /
        # .tree-foot .hint-text / .sb-hint → display:none; content moved to the
        # hover tip). A hidden element has no rendered colour to measure, so those
        # selectors are skipped while they are display:none / absent; every
        # visible secondary selector below must still pass ≥ 4.5:1.
        hidden_hints = page.evaluate(
            """() => ['.panel-hint', '.tree-foot .hint-text', '.sb-hint'].filter(s => { const e = document.querySelector(s); if (!e) return true;
                const st = getComputedStyle(e); return st.display === 'none' || st.visibility === 'hidden' || e.getBoundingClientRect().width < 2; })"""
        )
        main45 = [s for s in main45 if s not in hidden_hints]
        bad45 = {k: (c1[k]["ratio"] if c1.get(k) else None) for k in main45 if not c1.get(k) or c1[k]["ratio"] < 4.5}
        check("H01 primary text contrast ≥ 7:1: .row-name / .row-val / .panel-title / .code-line .lc / .ctx-item",
              not bad7, {k: (c1[k]["ratio"] if c1.get(k) else None) for k in main7})
        check("H02 secondary text contrast ≥ 4.5:1: row-scope/width/l2, source-meta, bottombar, status, syntax comment, tabs… (v0.11 hidden hints skipped: %s)" % (", ".join(hidden_hints) or "none"),
              not bad45, bad45 or {k: c1[k]["ratio"] for k in main45})

        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # v0.10: no top-bar Log button — open the bottom 日志 sheet (docked drawer)
        page.click("#dock-tab-log")
        page.wait_for_timeout(900)
        c1b = contrast(page, [".log-text", ".log-n", ".log-meta", ".chk", ".log-line.is-error .log-text", ".log-line.is-warn .log-text"])
        contrast_table.update({("log", k): v for k, v in c1b.items()})
        log45 = [".log-text", ".log-n", ".log-meta", ".chk"]
        bad_log = {k: (c1b[k]["ratio"] if c1b.get(k) else None) for k in log45 if not c1b.get(k) or c1b[k]["ratio"] < 4.5}
        check("H02b 日志 sheet text contrast ≥ 4.5:1 (.log-text / .log-n / .log-meta / .chk)", not bad_log, bad_log or {k: (c1b[k]["ratio"] if c1b.get(k) else None) for k in c1b})
        page.click("#dock-tab-wave")
        page.wait_for_timeout(600)

        # help modal
        page.click("#btn-help")
        page.wait_for_timeout(500)
        c2 = contrast(page, [".help-list li", ".help-note", ".help-col h4", ".modal-title"])
        contrast_table.update({("help", k): v for k, v in c2.items()})
        bad_help = {k: (c2[k]["ratio"] if c2.get(k) else None) for k in [".help-list li", ".modal-title"] if not c2.get(k) or c2[k]["ratio"] < 7}
        bad_help2 = {k: (c2[k]["ratio"] if c2.get(k) else None) for k in [".help-note", ".help-col h4"] if not c2.get(k) or c2[k]["ratio"] < 4.5}
        check("H03 help modal text: list items / title ≥ 7:1, note / section headings ≥ 4.5:1", not bad_help and not bad_help2, (bad_help, bad_help2) if (bad_help or bad_help2) else {k: (c2[k]["ratio"] if c2.get(k) else None) for k in c2})
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # logic modal + search modal contrast (v0.11: open via API, no toolbar button)
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(500)
        c3 = contrast(page, [".logic-desc", ".logic-sec-title", ".logic-sig-name", ".logic-sig-path", ".logic-sig-width", ".logic-alias-name", ".logic-alias-path", ".logic-label", ".logic-input", ".logic-op", ".logic-preview", ".logic-hint"])
        contrast_table.update({("logic", k): v for k, v in c3.items()})
        l7 = [".logic-desc", ".logic-sec-title", ".logic-sig-name", ".logic-alias-name", ".logic-label", ".logic-input", ".logic-op"]
        l45 = [".logic-sig-path", ".logic-sig-width", ".logic-alias-path", ".logic-preview", ".logic-hint"]
        bad_l = {k: (c3[k]["ratio"] if c3.get(k) else None) for k in l7 if not c3.get(k) or c3[k]["ratio"] < 7}
        bad_l2 = {k: (c3[k]["ratio"] if c3.get(k) else None) for k in l45 if not c3.get(k) or c3[k]["ratio"] < 4.5}
        check("H04 logic dialog: labels/desc/signal names/input/ops ≥ 7:1, path/width/preview/hint ≥ 4.5:1", not bad_l and not bad_l2, (bad_l, bad_l2) if (bad_l or bad_l2) else {k: (c3[k]["ratio"] if c3.get(k) else None) for k in c3})
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # contrast screenshot: full range, source open, derived rows visible, log closed, no menus/tooltips
        page.click("#btn-fit")
        page.wait_for_timeout(300)
        set_cursor(page, 60000)
        page.mouse.move(5, 5)
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(shots_dir, "45-contrast.png"))
        shot_files.append("45-contrast.png")

        # =====================================================================
        # I. layout / overflow after the font + colour changes
        # =====================================================================
        ov = page.evaluate(
            """() => { const rows = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
                const nameOver = rows.filter(r => { const n = r.querySelector('.row-name'); return n && n.scrollWidth > n.clientWidth + 1; }).map(r => r.dataset.path);
                const valOver = rows.filter(r => { const n = r.querySelector('.row-val'); return n && n.scrollWidth > n.clientWidth + 1; }).map(r => r.dataset.path);
                const mb = document.querySelector('#menubar'), bot = document.querySelector('.bottombar');
                const mr = document.querySelector('.menubar-right');
                return { docSW: document.documentElement.scrollWidth, vw: innerWidth, mbOver: mb ? mb.scrollWidth - mb.clientWidth : null, botOver: bot ? bot.scrollWidth - bot.clientWidth : null,
                  mrRight: mr ? mr.getBoundingClientRect().right : null,
                  nameOver, valOver, rowCount: rows.length, waveBottom: document.querySelector('#wave-panel').getBoundingClientRect().bottom, vh: innerHeight }; }"""
        )
        check("I01 no horizontal overflow: document / menubar (with the merged run meta + actions) / bottombar fit 1600px after font bumps", ov["docSW"] <= ov["vw"] and ov["mbOver"] <= 1 and ov["botOver"] <= 1 and ov["mrRight"] <= 1600, (ov["docSW"], ov["mbOver"], ov["botOver"], ov["mrRight"]))
        check("I02 .row-name / .row-val do not overflow their boxes (13 rows incl. 8 derived)", not ov["nameOver"] and not ov["valOver"], (ov["nameOver"], ov["valOver"]))
        check("I03 wave panel fits inside the 960px viewport", ov["waveBottom"] <= ov["vh"] + 1, (ov["waveBottom"], ov["vh"]))

        # =====================================================================
        # J. core interaction smoke after the changes
        # =====================================================================
        # time unit select → ns
        set_cursor(page, 60000)
        page.select_option("#time-unit-select", "ns")
        page.wait_for_timeout(350)
        tu = page.evaluate("() => ({ sb: document.querySelector('#sb-cursor').textContent, view: document.querySelector('#sb-view').textContent, unit: window.__wavebridge.app.wave.timeUnit, sel: document.querySelector('#time-unit-select').value })")
        check("J01 time unit: select ns → cursor readout 60 ns, view in ns, wave.timeUnit=ns", tu["sb"] == "60 ns" and " ns" in tu["view"] and tu["unit"] == "ns" and tu["sel"] == "ns", tu)
        page.select_option("#time-unit-select", "auto")
        page.wait_for_timeout(300)

        # canvas click sets cursor A
        plot = rect(page, "#wave-plot")
        px = plot["l"] + plot["w"] * 0.5
        py = plot["t"] + 14
        page.mouse.click(px, py)
        page.wait_for_timeout(350)
        click_cur = page.evaluate("() => ({ c: window.__wavebridge.app.wave.cursor, data: document.querySelector('#wave-panel').dataset.cursor, view: window.__wavebridge.app.wave.view })")
        check("J02 left click on the ruler/canvas sets cursor A (data-cursor matches wave.cursor, inside view)",
              str(click_cur["c"]) == click_cur["data"] and click_cur["view"]["t0"] <= click_cur["c"] <= click_cur["view"]["t1"] and click_cur["c"] != 60000, click_cur)
        set_cursor(page, 60000)

        # Ctrl+wheel zoom / Shift+wheel pan
        before = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { span: w.view.t1 - w.view.t0, t0: w.view.t0 }; }")
        page.evaluate(
            """() => { const b = document.querySelector('#wave-body'); const r = b.getBoundingClientRect();
                b.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -160, ctrlKey: true, clientX: r.left + r.width * 0.6, clientY: r.top + 120 })); }"""
        )
        page.wait_for_timeout(350)
        z = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { span: w.view.t1 - w.view.t0, t0: w.view.t0 }; }")
        check("J03 Ctrl+wheel zooms in (view span shrinks)", z["span"] < before["span"] * 0.95, (before, z))
        page.evaluate(
            """() => { const b = document.querySelector('#wave-body'); const r = b.getBoundingClientRect();
                b.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: 90, shiftKey: true, clientX: r.left + r.width * 0.6, clientY: r.top + 120 })); }"""
        )
        page.wait_for_timeout(350)
        p2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { span: w.view.t1 - w.view.t0, t0: w.view.t0 }; }")
        check("J04 Shift+wheel pans horizontally (t0 moves, span preserved)", abs(p2["t0"] - z["t0"]) > 1 and abs(p2["span"] - z["span"]) < 0.01, (z, p2))
        page.click("#btn-fit")
        page.wait_for_timeout(350)
        check("J05 Fit button restores the full view", page.evaluate("() => { const w = window.__wavebridge.app.wave; return Math.abs(w.view.t0 - w.wave.start) < 0.01 && Math.abs(w.view.t1 - w.wave.end) < 0.01; }"))

        # context submenu on a real row
        row_menu(page, "tb.dut.q")
        page.hover('.context-menu .ctx-item[data-cmd="row-radix"]')
        page.wait_for_timeout(400)
        sub = page.evaluate(
            """() => { const s = document.querySelector('.ctx-submenu'); if (!s) return null; return { items: Array.from(s.querySelectorAll('.ctx-item')).map(n => n.dataset.cmd), checked: Array.from(s.querySelectorAll('.ctx-item[aria-checked="true"]')).map(n => n.dataset.cmd) }; }"""
        )
        check("J06 row context menu → 进制 submenu opens on hover with HEX/BIN/ASCII and HEX checked",
              bool(sub) and all(c in sub["items"] for c in ["row-radix-hex", "row-radix-bin", "row-radix-ascii"]) and "row-radix-hex" in sub["checked"], sub)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)

        # analog toggle via menu on tb.dut.q
        row_menu(page, "tb.dut.q")
        ctx_cmd(page, "row-analog")
        page.wait_for_timeout(400)
        an1 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); const e = document.querySelector('.wave-row[data-path=\"tb.dut.q\"]'); return { analog: r.analog, h: w.rowHeight(r), cls: e.classList.contains('is-analog'), domH: Math.round(e.getBoundingClientRect().height) }; }")
        page.click('#wave-labels .wave-row[data-path="tb.dut.q"]', button="right")
        page.wait_for_timeout(300)
        ctx_cmd(page, "row-analog")
        page.wait_for_timeout(400)
        an2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); return { analog: r.analog, h: w.rowHeight(r) }; }")
        check("J07 analog toggle via row menu: tb.dut.q → is-analog 72px → back to digital 36px", an1["analog"] and an1["cls"] and an1["h"] == 72 and an1["domH"] == 72 and not an2["analog"] and an2["h"] == 36, (an1, an2))

        # source token drag & drop add (DragEvent sequence; not double-click)
        before_add = len(row_paths(page))
        src_open = page.evaluate("() => window.__wavebridge.app.source.activeFile")
        tok_sel = '#code-view .tok[data-text="q_next"]'
        has_tok = page.locator(tok_sel).count() > 0
        if not has_tok:
            page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
            page.wait_for_timeout(900)
        dnd = dnd_to_wave(page, tok_sel)
        page.wait_for_timeout(1100)
        wait_loaded(page)
        after_paths = row_paths(page)
        check("J08 drag & drop from source token q_next adds a waveform row (HTML5 DragEvent; no double-click dependency)",
              "error" not in dnd and len(after_paths) == before_add + 1 and any("q_next" in p for p in after_paths),
              (before_add, len(after_paths), after_paths[-1:] if after_paths else None, dnd.get("error")))

        # after adding q_next, derived rows still correct (new input doesn't disturb them)
        check("J09 derived rows unaffected by adding an unrelated signal", series_at(page, "(q == 8'h04) && en", [0, 60000, 65000]) == ["0", "1", "0"])

        # =====================================================================
        # K. xz_demo: unknown propagation + x/z search
        # =====================================================================
        xp = ctx.new_page()
        xp.on("console", lambda m: note_console(xz_console_errors, m.text + " @ " + str((m.location or {}).get("url", ""))) if m.type == "error" else None)
        xp.on("pageerror", lambda e: xz_page_errors.append(str(e)))
        xp.goto(xz_url, wait_until="domcontentloaded")
        wait_ready(xp)
        xp.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        xp.reload(wait_until="domcontentloaded")
        wait_ready(xp)
        xp.evaluate("() => { for (const p of ['tb.data_x', 'tb.tri_bus', 'tb.unknown_bit']) window.__wavebridge.addSignalByPath(p); }")
        wait_loaded(xp)
        xz_series = xp.evaluate("() => { const w = window.__wavebridge.app.wave; const o = {}; for (const r of w.rows) o[r.sig.path] = r.series; return o; }")
        check("K01 xz_demo loaded: tb.data_x (with x) / tb.tri_bus (with z) series present",
              xz_series.get("tb.data_x") and xz_series.get("tb.tri_bus") and "x" in "".join(r for _, r in xz_series["tb.data_x"]) and "z" in "".join(r for _, r in xz_series["tb.tri_bus"]))

        prev, dis = add_logic(xp, "~data_x", ["tb.data_x"])
        check("K02 ~data_x: width 8; unknown segments → xxxxxxxx at 0 and 52000; 12000 → 10100101 (NOT 01011010); 92000 → 00111100",
              "结果位宽：8 bit" in prev and series_at(xp, "~data_x", [0, 12000, 52000, 92000]) == ["xxxxxxxx", "10100101", "xxxxxxxx", "00111100"],
              (prev, series_at(xp, "~data_x", [0, 12000, 52000, 92000])))

        prev, dis = add_logic(xp, "data_x & 8'h0F", ["tb.data_x"])
        check("K03 data_x & 8'h0F: whole byte x → xxxxxxxx at 0; at 12000 → 00001010; at 92000 → 00000011",
              "结果位宽：8 bit" in prev and series_at(xp, "data_x & 8'h0F", [0, 12000, 92000]) == ["xxxxxxxx", "00001010", "00000011"],
              series_at(xp, "data_x & 8'h0F", [0, 12000, 92000]))

        prev, dis = add_logic(xp, "data_x == 8'h5A", ["tb.data_x"])
        check("K04 comparison with unknown: data_x == 8'h5A → x at 0 (x), 1 at 12000, x at 52000, 0 at 92000",
              "结果位宽：1 bit" in prev and series_at(xp, "data_x == 8'h5A", [0, 12000, 52000, 92000]) == ["x", "1", "x", "0"],
              series_at(xp, "data_x == 8'h5A", [0, 12000, 52000, 92000]))

        xp.evaluate("() => window.__wavebridge.app.wave.setCursor(12000, 'a')")
        xp.wait_for_timeout(300)
        xvals = xp.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const out = {}; for (const r of w.rows.filter(r => r.expr)) { const e = document.querySelector(`.wave-row[data-id="${CSS.escape(r.id)}"] .row-val`); out[r.expr.text] = { text: e.textContent, cls: e.className }; } return out; }"""
        )
        check("K05 xz cursor 12000: ~data_x value pill = 8'ha5, data_x == 8'h5A = 1",
              xvals.get("~data_x", {}).get("text") == "8'ha5" and xvals.get("data_x == 8'h5A", {}).get("text") == "1", xvals)
        xp.evaluate("() => window.__wavebridge.app.wave.setCursor(0, 'a')")
        xp.wait_for_timeout(300)
        x0 = xp.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const out = {}; for (const r of w.rows.filter(r => r.expr)) { const e = document.querySelector(`.wave-row[data-id="${CSS.escape(r.id)}"] .row-val`); out[r.expr.text] = { text: e.textContent, cls: e.className }; } return out; }"""
        )
        check("K06 xz cursor 0: values show x (8'hxx / 'x') with .is-unknown red styling",
              x0.get("~data_x", {}).get("text") == "8'hxx" and "is-unknown" in x0.get("~data_x", {}).get("cls", "") and x0.get("data_x == 8'h5A", {}).get("text") == "x" and "is-unknown" in x0.get("data_x == 8'h5A", {}).get("cls", ""), x0)

        # x/z value search
        xp.click('#wave-labels .wave-row[data-path="tb.data_x"]', button="right")
        xp.wait_for_timeout(330)
        xp.click('.context-menu .ctx-item[data-cmd="row-search"]')
        xp.wait_for_timeout(380)
        search_fill(xp, "x")
        xs = search_state(xp)
        check("K07 search 'x' in tb.data_x → 共 2 处匹配 at 0 ps and 52000 ps (segments containing x)",
              xs["count"] == "共 2 处匹配" and [r["tick"] for r in xs["results"]] == [0, 52000], (xs["count"], xs["results"], xs["err"]))
        xp.click("#search-next")
        xp.wait_for_timeout(300)
        xa = search_state(xp)
        xp.click("#search-next")
        xp.wait_for_timeout(300)
        xb = search_state(xp)
        check("K08 x-search prev/next: next → cursor 0 (mark index 0), next → cursor 52000 (view centred)",
              xa["cursor"] == 0 and xa["marks"]["index"] == 0 and xb["cursor"] == 52000 and xb["marks"]["index"] == 1 and xb["view"]["t0"] <= 52000 <= xb["view"]["t1"],
              (xa["cursor"], xa["marks"], xb["cursor"], xb["marks"], xb["view"]))
        search_fill(xp, "8'hxx")
        xx = search_state(xp)
        check("K09 search 8'hxx → masked unknown pattern matches both all-x segments (2 matches)",
              xx["count"].startswith("共 2 处匹配") and [r["tick"] for r in xx["results"]] == [0, 52000], (xx["count"], xx["results"], xx["err"]))
        xp.keyboard.press("Escape")
        xp.wait_for_timeout(300)

        xp.click('#wave-labels .wave-row[data-path="tb.tri_bus"]', button="right")
        xp.wait_for_timeout(330)
        xp.click('.context-menu .ctx-item[data-cmd="row-search"]')
        xp.wait_for_timeout(380)
        search_fill(xp, "z")
        zs = search_state(xp)
        check("K10 search 'z' in tb.tri_bus → 共 4 处匹配 at 0 / 42000 / 72000 / 320000 ps",
              zs["count"] == "共 4 处匹配" and [r["tick"] for r in zs["results"]] == [0, 42000, 72000, 320000], (zs["count"], zs["results"], zs["err"]))
        xp.click("#search-prev")
        xp.wait_for_timeout(320)
        zp = search_state(xp)
        check("K11 上一处 from no selection jumps to the last match (320000 ps), marks index 3, cursor A = 320000",
              zp["cursor"] == 320000 and zp["marks"]["index"] == 3 and "4 / 4" in zp["count"], (zp["cursor"], zp["marks"], zp["count"]))
        xp.keyboard.press("Escape")
        xp.wait_for_timeout(300)

        xz_expect_err = [e for e in xz_page_errors if e]
        check("K12 xz page: no page errors; derived/search use no eval/new Function", not xz_expect_err, xz_expect_err)
        xp.close()

        # =====================================================================
        # L. console / page errors (filtered only for the known /api/arrays 404)
        # =====================================================================
        pe = [e for e in page_errors if e]
        ce = [e for e in console_errors if e]
        check("L01 main page: no pageerror", not pe, pe[:2])
        check("L02 main page: no unexpected console errors (known pending /api/arrays 404 recorded separately: %d)" % len(known_console), not ce, ce[:3])
        check("L03 xz page: no unexpected console errors", not xz_console_errors, xz_console_errors[:3])

        # screenshots exist and are 1600x960 viewport captures
        shot_info = []
        for f in shot_files:
            p = os.path.join(shots_dir, f)
            exists = os.path.exists(p) and os.path.getsize(p) > 20000
            shot_info.append((f, exists, os.path.getsize(p) if os.path.exists(p) else 0))
        check("L04 screenshots 42–45 written to docs/screenshots (non-trivial size)", len(shot_files) == 4 and all(x[1] for x in shot_info), shot_info)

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
        "contrast": [{"where": k[0], "selector": k[1], **v} for k, v in contrast_table.items() if v],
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
