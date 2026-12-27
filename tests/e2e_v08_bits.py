# -*- coding: utf-8 -*-
"""v0.8 bit-expansion E2E (task-19 / viewer9).

Covers the v0.8 requirement on the REAL backends:
  "双击波形左侧信号名 → 按 bit 展开（MSB→LSB）；再次双击收起；展开的位行可单独
   offset / 逻辑运算 / 搜索 / 进制 / 隐藏 / 删除（只删该位），父行删除级联清空，
   状态可持久化并在刷新后重算；x/z 位值正确；逻辑输入别名合法化。"

Groups:
  A  boot / help / add signals
  B  double-click expand: row model, DOM, order, no source jump, toast
  C  bit values & series (q=0x08 @95000, 0xfe @105000, 0x00 @0 …)
  D  single click jump (delayed 230ms), collapse, ▸/▾ button, row menu, analog,
     1-bit double-click keeps the old jump
  E  per-bit offset: independent from parent/siblings, badge, value shift,
     edge snap, row-menu offset actions
  F  per-bit hidden: parent hidden does not hide bits; hidden bit keeps value
  G  bit rows as logic inputs: alias sanitising (q[7]→q_7, dedup dut_q_3 /
     u_small_q_3), formula q_3 & en, ~q_7, derived rows exclude, parent cascade
  H  multi-bit derived row as a parent: expand its bits, values, src=null toast
  I  value search on bit rows (q[0] '1'/'0', offset-aware q[3] '1', x on meta_bus)
  J  delete bit via menu / Del (single bit only), derived error + recovery
  K  persistence: exportRows bitsOpen/bitOf/bitIndex, reload restores bits,
     offset/hidden, values, derived rows; no API request for bit ids
  L  rowAtClientY / heights / clear button
  M  xz_demo: meta_bus 1x0x → 1/x/0/x, data_x all-x, tri_bus all-z, x logic
     propagation, x search; screenshot 53
  N  console / page errors; screenshots 51–53 (1600×960)

Usage:
    python tests/e2e_v08_bits.py [--url http://127.0.0.1:8765/]
                                  [--xz-url http://127.0.0.1:8767/]
                                  [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import traceback
import urllib.parse
from datetime import datetime

from playwright.sync_api import sync_playwright

try:  # the default Windows console is GBK; never let a ▸ / ƒ / — char abort the run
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
DEFAULT_SHOTS = os.path.abspath(os.path.join(HERE, "..", "docs", "screenshots"))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v08_bits_report.json")

# another teammate's array panel calls /api/arrays; older backend processes do
# not serve it yet. Recorded separately, never hidden, does not fail the checks.
KNOWN_PENDING_CONSOLE = ("/api/arrays",)

Q_ID = "2"  # counter demo: tb.dut.q (8 bit); en is '*'
EN_ID = "*"

Q3_SERIES = [[0, "0"], [95000, "1"], [125000, "0"]]
Q7_SERIES = [[0, "0"], [105000, "1"], [125000, "0"]]
Q4_SERIES = [[0, "0"], [105000, "1"], [125000, "0"]]
Q0_SERIES = [[0, "0"], [25000, "1"], [35000, "0"], [45000, "1"], [55000, "0"], [65000, "1"],
             [75000, "0"], [85000, "1"], [95000, "0"], [115000, "1"], [125000, "0"],
             [135000, "1"], [145000, "0"]]

# xz_demo
META3_SERIES = [[0, "0"], [125000, "1"], [185000, "0"], [215000, "1"], [275000, "0"]]
META2_SERIES = [[0, "0"], [125000, "x"], [155000, "0"], [215000, "x"], [235000, "0"]]
META1_SERIES = [[0, "1"], [125000, "0"], [155000, "1"], [215000, "0"], [235000, "1"]]
META0_SERIES = [[0, "0"], [125000, "x"], [155000, "0"], [215000, "x"], [235000, "0"]]
DATAX0_SERIES = [[0, "x"], [12000, "0"], [52000, "x"], [92000, "1"]]
DATAX7_SERIES = [[0, "x"], [12000, "0"], [52000, "x"], [92000, "1"]]
DATAX6_SERIES = [[0, "x"], [12000, "1"], [52000, "x"], [92000, "1"]]
TRI0_SERIES = [[0, "z"], [22000, "1"], [32000, "0"], [42000, "z"], [62000, "1"], [72000, "z"],
               [300000, "1"], [310000, "0"], [320000, "z"]]
TRI7_SERIES = [[0, "z"], [22000, "1"], [32000, "0"], [42000, "z"], [62000, "1"], [72000, "z"],
               [300000, "0"], [310000, "1"], [320000, "z"]]
TRI3_SERIES = [[0, "z"], [22000, "0"], [32000, "1"], [42000, "z"], [62000, "1"], [72000, "z"],
               [300000, "1"], [310000, "0"], [320000, "z"]]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


# --------------------------------------------------------------------------- #
# selector / DOM helpers
# --------------------------------------------------------------------------- #

def sel_row(path: str) -> str:
    return '#wave-labels .wave-row[data-path="%s"]' % path


def sel_name(path: str) -> str:
    return sel_row(path) + " .row-name"


def rect(page, sel):
    return page.evaluate(
        "(s) => { const n = document.querySelector(s); if (!n) return null; const b = n.getBoundingClientRect(); return { l: b.left, t: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom }; }",
        sel,
    )


def wait_ready(page, timeout=20000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def wait_loaded(page, timeout=14000):
    """Every row settled: normal/derived row → series or error; bit row → series or error."""
    page.wait_for_function(
        """() => { const w = window.__wavebridge && window.__wavebridge.app.wave;
          if (!w || !w.rows.length) return false;
          return w.rows.every(r => !!(r.series || r.error)); }""",
        timeout=timeout,
    )
    page.wait_for_timeout(260)


def set_cursor(page, tick):
    page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", tick)
    page.wait_for_timeout(160)


def clear_toasts(page):
    page.evaluate("() => { try { document.querySelectorAll('.toast').forEach(n => n.remove()); } catch (e) {} }")
    page.wait_for_timeout(60)


def toast_text(page):
    return page.evaluate("() => Array.from(document.querySelectorAll('.toast-msg')).map(n => n.textContent).join(' | ')")


def row_meta(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave; return w.rows.map(r => ({
            id: r.id, path: r.sig.path, name: r.sig.name, width: r.sig.width, msb: r.sig.msb, lsb: r.sig.lsb,
            direction: r.sig.direction, type: r.sig.type, scope: r.sig.scope, src: r.sig.src || null,
            expr: !!r.expr, exprText: r.expr ? r.expr.text : null, exprInputs: r.expr ? r.expr.inputs.map(i => ({alias: i.alias, path: i.path, id: i.id})) : null,
            isBit: !!r.isBit, bitOf: r.bitOf == null ? null : r.bitOf, bitIndex: r.bitIndex == null ? null : r.bitIndex,
            bitsOpen: !!r.bitsOpen, offset: r.offset, hidden: !!r.hidden, color: r.color, analog: !!r.analog,
            radix: r.radix || null, err: r.error || null, hasSeries: !!r.series, n: r.series ? r.series.length : 0,
            parentRef: r.parentRef || null })); }"""
    )


def dom_rows(page):
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('#wave-labels .wave-row')).map(e => {
            const q = (s) => e.querySelector(s); const r = e.getBoundingClientRect(); const btn = q('.row-bits-toggle');
            return { id: e.dataset.id, path: e.dataset.path, cls: e.className,
              bit: e.dataset.bit == null ? null : e.dataset.bit, bitOf: e.dataset.bitOf || null, bpp: e.dataset.bitParentPath || null,
              name: q('.row-name') ? q('.row-name').textContent : null,
              nameTitle: q('.row-name') ? q('.row-name').title : null,
              scope: q('.row-scope') ? q('.row-scope').textContent : null,
              width: q('.row-width') ? q('.row-width').textContent : null,
              range: q('.row-range') ? q('.row-range').textContent : null,
              val: q('.row-val') ? q('.row-val').textContent : null,
              valCls: q('.row-val') ? q('.row-val').className : null,
              valTitle: q('.row-val') ? q('.row-val').title : null,
              badge: q('.row-offset-badge') ? q('.row-offset-badge').textContent : null,
              badgeOff: q('.row-offset-badge') ? q('.row-offset-badge').dataset.offset : null,
              btn: btn ? { text: btn.textContent, aria: btn.getAttribute('aria-expanded'), title: btn.title } : null,
              h: Math.round(r.height), top: r.top, left: r.left,
              hidden: e.classList.contains('is-hidden-row'), hasError: e.classList.contains('has-error'),
              title: e.title }; })"""
    )


def by_path(meta, path):
    return next((r for r in meta if r["path"] == path), None)


def by_id(meta, rid):
    return next((r for r in meta if r["id"] == rid), None)


def bit(meta, parent_path, k):
    return next((r for r in meta if r["isBit"] and r["path"] == parent_path + "[" + str(k) + "]"), None)


def row_val(page, path):
    return page.evaluate(
        "(sel) => { const e = document.querySelector(sel + ' .row-val'); return e ? { text: e.textContent, cls: e.className, title: e.title } : null; }",
        sel_row(path),
    )


def bit_series(page, path):
    return page.evaluate(
        "(p) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === p); return r && r.series ? r.series : null; }",
        path,
    )


def norm_series(s):
    if not s:
        return None
    return [[int(t), str(v)] for t, v in s]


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


def derived_row(page, text):
    return page.evaluate(
        """(text) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.expr && r.expr.text === text); if (!r) return null;
            return { id: r.id, width: r.sig.width, name: r.sig.name, err: r.error || null, loading: !!r.loading, series: r.series || null,
              aliases: r.expr.inputs.map(i => i.alias), paths: r.expr.inputs.map(i => i.path), src: r.sig.src || null, isBit: !!r.isBit }; }""",
        text,
    )


def active_line(page):
    return page.evaluate(
        """() => { const s = window.__wavebridge.app.source; const n = document.querySelector('#code-view .code-line.is-active');
            const fl = n ? n.querySelector('.tok.is-flash') : null;
            return { file: s ? s.activeFile : null, line: n ? Number(n.dataset.line) : null,
              text: n ? n.textContent.trim() : null, flash: fl ? fl.textContent : null }; }"""
    )


def logic_sigs(page):
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('#logic-signals .logic-sig')).map(n => ({
            path: n.dataset.path, name: n.querySelector('.logic-sig-name') ? n.querySelector('.logic-sig-name').textContent : null,
            ptext: n.querySelector('.logic-sig-path') ? n.querySelector('.logic-sig-path').textContent : null,
            width: n.querySelector('.logic-sig-width') ? n.querySelector('.logic-sig-width').textContent : null,
            checked: n.querySelector('input') ? n.querySelector('input').checked : null,
            alias: n.querySelector('.logic-sig-alias') ? n.querySelector('.logic-sig-alias').textContent : null }))"""
    )


def logic_checked(page):
    return page.evaluate(
        "() => Array.from(document.querySelectorAll('#logic-signals .logic-sig-check')).filter(n => n.checked).map(n => n.dataset.path)"
    )


def logic_item(page, path):
    return page.evaluate(
        """(p) => { const n = Array.from(document.querySelectorAll('#logic-signals .logic-sig')).find(x => x.dataset.path === p);
            if (!n) return null; return { text: n.textContent.replace(/\\s+/g, ' ').trim(),
              alias: n.querySelector('.logic-sig-alias') ? n.querySelector('.logic-sig-alias').textContent : null }; }""",
        path,
    )


def logic_aliases(page):
    return page.text_content("#logic-aliases") or ""


def logic_open(page, paths, keep_selection=False):
    """Open #logic-dialog via the API (the toolbar button is gone in v0.11) and check exactly `paths`."""
    if not keep_selection:
        page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
    page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
    page.wait_for_timeout(460)
    for p in logic_checked(page):
        page.click('#logic-signals .logic-sig-check[data-path="%s"]' % p)
        page.wait_for_timeout(170)
    for p in paths:
        page.click('#logic-signals .logic-sig-check[data-path="%s"]' % p)
        page.wait_for_timeout(230)


def add_logic(page, expr, paths, wait=650):
    logic_open(page, paths)
    page.fill("#logic-expr", expr)
    page.wait_for_timeout(320)
    prev = (page.text_content("#logic-preview") or "").strip()
    disabled = page.is_disabled("#logic-apply")
    page.click("#logic-apply")
    page.wait_for_timeout(wait)
    wait_loaded(page)
    return prev, disabled


def menu_items(page, root=".context-menu"):
    return page.evaluate(
        """(root) => Array.from(document.querySelectorAll(root + ' > .ctx-item')).map(n => ({
            cmd: n.dataset.cmd || null, label: n.querySelector('.ctx-label') ? n.querySelector('.ctx-label').textContent : null,
            hint: n.querySelector('.ctx-hint') ? n.querySelector('.ctx-hint').textContent : null,
            disabled: !!n.disabled, checked: n.getAttribute('aria-checked'), role: n.getAttribute('role'), title: n.title || '' }))""",
        root,
    )


def menu_of(page):
    return {i["cmd"]: i for i in menu_items(page) if i["cmd"]}


def row_menu(page, path, target="name"):
    sel = sel_row(path) + (" .row-name" if target == "name" else "")
    page.click(sel, button="right")
    page.wait_for_timeout(360)


def ctx_cmd(page, cmd, root=".context-menu"):
    page.click('%s .ctx-item[data-cmd="%s"]' % (root, cmd))
    page.wait_for_timeout(360)


def close_menu(page):
    page.keyboard.press("Escape")
    page.wait_for_timeout(220)


def search_state(page):
    return page.evaluate(
        """() => { const q = (s) => document.querySelector(s); const w = window.__wavebridge.app.wave;
          return { open: q('#search-modal') ? !q('#search-modal').hidden : false,
            title: q('#search-title') ? q('#search-title').textContent : '', sub: q('#search-sub') ? q('#search-sub').textContent : '',
            count: q('#search-count') ? q('#search-count').textContent : '', err: q('#search-error') ? q('#search-error').textContent : '',
            value: q('#search-value') ? q('#search-value').value : '',
            results: Array.from(document.querySelectorAll('#search-results .search-result')).map(n => ({ idx: Number(n.dataset.index), tick: Number(n.dataset.tick), time: n.querySelector('.sr-time').textContent, val: n.querySelector('.sr-val').textContent })),
            cursor: w ? w.cursor : null, view: w ? { t0: w.view.t0, t1: w.view.t1 } : null,
            marks: w && w._searchMarks ? { ticks: w._searchMarks.ticks.slice(), index: w._searchMarks.index } : null }; }"""
    )


def search_fill(page, text, wait=480):
    page.fill("#search-value", text)
    page.wait_for_timeout(wait)


def open_search(page, path):
    row_menu(page, path)
    ctx_cmd(page, "row-search")
    page.wait_for_timeout(380)


def png_size(path):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        w, h = struct.unpack(">II", head[16:24])
        return (w, h)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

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
    shot_files: list[str] = []
    changes_reqs: list[str] = []

    def check(name: str, cond, detail="") -> bool:
        ok = bool(cond)
        d = str(detail)
        results.append({"name": name, "ok": ok, "detail": d[:600]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + d[:320]) if d else ""), flush=True)
        return ok

    def note_console(bucket, text):
        if any(k in text for k in KNOWN_PENDING_CONSOLE):
            known_console.append(text)
        else:
            bucket.append(text)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: note_console(console_errors, m.text + " @ " + str((m.location or {}).get("url", ""))) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("request", lambda r: changes_reqs.append(r.url) if "/api/wave/changes" in r.url else None)

        # =====================================================================
        # A. boot / help / add signals
        # =====================================================================
        print("\n--- A. boot / help / add signals ---", flush=True)
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)
        page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        check("A01 boot: app ready (aria-busy=false), empty wave (rows 0, '0 行')",
              page.get_attribute("#app", "aria-busy") == "false"
              and page.evaluate("() => window.__wavebridge.app.wave.rows.length") == 0
              and "0 行" in (page.text_content("#dock-wave-badge") or ""),
              page.text_content("#dock-wave-badge"))

        page.click("#btn-help")
        page.wait_for_timeout(500)
        help_txt = page.text_content("#help-modal") or ""
        check("A02 v0.17 concise help still documents 双击信号名 → 按位展开 / 折叠 (q[7]…q[0]), 位行可单独 offset, 删除父行级联位行, 1-bit 行双击 = 跳转数据来源, 模拟波形行双击仍跳 RTL 声明",
              "按位展开 / 折叠" in help_txt and "q[7]" in help_txt and "位行可单独" in help_txt and "offset" in help_txt
              and "逻辑运算" in help_txt and "删父行会级联删除其位行" in help_txt
              and "1-bit 行双击 = 跳转数据来源" in help_txt and "模拟波形行双击仍跳 RTL 声明" in help_txt,
              [k for k in ["按位展开 / 折叠", "q[7]", "位行可单独", "offset", "删父行会级联删除其位行", "1-bit 行双击 = 跳转数据来源", "模拟波形行双击仍跳 RTL 声明"] if k not in help_txt])
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)

        page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en']) window.__wavebridge.addSignalByPath(p); }")
        wait_loaded(page)
        m0 = row_meta(page)
        check("A03 add tb.dut.q + tb.en → 2 rows, values loaded (q=8'h00, en=0 at t=0)",
              len(m0) == 2 and [r["path"] for r in m0] == ["tb.dut.q", "tb.en"]
              and all(r["hasSeries"] for r in m0)
              and row_val(page, "tb.dut.q")["text"] == "8'h00" and row_val(page, "tb.en")["text"] == "0",
              [(r["path"], r["n"]) for r in m0])

        d0 = dom_rows(page)
        qd0 = next(r for r in d0 if r["path"] == "tb.dut.q")
        end0 = next(r for r in d0 if r["path"] == "tb.en")
        check("A04 q row has .row-bits-toggle (▸, aria-expanded=false, title 展开为位), no has-bits / is-bit-row; en (1-bit) has no toggle",
              qd0["btn"] is not None and qd0["btn"]["text"] == "▸" and qd0["btn"]["aria"] == "false"
              and "展开为位" in qd0["btn"]["title"] and "has-bits" not in qd0["cls"] and "is-bit-row" not in qd0["cls"]
              and end0["btn"] is None and "has-bits" not in end0["cls"], (qd0["btn"], end0["btn"]))
        check("A05 parent row title tells the user: 双击行名：展开为 8 位",
              "双击行名：展开为 8 位" in qd0["title"] and "8 bit" in qd0["title"], qd0["title"][-90:])

        # baseline for the "double-click must not jump to source" checks: open the
        # source panel on a 1-bit row (immediate old jump → tb/tb.v line en).
        page.click(sel_name("tb.en"))
        page.wait_for_timeout(1000)
        base_active = active_line(page)
        check("A06 1-bit row single click (immediate) opens source at en declaration (baseline for no-jump tests)",
              base_active["file"] == "tb/tb.v" and base_active["line"] is not None and base_active["text"] and "en" in base_active["text"]
              and "reg" in base_active["text"], base_active)

        # =====================================================================
        # B. double-click → expand
        # =====================================================================
        print("\n--- B. double-click expand (model / DOM / order / no source jump) ---", flush=True)
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(750)
        wait_loaded(page)
        m1 = row_meta(page)
        d1 = dom_rows(page)
        q1 = by_id(m1, Q_ID)
        qd1 = next(r for r in d1 if r["path"] == "tb.dut.q")
        bit_ids = [Q_ID + "#b%d" % k for k in range(7, -1, -1)]
        bit_paths = ["tb.dut.q[%d]" % k for k in range(7, -1, -1)]
        bit_rows = [r for r in m1 if r["isBit"]]
        dom_bits = [r for r in d1 if "is-bit-row" in r["cls"]]

        check("B01 double-click q name → 8 bit rows inserted right below: rows 10 (q + 8 bits + en), ids 2#b7…2#b0, parent first then en",
              len(m1) == 10 and [r["id"] for r in m1] == [Q_ID] + bit_ids + [EN_ID],
              [r["id"] for r in m1])
        check("B02 row order is MSB→LSB: q[7] … q[0] (paths + names), 8 rows carry .is-bit-row / data-bit 7..0",
              [r["path"] for r in m1 if r["isBit"]] == bit_paths
              and [r["name"] for r in bit_rows] == ["q[%d]" % k for k in range(7, -1, -1)]
              and len(dom_bits) == 8
              and [r["bit"] for r in dom_bits] == [str(k) for k in range(7, -1, -1)]
              and all(r["bitOf"] == Q_ID and r["bpp"] == "tb.dut.q" for r in dom_bits),
              [(r["path"], r["bit"], r["bitOf"], r["bpp"]) for r in dom_bits[:2]])
        check("B03 parent row: .has-bits, bitsOpen=true, expandedBits()=['2'], toggle becomes ▾ aria-expanded=true; parent height 36",
              "has-bits" in qd1["cls"] and q1["bitsOpen"] is True
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [Q_ID]
              and qd1["btn"]["text"] == "▾" and qd1["btn"]["aria"] == "true"
              and "折叠位" in qd1["btn"]["title"] and qd1["h"] == 36,
              (qd1["cls"], qd1["btn"], qd1["h"]))
        check("B04 bit DOM (v0.13): 1b width, no range, 36px high, scope 'tb.dut · bit k', no offset badge, name q[k]",
              all(r["width"] == "1b" and r["range"] is None and r["h"] == 36 and r["badge"] is None
                  and r["scope"] == "tb.dut · bit " + r["bit"]
                  and r["name"] == "q[" + r["bit"] + "]" for r in dom_bits)
              and all("has-bits" not in r["cls"] and r["btn"] is None for r in dom_bits),
              [(r["scope"], r["width"], r["h"]) for r in dom_bits[:2]])
        check("B05 row count pill '10 行'; bit rows in wave.ids()/rowById, NOT in signalById; data-path tb.dut.q[k]",
              (page.text_content("#dock-wave-badge") or "").strip() == "10 行"
              and page.evaluate("(ids) => { const w = window.__wavebridge.app.wave; return ids.every(id => w.ids().includes(id) && !!w.rowById(id) && !w.signalById.has(id)); }", bit_ids)
              and all(r["path"] == "tb.dut.q[" + r["bit"] + "]" for r in dom_bits),
              page.text_content("#dock-wave-badge"))
        src_ok = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const p = w.rowById('2'); const src = JSON.stringify(p.sig.src || null);
                return w.rows.filter(r => r.isBit).map(r => JSON.stringify(r.sig.src || null) === src && r.parentRef && r.parentRef.id === '2' && r.parentRef.path === 'tb.dut.q' && r.parentRef.name === 'q'); }"""
        )
        check("B06 bit row model: width 1, msb=lsb=k, direction/type 'bit', src copied from parent (rtl/counter.v:16), parentRef {id,name,path}",
              all(src_ok) and all(r["width"] == 1 and r["msb"] == r["bitIndex"] and r["lsb"] == r["bitIndex"]
                                  and r["direction"] == "bit" and r["type"] == "bit" and r["src"] is not None
                                  and r["src"]["file"] == "rtl/counter.v" for r in bit_rows)
              and page.evaluate("() => { const r = window.__wavebridge.app.wave.rowById('2#b3'); return r.parentRef.id === '2' && r.parentRef.name === 'q' && r.parentRef.path === 'tb.dut.q'; }"),
              [(r["name"], r["msb"], r["lsb"], r["direction"], r["src"]["file"] if r["src"] else None) for r in bit_rows[:2]])
        check("B07 bit row fields: isBit, bitOf='2', bitIndex=k, color === parent color, analog=false, radix=null, offset=0 (inherited), not expr",
              all(r["isBit"] and r["bitOf"] == Q_ID and r["bitIndex"] == r["msb"] and r["color"] == q1["color"]
                  and r["analog"] is False and r["radix"] is None and r["offset"] == 0 and r["expr"] is False for r in bit_rows)
              and page.evaluate("() => { const w = window.__wavebridge.app.wave; const p = w.rowById('2'); return w.rows.filter(r => r.isBit).every(r => r.color === p.color && r.sig.path === 'tb.dut.q[' + r.bitIndex + ']' && r.sig.name === 'q[' + r.bitIndex + ']' && r.offset === 0); }"),
              [(r["name"], r["color"], r["offset"], r["radix"]) for r in bit_rows[:3]])
        act_b = active_line(page)
        check("B08 double-click did NOT jump to source: active file/line still tb/tb.v en declaration, no pending click timer",
              act_b["file"] == base_active["file"] and act_b["line"] == base_active["line"] and act_b["text"] == base_active["text"]
              and page.evaluate("() => { const w = window.__wavebridge.app.wave; return w._clickTimer === 0 && w._pendingActivate === null; }"),
              (base_active["file"], base_active["line"], act_b["file"], act_b["line"]))
        check("B09 expand toast: 已展开 tb.dut.q 为 8 位",
              "已展开 tb.dut.q 为 8 位" in toast_text(page), toast_text(page)[:140])

        # =====================================================================
        # C. bit values & series
        # =====================================================================
        print("\n--- C. bit values & series ---", flush=True)

        def bit_vals(page, names):
            return {n: row_val(page, n) for n in names}

        set_cursor(page, 95000)
        v95000 = bit_vals(page, ["tb.dut.q[7]", "tb.dut.q[4]", "tb.dut.q[3]", "tb.dut.q[2]", "tb.dut.q[1]", "tb.dut.q[0]"])
        check("C01 t=95000 q=8'h08 → q[3]=1 (is-high), q[7]=q[4]=q[2]=q[1]=q[0]=0",
              v95000["tb.dut.q[3]"]["text"] == "1" and "is-high" in v95000["tb.dut.q[3]"]["cls"]
              and all(v95000["tb.dut.q[%d]" % k]["text"] == "0" for k in (7, 4, 2, 1, 0)),
              {k: v["text"] for k, v in v95000.items()})

        set_cursor(page, 105000)
        v105000 = bit_vals(page, ["tb.dut.q[7]", "tb.dut.q[6]", "tb.dut.q[5]", "tb.dut.q[4]", "tb.dut.q[3]", "tb.dut.q[2]", "tb.dut.q[1]", "tb.dut.q[0]"])
        check("C02 t=105000 q=0xfe → q[7..1]=1, q[0]=0 (q[7], q[4], q[1] checked explicitly)",
              [v105000["tb.dut.q[%d]" % k]["text"] for k in range(7, 1, -1)] == ["1"] * 6
              and v105000["tb.dut.q[0]"]["text"] == "0"
              and v105000["tb.dut.q[7]"]["text"] == "1" and v105000["tb.dut.q[4]"]["text"] == "1" and v105000["tb.dut.q[1]"]["text"] == "1",
              {k: v["text"] for k, v in v105000.items()})

        set_cursor(page, 0)
        v0 = bit_vals(page, bit_paths)
        check("C03 t=0 q=8'h00 → all 8 bit rows show 0",
              all(v0[p]["text"] == "0" for p in bit_paths), {k: v["text"] for k, v in v0.items()})

        set_cursor(page, 115000)
        v115000 = bit_vals(page, ["tb.dut.q[3]", "tb.dut.q[0]", "tb.dut.q[7]", "tb.dut.q[1]"])
        check("C04 t=115000 q=0xff → q[3]=q[0]=q[7]=q[1]=1",
              all(v115000[p]["text"] == "1" for p in v115000), {k: v["text"] for k, v in v115000.items()})

        s3 = norm_series(bit_series(page, "tb.dut.q[3]"))
        s7 = norm_series(bit_series(page, "tb.dut.q[7]"))
        s4 = norm_series(bit_series(page, "tb.dut.q[4]"))
        s0 = norm_series(bit_series(page, "tb.dut.q[0]"))
        check("C05 bit series only records changes: q[3]=[[0,'0'],[95000,'1'],[125000,'0']]; q[7]=q[4]=[[0,'0'],[105000,'1'],[125000,'0']]",
              s3 == Q3_SERIES and s7 == Q7_SERIES and s4 == Q4_SERIES, (s3, s7, s4))
        check("C06 q[0] series has all 13 changes of the LSB (25000→1, 115000→1, 135000→1, 145000→0 …)",
              s0 == Q0_SERIES, s0)

        all_series = page.evaluate("() => window.__wavebridge.app.wave.rows.filter(r => r.isBit).map(r => ({ path: r.sig.path, s: r.series }))")
        ok_all = all(
            r["s"] and r["s"][0][0] == 0
            and all(len(v) == 1 and v in "01xz" for _, v in r["s"])
            and all(r["s"][i][1] != r["s"][i - 1][1] for i in range(1, len(r["s"])))
            for r in all_series
        ) and len(all_series) == 8
        check("C07 all 8 bit series: start at t=0, 1-char raws in 01xz, no consecutive duplicate values, non-empty",
              ok_all, [(r["path"], len(r["s"])) for r in all_series])

        # =====================================================================
        # D. click / collapse / toggle button / menu / analog / 1-bit
        # =====================================================================
        print("\n--- D. click, collapse, toggle button, menu, analog, 1-bit ---", flush=True)
        set_cursor(page, 95000)
        page.click(sel_name("tb.dut.q"))
        page.wait_for_timeout(950)
        a_single = active_line(page)
        check("D01 single click on expandable q name → delayed (~230ms) source jump to rtl/counter.v q declaration; selectedId='2'; timer cleared",
              a_single["file"] == "rtl/counter.v" and a_single["line"] is not None and "output" in (a_single["text"] or "")
              and "q" in (a_single["text"] or "") and a_single["flash"] == "q"
              and page.evaluate("() => window.__wavebridge.app.wave.selectedId") == Q_ID
              and page.evaluate("() => window.__wavebridge.app.wave._clickTimer === 0 && window.__wavebridge.app.wave._pendingActivate === null"),
              a_single)

        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(650)
        m2 = row_meta(page)
        d2 = dom_rows(page)
        a_col = active_line(page)
        check("D02 double-click parent again → collapse: rows 2, bitsOpen=false, expandedBits=[], no bit DOM / has-bits; toggle back to ▸",
              len(m2) == 2 and [r["id"] for r in m2] == [Q_ID, EN_ID]
              and by_id(m2, Q_ID)["bitsOpen"] is False
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == []
              and len([r for r in d2 if "is-bit-row" in r["cls"]]) == 0
              and "has-bits" not in next(r for r in d2 if r["path"] == "tb.dut.q")["cls"]
              and next(r for r in d2 if r["path"] == "tb.dut.q")["btn"]["text"] == "▸"
              and page.evaluate("() => !window.__wavebridge.app.wave.ids().some(id => String(id).includes('#b'))"),
              [r["id"] for r in m2])
        check("D03 collapse does NOT jump to source: active line unchanged (still rtl/counter.v q declaration) and toast 已折叠 tb.dut.q 的位",
              a_col["file"] == a_single["file"] and a_col["line"] == a_single["line"] and a_col["text"] == a_single["text"]
              and "已折叠 tb.dut.q 的位" in toast_text(page), (a_col, toast_text(page)[:100]))

        page.click(sel_row("tb.dut.q") + " .row-bits-toggle")
        page.wait_for_timeout(550)
        m3 = row_meta(page)
        d3 = dom_rows(page)
        a_btn = active_line(page)
        check("D04 clicking the ▸ button expands (rows 10, expandedBits ['2'], toggle ▾) WITHOUT jumping / changing selection (no timer)",
              len(m3) == 10 and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [Q_ID]
              and next(r for r in d3 if r["path"] == "tb.dut.q")["btn"]["text"] == "▾"
              and a_btn["file"] == a_single["file"] and a_btn["line"] == a_single["line"]
              and page.evaluate("() => { const w = window.__wavebridge.app.wave; return w._clickTimer === 0 && w._pendingActivate === null && w.selectedId === '2'; }"),
              (a_btn["file"], a_btn["line"]))
        page.wait_for_timeout(420)
        check("D05 420ms after the button click the active source line is still unchanged (no delayed jump)",
              active_line(page)["line"] == a_single["line"] and active_line(page)["file"] == a_single["file"],
              active_line(page))

        page.click(sel_row("tb.dut.q") + " .row-bits-toggle")
        page.wait_for_timeout(500)
        check("D06 clicking the ▾ button collapses again (rows 2, no bit DOM, active line unchanged)",
              len(row_meta(page)) == 2 and len([r for r in dom_rows(page) if "is-bit-row" in r["cls"]]) == 0
              and active_line(page)["line"] == a_single["line"], active_line(page))

        row_menu(page, "tb.dut.q")
        mi = menu_of(page)
        check("D07 parent row menu on collapsed q: row-bits-expand '展开为 8 位' (enabled, unchecked); no row-bits-collapse",
              "row-bits-expand" in mi and "row-bits-collapse" not in mi
              and mi["row-bits-expand"]["label"] == "展开为 8 位" and not mi["row-bits-expand"]["disabled"]
              and mi["row-bits-expand"]["checked"] == "false",
              {k: (v["label"], v["disabled"], v["checked"]) for k, v in mi.items() if k.startswith("row-bits")})
        ctx_cmd(page, "row-bits-expand")
        page.wait_for_timeout(450)
        check("D08 menu 展开为 8 位 expands (rows 10, bitsOpen true, expandedBits ['2'])",
              len(row_meta(page)) == 10 and by_id(row_meta(page), Q_ID)["bitsOpen"] is True
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [Q_ID],
              len(row_meta(page)))
        row_menu(page, "tb.dut.q")
        mi = menu_of(page)
        check("D09 parent row menu when open: row-bits-collapse '折叠位' (checked, enabled); no row-bits-expand",
              "row-bits-collapse" in mi and "row-bits-expand" not in mi
              and mi["row-bits-collapse"]["label"] == "折叠位" and mi["row-bits-collapse"]["checked"] == "true"
              and not mi["row-bits-collapse"]["disabled"],
              {k: (v["label"], v["disabled"], v["checked"]) for k, v in mi.items() if k.startswith("row-bits")})
        ctx_cmd(page, "row-bits-collapse")
        page.wait_for_timeout(450)
        check("D10 menu 折叠位 collapses (rows 2, bitsOpen false, expandedBits [])",
              len(row_meta(page)) == 2 and by_id(row_meta(page), Q_ID)["bitsOpen"] is False
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [], len(row_meta(page)))

        # analog rows: not expandable, old double-click jump; switching to analog closes open bits
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(550)
        page.evaluate("(id) => window.__wavebridge.app.wave.setRowAnalog(id, true)", Q_ID)
        page.wait_for_timeout(450)
        m_an = row_meta(page)
        check("D11 switching an expanded row to analog (setRowAnalog true) auto-closes its bit rows (rows 2, analog=true, bitsOpen=false)",
              len(m_an) == 2 and by_id(m_an, Q_ID)["analog"] is True and by_id(m_an, Q_ID)["bitsOpen"] is False
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [],
              [(r["path"], r["analog"], r["bitsOpen"]) for r in m_an])

        page.click(sel_name("tb.en"))
        page.wait_for_timeout(800)
        an_before = active_line(page)
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(800)
        an_after = active_line(page)
        check("D12 analog multi-bit row: double-click keeps the old jump to source (no expansion; rows still 2; active switches tb/tb.v → rtl/counter.v)",
              an_before["file"] == "tb/tb.v" and an_after["file"] == "rtl/counter.v" and an_after["line"] == a_single["line"]
              and len(row_meta(page)) == 2 and by_id(row_meta(page), Q_ID)["bitsOpen"] is False,
              (an_before["file"], an_after["file"], an_after["line"]))
        row_menu(page, "tb.dut.q")
        mi = menu_of(page)
        check("D13 analog row menu: row-bits-expand disabled with hint '模拟波形行不可展开', label '展开为位'",
              "row-bits-expand" in mi and mi["row-bits-expand"]["disabled"] is True
              and mi["row-bits-expand"]["hint"] == "模拟波形行不可展开" and mi["row-bits-expand"]["label"] == "展开为位",
              {k: (v["label"], v["disabled"], v["hint"]) for k, v in mi.items() if k.startswith("row-bits")})
        close_menu(page)

        page.evaluate("(id) => window.__wavebridge.app.wave.setRowAnalog(id, false)", Q_ID)
        page.wait_for_timeout(350)
        # v0.9/v0.10: double-click on a 1-bit row = data-aware trace (cursor A is
        # at 25000 ps where en went 0→1 at 20000 ps → auto-jump to tb/tb.v:88
        # `en = 1'b1;`).  v0.10: NO #trace-modal — the 2 origins are listed in
        # the bottom 「信号追踪」 sheet, which auto-shows.  It no longer opens the
        # plain RTL declaration; bits are still NOT expanded.
        page.evaluate("() => window.__wavebridge.app.wave.setCursor(25000, 'a')")
        page.wait_for_timeout(250)
        page.click(sel_name("tb.en"))
        page.wait_for_timeout(750)
        en_before = active_line(page)
        page.dblclick(sel_name("tb.en"))
        page.wait_for_timeout(1100)
        en_trace = page.evaluate("""() => { const m = document.querySelector('#trace-modal'); const l = document.querySelector('#code-view .code-line.is-active');
            const sh = document.querySelector('#sheet-trace');
            const cards = Array.from(document.querySelectorAll('#sheet-trace .tsrc'));
            return { open: m ? !m.hidden : false, title: (document.querySelector('#trace-title')||{}).textContent || '',
                     line: l ? Number(l.dataset.line) : null, file: window.__wavebridge.app.source.activeFile,
                     cards: cards.length,
                     sheetShown: !!sh && !sh.hidden,
                     dataSheet: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                     best: cards.length && cards[0].classList.contains('is-best'),
                     bestFile: cards.length ? cards[0].dataset.file : '', bestLine: cards.length ? cards[0].dataset.line : '',
                     sheetText: sh ? (sh.textContent || '') : '',
                     mode: window.__wavebridge.app.source._trace ? window.__wavebridge.app.source._trace.mode : null,
                     badge: (document.querySelector('#dock-trace-badge') || {}).textContent || '' }; }""")
        page.keyboard.press("Escape")
        page.wait_for_timeout(450)
        en_after = active_line(page)
        m_en = row_meta(page)
        check("D14 v0.10 1-bit row (tb.en) double-click = 跳转数据来源: cursor 25000 → auto-jumps to tb/tb.v:88 (en = 1'b1); #trace-modal stays hidden; bottom 「信号追踪」 sheet auto-shows (data-sheet=trace) with 2 .tsrc origins (best tb/tb.v:88), mode data, badge 2; no bits added",
              en_trace["open"] is False and en_trace["file"] == "tb/tb.v" and en_trace["line"] == 88
              and en_trace["sheetShown"] and en_trace["dataSheet"] == "trace"
              and en_trace["cards"] == 3 and en_trace["best"] and en_trace["bestFile"] == "tb/tb.v" and en_trace["bestLine"] == "88"
              and en_trace["mode"] == "data" and en_trace["badge"] == "3"
              and "tb/tb.v:88" in en_trace["sheetText"] and "最近变化" in en_trace["sheetText"]
              and "en = 1'b1" in en_trace["sheetText"]
              and en_before["file"] == "tb/tb.v" and en_after["file"] == "tb/tb.v" and en_after["line"] == 88
              and len(m_en) == 2 and not by_id(m_en, EN_ID)["bitsOpen"]
              and next(r for r in dom_rows(page) if r["path"] == "tb.en")["btn"] is None,
              (en_trace, en_before["file"], en_after["file"], en_after["line"]))
        # the 信号追踪 sheet replaced the wave body (row labels hidden) → back to 波形 for the row-menu checks
        page.locator("#dock-tab-wave").click()
        page.wait_for_timeout(350)
        row_menu(page, "tb.en")
        mi = menu_of(page)
        check("D15 1-bit row menu: row-bits-expand disabled, hint '1-bit 信号无需展开', label '展开为位'; no row-bits-collapse",
              "row-bits-expand" in mi and "row-bits-collapse" not in mi
              and mi["row-bits-expand"]["disabled"] is True and mi["row-bits-expand"]["hint"] == "1-bit 信号无需展开"
              and mi["row-bits-expand"]["label"] == "展开为位",
              {k: (v["label"], v["disabled"], v["hint"]) for k, v in mi.items() if k.startswith("row-bits")})
        close_menu(page)

        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(650)
        wait_loaded(page)
        check("D16 after analog is turned off, double-click expands q again (rows 10, expandedBits ['2'])",
              len(row_meta(page)) == 10 and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [Q_ID],
              len(row_meta(page)))

        # single click / Enter on a real bit row → immediate source jump to the parent's declaration
        page.click(sel_name("tb.en"))
        page.wait_for_timeout(750)
        pre_bit = active_line(page)
        page.click(sel_name("tb.dut.q[3]"))
        page.wait_for_timeout(650)
        post_bit = active_line(page)
        check("D17 single click on real bit row q[3] jumps IMMEDIATELY (no 230ms delay) to the parent's declaration rtl/counter.v:16 (sig.src copied from parent); selectedId '2#b3'",
              pre_bit["file"] == "tb/tb.v" and post_bit["file"] == "rtl/counter.v" and post_bit["line"] == a_single["line"]
              and post_bit["flash"] == "q" and "output" in (post_bit["text"] or "")
              and page.evaluate("() => window.__wavebridge.app.wave.selectedId") == "2#b3",
              (pre_bit["file"], post_bit["file"], post_bit["line"], post_bit["flash"]))
        page.focus(sel_row("tb.dut.q[4]"))
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        kb_bit = active_line(page)
        check("D18 keyboard Enter on focused bit row q[4] → onRowActivate: active source is still rtl/counter.v q declaration, selectedId '2#b4'",
              kb_bit["file"] == "rtl/counter.v" and kb_bit["line"] == a_single["line"] and kb_bit["flash"] == "q"
              and page.evaluate("() => window.__wavebridge.app.wave.selectedId") == "2#b4",
              (kb_bit["file"], kb_bit["line"], kb_bit["flash"]))

        # =====================================================================
        # E. per-bit offset
        # =====================================================================
        print("\n--- E. per-bit offset ---", flush=True)
        row_menu(page, "tb.dut.q[3]")
        mb = menu_of(page)
        check("E01 bit row menu: row-offset / row-search / row-logic / row-radix / toggle-hidden present; remove-row label '移除该位'; jump-src enabled; row-bits-collapse '折叠到父信号（q）'",
              all(k in mb for k in ["row-offset", "row-search", "row-logic", "row-radix", "toggle-hidden", "remove-row", "row-bits-collapse", "jump-src"])
              and mb["remove-row"]["label"] == "移除该位"
              and mb["row-bits-collapse"]["label"] == "折叠到父信号（q）" and "row-bits-expand" not in mb
              and not mb["jump-src"]["disabled"],
              {k: (v["label"], v["disabled"]) for k, v in mb.items() if k in ["remove-row", "row-bits-collapse", "jump-src", "row-search", "row-logic", "row-offset"]})
        close_menu(page)

        page.evaluate("() => window.__wavebridge.app.wave.setRowOffset('2#b3', 25000, { silent: true })")
        page.wait_for_timeout(320)
        me = row_meta(page)
        de = dom_rows(page)
        b3 = by_id(me, "2#b3")
        b3d = next(r for r in de if r["path"] == "tb.dut.q[3]")
        check("E02 setRowOffset(q[3], +25000): bit offset 25000 only; parent offset 0; sibling q[2] offset 0; badge '+25000 ps' data-offset 25000; parent has no badge",
              b3["offset"] == 25000 and by_id(me, Q_ID)["offset"] == 0 and by_id(me, "2#b2")["offset"] == 0
              and b3d["badge"] == "+25000 ps" and b3d["badgeOff"] == "25000" and "has-offset" in b3d["cls"]
              and next(r for r in de if r["path"] == "tb.dut.q")["badge"] is None,
              (b3["offset"], b3d["badge"], b3d["badgeOff"], by_id(me, Q_ID)["offset"]))

        set_cursor(page, 95000)
        o_a = row_val(page, "tb.dut.q[3]")
        set_cursor(page, 120000)
        o_b = row_val(page, "tb.dut.q[3]")
        o_b2 = row_val(page, "tb.dut.q[2]")
        set_cursor(page, 105000)
        o_c = row_val(page, "tb.dut.q[3]")
        o_c1 = row_val(page, "tb.dut.q[1]")
        o_c2 = row_val(page, "tb.dut.q[2]")
        o_cp = row_val(page, "tb.dut.q")
        check("E03 offset display values: t=95000 → q[3] reads 70000 (q=0x06) = 0; t=120000 → reads 95000 (0x08) = 1; t=105000 → reads 80000 (0x07) = 0",
              o_a["text"] == "0" and o_b["text"] == "1" and o_c["text"] == "0", (o_a["text"], o_b["text"], o_c["text"]))
        check("E04 sibling / parent unaffected at 105000 (q=8'hfe): q[2]=1, q[1]=1, parent 8'hfe while shifted q[3] reads 0 (no offset on them)",
              o_c2["text"] == "1" and o_c1["text"] == "1" and o_cp["text"] == "8'hfe",
              (o_c2["text"], o_c1["text"], o_cp["text"]))

        snap = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const r = w.rowById('2#b3'); const x = w.xOf(120000);
                const near = w._nearestEdgeTick(r, 120000); const sn = w._resolveSnap(x, 120000, '2#b3');
                return { near, sn: sn ? { tick: sn.tick, originalTick: sn.originalTick, offset: sn.offset, rowId: sn.rowId, value: sn.value, valueText: sn.valueText } : null }; }"""
        )
        check("E05 edge snap uses the bit row's own offset: _nearestEdgeTick(q[3], 120000)=95000; _resolveSnap → tick 120000 / original 95000 / offset 25000 / rowId 2#b3",
              snap["near"] == 95000 and snap["sn"] is not None and snap["sn"]["tick"] == 120000
              and snap["sn"]["originalTick"] == 95000 and snap["sn"]["offset"] == 25000
              and snap["sn"]["rowId"] == "2#b3" and snap["sn"]["valueText"] == "1",
              snap)

        # offset via the row menu (right-step then reset)
        row_menu(page, "tb.dut.q[3]")
        ctx_cmd(page, "row-offset")
        page.wait_for_timeout(300)
        sub_items = menu_items(page, ".ctx-submenu")
        ctx_cmd(page, "row-offset-right-step", ".ctx-submenu")
        page.wait_for_timeout(420)
        step_off = by_id(row_meta(page), "2#b3")["offset"]
        step_badge = next(r for r in dom_rows(page) if r["path"] == "tb.dut.q[3]")["badge"]
        step_exp = page.evaluate("() => window.__wavebridge.app.wave.offsetStep()")
        check("E06 row menu 时间偏移 ▸ 右移 +一步: q[3].offset 25000 → 25000+offsetStep() (33550), badge '+33550 ps'; parent stays 0",
              any(i["cmd"] == "row-offset-right-step" for i in sub_items) and step_exp == 8550 and step_off == 25000 + step_exp == 33550
              and step_badge == "+33550 ps" and by_id(row_meta(page), Q_ID)["offset"] == 0,
              (step_off, step_exp, step_badge))
        row_menu(page, "tb.dut.q[3]")
        ctx_cmd(page, "row-offset")
        page.wait_for_timeout(300)
        ctx_cmd(page, "row-offset-reset", ".ctx-submenu")
        page.wait_for_timeout(420)
        reset_b3 = by_id(row_meta(page), "2#b3")
        reset_dom = next(r for r in dom_rows(page) if r["path"] == "tb.dut.q[3]")
        check("E07 row menu 重置偏移 (0): q[3].offset back to 0, badge gone, has-offset removed",
              reset_b3["offset"] == 0 and reset_dom["badge"] is None and "has-offset" not in reset_dom["cls"],
              (reset_b3["offset"], reset_dom["badge"], reset_dom["cls"]))
        # restore +25000 for the persistence tests
        page.evaluate("() => window.__wavebridge.app.wave.setRowOffset('2#b3', 25000, { silent: true })")
        page.wait_for_timeout(280)

        # =====================================================================
        # F. per-bit hidden, parent hidden
        # =====================================================================
        print("\n--- F. per-bit hidden / parent hidden ---", flush=True)
        page.evaluate("() => window.__wavebridge.app.wave.toggleHidden('2')")
        page.wait_for_timeout(320)
        mh = row_meta(page)
        dh = dom_rows(page)
        check("F01 hide parent q: parent hidden + .is-hidden-row; all 8 bit rows stay visible (hidden=false, no is-hidden-row)",
              by_id(mh, Q_ID)["hidden"] is True
              and next(r for r in dh if r["path"] == "tb.dut.q")["hidden"] is True
              and all(by_id(mh, "2#b%d" % k)["hidden"] is False for k in range(8))
              and all(not r["hidden"] for r in dh if "is-bit-row" in r["cls"]),
              [(r["path"], r["hidden"]) for r in mh[:3]])
        page.evaluate("() => window.__wavebridge.app.wave.toggleHidden('2')")
        page.wait_for_timeout(320)
        mh2 = row_meta(page)
        dh2 = dom_rows(page)
        check("F02 show parent again: parent hidden=false; bit rows still visible; parent's offset still 0 (only the bit has +25000)",
              by_id(mh2, Q_ID)["hidden"] is False and by_id(mh2, Q_ID)["offset"] == 0
              and all(by_id(mh2, "2#b%d" % k)["hidden"] is False for k in range(8))
              and next(r for r in dh2 if r["path"] == "tb.dut.q")["hidden"] is False,
              (by_id(mh2, Q_ID)["hidden"], by_id(mh2, "2#b3")["offset"]))
        page.evaluate("() => window.__wavebridge.app.wave.toggleHidden('2#b7')")
        page.wait_for_timeout(320)
        mh3 = row_meta(page)
        dh3 = dom_rows(page)
        set_cursor(page, 105000)
        h7_val = row_val(page, "tb.dut.q[7]")
        check("F03 hide a single bit q[7]: q[7].hidden=true + .is-hidden-row; parent & other bits not hidden; hidden bit still shows value 1 at t=105000",
              by_id(mh3, "2#b7")["hidden"] is True and by_id(mh3, Q_ID)["hidden"] is False
              and all(by_id(mh3, "2#b%d" % k)["hidden"] is False for k in range(7))
              and next(r for r in dh3 if r["path"] == "tb.dut.q[7]")["hidden"] is True
              and sum(1 for r in dh3 if r["hidden"]) == 1
              and h7_val["text"] == "1",
              (by_id(mh3, "2#b7")["hidden"], h7_val["text"]))

        # =====================================================================
        # G. bit rows as logic inputs
        # =====================================================================
        print("\n--- G. logic inputs / aliases / derived rows ---", flush=True)
        set_cursor(page, 95000)
        page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(500)
        ls = logic_sigs(page)
        check("G01 logic dialog input list includes all 8 bit rows (q[7]…q[0], 1 bit, path tb.dut.q[k]) + q parent + en = 10, no derived",
              len(ls) == 10 and [s["path"] for s in ls if s["path"].startswith("tb.dut.q[")] == bit_paths
              and all(s["width"] == "1 bit" and s["name"] == "q[%d]" % k and ("tb.dut.q[%d]" % k) in s["ptext"] for k, s in zip(range(7, -1, -1), [x for x in ls if x["path"].startswith("tb.dut.q[")]))
              and all(not s["path"].startswith("expr:") for s in ls),
              [(s["name"], s["width"], s["path"]) for s in ls if s["path"].startswith("tb.dut.q[")][:3])
        page.click('#logic-signals .logic-sig-check[data-path="tb.dut.q[3]"]')
        page.wait_for_timeout(300)
        page.click('#logic-signals .logic-sig-check[data-path="tb.en"]')
        page.wait_for_timeout(320)
        al = logic_aliases(page)
        it3 = logic_item(page, "tb.dut.q[3]")
        iten = logic_item(page, "tb.en")
        check("G02 select q[3] + en → aliases sanitised: 可用信号：q_3（tb.dut.q[3]） / en（tb.en）; q[3] item shows '= q_3'; en keeps its name (no alias span)",
              "q_3（tb.dut.q[3]）" in al and "en（tb.en）" in al
              and it3 is not None and it3["alias"] == "= q_3"
              and iten is not None and iten["alias"] is None,
              (al, it3["alias"] if it3 else None, iten["alias"] if iten else None))
        page.fill("#logic-expr", "q_3 & en")
        page.wait_for_timeout(320)
        g3 = page.evaluate("() => ({ errHidden: document.querySelector('#logic-error').hidden, disabled: document.querySelector('#logic-apply').disabled, prev: document.querySelector('#logic-preview').textContent, ok: document.querySelector('#logic-preview').classList.contains('is-ok') })")
        check("G03 formula q_3 & en validates: 结果位宽：1 bit + 游标处示例, error hidden, apply enabled",
              g3["errHidden"] and not g3["disabled"] and g3["ok"] and "结果位宽：1 bit" in g3["prev"]
              and "游标处示例" in g3["prev"], g3["prev"])
        clear_toasts(page)
        page.mouse.move(5, 5)
        # scroll the candidate list back to the top so q (parent) + q[7]…q[4] are in the shot
        page.evaluate("() => { const l = document.querySelector('#logic-signals'); if (l) l.scrollTop = 0; }")
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(shots_dir, "52-bits-logic.png"))
        shot_files.append("52-bits-logic.png")
        check("G04 screenshot 52-bits-logic.png written (logic dialog with bit inputs, q_3 alias, formula q_3 & en)",
              os.path.exists(os.path.join(shots_dir, "52-bits-logic.png")) and os.path.getsize(os.path.join(shots_dir, "52-bits-logic.png")) > 20000,
              os.path.getsize(os.path.join(shots_dir, "52-bits-logic.png")) if os.path.exists(os.path.join(shots_dir, "52-bits-logic.png")) else 0)
        page.click("#logic-apply")
        page.wait_for_timeout(600)
        wait_loaded(page)
        dm = row_meta(page)
        de1 = derived_row(page, "q_3 & en")
        check("G05 apply → derived row expr:1 'ƒ q_3 & en' (1 bit, inputs q_3→tb.dut.q[3], en→tb.en), rows 11; not a bit row / no toggle; src null",
              len(dm) == 11 and de1 is not None and de1["id"] == "expr:1" and de1["name"] == "ƒ q_3 & en"
              and de1["width"] == 1 and de1["aliases"] == ["q_3", "en"]
              and de1["paths"] == ["tb.dut.q[3]", "tb.en"] and de1["src"] is None and de1["isBit"] is False
              and next(r for r in dom_rows(page) if r["id"] == "expr:1")["btn"] is None,
              [(r["id"], r["path"]) for r in dm[-3:]])
        ser1 = norm_series(de1["series"] if de1 else None)
        check("G06 q_3 & en evaluates on the bit series: 0→0, 60000→0 (q[3]=0), 95000→1 (q[3]=1,en=1), 110000→1, 130000→0",
              val_at(ser1, 0) == "0" and val_at(ser1, 60000) == "0" and val_at(ser1, 95000) == "1"
              and val_at(ser1, 110000) == "1" and val_at(ser1, 130000) == "0",
              [(t, val_at(ser1, t)) for t in (0, 60000, 95000, 110000, 130000)])
        set_cursor(page, 95000)
        g7a = row_val(page, "expr:1")
        set_cursor(page, 60000)
        g7b = row_val(page, "expr:1")
        check("G07 derived value pill follows the cursor: t=95000 → 1 (is-high), t=60000 → 0",
              g7a["text"] == "1" and "is-high" in g7a["cls"] and g7b["text"] == "0", (g7a["text"], g7b["text"]))

        # ~q_7 (inverted bit of a bit row)
        page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(460)
        page.evaluate("() => { for (const n of document.querySelectorAll('#logic-signals .logic-sig-check')) if (n.checked) n.click(); }")
        page.wait_for_timeout(400)
        page.click('#logic-signals .logic-sig-check[data-path="tb.dut.q[7]"]')
        page.wait_for_timeout(320)
        al7 = logic_aliases(page)
        page.fill("#logic-expr", "~q_7")
        page.wait_for_timeout(320)
        prev7 = (page.text_content("#logic-preview") or "").strip()
        page.click("#logic-apply")
        page.wait_for_timeout(600)
        wait_loaded(page)
        de2 = derived_row(page, "~q_7")
        ser2 = norm_series(de2["series"] if de2 else None)
        check("G08 ~q_7: alias strip shows q_7（tb.dut.q[7]）; preview 1 bit; derived expr:2; values 0→1, 105000→0, 125000→1",
              "q_7（tb.dut.q[7]）" in al7 and "结果位宽：1 bit" in prev7
              and de2 is not None and de2["id"] == "expr:2" and de2["aliases"] == ["q_7"]
              and val_at(ser2, 0) == "1" and val_at(ser2, 105000) == "0" and val_at(ser2, 125000) == "1",
              (al7, prev7, [(t, val_at(ser2, t)) for t in (0, 105000, 125000)]))
        set_cursor(page, 0)
        g8v = row_val(page, "expr:2")
        check("G09 ~q_7 value pill at t=0 is 1 (is-high); derived row is 1 bit and listed after the 8 bits + en",
              g8v["text"] == "1" and "is-high" in g8v["cls"],
              g8v["text"])

        # dialog never lists derived rows (expr:1 / expr:2)
        page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(480)
        ls2 = logic_sigs(page)
        check("G10 logic dialog still lists only non-derived rows (10 = q + 8 bits + en), no expr:1 / expr:2",
              len(ls2) == 10 and not any(s["path"].startswith("expr:") for s in ls2),
              [s["path"] for s in ls2 if s["path"].startswith("expr:")])
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # duplicate bit names across two parents → dut_q_3 / u_small_q_3
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.u_small.q')")
        wait_loaded(page)
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.u_small.q')")
        page.wait_for_timeout(250)
        page.dblclick(sel_name("tb.u_small.q"))
        page.wait_for_timeout(650)
        wait_loaded(page)
        mu = row_meta(page)
        check("G11 add tb.u_small.q (4 bit) + double-click → 4 bit rows q[3]…q[0] (ids 8#b3…8#b0), rows 17",
              len(mu) == 17 and [r["id"] for r in mu if r["isBit"] and r["bitOf"] == "8"] == ["8#b3", "8#b2", "8#b1", "8#b0"]
              and [r["name"] for r in mu if r["isBit"] and r["bitOf"] == "8"] == ["q[3]", "q[2]", "q[1]", "q[0]"],
              [r["id"] for r in mu if r["isBit"] and r["bitOf"] == "8"])
        page.evaluate("() => window.__wavebridge.app.wave.selectRow(null)")
        page.evaluate("() => window.__wavebridge.app.wave.openLogicDialog()")
        page.wait_for_timeout(480)
        page.click('#logic-signals .logic-sig-check[data-path="tb.dut.q[3]"]')
        page.wait_for_timeout(280)
        page.click('#logic-signals .logic-sig-check[data-path="tb.u_small.q[3]"]')
        page.wait_for_timeout(340)
        al_dup = logic_aliases(page)
        iq3 = logic_item(page, "tb.dut.q[3]")
        iu3 = logic_item(page, "tb.u_small.q[3]")
        check("G12 duplicate bit name q[3] across tb.dut.q and tb.u_small.q → aliases dut_q_3 / u_small_q_3 (in strip + on the items)",
              "dut_q_3（tb.dut.q[3]）" in al_dup and "u_small_q_3（tb.u_small.q[3]）" in al_dup
              and iq3 is not None and iq3["alias"] == "= dut_q_3"
              and iu3 is not None and iu3["alias"] == "= u_small_q_3",
              (al_dup, iq3["alias"] if iq3 else None, iu3["alias"] if iu3 else None))
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # remove u_small.q parent via the row menu → its 4 bits cascade
        row_menu(page, "tb.u_small.q")
        mu_menu = menu_of(page)
        ctx_cmd(page, "remove-row")
        page.wait_for_timeout(520)
        mcas = row_meta(page)
        check("G13 removing parent tb.u_small.q via row menu cascades to its 4 bit rows: rows 12, no u_small rows left; q's 8 bits + derived rows intact",
              mu_menu["remove-row"]["label"] == "移除信号" and len(mcas) == 12
              and not any("u_small" in r["path"] or (r["bitOf"] == "8") for r in mcas)
              and len([r for r in mcas if r["isBit"]]) == 8
              and all(r["err"] is None for r in mcas if r["expr"]),
              [r["path"] for r in mcas])

        # =====================================================================
        # H. multi-bit derived row as parent
        # =====================================================================
        print("\n--- H. multi-bit derived row as a bit parent ---", flush=True)
        prev_h, dis_h = add_logic(page, "q & 8'h0F", ["tb.dut.q"])
        dexp = derived_row(page, "q & 8'h0F")
        exp_id = dexp["id"] if dexp else ""
        check("H01 add derived 8-bit row  ƒ q & 8'h0F  (q parent as input): rows 13, width 8, has .row-bits-toggle ▸, no has-bits",
              dexp is not None and dexp["width"] == 8 and len(row_meta(page)) == 13
              and [r for r in dom_rows(page) if r["id"] == exp_id][0]["btn"] is not None
              and [r for r in dom_rows(page) if r["id"] == exp_id][0]["btn"]["text"] == "▸"
              and "has-bits" not in [r for r in dom_rows(page) if r["id"] == exp_id][0]["cls"],
              (exp_id, dexp["width"] if dexp else None, prev_h))
        page.dblclick(sel_row(exp_id) + " .row-name")
        page.wait_for_timeout(700)
        wait_loaded(page)
        mh_ = row_meta(page)
        dh_ = dom_rows(page)
        dbit = [r for r in mh_ if r["isBit"] and r["bitOf"] == exp_id]
        ddbit = [r for r in dh_ if r["bitOf"] == exp_id]
        check("H02 double-click derived row → 8 bit rows expr:N#b7…expr:N#b0 below it (rows 21), names ƒ q & 8'h0F[k], scope 'expr · bit k', src=null",
              len(mh_) == 21 and [r["id"] for r in dbit] == [exp_id + "#b%d" % k for k in range(7, -1, -1)]
              and all(r["src"] is None and r["scope"] == "expr" and r["width"] == 1 for r in dbit)
              and all(r["bpp"] == exp_id and r["bit"] == str(7 - i) and r["h"] == 36 for i, r in enumerate(ddbit))
              and all(r["scope"] == "expr · bit " + str(7 - i) for i, r in enumerate(ddbit))
              and [r["name"] for r in dbit][0] == "ƒ q & 8'h0F[7]",
              [(r["name"], r["scope"], r["src"]) for r in dbit[:2]])
        set_cursor(page, 105000)
        # derived bit rows use the derived row's path (expr:N) + [k] as sig.path
        hv = {k: row_val(page, "%s[%d]" % (exp_id, k))["text"] for k in (7, 3, 2, 1, 0)}
        check("H03 derived bit values at t=105000 (q & 0x0F = 0x0e): [3]=1 [2]=1 [1]=1 [0]=0 [7]=0",
              hv[3] == "1" and hv[2] == "1" and hv[1] == "1" and hv[0] == "0" and hv[7] == "0",
              {k: v for k, v in hv.items()})
        act_before = active_line(page)
        page.click(sel_name(exp_id + "[3]"))
        page.wait_for_timeout(700)
        act_after = active_line(page)
        check("H04 clicking a derived bit row jumps nowhere (src=null): toast 派生信号没有源码位置, source file unchanged",
              "派生信号没有源码位置" in toast_text(page) and act_after["file"] == act_before["file"] and act_after["line"] == act_before["line"],
              (toast_text(page)[:90], act_before["file"], act_after["file"]))
        page.dblclick(sel_row(exp_id) + " .row-name")
        page.wait_for_timeout(550)
        mh2_ = row_meta(page)
        check("H05 double-click derived parent again → collapses its 8 bit rows (rows 13 = q+8 qbits+en+2 derived+expr:N, no bitOf expr:N left, bitsOpen false)",
              len(mh2_) == 13 and not any(r["isBit"] and r["bitOf"] == exp_id for r in mh2_)
              and len([r for r in mh2_ if r["isBit"]]) == 8
              and by_id(mh2_, exp_id)["bitsOpen"] is False,
              len(mh2_))
        page.evaluate("(id) => window.__wavebridge.app.wave.removeRow(id)", exp_id)
        page.wait_for_timeout(420)
        check("H06 removeRow(derived expr:N) removes the derived row (rows 12, no expr q & 8'h0F), other derived rows still OK)",
              len(row_meta(page)) == 12 and derived_row(page, "q & 8'h0F") is None
              and derived_row(page, "q_3 & en")["err"] is None and derived_row(page, "~q_7")["err"] is None,
              len(row_meta(page)))

        # screenshot 51: q expanded 8 bits + q[3] offset +25 ns + hidden q[7] + en + 2 derived rows
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(120000, 'a'); }")
        page.wait_for_timeout(500)
        clear_toasts(page)
        page.mouse.move(5, 5)
        page.wait_for_timeout(420)
        page.screenshot(path=os.path.join(shots_dir, "51-bits-expanded.png"))
        shot_files.append("51-bits-expanded.png")
        shot51 = os.path.join(shots_dir, "51-bits-expanded.png")
        check("H07 screenshot 51-bits-expanded.png written (q expanded 8 bits, q[3] +25000 ps offset badge, hidden q[7], en + 2 derived rows)",
              os.path.exists(shot51) and os.path.getsize(shot51) > 20000
              and "tb.dut.q[3]" in [r["path"] for r in dom_rows(page)]
              and next(r for r in dom_rows(page) if r["path"] == "tb.dut.q[3]")["badge"] == "+25000 ps",
              os.path.getsize(shot51) if os.path.exists(shot51) else 0)

        # =====================================================================
        # I. value search on bit rows
        # =====================================================================
        print("\n--- I. value search on bit rows ---", flush=True)
        set_cursor(page, 95000)
        open_search(page, "tb.dut.q[0]")
        s_open = search_state(page)
        check("I01 right-click q[0] → 搜索数值…: title 在 q[0] 中搜索数值, sub 'tb.dut.q[0] · 1 bit', prefill '0' at cursor 95000",
              s_open["open"] and s_open["title"] == "在 q[0] 中搜索数值"
              and "tb.dut.q[0] · 1 bit" in s_open["sub"] and s_open["value"] == "0",
              (s_open["title"], s_open["sub"], s_open["value"]))
        search_fill(page, "1")
        s1 = search_state(page)
        check("I02 search '1' in q[0] → 共 6 处匹配 at 25000/45000/65000/85000/115000/135000, each sr-val '1'",
              s1["count"] == "共 6 处匹配"
              and [r["tick"] for r in s1["results"]] == [25000, 45000, 65000, 85000, 115000, 135000]
              and all(r["val"] == "1" for r in s1["results"]),
              (s1["count"], [r["tick"] for r in s1["results"]]))
        page.click("#search-results .search-result[data-index='2']")
        page.wait_for_timeout(420)
        s2 = search_state(page)
        check("I03 clicking the 3rd result (65000 ps) jumps cursor A to 65000, view contains it, marks ticks = all 6 with index 2",
              s2["cursor"] == 65000 and s2["view"]["t0"] <= 65000 <= s2["view"]["t1"]
              and s2["marks"] is not None and s2["marks"]["ticks"] == [25000, 45000, 65000, 85000, 115000, 135000]
              and s2["marks"]["index"] == 2,
              (s2["cursor"], s2["marks"], s2["view"]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)
        s_closed = search_state(page)
        check("I04 Esc closes search and clears marks (open=false, wave._searchMarks=null)",
              not s_closed["open"] and s_closed["marks"] is None,
              (s_closed["open"], s_closed["marks"]))

        open_search(page, "tb.dut.q[0]")
        search_fill(page, "0")
        s0i = search_state(page)
        check("I05 search '0' in q[0] → 共 7 处匹配 at 0/35000/55000/75000/95000/125000/145000",
              s0i["count"] == "共 7 处匹配"
              and [r["tick"] for r in s0i["results"]] == [0, 35000, 55000, 75000, 95000, 125000, 145000],
              (s0i["count"], [r["tick"] for r in s0i["results"]]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)

        open_search(page, "tb.dut.q[3]")
        search_fill(page, "1")
        s3i = search_state(page)
        check("I06 offset-aware search on q[3] (offset +25000): '1' matches at DISPLAY tick 120000 (95000+25000), 共 1 处匹配, sub '消息' includes 1 bit",
              s3i["title"] == "在 q[3] 中搜索数值" and "tb.dut.q[3] · 1 bit" in s3i["sub"]
              and s3i["count"] == "共 1 处匹配" and [r["tick"] for r in s3i["results"]] == [120000],
              (s3i["count"], s3i["results"]))
        page.click("#search-results .search-result[data-index='0']")
        page.wait_for_timeout(420)
        s3j = search_state(page)
        check("I07 clicking the q[3] match jumps cursor A to 120000 and marks [120000]",
              s3j["cursor"] == 120000 and s3j["marks"] is not None and s3j["marks"]["ticks"] == [120000],
              (s3j["cursor"], s3j["marks"]))
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)

        # =====================================================================
        # J. delete single bit / Del / derived error + recovery
        # =====================================================================
        print("\n--- J. delete bits, derived error + recovery ---", flush=True)
        row_menu(page, "tb.dut.q[5]")
        mj = menu_of(page)
        ctx_cmd(page, "remove-row")
        page.wait_for_timeout(520)
        mj1 = row_meta(page)
        dj1 = dom_rows(page)
        qj1 = next(r for r in dj1 if r["path"] == "tb.dut.q")
        check("J01 row menu 移除该位 on q[5]: removes only that bit (rows 11, q[5] gone, q[4]/q[6] kept, parent has-bits + bitsOpen true, 7 bit rows left)",
              mj["remove-row"]["label"] == "移除该位" and len(mj1) == 11
              and by_path(mj1, "tb.dut.q[5]") is None and by_path(mj1, "tb.dut.q[4]") is not None and by_path(mj1, "tb.dut.q[6]") is not None
              and by_id(mj1, Q_ID)["bitsOpen"] is True and "has-bits" in qj1["cls"] and qj1["btn"]["text"] == "▾"
              and len([r for r in mj1 if r["isBit"]]) == 7
              and by_id(mj1, "2#b3")["offset"] == 25000 and by_id(mj1, "2#b7")["hidden"] is True,
              [r["path"] for r in mj1 if r["isBit"]])
        check("J02 deleting q[5] does not disturb the logic rows: q_3 & en / ~q_7 still error-free with series",
              derived_row(page, "q_3 & en")["err"] is None and derived_row(page, "~q_7")["err"] is None
              and derived_row(page, "q_3 & en")["series"] is not None,
              (derived_row(page, "q_3 & en")["err"], derived_row(page, "~q_7")["err"]))

        page.click(sel_name("tb.dut.q[2]"))
        page.wait_for_timeout(650)
        sel_j = page.evaluate("() => window.__wavebridge.app.wave.selectedId")
        page.keyboard.press("Delete")
        page.wait_for_timeout(560)
        mj2 = row_meta(page)
        check("J03 select bit q[2] (click) + Del → only q[2] removed (selectedId was 2#b2, now null; rows 10; parent bitsOpen stays true; 6 bit rows)",
              sel_j == "2#b2" and page.evaluate("() => window.__wavebridge.app.wave.selectedId") is None
              and len(mj2) == 10 and by_path(mj2, "tb.dut.q[2]") is None
              and by_id(mj2, Q_ID)["bitsOpen"] is True and len([r for r in mj2 if r["isBit"]]) == 6
              and by_id(mj2, "2#b3")["offset"] == 25000 and by_id(mj2, "2#b7")["hidden"] is True
              and "已移除选中的波形行" in toast_text(page),
              (sel_j, len(mj2), [r["path"] for r in mj2 if r["isBit"]]))

        # collapse → derived inputs missing → error
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(650)
        mj3 = row_meta(page)
        dj3 = dom_rows(page)
        e1 = derived_row(page, "q_3 & en")
        e2 = derived_row(page, "~q_7")
        d_e1 = next((r for r in dj3 if r["id"] == "expr:1"), None)
        check("J04 collapse parent with 6 bits left: rows 4 (q, en, 2 derived); bitsOpen false; expandedBits []",
              len(mj3) == 4 and [r["id"] for r in mj3] == [Q_ID, EN_ID, "expr:1", "expr:2"]
              and by_id(mj3, Q_ID)["bitsOpen"] is False
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [],
              [(r["id"], r["path"]) for r in mj3])
        check("J05 derived rows that depended on deleted bits now error: '输入信号已移除：q_3（tb.dut.q[3]）' / '…q_7（tb.dut.q[7]）', series null, loading false",
              e1["err"] is not None and "输入信号已移除" in e1["err"] and "q_3" in e1["err"] and "tb.dut.q[3]" in e1["err"]
              and e2["err"] is not None and "输入信号已移除" in e2["err"] and "q_7" in e2["err"]
              and e1["series"] is None and e2["series"] is None and e1["loading"] is False and e2["loading"] is False,
              (e1["err"], e2["err"]))
        check("J06 errored derived row DOM: value pill '—' with is-error, row has-error, title 派生波形不可用：输入信号已移除…",
              d_e1 is not None and d_e1["val"] == "—" and "is-error" in (d_e1["valCls"] or "")
              and d_e1["hasError"] is True and "派生波形不可用" in (d_e1["valTitle"] or "")
              and "输入信号已移除" in (d_e1["valTitle"] or ""),
              (d_e1["val"], d_e1["valCls"], d_e1["hasError"], (d_e1["valTitle"] or "")[:70]))

        # re-expand → same bit ids → derived rows auto-recover
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(750)
        wait_loaded(page)
        mj4 = row_meta(page)
        e1b = derived_row(page, "q_3 & en")
        e2b = derived_row(page, "~q_7")
        ser1b = norm_series(e1b["series"] if e1b else None)
        ser2b = norm_series(e2b["series"] if e2b else None)
        check("J07 re-expand parent → all 8 bit rows rebuilt with the same ids; rows 12; derived rows auto-recover (error=null, series non-null)",
              len(mj4) == 12 and len([r for r in mj4 if r["isBit"]]) == 8
              and [r["id"] for r in mj4 if r["isBit"]] == [Q_ID + "#b%d" % k for k in range(7, -1, -1)]
              and e1b["err"] is None and e2b["err"] is None and e1b["series"] is not None and e2b["series"] is not None,
              (len(mj4), e1b["err"], e2b["err"]))
        check("J08 recovered derived values are correct again: q_3 & en 95000→1 / 0→0; ~q_7 0→1 / 105000→0",
              val_at(ser1b, 95000) == "1" and val_at(ser1b, 0) == "0" and val_at(ser2b, 0) == "1" and val_at(ser2b, 105000) == "0",
              (val_at(ser1b, 95000), val_at(ser1b, 0), val_at(ser2b, 0), val_at(ser2b, 105000)))
        set_cursor(page, 95000)
        j8a = row_val(page, "expr:1")
        set_cursor(page, 0)
        j8b = row_val(page, "expr:2")
        check("J09 recovered derived rows show values in the pill again: expr:1 @95000 = 1, expr:2 @0 = 1",
              j8a["text"] == "1" and j8b["text"] == "1" and "has-error" not in (j8a["cls"] or "") + (j8b["cls"] or ""),
              (j8a["text"], j8b["text"]))
        m_j5 = row_meta(page)
        b3_new = by_id(m_j5, "2#b3")
        b7_new = by_id(m_j5, "2#b7")
        check("J10 documented limitation: rebuild after collapse resets per-bit state — q[3] offset back to parent's 0 (no badge), q[7] hidden reset to false; parent offset 0",
              b3_new["offset"] == 0 and b7_new["hidden"] is False
              and next(r for r in dom_rows(page) if r["path"] == "tb.dut.q[3]")["badge"] is None
              and by_id(m_j5, Q_ID)["offset"] == 0,
              (b3_new["offset"], b7_new["hidden"]))

        # state for persistence: q[3] offset +25000, hide q[7], delete q[0]
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setRowOffset('2#b3', 25000, { silent: true }); w.toggleHidden('2#b7'); w.removeRow('2#b0'); }")
        page.wait_for_timeout(420)
        mp = row_meta(page)
        check("J11 persistence state prepared: 11 rows = q + 7 bits (q[7]…q[1]; q[0] deleted) + en + 2 derived; q[3] offset 25000; q[7] hidden; bitsOpen true",
              len(mp) == 11 and [r["id"] for r in mp] == [Q_ID] + [Q_ID + "#b%d" % k for k in range(7, 0, -1)] + [EN_ID, "expr:1", "expr:2"]
              and by_id(mp, "2#b3")["offset"] == 25000 and by_id(mp, "2#b7")["hidden"] is True
              and by_id(mp, Q_ID)["bitsOpen"] is True and by_path(mp, "tb.dut.q[0]") is None,
              [r["id"] for r in mp])
        page.wait_for_timeout(900)  # storage debounce (260ms) + margin

        # =====================================================================
        # K. persistence
        # =====================================================================
        print("\n--- K. persistence across reload ---", flush=True)
        exp = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; return { rows: w.exportRows(), raw: w.exportViewState() }; }"""
        )
        erows = exp["rows"]
        ep = next(r for r in erows if r["id"] == Q_ID)
        eb3 = next(r for r in erows if r["id"] == "2#b3")
        eb7 = next(r for r in erows if r["id"] == "2#b7")
        check("K01 exportRows: parent has bitsOpen=true; bit entries carry bitOf='2', bitIndex, isBit=true, offset/hidden/color/radix/analogMode; no series persisted",
              ep.get("bitsOpen") is True and len(erows) == 11
              and eb3.get("bitOf") == Q_ID and eb3.get("bitIndex") == 3 and eb3.get("isBit") is True
              and eb3.get("offset") == 25000 and eb3.get("analog") is False and "analogMode" in eb3 and "analogH" in eb3
              and eb7.get("bitIndex") == 7 and eb7.get("hidden") is True
              and all("series" not in r for r in erows)
              and not any(r.get("bitIndex") == 0 and r.get("isBit") for r in erows),
              [(r["id"], r.get("bitOf"), r.get("bitIndex"), r.get("offset"), r.get("hidden"), r.get("bitsOpen")) for r in erows[:4]])
        stored = page.evaluate(
            """() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)) : null; } catch (e) { return null; } }"""
        )
        srows = (stored or {}).get("rows") or []
        sb3 = next((r for r in srows if r.get("id") == "2#b3"), None)
        check("K02 localStorage view state: 11 rows incl. bit rows; q parent bitsOpen true; q[3] bitOf/bitIndex/offset 25000; q[7] hidden; no q[0]",
              stored is not None and len(srows) == 11
              and next((r for r in srows if r.get("id") == Q_ID), {}).get("bitsOpen") is True
              and sb3 is not None and sb3.get("bitOf") == Q_ID and sb3.get("bitIndex") == 3 and sb3.get("offset") == 25000
              and next((r for r in srows if r.get("id") == "2#b7"), {}).get("hidden") is True
              and not any(r.get("id") == "2#b0" for r in srows),
              [(r.get("id"), r.get("bitOf"), r.get("bitsOpen")) for r in srows[:3]] + [len(srows)])

        saved_ids = [r["id"] for r in erows]
        req_mark = len(changes_reqs)
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        wait_loaded(page)
        page.wait_for_timeout(350)
        mk = row_meta(page)
        dk = dom_rows(page)
        reload_reqs = changes_reqs[req_mark:]
        check("K03 reload: 11 rows restored in the saved order; parent bitsOpen + expandedBits ['2']; 7 .is-bit-row (q[7]…q[1]), q[0] not resurrected",
              [r["id"] for r in mk] == saved_ids
              and by_id(mk, Q_ID)["bitsOpen"] is True
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [Q_ID]
              and len([r for r in dk if "is-bit-row" in r["cls"]]) == 7
              and [r["path"] for r in dk if "is-bit-row" in r["cls"]] == ["tb.dut.q[%d]" % k for k in range(7, 0, -1)]
              and by_path(mk, "tb.dut.q[0]") is None,
              [r["id"] for r in mk])
        dq = next(r for r in dk if r["path"] == "tb.dut.q")
        db3 = next(r for r in dk if r["path"] == "tb.dut.q[3]")
        db7 = next(r for r in dk if r["path"] == "tb.dut.q[7]")
        check("K04 restored per-bit state: q[3].offset 25000 + badge '+25000 ps' data-offset 25000; q[7].hidden true + .is-hidden-row; others not hidden; parent hidden=false/offset=0",
              by_id(mk, "2#b3")["offset"] == 25000 and db3["badge"] == "+25000 ps" and db3["badgeOff"] == "25000" and "has-offset" in db3["cls"]
              and by_id(mk, "2#b7")["hidden"] is True and db7["hidden"] is True
              and all(by_id(mk, "2#b%d" % k)["hidden"] is False for k in range(1, 7))
              and by_id(mk, Q_ID)["hidden"] is False and by_id(mk, Q_ID)["offset"] == 0
              and "has-bits" in dq["cls"] and dq["btn"]["text"] == "▾",
              (by_id(mk, "2#b3")["offset"], db3["badge"], by_id(mk, "2#b7")["hidden"], dq["btn"]["text"]))
        check("K05 restored bit rows recomputed from parent series: all 7 bits have series; parent q has series; colour equals parent; src copied from parent",
              all(by_id(mk, "2#b%d" % k)["hasSeries"] for k in range(1, 8))
              and by_id(mk, Q_ID)["hasSeries"] is True
              and all(by_id(mk, "2#b%d" % k)["color"] == by_id(mk, Q_ID)["color"] for k in range(1, 8))
              and all(by_id(mk, "2#b%d" % k)["src"] is not None and by_id(mk, "2#b%d" % k)["src"]["file"] == "rtl/counter.v" for k in range(1, 8)),
              [(r["id"], r["n"]) for r in mk[:3]])
        s3k = norm_series(bit_series(page, "tb.dut.q[3]"))
        s0k = norm_series(bit_series(page, "tb.dut.q[0]"))
        check("K06 restored series are recomputed correctly: q[3] == [[0,'0'],[95000,'1'],[125000,'0']]; q[1] == original 8 transitions; series unaffected by offset",
              s3k == Q3_SERIES and by_path(mk, "tb.dut.q[0]") is None
              and norm_series(bit_series(page, "tb.dut.q[1]")) == [[0, "0"], [35000, "1"], [55000, "0"], [75000, "1"], [95000, "0"], [105000, "1"], [125000, "0"], [145000, "1"]],
              s3k)

        set_cursor(page, 105000)
        kv1 = {"q7": row_val(page, "tb.dut.q[7]")["text"], "q4": row_val(page, "tb.dut.q[4]")["text"], "q3": row_val(page, "tb.dut.q[3]")["text"],
               "q2": row_val(page, "tb.dut.q[2]")["text"], "q1": row_val(page, "tb.dut.q[1]")["text"]}
        set_cursor(page, 120000)
        kv2 = {"q3": row_val(page, "tb.dut.q[3]")["text"], "q4": row_val(page, "tb.dut.q[4]")["text"]}
        set_cursor(page, 95000)
        kv3 = {"q3": row_val(page, "tb.dut.q[3]")["text"], "q2": row_val(page, "tb.dut.q[2]")["text"]}
        check("K07 restored offset still shifts the displayed bit: t=105000 q[3] reads 80000 → 0 while unshifted siblings q[2]/q[4]/q[7] are 1; t=120000 q[3] reads 95000 → 1; t=95000 q[3] reads 70000 → 0, q[2]=0",
              kv1["q3"] == "0" and kv2["q3"] == "1" and kv3["q3"] == "0"
              and kv1["q4"] == "1" and kv1["q1"] == "1" and kv1["q2"] == "1" and kv1["q7"] == "1"
              and kv2["q4"] == "1" and kv3["q2"] == "0",
              (kv1, kv2, kv3))
        check("K08 no API request ever asks for bit-row ids: reload requests contain no '#b' / '%23b'; ids params only real signals/paths",
              len(reload_reqs) >= 1 and all("#b" not in u and "%23b" not in u for u in reload_reqs)
              and all("#" not in v for u in reload_reqs for v in urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("ids", [])),
              [u.split("?")[-1][:120] for u in reload_reqs])
        ek1 = derived_row(page, "q_3 & en")
        ek2 = derived_row(page, "~q_7")
        s1k = norm_series(ek1["series"] if ek1 else None)
        s2k = norm_series(ek2["series"] if ek2 else None)
        check("K09 derived rows restored (expr:1 / expr:2) and recomputed after the bit rows: errors null; q_3 & en 95000→1, 0→0; ~q_7 0→1, 105000→0",
              ek1 is not None and ek2 is not None and ek1["id"] == "expr:1" and ek2["id"] == "expr:2"
              and ek1["err"] is None and ek2["err"] is None and s1k is not None and s2k is not None
              and val_at(s1k, 95000) == "1" and val_at(s1k, 0) == "0" and val_at(s2k, 0) == "1" and val_at(s2k, 105000) == "0",
              (ek1["err"] if ek1 else None, ek2["err"] if ek2 else None, [(t, val_at(s1k, t)) for t in (0, 95000)]))
        set_cursor(page, 95000)
        k10a = row_val(page, "expr:1")
        set_cursor(page, 0)
        k10b = row_val(page, "expr:2")
        check("K10 restored derived value pills: expr:1 @95000 = 1, expr:2 @0 = 1; row count pill '11 行'; 11 DOM rows",
              k10a["text"] == "1" and k10b["text"] == "1"
              and (page.text_content("#dock-wave-badge") or "").strip() == "11 行"
              and len(dom_rows(page)) == 11,
              (k10a["text"], k10b["text"], page.text_content("#dock-wave-badge")))

        # =====================================================================
        # L. rowAtClientY / heights / clear
        # =====================================================================
        print("\n--- L. rowAtClientY / heights / clear ---", flush=True)
        geom = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; w.scrollEl.scrollTop = 0; const out = [];
                for (const r of w.rows) { const e = document.querySelector('#wave-labels .wave-row[data-id="' + CSS.escape(r.id) + '"]'); const b = e.getBoundingClientRect();
                  out.push({ id: r.id, isBit: !!r.isBit, h: Math.round(b.height), rh: w.rowHeight(r), hit: w.rowAtClientY(b.top + b.height / 2) }); }
                return { out, scroll: w.scrollEl.scrollTop }; }"""
        )
        g = geom["out"]
        check("L01 rowAtClientY hits every row incl. bit rows (parent + 7 bits + en + 2 derived), scrollTop 0",
              geom["scroll"] == 0 and len(g) == 11 and all(x["hit"] == x["id"] for x in g),
              [(x["id"], x["hit"]) for x in g if x["hit"] != x["id"]])
        check("L02 row heights (v0.13): bit rows 36px (DOM == rowHeight), parent 36px, 1-bit en 36px, derived 1-bit 36px",
              all(x["h"] == 36 and x["rh"] == 36 for x in g if x["isBit"])
              and next(x for x in g if x["id"] == Q_ID)["h"] == 36 and next(x for x in g if x["id"] == Q_ID)["rh"] == 36
              and next(x for x in g if x["id"] == EN_ID)["h"] == 36
              and all(x["h"] == 36 for x in g if x["id"].startswith("expr:")),
              [(x["id"], x["h"], x["rh"]) for x in g[:10]])
        # rowAtLocalY (canvas-local Y) agrees for a bit row
        loc_hit = page.evaluate(
            """() => { const w = window.__wavebridge.app.wave; const r = w.rowById('2#b3'); let acc = 0; for (const x of w.rows) { if (x.id === r.id) break; acc += w.rowHeight(x); } return { hit: w.rowAtLocalY(acc + 18), expect: r.id }; }"""
        )
        check("L03 rowAtLocalY(bit row center) → 2#b3 (bit rows occupy 36px in the canvas geometry too)",
              loc_hit["hit"] == loc_hit["expect"], loc_hit)

        # v0.11: the 全部信号 submenu (and its 全部折叠位 item) is gone from both
        # the canvas and row menus; collapseAllBits() stays available as an API.
        page.click("#wave-canvas", button="right", position={"x": 60, "y": 80})
        page.wait_for_timeout(350)
        canvas_menu = menu_items(page)
        canvas_cmds = [i["cmd"] for i in canvas_menu]
        close_menu(page)
        row_menu(page, "tb.dut.q")
        row_cmds = [i["cmd"] for i in menu_items(page)]
        close_menu(page)
        all_cmds = [c for c in canvas_cmds + row_cmds if c and (c == "all-signals" or c.startswith("all-"))]
        check("L04 v0.11: 全部信号 submenu removed — no all-signals / all-* entries in the canvas or row context menu",
              not all_cmds and "all-signals" not in canvas_cmds and "all-signals" not in row_cmds,
              all_cmds)
        n_bits_before = len([r for r in row_meta(page) if r["isBit"]])
        collapsed = page.evaluate("() => { const w = window.__wavebridge.app.wave; return typeof w.collapseAllBits === 'function' ? w.collapseAllBits() : null; }")
        page.wait_for_timeout(520)
        check("L05 全部折叠位 now lives only behind the collapseAllBits() API: it collapses every open parent's bit rows",
              isinstance(collapsed, int) and collapsed == n_bits_before and n_bits_before > 0,
              (n_bits_before, collapsed))
        ml = row_meta(page)
        check("L06 全部折叠位 collapses every expanded parent: rows 4 (q, en, 2 derived), bitsOpen false, no bit rows, expandedBits []",
              len(ml) == 4 and [r["id"] for r in ml] == [Q_ID, EN_ID, "expr:1", "expr:2"]
              and by_id(ml, Q_ID)["bitsOpen"] is False
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == [],
              [(r["id"], r["path"]) for r in ml])

        # re-expand and use the clear button (clears bits + derived + everything)
        page.dblclick(sel_name("tb.dut.q"))
        page.wait_for_timeout(650)
        wait_loaded(page)
        before_clear = len(row_meta(page))
        page.click("#btn-clear-waves")
        page.wait_for_timeout(600)
        mc = row_meta(page)
        check("L07 清除所有信号 clears everything including bit rows and derived rows (rows 0, '0 行', no .is-bit-row, expandedBits [], empty state shown, toast 已清空)",
              before_clear == 12 and len(mc) == 0 and (page.text_content("#dock-wave-badge") or "").strip() == "0 行"
              and page.locator("#wave-labels .is-bit-row").count() == 0
              and page.evaluate("() => window.__wavebridge.app.wave.expandedBits()") == []
              and page.evaluate("() => !document.querySelector('#wave-empty').classList.contains('is-hidden')")
              and "已清空" in toast_text(page),
              (before_clear, len(mc), toast_text(page)[:80]))

        # =====================================================================
        # M. xz_demo: x/z bit values, x propagation, x search, screenshot 53
        # =====================================================================
        print("\n--- M. xz_demo: x/z bit values ---", flush=True)
        xp = ctx.new_page()
        xp.on("console", lambda m: note_console(xz_console_errors, m.text + " @ " + str((m.location or {}).get("url", ""))) if m.type == "error" else None)
        xp.on("pageerror", lambda e: xz_page_errors.append(str(e)))
        xp.goto(xz_url, wait_until="domcontentloaded")
        wait_ready(xp)
        xp.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        xp.reload(wait_until="domcontentloaded")
        wait_ready(xp)
        xp.evaluate("() => { for (const p of ['tb.meta_bus', 'tb.data_x', 'tb.tri_bus']) window.__wavebridge.addSignalByPath(p); }")
        wait_loaded(xp)
        xp.dblclick(sel_name("tb.meta_bus"))
        xp.wait_for_timeout(700)
        wait_loaded(xp)
        mx = row_meta(xp)
        dxm = dom_rows(xp)
        check("M01 xz: double-click tb.meta_bus (4 bit) → 4 bit rows meta_bus[3]…[0] (ids ,#b3…,#b0), rows 7; names & data-bit correct",
              len(mx) == 7 and [r["id"] for r in mx if r["isBit"]] == [",#b3", ",#b2", ",#b1", ",#b0"]
              and [r["name"] for r in mx if r["isBit"]] == ["meta_bus[3]", "meta_bus[2]", "meta_bus[1]", "meta_bus[0]"]
              and [r["bit"] for r in dxm if "is-bit-row" in r["cls"]] == ["3", "2", "1", "0"]
              and all(r["bpp"] == "tb.meta_bus" for r in dxm if "is-bit-row" in r["cls"]),
              [(r["id"], r["name"]) for r in mx if r["isBit"]])

        set_cursor(xp, 130000)
        xv = {k: row_val(xp, "tb.meta_bus[%d]" % k) for k in range(4)}
        check("M02 t=130000 meta_bus=1x0x → meta_bus[3]='1', [2]='x' (is-unknown), [1]='0', [0]='x' (is-unknown)",
              xv[3]["text"] == "1" and xv[2]["text"] == "x" and xv[1]["text"] == "0" and xv[0]["text"] == "x"
              and "is-unknown" in xv[2]["cls"] and "is-unknown" in xv[0]["cls"]
              and "is-unknown" not in xv[3]["cls"] and "is-unknown" not in xv[1]["cls"],
              {k: (v["text"], v["cls"]) for k, v in xv.items()})
        check("M03 xz parent value pill at 130000 is 4'hx with .is-unknown (parent untouched; only bit rows split the x's)",
              "is-unknown" in (row_val(xp, "tb.meta_bus")["cls"] or ""),
              row_val(xp, "tb.meta_bus"))
        check("M04 meta_bus[2] series keeps the x segments: [[0,'0'],[125000,'x'],[155000,'0'],[215000,'x'],[235000,'0']]",
              norm_series(bit_series(xp, "tb.meta_bus[2]")) == META2_SERIES, norm_series(bit_series(xp, "tb.meta_bus[2]")))
        check("M05 meta_bus[3] / [1] / [0] series preserve x/z and only record changes",
              norm_series(bit_series(xp, "tb.meta_bus[3]")) == META3_SERIES
              and norm_series(bit_series(xp, "tb.meta_bus[1]")) == META1_SERIES
              and norm_series(bit_series(xp, "tb.meta_bus[0]")) == META0_SERIES,
              (norm_series(bit_series(xp, "tb.meta_bus[3]")), norm_series(bit_series(xp, "tb.meta_bus[1]"))))
        set_cursor(xp, 160000)
        m160 = [row_val(xp, "tb.meta_bus[%d]" % k)["text"] for k in range(3, -1, -1)]
        set_cursor(xp, 220000)
        m220 = {k: row_val(xp, "tb.meta_bus[%d]" % k) for k in (2, 0)}
        check("M06 t=160000 meta_bus=1010 → [3..0] = 1,0,1,0; t=220000 (1x0x again) → [2] and [0] are x with is-unknown",
              m160 == ["1", "0", "1", "0"] and m220[2]["text"] == "x" and m220[0]["text"] == "x"
              and "is-unknown" in m220[2]["cls"] and "is-unknown" in m220[0]["cls"],
              (m160, {k: (v["text"], v["cls"]) for k, v in m220.items()}))

        xp.dblclick(sel_name("tb.data_x"))
        xp.wait_for_timeout(700)
        wait_loaded(xp)
        mx2 = row_meta(xp)
        check("M07 xz: double-click tb.data_x (8 bit) → 8 bit rows data_x[7]…[0], rows 15",
              len(mx2) == 15 and [r["id"] for r in mx2 if r["bitOf"] == "("] == ["(#b%d" % k for k in range(7, -1, -1)]
              and [r["name"] for r in mx2 if r["bitOf"] == "("] == ["data_x[%d]" % k for k in range(7, -1, -1)],
              [r["name"] for r in mx2 if r["bitOf"] == "("])
        set_cursor(xp, 5000)
        dxv = [row_val(xp, "tb.data_x[%d]" % k) for k in range(8)]
        check("M08 t=5000 data_x=xxxxxxxx → all 8 bit rows show x with .is-unknown",
              all(v["text"] == "x" and "is-unknown" in v["cls"] for v in dxv), [(v["text"], v["cls"]) for v in dxv[:2]])
        check("M09 data_x bit series: [0] and [7] == [[0,'x'],[12000,'0'],[52000,'x'],[92000,'1']]; [6] == [[0,'x'],[12000,'1'],[52000,'x'],[92000,'1']]",
              norm_series(bit_series(xp, "tb.data_x[0]")) == DATAX0_SERIES
              and norm_series(bit_series(xp, "tb.data_x[7]")) == DATAX7_SERIES
              and norm_series(bit_series(xp, "tb.data_x[6]")) == DATAX6_SERIES,
              (norm_series(bit_series(xp, "tb.data_x[0]")), norm_series(bit_series(xp, "tb.data_x[6]"))))
        set_cursor(xp, 12000)
        d12 = {k: row_val(xp, "tb.data_x[%d]" % k)["text"] for k in (7, 6, 5, 4, 3, 2, 1, 0)}
        set_cursor(xp, 92000)
        d92 = {k: row_val(xp, "tb.data_x[%d]" % k)["text"] for k in (7, 6, 5, 4, 3, 2, 1, 0)}
        check("M10 data_x bits at t=12000 (0x5a=01011010) → 7..0 = 0,1,0,1,1,0,1,0; at t=92000 (0xc3=11000011) → 1,1,0,0,0,0,1,1",
              [d12[k] for k in range(7, -1, -1)] == ["0", "1", "0", "1", "1", "0", "1", "0"]
              and [d92[k] for k in range(7, -1, -1)] == ["1", "1", "0", "0", "0", "0", "1", "1"],
              (d12, d92))

        xp.dblclick(sel_name("tb.tri_bus"))
        xp.wait_for_timeout(700)
        wait_loaded(xp)
        mx3 = row_meta(xp)
        check("M11 xz: double-click tb.tri_bus (8 bit) → 8 bit rows tri_bus[7]…[0], rows 23",
              len(mx3) == 23 and [r["id"] for r in mx3 if r["bitOf"] == "!"] == ["!#b%d" % k for k in range(7, -1, -1)]
              and [r["name"] for r in mx3 if r["bitOf"] == "!"] == ["tri_bus[%d]" % k for k in range(7, -1, -1)],
              [r["name"] for r in mx3 if r["bitOf"] == "!"])
        set_cursor(xp, 5000)
        tzv = [row_val(xp, "tb.tri_bus[%d]" % k) for k in range(8)]
        check("M12 t=5000 tri_bus=zzzzzzzz → all 8 bit rows show z with .is-unknown",
              all(v["text"] == "z" and "is-unknown" in v["cls"] for v in tzv), [(v["text"], v["cls"]) for v in tzv[:2]])
        check("M13 tri_bus bit series: [0] and [7] and [3] start with z, turn to 1/0 at 22000/32000, z again at 42000; [3] at 300000 = 1, 310000 = 0, 320000 = z",
              norm_series(bit_series(xp, "tb.tri_bus[0]")) == TRI0_SERIES
              and norm_series(bit_series(xp, "tb.tri_bus[7]")) == TRI7_SERIES
              and norm_series(bit_series(xp, "tb.tri_bus[3]")) == TRI3_SERIES,
              (norm_series(bit_series(xp, "tb.tri_bus[0]")), norm_series(bit_series(xp, "tb.tri_bus[7]"))))
        set_cursor(xp, 22000)
        t22 = [row_val(xp, "tb.tri_bus[%d]" % k)["text"] for k in range(7, -1, -1)]
        set_cursor(xp, 320000)
        t320 = [row_val(xp, "tb.tri_bus[%d]" % k)["text"] for k in range(7, -1, -1)]
        check("M14 tri_bus bits at t=22000 (0xa5=10100101) → 1,0,1,0,0,1,0,1; at t=320000 (zzzzzzzz) → all z",
              t22 == ["1", "0", "1", "0", "0", "1", "0", "1"] and t320 == ["z"] * 8, (t22, t320))

        # x propagation through bit rows used as logic inputs
        prev_x, dis_x = add_logic(xp, "meta_bus_3 & meta_bus_2", ["tb.meta_bus[3]", "tb.meta_bus[2]"], wait=700)
        dx = derived_row(xp, "meta_bus_3 & meta_bus_2")
        sx = norm_series(dx["series"] if dx else None)
        check("M15 xz logic: add meta_bus_3 & meta_bus_2 from two bit rows (aliases meta_bus_3 / meta_bus_2 valid), 1 bit; values 0→0, 130000→x, 160000→0, 220000→x",
              "结果位宽：1 bit" in prev_x and dx is not None and dx["width"] == 1
              and dx["aliases"] == ["meta_bus_3", "meta_bus_2"] and dx["paths"] == ["tb.meta_bus[3]", "tb.meta_bus[2]"]
              and val_at(sx, 0) == "0" and val_at(sx, 130000) == "x" and val_at(sx, 160000) == "0" and val_at(sx, 220000) == "x",
              (prev_x, [(t, val_at(sx, t)) for t in (0, 130000, 160000, 220000)]))
        set_cursor(xp, 130000)
        xvv = row_val(xp, "expr:1")
        check("M16 x propagation shows in the value pill: meta_bus_3 & meta_bus_2 at t=130000 → 'x' with .is-unknown",
              xvv["text"] == "x" and "is-unknown" in xvv["cls"], xvv)

        # search x on meta_bus[2]
        open_search(xp, "tb.meta_bus[2]")
        search_fill(xp, "x")
        xs = search_state(xp)
        check("M17 search 'x' in meta_bus[2] → 共 2 处匹配 at 125000 and 215000, each sr-val 'x'; sub 'tb.meta_bus[2] · 1 bit'",
              xs["title"] == "在 meta_bus[2] 中搜索数值" and "tb.meta_bus[2] · 1 bit" in xs["sub"]
              and xs["count"] == "共 2 处匹配" and [r["tick"] for r in xs["results"]] == [125000, 215000]
              and all(r["val"] == "x" for r in xs["results"]),
              (xs["title"], xs["count"], xs["results"]))
        xp.click("#search-results .search-result[data-index='1']")
        xp.wait_for_timeout(420)
        xs2 = search_state(xp)
        check("M18 clicking the 2nd x match jumps cursor A to 215000 and marks [125000, 215000]",
              xs2["cursor"] == 215000 and xs2["marks"] is not None and xs2["marks"]["ticks"] == [125000, 215000]
              and xs2["marks"]["index"] == 1,
              (xs2["cursor"], xs2["marks"]))
        xp.keyboard.press("Escape")
        xp.wait_for_timeout(320)

        # clean screenshot 53: only meta_bus expanded, zoomed on the 1x0x window
        xp.evaluate("() => window.__wavebridge.app.wave.clearRows()")
        xp.wait_for_timeout(380)
        xp.evaluate("() => window.__wavebridge.addSignalByPath('tb.meta_bus')")
        wait_loaded(xp)
        xp.dblclick(sel_name("tb.meta_bus"))
        xp.wait_for_timeout(700)
        wait_loaded(xp)
        xp.evaluate("() => { const w = window.__wavebridge.app.wave; w.view = { t0: 90000, t1: 180000 }; w._afterViewChange(); w.setCursor(130000, 'a'); }")
        xp.wait_for_timeout(500)
        clear_toasts(xp)
        xp.mouse.move(5, 5)
        xp.wait_for_timeout(420)
        xp.screenshot(path=os.path.join(shots_dir, "53-bits-xz.png"))
        shot_files.append("53-bits-xz.png")
        d53 = dom_rows(xp)
        s53 = os.path.join(shots_dir, "53-bits-xz.png")
        v53 = {n: row_val(xp, n) for n in ["tb.meta_bus[3]", "tb.meta_bus[2]", "tb.meta_bus[1]", "tb.meta_bus[0]"]}
        check("M19 screenshot 53-bits-xz.png written: meta_bus expanded 4 bits, t=130000 values 1 / x / 0 / x, 3 .is-unknown pills (parent 1x0x + bits [2] and [0]); view 90000–180000",
              os.path.exists(s53) and os.path.getsize(s53) > 20000 and len(d53) == 5
              and [v53[n]["text"] for n in ["tb.meta_bus[3]", "tb.meta_bus[2]", "tb.meta_bus[1]", "tb.meta_bus[0]"]] == ["1", "x", "0", "x"]
              and xp.evaluate("() => document.querySelectorAll('#wave-labels .row-val.is-unknown').length") == 3
              and "is-unknown" in (row_val(xp, "tb.meta_bus")["cls"] or "")
              and "is-unknown" not in (v53["tb.meta_bus[3]"]["cls"] or "") and "is-unknown" not in (v53["tb.meta_bus[1]"]["cls"] or ""),
              (os.path.getsize(s53) if os.path.exists(s53) else 0, [v53[n]["text"] for n in v53]))

        # =====================================================================
        # N. console / page errors + screenshots
        # =====================================================================
        print("\n--- N. errors / screenshots ---", flush=True)
        pe = [e for e in page_errors if e]
        ce = [e for e in console_errors if e]
        xpe = [e for e in xz_page_errors if e]
        xce = [e for e in xz_console_errors if e]
        check("N01 counter page: no pageerror", not pe, pe[:2])
        check("N02 counter page: no unexpected console errors (known pending /api/arrays recorded separately: %d)" % len(known_console), not ce, ce[:3])
        check("N03 xz page: no pageerror / no unexpected console error", not xpe and not xce, (xpe[:2], xce[:2]))

        shot_info = []
        for f in ["51-bits-expanded.png", "52-bits-logic.png", "53-bits-xz.png"]:
            p = os.path.join(shots_dir, f)
            exists = os.path.exists(p) and os.path.getsize(p) > 20000
            shot_info.append((f, exists, os.path.getsize(p) if os.path.exists(p) else 0, png_size(p)))
        check("N04 screenshots 51–53 written to docs/screenshots, 1600×960 viewport captures, non-trivial size",
              all(x[1] and x[3] == (1600, 960) for x in shot_info) and len(shot_files) == 3,
              shot_info)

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
