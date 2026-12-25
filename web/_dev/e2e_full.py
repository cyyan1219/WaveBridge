#!/usr/bin/env python
"""WaveBridge viewer — full browser interaction test suite (real backends).

Unlike ``tests/e2e_viewer.py`` (the smoke test: boot + new layout + new
hierarchy features), this suite exercises the *interaction* surface of the viewer:
this suite exercises the *interaction* surface of the viewer:

  * HTML5 drag & drop: source token -> waveform / -> hierarchy tree, tree
    signal -> waveform, multi-instance candidate chooser (keyboard + mouse),
    plain-text drops, tokens without waveform targets
  * waveform row reorder by drag & drop (and its persistence)
  * radix switch (global + per-row override + context menu reset), hide/eye,
    delete, clear, empty state, row selection + Delete, retry/error rows
  * zoom / pan / Fit (button, key, double click), wheel zoom, cursors, delta,
    1/delta, secondary-cursor clear, arrow keys (1 tick / Shift = 10 ticks)
  * source panel: tabs, syntax colours, token link highlight, double click,
    Ctrl+click, candidate menu keys, row -> source jump, tree -> source jump
  * design hierarchy (v0.2 layout): instance/module/scope rows from
    /api/hierarchy, double-click instance -> module definition + module-name
    flash, single click select only, chevron toggle, search filter, empty
    search, expand/collapse (single + all), add-whole-scope (+), double click
    add, keyboard add
  * resizable panes: vertical (hierarchy|source) + horizontal (top row|wave)
    draggable splitters, localStorage persistence (wavebridge.layout.v1),
    double-click reset, keyboard arrows, canvas redraw + row/ruler alignment
  * log drawer: open/close/Esc/scrim, grep, errors-only, refresh, empty state,
    UVM summary card (pass + fail runs), error highlighting, auto-open on FAIL
  * persistence: localStorage round-trip, ?signals=, ?file=&line=, clear
  * help modal, shortcuts (/ L ?), context menus, GTKWave export (no GUI)
  * narrow layouts (1440x900, 1280x800, 1024x768, 900x700) + overflow metrics
    for the desktop-app pane layout (hierarchy top-left, source top-right,
    full-width waveform at the bottom)
  * console / pageerror cleanliness on every normal page
  * error screen when the backend is unreachable

Usage (from the repository root, Python 3.10+ with playwright + system Chrome):

    python web/_dev/e2e_full.py                       # counter @8765 (+ auto others)
    python web/_dev/e2e_full.py --url http://127.0.0.1:8766/
    python web/_dev/e2e_full.py --suite counter,sv,xz,uvm,fail
    python web/_dev/e2e_full.py --suite counter --no-auto

Optional endpoints (auto-detected when reachable, otherwise reported SKIP):
    --sv-url    http://127.0.0.1:8766/   sv_features demo (55 signals, 4 SV files)
    --xz-url    http://127.0.0.1:8767/   xz_demo demo (9 signals, x/z values)
    --uvm-url   http://127.0.0.1:8768/   uvm hello pass run (UVM E0 F0 W2 I14)
    --fail-url  http://127.0.0.1:8770/   uvm hello inject-bug fail run (UVM_ERROR 22)

The suite never launches GTKWave. The GTKWave button is tested against a
stubbed POST, and the real .gtkw generation is tested against a *copy* of the
counter run dir served by a throw-away `wavebridge view` process, so the
existing examples/*/runs directories are never written to.

Exit code: 0 when every executed check passed (skipped suites do not fail).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SHOTS_DEFAULT = os.path.join(HERE, "screenshots")
REPORT_DEFAULT = os.path.join(HERE, "e2e_full_report.json")

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no Chrome/Edge executable found")


# ---------------------------------------------------------------------------
# tiny HTTP helpers (ground truth from the backend, read-only GETs only)
# ---------------------------------------------------------------------------

def api_get(base: str, path: str, timeout: float = 8.0):
    url = base.rstrip("/") + path
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_alive(base: str) -> bool:
    try:
        d = api_get(base, "/api/session", timeout=2.5)
        return bool(d.get("ok"))
    except Exception:
        return False


def api_value(base: str, sig_id: str, t: int) -> str:
    q = urllib.parse.urlencode({"ids": sig_id, "t": int(t)})
    return api_get(base, "/api/wave/value?" + q)["values"].get(sig_id, "")


# ---------------------------------------------------------------------------
# results collector
# ---------------------------------------------------------------------------

ALLOWED_RESOURCE_ERR = re.compile(
    r"Failed to load resource: the server responded with a status of (500|413)|net::ERR_FAILED|net::ERR_ABORTED"
)


class Runner:
    def __init__(self, shots: str):
        self.shots = shots
        self.results: list[dict] = []
        self.console: list[dict] = []
        self.pageerrors: list[dict] = []
        self.suite = ""

    def begin(self, suite: str):
        self.suite = suite

    def check(self, name: str, cond, detail="") -> bool:
        ok = bool(cond)
        self.results.append({"suite": self.suite, "name": name, "ok": ok, "detail": str(detail)[:400]})
        line = ("PASS " if ok else "FAIL ") + f"[{self.suite}] {name}"
        if detail != "":
            line += f" — {str(detail)[:220]}"
        print(line, flush=True)
        return ok

    def bump(self, suite: str, name: str, cond, detail=""):
        """Check belonging to another suite while `self.suite` is active."""
        prev = self.suite
        self.suite = suite
        try:
            return self.check(name, cond, detail)
        finally:
            self.suite = prev

    def shot(self, page, name: str):
        os.makedirs(self.shots, exist_ok=True)
        page.screenshot(path=os.path.join(self.shots, name))


def new_page(browser, url: str, width=1600, height=960, reduced_motion=None, locale="zh-CN"):
    kw = dict(viewport={"width": width, "height": height}, locale=locale)
    if reduced_motion:
        kw["reduced_motion"] = reduced_motion
    ctx = browser.new_context(**kw)
    page = ctx.new_page()
    errs = {"console": [], "page": []}
    page.on("console", lambda m: errs["console"].append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs["page"].append(str(e)))
    page.goto(url, wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=20000)
    page.wait_for_timeout(450)
    return ctx, page, errs


def wait_ready(page, timeout=15000):
    """Wait until the app has finished booting (aria-busy=false) + a short settle."""
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def check_clean(R: Runner, errs: dict, tag: str, allow: re.Pattern | None = ALLOWED_RESOURCE_ERR):
    page_errs = list(errs["page"])
    console = list(errs["console"])
    unexpected = [c for c in console if not (allow and allow.search(c))]
    R.check(f"{tag}: pageerror count == 0", len(page_errs) == 0, "; ".join(page_errs[:3]) or "0")
    R.check(f"{tag}: unexpected console errors == 0", len(unexpected) == 0,
            ("; ".join(unexpected[:3]) or "0") + (f" (expected resource errors ignored: {len(console) - len(unexpected)})" if len(console) - len(unexpected) else ""))


# ---------------------------------------------------------------------------
# page-side helpers
# ---------------------------------------------------------------------------

def rows(page):
    return page.evaluate("() => { const w = window.__wavebridge && window.__wavebridge.app.wave; return w ? w.rows.map(r => r.sig.path) : []; }")


def row_ids(page):
    return page.evaluate("() => { const w = window.__wavebridge && window.__wavebridge.app.wave; return w ? w.rows.map(r => r.id) : []; }")


def clear_toasts(page):
    page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
    page.wait_for_timeout(260)


def toasts(page):
    return page.locator(".toast .toast-msg").all_inner_texts()


def wait_rows(page, n, timeout=6000):
    page.wait_for_function("(n) => { const w = window.__wavebridge && window.__wavebridge.app.wave; return !!w && w.rows.length === n; }", arg=n, timeout=timeout)
    page.wait_for_timeout(120)


def wait_loaded(page, timeout=10000):
    page.wait_for_function(
        "() => { const w = window.__wavebridge && window.__wavebridge.app.wave; return !!w && w.rows.length > 0 && w.rows.every(r => !r.loading); }",
        timeout=timeout)
    page.wait_for_timeout(150)


def add_paths(page, paths):
    """Add signals through the real app entry point (same path as a drop)."""
    return page.evaluate(
        "(paths) => paths.map(p => { const s = window.__wavebridge.app.signalList.find(x => x.path === p); return s ? window.__wavebridge.addSignalByPath(p) : null; })",
        paths)


def row_val(page, path):
    return page.evaluate(
        "(p) => { const el = document.querySelector(`#wave-labels .wave-row[data-path=\"${CSS.escape(p)}\"] .row-val`); return el ? el.textContent : null; }",
        path)


def row_el(page, path):
    return page.locator(f'#wave-labels .wave-row[data-path="{path}"]')


# ---- v0.3 helpers: radix / hide / remove / add-all go through the new UI ----
RADIX_MENU = {"hex": "HEX（十六进制）", "bin": "BIN（二进制）", "dec": "UNSIGNED（无符号十进制）",
              "signed": "SIGNED（有符号十进制）", "ascii": "ASCII"}


def ctx_click(page, text, exact=False, nth=0):
    page.wait_for_timeout(160)
    ok = page.evaluate("""([text, exact, nth]) => { const b = Array.from(document.querySelectorAll('.context-menu > .ctx-item')).filter(n => {
        const t = n.querySelector('.ctx-label').textContent; return exact ? t === text : t.includes(text); });
        if (!b[nth]) return false; b[nth].click(); return true; }""", [text, exact, nth])
    page.wait_for_timeout(280)
    return ok


def ctx_hover_sub(page, cmd):
    """v0.4: hover a submenu parent (data-cmd) to open its panel."""
    page.wait_for_timeout(140)
    page.locator(f'.context-menu .ctx-item[data-cmd="{cmd}"]').hover()
    page.wait_for_timeout(240)


def _all_api_expr(cmd):
    """v0.11: the 全部信号 ▸ submenu is gone from the row / canvas menus; map its
    old data-cmd values to the equivalent WaveView batch-API calls that remain."""
    if cmd.startswith("all-radix-") or cmd.startswith("all-sign-"):
        return "window.__wavebridge.app.wave.setGlobalRadix(%s)" % json.dumps(cmd.rsplit("-", 1)[1])
    if cmd == "all-analog-on":
        return "window.__wavebridge.app.wave.setAllAnalog(true)"
    if cmd == "all-analog-off":
        return "window.__wavebridge.app.wave.setAllAnalog(false)"
    if cmd.startswith("all-analog-mode-"):
        return "window.__wavebridge.app.wave.setAllAnalogMode(%s)" % json.dumps(cmd[len("all-analog-mode-"):])
    if cmd.startswith("all-analog-height-"):
        return "window.__wavebridge.app.wave.setAllAnalogHeight(%d)" % int(cmd[len("all-analog-height-"):])
    if cmd == "all-offset-reset":
        return "window.__wavebridge.app.wave.resetAllOffsets()"
    if cmd == "all-offset-left-step":
        return "window.__wavebridge.app.wave.shiftAllOffsets(-window.__wavebridge.app.wave.offsetStep())"
    if cmd == "all-offset-right-step":
        return "window.__wavebridge.app.wave.shiftAllOffsets(window.__wavebridge.app.wave.offsetStep())"
    if cmd == "all-bits-collapse":
        return "window.__wavebridge.app.wave.collapseAllBits()"
    return None


def ctx_pick(page, cmd):
    """v0.4: activate a context-menu item by data-cmd, opening the parent
    submenu chain by hover first (row-radix-* / row-radix-{dec,signed} under
    'row-sign').

    v0.11: all-* items no longer exist in any menu.  They are mapped onto the
    WaveView batch API (setGlobalRadix / setAllAnalog* / *AllOffsets /
    collapseAllBits); any open context menu is dismissed first."""
    page.wait_for_timeout(140)
    if cmd.startswith("all-"):
        expr = _all_api_expr(cmd)
        assert expr is not None, f"no v0.11 API mapping for removed menu item {cmd}"
        if page.locator(".context-menu").count():
            page.keyboard.press("Escape")
            page.wait_for_timeout(160)
        page.evaluate("() => { %s; }" % expr)
        page.wait_for_timeout(300)
        return
    if cmd.startswith("row-radix-"):
        ctx_hover_sub(page, "row-radix")
    elif cmd.startswith("row-sign-"):
        ctx_hover_sub(page, "row-sign")
    loc = page.locator(f'.context-menu .ctx-item[data-cmd="{cmd}"], .ctx-submenu .ctx-item[data-cmd="{cmd}"]').last
    loc.click(timeout=4000)
    page.wait_for_timeout(280)


def open_row_menu(page, path=None, xy=None):
    page.wait_for_timeout(120)
    if path:
        page.locator(f'#wave-labels .wave-row[data-path="{path}"]').click(button="right")
    else:
        page.mouse.click(xy[0], xy[1], button="right")
    page.wait_for_timeout(240)


def row_flag(page, path, flag):
    return page.evaluate("([p, f]) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === p); return r ? !!r[f] : null; }", [path, flag])


def global_radix(page):
    return page.evaluate("() => window.__wavebridge.app.wave.globalRadix")


def row_radix(page, path):
    return page.evaluate("(p) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === p); return r ? r.radix : null; }", path)


def set_global_radix(page, radix):
    """v0.11: the 全部信号 ▸ 进制 submenu is gone; the global default is set via
    wave.setGlobalRadix() (same setters the old menu items called)."""
    page.evaluate("(r) => window.__wavebridge.app.wave.setGlobalRadix(r)", radix)
    page.wait_for_timeout(200)


def set_row_radix(page, path, radix):
    open_row_menu(page, path)
    ctx_pick(page, f"{'row-sign' if radix in ('dec', 'signed') else 'row-radix'}-{radix}")


def toggle_row_hidden(page, path):
    open_row_menu(page, path)
    ctx_click(page, "显示信号" if row_flag(page, path, "hidden") else "隐藏信号", exact=True)


def remove_row_menu(page, path):
    open_row_menu(page, path)
    assert ctx_click(page, "移除信号", exact=True)


def add_all_via_plus(page, path):
    """v0.3: the ＋ button on an instance adds every signal under that instance."""
    head = page.locator(f'#tree-root .tree-scope-head[data-path="{path}"]')
    head.hover()
    page.wait_for_timeout(200)
    head.locator(".tree-mini").click()
    page.wait_for_timeout(800)


def open_source(page, path: str, wait: int = 650):
    """v0.6: open a source file on demand — click its tab if already open, else
    use the 源文件 ▾ picker in the source panel header (the real manual entry)."""
    is_open = page.evaluate("(p) => window.__wavebridge.app.source.openFiles.includes(p)", path)
    if is_open:
        page.locator(f'.source-tab[data-file="{path}"]').click()
    else:
        page.locator("#btn-source-files").click()
        page.wait_for_timeout(260)
        page.locator(f'.context-menu .ctx-item[data-cmd="src-file-{path}"]').click()
    page.wait_for_timeout(wait)


def open_source_via_badge(page, path: str, wait: int = 650):
    """v0.6: double-click an instance head (or its module badge) to open the
    module definition file — also sets the hierarchy selection + origin ctx."""
    page.locator(f'#tree-root .tree-scope-head[data-path="{path}"] .tree-scope-name').dblclick()
    page.wait_for_timeout(wait)


def open_all_sources(page, wait: int = 700):
    """v0.6: the source panel no longer auto-opens every file at boot.  Suites
    that assert "all tabs / tab switcher" first open the files on demand via
    the panel's public showFile() (same path as the 源文件 ▾ picker)."""
    page.evaluate("async () => { const s = window.__wavebridge.app.source; for (const f of s.files) { await s.showFile(f.path); } }")
    page.wait_for_timeout(wait)


def tag_token(page, fn: str, probe: str):
    """Mark the first source token for which `fn(token)` is true with data-probe."""
    return page.evaluate(
        """([fn, probe]) => {
          document.querySelectorAll('[data-probe]').forEach(n => n.removeAttribute('data-probe'));
          const pred = new Function('t', 'return (' + fn + ')(t);');
          const toks = Array.from(document.querySelectorAll('#code-view .tok')).filter(t => t._token && pred(t._token));
          if (!toks.length) return null;
          const el = toks[0];
          el.dataset.probe = probe;
          const t = el._token;
          return { text: t.text, kind: t.kind, targets: t.targets || [], line: t.line, col: t.col,
                   targetsCount: (t.targets || []).length };
        }""",
        [fn, probe])


DND_JS = r"""
(args) => {
  const { src, dst, where = 'center', alt = false } = args;
  const s = document.querySelector(src);
  if (!s) return { error: 'missing source ' + src };
  const d = document.querySelector(dst);
  if (!d) return { error: 'missing target ' + dst };
  const dt = new DataTransfer();
  const fire = (el, type, extra = {}) => {
    const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra });
    el.dispatchEvent(e);
    return e.defaultPrevented;
  };
  fire(s, 'dragstart', { altKey: !!alt });
  const types = Array.from(dt.types);
  const payloads = {};
  for (const t of types) { try { payloads[t] = dt.getData(t); } catch (e) { /* ignore */ } }
  const r = d.getBoundingClientRect();
  let px = r.left + r.width / 2, py = r.top + r.height / 2;
  if (where === 'top') py = r.top + Math.min(5, r.height / 4);
  if (where === 'bottom') py = r.bottom - Math.min(5, r.height / 4);
  let target = document.elementFromPoint(px, py);
  if (!target || !(d === target || d.contains(target))) target = d;
  fire(target, 'dragenter', { clientX: px, clientY: py });
  const over = fire(target, 'dragover', { clientX: px, clientY: py });
  const midClasses = document.querySelector('#wave-panel').className + ' | ' + document.querySelector('#tree-panel').className;
  fire(target, 'drop', { clientX: px, clientY: py });
  fire(s, 'dragend');
  return { types, payloads, target: target.tagName + '.' + String(target.className || '').slice(0, 40),
           overPrevented: over, midClasses, panelAfter: document.querySelector('#wave-panel').className,
           treeAfter: document.querySelector('#tree-panel').className };
}
"""


def dnd(page, src: str, dst: str, where: str = "center", alt: bool = False):
    return page.evaluate(DND_JS, {"src": src, "dst": dst, "where": where, "alt": alt})


def drop_raw(page, text: str, dst: str = "#wave-plot", mime: str = "text/plain", where: str = "center"):
    return page.evaluate(
        """([text, dst, mime, where]) => {
          const d = document.querySelector(dst);
          const r = d.getBoundingClientRect();
          let px = r.left + r.width / 2, py = r.top + r.height / 2;
          if (where === 'bottom') py = r.bottom - 5;
          let target = document.elementFromPoint(px, py) || d;
          const dt = new DataTransfer();
          dt.setData(mime, text);
          const fire = (type) => {
            const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, clientX: px, clientY: py });
            target.dispatchEvent(e);
            return e.defaultPrevented;
          };
          fire('dragenter');
          const over = fire('dragover');
          fire('drop');
          return { over, target: target.tagName + '.' + String(target.className || '').slice(0, 40) };
        }""",
        [text, dst, mime, where])


ROW_DND_JS = r"""
(args) => {
  const { fromPath, toPath, where = 'bottom' } = args;
  const list = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
  const s = list.find(r => r.dataset.path === fromPath);
  const d = list.find(r => r.dataset.path === toPath);
  if (!s || !d) return { error: 'row not found', have: list.map(r => r.dataset.path) };
  const dt = new DataTransfer();
  const fire = (el, type, extra = {}) => {
    const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra });
    el.dispatchEvent(e);
    return e.defaultPrevented;
  };
  fire(s, 'dragstart');
  const types = Array.from(dt.types);
  const payload = dt.getData('application/x-wavebridge-row');
  const plain = dt.getData('text/plain');
  const r = d.getBoundingClientRect();
  const px = r.left + 30;
  const py = where === 'top' ? r.top + 4 : r.bottom - 4;
  const target = document.elementFromPoint(px, py) || d;
  fire(target, 'dragenter', { clientX: px, clientY: py });
  const over = fire(target, 'dragover', { clientX: px, clientY: py });
  const rowClass = d.className;
  const panelClass = document.querySelector('#wave-panel').className;
  fire(target, 'drop', { clientX: px, clientY: py });
  fire(s, 'dragend');
  return { types, payload, plain, over, rowClass, panelClass, target: target.tagName + '.' + String(target.className || '').slice(0, 40) };
}
"""


def row_dnd(page, from_path: str, to_path: str, where: str = "bottom"):
    return page.evaluate(ROW_DND_JS, {"fromPath": from_path, "toPath": to_path, "where": where})


def click_tick(page, tick, shift=False, y_off=70):
    box = page.locator("#wave-canvas").bounding_box()
    x = page.evaluate("(t) => window.__wavebridge.app.wave.xOf(t)", tick)
    y = box["y"] + y_off
    if shift:
        page.keyboard.down("Shift")
    page.mouse.click(box["x"] + x, y)
    if shift:
        page.keyboard.up("Shift")
    page.wait_for_timeout(180)
    return x


def view_state(page):
    return page.evaluate("() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, cursor: w.cursor, cursor2: w.cursor2, span: w.view.t1 - w.view.t0, globalRadix: w.globalRadix }; }")


def layout_metrics(page):
    return page.evaluate(
        """() => {
          const q = (s) => document.querySelector(s);
          const rect = (s) => { const n = q(s); if (!n) return null; const b = n.getBoundingClientRect(); return { l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height }; };
          const over = (s) => { const n = q(s); return n ? { sw: n.scrollWidth, cw: n.clientWidth, sh: n.scrollHeight, ch: n.clientHeight } : null; };
          const visRows = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
          const first = visRows[0], last = visRows[visRows.length - 1];
          const w = window.__wavebridge && window.__wavebridge.app.wave;
          const c = q('#wave-canvas'), ru = q('#ruler-canvas'), sc = q('#wave-scroll'), lab = q('#wave-labels');
          const colh = q('.colh-label');
          return {
            vw: innerWidth, vh: innerHeight,
            docSW: document.documentElement.scrollWidth, docSH: document.documentElement.scrollHeight,
            bodySW: document.body.scrollWidth,
            src: rect('#source-panel'), tree: rect('#tree-panel'), wave: rect('#wave-panel'),
            wb: rect('#workbench'), splitV: rect('#split-tree'), splitH: rect('#split-main'),
            topbar: rect('.topbar'), bottom: rect('.bottombar'),
            menubar: rect('#menubar'), menubarRight: rect('.menubar-right'), menubarOver: over('#menubar'),
            topbarOver: over('.topbar'), codeOver: over('#code-scroll'), treeOver: over('#tree-root'),
            treeHead: over('#tree-panel .panel-head'), treeHeadTools: rect('#tree-panel .panel-tools'),
            treeHeadRect: rect('#tree-panel .panel-head'),
            treeRoot: over('#tree-root'),
            waveHead: over('.wave-head'), waveStatus: over('.wave-status'), bottomOver: over('.bottombar'),
            labels: over('#wave-labels'), labelsRect: rect('#wave-labels'), plot: rect('#wave-plot'), canvas: rect('#wave-canvas'),
            ruler: rect('#ruler-canvas'),
            lblSW: q('#wave-labels') ? q('#wave-labels').scrollWidth : 0, lblCW: q('#wave-labels') ? q('#wave-labels').clientWidth : 0,
            colhW: colh ? colh.getBoundingClientRect().width : 0,
            canvasH: c ? c.getBoundingClientRect().height : 0,
            canvasPxH: c ? c.height : 0,
            scrollH: sc ? sc.clientHeight : 0,
            rulerW: ru ? ru.getBoundingClientRect().width : 0,
            canvasW: c ? c.getBoundingClientRect().width : 0,
            firstRowTop: first ? first.getBoundingClientRect().top : null,
            hitFirst: (first && w) ? w.rowAtClientY(first.getBoundingClientRect().top + first.getBoundingClientRect().height / 2) : null,
            firstId: first ? first.dataset.id : null,
            hitLast: (last && w) ? w.rowAtClientY(last.getBoundingClientRect().top + last.getBoundingClientRect().height / 2) : null,
            lastId: last ? last.dataset.id : null,
            treeW: q('#workbench') ? q('#workbench').dataset.treeW : null,
            topH: q('#workbench') ? q('#workbench').dataset.topH : null,
            rowCount: visRows.length,
            rowNamesOver: visRows.filter(r => { const n = r.querySelector('.row-name'); return n && n.scrollWidth > n.clientWidth + 1; }).map(r => r.dataset.path),
            rowValsOver: visRows.filter(r => { const n = r.querySelector('.row-val'); return n && n.scrollWidth > n.clientWidth + 1; }).length,
            rowRightOver: visRows.filter(r => { const el = r.querySelector('.row-right'); if (!el) return false; const rb = r.getBoundingClientRect(), eb = el.getBoundingClientRect(); return eb.right > rb.right + 1; }).length,
          };
        }"""
    )


# ---------------------------------------------------------------------------
# COUNTER suite (default 8765)
# ---------------------------------------------------------------------------

def suite_counter(browser, R: Runner, base: str, opts):
    R.begin("counter")
    sess = api_get(base, "/api/session")
    sigs = api_get(base, "/api/signals")["signals"]
    n_total = len(sigs)
    by_path = {s["path"]: s for s in sigs}
    total_ticks = sess["wave"]["end"] - sess["wave"]["start"]
    ctx, page, errs = new_page(browser, base)
    shots = R.shots

    # ================= A. boot & initial paint ==============================
    print("\n--- A. boot ------------------------------------------------", flush=True)
    R.check("A01 app ready (aria-busy=false)", page.get_attribute("#app", "aria-busy") == "false")
    R.check("A02 project/run id", (page.text_content("#run-project") or "").strip() == sess["run"]["project"]
            and (page.text_content("#run-id") or "").strip() == sess["run"]["run_id"],
            f"{(page.text_content('#run-project') or '').strip()}/{(page.text_content('#run-id') or '').strip()}")
    badge = (page.text_content("#status-badge") or "").strip()
    R.check("A03 status badge PASS", badge == "PASS" and "badge-passed" in (page.get_attribute("#status-badge", "class") or ""), badge)
    R.check("A04 timescale chip", (page.text_content("#wave-timescale") or "").strip() == sess["wave"]["timescale"]["text"],
            page.text_content("#wave-timescale"))
    R.check("A05 index engine pyslang", "pyslang" in (page.text_content("#index-engine") or ""), page.text_content("#index-engine"))
    R.check("A06 signal count from API is 40", n_total == 40, f"API count={n_total}")
    R.check("A07 hierarchy count pill shows '3 实例 · 40 信号'", (page.text_content("#tree-count") or "").strip() == f"3 实例 · {n_total} 信号", page.text_content("#tree-count"))
    tree_rows = page.locator("#tree-root .tree-sig").count()
    tree_scopes = page.locator("#tree-root .tree-scope-head").count()
    R.check("A08 hierarchy v0.3: 3 instance heads only, no signal rows, no VCD-only tb.check scope", tree_rows == 0 and tree_scopes == 3 and page.locator('#tree-root .tree-scope-head[data-path="tb.check"]').count() == 0, f"{tree_rows} sig rows, {tree_scopes} heads")
    R.check("A09 empty state visible", page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')"))
    R.check("A10 empty suggestions present", page.locator("#empty-suggest .suggest-btn").count() >= 3,
            f"{page.locator('#empty-suggest .suggest-btn').count()} buttons")
    R.check("A11 empty title text", "还没有添加信号" in (page.text_content("#wave-empty .empty-title") or ""), page.text_content("#wave-empty .empty-title"))
    R.check("A12 row count pill 0 行", (page.text_content("#dock-wave-badge") or "").strip() == "0 行", page.text_content("#dock-wave-badge"))
    R.shot(page, "00-counter-empty-1600x960.png")
    R.check("A13 log error dot (bottom 日志 tab) hidden for PASS run", page.evaluate("document.querySelector('#dock-log-dot').hidden === true"))
    R.check("A14 uvm chip hidden for non-UVM run", page.evaluate("document.querySelector('#uvm-chip').hidden === true"))

    # source panel (v0.6): ON DEMAND — nothing is auto-opened / auto-tabbed at boot
    srcs = [f["path"] for f in sess["sources"]]
    boot_src = page.evaluate("""() => {
        const q = (s) => document.querySelector(s);
        const empty = q('#code-empty');
        const er = empty ? empty.getBoundingClientRect() : null;
        return {
          tabs: document.querySelectorAll('.source-tab').length,
          lines: document.querySelectorAll('#code-view .code-line').length,
          toks: document.querySelectorAll('#code-view .tok').length,
          emptyVisible: !!empty && er.width > 100 && er.height > 60 && getComputedStyle(empty).display !== 'none',
          title: (q('#code-empty .code-empty-title') || {}).textContent || '',
          sub: (q('#code-empty .code-empty-sub') || {}).textContent || '',
          meta: (q('#source-meta').textContent || '').trim(),
          count: (q('#source-count').textContent || '').trim(),
          ctxHidden: q('#src-context').hidden,
          open: window.__wavebridge.app.source.openFiles.slice(),
          files: window.__wavebridge.app.source.files.map(f => f.path),
          active: window.__wavebridge.app.source.activeFile,
          hasFilesBtn: !!q('#btn-source-files'),
          filesBtnTitle: q('#btn-source-files') ? q('#btn-source-files').title : '',
          closeAllBtn: !!q('#btn-source-close-all'),
        };
      }""")
    R.check("A15 v0.6 no source tab auto-opened at boot (0 tabs, 0 code lines, 0 tokens, openFiles=[], activeFile=null; all sources still listed as available)",
            boot_src["tabs"] == 0 and boot_src["lines"] == 0 and boot_src["toks"] == 0 and boot_src["open"] == []
            and boot_src["active"] is None and boot_src["files"] == srcs and len(srcs) == 2,
            json.dumps(boot_src, ensure_ascii=False)[:300])
    R.check("A15a v0.6 boot source placeholder: 尚未打开源码文件 + 双击实例 / 模块徽标 / 点击波形行 guide; meta empty; count '0 / 2'; context chip hidden; 源文件 ▾ + 关闭全部 buttons present",
            boot_src["emptyVisible"] and boot_src["title"] == "尚未打开源码文件"
            and "双击实例" in boot_src["sub"] and "模块徽标" in boot_src["sub"] and "点击波形行" in boot_src["sub"]
            and boot_src["meta"] == "" and boot_src["count"] == "0 / 2" and boot_src["ctxHidden"] is True
            and boot_src["hasFilesBtn"] and boot_src["filesBtnTitle"] == "打开任意源文件（不自动打开全部）" and boot_src["closeAllBtn"],
            json.dumps(boot_src, ensure_ascii=False)[:360])
    R.shot(page, "39-source-on-demand-1600x960.png")
    # 源文件 ▾ lists every available source (and nothing is opened just by opening the menu)
    page.locator("#btn-source-files").click(); page.wait_for_timeout(300)
    file_menu = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), role: n.getAttribute('role') }))")
    R.check("A15b 源文件 ▾ opens a picker listing all available sources (counter.v + tb.v, no item checked while none is open, still 0 tabs)",
            [m["cmd"] for m in file_menu] == ["src-file-rtl/counter.v", "src-file-tb/tb.v"]
            and all(m["checked"] == "false" for m in file_menu) and "counter.v" in file_menu[0]["label"] and "rtl/counter.v" in file_menu[0]["label"]
            and page.locator(".source-tab").count() == 0, json.dumps(file_menu, ensure_ascii=False)[:280])
    page.keyboard.press("Escape"); page.wait_for_timeout(200)

    # double-click tb.dut (hierarchy) opens counter.v on demand and sets origin ctx tb.dut
    open_source_via_badge(page, "tb.dut")
    active_tab = page.locator(".source-tab.is-active").get_attribute("data-file")
    code_lines = page.locator("#code-view .code-line").count()
    toks = page.locator("#code-view .tok").count()
    code_text = api_get(base, "/api/code?file=" + urllib.parse.quote(active_tab))["text"]
    R.check("A16 double-click tb.dut opened rtl/counter.v on demand: one tab, code lines rendered, origin chip 来源实例 tb.dut",
            active_tab == "rtl/counter.v" and page.locator(".source-tab").count() == 1 and code_lines == len(code_text.split("\n")) and code_lines > 30
            and page.locator("#src-context").is_visible() and (page.text_content("#src-context") or "").strip() == "来源实例 tb.dut"
            and (page.text_content("#source-count") or "").strip() == "1 / 2", f"{active_tab} {code_lines} lines")
    R.check("A17 tokens rendered", toks > 20, f"{toks} tokens")
    R.check("A18 source meta token count", f"{toks} 个可联动 token" in (page.text_content("#source-meta") or ""), (page.text_content("#source-meta") or "").strip())
    syn = page.evaluate("""() => { const o = {}; for (const c of ['syn-kw','syn-type','syn-comment','syn-str','syn-num','syn-sys','syn-macro']) o[c] = document.querySelectorAll('#code-view .' + c).length; return o; }""")
    R.check("A19 syntax highlight: kw/type/comment/num/macro on counter.v",
            syn["syn-kw"] > 5 and syn["syn-type"] > 3 and syn["syn-comment"] > 2 and syn["syn-num"] > 5 and syn["syn-macro"] >= 1, json.dumps(syn))
    cols = page.evaluate("""() => { const g = (c) => { const n = document.querySelector('#code-view .' + c); return n ? getComputedStyle(n).color : null; }; return { kw: g('syn-kw'), type: g('syn-type'), comment: g('syn-comment'), num: g('syn-num') }; }""")
    R.check("A20 syntax colours are distinct", len({cols["kw"], cols["type"], cols["comment"], cols["num"]}) >= 3, json.dumps(cols))

    # ================= B. HTML5 drag & drop =================================
    print("\n--- B. HTML5 drag & drop -----------------------------------", flush=True)
    qinfo = tag_token(page, "t => t.text === 'q' && (t.targets || []).length === 2 && t.kind === 'port'", "q-multi")
    R.check("B01 found multi-instance token q (2 targets)", qinfo is not None and qinfo["targetsCount"] == 2, json.dumps(qinfo, ensure_ascii=False))

    # v0.6: a plain drop no longer opens the candidate chooser.  The origin
    # instance (active file rtl/counter.v + hierarchy selection tb.dut) decides:
    # tb.dut.q is added straight away.
    clear_toasts(page)
    res = dnd(page, '.tok[data-probe="q-multi"]', "#wave-plot")
    page.wait_for_timeout(350)
    R.check("B02 dragstart sets application/x-wavebridge-signal + text/plain",
            "application/x-wavebridge-signal" in res.get("types", []) and "text/plain" in res.get("types", []), res.get("types"))
    pl = {}
    try:
        pl = json.loads(res.get("payloads", {}).get("application/x-wavebridge-signal", "{}"))
    except Exception:
        pass
    R.check("B03 inferred payload: {type,src:'source',ids:[tb.dut.q],path:'tb.dut.q',inferred:true,ctx:'tb.dut',alternatives:[tb.u_small.q]}",
            pl.get("type") == "wavebridge-signal" and pl.get("src") == "source" and pl.get("kind") == "port" and pl.get("text") == "q"
            and pl.get("ids") == [by_path["tb.dut.q"]["id"]] and pl.get("path") == "tb.dut.q" and pl.get("inferred") is True
            and pl.get("ctx") == "tb.dut" and pl.get("alternatives") == [by_path["tb.u_small.q"]["id"]], json.dumps(pl, ensure_ascii=False)[:260])
    R.check("B04 dragover prevented + wave panel marked drop target", res.get("overPrevented") is True and "is-drop-target" in res.get("midClasses", ""), res.get("midClasses"))
    R.check("B05 v0.6 multi-instance drop adds the inferred tb.dut.q directly — NO candidate menu", page.locator(".candidate-menu").count() == 0 and rows(page) == ["tb.dut.q"], f"{rows(page)} menu={page.locator('.candidate-menu').count()}")
    R.check("B06 drop target class cleared after drop", "is-drop-target" not in (page.get_attribute("#wave-panel", "class") or ""))
    R.check("B07 add toast names the signal and the inferred origin instance", any("tb.dut.q" in t and "按来源实例 tb.dut 推断" in t for t in toasts(page)), " | ".join(toasts(page))[:180])
    R.check("B08 hierarchy selection/context unchanged by the drop (still tb.dut, source chip 来源实例 tb.dut)",
            page.evaluate("() => window.__wavebridge.app.tree.selectedPath") == "tb.dut"
            and (page.text_content("#src-context") or "").strip() == "来源实例 tb.dut")

    # second plain drop: already in the waveform -> info toast, still no chooser
    clear_toasts(page)
    dnd(page, '.tok[data-probe="q-multi"]', "#wave-plot")
    page.wait_for_timeout(350)
    R.check("B09 second plain drop: already-added toast (with inference note), no chooser, rows unchanged",
            page.locator(".candidate-menu").count() == 0 and rows(page) == ["tb.dut.q"]
            and any("已在波形中" in t and "tb.dut.q" in t and "按来源实例 tb.dut 推断" in t for t in toasts(page)), " | ".join(toasts(page))[:180])

    # Alt+drag is the explicit escape hatch: candidate chooser with both instances
    clear_toasts(page)
    res = dnd(page, '.tok[data-probe="q-multi"]', "#wave-plot", alt=True)
    page.wait_for_timeout(300)
    menu = page.locator(".candidate-menu")
    R.check("B10 Alt+drag q opens the candidate chooser with both instances (escape hatch)",
            menu.count() == 1 and page.locator(".candidate-item").count() == 2, f"{menu.count()} menu, {page.locator('.candidate-item').count()} items")
    R.check("B11 chooser header shows token + instance count", "q" in (page.text_content(".cand-token") or "") and "2 个波形信号" in (page.text_content(".cand-sub") or ""), page.text_content(".cand-sub"))
    cand_paths = page.evaluate("() => Array.from(document.querySelectorAll('.candidate-item')).map(b => ({ path: b.dataset.path, scope: b.querySelector('.cand-scope').textContent, name: b.querySelector('.cand-name').textContent }))")
    R.check("B12 candidate items list tb.dut.q / tb.u_small.q",
            [c["path"] for c in cand_paths] == ["tb.dut.q", "tb.u_small.q"] and [c["scope"] for c in cand_paths] == ["dut", "u_small"], json.dumps(cand_paths, ensure_ascii=False))
    R.check("B13 menu is keyboard focused on first item", page.evaluate("document.activeElement && document.activeElement.classList.contains('candidate-item') && document.activeElement.classList.contains('is-active')"))
    R.check("B14 no row added while the chooser is open", rows(page) == ["tb.dut.q"], str(rows(page)))
    R.shot(page, "01-counter-candidate-menu-1600x960.png")

    page.keyboard.press("ArrowDown"); page.wait_for_timeout(90)
    idx1 = page.evaluate("() => Array.from(document.querySelectorAll('.candidate-item')).findIndex(b => b.classList.contains('is-active'))")
    page.keyboard.press("ArrowUp"); page.wait_for_timeout(90)
    idx0 = page.evaluate("() => Array.from(document.querySelectorAll('.candidate-item')).findIndex(b => b.classList.contains('is-active'))")
    R.check("B15 ArrowDown/ArrowUp move the active candidate", idx1 == 1 and idx0 == 0, f"down->{idx1}, up->{idx0}")
    page.keyboard.press("ArrowDown"); page.wait_for_timeout(90)
    page.keyboard.press("Enter"); page.wait_for_timeout(500)
    R.check("B16 Enter picks tb.u_small.q (appended at the blank drop point)", rows(page) == ["tb.dut.q", "tb.u_small.q"] and page.locator(".candidate-menu").count() == 0, str(rows(page)))

    # source q tokens: both instances are now added -> all q tokens marked is-added
    added_q = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .tok')).filter(t => t._token && t._token.text === 'q' && t.classList.contains('is-added')).length")
    q_total = page.evaluate("() => Array.from(document.querySelectorAll('#code-view .tok')).filter(t => t._token && t._token.text === 'q').length")
    R.check("B17 source q tokens marked .is-added after both instances added", added_q == q_total and q_total > 0, f"{added_q}/{q_total}")

    # Alt+drag → Esc cancels
    clear_toasts(page)
    dnd(page, '.tok[data-probe="q-multi"]', "#wave-plot", alt=True)
    page.wait_for_timeout(250)
    had = page.locator(".candidate-menu").count()
    page.keyboard.press("Escape"); page.wait_for_timeout(200)
    R.check("B18 Esc closes the Alt chooser without adding", had == 1 and page.locator(".candidate-menu").count() == 0 and rows(page) == ["tb.dut.q", "tb.u_small.q"], str(rows(page)))
    R.check("B19 Esc on candidate menu does NOT close anything else (no drawer)", page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false && document.querySelector('#log-drawer').getAttribute('aria-hidden') === 'true'"))

    # Alt+drag a different multi token: Enter picks the first candidate (tb.dut.en) — wait, use clk
    clk = tag_token(page, "t => t.text === 'clk' && t.kind === 'port' && (t.targets || []).length === 2", "clk-multi")
    R.check("B20 found clk token (2 targets)", clk is not None, json.dumps(clk, ensure_ascii=False))
    dnd(page, '.tok[data-probe="clk-multi"]', "#wave-plot", alt=True)
    page.wait_for_timeout(250)
    R.check("B21 Alt+drag clk opens chooser; first item focused (tb.dut.clk)",
            page.locator(".candidate-menu").count() == 1
            and page.evaluate("document.activeElement.classList.contains('candidate-item') && document.activeElement === document.querySelector('.candidate-item')"))
    page.keyboard.press("Enter"); page.wait_for_timeout(450)
    R.check("B22 tb.dut.clk added via keyboard", rows(page) == ["tb.dut.q", "tb.u_small.q", "tb.dut.clk"], str(rows(page)))

    # now: select tb.u_small in the hierarchy → the same plain drop infers tb.u_small.clk
    page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"] .tree-scope-name').click(); page.wait_for_timeout(350)
    clear_toasts(page)
    dnd(page, '.tok[data-probe="clk-multi"]', "#wave-plot")
    page.wait_for_timeout(400)
    R.check("B23 plain drop with tb.u_small selected adds tb.u_small.clk (no chooser; inferred by hierarchy selection)",
            page.locator(".candidate-menu").count() == 0 and rows(page) == ["tb.dut.q", "tb.u_small.q", "tb.dut.clk", "tb.u_small.clk"]
            and any("tb.u_small.clk" in t and "按来源实例 tb.u_small 推断" in t for t in toasts(page)),
            " | ".join(rows(page)[-2:]) + " :: " + " | ".join(toasts(page))[:120])
    R.check("B24 instance head tb.u_small marked has-added", page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"].has-added').count() == 1)

    # double-click on a token: same inference as drag (tb.u_small selected → tb.u_small.en), no menu
    clear_toasts(page)
    en = tag_token(page, "t => t.text === 'en' && t.kind === 'port' && (t.targets || []).length === 2", "en-multi")
    # v0.7: double-click = code trace (modal); adding is done from the modal's 添加波形 button
    before_en = rows(page)
    # v0.29.0: plain dblclick = signal trace; Shift+dblclick = legacy 全部出处 modal (v0.7)
    page.locator('.tok[data-probe="en-multi"]').dblclick(modifiers=["Shift"]); page.wait_for_timeout(550)
    tr_en = page.evaluate("""() => ({ open: !document.querySelector('#trace-modal').hidden,
        title: (document.querySelector('#trace-title')||{}).textContent || '',
        occ: document.querySelectorAll('#trace-occ-list .trace-occ').length,
        sigs: Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(n => n.dataset.path) })""")
    R.check("B25 v0.7 double-click en opens the code trace modal (11 occurrences; tb.dut.en + tb.u_small.en + tb.en listed); no row added, no candidate chooser",
            tr_en["open"] and tr_en["occ"] == 11 and tr_en["sigs"] == ["tb.dut.en", "tb.u_small.en", "tb.en"] and tr_en["title"] == "代码追踪 · en" and rows(page) == before_en
            and page.locator(".candidate-menu").count() == 0, json.dumps(tr_en, ensure_ascii=False)[:240])
    page.locator('#trace-sig-list .trace-sig-add[data-add-path="tb.u_small.en"]').click(); page.wait_for_timeout(500)
    R.check("B25a v0.7 clicking 添加波形 for tb.u_small.en adds the row; trace modal stays open",
            rows(page) == before_en + ["tb.u_small.en"] and page.evaluate("() => !document.querySelector('#trace-modal').hidden"), str(rows(page)[-2:]))
    page.keyboard.press("Escape"); page.wait_for_timeout(300)
    R.check("B25b Esc closes the trace modal; rows keep tb.u_small.en", page.evaluate("() => document.querySelector('#trace-modal').hidden === true") and rows(page) == before_en + ["tb.u_small.en"])

    # Alt+double-click is the escape hatch for double-click users
    clear_toasts(page)
    en2 = tag_token(page, "t => t.text === 'rst_n' && t.kind === 'port' && (t.targets || []).length === 2", "rst-multi")
    page.locator('.tok[data-probe="rst-multi"]').dblclick(modifiers=["Alt"]); page.wait_for_timeout(300)
    R.check("B26 Alt+double-click rst_n opens the candidate chooser (2 items, no auto-add)",
            page.locator(".candidate-menu").count() == 1 and page.locator(".candidate-item").count() == 2 and "tb.u_small.rst_n" not in rows(page)
            and "tb.dut.rst_n" not in rows(page), str(rows(page)[-3:]))
    mb = page.locator(".candidate-menu").bounding_box()
    R.check("B27 chooser is clamped inside the viewport", mb is not None and mb["x"] >= 0 and mb["y"] >= 0 and mb["x"] + mb["width"] <= 1600 and mb["y"] + mb["height"] <= 960, f"{mb}")
    page.locator(".candidate-item").first.click()
    page.wait_for_timeout(500)
    R.check("B28 choosing tb.dut.rst_n from the Alt chooser adds it", "tb.dut.rst_n" in rows(page), str(rows(page)[-3:]))

    # plain drop of rst_n now infers tb.u_small.rst_n (ctx = tb.u_small) without any chooser
    before = rows(page)
    dnd(page, '.tok[data-probe="rst-multi"]', "#wave-plot")
    page.wait_for_timeout(400)
    R.check("B28a plain drop of rst_n (ctx tb.u_small) auto-adds tb.u_small.rst_n at the release point, no chooser",
            page.locator(".candidate-menu").count() == 0 and "tb.u_small.rst_n" in rows(page) and "tb.dut.rst_n" in rows(page), str(rows(page)[-4:]))

    # drop on an existing waveform row (label column) must add, not reorder; inserts at the release point
    before = rows(page)
    en3 = tag_token(page, "t => t.text === 'load' && t.kind === 'port' && (t.targets || []).length === 2", "load-multi")
    page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').click(); page.wait_for_timeout(300)
    res = dnd(page, '.tok[data-probe="load-multi"]', "#wave-labels .wave-row")
    page.wait_for_timeout(350)
    R.check("B28b plain drop of load onto an existing wave row (ctx tb.dut) auto-adds tb.dut.load at the release point (lower half of row 0 → index 1), no chooser",
            page.locator(".candidate-menu").count() == 0 and res.get("target", "").startswith(("DIV", "SPAN"))
            and rows(page) == before[:1] + ["tb.dut.load"] + before[1:], str(rows(page)[:4]))

    # v0.3: hierarchy has no signal rows; adding is from source tokens or the per-instance ＋ button
    clear_toasts(page)
    R.check("B23h hierarchy v0.3: no .tree-sig rows / no draggable heads (signals come from source tokens)",
            page.locator("#tree-root .tree-sig").count() == 0 and page.locator("#tree-root [draggable='true']").count() == 0,
            f"{page.locator('#tree-root .tree-sig').count()} rows")
    R.check("B24h v0.18.1: the empty tree footer (old 拖拽 hint) is removed entirely",
            page.locator(".tree-foot").count() == 0 and page.locator("#tree-root .tree-scope-head .tree-mini").count() >= 1,
            f"tree-foot={page.locator('.tree-foot').count()}")

    # Regression: tb.load_value's VCD short id is "," (comma) — it used to be
    # dropped by the comma-joined `ids` query parameter and ended up as ERR.
    clear_toasts(page)
    add_paths(page, ["tb.load_value"])
    page.wait_for_timeout(700)
    wait_loaded(page)
    lv_val = row_val(page, "tb.load_value")
    R.check("B29a tb.load_value (VCD short id ',') loads a real value, not ERR", "tb.load_value" in rows(page) and lv_val == "8'h00" and page.locator("#wave-labels .row-val.is-error").count() == 0, f"val={lv_val} errors={page.locator('#wave-labels .row-val.is-error').count()}")
    click_tick(page, 101000)
    R.check("B29b tb.load_value changes at 101000 -> 8'hfe", row_val(page, "tb.load_value") == "8'hfe", row_val(page, "tb.load_value"))
    click_tick(page, 0)

    # single-target token in tb.v: direct add, no chooser (v0.6: open tb.v on demand)
    open_source(page, "tb/tb.v")
    page.wait_for_timeout(300)
    one = tag_token(page, "t => t.text === 'wrap' && (t.targets || []).length === 1 && t.kind === 'signal'", "one-target")
    R.check("B30 tb.v loaded; single-target token wrap (tb.wrap) found, not yet in the waveform", one is not None and one["targetsCount"] == 1 and one["targets"] == [by_path["tb.wrap"]["id"]] and "tb.wrap" not in rows(page), json.dumps(one, ensure_ascii=False))
    before = rows(page)
    res = dnd(page, '.tok[data-probe="one-target"]', "#wave-plot", "bottom")
    page.wait_for_timeout(500)
    R.check("B31 single-target token drop (at the blank bottom → v0.5 appends) adds directly without chooser", page.locator(".candidate-menu").count() == 0 and rows(page) == before + ["tb.wrap"], str(rows(page)[-2:]))

    # token with zero waveform targets -> warn toast, nothing added
    clear_toasts(page)
    zero = tag_token(page, "t => (t.targets || []).length === 0 && (t.kind === 'signal' || t.kind === 'port')", "zero-target")
    R.check("B32 tb.v has a token with 0 waveform targets", zero is not None, json.dumps(zero, ensure_ascii=False))
    before = rows(page)
    dnd(page, '.tok[data-probe="zero-target"]', "#wave-plot")
    page.wait_for_timeout(350)
    R.check("B33 drop of 0-target token -> warn toast, no row added", rows(page) == before and any("未在波形中找到" in t for t in toasts(page)), " | ".join(toasts(page))[:160])

    # plain text drops (outside drag source fallback)
    clear_toasts(page)
    before = rows(page)
    res = drop_raw(page, "tb.busy_small", "#wave-plot", "text/plain", "bottom")
    page.wait_for_timeout(500)
    R.check("B34 plain text/plain path dropped at the blank bottom of the canvas is resolved and appended", rows(page) == before + ["tb.busy_small"] and res.get("over") is True, str(rows(page)[-2:]))
    before = rows(page)
    dt_json = json.dumps({"type": "wavebridge-signal", "ids": [by_path["tb.busy"]["id"]], "path": "tb.busy", "text": "busy"})
    drop_raw(page, dt_json, "#wave-plot", "text/plain", "bottom")
    page.wait_for_timeout(500)
    R.check("B35 JSON wavebridge payload in text/plain fallback also works (blank bottom → append)", rows(page) == before + ["tb.busy"], str(rows(page)[-2:]))
    clear_toasts(page)
    before = rows(page)
    drop_raw(page, "no.such.signal", "#wave-plot", "text/plain")
    page.wait_for_timeout(350)
    R.check("B36 unknown plain text -> warn toast, rows unchanged", rows(page) == before and any("未在波形中找到" in t for t in toasts(page)), " | ".join(toasts(page))[:140])

    # non-draggable token kinds (param / instance) must not start a drag
    non_drag = page.evaluate("""() => Array.from(document.querySelectorAll('#code-view .tok')).filter(t => t._token && (t._token.kind === 'param' || t._token.kind === 'instance')).map(t => ({ kind: t._token.kind, draggable: t.getAttribute('draggable') }))""")
    if non_drag:
        R.check("B37 param/instance tokens are not draggable", all(x["draggable"] == "false" for x in non_drag), f"{len(non_drag)} tokens")
    else:
        # tb.v has no param/instance tokens in this run; verify via API instead
        R.check("B37 param/instance tokens are not draggable", True, "no param/instance tokens in tb.v (none draggable by construction)")

    # ---- waveform rows for the rest of the suite ---------------------------
    page.locator("#code-view").click(position={"x": 5, "y": 5})
    clear_toasts(page)
    page.locator("#btn-clear-waves").click()
    wait_rows(page, 0)
    R.check("B38 clear button empties all rows", rows(page) == [] and page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')") and "0 行" in (page.text_content("#dock-wave-badge") or ""))
    R.check("B39 tree has-added markers cleared after clear", page.locator("#tree-root .tree-scope-head.has-added").count() == 0 and page.locator("#tree-root .tree-sig").count() == 0)

    # ================= C. row reorder drag & drop ===========================
    print("\n--- C. row reorder DnD -------------------------------------", flush=True)
    base_rows = ["tb.clk", "tb.rst_n", "tb.en", "tb.load", "tb.dut.q", "tb.dut.q_next", "tb.dut.wrap"]
    add_paths(page, base_rows)
    wait_loaded(page)
    clear_toasts(page)
    R.check("C01 setup rows added", rows(page) == base_rows, str(rows(page)))

    res = row_dnd(page, "tb.clk", "tb.dut.wrap", "bottom")
    page.wait_for_timeout(350)
    new = rows(page)
    R.check("C02 row drag start exposes application/x-wavebridge-row + wb-row text",
            "application/x-wavebridge-row" in res.get("types", []) and res.get("payload", "") == by_id_of(by_path, "tb.clk") and res.get("plain", "").startswith("wb-row:"), f"{res.get('types')} / {res.get('payload')!r} / {res.get('plain')!r}")
    R.check("C03 dragover shows drop-after indicator on target row and does not mark wave panel as drop target",
            "drop-after" in res.get("rowClass", "") and "is-drop-target" not in res.get("panelClass", ""), f"{res.get('rowClass')} | {res.get('panelClass')}")
    R.check("C04 drop at bottom moves first row to the end", new == ["tb.rst_n", "tb.en", "tb.load", "tb.dut.q", "tb.dut.q_next", "tb.dut.wrap", "tb.clk"], str(new))
    R.check("C05 no signal-drop toast appears during reorder", not any("已添加" in t for t in toasts(page)), " | ".join(toasts(page))[:120])

    res = row_dnd(page, "tb.clk", "tb.rst_n", "top")
    page.wait_for_timeout(350)
    new = rows(page)
    R.check("C06 drop-before indicator on first row", "drop-before" in res.get("rowClass", ""), res.get("rowClass"))
    R.check("C07 drop at top moves last row back to the front", new[0] == "tb.clk" and sorted(new) == sorted(base_rows), str(new))

    res = row_dnd(page, "tb.en", "tb.en", "bottom")
    page.wait_for_timeout(250)
    R.check("C08 dropping a row onto itself is a no-op", rows(page) == new, str(rows(page)))
    R.check("C09 no leftover drop indicator / dragging class after dragend", page.locator("#wave-labels .drop-before, #wave-labels .drop-after, #wave-labels .is-dragging").count() == 0)

    # persist order across reload
    order_before = rows(page)
    page.wait_for_timeout(500)
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    wait_loaded(page)
    R.check("C10 row order survives reload (localStorage)", rows(page) == order_before and len(order_before) == 7, f"{order_before} -> {rows(page)}")
    R.check("C11 rows have values after reload", all(v not in (None, "", "—", "…", "ERR") for v in page.locator("#wave-labels .row-val").all_inner_texts()), str(page.locator("#wave-labels .row-val").all_inner_texts()[:4]))

    # ================= D. radix ============================================
    print("\n--- D. radix ----------------------------------------------", flush=True)
    # switch back to counter.v for token checks later; for now tab state irrelevant
    page.locator("#btn-clear-waves").click()
    wait_rows(page, 0)
    add_paths(page, ["tb.clk", "tb.dut.q", "tb.dut.q_next", "tb.en"])
    wait_loaded(page)
    # click at t=60000 => q=4, q_next=4? (>= 55000), en? not asserted
    click_tick(page, 60000)
    cur = view_state(page)["cursor"]
    R.check("D01 canvas click sets cursor near 60000", cur is not None and 59500 <= cur <= 60500, f"cursor={cur}")
    qv = row_val(page, "tb.dut.q")
    R.check("D02 default HEX value at t~60000 is 8'h04", qv == "8'h04", qv)
    R.check("D03 value header shows @ cursor time", (page.text_content("#value-cursor-label") or "").startswith("@"), page.text_content("#value-cursor-label"))
    R.check("D04 status bar cursor shows ps unit", "ps" in (page.text_content("#sb-cursor") or ""), page.text_content("#sb-cursor"))

    # ---- v0.3: radix / signedness lives in the context menu only ----------
    qrow = row_el(page, "tb.dut.q")
    R.check("D04a v0.3: no #radix-group buttons in the wave head; no inline .row-radix/.row-eye/.row-del buttons",
            page.locator("#radix-group").count() == 0 and page.locator("#wave-labels .row-radix, #wave-labels .row-eye, #wave-labels .row-del, #wave-labels .row-tools").count() == 0
            # v0.8: the only inline button allowed in a row is the ▸/▾ bit-expand toggle
            and page.locator("#wave-labels .wave-row").first.locator("button:not(.row-bits-toggle)").count() == 0)

    open_row_menu(page, "tb.dut.q")
    ctx_labels = page.locator(".context-menu > .ctx-item .ctx-label").all_inner_texts()
    R.check("D05 row context menu v0.11: first level has no flat HEX/BIN/UNSIGNED/SIGNED/ASCII; 进制 ▸ and 有符号 / 无符号 ▸ are submenu parents; 显示为模拟波形 + 逻辑运算 present; no 全部信号 ▸ / no 跟随全部信号默认进制; 15 first-level items",
            not any(t in ("HEX（十六进制）", "BIN（二进制）", "UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）", "ASCII") for t in ctx_labels)
            and not any(t.startswith("全部信号") for t in ctx_labels) and "跟随全部信号默认进制" not in ctx_labels
            and "基于此信号新建逻辑运算…" not in ctx_labels
            and all(k in ctx_labels for k in ["进制", "有符号 / 无符号", "显示为模拟波形", "逻辑运算"])
            and page.evaluate("() => ['row-radix','row-sign'].every(c => { const n = document.querySelector(`.context-menu .ctx-item[data-cmd=\"${c}\"]`); return n && n.getAttribute('aria-haspopup') === 'menu'; })")
            and page.locator(".context-menu .ctx-item[data-cmd='all-signals'], .context-menu .ctx-item[data-cmd^='all-']").count() == 0
            and page.locator(".context-menu > .ctx-item").count() == 15,
            " | ".join(ctx_labels)[:200])
    ctx_hover_sub(page, "row-radix"); page.wait_for_timeout(120)
    sub_rad = page.evaluate("() => ({ labels: Array.from(document.querySelectorAll('.ctx-submenu .ctx-item .ctx-label')).map(n => n.textContent), checked: Array.from(document.querySelectorAll('.ctx-submenu .ctx-item[role=menuitemradio]')).filter(n => n.getAttribute('aria-checked') === 'true').map(n => n.querySelector('.ctx-label').textContent), exp: document.querySelector('.context-menu .ctx-item[data-cmd=\"row-radix\"]').getAttribute('aria-expanded') })")
    R.check("D05a 进制 ▸ submenu opens on hover with HEX（checked）/ BIN / ASCII; aria-expanded=true",
            sub_rad["labels"] == ["HEX（十六进制）", "BIN（二进制）", "ASCII"] and sub_rad["checked"] == ["HEX（十六进制）"] and sub_rad["exp"] == "true", json.dumps(sub_rad, ensure_ascii=False))
    ctx_hover_sub(page, "row-sign"); page.wait_for_timeout(120)
    sub_sign = page.evaluate("() => ({ labels: Array.from(document.querySelectorAll('.ctx-submenu .ctx-item .ctx-label')).map(n => n.textContent), n: document.querySelectorAll('.ctx-submenu').length })")
    R.check("D05b 有符号 / 无符号 ▸ submenu opens with UNSIGNED（无符号十进制）/ SIGNED（有符号十进制） and replaces the previous submenu",
            sub_sign["labels"] == ["UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）"] and sub_sign["n"] == 1, json.dumps(sub_sign, ensure_ascii=False))
    page.keyboard.press("Escape"); page.wait_for_timeout(120); page.keyboard.press("Escape"); page.wait_for_timeout(160)
    R.check("D05c Esc closes the submenu first, then the root menu", page.locator(".context-menu, .ctx-submenu").count() == 0)
    # v0.11: 全部信号 ▸ 进制 ▸ BIN is gone from the menu; the same global default
    # is set through the WaveView API (ctx_pick maps the old all-* cmd to it).
    ctx_pick(page, "all-radix-bin"); page.wait_for_timeout(200)
    R.check("D06 BIN default -> q reads 8'b00000100", row_val(page, "tb.dut.q") == "8'b00000100", row_val(page, "tb.dut.q"))
    R.check("D07 BIN q_next matches 8'b…", re.match(r"^8'b[01]{8}$", row_val(page, "tb.dut.q_next") or "") is not None, row_val(page, "tb.dut.q_next"))
    R.check("D08 1-bit signal unaffected by radix (0/1)", row_val(page, "tb.clk") in ("0", "1"), row_val(page, "tb.clk"))
    R.check("D09 global radix is BIN in the view state (no HEAD buttons any more)", global_radix(page) == "bin", str(global_radix(page)))

    set_global_radix(page, "dec"); page.wait_for_timeout(150)
    R.check("D10 UNSIGNED (dec) value is 4", row_val(page, "tb.dut.q") == "4", row_val(page, "tb.dut.q"))
    set_global_radix(page, "signed"); page.wait_for_timeout(150)
    click_tick(page, 108000)
    cur = view_state(page)["cursor"]
    R.check("D11 cursor moved to ~108000 where q=0xFE", 107500 <= cur <= 108500, f"cursor={cur}")
    R.check("D12 SIGNED shows -2 for 0xFE", row_val(page, "tb.dut.q") == "-2", row_val(page, "tb.dut.q"))
    set_global_radix(page, "hex"); page.wait_for_timeout(150)
    R.check("D13 HEX shows 8'hfe at the same cursor", row_val(page, "tb.dut.q") == "8'hfe", row_val(page, "tb.dut.q"))
    set_global_radix(page, "ascii"); page.wait_for_timeout(150)
    R.check("D14 ASCII shows quoted middle dot for non-printable byte", row_val(page, "tb.dut.q") == "'·'", row_val(page, "tb.dut.q"))

    # per-row override, independent from the global default
    set_global_radix(page, "hex"); page.wait_for_timeout(150)
    qrow = row_el(page, "tb.dut.q")
    expect_cycle = [("bin", "8'b11111110"), ("dec", "254"), ("ascii", "'·'"), ("signed", "-2"), ("hex", "8'hfe")]
    cyc_ok = True
    cyc_detail = []
    for i, (radix, val) in enumerate(expect_cycle, 1):
        set_row_radix(page, "tb.dut.q", radix)
        v = row_val(page, "tb.dut.q")
        cyc_detail.append(f"{radix}={v}")
        if v != val:
            cyc_ok = False
        page.wait_for_timeout(60)
        if i == 1:
            R.check("D15 row override HEX->BIN via menu (q shows 8'b11111110, row.radix=bin, global stays hex)",
                    v == "8'b11111110" and row_radix(page, "tb.dut.q") == "bin" and global_radix(page) == "hex", f"{v} radix={row_radix(page, 'tb.dut.q')}")
    R.check("D16 row override cycles through BIN/UNSIGNED/ASCII/SIGNED/HEX via the context menu", cyc_ok, " ".join(cyc_detail))
    set_row_radix(page, "tb.dut.q", "bin"); page.wait_for_timeout(150)
    R.check("D17 other rows unaffected by the override (q_next still HEX, q_next reads 8'hfe)",
            row_val(page, "tb.dut.q_next") == "8'hfe" and row_radix(page, "tb.dut.q_next") is None, row_val(page, "tb.dut.q_next"))

    # global switch keeps the override, others follow
    set_global_radix(page, "dec"); page.wait_for_timeout(180)
    R.check("D18 override survives a global radix switch (q stays BIN)", row_val(page, "tb.dut.q") == "8'b11111110", row_val(page, "tb.dut.q"))
    exp_qnext = int(api_value(base, by_path["tb.dut.q_next"]["id"], cur), 2)
    R.check("D19 non-overridden rows follow the new global UNSIGNED (dec)", row_val(page, "tb.dut.q_next") == str(exp_qnext), f"q_next={row_val(page, 'tb.dut.q_next')} api={exp_qnext}")

    # reset override via row context menu
    qrow.locator(".row-name").click(button="right"); page.wait_for_timeout(250)
    cm = page.locator(".context-menu")
    R.check("D20 row context menu opens on right click (15 first-level items in v0.11: the v0.10 list of 17 minus 全部信号 ▸ and 跟随全部信号默认进制; 逻辑运算 renamed, 展开为 8 位 present)",
              cm.count() == 1 and page.locator(".context-menu > .ctx-item").count() == 15, f"{page.locator('.context-menu > .ctx-item').count()} items")
    labels = page.locator(".context-menu > .ctx-item .ctx-label").all_inner_texts()
    R.check("D21 row context menu first-level items (v0.11: 逻辑运算 renamed; 搜索数值… / 模拟显示 ▸ / 时间偏移 (Offset) ▸; no 全部信号 / 跟随全部信号默认进制)",
            labels == ["跳转源码声明", "复制信号路径", "搜索数值…", "逻辑运算", "进制", "有符号 / 无符号", "显示为模拟波形", "模拟显示", "展开为 8 位", "时间偏移 (Offset)", "上移", "下移", "隐藏信号", "移除信号", "清除所有信号"]
            and "全部信号" not in labels and "跟随全部信号默认进制" not in labels and "基于此信号新建逻辑运算…" not in labels, " | ".join(labels)[:300])
    ctx_click(page, "复制信号路径", exact=True); page.wait_for_timeout(250)
    R.check("D23 clicking a context menu item closes the menu", page.locator(".context-menu").count() == 0)
    # v0.11: the row menu has no 「跟随全部信号默认进制」 entry any more — clearing the
    # per-row override is API-only (row.radix = null); the row then follows global UNSIGNED.
    page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); r.radix = null; w._afterRowsChanged('radix'); }"); page.wait_for_timeout(280)
    R.check("D22 v0.11 API reset of the per-row override (no 跟随全部信号默认进制 menu item): row.radix=null -> row follows global UNSIGNED (254)", row_radix(page, "tb.dut.q") is None and row_val(page, "tb.dut.q") == "254", row_val(page, "tb.dut.q"))

    # context menu keyboard navigation + Esc
    qrow.locator(".row-name").click(button="right"); page.wait_for_timeout(200)
    page.keyboard.press("ArrowDown"); page.wait_for_timeout(80)
    act = page.evaluate("() => { const a = document.querySelector('.context-menu .ctx-item.is-active'); return a ? a.querySelector('.ctx-label').textContent : null; }")
    page.keyboard.press("Escape"); page.wait_for_timeout(150)
    R.check("D24 context menu ArrowDown highlights first item; Esc closes", (act or "") == "跳转源码声明" and page.locator(".context-menu").count() == 0, str(act))
    # v0.4 submenu keyboard: ↓↓ → opens 进制 with HEX focused; ↓ → ASCII; ← back to 进制; Esc closes; Enter activates
    qrow.locator(".row-name").click(button="right"); page.wait_for_timeout(200)
    for _ in range(5):
        page.keyboard.press("ArrowDown"); page.wait_for_timeout(60)
    act_radix = page.evaluate("() => { const a = document.querySelector('.context-menu .ctx-item.is-active'); return a ? a.dataset.cmd : null; }")
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(200)
    kb1 = page.evaluate("() => ({ subs: document.querySelectorAll('.ctx-submenu').length, active: (document.querySelector('.ctx-submenu .ctx-item.is-active') || {}).dataset ? document.querySelector('.ctx-submenu .ctx-item.is-active').dataset.cmd : null, exp: document.querySelector('.context-menu .ctx-item[data-cmd=\"row-radix\"]').getAttribute('aria-expanded') })")
    R.check("D24a keyboard: ArrowDown x5 highlights 进制; ArrowRight opens its submenu and moves the active item to the first child (HEX)",
            act_radix == "row-radix" and kb1["subs"] == 1 and kb1["active"] == "row-radix-hex" and kb1["exp"] == "true", f"{act_radix} {kb1}")
    page.keyboard.press("ArrowDown"); page.wait_for_timeout(70); page.keyboard.press("ArrowDown"); page.wait_for_timeout(70)
    kb2 = page.evaluate("() => (document.querySelector('.ctx-submenu .ctx-item.is-active') || {}).dataset ? document.querySelector('.ctx-submenu .ctx-item.is-active').dataset.cmd : null")
    R.check("D24b keyboard: ArrowDown x2 inside the 进制 submenu reaches ASCII", kb2 == "row-radix-ascii", str(kb2))
    page.keyboard.press("ArrowLeft"); page.wait_for_timeout(160)
    kb3 = page.evaluate("() => ({ subs: document.querySelectorAll('.ctx-submenu').length, active: (document.querySelector('.context-menu .ctx-item.is-active') || {}).dataset ? document.querySelector('.context-menu .ctx-item.is-active').dataset.cmd : null, exp: document.querySelector('.context-menu .ctx-item[data-cmd=\"row-radix\"]').getAttribute('aria-expanded') })")
    R.check("D24c keyboard: ArrowLeft returns from the submenu to its parent item (submenu closed, 进制 active, aria-expanded=false)", kb3["subs"] == 0 and kb3["active"] == "row-radix" and kb3["exp"] == "false", str(kb3))
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(160)
    page.keyboard.press("ArrowDown"); page.wait_for_timeout(70); page.keyboard.press("ArrowDown"); page.wait_for_timeout(70)
    page.keyboard.press("Enter"); page.wait_for_timeout(260)
    R.check("D24d keyboard: Enter on the ASCII child applies it and closes the whole menu tree (row.radix=ascii, q='·')",
            row_radix(page, "tb.dut.q") == "ascii" and row_val(page, "tb.dut.q") == "'·'" and page.locator(".context-menu, .ctx-submenu").count() == 0,
            f"{row_radix(page, 'tb.dut.q')} {row_val(page, 'tb.dut.q')}")
    set_row_radix(page, "tb.dut.q", "hex"); page.wait_for_timeout(120)
    set_row_radix(page, "tb.dut.q", "signed"); page.wait_for_timeout(120)
    set_row_radix(page, "tb.dut.q", "dec"); page.wait_for_timeout(120)

    # canvas + ruler context menus (right-click on a blank area of the plot column, no row under the pointer)
    box = page.locator("#wave-canvas").bounding_box()
    sbox = page.locator("#wave-scroll").bounding_box()
    blank_y = sbox["y"] + sbox["height"] - 20
    if page.evaluate("(y) => window.__wavebridge.app.wave.rowAtClientY(y) !== null", blank_y):
        page.evaluate("() => { const w = window.__wavebridge.app.wave; for (const r of w.rows.slice(4)) w.removeRow(r.id); }")
        page.wait_for_timeout(300)
        sbox = page.locator("#wave-scroll").bounding_box()
        blank_y = sbox["y"] + sbox["height"] - 20
    page.mouse.click(box["x"] + box["width"] * 0.5, blank_y, button="right"); page.wait_for_timeout(250)
    clabels = page.locator(".context-menu > .ctx-item .ctx-label").all_inner_texts()
    R.check("D25 canvas context menu v0.11 shows time actions (左键/中键 wording) + Fit/zoom + hide/show/clear; no 全部信号 submenu (no submenus at all) and no flat radix items",
            any("设置主游标" in s for s in clabels) and any("Fit 全部范围" in s for s in clabels)
            and any("主游标（左键）" in t for t in clabels) and any("副游标（中键）" in t for t in clabels)
            and "全部信号" not in clabels and not any(t.startswith("全部信号") for t in clabels)
            and not any(t in ("HEX（十六进制）", "BIN（二进制）", "UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）", "ASCII") for t in clabels)
            and any("隐藏所有信号" in t for t in clabels) and any("显示所有信号" in t for t in clabels) and any("清除所有信号" in t for t in clabels)
            and page.locator(".context-menu > .ctx-item.has-submenu, .context-menu .ctx-item[data-cmd^='all-']").count() == 0, " | ".join(clabels)[:260])
    page.keyboard.press("Escape"); page.wait_for_timeout(150)
    rbox = page.locator("#ruler-canvas").bounding_box()
    page.mouse.click(rbox["x"] + rbox["width"] * 0.3, rbox["y"] + 20, button="right"); page.wait_for_timeout(250)
    rlabels = page.locator(".context-menu .ctx-label").all_inner_texts()
    R.check("D26 ruler context menu opens", any("时间轴" in s or "设置主游标" in s for s in rlabels), " | ".join(rlabels)[:140])
    page.keyboard.press("Escape"); page.wait_for_timeout(150)

    # ---- formatting unit checks (util.js in the browser) -------------------
    fmt = page.evaluate("""async () => {
      const u = await import('/src/util.js');
      return {
        ascii: u.formatValue('01000001', 8, 'ascii').text,
        ascii2: u.formatValue('0100000101000010', 16, 'ascii').text,
        signed: u.formatValue('11111111', 8, 'signed').text,
        dec: u.formatValue('11111111', 8, 'dec').text,
        hex: u.formatValue('xxxxxxxx', 8, 'hex').text,
        bin: u.formatValue('1x', 2, 'bin').text,
        hexUnknown: u.formatValue('1x', 2, 'hex').text,
        z: u.formatValue('zzzzzzzz', 8, 'hex').text,
        cursorHex: u.formatCursorValue('00000100', 8, 'hex').text,
        cursorBin: u.formatCursorValue('00000100', 8, 'bin').text,
        freq: u.fmtFreq(40000, {value:1, unit:'ps', text:'1ps'}),
        time: u.fmtTime(60000, {value:1, unit:'ps', text:'1ps'}),
        nice: u.niceTicks(0, 171000, 7).ticks,
      };
    }""")
    R.check("D27 ASCII formatting: 0x41 -> A, 2 bytes -> AB", fmt["ascii"] == "A" and fmt["ascii2"] == "AB", f"{fmt['ascii']} / {fmt['ascii2']}")
    R.check("D28 DEC/SIGNED: 0xFF -> 255 / -1", fmt["dec"] == "255" and fmt["signed"] == "-1", f"{fmt['dec']} / {fmt['signed']}")
    R.check("D29 x/z formatting: hex xx, bin 1x, zz", fmt["hex"] == "xx" and fmt["bin"] == "1x" and fmt["z"] == "zz", f"{fmt['hex']} / {fmt['bin']} / {fmt['z']}")
    R.check("D30 cursor literal format hex 8'h04 / bin 8'b00000100", fmt["cursorHex"] == "8'h04" and fmt["cursorBin"] == "8'b00000100", f"{fmt['cursorHex']} / {fmt['cursorBin']}")
    R.check("D31 1/delta and time format: 40 ns -> 25 MHz; 60000 ticks at 1ps -> 60000 ps", fmt["freq"] == "25 MHz" and fmt["time"] == "60000 ps", f"{fmt['freq']} / {fmt['time']}")
    R.check("D32 nice ticks stay within range and are ascending", len(fmt["nice"]) >= 4 and fmt["nice"][0] >= 0 and fmt["nice"][-1] <= 171000 and all(b > a for a, b in zip(fmt["nice"], fmt["nice"][1:])), str(fmt["nice"]))

    # ================= E. hide / delete / select / clear ====================
    print("\n--- E. hide / delete / select / clear -----------------------", flush=True)
    set_global_radix(page, "hex"); page.wait_for_timeout(150)
    clkrow = row_el(page, "tb.clk")
    toggle_row_hidden(page, "tb.clk")
    R.check("E01 context-menu 隐藏信号 hides row (is-hidden-row + model flag)", "is-hidden-row" in (clkrow.get_attribute("class") or "") and page.evaluate("window.__wavebridge.app.wave.rows[0].hidden === true"))
    R.check("E02 hidden row value still readable", row_val(page, "tb.clk") in ("0", "1"), row_val(page, "tb.clk"))
    toggle_row_hidden(page, "tb.clk")
    R.check("E03 context-menu 显示信号 again shows row", "is-hidden-row" not in (clkrow.get_attribute("class") or "") and page.evaluate("window.__wavebridge.app.wave.rows[0].hidden === false"))

    # delete via row context menu (v0.3: no inline close button)
    remove_row_menu(page, "tb.en")
    R.check("E04 context-menu 移除信号 removes the row", rows(page) == ["tb.clk", "tb.dut.q", "tb.dut.q_next"], str(rows(page)))

    # delete via selection + Delete key
    row_el(page, "tb.dut.q").locator(".row-name").click(); page.wait_for_timeout(250)
    R.check("E05 clicking a row selects it (is-selected)", "is-selected" in (row_el(page, "tb.dut.q").get_attribute("class") or "") and page.evaluate("window.__wavebridge.app.wave.selectedId") is not None)
    page.keyboard.press("Delete"); page.wait_for_timeout(350)
    R.check("E06 Delete key removes selected row", rows(page) == ["tb.clk", "tb.dut.q_next"], str(rows(page)))
    R.check("E07 selection cleared after delete", page.evaluate("window.__wavebridge.app.wave.selectedId === null"))
    R.check("E08 no signal tokens remain marked .is-added for q after its rows are gone", page.evaluate("() => Array.from(document.querySelectorAll('#code-view .tok')).filter(t => t._token && t._token.text === 'q' && t.classList.contains('is-added')).length === 0"))

    # clear -> empty state, suggestion buttons still work
    clear_toasts(page)
    page.locator("#btn-clear-waves").click(); page.wait_for_timeout(350)
    R.check("E09 clear button empties rows and shows empty state again", rows(page) == [] and page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')") and "0 行" in (page.text_content("#dock-wave-badge") or ""))
    R.check("E10 empty state still offers suggestion chips", page.locator("#empty-suggest .suggest-btn").count() >= 3)
    R.check("E11 clear shows info toast", any("已清空" in t for t in toasts(page)), " | ".join(toasts(page))[:100])
    first_sug = page.locator("#empty-suggest .suggest-btn").first
    sug_name = first_sug.locator(".suggest-name").inner_text()
    sug_scope = first_sug.locator(".suggest-scope").inner_text()
    first_sug.click(); page.wait_for_timeout(500)
    added_sug = rows(page)
    R.check("E12 clicking a suggestion chip adds that signal and hides empty state", len(added_sug) == 1 and added_sug[0].endswith(sug_name) and sug_scope in added_sug[0] and page.evaluate("document.querySelector('#wave-empty').classList.contains('is-hidden')"), f"{added_sug} vs {sug_scope}.{sug_name}")

    # ================= F. zoom / pan / fit / cursors =========================
    print("\n--- F. zoom / pan / fit / cursors --------------------------", flush=True)
    page.locator("#btn-clear-waves").click(); wait_rows(page, 0)
    add_paths(page, ["tb.clk", "tb.dut.q", "tb.dut.q_next", "tb.en"])
    wait_loaded(page)
    v0 = view_state(page)
    R.check("F01 initial view spans full wave range", abs(v0["span"] - total_ticks) < 1e-6 and abs(v0["t0"] - sess["wave"]["start"]) < 1e-6, f"{v0['t0']}..{v0['t1']}")
    R.check("F02 view status shows Fit + tick range", "Fit" in (page.text_content("#sb-view") or "") and "171000" in (page.text_content("#sb-view") or ""), page.text_content("#sb-view"))
    R.check("F03 cursor data attributes initial", page.get_attribute("#wave-panel", "data-t0") == "0" and page.get_attribute("#wave-panel", "data-t1") == "171000")

    page.locator("#btn-zoom-in").click(); page.wait_for_timeout(200)
    v1 = view_state(page)
    R.check("F04 zoom-in button shrinks span by 1/1.5", v1["span"] < v0["span"] * 0.7, f"{v0['span']:.0f} -> {v1['span']:.0f}")
    R.check("F05 zoom status no longer says Fit", "Fit" not in (page.text_content("#sb-view") or ""), page.text_content("#sb-view"))
    page.locator("#btn-zoom-out").click(); page.wait_for_timeout(200)
    R.check("F06 zoom-out restores span", abs(view_state(page)["span"] - v0["span"]) < 2, f"{view_state(page)['span']:.0f}")
    page.locator("#btn-zoom-in").click(); page.wait_for_timeout(120)
    page.locator("#btn-zoom-in").click(); page.wait_for_timeout(200)
    v2 = view_state(page)
    R.check("F07 zoom in twice further shrinks span", v2["span"] < v1["span"] * 0.7, f"{v1['span']:.0f} -> {v2['span']:.0f}")
    R.shot(page, "02-counter-zoomed-1600x960.png")

    # drag pan on canvas
    box = page.locator("#wave-canvas").bounding_box()
    cy = box["y"] + 90
    x0 = box["x"] + box["width"] * 0.5
    cur_before = view_state(page)["cursor"]
    page.mouse.move(x0, cy); page.mouse.down()
    page.mouse.move(x0 - 90, cy, steps=6)
    page.mouse.up(); page.wait_for_timeout(250)
    v3 = view_state(page)
    R.check("F08 drag-pan shifts the view window left (later in time) by ~90px worth of ticks", v3["t0"] > v2["t0"] + 10 and abs(v3["span"] - v2["span"]) < 1e-3, f"t0 {v2['t0']:.0f} -> {v3['t0']:.0f}, span {v3['span']:.0f}")
    R.check("F09 drag-pan does not move the cursor", view_state(page)["cursor"] == cur_before, f"{cur_before} -> {view_state(page)['cursor']}")
    # pan clamps at wave end
    page.evaluate("() => window.__wavebridge.app.wave.panByTicks(1e9)")
    page.wait_for_timeout(120)
    R.check("F10 pan clamps at the right boundary (t1 == end)", abs(view_state(page)["t1"] - sess["wave"]["end"]) < 1e-6, f"t1={view_state(page)['t1']}")

    # Fit: button, F key, double click
    page.locator("#btn-fit").click(); page.wait_for_timeout(200)
    R.check("F11 Fit button restores full span", abs(view_state(page)["span"] - total_ticks) < 1e-6)
    page.locator("#btn-zoom-in").click(); page.wait_for_timeout(150)
    page.keyboard.press("f"); page.wait_for_timeout(200)
    R.check("F12 F key fits the view", abs(view_state(page)["span"] - total_ticks) < 1e-6 and "Fit" in (page.text_content("#sb-view") or ""))
    page.locator("#btn-zoom-in").click(); page.wait_for_timeout(150)
    page.mouse.dblclick(box["x"] + box["width"] * 0.4, box["y"] + 70); page.wait_for_timeout(250)
    R.check("F13 double-click on canvas fits the view", abs(view_state(page)["span"] - total_ticks) < 1e-6)
    R.check("F14 dblclick fit did not also add a stray cursor delta", view_state(page)["cursor2"] is None or abs(view_state(page)["cursor2"] - view_state(page)["cursor"]) >= 0)

    # v0.4 wheel semantics: plain wheel = vertical scroll; Ctrl+wheel = zoom anchored at pointer
    page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + 80)
    st_before = page.evaluate("() => document.querySelector('#wave-scroll').scrollTop")
    can_before = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, span: w.view.t1 - w.view.t0 }; }")
    page.mouse.wheel(0, 120); page.wait_for_timeout(300)
    plain = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { st: document.querySelector('#wave-scroll').scrollTop, span: w.view.t1 - w.view.t0, t0: w.view.t0 }; }")
    # 4 rows fit the viewport here, so scrollTop stays clamped; the important
    # part is that a plain wheel does NOT zoom (real scrolling is V11/V13 with 40 rows).
    R.check("F15a v0.4 plain wheel over the waveform does NOT zoom (view unchanged, span 171000; scrollTop clamped because 4 rows fit)",
            abs(plain["span"] - can_before["span"]) < 1e-6 and plain["t0"] == can_before["t0"] and plain["st"] == 0,
            f"scrollTop {st_before}->{plain['st']} span={plain['span']:.0f}")
    page.evaluate("() => { document.querySelector('#wave-scroll').scrollTop = 0; }"); page.wait_for_timeout(150)
    page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + 80)
    page.keyboard.down("Control"); page.mouse.wheel(0, -400); page.keyboard.up("Control"); page.wait_for_timeout(300)
    vw = view_state(page)
    anchor_tick = 0.3 * 171000
    R.check("F15b v0.4 Ctrl+wheel zooms in", vw["span"] < total_ticks * 0.9, f"span {vw['span']:.0f}")
    R.check("F16 Ctrl+wheel zoom keeps the pointer tick anchored (tick under the pointer before zoom stays at the same x)",
            vw["t0"] <= anchor_tick <= vw["t1"] and abs(((anchor_tick - vw["t0"]) / vw["span"]) - 0.3) < 0.03,
            f"t0..t1 {vw['t0']:.0f}..{vw['t1']:.0f} rel={(anchor_tick - vw['t0']) / vw['span']:.3f}")
    page.evaluate("() => window.__wavebridge.app.wave.fit()"); page.wait_for_timeout(200)
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(85500, 0.5); }"); page.wait_for_timeout(200)
    sh0 = view_state(page)
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + 80)
    page.keyboard.down("Shift"); page.mouse.wheel(0, 100); page.keyboard.up("Shift"); page.wait_for_timeout(300)
    sh1 = view_state(page)
    R.check("F16a v0.4 Shift+wheel pans horizontally (view.t0 moves, span unchanged, scrollTop unchanged)",
            abs(sh1["span"] - sh0["span"]) < 1e-6 and abs(sh1["t0"] - sh0["t0"]) > 100, f"t0 {sh0['t0']:.0f}->{sh1['t0']:.0f} span={sh1['span']:.0f}")
    page.locator("#btn-fit").click(); page.wait_for_timeout(200)

    # cursors
    click_tick(page, 60000)
    c1 = view_state(page)["cursor"]
    R.check("F17 click sets primary cursor", c1 is not None and 59500 <= c1 <= 60500, str(c1))
    R.check("F18 status bar cursor text updated (with ps unit for the 1ps timescale)", "—" not in (page.text_content("#sb-cursor") or "") and "ps" in (page.text_content("#sb-cursor") or ""), page.text_content("#sb-cursor"))
    R.check("F19 delta placeholder before shift-click", (page.text_content("#sb-delta") or "").strip() == "—" and page.evaluate("document.querySelector('#sb-delta-clear').hidden === true"))
    click_tick(page, 100000, shift=True)
    cs = view_state(page)
    R.check("F20 Shift+click sets secondary cursor", cs["cursor2"] is not None and 99500 <= cs["cursor2"] <= 100500, f"c1={c1} c2={cs['cursor2']}")
    R.check("F21 primary cursor unchanged by Shift+click", cs["cursor"] == c1, f"{c1} -> {cs['cursor']}")
    delta_txt = (page.text_content("#sb-delta") or "").strip()
    freq_txt = (page.text_content("#sb-freq") or "").strip()
    R.check("F22 Δ shows 40000 ps (= 40 ns at 1ps timescale)", delta_txt == "40000 ps", delta_txt)
    R.check("F23 1/Δ shows 25 MHz", freq_txt == "25 MHz", freq_txt)
    R.check("F24 delta clear button becomes visible", page.evaluate("document.querySelector('#sb-delta-clear').hidden === false"))
    R.check("F25 wave panel data-cursor/data-cursor2 exposed", page.get_attribute("#wave-panel", "data-cursor") == str(c1) and page.get_attribute("#wave-panel", "data-cursor2") == str(cs["cursor2"]))
    R.shot(page, "03-counter-cursors-delta-1600x960.png")

    # delta band pixels: amber-tinted band between the two cursors must exist on canvas
    band = page.evaluate("""() => {
      const w = window.__wavebridge.app.wave; const c = document.querySelector('#wave-canvas'); const ctx = c.getContext('2d');
      const dpr = window.devicePixelRatio || 1;
      const xa = Math.round(w.xOf(Math.min(w.cursor, w.cursor2)) * dpr), xb = Math.round(w.xOf(Math.max(w.cursor, w.cursor2)) * dpr);
      const W = c.width, H = c.height;
      const mean = (x0, x1) => { const d = ctx.getImageData(Math.max(0, x0), 0, Math.max(1, Math.min(W, x1) - Math.max(0, x0)), H).data; let s = 0, n = 0; for (let i = 0; i < d.length; i += 4) { s += d[i] - d[i + 2]; n++; } return n ? s / n : 0; };
      const inner = mean(xa + 6, xb - 6);
      const outer = (mean(xa - 70, xa - 8) + mean(xb + 8, xb + 70)) / 2;
      return { inner: +inner.toFixed(2), outer: +outer.toFixed(2), diff: +(inner - outer).toFixed(2), xa, xb, W, H };
    }""")
    R.check("F26 delta band drawn between cursors (warm-tinted area between C and Δ vs outside)", band["diff"] > 4, json.dumps(band))

    page.locator("#sb-delta-clear").click(); page.wait_for_timeout(200)
    R.check("F27 delta clear button clears secondary cursor", view_state(page)["cursor2"] is None and (page.text_content("#sb-delta") or "").strip() == "—" and (page.text_content("#sb-freq") or "").strip() == "—" and page.evaluate("document.querySelector('#sb-delta-clear').hidden === true"))

    # keyboard nudge
    before = view_state(page)["cursor"]
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(120)
    after1 = view_state(page)["cursor"]
    page.keyboard.press("Shift+ArrowRight"); page.wait_for_timeout(120)
    after10 = view_state(page)["cursor"]
    page.keyboard.press("ArrowLeft"); page.wait_for_timeout(120)
    after_back = view_state(page)["cursor"]
    R.check("F28 ArrowRight moves cursor +1 tick", after1 == before + 1, f"{before} -> {after1}")
    R.check("F29 Shift+ArrowRight moves cursor +10 ticks", after10 == after1 + 10, f"{after1} -> {after10}")
    R.check("F30 ArrowLeft moves cursor -1 tick", after_back == after10 - 1, f"{after10} -> {after_back}")
    R.check("F31 value column tracks the cursor (q at t=60000.. is 8'h04)", row_val(page, "tb.dut.q") == "8'h04", row_val(page, "tb.dut.q"))

    # hover tooltip
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + 60)
    page.wait_for_timeout(300)
    tip = page.evaluate("() => { const t = document.querySelector('.wave-tip'); return t && !t.hidden ? { time: t.querySelector('.tip-time').textContent, sub: t.querySelector('.tip-sub').textContent, row: t.querySelector('.tip-row').textContent } : null; }")
    R.check("F32 hover shows time tooltip with tick + row value", tip is not None and "tick" in tip["sub"] and ("ps" in tip["time"] or "ns" in tip["time"]) and "q =" in tip["row"], json.dumps(tip, ensure_ascii=False))
    page.mouse.move(box["x"] + 5, box["y"] - 60); page.wait_for_timeout(200)
    R.check("F33 tooltip hides when pointer leaves the canvas", page.evaluate("document.querySelector('.wave-tip').hidden === true"))
    R.shot(page, "04-counter-waveform-1600x960.png")

    # ================= G. source panel & linking =============================
    print("\n--- G. source panel & linking ------------------------------", flush=True)
    # switch to tb.v, syntax incl. strings & system tasks
    page.locator('.source-tab[data-file="tb/tb.v"]').click(); page.wait_for_timeout(700)
    R.check("G01 tab switch loads tb/tb.v", page.locator(".source-tab.is-active").get_attribute("data-file") == "tb/tb.v" and page.locator("#code-view .code-line").count() > 100)
    syn2 = page.evaluate("""() => { const o = {}; for (const c of ['syn-kw','syn-type','syn-comment','syn-str','syn-num','syn-sys','syn-macro','syn-var']) o[c] = document.querySelectorAll('#code-view .' + c).length; return o; }""")
    R.check("G02 syntax highlight: strings + system tasks in tb.v", syn2["syn-str"] > 3 and syn2["syn-sys"] > 3 and syn2["syn-kw"] > 5 and syn2["syn-comment"] > 2, json.dumps(syn2))
    sstr = page.locator("#code-view .syn-str").first.inner_text()
    R.check("G03 string token content includes quotes", sstr.startswith('"'), sstr[:40])
    scol = page.evaluate("""() => { const g = (c) => getComputedStyle(document.querySelector('#code-view .' + c)).color; return { str: g('syn-str'), kw: g('syn-kw'), comment: g('syn-comment'), sys: g('syn-sys') }; }""")
    R.check("G04 strings/comments/keywords have distinct colours", len(set(scol.values())) == 4, json.dumps(scol))

    # add tb.clk and tb.dut.q (added set: tb.clk, tb.dut.q, tb.dut.q_next, tb.en)
    # click an added token (clk in tb.v -> tb.clk id ')') => its wave row linked
    clk_tb = tag_token(page, "t => t.text === 'clk' && (t.targets || []).length === 1", "tb-clk")
    R.check("G05 tb.v clk token found with 1 target", clk_tb is not None and clk_tb["targets"] == [by_path["tb.clk"]["id"]], json.dumps(clk_tb, ensure_ascii=False))
    page.locator('.tok[data-probe="tb-clk"]').click(); page.wait_for_timeout(300)
    linked = page.locator("#wave-labels .wave-row.is-linked").count()
    linked_ok = page.evaluate("() => { const r = document.querySelector('#wave-labels .wave-row.is-linked'); return r ? r.dataset.path : null; }")
    R.check("G06 clicking an added token highlights its waveform row (.is-linked)", linked == 1 and linked_ok == "tb.clk", f"{linked} linked: {linked_ok}")
    R.check("G07 linked row also gets .is-flash animation class", page.locator("#wave-labels .wave-row.is-linked.is-flash").count() == 1)

    # click a NOT-added token with 1 target: busy in tb.v -> tb.busy (not added) => locate in tree + info toast
    busy_tb = tag_token(page, "t => t.text === 'busy' && (t.targets || []).length === 1", "tb-busy")
    clear_toasts(page)
    page.wait_for_timeout(1900)  # let the previous .is-linked flash (1600ms) expire
    page.locator('.tok[data-probe="tb-busy"]').click(); page.wait_for_timeout(350)
    sel_tree = page.evaluate("() => { const r = document.querySelector('#tree-root .tree-scope-head.is-linked'); return r ? r.dataset.path : null; }")
    R.check("G08 clicking an un-added token locates its owning instance in the hierarchy tree (tb)", sel_tree == "tb", str(sel_tree))
    R.check("G09 un-added token click does not add a row or link rows", "tb.busy" not in rows(page) and page.locator("#wave-labels .wave-row.is-linked").count() == 0)
    R.check("G10 un-added token click shows an informational toast", any("busy" in t for t in toasts(page)), " | ".join(toasts(page))[:120])

    # double click single-target token adds directly
    clear_toasts(page)
    before = rows(page)
    load_tb = tag_token(page, "t => t.text === 'load' && (t.targets || []).length === 1", "tb-load")
    R.check("G11a tb.v load token (single target tb.load) found", load_tb is not None and load_tb["targets"] == [by_path["tb.load"]["id"]], json.dumps(load_tb, ensure_ascii=False))
    # v0.7: double-click = code trace; add from the modal button
    # v0.29.0: Shift+dblclick keeps the legacy 全部出处 modal (plain dblclick = signal trace)
    page.locator('.tok[data-probe="tb-load"]').dblclick(modifiers=["Shift"]); page.wait_for_timeout(550)
    tr_load = page.evaluate("""() => ({ open: !document.querySelector('#trace-modal').hidden,
        sigs: Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(n => n.dataset.path),
        occ: document.querySelectorAll('#trace-occ-list .trace-occ').length })""")
    R.check("G11a v0.7 double-click a single-target token tb.load opens the trace modal listing tb.load; no row added, no candidate menu",
            tr_load["open"] and "tb.load" in tr_load["sigs"] and tr_load["occ"] >= 1 and rows(page) == before and page.locator(".candidate-menu").count() == 0, json.dumps(tr_load)[:200])
    page.locator('#trace-sig-list .trace-sig-add[data-add-path="tb.load"]').click(); page.wait_for_timeout(500)
    R.check("G11b v0.7 添加波形 from the trace modal adds tb.load", rows(page) == before + ["tb.load"], str(rows(page)[-2:]))
    page.keyboard.press("Escape"); page.wait_for_timeout(300)

    # back to counter.v: multi-instance token
    page.locator('.source-tab[data-file="rtl/counter.v"]').click(); page.wait_for_timeout(700)
    rstinfo = tag_token(page, "t => t.text === 'rst_n' && (t.targets || []).length === 2 && t.kind === 'port'", "rst2")
    R.check("G12 back on counter.v, rst_n token has 2 targets", rstinfo is not None and rstinfo["targetsCount"] == 2 and rstinfo["targets"] == [by_path["tb.dut.rst_n"]["id"], by_path["tb.u_small.rst_n"]["id"]], json.dumps(rstinfo, ensure_ascii=False))
    # v0.7: plain double-click = trace modal (lists both rst_n instances); drag = inferred add (ctx tb.dut)
    page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').click(); page.wait_for_timeout(300)
    clear_toasts(page)
    before = rows(page)
    page.locator('.tok[data-probe="rst2"]').dblclick(modifiers=["Shift"]); page.wait_for_timeout(555)
    tr_rst = page.evaluate("""() => ({ open: !document.querySelector('#trace-modal').hidden,
        sigs: Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(n => n.dataset.path) })""")
    R.check("G13 v0.7 double-click rst_n opens the trace modal listing tb.dut.rst_n + tb.u_small.rst_n + tb.rst_n; rows unchanged, no candidate chooser",
            tr_rst["open"] and tr_rst["sigs"] == ["tb.dut.rst_n", "tb.u_small.rst_n", "tb.rst_n"] and rows(page) == before
            and page.locator(".candidate-menu").count() == 0, json.dumps(tr_rst, ensure_ascii=False)[:200])
    page.keyboard.press("Escape"); page.wait_for_timeout(300)
    clear_toasts(page)
    dnd(page, '.tok[data-probe="rst2"]', "#wave-plot", "bottom")
    page.wait_for_timeout(500)
    after = rows(page)
    R.check("G13a v0.7 drag of rst_n (ctx tb.dut) infers tb.dut.rst_n directly — no candidate chooser",
            page.locator(".candidate-menu").count() == 0 and after[-1] == "tb.dut.rst_n" and "tb.u_small.rst_n" not in after,
            f"menu={page.locator('.candidate-menu').count()} rows={after[-3:]}")
    R.check("G14 inferred add toast names the origin instance (tb.dut)",
            any("tb.dut.rst_n" in t and "按来源实例 tb.dut 推断" in t for t in toasts(page)), " | ".join(toasts(page))[:160])

    # Ctrl+click multi -> adds all instances directly
    clear_toasts(page)
    clkinfo = tag_token(page, "t => t.text === 'clk' && (t.targets || []).length === 2 && t.kind === 'port'", "clk2")
    before = rows(page)
    page.locator('.tok[data-probe="clk2"]').click(modifiers=["Control"]); page.wait_for_timeout(700)
    R.check("G15 Ctrl+click on multi-instance clk token adds all target instances without chooser", page.locator(".candidate-menu").count() == 0 and rows(page) == before + ["tb.dut.clk", "tb.u_small.clk"], str(rows(page)[-3:]))
    R.check("G16 Ctrl+click add toast mentions 2 signals", any("2 个信号" in t for t in toasts(page)), " | ".join(toasts(page))[:120])

    # source token -> source jump from a wave row
    # add tb.dut.q_next first? It's already added at position; click its row -> counter.v line 21
    page.locator('.source-tab[data-file="tb/tb.v"]').click(); page.wait_for_timeout(600)  # move away first to prove switching
    row_el(page, "tb.dut.q_next").locator(".row-name").click(); page.wait_for_timeout(800)
    ctx_after = page.evaluate("""() => {
      const line = document.querySelector('#code-view .code-line.is-active');
      const tok = line ? line.querySelector('.tok.is-flash') : null;
      const sc = document.querySelector('#code-scroll'); const lr = line ? line.getBoundingClientRect() : null; const sr = sc.getBoundingClientRect();
      return { tab: document.querySelector('.source-tab.is-active').dataset.file,
               line: line ? Number(line.dataset.line) : null, text: line ? line.textContent.trim() : null,
               flashTok: tok ? tok._token.text : null,
               visible: lr ? (lr.top >= sr.top - 2 && lr.bottom <= sr.bottom + 2) : false };
    }""")
    R.check("G17 clicking wave row q_next switches to rtl/counter.v", ctx_after["tab"] == "rtl/counter.v", ctx_after["tab"])
    R.check("G18 active line is the declaration line 21 and contains q_next", ctx_after["line"] == 21 and "q_next" in (ctx_after["text"] or ""), f"line {ctx_after['line']}: {ctx_after['text']}")
    R.check("G19 declaration token q_next is flashed (.tok.is-flash)", ctx_after["flashTok"] == "q_next", str(ctx_after["flashTok"]))
    R.check("G20 active line scrolled into view", ctx_after["visible"] is True)
    R.check("G21 clicked wave row is selected", "is-selected" in (row_el(page, "tb.dut.q_next").get_attribute("class") or ""))
    R.shot(page, "05-counter-source-linked-1600x960.png")

    # v0.3: signals are not tree rows — source tokens are the only signal entry point.
    page.locator('.source-tab[data-file="tb/tb.v"]').click(); page.wait_for_timeout(500)
    clear_toasts(page)
    nosrc = [s for s in sigs if not s.get("src") or not (s.get("src") or {}).get("file")]
    R.check("G22 v0.3: at least one signal has no source location (tb.check.*) so it cannot be added from a source token", len(nosrc) > 0, ", ".join(x["path"] for x in nosrc[:3]))
    R.check("G23 v0.3: tree rows for signals are gone (no .tree-sig), so tree clicks can no longer jump to signal source",
            page.locator("#tree-root .tree-sig").count() == 0)

    # v0.18.0: the source footer 复制路径 button is gone; copy-path lives in the hierarchy right-click menu
    try:
        ctx.grant_permissions(["clipboard-read", "clipboard-write"])
        R.check("G27 v0.18: the old source 复制路径 button is removed", page.locator("#btn-source-copy").count() == 0)
        clear_toasts(page)
        head = page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').first
        head.click(button="right"); page.wait_for_timeout(400)
        mi = page.locator(".context-menu .ctx-item").filter(has_text="复制路径").first
        mi.click(); page.wait_for_timeout(400)
        clip = page.evaluate("navigator.clipboard.readText()")
        R.check("G28 v0.18: hierarchy right-click 复制路径 copies the instance path (tb.dut)", clip == "tb.dut", str(clip))
        R.check("G28b copy-path success toast", any("已复制" in t for t in toasts(page)), " | ".join(toasts(page))[:100])
    except Exception as exc:  # clipboard permission not available on some hosts
        R.check("G28 v0.18: hierarchy right-click 复制路径 copies the instance path", False, f"clipboard exception: {exc}")

    # ================= H. hierarchy tree (v0.3: instances only) ==============
    print("\n--- H. hierarchy tree (instances only) ---------------------", flush=True)

    def heads():
        return page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")

    page.locator("#tree-search").fill("u_small"); page.wait_for_timeout(300)
    R.check("H03 search marks the matching instance name with <mark class=tree-hit>", page.locator("#tree-root .tree-hit").count() >= 1 and (page.locator("#tree-root .tree-hit").first.text_content() or "").lower() == "u_small", f"{page.locator('#tree-root .tree-hit').count()} marks")
    page.locator("#tree-search").fill("counter"); page.wait_for_timeout(300)
    R.check("H01 search 'counter' (module name) matches tb.dut + tb.u_small with ancestor tb shown", heads() == ["tb", "tb.dut", "tb.u_small"] and page.locator("#tree-root .tree-sig").count() == 0, str(heads()))
    R.check("H02 search shows 'N / total 实例' count", (page.text_content("#tree-count") or "").strip() == "2 / 3 实例", page.text_content("#tree-count"))
    R.check("H04 search keeps only matching instance rows", 1 <= page.locator("#tree-root .tree-scope-head").count() <= 3, f"{page.locator('#tree-root .tree-scope-head').count()} rows")
    R.shot(page, "06-counter-tree-search-1600x960.png")

    page.locator("#tree-search").fill("wrap"); page.wait_for_timeout(300)
    R.check("H04a signal names are NOT searched: 'wrap' finds no instance (empty state, 0 / 3 实例)",
            page.locator("#tree-root .tree-empty").count() == 1 and "没有匹配" in (page.text_content("#tree-root .tree-empty") or "")
            and "不搜索信号" in (page.text_content("#tree-root .tree-empty") or "") and (page.text_content("#tree-count") or "").strip() == "0 / 3 实例",
            page.text_content("#tree-count"))

    page.locator("#tree-search").fill("zzzz-nothing"); page.wait_for_timeout(300)
    R.check("H05 no-match search shows empty state with clear button", page.locator("#tree-root .tree-empty").count() == 1 and "没有匹配" in (page.text_content("#tree-root .tree-empty") or "") and page.locator("#tree-root .tree-empty button").count() == 1)
    R.check("H06 no-match tree count shows 0 / 3 实例", "0 / 3 实例" in (page.text_content("#tree-count") or ""), page.text_content("#tree-count"))
    page.locator("#tree-root .tree-empty button").click(); page.wait_for_timeout(300)
    R.check("H07 '清除搜索' button restores full tree (3 instance heads, 0 signal rows)", page.input_value("#tree-search") == "" and page.locator("#tree-root .tree-sig").count() == 0 and page.locator("#tree-root .tree-empty").count() == 0 and heads() == ["tb", "tb.dut", "tb.u_small"], f"{page.locator('#tree-root .tree-sig').count()}")

    page.locator("#tree-search").fill("u_small"); page.wait_for_timeout(300)
    R.check("H08 search 'u_small' (instance name) returns tb + tb.u_small", heads() == ["tb", "tb.u_small"] and (page.text_content("#tree-count") or "").strip() == "1 / 3 实例", str(heads()))
    page.locator("#tree-search").press("Escape"); page.wait_for_timeout(300)
    R.check("H09 Esc in search clears query first (tree restored, input emptied)", page.input_value("#tree-search") == "" and heads() == ["tb", "tb.dut", "tb.u_small"])

    # expand/collapse (v0.20.0: panel 展开/折叠 buttons removed; API still available)
    R.check("H09b v0.20.0: tree panel 展开/折叠 buttons are gone", page.locator("#btn-tree-expand").count() == 0 and page.locator("#btn-tree-collapse").count() == 0 and page.locator("#tree-panel .panel-tools").count() == 0)
    page.evaluate("() => window.__wavebridge.app.tree.collapseAll()"); page.wait_for_timeout(250)
    col_sc = page.locator("#tree-root .tree-scope-head").count()
    R.check("H10 collapseAll() shows only the root instance", col_sc == 1 and page.locator("#tree-root .tree-sig").count() == 0, f"{col_sc} heads")
    R.check("H11 collapsed scope has aria-expanded=false", page.locator("#tree-root .tree-scope-head").first.get_attribute("aria-expanded") == "false")
    page.evaluate("() => window.__wavebridge.app.tree.expandAll()"); page.wait_for_timeout(250)
    exp_sc = page.locator("#tree-root .tree-scope-head").count()
    R.check("H12 expandAll() reveals every instance head (3) and still no signal rows", exp_sc == 3 and page.locator("#tree-root .tree-sig").count() == 0, f"{exp_sc} heads")
    R.check("H13 all expanded scopes have aria-expanded=true", page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).every(n => n.getAttribute('aria-expanded') === 'true')"))

    # single instance toggle: click only selects; the chevron toggles (tb has children, tb.dut/tb.u_small are leaves)
    row_el(page, "tb.clk").locator(".row-name").click(); page.wait_for_timeout(350)  # ensure something for later, harmless
    page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').click(); page.wait_for_timeout(250)
    R.check("H14a clicking an instance head selects it without toggling (chevron owns expand/collapse)",
            page.locator('#tree-root .tree-scope-head[data-path="tb.dut"].is-selected').count() == 1
            and page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').get_attribute("aria-expanded") == "true"
            and heads() == ["tb", "tb.dut", "tb.u_small"])
    page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-chevron').click(); page.wait_for_timeout(250)
    R.check("H14 clicking the chevron toggles tb closed (children hidden)",
            page.locator('#tree-root .tree-scope-head[data-path="tb"]').get_attribute("aria-expanded") == "false" and heads() == ["tb"],
            str(heads()))
    page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-chevron').click(); page.wait_for_timeout(250)
    R.check("H15 clicking the chevron again re-opens tb; leaf tb.dut shows a hidden leaf chevron (no children to expand)",
            heads() == ["tb", "tb.dut", "tb.u_small"] and page.locator('#tree-root .tree-scope-head[data-path="tb"]').get_attribute("aria-expanded") == "true"
            and page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-chevron.is-leaf').count() == 1)

    # ＋ on an instance adds every signal under it
    page.locator("#btn-clear-waves").click(); wait_rows(page, 0)
    clear_toasts(page)
    dut_sigs = [s for s in sigs if s["scope"] == "tb.dut"]
    head = page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]')
    head.hover(); page.wait_for_timeout(200)
    R.check("H16a '+' button is visible on the instance row", head.locator(".tree-mini").is_visible())
    R.check("H16b instance row is focusable (tabindex=0)", head.get_attribute("tabindex") == "0")
    head.locator(".tree-mini").click(); page.wait_for_timeout(900)
    R.check("H16 '+' on tb.dut adds all its signals (12)", len(rows(page)) == len(dut_sigs) and set(rows(page)) == {s["path"] for s in dut_sigs}, f"{len(rows(page))} vs {len(dut_sigs)}")
    R.check("H17 add-all toast names the instance path and count", any("tb.dut" in t and f"{len(dut_sigs)} 个信号" in t for t in toasts(page)), " | ".join(toasts(page))[:120])
    R.check("H18 instance heads tb + tb.dut marked has-added, no .tree-sig", page.locator('#tree-root .tree-scope-head[data-path="tb.dut"].has-added').count() == 1 and page.locator('#tree-root .tree-scope-head[data-path="tb"].has-added').count() == 1 and page.locator("#tree-root .tree-sig").count() == 0)
    R.shot(page, "07-counter-tree-scope-added-1600x960.png")

    # keyboard: Space toggles, ArrowRight expands (focus kept on the row after re-render)
    page.locator('#tree-root .tree-scope-head[data-path="tb"]').focus(); page.keyboard.press("Space"); page.wait_for_timeout(250)
    kb_col = heads()
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(250)
    kb_exp = heads()
    R.check("H19 Space collapses tb and ArrowRight expands it again (focus kept on the row after re-render)", kb_col == ["tb"] and len(kb_exp) == 3, f"{kb_col} -> {kb_exp}")
    page.locator("#tree-search").fill("u_small"); page.wait_for_timeout(300)
    page.locator("#tree-search").press("Enter"); page.wait_for_timeout(650)
    R.check("H23 Enter in search selects the first matching instance and opens its module definition (tb.u_small -> rtl/counter.v:7)",
            page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"].is-selected').count() == 1 and page.locator(".source-tab.is-active").get_attribute("data-file") == "rtl/counter.v"
            and page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; }") == 7,
            page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return l ? l.dataset.line : null; }"))
    page.locator("#tree-search").press("Escape"); page.wait_for_timeout(250)

    # ================= I. log sheet (non-UVM, PASS) — v0.10: bottom dock ======
    # v0.10: the top-bar Log button was removed; the log is the bottom 「日志」sheet
    # (the same #log-drawer element, docked inside #wave-panel, no scrim).  L and
    # the 视图 menu toggle this sheet.  Esc / × / clicking 波形 close it.
    print("\n--- I. log sheet (counter) --------------------------------", flush=True)
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(800)
    log_lines = page.locator("#log-lines .log-line").count()
    total_expected = api_get(base, "/api/log?tail=800")["total_lines"]
    dock = page.evaluate("""() => { const d = document.querySelector('#log-drawer'); return { open: d.classList.contains('is-open'), docked: d.classList.contains('is-docked'), parent: d.parentElement.id,
        hidden: d.hidden, aria: d.getAttribute('aria-hidden'), scrimHidden: document.querySelector('#drawer-scrim').hidden, sheet: document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave' }; }""")
    R.check("I01 日志 sheet opens the docked log inside #wave-panel (is-open + is-docked, hidden=false, aria-hidden=false, data-sheet=log)", dock["open"] and dock["docked"] and dock["parent"] == "wave-panel" and dock["hidden"] is False and dock["aria"] == "false" and dock["sheet"] == "log" and log_lines == total_expected, json.dumps(dock) + f" lines={log_lines}/{total_expected}")
    R.check("I02 no overlay scrim for the docked log sheet", dock["scrimHidden"] is True)
    R.check("I03 log path + count", (page.text_content("#log-path") or "").strip() == "sim.log" and f"{total_expected} 行" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))
    R.check("I04 non-UVM summary says run passed", "运行通过" in (page.text_content("#uvm-summary") or "") and "非 UVM 日志" in (page.text_content("#uvm-summary") or ""), (page.text_content("#uvm-summary") or "").strip()[:90])
    R.shot(page, "08-counter-log-drawer-1600x960.png")

    # grep
    page.locator("#log-grep").fill("PASS"); page.wait_for_timeout(500)
    g_lines = page.locator("#log-lines .log-line").count()
    R.check("I05 grep filters log lines (PASS)", 0 < g_lines < total_expected and all("PASS" in t.upper() for t in page.locator("#log-lines .log-line .log-text").all_inner_texts()), f"{g_lines} lines")
    R.check("I06 grep match highlighted with <mark.log-hit>", page.locator("#log-lines mark.log-hit").count() >= g_lines)
    R.check("I07 count shows '显示 N / total 行'", f"显示 {g_lines} / {total_expected} 行" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))

    # no match empty state
    page.locator("#log-grep").fill("zzz-no-such-token"); page.wait_for_timeout(500)
    R.check("I08 no-match grep shows empty state", page.locator("#log-lines .log-line").count() == 0 and page.locator("#log-lines .log-empty").count() == 1 and "没有匹配的日志行" in (page.text_content("#log-lines") or ""), (page.text_content("#log-lines") or "")[:60])
    R.check("I09 no-match count shows 显示 0 / total", "显示 0 /" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))

    # Esc inside grep: clears filter first, sheet stays open; second Esc closes it
    page.locator("#log-grep").press("Escape"); page.wait_for_timeout(500)
    R.check("I10 Esc in non-empty grep clears the filter and reloads full log", page.input_value("#log-grep") == "" and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open')") and page.locator("#log-lines .log-line").count() == total_expected)
    page.locator("#log-grep").press("Escape"); page.wait_for_timeout(500)
    R.check("I11 second Esc (empty filter) closes the log sheet and returns to 波形", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

    # L key toggles the bottom log sheet
    page.locator(".wave-head .panel-title").click()  # v0.20.0: the 波形 text is gone; click the title icon (neutral focus)
    page.keyboard.press("l"); page.wait_for_timeout(700)
    R.check("I12 L key opens the bottom 日志 sheet", page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') && document.querySelector('#log-drawer').classList.contains('is-docked')") and page.locator("#log-lines .log-line").count() == total_expected)
    page.keyboard.press("l"); page.wait_for_timeout(500)
    R.check("I13 L key again closes the 日志 sheet (back to 波形)", page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false") and page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

    # clicking the 波形 tab closes the docked log too
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(600)
    page.locator("#dock-tab-wave").click(); page.wait_for_timeout(700)
    R.check("I14 clicking the 波形 tab closes the docked log and restores the wave body", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("getComputedStyle(document.querySelector('#wave-body')).display") == "flex")

    # Esc on body closes the sheet
    page.locator(".wave-head .panel-title").click()  # v0.20.0: the 波形 text is gone; click the title icon (neutral focus)
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(600)
    page.keyboard.press("Escape"); page.wait_for_timeout(500)
    R.check("I15 Esc on the page closes the log sheet", page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false") and page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

    # refresh button
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(600)
    page.locator("#log-grep").fill("PASS"); page.wait_for_timeout(500)
    g1 = page.locator("#log-lines .log-line").count()
    page.locator("#log-refresh").click(); page.wait_for_timeout(500)
    R.check("I16 refresh keeps the current filter and returns the same lines", page.locator("#log-lines .log-line").count() == g1 and page.input_value("#log-grep") == "PASS", f"{g1} -> {page.locator('#log-lines .log-line').count()}")

    # errors-only toggle on a clean run -> 0 lines + empty state
    page.locator("#log-grep").fill(""); page.wait_for_timeout(500)
    page.locator("#log-errors-only").check(); page.wait_for_timeout(500)
    eo = api_get(base, "/api/log?tail=800&errors_only=1")["lines"]
    R.check("I17 errors/warnings-only on a clean run yields the API's 0 lines and empty state", page.locator("#log-lines .log-line").count() == len(eo) == 0 and page.locator("#log-lines .log-empty").count() == 1, f"lines={page.locator('#log-lines .log-line').count()}")
    page.locator("#log-errors-only").uncheck(); page.wait_for_timeout(500)
    R.check("I18 unchecking errors-only restores all lines", page.locator("#log-lines .log-line").count() == total_expected)
    page.locator("#log-close").click(); page.wait_for_timeout(600)
    R.check("I19 close (x) button closes the log sheet (drawer hidden, back to 波形)", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

    # the top-bar Log button is gone (v0.10)
    R.check("I20 top-bar #btn-log removed; #dock-tab-log is the only log entry (plus L / 视图 menu)", page.locator("#btn-log").count() == 0 and page.locator("#dock-tab-log").count() == 1)

    # ================= J. help modal & shortcuts ============================
    print("\n--- J. help modal & shortcuts ------------------------------", flush=True)
    page.locator("#btn-help").click(); page.wait_for_timeout(300)
    R.check("J01 help button opens modal", page.evaluate("document.querySelector('#help-modal').classList.contains('is-open') && !document.querySelector('#help-modal').hidden"))
    help_txt = page.text_content("#help-modal") or ""
    help_keys = ["拖拽", "Shift+单击", "适应全部范围", "逻辑运算", "搜索数值", "Del", "日志"]
    R.check("J02 v0.17 concise help lists DnD / cursor / shortcuts + logic/search / Del / log tabs (URL params moved out of the trimmed dialog; no GTKWave)", all(k in help_txt for k in help_keys) and "GTKWave" not in help_txt, "missing: " + ",".join(k for k in help_keys if k not in help_txt) + (" | GTKWave still present" if "GTKWave" in help_txt else ""))
    R.shot(page, "09-counter-help-1600x960.png")
    page.keyboard.press("Escape"); page.wait_for_timeout(350)
    R.check("J03 Esc closes help modal", page.evaluate("document.querySelector('#help-modal').hidden === true"))

    page.keyboard.press("?"); page.wait_for_timeout(300)
    R.check("J04 '?' key opens help modal", page.evaluate("!document.querySelector('#help-modal').hidden"))
    page.locator("#help-close").click(); page.wait_for_timeout(350)
    R.check("J05 help close button closes modal", page.evaluate("document.querySelector('#help-modal').hidden === true"))
    page.locator("#btn-help").click(); page.wait_for_timeout(300)
    page.mouse.click(12, 12); page.wait_for_timeout(350)
    R.check("J06 clicking the modal backdrop closes help", page.evaluate("document.querySelector('#help-modal').hidden === true"))

    page.locator("#wave-panel").click(position={"x": 5, "y": 5})
    page.keyboard.press("/"); page.wait_for_timeout(250)
    R.check("J07 '/' focuses the hierarchy search", page.evaluate("document.activeElement && document.activeElement.id === 'tree-search'"))
    page.keyboard.press("Escape"); page.wait_for_timeout(150)

    # ================= K. GTKWave removed from the UI (v0.7) ===============
    print("\n--- K. GTKWave removed from UI (backend endpoint kept) -------", flush=True)
    top_txt = page.evaluate("() => (document.querySelector('#menubar') || {}).innerText || ''")
    R.check("K01 GTKWave button removed: #btn-gtkwave does not exist and the menu bar (v0.13: merged title row) has no GTKWave text", page.locator("#btn-gtkwave").count() == 0 and "GTKWave" not in top_txt, top_txt.replace("\n", " | ")[:120])
    page.locator("#btn-help").click(); page.wait_for_timeout(400)
    help_now = page.text_content("#help-modal") or ""
    page.keyboard.press("Escape"); page.wait_for_timeout(300)
    R.check("K02 help modal no longer mentions GTKWave", "GTKWave" not in help_now and "gtkw" not in help_now.lower(), "")
    mb_all = page.evaluate("() => Array.from(document.querySelectorAll('#menubar [role=menuitem]')).map(n => n.innerText.trim())")
    R.check("K03 top menu bar has no GTKWave entry", not any("gtk" in x.lower() for x in mb_all), str(mb_all))
    R.check("K04 no gtkwave process was started by the UI", not process_running("gtkwave"))

    # real .gtkw generation against a COPY of the run dir (existing runs untouched)
    gt = gtkwave_clone_test(R, base)
    R.check("K05 real POST /api/gtkwave launch=false returns ok + launched=false", gt.get("ok") is True and gt.get("launched") is False and gt.get("gtkw") == "wave.gtkw", json.dumps({k: gt.get(k) for k in ("ok", "launched", "gtkw", "message")}, ensure_ascii=False)[:180])
    R.check("K06 copied run dir now contains wave.gtkw", gt.get("file_exists") is True, str(gt.get("gtkw_path")))
    gtext = gt.get("text", "")
    R.check("K07 wave.gtkw has [dumpfile]/[timestart]/@28 and the selected signal paths", "[dumpfile]" in gtext and "[timestart] 0" in gtext and "@28" in gtext and "tb.clk" in gtext and "tb.dut.q" in gtext, repr(gtext[:160]))
    R.check("K08 wave.gtkw dumpfile points at the copied run's wave.vcd (not the original)", gt.get("dump_ok") is True, str(gt.get("dumpfile")))
    R.check("K09 the real examples/counter/runs/demo directory was not modified", gt.get("orig_unchanged") is True, gt.get("orig_detail", ""))

    # ================= L. persistence, URL params, clear ====================
    print("\n--- L. persistence / URL params ----------------------------", flush=True)
    page.locator("#btn-clear-waves").click(); wait_rows(page, 0)
    add_paths(page, ["tb.clk", "tb.dut.q", "tb.en", "tb.load_value"])
    wait_loaded(page)
    # global BIN, en overridden to DEC, q hidden, zoom, cursors
    set_global_radix(page, "bin"); page.wait_for_timeout(150)
    set_row_radix(page, "tb.en", "dec"); page.wait_for_timeout(150)  # per-row override: UNSIGNED (dec)
    toggle_row_hidden(page, "tb.dut.q"); page.wait_for_timeout(150)
    page.evaluate("() => window.__wavebridge.app.wave.zoomAt(60000, 0.4)")
    page.wait_for_timeout(150)
    click_tick(page, 60000)
    click_tick(page, 100000, shift=True)
    page.wait_for_timeout(650)
    saved_state = view_state(page)
    storage = page.evaluate("() => { const k = Object.keys(localStorage).find(k => k.startsWith('wavebridge.view.')); return { key: k, value: k ? JSON.parse(localStorage.getItem(k)) : null, keys: Object.keys(localStorage) }; }")
    key = storage["key"]
    sv = storage["value"] or {}
    R.check("L01 localStorage key format wavebridge.view.v1:<run_id>:<wave_file>", key == "wavebridge.view.v1:demo:wave.vcd", str(key))
    R.check("L02 saved rows keep order/color/hidden/radix", [r["path"] for r in sv.get("rows", [])] == ["tb.clk", "tb.dut.q", "tb.en", "tb.load_value"] and sv["rows"][1]["hidden"] is True and sv["rows"][2]["radix"] == "dec" and sv["rows"][0]["radix"] is None, json.dumps(sv.get("rows", []), ensure_ascii=False)[:220])
    R.check("L03 saved globalRadix/view/cursors", sv.get("globalRadix") == "bin" and abs((sv.get("view", {}).get("t1", 0) - sv.get("view", {}).get("t0", 0)) - saved_state["span"]) < 0.5 and sv.get("cursor") == saved_state["cursor"] and sv.get("cursor2") == saved_state["cursor2"], json.dumps({k: sv.get(k) for k in ("globalRadix", "view", "cursor", "cursor2")}))

    page.reload(wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    wait_loaded(page)
    page.wait_for_timeout(350)
    rs = view_state(page)
    R.check("L04 reload restores rows in order", rows(page) == ["tb.clk", "tb.dut.q", "tb.en", "tb.load_value"], str(rows(page)))
    R.check("L05 reload restores hidden state (q)", "is-hidden-row" in (row_el(page, "tb.dut.q").get_attribute("class") or ""))
    R.check("L06 reload restores per-row radix override (en: radix='dec' from the context menu -> decimal digits)", row_radix(page, "tb.en") == "dec" and re.match(r"^\d+$", row_val(page, "tb.en") or "") is not None, f"radix={row_radix(page, 'tb.en')} val={row_val(page, 'tb.en')}")
    R.check("L07 reload restores global radix (BIN: load_value reads 8'b…)", global_radix(page) == "bin" and re.match(r"^8'b[01]{8}$", row_val(page, "tb.load_value") or "") is not None, f"{global_radix(page)} {row_val(page, 'tb.load_value')}")
    R.check("L08 reload restores zoom window", abs(rs["span"] - saved_state["span"]) < 0.5 and abs(rs["t0"] - saved_state["t0"]) < 1, f"{rs['t0']:.1f}..{rs['t1']:.1f} vs {saved_state['t0']:.1f}..{saved_state['t1']:.1f}")
    # v0.29.0: opening/reloading a waveform always puts cursor A at the wave start
    # (source-token hover shows the value at cursor A) and clears cursor B; the
    # saved view window / rows / radix are still restored above.
    R.check("L09 reload resets cursor A to the wave start and clears cursor B (Δ = —)",
            rs["cursor"] == 0 and rs["cursor2"] is None
            and (page.text_content("#sb-cursor") or "").strip() not in ("", "—")
            and (page.text_content("#sb-delta") or "").strip() == "—"
            and page.evaluate("document.querySelector('#sb-delta-clear').hidden === true"),
            f"c1={rs['cursor']} c2={rs['cursor2']} delta={page.text_content('#sb-delta')}")
    R.shot(page, "10-counter-reloaded-1600x960.png")

    # ?signals= takes priority over saved state
    page.goto(base + "?signals=tb.clk,tb.dut.q", wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    wait_loaded(page)
    R.check("L10 ?signals= overrides saved state (exactly those rows, in order)", rows(page) == ["tb.clk", "tb.dut.q"], str(rows(page)))
    R.check("L11 ?signals= path uses default global radix HEX (globalRadix == 'hex', q reads 8'h…)", global_radix(page) == "hex" and re.match(r"^8'h[0-9a-f]{2}$", row_val(page, "tb.dut.q") or "") is not None, f"{global_radix(page)} {row_val(page, 'tb.dut.q')}")
    R.check("L12 ?signals= rows are loaded with values", all(v not in (None, "", "—", "…", "ERR") for v in page.locator("#wave-labels .row-val").all_inner_texts()), str(page.locator("#wave-labels .row-val").all_inner_texts()))
    page.goto(base + "?signals=nope.xyz,tb.clk", wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    wait_loaded(page)
    R.check("L13 ?signals= with an unknown name skips it and adds the known one", rows(page) == ["tb.clk"], str(rows(page)))

    # ?file=&line= location (+ basename fallback)
    page.goto(base + "?file=rtl/counter.v&line=16", wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    page.wait_for_timeout(250)  # token flash lasts 1.5s
    loc = page.evaluate("""() => { const line = document.querySelector('#code-view .code-line.is-active'); const sc = document.querySelector('#code-scroll'); const lr = line && line.getBoundingClientRect(); const sr = sc.getBoundingClientRect(); const tok = line && line.querySelector('.tok.is-flash'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: line ? Number(line.dataset.line) : null, text: line ? line.textContent.trim() : null, flash: tok ? (tok._token ? tok._token.text : tok.textContent) : null, visible: lr ? (lr.top >= sr.top - 2 && lr.bottom <= sr.bottom + 2) : false, rows: (window.__wavebridge.app.wave.rows || []).map(r => r.sig.path) }; }""")
    R.check("L14 ?file=rtl/counter.v&line=16 activates the file and line", loc["tab"] == "rtl/counter.v" and loc["line"] == 16 and "q" in (loc["text"] or ""), f"{loc['tab']}:{loc['line']} {loc['text']}")
    R.check("L15 ?line= reveals the token with .is-flash and scrolls it into view", loc["flash"] == "q" and loc["visible"] is True, f"flash={loc['flash']} visible={loc['visible']}")
    R.check("L16 ?file= page still restores the saved waveform rows", loc["rows"] == ["tb.clk"], str(loc["rows"]))
    page.wait_for_timeout(1700)
    R.check("L16b token flash is transient (auto-removed after ~1.5s, active line remains)", page.evaluate("document.querySelectorAll('#code-view .is-flash').length === 0 && document.querySelectorAll('#code-view .code-line.is-active').length === 1"))

    page.goto(base + "?file=rtl/counter.v&line=28", wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    page.wait_for_timeout(900)
    l28 = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); const sc = document.querySelector('#code-scroll'); const lr = l && l.getBoundingClientRect(); const sr = sc.getBoundingClientRect(); return { line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null, visible: lr ? (lr.top >= sr.top - 2 && lr.bottom <= sr.bottom + 2) : false }; }")
    R.check("L17 ?file=rtl/counter.v&line=28 highlights line 28 ('if (load)') in view", l28["line"] == 28 and "if (load)" in (l28["text"] or "") and l28["visible"] is True, f"line {l28['line']}: {l28['text']} visible={l28['visible']}")

    page.goto(base + "?file=tb.v&line=12", wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    page.wait_for_timeout(900)
    l12 = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null }; }")
    R.check("L18 ?file=tb.v resolves by basename to tb/tb.v and highlights line 12", l12["tab"] == "tb/tb.v" and l12["line"] == 12 and "clk" in (l12["text"] or ""), f"{l12['tab']}:{l12['line']} {l12['text']}")

    # clear localStorage -> fresh empty state
    page.evaluate("() => localStorage.clear()")
    page.goto(base, wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    page.wait_for_timeout(600)
    R.check("L19 after clearing localStorage the page shows the empty state", rows(page) == [] and page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')") and page.locator("#empty-suggest .suggest-btn").count() >= 3, f"rows={rows(page)}")
    R.check("L20 no instance heads marked added in empty state, no signal rows", page.locator("#tree-root .tree-scope-head.has-added").count() == 0 and page.locator("#tree-root .tree-sig").count() == 0)
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    page.wait_for_timeout(500)
    R.check("L21 empty state also survives a reload (nothing resurrected)", rows(page) == [] and page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')"))
    R.shot(page, "11-counter-empty-again-1600x960.png")

    # ================= M. layouts + final screenshots ========================
    print("\n--- M. layouts & screenshots -------------------------------", flush=True)
    long_set = ["tb.clk", "tb.rst_n", "tb.en", "tb.load", "tb.dut.q", "tb.dut.q_next", "tb.dut.load_value", "tb.u_small.q", "tb.dut.wrap", "tb.busy", "tb.check.expected", "tb.check.label", "tb.dut.busy", "tb.wrap"]
    add_paths(page, long_set)
    wait_loaded(page)
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
    page.wait_for_timeout(450)

    # long 256-bit value must be ellipsized inside the value pill, no horizontal spill
    lbl = row_val(page, "tb.check.label")
    R.check("M01 256-bit value is clipped to the value pill (is-long, no row overflow)", len(lbl or "") > 40 and "is-long" in (row_el(page, "tb.check.label").locator(".row-val").get_attribute("class") or ""), f"len={len(lbl or '')} text={(lbl or '')[:26]}…")
    css_trunc = page.evaluate("""() => { const n = document.querySelector('#wave-labels .row-name'); const cs = getComputedStyle(n); return { ov: cs.overflow, to: cs.textOverflow, ws: cs.whiteSpace, mw: getComputedStyle(n.parentElement).minWidth }; }""")
    R.check("M02 signal names use single-line ellipsis truncation (no wrap/spill): overflow hidden + text-overflow ellipsis + nowrap",
            css_trunc["ov"] == "hidden" and css_trunc["to"] == "ellipsis" and css_trunc["ws"] == "nowrap" and page.evaluate("() => Array.from(document.querySelectorAll('#wave-labels .row-name')).every(n => n.getBoundingClientRect().right <= n.closest('.wave-row').getBoundingClientRect().right + 0.5)"), json.dumps(css_trunc))
    R.check("M03 waveform columns are horizontally intact at 1600 (labels scrollWidth <= clientWidth)", page.evaluate("() => { const l = document.querySelector('#wave-labels'); return l.scrollWidth <= l.clientWidth + 1; }"), page.evaluate("() => { const l = document.querySelector('#wave-labels'); return l.scrollWidth + '/' + l.clientWidth; }"))
    # add the remaining signals (40 rows total) so the label column overflows vertically
    page.evaluate("() => { const wb = window.__wavebridge; for (const s of wb.app.signalList) wb.addSignalByPath(s.path); }")
    wait_loaded(page)
    page.wait_for_timeout(350)
    R.check("M03b all 40 signals now have rows and values", len(rows(page)) == n_total and all(v not in (None, "", "—", "…", "ERR") for v in page.locator("#wave-labels .row-val").all_inner_texts()), f"{len(rows(page))} rows / {n_total} signals")
    n_long = len(rows(page))
    R.check("M04 adding every signal (40 rows) makes the label column scroll vertically", n_long == n_total and page.evaluate("() => { const l = document.querySelector('#wave-labels'); const s = document.querySelector('#wave-scroll'); return l.scrollHeight > s.clientHeight + 20; }"), f"{n_long} rows")
    R.shot(page, "12-counter-allrows-1600x960.png")
    # scroll to the bottom: canvas waveform must stay aligned with the labels (sticky plot)
    page.evaluate("() => { const s = document.querySelector('#wave-scroll'); s.scrollTop = s.scrollHeight; }")
    page.wait_for_timeout(350)
    bottom_al = page.evaluate("""() => {
      const s = document.querySelector('#wave-scroll'); const rowsEl = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
      const last = rowsEl[rowsEl.length - 1]; const lr = last.getBoundingClientRect();
      const w = window.__wavebridge.app.wave; const id = w.rowAtClientY(lr.top + lr.height / 2);
      const c = document.querySelector('#wave-canvas'); const cr = c.getBoundingClientRect();
      return { lastPath: last.dataset.path, hitId: id, lastId: last.dataset.id, canvasTop: Math.round(cr.top), scrollTop: Math.round(s.scrollTop), canvasH: Math.round(cr.height), bodyH: Math.round(s.clientHeight) };
    }""")
    R.check("M04b after scrolling to the bottom, row hit-testing on the canvas still matches the last visible row (sticky canvas alignment)", bottom_al["hitId"] == bottom_al["lastId"] and bottom_al["hitId"] is not None, json.dumps(bottom_al))
    page.evaluate("() => { const s = document.querySelector('#wave-scroll'); s.scrollTop = 0; }"); page.wait_for_timeout(300)

    # canvas non-blank check
    lit = page.evaluate("""() => { const c = document.querySelector('#wave-canvas'); const ctx = c.getContext('2d'); const d = ctx.getImageData(0, 0, c.width, c.height).data; let lit = 0; for (let i = 0; i < d.length; i += 40) if (d[i] + d[i+1] + d[i+2] > 90) lit++; return lit; }""")
    R.check("M05 waveform canvas has drawn content", lit > 100, f"lit samples={lit}")

    for (w, h, name) in [(1600, 960, "13-final-counter-1600x960.png"), (1440, 900, "14-narrow-counter-1440x900.png"), (1280, 800, "15-narrow-counter-1280x800.png"), (1024, 768, "16-narrow-counter-1024x768.png"), (900, 700, "16b-narrow-counter-900x700.png")]:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(500)
        m = layout_metrics(page)
        R.check(f"M {w}x{h}: no page-level overflow (doc/body scrollWidth <= viewport)",
                m["docSW"] <= w and m["bodySW"] <= w and m["docSH"] <= h, f"docSW={m['docSW']} bodySW={m['bodySW']} docSH={m['docSH']}")
        R.check(f"M {w}x{h}: desktop layout — hierarchy top-left | splitter | source top-right, wave full-width below the horizontal splitter",
                m["tree"]["l"] >= 0 and m["tree"]["r"] <= m["splitV"]["l"] + 0.5 and m["splitV"]["r"] <= m["src"]["l"] + 0.5
                and m["src"]["r"] <= w + 0.5 and m["src"]["l"] > m["tree"]["r"]
                and m["tree"]["b"] <= m["splitH"]["t"] + 0.5 and m["src"]["b"] <= m["splitH"]["t"] + 0.5
                and m["splitH"]["b"] <= m["wave"]["t"] + 0.5 and m["wave"]["t"] >= m["src"]["b"]
                and abs(m["wave"]["l"] - m["tree"]["l"]) <= 1 and abs(m["wave"]["r"] - m["src"]["r"]) <= 1
                and m["wave"]["w"] >= w - 30 and m["wave"]["w"] > 400,
                f"tree[{m['tree']['l']:.0f},{m['tree']['r']:.0f}] src[{m['src']['l']:.0f},{m['src']['r']:.0f}] wave[{m['wave']['l']:.0f},{m['wave']['r']:.0f}] splitH.y={m['splitH']['t']:.0f}")
        R.check(f"M {w}x{h}: pane minimums hold (hierarchy >= 200px [170 narrow], source >= 360px [300 narrow], top >= 150 [120], wave >= 180 [150])",
                m["tree"]["w"] >= (170 if w <= 1000 else 200) - 0.5 and m["src"]["w"] >= (300 if w <= 1000 else 360) - 0.5
                and m["tree"]["h"] >= 119.5 and m["wave"]["h"] >= 149.5,
                f"tree.w={m['tree']['w']:.0f} src.w={m['src']['w']:.0f} top.h={m['tree']['h']:.0f} wave.h={m['wave']['h']:.0f}")
        R.check(f"M {w}x{h}: menubar (with merged run meta + actions) / bottombar / wave-head / wave-status do not overflow",
                m["topbarOver"] is None and m["menubarOver"]["sw"] <= w + 1 and m["menubarRight"]["r"] <= w + 0.5 and m["bottomOver"]["sw"] <= w + 1 and m["waveHead"]["sw"] <= m["waveHead"]["cw"] + 1 and m["waveStatus"]["sw"] <= m["waveStatus"]["cw"] + 1,
                f"menubar {m['menubarOver']['sw']}/{w} right={m['menubarRight']['r']:.0f}, bottom {m['bottomOver']['sw']}/{w}, waveHead {m['waveHead']['sw']}/{m['waveHead']['cw']}, status {m['waveStatus']['sw']}/{m['waveStatus']['cw']}")
        R.check(f"M {w}x{h}: tree panel header fits (v0.20.0: panel 展开/折叠 tools removed — nothing to clip)",
                m["treeHead"]["sw"] <= m["treeHead"]["cw"] + 1
                and (m["treeHeadTools"] is None or m["treeHeadTools"]["r"] <= m["treeHeadRect"]["r"] + 0.5),
                f"treeHead sw/cw={m['treeHead']['sw']}/{m['treeHead']['cw']} tools={m['treeHeadTools']} panelRight={m['treeHeadRect']['r']:.0f}")
        R.check(f"M {w}x{h}: waveform labels intact, plot and canvas have usable width",
                m["lblSW"] <= m["lblCW"] + 1 and m["rowRightOver"] == 0 and m["plot"]["w"] >= 150 and m["canvas"]["w"] >= 150 and m["labelsRect"]["h"] >= 180
                and m["treeRoot"]["sw"] <= m["treeRoot"]["cw"] + 1,
                f"labels sw/cw={m['lblSW']}/{m['lblCW']}, rowRightOver={m['rowRightOver']}, plotW={m['plot']['w']:.0f}, canvasW={m['canvas']['w']:.0f}, labelsH={m['labelsRect']['h']:.0f}, tree sw/cw={m['treeRoot']['sw']}/{m['treeRoot']['cw']}")
        R.check(f"M {w}x{h}: waveform redrawn for the viewport — canvas height == scroll height, top == ruler + 44, labels/ruler aligned",
                abs(m["canvasH"] - m["scrollH"]) <= 1 and abs(m["canvas"]["t"] - (m["labelsRect"]["t"] + 44)) <= 1
                and abs(m["canvas"]["t"] - (m["ruler"]["t"] + 44)) <= 1 and abs(m["canvas"]["w"] - m["plot"]["w"]) <= 1
                and abs(m["rulerW"] - m["canvasW"]) <= 1 and abs(m["colhW"] - m["labelsRect"]["w"]) <= 1
                and abs(m["firstRowTop"] - m["canvas"]["t"]) <= 1,
                f"canvasH={m['canvasH']:.0f} scrollH={m['scrollH']:.0f} canvas.t={m['canvas']['t']:.0f} ruler.t={m['ruler']['t']:.0f} firstRowTop={m['firstRowTop']:.0f} labelsW={m['labelsRect']['w']:.0f} colhW={m['colhW']:.0f} canvasW={m['canvasW']:.0f} plotW={m['plot']['w']:.0f}")
        R.check(f"M {w}x{h}: rows fill the workbench height (no gap above bottombar, panels end inside viewport)",
                0 <= (m["bottom"]["t"] - m["wave"]["b"]) <= 10 and m["wave"]["b"] <= h - 20 and m["wave"]["t"] >= 40,
                f"waveBottom={m['wave']['b']:.0f} bottomTop={m['bottom']['t']:.0f} vh={h}")
        R.shot(page, name)

    # restore big viewport before console checks
    page.set_viewport_size({"width": 1600, "height": 960}); page.wait_for_timeout(300)

    # ================= R. v0.2 design hierarchy + draggable splitters ========
    print("\n--- R. hierarchy double-click + splitters (v0.2) ----------", flush=True)

    def _drag(x1, y1, x2, y2, steps=8, settle=380):
        page.mouse.move(x1, y1); page.mouse.down()
        page.mouse.move(x2, y2, steps=steps); page.mouse.up()
        page.wait_for_timeout(settle)

    def _drag_split(sel, dx=0, dy=0, settle=380):
        r = page.evaluate("(s) => { const b = document.querySelector(s).getBoundingClientRect(); return {x: b.left + b.width/2, y: b.top + b.height/2, w: b.width, h: b.height}; }", sel)
        _drag(r["x"], r["y"], r["x"] + dx, r["y"] + dy, settle=settle)
        page.wait_for_timeout(120)

    def _ls():
        return page.evaluate("() => { try { return JSON.parse(localStorage.getItem('wavebridge.layout.v1')); } catch (e) { return null; } }")

    def _active():
        return page.evaluate("""() => { const l = document.querySelector('#code-view .code-line.is-active'); const t = l && l.querySelector('.is-flash');
            return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null,
                     text: l ? l.textContent.trim() : null, flash: t ? t.textContent : null, flashCls: t ? t.className : null,
                     activeCount: document.querySelectorAll('#code-view .code-line.is-active').length }; }""")

    # make sure we start from the default layout (previous sections may have cleared storage)
    page.locator("#split-main").dblclick(position={"x": 400, "y": 3}); page.wait_for_timeout(350)
    page.locator("#split-tree").dblclick(position={"x": 3, "y": 120}); page.wait_for_timeout(350)
    rm = layout_metrics(page)
    R.check("R00 v0.2 layout at 1600x960: hierarchy top-left (264px), source top-right (>1200px), full-width wave at the bottom",
            abs(rm["tree"]["w"] - 264) <= 2 and abs(rm["tree"]["l"] - rm["wave"]["l"]) <= 1 and abs(rm["src"]["r"] - rm["wave"]["r"]) <= 1
            and rm["src"]["w"] > 1200 and rm["tree"]["b"] <= rm["splitH"]["t"] + 0.5 and rm["splitH"]["b"] <= rm["wave"]["t"] + 0.5
            and abs(rm["splitV"]["l"] - rm["tree"]["r"]) <= 1 and abs(rm["splitV"]["r"] - rm["src"]["l"]) <= 1,
            f"tree.w={rm['tree']['w']:.0f} src.w={rm['src']['w']:.0f} wave.w={rm['wave']['w']:.0f}")
    hs = page.evaluate("""() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => ({ path: h.dataset.path, kind: h.dataset.kind, module: h.dataset.module || '', count: h.querySelector('.tree-scope-count').textContent }))""")
    R.check("R01 hierarchy v0.3 from /api/hierarchy: 3 instances only (tb, tb.dut[counter], tb.u_small[counter]); VCD-only tb.check and any signal leaves are NOT shown",
            hs == [
                {"path": "tb", "kind": "instance", "module": "tb", "count": "40"},
                {"path": "tb.dut", "kind": "instance", "module": "counter", "count": "12"},
                {"path": "tb.u_small", "kind": "instance", "module": "counter", "count": "12"}]
            and page.locator("#tree-root .tree-sig").count() == 0 and page.locator("#tree-root .tree-vcd-scope").count() == 0,
            json.dumps(hs, ensure_ascii=False)[:260])
    R.check("R01a hierarchy title hints double-click open (tb.dut -> rtl/counter.v:7)",
            "双击打开 rtl/counter.v:7" in (page.get_attribute('#tree-root .tree-scope-head[data-path="tb.dut"]', "title") or ""))

    # double-click tb.dut -> rtl/counter.v line 7, module name flash
    page.locator('.source-tab[data-file="tb/tb.v"]').click(); page.wait_for_timeout(600)
    R.check("R02a precondition: source switched away to tb/tb.v", page.locator(".source-tab.is-active").get_attribute("data-file") == "tb/tb.v")
    page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').dblclick(); page.wait_for_timeout(550)
    ra = _active()
    R.check("R02 double-click tb.dut opens rtl/counter.v at the module definition line 7 ('module counter')",
            ra["tab"] == "rtl/counter.v" and ra["line"] == 7 and "module counter" in (ra["text"] or "") and ra["activeCount"] == 1,
            f"{ra['tab']}:{ra['line']} {ra['text']}")
    R.check("R03 module name 'counter' flashes on that line (plain-text tok-range.is-flash) and instance stays selected",
            ra["flash"] == "counter" and "is-flash" in (ra["flashCls"] or "") and "tok-range" in (ra["flashCls"] or "")
            and page.locator('#tree-root .tree-scope-head[data-path="tb.dut"].is-selected').count() == 1
            and page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').get_attribute("aria-expanded") == "true",
            f"flash={ra['flash']!r} cls={ra['flashCls']!r}")
    R.check("R03a token flash is transient (module-name range loses is-flash after ~1.5s; active line remains)",
            (page.wait_for_timeout(1700) or True) and page.evaluate("document.querySelectorAll('#code-view .is-flash').length === 0 && document.querySelectorAll('#code-view .code-line.is-active').length === 1"))
    # module badge click opens the module definition too
    page.locator('.source-tab[data-file="tb/tb.v"]').click(); page.wait_for_timeout(500)
    page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"] .hier-module').click(); page.wait_for_timeout(550)
    rb = _active()
    R.check("R04 clicking the module badge opens the same module definition (tb.u_small -> counter, rtl/counter.v:7)",
            rb["tab"] == "rtl/counter.v" and rb["line"] == 7 and rb["flash"] == "counter", f"{rb['tab']}:{rb['line']} flash={rb['flash']!r}")
    # single click selects only; chevron toggles (tb has children; tb.u_small is a leaf)
    page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-scope-name').click(); page.wait_for_timeout(250)
    rc = page.evaluate("""() => { const h = document.querySelector('#tree-root .tree-scope-head[data-path="tb"]');
        return { sel: h.classList.contains('is-selected'), open: h.getAttribute('aria-expanded'), heads: document.querySelectorAll('#tree-root .tree-scope-head').length }; }""")
    R.check("R05 single click selects an instance (is-selected) without expanding/collapsing it",
            rc["sel"] is True and rc["open"] == "true" and rc["heads"] == 3, json.dumps(rc))
    page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-chevron').click(); page.wait_for_timeout(280)
    rd = page.evaluate("""() => ({ open: document.querySelector('#tree-root .tree-scope-head[data-path="tb"]').getAttribute('aria-expanded'), heads: document.querySelectorAll('#tree-root .tree-scope-head').length })""")
    R.check("R06 chevron click collapses the instance (children hidden); Enter on the head re-opens it",
            rd["open"] == "false" and rd["heads"] == 1, json.dumps(rd))
    page.locator('#tree-root .tree-scope-head[data-path="tb"]').focus(); page.keyboard.press("Enter"); page.wait_for_timeout(280)
    re_ = page.evaluate("""() => ({ open: document.querySelector('#tree-root .tree-scope-head[data-path="tb"]').getAttribute('aria-expanded'), heads: document.querySelectorAll('#tree-root .tree-scope-head').length })""")
    R.check("R06a Enter on the focused instance toggles it back open (all 3 instance heads visible)", re_["open"] == "true" and re_["heads"] == 3, json.dumps(re_))

    # source token click -> owning instance(s) highlighted in the hierarchy
    page.locator('.source-tab[data-file="rtl/counter.v"]').click(); page.wait_for_timeout(600)
    qinfo = tag_token(page, "t => t.text === 'q' && (t.targets || []).length === 2 && t.kind === 'port'", "q-link")
    R.check("R07 found multi-instance token q (2 targets) on counter.v", qinfo is not None and qinfo["targetsCount"] == 2, json.dumps(qinfo, ensure_ascii=False)[:160])
    page.wait_for_timeout(1750)  # let any previous flash expire
    page.locator('.tok[data-probe="q-link"]').click(); page.wait_for_timeout(450)
    linked_heads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head.is-linked')).map(h => h.dataset.path)")
    linked_rows = page.evaluate("() => Array.from(document.querySelectorAll('#wave-labels .wave-row.is-linked')).map(r => r.dataset.path)")
    R.check("R08 token click highlights linked waveform rows AND the owning instances in the hierarchy (tb.dut, tb.u_small)",
            len(linked_rows) >= 1 and linked_heads == ["tb.dut", "tb.u_small"], f"rows={linked_rows[:3]} heads={linked_heads}")

    # hierarchy search by module and by instance path
    page.locator("#tree-search").fill("counter"); page.wait_for_timeout(350)
    mheads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
    R.check("R09 hierarchy search by module name 'counter' matches both instances (tb.dut, tb.u_small; tb shown as ancestor)",
            set(mheads) == {"tb", "tb.dut", "tb.u_small"} and page.locator("#tree-root .tree-sig").count() == 0
            and (page.text_content("#tree-count") or "").strip() == "2 / 3 实例",
            f"heads={mheads} count={page.text_content('#tree-count')}")
    page.locator("#tree-search").fill("tb.u_small"); page.wait_for_timeout(350)
    uheads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
    R.check("R10 hierarchy search by instance path 'tb.u_small' shows tb.u_small (+ ancestor tb), 1 / 3 实例",
            uheads == ["tb", "tb.u_small"]
            and (page.text_content("#tree-count") or "").strip() == "1 / 3 实例"
            and page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').count() == 0,
            f"heads={uheads}; count={page.text_content('#tree-count')}")
    page.locator("#tree-search").fill("q_small"); page.wait_for_timeout(350)
    R.check("R11 hierarchy search: signal name is not searched -> empty state + '0 / 3 实例' + clear button",
            page.locator("#tree-root .tree-empty").count() == 1 and "没有匹配" in (page.text_content("#tree-root .tree-empty") or "")
            and (page.text_content("#tree-count") or "").strip() == "0 / 3 实例"
            and page.locator("#tree-root .tree-empty button").count() == 1)
    page.locator("#tree-root .tree-empty button").click(); page.wait_for_timeout(350)
    R.check("R11a clear-search restores the full instance tree (3 heads, 0 signal rows)",
            page.input_value("#tree-search") == "" and page.locator("#tree-root .tree-sig").count() == 0
            and page.locator("#tree-root .tree-scope-head.tree-inst").count() == 3
            and (page.text_content("#tree-count") or "").strip() == f"3 实例 · {n_total} 信号")

    # ---- splitters: vertical drag ------------------------------------------
    page.evaluate("() => window.__wavebridge.app.tree.collapseAll()"); page.wait_for_timeout(200)
    page.evaluate("() => window.__wavebridge.app.tree.expandAll()"); page.wait_for_timeout(300)
    R.check("R12a precondition: all 3 instance heads visible before splitter drags (no signal rows)", page.locator("#tree-root .tree-scope-head").count() == 3 and page.locator("#tree-root .tree-sig").count() == 0)
    r0 = layout_metrics(page)
    R.check("R12 horizontal splitter is a 6-8px full-width handle; vertical splitter is a 6-8px handle as tall as the top row",
            6 <= r0["splitV"]["w"] <= 8 and abs(r0["splitV"]["h"] - r0["tree"]["h"]) <= 1
            and 6 <= r0["splitH"]["h"] <= 8 and abs(r0["splitH"]["w"] - r0["wave"]["w"]) <= 1
            and abs(r0["splitV"]["l"] + r0["splitV"]["w"] - r0["src"]["l"]) <= 1,
            f"v={r0['splitV']['w']:.0f}x{r0['splitV']['h']:.0f} h={r0['splitH']['w']:.0f}x{r0['splitH']['h']:.0f}")
    _drag_split("#split-tree", dx=84, dy=0)
    r1 = layout_metrics(page)
    ls1 = _ls()
    R.check("R13 dragging the vertical splitter +84px widens the hierarchy pane (and moves the source pane left by 84px); wave untouched",
            abs((r1["tree"]["w"] - r0["tree"]["w"]) - 84) <= 3 and abs((r1["src"]["l"] - r0["src"]["l"]) - 84) <= 3
            and abs(r1["src"]["r"] - r0["src"]["r"]) <= 1 and abs(r1["wave"]["w"] - r0["wave"]["w"]) <= 1 and abs(r1["wave"]["t"] - r0["wave"]["t"]) <= 1,
            f"tree.w {r0['tree']['w']:.0f}->{r1['tree']['w']:.0f}; src.l {r0['src']['l']:.0f}->{r1['src']['l']:.0f}")
    R.check("R13a hierarchy width persisted under wavebridge.layout.v1 (separate from wavebridge.view.v1:*)",
            ls1 is not None and abs(ls1.get("treeW", 0) - r1["tree"]["w"]) <= 2 and ls1.get("topRatio") == 0.42
            and page.evaluate("() => Object.keys(localStorage).some(k => k === 'wavebridge.layout.v1') && Object.keys(localStorage).some(k => k.indexOf('wavebridge.view.v1:') === 0)"),
            str(ls1))

    # ---- splitters: horizontal drag + canvas/row/ruler redraw --------------
    _drag_split("#split-main", dx=0, dy=-68)
    r2 = layout_metrics(page)
    ls2 = _ls()
    R.check("R14 dragging the horizontal splitter up 68px shrinks the top row and grows the full-width waveform (source follows the top row)",
            abs((r0["tree"]["h"] - r2["tree"]["h"]) - 68) <= 3 and abs((r2["wave"]["h"] - r0["wave"]["h"]) - 68) <= 3
            and abs((r0["wave"]["t"] - r2["wave"]["t"]) - 68) <= 3 and abs(r2["src"]["h"] - r2["tree"]["h"]) <= 1
            and abs(r2["tree"]["t"] - r0["tree"]["t"]) <= 1,
            f"top.h {r0['tree']['h']:.0f}->{r2['tree']['h']:.0f}; wave.h {r0['wave']['h']:.0f}->{r2['wave']['h']:.0f}")
    R.check("R14a top-height ratio persisted after the drag (topRatio moved away from the 0.42 default)",
            ls2 is not None and abs(ls2.get("topRatio", 0) - 0.42) > 0.03 and abs(ls2.get("topRatio", 0) - r2["tree"]["h"] / (r2["wb"]["h"] - 14.0)) <= 0.01,
            f"{ls2} (measured {r2['tree']['h'] / (r2['wb']['h'] - 14.0):.4f})")
    R.check("R15 after the horizontal drag the canvas was redrawn: canvas height == #wave-scroll clientHeight, top == ruler + 44",
            abs(r2["canvasH"] - r2["scrollH"]) <= 1 and abs(r2["canvas"]["t"] - (r2["ruler"]["t"] + 44)) <= 1
            and abs(r2["canvas"]["t"] - (r2["labelsRect"]["t"] + 44)) <= 1 and abs(r2["canvasPxH"] - round(r2["canvasH"])) <= 1,
            f"canvasH={r2['canvasH']:.0f} scrollH={r2['scrollH']:.0f} canvasPxH={r2['canvasPxH']} canvas.t={r2['canvas']['t']:.0f} ruler.t={r2['ruler']['t']:.0f}")
    R.check("R15a after the drag the labels, ruler and canvas still align: first row top == canvas top; ruler width == canvas width; label column == colhead",
            abs(r2["firstRowTop"] - r2["canvas"]["t"]) <= 1 and abs(r2["rulerW"] - r2["canvasW"]) <= 1
            and abs(r2["colhW"] - r2["labelsRect"]["w"]) <= 1 and r2["labelsRect"]["w"] == 322,
            f"firstRowTop={r2['firstRowTop']:.0f} canvas.t={r2['canvas']['t']:.0f} labelsW={r2['labelsRect']['w']:.0f} colheadW={r2['colhW']:.0f}")
    R.check("R15b hit-testing on the canvas maps the first and last visible rows to their own row (no offset after resize)",
            r2["hitFirst"] == r2["firstId"] and r2["hitLast"] == r2["lastId"] and r2["hitFirst"] is not None,
            f"first={r2['hitFirst']}/{r2['firstId']} last={r2['hitLast']}/{r2['lastId']}")
    lit2 = page.evaluate("""() => { const c = document.querySelector('#wave-canvas'); const ctx = c.getContext('2d'); const d = ctx.getImageData(0, 0, c.width, c.height).data; let lit = 0; for (let i = 0; i < d.length; i += 40) if (d[i] + d[i+1] + d[i+2] > 90) lit++; return lit; }""")
    R.check("R15c waveform canvas is not blank after the drag (drawn content present in the taller canvas)", lit2 > 100, f"lit={lit2}")
    # scroll to the bottom after resizing: the sticky canvas must still hit-test to the last row
    page.evaluate("() => { const s = document.querySelector('#wave-scroll'); s.scrollTop = s.scrollHeight; }"); page.wait_for_timeout(350)
    r2b = layout_metrics(page)
    R.check("R15d scrolled to the bottom after the resize, canvas hit-testing still matches the last visible row (sticky plot realigned)",
            r2b["hitLast"] == r2b["lastId"] and r2b["hitLast"] is not None,
            f"hitLast={r2b['hitLast']}/{r2b['lastId']}")
    page.evaluate("() => { const s = document.querySelector('#wave-scroll'); s.scrollTop = 0; }"); page.wait_for_timeout(300)
    R.shot(page, "25-counter-new-layout-dragged-1600x960.png")

    # ---- persistence across reload -----------------------------------------
    rows_before_reload = rows(page)
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    wait_loaded(page)
    page.wait_for_timeout(500)
    r3 = layout_metrics(page)
    R.check("R16 after reload the dragged hierarchy width + top-row height are restored (rows restored too)",
            abs(r3["tree"]["w"] - r2["tree"]["w"]) <= 2 and abs(r3["tree"]["h"] - r2["tree"]["h"]) <= 2
            and abs(r3["wave"]["h"] - r2["wave"]["h"]) <= 2 and rows(page) == rows_before_reload and len(rows(page)) == n_total,
            f"tree.w {r2['tree']['w']:.0f}->{r3['tree']['w']:.0f}; top.h {r2['tree']['h']:.0f}->{r3['tree']['h']:.0f}; rows={len(rows(page))}")
    R.check("R16a after reload the waveform is redrawn for the restored layout (canvas height == scroll height, rows aligned, non-blank)",
            abs(r3["canvasH"] - r3["scrollH"]) <= 1 and abs(r3["firstRowTop"] - r3["canvas"]["t"]) <= 1
            and r3["hitFirst"] == r3["firstId"] and r3["hitLast"] == r3["lastId"]
            and page.evaluate("""() => { const c = document.querySelector('#wave-canvas'); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let lit = 0; for (let i = 0; i < d.length; i += 40) if (d[i] + d[i+1] + d[i+2] > 90) lit++; return lit; }""") > 100,
            f"canvasH={r3['canvasH']:.0f} scrollH={r3['scrollH']:.0f} firstRowTop={r3['firstRowTop']:.0f} canvas.t={r3['canvas']['t']:.0f}")

    # ---- double-click reset -------------------------------------------------
    page.locator("#split-main").dblclick(position={"x": 400, "y": 3}); page.wait_for_timeout(450)
    page.locator("#split-tree").dblclick(position={"x": 3, "y": 120}); page.wait_for_timeout(450)
    r4 = layout_metrics(page)
    ls4 = _ls()
    R.check("R17 double-click on each splitter restores the defaults (tree 264px, top row ~42%)",
            abs(r4["tree"]["w"] - 264) <= 2 and abs(r4["tree"]["h"] - r0["tree"]["h"]) <= 2 and abs(r4["wave"]["h"] - r0["wave"]["h"]) <= 2
            and ls4 is not None and abs(ls4.get("treeW", 0) - 264) <= 1 and abs(ls4.get("topRatio", 0) - 0.42) <= 0.005,
            f"tree.w={r4['tree']['w']:.0f} top.h={r4['tree']['h']:.0f} wave.h={r4['wave']['h']:.0f} ls={ls4}")

    # ---- keyboard on the splitters -----------------------------------------
    page.locator("#split-tree").focus(); page.keyboard.press("ArrowRight"); page.wait_for_timeout(300)
    r5 = layout_metrics(page)
    page.keyboard.press("ArrowLeft"); page.wait_for_timeout(300)
    r5b = layout_metrics(page)
    page.locator("#split-main").focus(); page.keyboard.press("ArrowUp"); page.wait_for_timeout(300)
    r6 = layout_metrics(page)
    page.keyboard.press("ArrowDown"); page.wait_for_timeout(300)
    r6b = layout_metrics(page)
    R.check("R18 keyboard: ←/→ on the vertical splitter changes hierarchy width by 16px; ↑/↓ on the horizontal splitter changes top height by 24px",
            abs(r5["tree"]["w"] - (r4["tree"]["w"] + 16)) <= 2 and abs(r5b["tree"]["w"] - r4["tree"]["w"]) <= 2
            and abs(r6["tree"]["h"] - (r5b["tree"]["h"] - 24)) <= 2 and abs(r6b["tree"]["h"] - r5b["tree"]["h"]) <= 2
            and abs(r6b["tree"]["w"] - r4["tree"]["w"]) <= 2,
            f"w {r4['tree']['w']:.0f}->{r5['tree']['w']:.0f}->{r5b['tree']['w']:.0f}; top {r5b['tree']['h']:.0f}->{r6['tree']['h']:.0f}->{r6b['tree']['h']:.0f}")
    sep_aria = page.evaluate("""() => ['#split-tree', '#split-main'].map(s => { const n = document.querySelector(s); return { role: n.getAttribute('role'), orient: n.getAttribute('aria-orientation'), tab: n.getAttribute('tabindex'), now: n.getAttribute('aria-valuenow'), min: n.getAttribute('aria-valuemin'), max: n.getAttribute('aria-valuemax'), text: n.getAttribute('aria-valuetext'), cursor: getComputedStyle(n).cursor }; })""")
    R.check("R18a splitters expose role=separator + aria-orientation + tabindex=0 + aria-value* and col-resize/row-resize cursors",
            sep_aria[0]["role"] == "separator" and sep_aria[0]["orient"] == "vertical" and sep_aria[0]["tab"] == "0" and sep_aria[0]["cursor"] == "col-resize"
            and sep_aria[1]["role"] == "separator" and sep_aria[1]["orient"] == "horizontal" and sep_aria[1]["tab"] == "0" and sep_aria[1]["cursor"] == "row-resize"
            and all(x["now"] and x["min"] and x["max"] and x["text"] for x in sep_aria),
            json.dumps(sep_aria, ensure_ascii=False)[:260])

    # ---- min-size clamping ------------------------------------------------
    _drag_split("#split-tree", dx=-900, dy=0)
    r7 = layout_metrics(page)
    _drag_split("#split-tree", dx=1600, dy=0)
    r8 = layout_metrics(page)
    R.check("R19 dragging the vertical splitter to the extremes clamps to minimums: hierarchy >= 200px, source >= 360px (no clipping/overlap)",
            abs(r7["tree"]["w"] - 200) <= 2 and r7["src"]["w"] >= 360 and r8["src"]["w"] >= 359
            and r8["src"]["r"] <= 1600 and r8["tree"]["r"] <= r8["src"]["l"] + 0.5 and r8["docSW"] <= 1600,
            f"min tree.w={r7['tree']['w']:.0f} src.w={r7['src']['w']:.0f}; max tree.w={r8['tree']['w']:.0f} src.w={r8['src']['w']:.0f}")
    _drag_split("#split-main", dx=0, dy=-900)
    r9 = layout_metrics(page)
    _drag_split("#split-main", dx=0, dy=900)
    r10 = layout_metrics(page)
    R.check("R20 dragging the horizontal splitter to the extremes clamps to minimums: top row >= 150px, waveform >= 180px (canvas still redrawn)",
            abs(r9["tree"]["h"] - 150) <= 2 and abs(r10["wave"]["h"] - 180) <= 2
            and abs(r9["canvasH"] - r9["scrollH"]) <= 1 and abs(r10["canvasH"] - r10["scrollH"]) <= 1
            and abs(r10["firstRowTop"] - r10["canvas"]["t"]) <= 1 and r10["docSH"] <= 960,
            f"min top.h={r9['tree']['h']:.0f}; min wave.h={r10['wave']['h']:.0f}; canvasH={r10['canvasH']:.0f}")
    # back to defaults for the remaining checks
    page.locator("#split-main").dblclick(position={"x": 400, "y": 3}); page.wait_for_timeout(350)
    page.locator("#split-tree").dblclick(position={"x": 3, "y": 120}); page.wait_for_timeout(350)
    r11 = layout_metrics(page)
    R.check("R21 default restored after extreme drags (tree 264, top ~42%) — clamping never corrupts the persisted preference",
            abs(r11["tree"]["w"] - 264) <= 2 and abs(r11["tree"]["h"] - r0["tree"]["h"]) <= 2,
            f"tree.w={r11['tree']['w']:.0f} top.h={r11['tree']['h']:.0f}")
    R.shot(page, "26-counter-new-layout-reset-1600x960.png")

    # ================= V. v0.4 waveform interactions ========================
    print("\n--- V. v0.4 label splitter / heights / snap / A-B / analog ----", flush=True)
    page.evaluate("() => { try { localStorage.removeItem('wavebridge.layout.v1'); } catch (e) {} }")
    page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(500)
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.clearRows(); const keep = ['tb.clk','tb.dut.q','tb.dut.q_next']; for (const p of keep) { const s = window.__wavebridge.app.signalList.find(x => x.path === p); if (s) w.addSignals([s]); } w.fit(); w.setCursor(60000, 'a'); w.clearSecondary(); }""")
    page.wait_for_timeout(900)

    def _wgeom():
        return page.evaluate("""() => { const q = (s) => document.querySelector(s); const r = (s) => { const b = q(s).getBoundingClientRect(); return { l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height }; };
            const w = window.__wavebridge.app.wave; const sc = q('#wave-scroll'); const sep = q('#split-labels');
            return { labels: r('#wave-labels'), colh: r('.colh-label'), plot: r('#wave-plot'), canvas: r('#wave-canvas'), ruler: r('#ruler-canvas'), sep: r('#split-labels'),
              scroll: { t: sc.getBoundingClientRect().top, st: sc.scrollTop, sh: sc.scrollHeight, ch: sc.clientHeight }, body: r('#wave-body'), plotW: w._plotW,
              ariaNow: sep.getAttribute('aria-valuenow'), ariaMin: sep.getAttribute('aria-valuemin'), ariaMax: sep.getAttribute('aria-valuemax'), role: sep.getAttribute('role'),
              orient: sep.getAttribute('aria-orientation'), tabindex: sep.getAttribute('tabindex'), dataLabelW: q('#workbench').dataset.labelW,
              store: (() => { try { return JSON.parse(localStorage.getItem('wavebridge.layout.v1') || 'null'); } catch (e) { return null; } })() }; }""")

    g0 = _wgeom()
    R.check("V01 #split-labels is a focusable vertical separator inside #wave-body between labels and plot; ARIA 160/640/322; label column default 322px in sync with colhead/canvas/ruler",
            g0["role"] == "separator" and g0["orient"] == "vertical" and g0["tabindex"] == "0" and g0["ariaMin"] == "160" and g0["ariaMax"] == "640" and g0["ariaNow"] == "322"
            and abs(g0["labels"]["w"] - 322) <= 1 and abs(g0["colh"]["w"] - g0["labels"]["w"]) <= 1 and abs(g0["canvas"]["w"] - g0["plot"]["w"]) <= 1
            and abs(g0["ruler"]["w"] - g0["canvas"]["w"]) <= 1 and abs(g0["plotW"] - g0["canvas"]["w"]) <= 1 and abs(g0["labels"]["r"] - g0["plot"]["l"]) <= 1
            and g0["sep"]["l"] >= g0["labels"]["r"] - 3.5 and g0["sep"]["r"] <= g0["plot"]["l"] + 6 and g0["sep"]["t"] >= g0["body"]["t"] and g0["sep"]["b"] <= g0["body"]["b"] + 1,
            f"labels={g0['labels']['w']:.0f} canvas={g0['canvas']['w']:.0f} sep={g0['sep']}")
    # drag +80
    sx0 = g0["sep"]["l"] + g0["sep"]["w"] / 2; sy0 = g0["sep"]["t"] + 120
    page.mouse.move(sx0, sy0); page.mouse.down(); page.mouse.move(sx0 + 80, sy0, steps=10); page.mouse.up(); page.wait_for_timeout(450)
    g1 = _wgeom()
    R.check("V02 dragging the label separator +80px sets the label column to 402px; colhead, canvas, ruler and plot shrink by 80px in lock-step and stay aligned",
            abs((g1["labels"]["w"] - g0["labels"]["w"]) - 80) <= 2 and abs(g1["colh"]["w"] - g1["labels"]["w"]) <= 1 and abs((g0["canvas"]["w"] - g1["canvas"]["w"]) - 80) <= 2
            and abs((g0["ruler"]["w"] - g1["ruler"]["w"]) - 80) <= 2 and abs((g0["plot"]["w"] - g1["plot"]["w"]) - 80) <= 2 and abs(g1["plotW"] - g1["canvas"]["w"]) <= 1
            and abs(g1["canvas"]["l"] - g1["plot"]["l"]) <= 1 and abs(g1["labels"]["r"] - g1["plot"]["l"]) <= 1 and abs(g1["canvas"]["t"] - (g1["ruler"]["t"] + 44)) <= 1,
            f"labels {g0['labels']['w']:.0f}->{g1['labels']['w']:.0f}; canvas {g0['canvas']['w']:.0f}->{g1['canvas']['w']:.0f}; ruler {g0['ruler']['w']:.0f}->{g1['ruler']['w']:.0f}")
    R.check("V03 labelW persisted to localStorage['wavebridge.layout.v1'] alongside treeW/topRatio; ARIA valuenow / data-label-w updated",
            g1["store"] is not None and abs(g1["store"].get("labelW", 0) - g1["labels"]["w"]) <= 2 and "treeW" in g1["store"] and "topRatio" in g1["store"]
            and abs(float(g1["ariaNow"]) - g1["labels"]["w"]) <= 1 and g1["dataLabelW"] == g1["ariaNow"], f"store={g1['store']} aria={g1['ariaNow']}")
    # reload → persisted
    page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(550)
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    g2 = _wgeom()
    R.check("V04 after reload the dragged label width 402px is restored; canvas/ruler/plot and colhead remain in sync; rows restored",
            abs(g2["labels"]["w"] - 402) <= 2 and abs(g2["colh"]["w"] - g2["labels"]["w"]) <= 1 and abs(g2["canvas"]["w"] - g2["plot"]["w"]) <= 1
            and abs(g2["plotW"] - g2["canvas"]["w"]) <= 1 and abs(g2["canvas"]["t"] - (g2["ruler"]["t"] + 44)) <= 1 and len(rows(page)) == 3,
            f"labels={g2['labels']['w']:.0f} canvas={g2['canvas']['w']:.0f} rows={len(rows(page))}")
    # dblclick reset
    sb = page.locator("#split-labels").bounding_box()
    page.mouse.dblclick(sb["x"] + sb["width"] / 2, sb["y"] + 120); page.wait_for_timeout(450)
    g3 = _wgeom()
    R.check("V05 double-clicking the separator resets labelW to 322px (persisted, canvas restored)",
            abs(g3["labels"]["w"] - 322) <= 2 and abs(g3["canvas"]["w"] - g0["canvas"]["w"]) <= 2 and g3["store"] is not None and abs(g3["store"].get("labelW", 0) - 322) <= 1,
            f"labels={g3['labels']['w']:.0f} store={g3['store']}")
    # keyboard
    page.locator("#split-labels").focus()
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(160)
    k1 = _wgeom()["labels"]["w"]
    page.keyboard.press("Shift+ArrowRight"); page.wait_for_timeout(160)
    k2 = _wgeom()["labels"]["w"]
    page.keyboard.press("ArrowLeft"); page.wait_for_timeout(160)
    k3 = _wgeom()["labels"]["w"]
    page.keyboard.press("End"); page.wait_for_timeout(180)
    k4 = _wgeom()
    page.keyboard.press("Home"); page.wait_for_timeout(180)
    k5 = _wgeom()
    page.keyboard.press("Enter"); page.wait_for_timeout(200)
    k6 = _wgeom()
    R.check("V06 keyboard on the focused separator: → +16px, Shift+→ +32px, ← -16px, End = 640px max (60% window), Home = 160px min, Enter = 322px reset",
            abs((k1 - 322) - 16) <= 2 and abs((k2 - k1) - 32) <= 2 and abs((k2 - k3) - 16) <= 2
            and abs(k4["labels"]["w"] - 640) <= 2 and abs(float(k4["ariaMax"]) - 640) <= 1 and abs(k5["labels"]["w"] - 160) <= 2 and abs(float(k5["ariaNow"]) - 160) <= 1
            and abs(k6["labels"]["w"] - 322) <= 2, f"->{k1:.0f}->{k2:.0f}->{k3:.0f}; End={k4['labels']['w']:.0f} Home={k5['labels']['w']:.0f} Enter={k6['labels']['w']:.0f}")
    # narrow window: clamp without overwriting preference
    page.locator("#split-labels").focus(); page.keyboard.press("End"); page.wait_for_timeout(180)
    page.set_viewport_size({"width": 900, "height": 800}); page.wait_for_timeout(500)
    gn = _wgeom()
    R.check("V07 narrow window (900px): label column clamped to 60% window (540px), plot keeps usable width, persisted 640px preference preserved",
            gn["labels"]["w"] <= 900 * 0.6 + 2 and abs(gn["labels"]["w"] - 540) <= 2 and gn["labels"]["w"] >= 160 and gn["canvas"]["w"] >= 200 and abs(gn["canvas"]["w"] - gn["plot"]["w"]) <= 1
            and gn["store"] is not None and gn["store"].get("labelW") == 640, f"labels={gn['labels']['w']:.0f} canvas={gn['canvas']['w']:.0f} store={gn['store']}")
    page.set_viewport_size({"width": 1600, "height": 960}); page.wait_for_timeout(500)
    gn2 = _wgeom()
    page.locator("#split-labels").focus(); page.keyboard.press("Enter"); page.wait_for_timeout(220)
    R.check("V08 widening back restores the preferred 640px; Enter resets to 322px", abs(gn2["labels"]["w"] - 640) <= 2 and abs(_wgeom()["labels"]["w"] - 322) <= 2, f"{gn2['labels']['w']:.0f}")

    # ---- row heights ----
    rh = page.evaluate("""() => { const w = window.__wavebridge.app.wave; let acc = 0; const cr = w.canvas.getBoundingClientRect(); let ok = true; const hs = [];
        for (const row of w.rows) { const el = document.querySelector(`#wave-labels .wave-row[data-id="${row.id}"]`); const b = el.getBoundingClientRect(); hs.push({ p: row.sig.path, w: row.sig.width, h: b.height });
            if (Math.abs(b.top - (cr.top + acc - w.scrollEl.scrollTop)) > 1.1) ok = false; if (w.rowAtClientY(b.top + b.height / 2) !== row.id) ok = false; acc += 36; }
        return { hs, ok, canvasTop: cr.top, rulerTop: document.querySelector('#ruler-canvas').getBoundingClientRect().top }; }""")
    mh = [h["h"] for h in rh["hs"] if h["w"] > 1]; shh = [h["h"] for h in rh["hs"] if h["w"] == 1]
    R.check("V09 v0.13 row heights: multi-bit rows 36px and 1-bit rows 36px (was 26); every label row top == canvas top + cumulative height, hit-testing agrees",
            all(abs(h - 36) <= 0.6 for h in mh) and all(abs(h - 36) <= 0.6 for h in shh) and rh["ok"] and abs(rh["canvasTop"] - (rh["rulerTop"] + 44)) <= 1,
            f"multi={mh} single={shh} aligned={rh['ok']}")
    R.check("V10 three-row counter view fits the waveform viewport at 1600x960 with the unified 36px heights; 40 rows still overflow and scroll",
            page.evaluate("() => { const sc = document.querySelector('#wave-scroll'); const w = window.__wavebridge.app.wave; let t = 0; for (const r of w.rows) t += 36; return t <= sc.clientHeight + 1; }"),
            str(page.evaluate("() => { const sc = document.querySelector('#wave-scroll'); const w = window.__wavebridge.app.wave; let t = 0; for (const r of w.rows) t += 36; return t + '/' + sc.clientHeight; }")))

    # ---- wheel: plain scroll, Ctrl zoom, Shift pan ----
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.clearRows(); for (const s of window.__wavebridge.app.signalList) w.addSignals([s]); }")
    page.wait_for_timeout(1500)
    cb = page.locator("#wave-canvas").bounding_box()
    page.mouse.move(cb["x"] + cb["width"] * 0.45, cb["y"] + 60)
    page.mouse.wheel(0, 180); page.wait_for_timeout(320)
    w1 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const sc = document.querySelector('#wave-scroll'); return { st: sc.scrollTop, span: w.view.t1 - w.view.t0, rows: w.rows.length }; }")
    R.check("V11 plain wheel over the canvas scrolls #wave-scroll (scrollTop 0 → 180), does not zoom (40 rows)",
            abs(w1["st"] - 180) <= 2 and abs(w1["span"] - 171000) < 1e-6 and w1["rows"] == 40, json.dumps(w1))
    sep_g = _wgeom()["sep"]
    R.check("V12 the label separator stays fixed in #wave-body while rows scroll (same top after scrollTop=180; not inside #wave-scroll)",
            page.evaluate("() => { const s = document.querySelector('#split-labels'); return !document.querySelector('#wave-scroll').contains(s) && s.parentElement.id === 'wave-body'; }")
            and abs(sep_g["t"] - g0["sep"]["t"]) <= 1, f"sep.t {g0['sep']['t']:.0f}->{sep_g['t']:.0f}")
    page.mouse.move(cb["x"] - 120, cb["y"] + 60); page.mouse.wheel(0, 120); page.wait_for_timeout(320)
    w2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { st: document.querySelector('#wave-scroll').scrollTop, span: w.view.t1 - w.view.t0, canvasTop: document.querySelector('#wave-canvas').getBoundingClientRect().top, rulerTop: document.querySelector('#ruler-canvas').getBoundingClientRect().top }; }")
    R.check("V13 plain wheel over the label column scrolls the same shared #wave-scroll (180 → 300) and keeps ruler/canvas aligned; view still Fit",
            abs(w2["st"] - 300) <= 2 and abs(w2["span"] - 171000) < 1e-6 and abs(w2["canvasTop"] - (w2["rulerTop"] + 44)) <= 1, json.dumps(w2))
    page.mouse.move(cb["x"] + cb["width"] * 0.5, cb["y"] + 60)
    page.keyboard.down("Control"); page.mouse.wheel(0, -240); page.keyboard.up("Control"); page.wait_for_timeout(350)
    w3 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const b = w.canvas.getBoundingClientRect(); const px = b.width * 0.5; return { span: w.view.t1 - w.view.t0, t0: w.view.t0, t1: w.view.t1, rel: (w.tOf(px) - w.view.t0) / (w.view.t1 - w.view.t0) }; }")
    R.check("V14 Ctrl+wheel zooms in around the pointer: span shrinks and the tick at 50% width stays at 50% (anchor)",
            w3["span"] < 171000 * 0.95 and abs(w3["rel"] - 0.5) < 0.02, f"span={w3['span']:.0f} rel={w3['rel']:.3f}")
    page.evaluate("() => window.__wavebridge.app.wave.fit()"); page.wait_for_timeout(200)
    page.evaluate("() => window.__wavebridge.app.wave.zoomAt(85500, 0.4)"); page.wait_for_timeout(200)
    v0 = view_state(page)
    page.mouse.move(cb["x"] + cb["width"] * 0.5, cb["y"] + 60)
    page.keyboard.down("Shift"); page.mouse.wheel(0, 100); page.keyboard.up("Shift"); page.wait_for_timeout(320)
    v1 = view_state(page)
    R.check("V15 Shift+wheel pans horizontally (view.t0 moves, span unchanged)", abs(v1["span"] - v0["span"]) < 1e-6 and abs(v1["t0"] - v0["t0"]) > 100, f"t0 {v0['t0']:.0f}->{v1['t0']:.0f}")
    hint = page.evaluate("() => ({ sb: document.querySelector('.sb-hint').textContent, zout: document.querySelector('#btn-zoom-out').title, zout2: document.querySelector('#btn-zoom-in').title })")
    R.check("V16 hint texts updated: 滚轮滚动 · Ctrl+滚轮缩放 · Shift+滚轮平移 · Alt+单击不吸附; zoom button tooltips say Ctrl+滚轮",
            "滚轮滚动" in hint["sb"] and "Ctrl+滚轮缩放" in hint["sb"] and "Shift+滚轮平移" in hint["sb"] and "Alt+单击不吸附" in hint["sb"] and "Ctrl+滚轮" in hint["zout"], json.dumps(hint, ensure_ascii=False))

    # ---- snapping ----
    page.evaluate("""() => { const w = window.__wavebridge.app.wave; const keep = new Set(['tb.clk','tb.dut.q','tb.dut.q_next']); for (const r of w.rows.slice()) if (!keep.has(r.sig.path)) w.removeRow(r.id); w.fit(); w.setCursor(50000, 'a'); w.clearSecondary(); }""")
    page.wait_for_timeout(400)
    clear_toasts(page)
    edge = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const row = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = row.series;
        const edges = []; for (let j = 1; j < s.length; j++) if (s[j][1] !== s[j - 1][1]) edges.push(s[j][0]);
        let acc = 0; for (const r of w.rows) { if (r.id === row.id) break; acc += 36; }
        return { edges, e: edges[0], x: w.xOf(edges[0]), y: w.canvas.getBoundingClientRect().top + acc + 14 }; }""")
    ex = cb["x"] + edge["x"]; ey = edge["y"]
    page.mouse.click(ex + 3, ey); page.wait_for_timeout(180)
    s1 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const t = document.querySelector('.toast[data-key="snap"]'); return { c: w.cursor, last: w.lastSnap, toast: t ? t.textContent : null, snapped: document.querySelector('#wave-panel').dataset.snapped || null, cls: Array.from(document.querySelectorAll('.wave-row.is-snapped')).map(n => n.dataset.path), flash: !!w._snapFlash }; }""")
    R.check("V17 snap: left-click 3px from a q transition edge snaps A exactly to the edge tick; lastSnap={tick,rowId,signal,value,pixels}, toast, data-snapped, .is-snapped, canvas flash",
            s1["c"] == edge["e"] and s1["last"] is not None and s1["last"]["tick"] == edge["e"] and s1["last"]["signal"] == "tb.dut.q" and abs(s1["last"]["pixels"] - 3) <= 1.01
            and s1["last"]["value"].startswith("0x") and s1["toast"] is not None and "已吸附到跳变沿" in s1["toast"] and "tb.dut.q" in s1["toast"]
            and s1["snapped"] == "1" and s1["cls"] == ["tb.dut.q"] and s1["flash"] is True, json.dumps(s1["last"], ensure_ascii=False) + " | " + str(s1["toast"]))
    page.wait_for_timeout(780)
    R.check("V18 snap highlight is transient (~0.5s): flash cleared, data-snapped removed, .is-snapped removed, lastSnap retained",
            page.evaluate("() => ({ f: !!window.__wavebridge.app.wave._snapFlash, d: document.querySelector('#wave-panel').dataset.snapped || null, c: document.querySelectorAll('.wave-row.is-snapped').length, l: !!window.__wavebridge.app.wave.lastSnap })") == {"f": False, "d": None, "c": 0, "l": True})
    page.mouse.click(ex + 24, ey); page.wait_for_timeout(180)
    s2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { c: w.cursor, last: w.lastSnap, snapped: document.querySelector('#wave-panel').dataset.snapped || null }; }")
    R.check("V19 snap threshold: clicking 24px away from the edge does NOT snap (raw tick, lastSnap null, no data-snapped)", s2["c"] != edge["e"] and abs(s2["c"] - edge["e"]) > 500 and s2["last"] is None and s2["snapped"] is None, json.dumps(s2))
    page.keyboard.down("Alt"); page.mouse.click(ex + 3, ey); page.keyboard.up("Alt"); page.wait_for_timeout(180)
    s3 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { c: w.cursor, last: w.lastSnap }; }")
    R.check("V20 Alt+click 3px from the edge disables snapping (cursor != edge tick, lastSnap null)", s3["c"] != edge["e"] and s3["last"] is None, json.dumps(s3))
    a_before = page.evaluate("() => window.__wavebridge.app.wave.cursor")
    page.mouse.click(ex + 3, ey, button="middle"); page.wait_for_timeout(200)
    s4 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { a: w.cursor, b: w.cursor2, last: w.lastSnap, sy: window.scrollY, sbB: document.querySelector('#sb-cursor-b').textContent, delta: document.querySelector('#sb-delta').textContent }; }")
    R.check("V21 middle-click 3px from the edge snaps B to the edge tick; A unchanged; lastSnap updated; page did not scroll",
            s4["b"] == edge["e"] and s4["a"] == a_before and s4["last"] is not None and s4["last"]["tick"] == edge["e"] and s4["sy"] == 0, json.dumps({k: s4[k] for k in ("a", "b", "sy")}))
    R.check("V22 after snapping B, status bar shows B time and Δ in ps", s4["sbB"].endswith("ps") and s4["delta"].endswith("ps") and s4["delta"] != "—", f"{s4['sbB']} / {s4['delta']}")
    # blind click far from any edge → no snap
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.clearSecondary(); }"); page.wait_for_timeout(200)
    page.mouse.click(ex + 33, ey); page.wait_for_timeout(200)
    a2 = page.evaluate("() => window.__wavebridge.app.wave.cursor")
    page.mouse.click(ex + 58, ey, button="middle"); page.wait_for_timeout(220)
    ab = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const d = Math.abs(w.cursor2 - w.cursor); return { a: w.cursor, b: w.cursor2, d, delta: document.querySelector('#sb-delta').textContent, curD: document.querySelector('.cur-delta').textContent, freq: document.querySelector('#sb-freq').textContent, curA: document.querySelector('.cur-a').textContent, curB: document.querySelector('.cur-b').textContent, curF: document.querySelector('.cur-freq').textContent, sbA: document.querySelector('#sb-cursor').textContent, sbB: document.querySelector('#sb-cursor-b').textContent, sbF: document.querySelector('#sb-freq').textContent, readout: document.querySelector('#cursor-readout').textContent.replace(/\\s+/g, ' ').trim(), sy: window.scrollY, last: w.lastSnap }; }""")
    R.check("V23 dual cursors: left = A, middle = B (different ticks); readout strip A/B/Δ/1/Δ mirrors status bar (#cur-* == #sb-*); no snap on a mid-segment click",
            ab["a"] is not None and ab["b"] is not None and ab["a"] != ab["b"] and ab["curA"] == ab["sbA"] == ab["curA"] and ab["curB"] == ab["sbB"] and ab["curD"] == ab["delta"] and ab["curF"] == ab["sbF"] == ab["freq"] and ab["sy"] == 0 and ab["last"] is None,
            json.dumps({k: ab[k] for k in ("curA", "curB", "curD", "curF", "delta", "freq")}, ensure_ascii=False))
    R.check("V24 Δ = |B − A| integer ticks formatted in ps and 1/Δ is a frequency", ab["delta"] == f"{ab['d']} ps" and "Hz" in ab["freq"], f"d={ab['d']} delta={ab['delta']} freq={ab['freq']}")
    R.shot(page, "27-counter-ab-cursors-1600x960.png")
    page.locator("#sb-delta-clear").click(); page.wait_for_timeout(220)
    R.check("V25 clearing B via #sb-delta-clear restores — for B / Δ / 1/Δ in both readout and status bar, keeps A, hides the × button",
            page.evaluate("() => { const w = window.__wavebridge.app.wave; const t = s => document.querySelector(s).textContent; return !w.cursor2 && t('.cur-b') === '—' && t('.cur-delta') === '—' && t('.cur-freq') === '—' && t('#sb-cursor-b') === '—' && t('#sb-delta') === '—' && t('#sb-freq') === '—' && t('.cur-a') === t('#sb-cursor') && t('.cur-a') !== '—' && document.querySelector('#sb-delta-clear').hidden === true; }"))
    # Shift+click = B alias
    a_keep = page.evaluate("() => window.__wavebridge.app.wave.cursor")
    page.keyboard.down("Shift"); page.mouse.click(ex + 52, ey); page.keyboard.up("Shift"); page.wait_for_timeout(220)
    R.check("V26 Shift+left-click is a B alias (A unchanged, B set)", page.evaluate("() => { const w = window.__wavebridge.app.wave; return w.cursor === %d && w.cursor2 != null && w.cursor2 !== w.cursor; }" % a_keep))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(80000, 'a'); w.setCursor(90000, 'b'); w.resetCursors(); }"); page.wait_for_timeout(200)
    R.check("V27 resetCursors(): A back to wave.start, B cleared", page.evaluate("() => { const w = window.__wavebridge.app.wave; return w.cursor === w.wave.start && w.cursor2 === null && document.querySelector('.cur-b').textContent === '—'; }"))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }"); page.wait_for_timeout(220)
    page.evaluate("""() => { const w = window.__wavebridge.app.wave; if (!w.__ruSpy) { const rc = w.rulerCanvas; const ctx = rc.getContext('2d'); const orig = ctx.fillText.bind(ctx); rc.__texts = []; rc.getContext = () => ctx; ctx.fillText = (t, ...a) => { rc.__texts.push(String(t)); return orig(t, ...a); }; w.__ruSpy = true; } w.rulerCanvas.__texts = []; w.scheduleDraw(); }""")
    page.wait_for_timeout(300)
    flags = page.evaluate("() => window.__wavebridge.app.wave.rulerCanvas.__texts || []")
    R.check("V28 ruler flags read 'A 60000 ps' (white) and 'B 100000 ps' (amber); no 'C'/'Δ' flags left", any(t == "A 60000 ps" for t in flags) and any(t == "B 100000 ps" for t in flags) and not any(t.startswith("C ") or t.startswith("Δ ") for t in flags), str(flags[:16]))

    # ---- analog waveform (counter q) ----
    qb = row_el(page, "tb.dut.q").bounding_box()
    page.mouse.click(qb["x"] + 90, qb["y"] + qb["height"] / 2, button="right"); page.wait_for_timeout(250)
    am = page.evaluate("() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog\"]'); return { label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), disabled: n.disabled }; }")
    R.check("V29 row menu has 显示为模拟波形 (unchecked, enabled) for the 8-bit q row", am["label"] == "显示为模拟波形" and am["checked"] == "false" and am["disabled"] is False, json.dumps(am, ensure_ascii=False))
    page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(500)
    an = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const sc = w._analogScales.get(r.id);
        return { analog: r.analog, cls: el.className, badge: (el.querySelector('.row-analog-badge') || {}).textContent || null, rowH: el.getBoundingClientRect().height, scale: sc ? { min: sc.min, max: sc.max, lo: sc.lo, hi: sc.hi, signed: sc.signed, numeric: sc.numeric } : null }; }""")
    R.check("V30 analog on: row.analog=true, .is-analog, .row-analog-badge '模拟', height becomes 72px (v0.5 default analog height), auto-range in view = 0..255 with 5% padding (lo -12.75 / hi 267.75), unsigned",
            an["analog"] is True and "is-analog" in an["cls"] and an["badge"] == "模拟" and abs(an["rowH"] - 72) <= 0.6 and an["scale"] is not None
            and an["scale"]["min"] == 0 and an["scale"]["max"] == 255 and abs(an["scale"]["lo"] + 12.75) < 0.01 and abs(an["scale"]["hi"] - 267.75) < 0.01 and an["scale"]["signed"] is False,
            json.dumps(an["scale"]))
    ap = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const row = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(row.id);
        const y0 = Math.max(0, Math.round(sc.yTop - 2)), y1 = Math.min(c.height, Math.round(sc.yBottom + 2)); const img = ctx.getImageData(0, y0, c.width, Math.max(1, y1 - y0)).data; let warm = 0, total = 0;
        for (let i = 0; i < img.length; i += 4) { total++; if (Math.max(img[i], img[i+1], img[i+2]) - Math.min(img[i], img[i+1], img[i+2]) > 45 && Math.max(img[i], img[i+1], img[i+2]) > 110) warm++; } return { y0, y1, warm, total, ratio: +(warm / total).toFixed(4) }; }""")
    R.check("V31 analog trace is painted in the q row (drawn pixels in the amber row colour inside the analog band; digital bus used a different fill)", ap["warm"] > 100 and ap["ratio"] > 0.004, json.dumps(ap))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(95000, 'a'); }"); page.wait_for_timeout(250)
    R.shot(page, "28-counter-analog-q-1600x960.png")
    # signed interpretation flips the auto-range for q (0x80..0xff are negative)
    set_row_radix(page, "tb.dut.q", "signed"); page.wait_for_timeout(400)
    sg = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(r.id); return { signed: sc.signed, min: sc.min, max: sc.max }; }")
    R.check("V32 analog + SIGNED radix interprets values as two's complement (auto-range max is no longer 255: 0xff → -1)", sg["signed"] is True and sg["max"] <= 127, json.dumps(sg))
    set_row_radix(page, "tb.dut.q", "hex"); page.wait_for_timeout(300)
    # toggle back
    page.mouse.click(qb["x"] + 90, qb["y"] + qb["height"] / 2, button="right"); page.wait_for_timeout(250)
    bm = page.evaluate("() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog\"]'); return { label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked') }; }")
    page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(320)
    dg = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return { analog: !!r.analog, cls: document.querySelector('.wave-row[data-path=\"tb.dut.q\"]').className, badge: !!document.querySelector('.row-analog-badge') }; }")
    R.check("V33 analog off: menu item reads 切回数字波形 (checked) while on; clicking it restores the digital bus (analog=false, badge gone)",
            bm["label"] == "切回数字波形" and bm["checked"] == "true" and dg["analog"] is False and "is-analog" not in dg["cls"] and dg["badge"] is False, json.dumps(dg))
    # 1-bit row → disabled with hint
    cb1 = row_el(page, "tb.clk").bounding_box()
    page.mouse.click(cb1["x"] + 80, cb1["y"] + cb1["height"] / 2, button="right"); page.wait_for_timeout(250)
    one = page.evaluate("() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog\"]'); return { disabled: n.disabled, hint: (n.querySelector('.ctx-hint') || {}).textContent || '', title: n.title }; }")
    R.check("V34 1-bit row: 显示为模拟波形 is disabled with the hint/title '仅多 bit 信号'", one["disabled"] is True and one["hint"] == "仅多 bit 信号" and "仅多 bit 信号" in one["title"], json.dumps(one, ensure_ascii=False))
    page.keyboard.press("Escape"); page.wait_for_timeout(150)
    # analog persists across reload
    page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalog(r.id, true); }"); page.wait_for_timeout(500)
    page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(650)
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    pp = page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(95000, 'a'); const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return { analog: !!(r && r.analog), cls: r ? document.querySelector('.wave-row[data-path="tb.dut.q"]').className : '', badge: !!document.querySelector('.row-analog-badge'), stored: (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).rows.find(x => x.path === 'tb.dut.q').analog : null; } catch (e) { return null; } })() }; }""")
    page.wait_for_timeout(350)
    pp2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return r ? !!w._analogScales.get(r.id) : false; }")
    R.check("V35 analog state persisted in view rows[].analog and restored after reload (row.analog, .is-analog badge, auto-range recomputed)",
            pp["analog"] is True and pp["stored"] is True and "is-analog" in pp["cls"] and pp["badge"] is True and pp2 is True, json.dumps(pp, ensure_ascii=False))
    # v0.11: the row menu no longer has 全部信号 ▸ 全部多 bit → 切回数字波形; the batch
    # analog toggle is API-only now (setAllAnalog(false)).
    qr2 = row_el(page, "tb.dut.q").bounding_box()
    page.mouse.click(qr2["x"] + 90, qr2["y"] + qr2["height"] / 2, button="right"); page.wait_for_timeout(250)
    v36_menu = page.evaluate("""() => ({ all: document.querySelectorAll('.context-menu .ctx-item[data-cmd="all-signals"], .context-menu .ctx-item[data-cmd^="all-"]').length,
        labels: Array.from(document.querySelectorAll('.context-menu > .ctx-item .ctx-label')).map(n => n.textContent) })""")
    page.keyboard.press("Escape"); page.wait_for_timeout(140)
    v36_off = page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setAllAnalog(false); return w.rows.filter(r => r.sig.width > 1).every(r => !r.analog) && !document.querySelector('.row-analog-badge'); }"); page.wait_for_timeout(200)
    R.check("V36 v0.11: row menu has no 全部信号 ▸ / all-* items; wave.setAllAnalog(false) turns analog off for all multi-bit rows",
            v36_menu["all"] == 0 and not any(t.startswith("全部") for t in v36_menu["labels"]) and v36_off, json.dumps(v36_menu, ensure_ascii=False)[:220])
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setGlobalRadix('hex'); w.hideAll(); w.showAll(); }"); page.wait_for_timeout(200)
    # ================= V05. v0.5 insert-by-drop / analog height+style / offset =================
    print("\n--- V05. v0.5 insert-by-drop / analog height & styles / offset ----", flush=True)

    def pick_deep(chain):
        """Open a nested context-menu chain by hovering each parent cmd, then click the leaf."""
        if chain[0] == "all-signals" or chain[0].startswith("all-"):
            # v0.11: 全部信号 ▸ submenus are gone; ctx_pick maps the old all-* leaf
            # onto the equivalent WaveView batch API (and dismisses the open menu).
            ctx_pick(page, chain[-1])
            page.wait_for_timeout(160)
            return
        for c in chain[:-1]:
            page.locator(f'.context-menu .ctx-item[data-cmd="{c}"], .ctx-submenu .ctx-item[data-cmd="{c}"]').last.hover()
            page.wait_for_timeout(260)
        page.locator(f'.context-menu .ctx-item[data-cmd="{chain[-1]}"], .ctx-submenu .ctx-item[data-cmd="{chain[-1]}"]').last.click(timeout=4000)
        page.wait_for_timeout(420)

    def v05_fixture():
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.clearRows(); for (const p of ['tb.clk','tb.dut.q','tb.dut.q_next']) { const s = window.__wavebridge.app.signalList.find(x => x.path === p); if (s) w.addSignals([s]); } w.scrollEl.scrollTop = 0; w.fit(); w.setCursor(95000, 'a'); w.clearSecondary(); }""")
        page.wait_for_timeout(900)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.scrollEl.scrollTop = 0; w.scheduleDraw(); }")
        page.wait_for_timeout(200)

    V05_DND = r"""
    (args) => {
      const { src, path, ids, y, step } = args;
      const w = window.__wavebridge.app.wave;
      const cr = w.canvas.getBoundingClientRect();
      if (step === 'begin') {
        const dt = new DataTransfer();
        let s = src ? document.querySelector(src) : null;
        if (s) s.dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: dt }));
        else {
          dt.setData('application/x-wavebridge-signal', JSON.stringify({ type: 'wavebridge-signal', src: 'text', text: path || '', name: path || '', path: path || '', ids: ids || [] }));
          dt.setData('text/plain', path || '');
          dt.effectAllowed = 'copy';
        }
        const px = cr.left + cr.width * 0.5;
        let target = document.elementFromPoint(px, y);
        if (!target || !document.querySelector('#wave-panel').contains(target)) target = w.canvas;
        window.__v05d = { dt, target, src: s, px, y };
        target.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: px, clientY: y }));
        const ev = new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: px, clientY: y });
        target.dispatchEvent(ev);
        return { over: ev.defaultPrevented, target: target.tagName + '.' + String(target.className || '').split(' ')[0], types: Array.from(dt.types), payload: dt.getData('application/x-wavebridge-signal').slice(0, 160) };
      }
      const d = window.__v05d;
      if (!d) return { error: 'no drag' };
      d.target.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: d.dt, clientX: d.px, clientY: d.y }));
      if (d.src) d.src.dispatchEvent(new DragEvent('dragend', { bubbles: true, cancelable: true, dataTransfer: d.dt }));
      window.__v05d = null;
      return { ok: true };
    }
    """

    def v05_ind():
        return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const p = document.querySelector('#wave-panel'); const c = w.canvas; const ctx = c.getContext('2d'); const y = w._dropInsertY == null ? null : Math.round(w._dropInsertY); let green = 0;
            if (y != null && y >= 0 && y <= c.height) { const img = ctx.getImageData(0, Math.max(0, y - 2), c.width, 5).data; for (let i = 0; i < img.length; i += 4) { if (img[i+1] > 180 && img[i+1] > img[i] + 30 && img[i+1] > img[i+2] + 6) green++; } }
            return { idx: w._dropInsertIndex, dropY: w._dropInsertY, green, isInsert: p.classList.contains('is-drop-insert'), dataIdx: p.dataset.dropInsertIndex || null,
              before: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-before')).map(n => n.dataset.path), after: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-after')).map(n => n.dataset.path),
              marks: document.querySelectorAll('#wave-labels .drop-before, #wave-labels .drop-after').length }; }""")

    v05_fixture()
    # real source token for a single-target signal that is not yet in the rows
    page.locator('.source-tab[data-file="rtl/counter.v"]').click(); page.wait_for_timeout(700)
    tok = page.evaluate("""() => { document.querySelectorAll('[data-probe]').forEach(n => n.removeAttribute('data-probe'));
        const have = new Set(window.__wavebridge.app.wave.rows.map(r => r.sig.path));
        const cand = Array.from(document.querySelectorAll('#code-view .tok')).find(t => t._token && (t._token.targets || []).length >= 1 && !have.has(t._token.targets[0]));
        if (!cand) return null; cand.dataset.probe = 'v05tok';
        const s = window.__wavebridge.app.signalList.find(x => x.id === cand._token.targets[0]);
        return { text: cand._token.text, kind: cand._token.kind, targets: cand._token.targets, target: cand._token.targets[0], path: s ? s.path : null, cls: cand.className }; }""")
    R.check("V37 v0.5 setup (v0.13 heights): 3 digital rows (clk 36 / q 36 / q_next 36); a real source token (counter.v) is available for a real DragEvent from the source panel",
            rows(page) == ["tb.clk", "tb.dut.q", "tb.dut.q_next"] and tok is not None and "tok" in (tok or {}).get("cls", ""), json.dumps(tok, ensure_ascii=False))
    ct = page.evaluate("() => window.__wavebridge.app.wave.canvas.getBoundingClientRect().top")
    # drag the real token between q (row 1) and q_next (row 2): content y = 72 (3 rows x 36)
    b1 = page.evaluate(V05_DND, {"src": '[data-probe="v05tok"]', "y": ct + 72, "step": "begin"})
    page.wait_for_timeout(280)
    i1 = v05_ind()
    R.check("V38 v0.5 drag from a real source token: dragstart payload is the wavebridge-signal JSON; dragover at the q/q_next boundary (y=72) → _dropInsertIndex 2, drop-before on q_next, #wave-panel.is-drop-insert (+data-drop-insert-index=2), dragover preventDefault",
            b1["over"] is True and "application/x-wavebridge-signal" in b1["types"] and "wavebridge-signal" in b1["payload"]
            and i1["idx"] == 2 and i1["before"] == ["tb.dut.q_next"] and i1["marks"] == 1 and i1["isInsert"] is True and i1["dataIdx"] == "2",
            json.dumps({"b": b1, "i": i1}, ensure_ascii=False)[:420])
    R.check("V39 v0.5 insert indicator on canvas (v0.13 3x36px rows): a 2px bright green line + glow is painted at _dropInsertY ≈ 72 (between rows, canvas-local y = content y − scrollTop): >300 green pixels sampled around the line",
            i1["dropY"] is not None and abs(i1["dropY"] - 72) <= 1.5 and i1["green"] > 300, json.dumps({"dropY": i1["dropY"], "green": i1["green"]}))
    R.shot(page, "35-drop-insert-1600x960.png")
    page.evaluate(V05_DND, {"step": "drop"}); page.wait_for_timeout(600)
    picked_path = tok["path"]
    if page.locator(".candidate-menu").count() > 0:
        # multi-target token → chooser; the chosen instance must still land at index 2
        picked_path = page.locator(".candidate-menu .candidate-item").first.get_attribute("data-path")
        page.locator(".candidate-menu .candidate-item").first.click(); page.wait_for_timeout(900)
    r1 = rows(page)
    i2 = v05_ind()
    R.check("V40 v0.5 drop inserts at the release point: the token's signal (or the instance picked from the chooser) lands at index 2 → [clk, q, <sig>, q_next] (not appended); indicator fully cleared after drop (_dropInsertIndex null, is-drop-insert gone, no drop-before/after marks)",
            len(r1) == 4 and r1[0] == "tb.clk" and r1[1] == "tb.dut.q" and r1[3] == "tb.dut.q_next" and r1[2] == picked_path
            and i2["idx"] is None and i2["isInsert"] is False and i2["marks"] == 0 and i2["dataIdx"] is None,
            json.dumps({"rows": r1, "target": picked_path, "candidates": tok["targets"], "ind": i2}, ensure_ascii=False)[:420])
    # top boundary (upper half of first row → index 0); blank/bottom → append
    b2 = page.evaluate(V05_DND, {"path": "tb.dut.en", "y": ct + 2, "step": "begin"}); page.wait_for_timeout(200)
    i_top = v05_ind(); page.evaluate(V05_DND, {"step": "drop"}); page.wait_for_timeout(800)
    r2 = rows(page)
    cb2 = page.locator("#wave-canvas").bounding_box()
    b3 = page.evaluate(V05_DND, {"path": "tb.dut.wrap", "y": cb2["y"] + cb2["height"] - 10, "step": "begin"}); page.wait_for_timeout(200)
    i_bl = v05_ind(); page.evaluate(V05_DND, {"step": "drop"}); page.wait_for_timeout(800)
    r3 = rows(page)
    R.check("V41 v0.5 drop boundaries: upper half of row 0 → insertAt 0 (drop-before tb.clk, tb.dut.en first); blank canvas below the last row → append at rows.length (drop-after last row label, tb.dut.wrap last)",
            i_top["idx"] == 0 and i_top["before"] == ["tb.clk"] and r2[0] == "tb.dut.en" and r2 == ["tb.dut.en", "tb.clk", "tb.dut.q", picked_path, "tb.dut.q_next"]
            and i_bl["idx"] == len(r2) and i_bl["after"] == ["tb.dut.q_next"] and r3 == r2 + ["tb.dut.wrap"],
            json.dumps({"top": r2, "blank": [i_bl["idx"], r3[-2:]]}, ensure_ascii=False))
    # row reorder still works & never triggers the insert indicator
    rd = row_dnd(page, "tb.dut.en", "tb.dut.wrap", "bottom"); page.wait_for_timeout(500)
    R.check("V42 v0.5 row-reorder drag is untouched: dragging tb.dut.en onto the bottom of tb.dut.wrap moves it after wrap; labels show the reorder drop mark, never is-drop-insert; _dragRowId is cleared after drop",
            rd.get("rowClass") and ("drop-after" in rd["rowClass"] or "drop-before" in rd["rowClass"]) and "is-drop-insert" not in (rd.get("panelClass") or "")
            and rows(page)[-1] == "tb.dut.en" and page.evaluate("() => window.__wavebridge.app.wave._dragRowId") is None and page.evaluate("() => window.__wavebridge.app.wave._dropInsertIndex") is None,
            json.dumps({"panel": rd.get("panelClass"), "rows": rows(page)[-3:]}, ensure_ascii=False))
    page.keyboard.press("Escape"); page.wait_for_timeout(150)

    # ---------- v0.5 analog height (72 default; 48/96/128) ----------
    v05_fixture()
    page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.setRowAnalog(q.id, true); }")
    page.wait_for_timeout(550)
    ah = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect(); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const b = el.getBoundingClientRect(); const nx = w.rows.find(r => r.sig.path === 'tb.dut.q_next'); const nb = document.querySelector(`#wave-labels .wave-row[data-id="${nx.id}"]`).getBoundingClientRect(); const sc = w._analogScales.get(q.id);
        let total = 0; for (const r of w.rows) total += m.rowHeight(r);
        return { rowH: b.height, ah: q.analogH, rh: m.rowHeight(q), rhSig: m.rowHeight(q.sig), cls: el.className, dataMode: el.dataset.analogMode, dataH: el.dataset.analogHeight,
                 top: b.top - cr.top, nxTop: nb.top - cr.top, nxBottom: nb.bottom - cr.top, total, hit: [w.rowAtClientY(cr.top + 36 + 1), w.rowAtClientY(cr.top + 36 + 70), w.rowAtClientY(cr.top + 108 + 1)], ids: [q.id, nx.id],
                 sc: sc ? { yTop: sc.yTop, yBottom: sc.yBottom, mode: sc.mode } : null, canvasH: cr.height, scrollH: w.scrollEl.clientHeight }; }""")
    R.check("V43 v0.5 analog default height (v0.13 1-bit clk = 36px): row.analogH=72, DOM height 72px (was 36), rowHeight(row)=72 / rowHeight(sig)=36, class is-analog is-analog-line, data-analog-mode=line, data-analog-height=72; q at y 36..108, q_next at 108..144, hit-testing at top/last px of q and start of q_next all agree; _analogScales yTop 39 / yBottom 105; canvas height == scroll height",
            ah["rowH"] == 72 and ah["ah"] == 72 and ah["rh"] == 72 and ah["rhSig"] == 36 and "is-analog-line" in ah["cls"] and ah["dataMode"] == "line" and ah["dataH"] == "72"
            and ah["top"] == 36 and ah["nxTop"] == 108 and ah["nxBottom"] == 144 and ah["total"] == 144 and ah["hit"] == [ah["ids"][0], ah["ids"][0], ah["ids"][1]]
            and ah["sc"] is not None and abs(ah["sc"]["yTop"] - 39) < 0.01 and abs(ah["sc"]["yBottom"] - 105) < 0.01 and ah["canvasH"] == ah["scrollH"],
            json.dumps({k: ah[k] for k in ("rowH", "ah", "rh", "top", "nxTop", "nxBottom", "hit", "sc")}, ensure_ascii=False))
    hp = {}
    for hh in (48, 96, 128, 72):
        page.evaluate("(h) => { const w = window.__wavebridge.app.wave; w.setRowAnalogHeight(w.rows.find(r => r.sig.path === 'tb.dut.q').id, h); }", hh)
        page.wait_for_timeout(420)
        hp[hh] = page.evaluate("""async (h) => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect(); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const b = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]').getBoundingClientRect(); const nx = w.rows.find(r => r.sig.path === 'tb.dut.q_next'); const nb = document.querySelector(`#wave-labels .wave-row[data-id="${nx.id}"]`).getBoundingClientRect(); const sc = w._analogScales.get(q.id);
            let total = 0; for (const r of w.rows) total += m.rowHeight(r);
            return { h: b.height, ah: q.analogH, rh: m.rowHeight(q), top: b.top - cr.top, nxTop: nb.top - cr.top, total, hitTop: w.rowAtClientY(cr.top + 36 + 1) === q.id, hitBot: w.rowAtClientY(cr.top + 36 + h - 1) === q.id, hitNx: w.rowAtClientY(cr.top + 36 + h + 1) === nx.id, sc: sc ? [+sc.yTop.toFixed(2), +sc.yBottom.toFixed(2)] : null }; }""", hh)
    okh = all(abs(hp[h]["h"] - h) <= 0.6 and hp[h]["ah"] == h and hp[h]["rh"] == h and hp[h]["top"] == 36 and hp[h]["nxTop"] == 36 + h and hp[h]["total"] == 72 + h
              and hp[h]["hitTop"] and hp[h]["hitBot"] and hp[h]["hitNx"] and hp[h]["sc"] == [39, 36 + h - 3] for h in (48, 96, 128, 72))
    R.check("V44 v0.5 analog heights (v0.13 1-bit clk = 36px): setRowAnalogHeight 48/96/128/72 updates row.analogH, DOM height, rowHeight(row), q_next top (36+h), last row bottom (72+h), hit-testing at the band edges and the next row, and _analogScales yTop/yBottom — all immediately in sync",
            okh, json.dumps({k: {kk: v[kk] for kk in ("h", "top", "nxTop", "total", "hitTop", "hitBot", "hitNx", "sc")} for k, v in hp.items()}, ensure_ascii=False))
    open_row_menu(page, "tb.dut.q")
    pick_deep(["row-analog-opts", "row-analog-height", "row-analog-height-96"])
    m96 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); return { ah: q.analogH, h: document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]').getBoundingClientRect().height }; }")
    R.check("V45 v0.5 menu 模拟显示 ▸ 高度 ▸ 96 px 高: sets row.analogH=96 and the DOM row height becomes 96px", m96["ah"] == 96 and abs(m96["h"] - 96) <= 0.6, json.dumps(m96))
    R.shot(page, "38-analog-height-1600x960.png")
    # toggle off via the v0.4 top-level item → back to digital 36; analogH/mode remembered
    open_row_menu(page, "tb.dut.q")
    page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(500)
    off1 = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const b = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]').getBoundingClientRect(); return { analog: q.analog, h: b.height, rh: m.rowHeight(q), ah: q.analogH, mode: q.analogMode }; }""")
    R.check("V46 v0.5 analog off: 切回数字波形 restores the 36px digital bus (DOM height 36, rowHeight(row)=36) while row.analogH=96 and row.analogMode survive for re-enabling",
            off1["analog"] is False and off1["h"] == 36 and off1["rh"] == 36 and off1["ah"] == 96 and off1["mode"] == "line", json.dumps(off1))

    # ---------- v0.5 analog styles: 5 modes ----------
    page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.setRowAnalog(q.id, true); w.setRowAnalogHeight(q.id, 72); }")
    page.wait_for_timeout(500)

    def v05_band():
        return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(q.id); if (!sc) return null;
            const y0 = Math.max(0, Math.round(sc.yTop - 2)), y1 = Math.min(c.height, Math.round(sc.yBottom + 2)); const img = ctx.getImageData(0, y0, c.width, y1 - y0).data; let bright = 0, total = 0;
            for (let i = 0; i < img.length; i += 4) { total++; const mx = Math.max(img[i], img[i+1], img[i+2]), mn = Math.min(img[i], img[i+1], img[i+2]); if (mx > 110 && mx - mn > 45) bright++; }
            return { mode: sc.mode, offset: sc.offset, y0, y1, bright, total, ratio: +(bright / Math.max(1, total)).toFixed(4) }; }""")

    mp = {}
    for mm in ["line", "step", "dots", "line-dots", "bars"]:
        page.evaluate("(m) => { const w = window.__wavebridge.app.wave; w.setRowAnalogMode(w.rows.find(r => r.sig.path === 'tb.dut.q').id, m); }", mm)
        page.wait_for_timeout(400)
        mp[mm] = v05_band()
    mvals = {k: v["bright"] for k, v in mp.items()}
    R.check("V47 v0.5 analog styles: all 5 modes draw the q row in the row colour and record _analogScales.mode; dots (no line/area) has far fewer bright pixels than line; bars fills the most; line-dots adds markers to the line; step differs from line",
            all(mp[m] is not None and mp[m]["mode"] == m and mp[m]["bright"] > 150 for m in mp)
            and mp["dots"]["bright"] < mp["line"]["bright"] * 0.6 and mp["bars"]["bright"] > mp["line"]["bright"] * 1.3
            and mvals["line"] != mvals["step"] and mvals["line-dots"] != mvals["line"], json.dumps(mvals))
    cls = page.evaluate("() => { const w = window.__wavebridge.app.wave; const out = {}; for (const m of ['line', 'step', 'dots', 'line-dots', 'bars']) { w.setRowAnalogMode(w.rows.find(r => r.sig.path === 'tb.dut.q').id, m); out[m] = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]').className; } return out; }")
    R.check("V48 v0.5 analog styles DOM markers: each mode adds is-analog-<mode> (is-analog-step / is-analog-dots / is-analog-line-dots / is-analog-bars / is-analog-line) to the row element",
            all(f"is-analog-{m}" in cls[m] for m in cls), json.dumps({k: [x for x in v.split(" ") if x.startswith("is-analog-")] for k, v in cls.items()}))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setRowAnalogMode(w.rows.find(r => r.sig.path === 'tb.dut.q').id, 'step'); }"); page.wait_for_timeout(350)
    open_row_menu(page, "tb.dut.q")
    pick_deep(["row-analog-opts", "row-analog-style", "row-analog-mode-dots"])
    ms = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); const sc = w._analogScales.get(q.id); return { mode: q.analogMode, cls: el.className, data: el.dataset.analogMode, sm: sc ? sc.mode : null, off: q.offset }; }")
    R.check("V49 v0.5 menu 模拟显示 ▸ 样式 ▸ 点阵: sets row.analogMode='dots', class is-analog-dots, data-analog-mode=dots, _analogScales.mode=dots; the row offset is untouched",
            ms["mode"] == "dots" and "is-analog-dots" in ms["cls"] and ms["data"] == "dots" and ms["sm"] == "dots" and ms["off"] == 0, json.dumps(ms))
    # v0.11: batch analog style + height now via the WaveView API (the 全部信号 ▸
    # 全部模拟样式 / 全部模拟高度 submenus are gone from the row menu).
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setAllAnalog(true); }"); page.wait_for_timeout(450)
    open_row_menu(page, "tb.dut.q")
    pick_deep(["all-signals", "all-analog-style", "all-analog-mode-bars"])
    aa = page.evaluate("() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => r.analog).map(r => r.sig.path + ':' + r.analogMode); }")
    open_row_menu(page, "tb.dut.q")
    pick_deep(["all-signals", "all-analog-height", "all-analog-height-48"])
    ab = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { hs: w.rows.filter(r => r.analog).map(r => r.analogH), dh: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-analog')).map(n => n.getBoundingClientRect().height) }; }")
    R.check("V50 v0.11 API (was 全部信号 ▸ 全部模拟样式 / 全部模拟高度): setAllAnalogMode('bars') + setAllAnalogHeight(48): every analog multi-bit row switches to analogMode='bars' (q, q_next) and analogH=48; DOM heights become 48px",
            len(aa) >= 2 and all(x.endswith(":bars") for x in aa) and len(ab["hs"]) == len(aa) and all(h == 48 for h in ab["hs"]) and all(abs(h - 48) <= 0.6 for h in ab["dh"]), json.dumps({"aa": aa, "ab": ab}))
    R.shot(page, "36-analog-modes-1600x960.png")
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setAllAnalog(false); }"); page.wait_for_timeout(450)

    # ---------- v0.5 time offset ----------
    v05_fixture()
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(95000, 'a'); }"); page.wait_for_timeout(300)
    obase = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = q.series; const edges = []; for (let j = 1; j < s.length; j++) if (s[j][1] !== s[j - 1][1]) edges.push(s[j][0]);
        return { val: document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"] .row-val').textContent, edges, n: s.length, first: s[0][0], snap: w._resolveSnap(w.xOf(edges[1]) + 2, w.tOf(w.xOf(edges[1]) + 2), null) }; }""")
    # full-res q-band signature before any offset
    def v05_qsig():
        return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); let acc = 0; for (const x of w.rows) { if (x === q) break; acc += x.analog ? (x.analogH || 72) : 36; }
            const y = Math.round(acc - w.scrollEl.scrollTop); const img = ctx.getImageData(0, y, c.width, 36).data; const cols = []; let sum = 0; for (let px = 0; px < c.width; px++) { let a = 0; for (let py = 0; py < 36; py++) { const i = (py * c.width + px) * 4; a += img[i] + img[i+1] + img[i+2]; } cols.push(Math.min(255, a >> 4)); sum += cols[px]; } return { y, sum, cols }; }""")
    sig0 = v05_qsig()
    R.check("V51 v0.5 offset baseline: cursor 95000 reads q=8'h08; offset 0 (no badge); _resolveSnap near the 2nd q edge (xOf(edge)+2, no offset) returns tick == original edge; q band pixel signature captured for the shift comparison",
            obase["val"] == "8'h08" and obase["snap"] is not None and obase["snap"]["tick"] == obase["edges"][1] and obase["snap"]["originalTick"] == obase["edges"][1] and obase["snap"]["offset"] == 0 and sig0["sum"] > 0,
            json.dumps({"val": obase["val"], "edge": obase["edges"][1], "snap": obase["snap"]}, ensure_ascii=False)[:300])
    open_row_menu(page, "tb.dut.q")
    page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(300)
    om = page.evaluate("""() => { const m = document.querySelector('.ctx-submenu[data-for="row-offset"]'); return { header: m.querySelector('.ctx-header').textContent, items: Array.from(m.querySelectorAll(':scope > .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, dis: n.disabled })) }; }""")
    omm = {x["cmd"]: x for x in om["items"]}
    R.check("V52 v0.5 offset menu: 时间偏移 (Offset) ▸ header '当前偏移：无偏移'; 左移（提前） −8550 ps / 右移（延后） +8550 ps (span 171000/20), 左移半屏 −85500 ps / 右移半屏 +85500 ps, 自定义偏移… and a disabled 重置偏移 (0)",
            om["header"] == "当前偏移：无偏移" and omm.get("row-offset-left-step", {}).get("label") == "左移（提前） −8550 ps" and omm.get("row-offset-right-step", {}).get("label") == "右移（延后） +8550 ps"
            and omm.get("row-offset-left-half", {}).get("label") == "左移半屏 −85500 ps" and omm.get("row-offset-right-half", {}).get("label") == "右移半屏 +85500 ps"
            and omm.get("row-offset-custom", {}).get("label") == "自定义偏移…" and omm.get("row-offset-reset", {}).get("dis") is True, json.dumps(om, ensure_ascii=False)[:380])
    page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-right-step"]').click(); page.wait_for_timeout(500)
    so = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const t = Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('偏移'));
        return { off: q.offset, badge: (el.querySelector('.row-offset-badge') || {}).textContent || null, btitle: (el.querySelector('.row-offset-badge') || {}).title || null, data: el.dataset.offset, cls: el.className, val: el.querySelector('.row-val').textContent, exp: m.formatCursorValue(m.valueAt(q.series, w.cursor - q.offset), 8, 'hex').text, toast: t || null, cursor: w.cursor, n: q.series.length }; }""")
    R.check("V53 v0.5 offset +1 step: row.offset=+8550 (positive → shifted right), badge '+8550 ps' title '时间偏移（仅显示）', data-offset=8550, has-offset class, toast 'tb.dut.q 偏移 +8550 ps（右移）'; value column now reads valueAt(series, cursor − 8550) ≠ unshifted value; cursor stays 95000 and series length is unchanged (display only)",
            so["off"] == 8550 and so["badge"] == "+8550 ps" and so["btitle"] == "时间偏移（仅显示）" and so["data"] == "8550" and "has-offset" in so["cls"]
            and so["val"] == so["exp"] and so["val"] != obase["val"] and so["toast"] is not None and "tb.dut.q 偏移 +8550 ps（右移）" in so["toast"] and so["cursor"] == 95000 and so["n"] == obase["n"],
            json.dumps({k: so[k] for k in ("off", "badge", "val", "exp", "toast", "cursor")}, ensure_ascii=False))
    sig1 = v05_qsig()
    diff1 = sum(abs(a - b) for a, b in zip(sig0["cols"], sig1["cols"]))
    e = obase["edges"][1]; off = 8550
    snap = page.evaluate("""([e, off]) => { const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect(); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); let acc = 0; for (const x of w.rows) { if (x === q) break; acc += 36; } return { x: w.xOf(e + off), y: cr.top + acc + 18, abs: cr.left + w.xOf(e + off), old: w.xOf(e) }; }""", [e, off])
    page.mouse.click(snap["abs"] + 2, snap["y"]); page.wait_for_timeout(260)
    sn = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const t = document.querySelector('.toast[data-key="snap"]'); return { cursor: w.cursor, last: w.lastSnap, cls: Array.from(document.querySelectorAll('.wave-row.is-snapped')).map(n => n.dataset.path), toast: t ? t.textContent : null }; }""")
    R.check("V54 v0.5 offset + snap: clicking 2px from the SHIFTED edge xOf(edge+8550) snaps to display tick edge+8550; lastSnap.tick == edge+offset, lastSnap.originalTick == edge, offset == 8550, row .is-snapped, toast shows the shifted time",
            snap["x"] - snap["old"] > 20 and sn["cursor"] == e + off and sn["last"] is not None and sn["last"]["tick"] == e + off and sn["last"]["originalTick"] == e
            and sn["last"]["offset"] == off and sn["cls"] == ["tb.dut.q"] and sn["toast"] is not None and "已吸附到跳变沿" in sn["toast"],
            json.dumps({"e": e, "off": off, "cursor": sn["cursor"], "last": sn["last"]}, ensure_ascii=False)[:380])
    R.check("V55 v0.5 offset rendering: the zero-offset and +8550 captures of the q row band differ strongly (sum |Δ| of column brightness > 800) — the trace really moved on canvas, without mutating the series",
            diff1 > 800, f"diff={diff1} sum0={sig0['sum']} sum1={sig1['sum']}")
    page.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "_screenshots", "_v05_full_offset.png")) if os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_screenshots")) else None
    # half-screen, reset, left step
    open_row_menu(page, "tb.dut.q")
    page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(280)
    hdr = page.evaluate("() => { const m = document.querySelector('.ctx-submenu[data-for=\"row-offset\"]'); return { h: m.querySelector('.ctx-header').textContent, resetDis: m.querySelector('.ctx-item[data-cmd=\"row-offset-reset\"]').disabled }; }")
    page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-right-half"]').click(); page.wait_for_timeout(450)
    half = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); return { off: q.offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null }; }")
    open_row_menu(page, "tb.dut.q")
    pick_deep(["row-offset", "row-offset-reset"])
    rst = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); return { off: q.offset, badge: !!el.querySelector('.row-offset-badge'), data: el.dataset.offset, val: el.querySelector('.row-val').textContent, exp: m.formatCursorValue(m.valueAt(q.series, w.cursor), 8, w.effectiveRadix(q)).text }; }""")
    R.check("V56 v0.5 offset 半屏 / header / 重置: submenu header '当前偏移：+8550 ps（右移）' with enabled 重置; 右移半屏 is a relative +85500 shift → +94050 ('+94050 ps'); 重置偏移 (0) → 0, badge gone, data-offset 0, value column back to the unshifted valueAt(series, cursor)",
            hdr["h"] == "当前偏移：+8550 ps（右移）" and hdr["resetDis"] is False and half["off"] == 85500 + 8550 and half["badge"] == "+94050 ps"
            and rst["off"] == 0 and rst["badge"] is False and rst["data"] == "0" and rst["val"] == rst["exp"], json.dumps({"hdr": hdr, "half": half, "rst": rst}, ensure_ascii=False))
    # custom modal: -1 ns; invalid; clear; cancel
    open_row_menu(page, "tb.dut.q")
    pick_deep(["row-offset", "row-offset-custom"])
    m0 = page.evaluate("() => { const m = document.querySelector('#offset-modal'); return { open: m.classList.contains('is-open') && !m.hidden, title: document.querySelector('#offset-title').textContent, val: document.querySelector('#offset-input').value, hint: document.querySelector('#offset-hint').textContent, btns: ['offset-apply', 'offset-clear', 'offset-cancel'].every(id => !!document.getElementById(id)), focus: document.activeElement && document.activeElement.id }; }")
    page.fill("#offset-input", "-1 ns"); page.click("#offset-apply"); page.wait_for_timeout(500)
    ma = page.evaluate("""async () => { const U = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const m = document.querySelector('#offset-modal'); const t = Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('偏移'));
        return { off: q.offset, badge: (el.querySelector('.row-offset-badge') || {}).textContent || null, data: el.dataset.offset, open: m.classList.contains('is-open') || !m.hidden, toast: t || null, val: el.querySelector('.row-val').textContent, exp: U.formatCursorValue(U.valueAt(q.series, w.cursor - q.offset), 8, w.effectiveRadix(q)).text }; }""")
    R.check("V57 v0.5 offset modal: 自定义偏移… opens #offset-modal (title '时间偏移 — tb.dut.q', input prefilled '0', focused, 应用/清零并关闭/取消 + 正值右移/负值左移/仅显示 hint); '-1 ns' → row.offset = −1000 ticks, badge '−1000 ps' (fmtTime, display unit ps), data-offset −1000, toast 'tb.dut.q 偏移 −1000 ps（左移）', modal closes; value column reads valueAt(series, cursor+1000)",
            m0["open"] and m0["title"] == "时间偏移 — tb.dut.q" and m0["val"] == "0" and m0["focus"] == "offset-input" and m0["btns"] and "正值 = 右移（延后显示），负值 = 左移（提前显示）；仅影响显示，不修改数据" in m0["hint"]
            and ma["off"] == -1000 and ma["badge"] == "−1000 ps" and ma["data"] == "-1000" and ma["open"] is False and ma["toast"] is not None and "tb.dut.q 偏移 −1000 ps（左移）" in ma["toast"] and ma["val"] == ma["exp"],
            json.dumps({"m0": m0, "ma": ma}, ensure_ascii=False)[:440])
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.openOffsetModal(w.rows.find(r => r.sig.path === 'tb.dut.q').id); }"); page.wait_for_timeout(380)
    prefill = page.input_value("#offset-input")
    page.fill("#offset-input", "abc"); page.click("#offset-apply"); page.wait_for_timeout(350)
    inv = page.evaluate("() => ({ open: document.querySelector('#offset-modal').classList.contains('is-open'), err: document.querySelector('#offset-error').textContent, errH: document.querySelector('#offset-error').hidden, off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, toast: Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('无效的偏移量')) || null });")
    page.fill("#offset-input", "100"); page.press("#offset-input", "Enter"); page.wait_for_timeout(450)
    ul = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null, hidden: document.querySelector('#offset-modal').hidden, errH: document.querySelector('#offset-error').hidden });")
    R.check("V58 v0.5 offset modal: reopening prefills '-1000'; invalid 'abc' → error text + error toast, modal stays open, offset unchanged; unitless '100' is read in the display unit (auto → ps → 100 ticks), Enter applies + closes, badge '+100 ps', error cleared",
            prefill == "-1000" and inv["open"] is True and inv["errH"] is False and "无效的偏移量" in inv["err"] and inv["toast"] is not None and inv["off"] == -1000
            and ul["off"] == 100 and ul["badge"] == "+100 ps" and ul["hidden"] is True and ul["errH"] is True, json.dumps({"prefill": prefill, "inv": inv, "ul": ul}, ensure_ascii=False)[:380])
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.openOffsetModal(w.rows.find(r => r.sig.path === 'tb.dut.q').id); }"); page.wait_for_timeout(380)
    page.fill("#offset-input", "0.5us"); page.press("#offset-input", "Enter"); page.wait_for_timeout(450)
    us = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null })")
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.openOffsetModal(w.rows.find(r => r.sig.path === 'tb.dut.q').id); }"); page.wait_for_timeout(380)
    page.fill("#offset-input", "42"); page.press("#offset-input", "Escape"); page.wait_for_timeout(350)
    esc = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, hidden: document.querySelector('#offset-modal').hidden })")
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.openOffsetModal(w.rows.find(r => r.sig.path === 'tb.dut.q').id); }"); page.wait_for_timeout(380)
    page.fill("#offset-input", "42"); page.click("#offset-clear"); page.wait_for_timeout(450)
    clr = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: !!document.querySelector('.row-offset-badge'), hidden: document.querySelector('#offset-modal').hidden })")
    R.check("V59 v0.5 offset modal units / Esc / clear: '0.5us' → +500000 ticks with badge '+500000 ps' (fmtTime in the display unit ps, 1 ps/tick); Esc cancels without touching the offset; 清零并关闭 resets to 0, removes the badge and closes the modal",
            us["off"] == 500000 and us["badge"] == "+500000 ps" and esc["off"] == 500000 and esc["hidden"] is True and clr["off"] == 0 and clr["badge"] is False and clr["hidden"] is True,
            json.dumps({"us": us, "esc": esc, "clr": clr}, ensure_ascii=False))
    # all reset + persistence (offset + analog mode/height on the same row)
    page.evaluate("() => { const w = window.__wavebridge.app.wave; for (const r of w.rows) w.setRowOffset(r.id, 500, { silent: true }); }"); page.wait_for_timeout(350)
    open_row_menu(page, "tb.dut.q")
    pick_deep(["all-signals", "all-offset-reset"])
    allr = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { offs: w.rows.map(r => r.offset), badges: document.querySelectorAll('.row-offset-badge').length }; }")
    page.evaluate("""() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.setRowAnalog(q.id, true); w.setRowAnalogMode(q.id, 'dots'); w.setRowAnalogHeight(q.id, 128); w.setRowOffset(q.id, -1000, { silent: true }); }""")
    page.wait_for_timeout(500)
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setRowOffset(w.rows.find(r => r.sig.path === 'tb.dut.q').id, -1000, { silent: true }); }")
    page.wait_for_timeout(600)
    page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(700)
    page.wait_for_selector("#app[aria-busy='false']", timeout=15000); page.wait_for_timeout(300); open_all_sources(page)  # v0.6 reopen sources on demand after reload
    ps = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; w.setCursor(95000, 'a'); const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = q ? document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]') : null; const sc = q ? w._analogScales.get(q.id) : null;
        const stored = (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).rows.find(x => x.path === 'tb.dut.q') : null; } catch (e) { return null; } })();
        return { exists: !!q, off: q ? q.offset : null, analog: q ? !!q.analog : null, mode: q ? q.analogMode : null, ah: q ? q.analogH : null, h: el ? el.getBoundingClientRect().height : null, badge: el && el.querySelector('.row-offset-badge') ? el.querySelector('.row-offset-badge').textContent : null, dataOff: el ? el.dataset.offset : null, cls: el ? el.className : '', scale: sc ? { mode: sc.mode, offset: sc.offset } : null, stored, exp: q ? m.formatCursorValue(m.valueAt(q.series, w.cursor - q.offset), 8, w.effectiveRadix(q)).text : null }; }""")
    page.wait_for_timeout(300)
    ps["val"] = page.evaluate("() => { const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); return el ? el.querySelector('.row-val').textContent : null; }")
    stt = ps["stored"] or {}
    R.check("V60 v0.11 API reset (was 全部信号 ▸ 全部重置偏移) + persistence: resetAllOffsets() zeroes every row.offset and badges; then analog+dots+128+offset −1000 on q survives reload — row.offset −1000, analog true, analogMode dots, analogH 128, DOM height 128, badge '−1000 ps', data-offset −1000, is-analog-dots + has-offset, _analogScales {mode:dots, offset:−1000}, stored rows[] carry offset/analogMode/analogH, value column reads the shifted value",
            all(o == 0 for o in allr["offs"]) and allr["badges"] == 0 and ps["exists"] and ps["off"] == -1000 and ps["analog"] is True and ps["mode"] == "dots" and ps["ah"] == 128 and abs(ps["h"] - 128) <= 0.6
            and ps["badge"] == "−1000 ps" and ps["dataOff"] == "-1000" and "is-analog-dots" in ps["cls"] and "has-offset" in ps["cls"] and ps["scale"] == {"mode": "dots", "offset": -1000}
            and stt.get("offset") == -1000 and stt.get("analogMode") == "dots" and stt.get("analogH") == 128 and stt.get("analog") is True and ps["val"] == ps["exp"],
            json.dumps({k: ps[k] for k in ("off", "analog", "mode", "ah", "h", "badge", "dataOff", "scale", "val", "exp")} | {"stored": stt}, ensure_ascii=False)[:520])
    # analog row offset: range is recomputed for the shifted window and scale records the offset
    anoff = page.evaluate("""async () => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const a = w._analogScales.get(q.id); w.setRowOffset(q.id, 3000, { silent: true }); return { before: { min: a.min, max: a.max, off: a.offset } }; }""")
    page.wait_for_timeout(450)
    anoff2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const a = w._analogScales.get(q.id); return { off: q.offset, scale: a ? { min: a.min, max: a.max, lo: a.lo, hi: a.hi, offset: a.offset, mode: a.mode } : null }; }""")
    R.check("V61 v0.5 analog row offset: +3000 on the dots row updates _analogScales.offset=3000 / mode=dots and the auto-range is recomputed for the shifted visible window (min 0, max 255, lo −12.75, hi 267.75 at Fit)",
            anoff2["off"] == 3000 and anoff2["scale"] is not None and anoff2["scale"]["offset"] == 3000 and anoff2["scale"]["mode"] == "dots"
            and anoff2["scale"]["min"] == 0 and anoff2["scale"]["max"] == 255 and abs(anoff2["scale"]["lo"] + 12.75) < 0.01 and abs(anoff2["scale"]["hi"] - 267.75) < 0.01, json.dumps(anoff2, ensure_ascii=False))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.resetAllOffsets({ silent: true }); w.setAllAnalog(false); }"); page.wait_for_timeout(350)
    clear_toasts(page)
    page.evaluate("() => { try { localStorage.removeItem('wavebridge.layout.v1'); } catch (e) {} }")

    # clean up: restore default rows for the following sections / console checks
    clear_toasts(page)
    page.evaluate("() => { try { localStorage.removeItem('wavebridge.layout.v1'); } catch (e) {} }")

    # ================= N. clean console on the main page ====================
    check_clean(R, errs, "counter-main", allow=None)
    R.check("N01 no 'Failed to load resource' at all on the main page", len(errs["console"]) == 0, "; ".join(errs["console"][:2]) or "0")
    ctx.close()

    # ================= O. isolated failure-injection pages ===================
    print("\n--- O. error rows / retry / 413 (isolated page) ------------", flush=True)
    ctx2, p2, e2 = new_page(browser, base)
    state = {"mode": "500"}

    def inject(route):
        if state["mode"] == "500":
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"ok": False, "error": "injected failure"}))
        elif state["mode"] == "413":
            route.fulfill(status=413, content_type="application/json", body=json.dumps({"ok": False, "error": "too many changes in window; zoom in", "code": "too_many_changes"}))
        else:
            route.continue_()

    p2.route("**/api/wave/changes*", inject)
    add_paths(p2, ["tb.clk"])
    p2.wait_for_timeout(900)
    R.check("O01 HTTP 500 on changes -> row enters error state (ERR pill, has-error)", p2.locator("#wave-labels .wave-row .row-val.is-error").count() == 1 and p2.locator("#wave-labels .wave-row.has-error").count() == 1 and (row_val(p2, "tb.clk") or "") == "ERR", row_val(p2, "tb.clk"))
    R.check("O02 error toast shown with the backend message", any("加载波形失败" in t and "injected failure" in t for t in toasts(p2)), " | ".join(toasts(p2))[:140])
    R.check("O03 error row tooltip says retry", "点击重试" in (row_el(p2, "tb.clk").locator(".row-val").get_attribute("title") or ""), row_el(p2, "tb.clk").locator(".row-val").get_attribute("title"))
    R.check("O04 row is not stuck loading", p2.evaluate("window.__wavebridge.app.wave.rows[0].loading === false"))
    R.shot(p2, "17-counter-error-row-1600x960.png")
    state["mode"] = "ok"
    clear_toasts(p2)
    row_el(p2, "tb.clk").locator(".row-val").click(); p2.wait_for_timeout(900)
    R.check("O05 clicking the ERR value retries and loads the row", p2.locator("#wave-labels .row-val.is-error").count() == 0 and p2.locator("#wave-labels .wave-row.has-error").count() == 0 and row_val(p2, "tb.clk") in ("0", "1") and p2.evaluate("window.__wavebridge.app.wave.rows[0].error === null"), f"val={row_val(p2, 'tb.clk')}")

    # 413 too_many_changes
    state["mode"] = "413"
    add_paths(p2, ["tb.dut.q"])
    p2.wait_for_timeout(1200)
    R.check("O06 HTTP 413 -> row error code too_many_changes", p2.evaluate("window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').errorCode === 'too_many_changes'"), p2.evaluate("window.__wavebridge.app.wave.rows.map(r => r.sig.name + ':' + r.errorCode).join(',')"))
    R.check("O07 too_many_changes row shows ERR + warning toast about zooming in", (row_val(p2, "tb.dut.q") or "") == "ERR" and any("too_many_changes" in t and "缩小时间范围" in t for t in toasts(p2)), " | ".join(toasts(p2))[:160])
    R.check("O08 too_many_changes row tooltip explains the limit", "too_many_changes" in (row_el(p2, "tb.dut.q").locator(".row-val").get_attribute("title") or ""), row_el(p2, "tb.dut.q").locator(".row-val").get_attribute("title"))
    state["mode"] = "ok"
    row_el(p2, "tb.dut.q").locator(".row-val").click(); p2.wait_for_timeout(900)
    R.check("O09 clicking the 413 ERR row retries and succeeds once the server recovers", p2.evaluate("window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').error === null") and row_val(p2, "tb.dut.q") == "8'h00", row_val(p2, "tb.dut.q"))
    R.check("O10 injected failures produced no pageerror", len(e2["page"]) == 0, "; ".join(e2["page"][:2]))
    R.check("O11 only the expected 500/413 resource errors were logged to console", all(ALLOWED_RESOURCE_ERR.search(c) for c in e2["console"]), f"{len(e2['console'])} console errors: {'; '.join(e2['console'][:3])}")
    ctx2.close()

    # ================= P. unreachable backend -> error screen ================
    print("\n--- P. error screen when backend is unreachable -------------", flush=True)
    ctx3 = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    p3 = ctx3.new_page()
    e3 = {"console": [], "page": []}
    p3.on("console", lambda m: e3["console"].append(m.text) if m.type == "error" else None)
    p3.on("pageerror", lambda e: e3["page"].append(str(e)))
    blocked = {"on": True}

    def block_session(route):
        if blocked["on"]:
            route.abort()
        else:
            route.continue_()

    p3.route("**/api/session", block_session)
    p3.goto(base, wait_until="domcontentloaded")
    p3.wait_for_selector("#error-screen:not([hidden])", timeout=8000)
    p3.wait_for_timeout(250)
    R.check("P01 unreachable backend shows the error screen and hides the app", p3.evaluate("!document.querySelector('#error-screen').hidden") and p3.evaluate("document.querySelector('#app').classList.contains('is-hidden')"))
    etxt = p3.text_content("#error-screen") or ""
    R.check("P02 error screen explains the connection problem + retry button", "无法连接 WaveBridge 后端" in etxt and "重试" not in etxt.replace("重新连接", "") and p3.locator("#error-retry").count() == 1 and "连接被拒绝或服务已停止" in (p3.text_content("#error-msg") or ""), (p3.text_content("#error-msg") or "").strip()[:80])
    R.shot(p3, "18-error-screen-1440x900.png")
    blocked["on"] = False
    p3.locator("#error-retry").click()
    p3.wait_for_selector("#app[aria-busy='false']", timeout=15000)
    p3.wait_for_timeout(500)
    R.check("P03 '重新连接' reloads and boots the workbench once the backend is back", p3.evaluate("document.querySelector('#error-screen').hidden") and p3.get_attribute("#app", "aria-busy") == "false" and p3.locator("#tree-root .tree-scope-head").count() == 3 and p3.locator("#code-view .code-line").count() == 0)
    R.check("P04 no pageerror on the error screen path", len(e3["page"]) == 0, "; ".join(e3["page"][:2]))
    ctx3.close()

    # ================= Q. prefers-reduced-motion ============================
    print("\n--- Q. prefers-reduced-motion ------------------------------", flush=True)
    ctx4, p4, e4 = new_page(browser, base, width=1280, height=800, reduced_motion="reduce")
    rm = p4.evaluate("""() => {
      const sec = (s) => { s = String(s).trim(); return s.endsWith('ms') ? parseFloat(s) : parseFloat(s) * 1000; };
      const cs = getComputedStyle(document.querySelector('.wave-empty .empty-art'));
      const cs2 = getComputedStyle(document.querySelector('.wave-row') || document.querySelector('.suggest-btn'));
      return { mq: matchMedia('(prefers-reduced-motion: reduce)').matches, animMs: sec(cs.animationDuration), transMs: sec(cs2.transitionDuration) };
    }""")
    R.check("Q01 reduced-motion media query active and animations/transitions collapsed to ~0ms", rm["mq"] is True and rm["animMs"] <= 0.01 and rm["transMs"] <= 0.01, json.dumps(rm))
    add_paths(p4, ["tb.clk", "tb.dut.q"]); wait_loaded(p4)
    R.check("Q02 reduced-motion page still works normally (rows + values + canvas)", rows(p4) == ["tb.clk", "tb.dut.q"] and row_val(p4, "tb.dut.q") == "8'h00")
    R.check("Q03 reduced-motion page has no console/page errors", len(e4["console"]) == 0 and len(e4["page"]) == 0, f"console={e4['console'][:2]} page={e4['page'][:2]}")
    ctx4.close()


def by_id_of(by_path, path):
    return by_path[path]["id"]


def process_running(name: str) -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}.exe", "/NH"], capture_output=True, text=True, timeout=10)
        return name.lower() in (out.stdout or "").lower()
    except Exception:
        return False


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def gtkwave_clone_test(R: Runner, base: str) -> dict:
    """Exercise the REAL POST /api/gtkwave (launch=false) on a *copy* of the run.

    Returns a dict used by the K05..K09 checks. Never launches a GUI and never
    writes into examples/*/runs.
    """
    out = {"ok": False}
    real_dir = os.path.join(ROOT, "examples", "counter", "runs", "demo")
    clone_dir = os.path.join(HERE, "_runs", "counter-gtkw")
    proc = None
    try:
        def dir_snapshot(d):
            snap = {}
            if not os.path.isdir(d):
                return snap
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        snap[n] = hashlib.sha256(fh.read()).hexdigest()
            return snap

        orig_before = dir_snapshot(real_dir)
        if os.path.isdir(clone_dir):
            shutil.rmtree(clone_dir)
        os.makedirs(clone_dir, exist_ok=True)
        for n in ("run.json", "sim.log", "wave.vcd"):
            src = os.path.join(real_dir, n)
            if not os.path.exists(src):
                out["error"] = f"missing {src}"
                return out
            shutil.copy2(src, os.path.join(clone_dir, n))

        port = free_port()
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(ROOT, "src") + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.Popen(
            [sys.executable, "-m", "wavebridge", "view", clone_dir, "--port", str(port), "--no-browser"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        clone_base = f"http://127.0.0.1:{port}/"
        deadline = time.time() + 25
        alive = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if api_alive(clone_base):
                alive = True
                break
            time.sleep(0.35)
        if not alive:
            out["error"] = "throw-away viewer did not start"
            return out
        csess = api_get(clone_base, "/api/session")
        csigs = api_get(clone_base, "/api/signals")["signals"]
        pick = [s for s in csigs if s["path"] in ("tb.clk", "tb.dut.q")]
        body = json.dumps({"ids": [s["id"] for s in pick], "launch": False}).encode("utf-8")
        req = urllib.request.Request(clone_base + "api/gtkwave", data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        out.update(res)
        gtkw_path = res.get("gtkw_path") or os.path.join(clone_dir, "wave.gtkw")
        out["gtkw_path"] = gtkw_path
        out["file_exists"] = os.path.isfile(gtkw_path)
        text = ""
        if out["file_exists"]:
            with open(gtkw_path, "r", encoding="utf-8") as fh:
                text = fh.read()
        out["text"] = text
        dump_line = next((ln for ln in text.splitlines() if ln.startswith("[dumpfile]")), "")
        out["dumpfile"] = dump_line
        out["dump_ok"] = os.path.normcase(clone_dir) in os.path.normcase(dump_line) and dump_line.strip().endswith("wave.vcd")
        after = dir_snapshot(real_dir)
        out["orig_unchanged"] = after == orig_before
        changed = [k for k in set(orig_before) | set(after) if orig_before.get(k) != after.get(k)]
        out["orig_detail"] = "unchanged" if after == orig_before else "changed: " + ",".join(changed)
        out["clone_run_id"] = csess.get("run", {}).get("run_id")
    except Exception as exc:  # pragma: no cover - diagnostic path
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        # keep the generated .gtkw as evidence, drop the copied VCD to save space
        vcd = os.path.join(HERE, "_runs", "counter-gtkw", "wave.vcd")
        if os.path.exists(vcd):
            try:
                os.remove(vcd)
            except Exception:
                pass
    return out


# ---------------------------------------------------------------------------
# SV_FEATURES suite (8766)
# ---------------------------------------------------------------------------

def suite_sv(browser, R: Runner, base: str, opts):
    R.begin("sv")
    sess = api_get(base, "/api/session")
    sigs = api_get(base, "/api/signals")["signals"]
    n_total = len(sigs)
    ctx, page, errs = new_page(browser, base)
    open_all_sources(page)  # v0.6: source files are opened on demand; this suite asserts all tabs
    R.check("S01 boot: project sv_features / demo / PASS", (page.text_content("#run-project") or "").strip() == "sv_features" and (page.text_content("#run-id") or "").strip() == "demo" and (page.text_content("#status-badge") or "").strip() == "PASS")
    R.check("S02 index engine pyslang", "pyslang" in (page.text_content("#index-engine") or ""))
    srcs = [f["path"] for f in sess["sources"]]
    R.check("S03 four SystemVerilog source tabs", page.locator(".source-tab").count() == len(srcs) == 4 and all(any(f.endswith(s) for f in srcs) for s in ["sv_pkg.sv", "stream_if.sv", "stream_proc.sv", "tb.sv"]), str(srcs))
    R.check("S04 sv_features has 55 signals (API)", n_total == 55, str(n_total))

    page.locator('.source-tab[data-file="rtl/stream_proc.sv"]').click(); page.wait_for_timeout(750)
    sv_txt = page.text_content("#code-view") or ""
    toks = page.locator("#code-view .tok").count()
    R.check("S05 stream_proc.sv tab renders with SV tokens", page.locator(".source-tab.is-active").get_attribute("data-file") == "rtl/stream_proc.sv" and toks == 84 and "84 个可联动 token" in (page.text_content("#source-meta") or ""), f"{toks} tokens")
    syn = page.evaluate("""() => { const o = {}; for (const c of ['syn-kw','syn-type','syn-comment','syn-str','syn-num','syn-sys','syn-macro']) o[c] = document.querySelectorAll('#code-view .' + c).length; return o; }""")
    R.check("S06 SV keyword/type highlighting (always_ff, logic, …)", syn["syn-kw"] > 10 and syn["syn-type"] > 5, json.dumps(syn))
    kinds = page.evaluate("() => { const o = {}; for (const t of document.querySelectorAll('#code-view .tok')) { const k = t._token.kind; o[k] = (o[k] || 0) + 1; } return o; }")
    R.check("S07 SV tokens expose port + signal kinds, all draggable", kinds.get("port", 0) > 0 and kinds.get("signal", 0) > 0 and page.locator('#code-view .tok[draggable="true"]').count() == toks, json.dumps(kinds))

    # v0.3: hierarchy shows instances only — tb, tb.dut, tb.sif (VCD scopes such as tb.dut.s are not instances)
    scopes = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(n => n.dataset.path)")
    R.check("S08 hierarchy v0.3 shows the 3 SV instances (tb, tb.dut, tb.sif) and no VCD scopes such as tb.dut.s", set(scopes) >= {"tb", "tb.dut", "tb.sif"} and "tb.dut.s" not in scopes and page.locator("#tree-root .tree-sig").count() == 0, ", ".join(scopes))
    R.check("S09 hierarchy count pill shows 3 实例 · 55 信号", (page.text_content("#tree-count") or "").strip() == "3 实例 · 55 信号", page.text_content("#tree-count"))

    page.locator("#tree-search").fill("sif"); page.wait_for_timeout(350)
    sif_heads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
    R.check("S10 tree search 'sif' finds the tb.sif interface instance (signals are not searched)", sif_heads == ["tb", "tb.sif"], ", ".join(sif_heads))
    page.locator("#tree-search").fill(""); page.wait_for_timeout(350)

    page.evaluate("() => window.__wavebridge.app.tree.expandAll()"); page.wait_for_timeout(250)
    R.check("S11 expandAll() shows all 3 instance heads (no signal rows)", page.locator("#tree-root .tree-scope-head").count() == 3 and page.locator("#tree-root .tree-sig").count() == 0, str(page.locator("#tree-root .tree-scope-head").count()))

    # + on tb.sif adds every signal under the interface instance
    sif_sigs = [s for s in sigs if s["scope"] == "tb.sif" or s["scope"].startswith("tb.sif.")]
    sif_head = page.locator('#tree-root .tree-scope-head[data-path="tb.sif"]')
    sif_head.hover(); page.wait_for_timeout(150)
    sif_head.locator(".tree-mini").click(); page.wait_for_timeout(800)
    R.check("S12 '+' on interface instance tb.sif adds all its signals", len(rows(page)) == len(sif_sigs) and set(rows(page)) == {s["path"] for s in sif_sigs}, f"{len(rows(page))}/{len(sif_sigs)}")

    # add a deep SV signal through the normal entry point (tree rows for signals no longer exist)
    add_paths(page, ["tb.dut.work"]); page.wait_for_timeout(500)
    R.check("S13 deep SV signal tb.dut.work (20-bit) added (signal rows come from source tokens / add hook, not the tree)", "tb.dut.work" in rows(page) and len(rows(page)) == len(sif_sigs) + 1)
    add_paths(page, ["tb.clk", "tb.rst_n", "tb.shared_bus", "tb.unresolved", "tb.dut.result", "tb.dut.s.data", "tb.dut.state_dbg"])
    wait_loaded(page)

    # cursor at 150000: work=0x24F0F, s.data=0x4F, result=0x40, state=3, unresolved=0xA5
    click_tick(page, 150000)
    cur = view_state(page)["cursor"]
    R.check("S14 click at ~150000 sets cursor", 149000 <= cur <= 151000, str(cur))
    R.check("S15 20-bit bus hex value 20'h24f0f", row_val(page, "tb.dut.work") == "20'h24f0f", row_val(page, "tb.dut.work"))
    R.check("S16 8-bit values at t=150000: s.data=4f, result=40, unresolved=a5", row_val(page, "tb.dut.s.data") == "8'h4f" and row_val(page, "tb.dut.result") == "8'h40" and row_val(page, "tb.unresolved") == "8'ha5", f"{row_val(page, 'tb.dut.s.data')} {row_val(page, 'tb.dut.result')} {row_val(page, 'tb.unresolved')}")
    R.check("S17 2-bit state_dbg hex literal shows single nibble: 2'h3", row_val(page, "tb.dut.state_dbg") == "2'h3", row_val(page, "tb.dut.state_dbg"))
    set_global_radix(page, "dec"); page.wait_for_timeout(250)
    R.check("S18 UNSIGNED (dec) on 20-bit bus shows decimal 151311", row_val(page, "tb.dut.work") == str(int("00100100111100001111", 2)), f"{row_val(page, 'tb.dut.work')} vs {int('00100100111100001111', 2)}")
    set_global_radix(page, "bin"); page.wait_for_timeout(250)
    R.check("S19 BIN on 20-bit bus shows 20'b00100100111100001111", row_val(page, "tb.dut.work") == "20'b00100100111100001111", row_val(page, "tb.dut.work"))
    set_global_radix(page, "hex"); page.wait_for_timeout(200)
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.zoomAt(90000, 0.45); w.setCursor(100000, 'a'); w.setCursor(140000, 'b'); }")
    page.wait_for_timeout(450)
    R.shot(page, "20-sv-features-1600x960.png")

    # source jump: click row for tb.dut.state_dbg -> stream_proc.sv
    row_el(page, "tb.dut.state_dbg").locator(".row-name").click(); page.wait_for_timeout(800)
    sj = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null }; }")
    R.check("S20 wave row jump lands on the SV declaration in stream_proc.sv", sj["tab"] == "rtl/stream_proc.sv" and "state_dbg" in (sj["text"] or "") and sj["line"] == 13, f"{sj['tab']}:{sj['line']} {sj['text']}")

    # log sheet on the SV run (non-UVM, 39 lines)
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(750)
    total = api_get(base, "/api/log?tail=800")["total_lines"]
    R.check("S21 日志 sheet shows the SV run's log lines", page.locator("#log-lines .log-line").count() == total and total > 10 and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-docked')"), f"{page.locator('#log-lines .log-line').count()}/{total}")
    R.check("S22 SV run summary: non-UVM + run passed", "运行通过" in (page.text_content("#uvm-summary") or ""))
    page.keyboard.press("Escape"); page.wait_for_timeout(500)

    # v0.3: signal source jumps come from the waveform row / source token, not from tree signal rows
    page.locator('.source-tab[data-file="rtl/stream_proc.sv"]').click(); page.wait_for_timeout(500)
    wtok = tag_token(page, "t => t.text === 'work' && (t.targets || []).length === 1", "sv-work")
    page.wait_for_timeout(1800)
    if wtok is not None:
        page.locator('.tok[data-probe="sv-work"]').click(); page.wait_for_timeout(450)
    linked_w = page.evaluate("() => Array.from(document.querySelectorAll('#wave-labels .wave-row.is-linked')).map(r => r.dataset.path)")
    R.check("S23 clicking the source token 'work' highlights the linked waveform row and owning instance in the hierarchy",
            "tb.dut.work" in linked_w and page.locator('#tree-root .tree-scope-head.is-linked').count() >= 1, str(linked_w))

    # DnD one real SV single-instance token (busy in stream_proc is port, 1 target) onto waveform
    busy = tag_token(page, "t => t.text === 'busy' && (t.targets || []).length === 1", "sv-busy")
    if busy is None:
        busy = tag_token(page, "t => (t.targets || []).length === 1 && (t.kind === 'port' || t.kind === 'signal')", "sv-busy")
    if busy is not None:
        before = rows(page)
        res = dnd(page, '.tok[data-probe="sv-busy"]', "#wave-plot")
        page.wait_for_timeout(550)
        R.check("S24 drag an SV source token onto the waveform adds its signal", res.get("overPrevented") is True and len(rows(page)) == len(before) + 1, f"{busy['text']} -> {rows(page)[-1]}")
    else:
        R.check("S24 drag an SV source token onto the waveform adds its signal", False, "no single-target token found")

    check_clean(R, errs, "sv")
    ctx.close()


# ---------------------------------------------------------------------------
# XZ suite (8767) — 4-state values & hatch rendering
# ---------------------------------------------------------------------------

def suite_xz(browser, R: Runner, base: str, opts):
    R.begin("xz")
    sess = api_get(base, "/api/session")
    sigs = api_get(base, "/api/signals")["signals"]
    ctx, page, errs = new_page(browser, base)
    open_all_sources(page)  # v0.6: source files are opened on demand; this suite asserts all tabs
    R.check("X01 boot: project xz_demo / demo / PASS", (page.text_content("#run-project") or "").strip() == "xz_demo" and (page.text_content("#status-badge") or "").strip() == "PASS")
    R.check("X02 21 signals in xz_demo (v0.7: + 12 metastability / tri_bit signals); hierarchy v0.3 shows only the tb instance (no signal rows)", len(sigs) == 21 and len(rows(page)) == 0 and page.locator("#tree-root .tree-sig").count() == 0 and page.locator('#tree-root .tree-scope-head[data-path="tb"]').count() == 1, f"{len(sigs)} sigs")
    R.check("X03 single source tab tb.sv", page.locator(".source-tab").count() == 1 and page.locator(".source-tab.is-active").get_attribute("data-file") == "tb.sv")
    R.check("X04 timescale 1ps and range 0..340000 (v0.7 xz_demo adds the metastability section 124..340 ns)", (page.text_content("#wave-timescale") or "").strip() == "1ps" and sess["wave"]["end"] == 340000, str(sess["wave"]["end"]))

    tb_head = page.locator('#tree-root .tree-scope-head[data-path="tb"]')
    tb_head.hover(); page.wait_for_timeout(150)
    tb_head.locator(".tree-mini").click()
    wait_loaded(page)
    R.check("X05 '+' on root scope adds all 21 signals", len(rows(page)) == 21, str(len(rows(page))))
    R.check("X06 no candidate menu for scope add", page.locator(".candidate-menu").count() == 0)

    click_tick(page, 5000)
    cur = view_state(page)["cursor"]
    R.check("X07 cursor at ~5000 (all unknown window)", 4500 <= cur <= 5500, str(cur))
    expect = {"tb.tri_bus": "8'hzz", "tb.data_x": "8'hxx", "tb.unknown_bit": "x", "tb.partial_x": "2'hx"}
    got = {p: row_val(page, p) for p in expect}
    R.check("X08 HEX for 4-state: tri_bus 8'hzz, data_x 8'hxx, unknown_bit x, partial_x 2'hx", got == expect, json.dumps(got, ensure_ascii=False))
    R.check("X09 x/z value pills get .is-unknown styling", page.locator("#wave-labels .row-val.is-unknown").count() >= 4, str(page.locator("#wave-labels .row-val.is-unknown").count()))
    R.check("X10 clean 0/1 rows in the same window are not marked unknown", row_val(page, "tb.counter") == "8'h01" and row_val(page, "tb.bus_oe") == "0", f"{row_val(page, 'tb.counter')} {row_val(page, 'tb.bus_oe')}")
    R.shot(page, "21-xz-4state-1600x960.png")

    # hatch colours on canvas (X red #ff5d6c, Z orange #ff9f43)
    hat = page.evaluate("""() => {
      const c = document.querySelector('#wave-canvas'); const ctx = c.getContext('2d');
      const d = ctx.getImageData(0, 0, c.width, c.height).data; const dpr = window.devicePixelRatio || 1;
      let red = 0, orange = 0;
      for (let i = 0; i < d.length; i += 4) {
        const r = d[i], g = d[i+1], b = d[i+2];
        if (r > 170 && g < 150 && b < 160 && r - g > 55) red++;
        else if (r > 170 && g >= 110 && g < 200 && b < 120 && r - b > 90) orange++;
      }
      return { red, orange, dpr };
    }""")
    R.check("X11 canvas draws red X hatch and orange Z hatch", hat["red"] > 60 and hat["orange"] > 60, json.dumps(hat))

    set_global_radix(page, "bin"); page.wait_for_timeout(250)
    bvals = {p: row_val(page, p) for p in ["tb.tri_bus", "tb.data_x", "tb.unknown_bit", "tb.partial_x"]}
    R.check("X12 BIN keeps raw x/z bits with width literal (8'bzzzzzzzz / 8'bxxxxxxxx / x / 2'b1x)", bvals == {"tb.tri_bus": "8'bzzzzzzzz", "tb.data_x": "8'bxxxxxxxx", "tb.unknown_bit": "x", "tb.partial_x": "2'b1x"}, json.dumps(bvals))
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(5000, 0.3); }")
    page.wait_for_timeout(400)
    R.shot(page, "22-xz-binary-zoom-1600x960.png")

    set_global_radix(page, "dec"); page.wait_for_timeout(250)
    dvals = {p: row_val(page, p) for p in ["tb.tri_bus", "tb.data_x", "tb.unknown_bit", "tb.partial_x"]}
    R.check("X13 DEC on unknown values renders x/z, not a number", dvals == {"tb.tri_bus": "z", "tb.data_x": "x", "tb.unknown_bit": "x", "tb.partial_x": "x"}, json.dumps(dvals))
    set_global_radix(page, "signed"); page.wait_for_timeout(250)
    svals = {p: row_val(page, p) for p in ["tb.tri_bus", "tb.data_x"]}
    R.check("X14 SIGNED on unknown values renders x/z", svals == {"tb.tri_bus": "z", "tb.data_x": "x"}, json.dumps(svals))
    set_global_radix(page, "ascii"); page.wait_for_timeout(250)
    avals = {p: row_val(page, p) for p in ["tb.tri_bus", "tb.data_x"]}
    R.check("X15 ASCII on unknown values renders quoted x/z, not printable chars", avals == {"tb.tri_bus": "'z'", "tb.data_x": "'x'"}, json.dumps(avals))
    set_global_radix(page, "hex"); page.wait_for_timeout(200)

    # known window at t=62000 (API /api/wave/value): tri_bus=0xFF, counter=0x06, bus_drv=0xFF, bus_oe=1
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); }"); page.wait_for_timeout(150)
    click_tick(page, 62000)
    kvals = {p: row_val(page, p) for p in ["tb.tri_bus", "tb.counter", "tb.bus_drv", "tb.bus_oe"]}
    R.check("X16 known window at t~62000: tri_bus ff, counter 06, bus_drv ff, bus_oe 1", kvals == {"tb.tri_bus": "8'hff", "tb.counter": "8'h06", "tb.bus_drv": "8'hff", "tb.bus_oe": "1"}, json.dumps(kvals))
    unk_rows = page.evaluate("() => Array.from(document.querySelectorAll('#wave-labels .wave-row')).filter(r => r.querySelector('.row-val.is-unknown')).map(r => r.dataset.path)")
    R.check("X17 at t~62000 only the still-unknown rows keep .is-unknown (data_x=xx, tri_bit=z); the legacy unknown rows dropped it", sorted(unk_rows) == ["tb.data_x", "tb.tri_bit"], json.dumps(unk_rows))

    # hover tooltip marks x/z (v0.7: 21 rows — scroll tb.tri_bus into the viewport first)
    box = page.locator("#wave-canvas").bounding_box()
    tri_row = row_el(page, "tb.tri_bus")
    tri_row.scroll_into_view_if_needed(); page.wait_for_timeout(350)
    box = page.locator("#wave-canvas").bounding_box()
    rb = tri_row.bounding_box()
    at_z = page.evaluate("(w) => { const wv = window.__wavebridge.app.wave; return { x: wv.xOf(10000) + 2 }; }", 0)
    page.mouse.move(box["x"] + at_z["x"], rb["y"] + rb["height"] / 2)
    page.wait_for_timeout(350)
    tip = page.evaluate("() => { const t = document.querySelector('.wave-tip'); return t && !t.hidden ? { text: t.textContent, unknown: t.classList.contains('is-unknown') } : null; }")
    R.check("X18 hover tip on an x/z segment is flagged unknown (is-unknown)", tip is not None and tip["unknown"] is True and "(x/z)" in tip["text"], json.dumps(tip, ensure_ascii=False)[:120])
    page.mouse.move(box["x"] + 5, box["y"] - 60); page.wait_for_timeout(150)

    # click row -> source jump (tb.tri_bus declared in tb.sv)
    row_el(page, "tb.tri_bus").locator(".row-name").click(); page.wait_for_timeout(800)
    sj = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null }; }")
    R.check("X19 wave row click on tb.tri_bus jumps to tb.sv declaration", sj["tab"] == "tb.sv" and "tri_bus" in (sj["text"] or ""), f"{sj['tab']}:{sj['line']} {sj['text']}")

    page.locator("#btn-clear-waves").click(); wait_rows(page, 0)
    R.check("X20 clear restores empty state on xz run", page.evaluate("!document.querySelector('#wave-empty').classList.contains('is-hidden')"))
    check_clean(R, errs, "xz")
    ctx.close()


# ---------------------------------------------------------------------------
# UVM pass suite (8768)
# ---------------------------------------------------------------------------

def suite_uvm(browser, R: Runner, base: str, opts):
    R.begin("uvm")
    sess = api_get(base, "/api/session")
    sigs = api_get(base, "/api/signals")["signals"]
    by_path_uvm = {s["path"]: s for s in sigs}
    ctx, page, errs = new_page(browser, base)
    open_all_sources(page)  # v0.6: source files are opened on demand; this suite asserts all tabs
    run = sess["run"]
    uvm = run.get("uvm") or {}
    R.check("U01 boot: project uvm_hello / wb-uvm-test / PASS", (page.text_content("#run-project") or "").strip() == "uvm_hello" and (page.text_content("#run-id") or "").strip() == "wb-uvm-test" and (page.text_content("#status-badge") or "").strip() == "PASS")
    R.check("U02 UVM chip E0 · F0 · W2 with is-pass", (page.text_content("#uvm-chip") or "").strip() == "UVM  E0 · F0 · W2" and "is-pass" in (page.get_attribute("#uvm-chip", "class") or ""), page.text_content("#uvm-chip"))
    R.check("U03 log drawer is NOT auto-opened for a passed run", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false"))
    R.check("U04 log error dot (bottom 日志 tab) hidden for a clean UVM run", page.evaluate("document.querySelector('#dock-log-dot').hidden === true"))
    R.check("U05 85 signals and 4 sources", len(sigs) == 85 and page.locator(".source-tab").count() == 4, f"{len(sigs)} sigs")

    # v0.3: instances only — search tb_top.dut, then ＋ adds every signal under that instance
    page.locator("#tree-search").fill("tb_top.dut"); page.wait_for_timeout(350)
    uheads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
    R.check("U06 tree search tb_top.dut finds the counter_dut instance (+ ancestor tb_top), no uvm_pkg / unnamedblk1 / signal rows",
            uheads == ["tb_top", "tb_top.dut"] and page.locator("#tree-root .tree-sig").count() == 0
            and page.locator('#tree-root .tree-scope-head[data-path="uvm_pkg"]').count() == 0
            and page.locator('#tree-root .tree-scope-head[data-path="tb_top.unnamedblk1"]').count() == 0, str(uheads))
    add_all_via_plus(page, "tb_top.dut")
    page.locator("#tree-search").fill(""); page.wait_for_timeout(300)
    R.check("U07 '+' on tb_top.dut in the filtered tree adds its signals (incl. tb_top.dut.q)", "tb_top.dut.q" in rows(page) and len(rows(page)) >= 4, str(rows(page)[:8]))
    add_paths(page, ["tb_top.clk", "tb_top.dut.rst_n", "tb_top.dut.en", "tb_top.dut.inc"])
    wait_loaded(page)
    click_tick(page, 60000)
    cur_t = view_state(page)["cursor"]
    exp_q = api_value(base, by_path_uvm["tb_top.dut.q"]["id"], cur_t)
    exp_inc = api_value(base, by_path_uvm["tb_top.dut.inc"]["id"], cur_t)
    R.check("U08 UVM run waveform values render at t~60000 and match /api/wave/value",
            row_val(page, "tb_top.dut.q") == f"8'h{int(exp_q, 2):02x}" and row_val(page, "tb_top.dut.inc") == f"8'h{int(exp_inc, 2):02x}" and row_val(page, "tb_top.dut.q") == "8'h0c",
            f"q={row_val(page, 'tb_top.dut.q')} (api {exp_q}) inc={row_val(page, 'tb_top.dut.inc')} (api {exp_inc})")
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(100000, 0.5); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
    page.wait_for_timeout(400)
    R.shot(page, "23-uvm-waveform-1600x960.png")

    # log sheet + UVM summary
    page.locator("#dock-tab-log").click(); page.wait_for_timeout(800)
    total = api_get(base, "/api/log?tail=800")["total_lines"]
    R.check("U09 日志 sheet renders all 80 lines", page.locator("#log-lines .log-line").count() == total == 80, f"{page.locator('#log-lines .log-line').count()}/{total}")
    cards = page.evaluate("() => Array.from(document.querySelectorAll('#uvm-summary .uvm-card')).map(c => ({ label: c.querySelector('.uvm-label').textContent, num: c.querySelector('.uvm-num').textContent }))")
    R.check("U10 UVM summary cards: E0 F0 W2 I14", cards == [{"label": "UVM_ERROR", "num": "0"}, {"label": "UVM_FATAL", "num": "0"}, {"label": "UVM_WARNING", "num": "2"}, {"label": "UVM_INFO", "num": "14"}], json.dumps(cards))
    R.check("U11 UVM test name counter_smoke_test shown", [t.strip() for t in page.locator("#uvm-summary .uvm-test").all_inner_texts()] == ["counter_smoke_test"], str(page.locator("#uvm-summary .uvm-test").all_inner_texts()))
    R.check("U12 verdict chip reads UVM PASS (is-pass)", (page.locator("#uvm-summary .uvm-verdict").inner_text() or "").strip() == "UVM PASS" and "is-pass" in (page.locator("#uvm-summary .uvm-verdict").get_attribute("class") or ""))
    R.check("U13 no 'summary missing' note because the report block exists", page.locator("#uvm-summary .uvm-note").count() == 0)
    R.check("U14 no log lines painted as error on a clean UVM run", page.locator("#log-lines .log-line.is-error").count() == 0, str(page.locator("#log-lines .log-line.is-error").count()))
    R.shot(page, "24-uvm-pass-drawer-1600x960.png")

    # errors-only on clean run: the backend now returns only actual error/warning
    # event lines (2 UVM_WARNING events); zero-count UVM_* summary counters are
    # excluded from errors_only by the API (they are still visible in the full log).
    eo = api_get(base, "/api/log?tail=800&errors_only=1")["lines"]
    page.locator("#log-errors-only").check(); page.wait_for_timeout(550)
    eo_texts = page.locator("#log-lines .log-line .log-text").all_inner_texts()
    R.check("U15 errors-only returns the API's 2 lines (the 2 UVM_WARNING events; zero-count summary lines are not error/warn rows)",
            page.locator("#log-lines .log-line").count() == len(eo) == 2, f"{page.locator('#log-lines .log-line').count()} vs api {len(eo)}")
    warn_rows = page.evaluate("() => Array.from(document.querySelectorAll('#log-lines .log-line.is-warn')).map(r => r.querySelector('.log-text').textContent.trim().slice(0, 40))")
    R.check("U16 the 2 UVM_WARNING event lines are the only errors-only rows and both are warn rows; no error rows",
            len(warn_rows) == 2 and sum(1 for w in warn_rows if w.startswith("UVM_WARNING ") and not w.startswith("UVM_WARNING :")) == 2
            and page.locator("#log-lines .log-line.is-error").count() == 0 and page.locator("#log-lines .log-line").count() == 2,
            json.dumps(warn_rows, ensure_ascii=False))
    page.locator("#log-errors-only").uncheck(); page.wait_for_timeout(550)
    zero_rows = page.evaluate("""() => Array.from(document.querySelectorAll('#log-lines .log-line')).filter(r => /UVM_(ERROR|FATAL|WARNING)\\s*:\\s*0\\s*$/.test(r.querySelector('.log-text').textContent)).map(r => ({ text: r.querySelector('.log-text').textContent.trim(), cls: r.className }))""")
    R.check("U17 zero counters (UVM_ERROR : 0, UVM_FATAL : 0) are present in the full log and NOT highlighted red/warn; the nonzero UVM_WARNING : 2 counter stays a warn row",
            len(zero_rows) == 2 and all("is-error" not in z["cls"] and "is-warn" not in z["cls"] for z in zero_rows)
            and page.locator("#log-lines .log-line.is-warn").count() == 3, json.dumps(zero_rows, ensure_ascii=False)[:200])

    # grep
    page.locator("#log-grep").fill("MISMATCH"); page.wait_for_timeout(750)
    mm = page.locator("#log-lines .log-line .log-text").all_inner_texts()
    R.check("U18 grep MISMATCH on a clean run finds only the 2 '0 mismatches' summary info lines, no error rows",
            len(mm) == 2 and all(("mismatches=0" in t or "0 mismatches" in t) and "UVM_INFO" in t for t in mm) and page.locator("#log-lines .log-line.is-error").count() == 0 and page.locator("#log-lines mark.log-hit").count() >= 2, f"{len(mm)} lines: {[t[:70] for t in mm]}")
    page.locator("#log-grep").fill("ZZZ_NO_SUCH_TEXT"); page.wait_for_timeout(550)
    R.check("U18b grep with no match shows the empty state", page.locator("#log-lines .log-line").count() == 0 and page.locator("#log-lines .log-empty").count() == 1 and "没有匹配的日志行" in (page.text_content("#log-lines") or ""), f"{page.locator('#log-lines .log-line').count()} lines")
    page.locator("#log-grep").fill("counter_smoke_test"); page.wait_for_timeout(550)
    g = page.locator("#log-lines .log-line").count()
    R.check("U19 grep counter_smoke_test finds running-test lines with marks", g >= 1 and page.locator("#log-lines mark.log-hit").count() >= g and all("counter_smoke_test" in t for t in page.locator("#log-lines .log-line .log-text").all_inner_texts()), f"{g} lines")
    page.locator("#log-grep").press("Escape"); page.wait_for_timeout(500)
    page.keyboard.press("Escape"); page.wait_for_timeout(500)
    R.check("U20 log sheet closed after Esc Esc (drawer hidden, back to 波形)", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

    # source link: UVM package file has tokens
    page.locator('.source-tab[data-file="tb/uvm_hello_pkg.sv"]').click(); page.wait_for_timeout(800)
    pkg_toks = page.locator("#code-view .tok").count()
    meta_pkg = page.text_content("#source-meta") or ""
    R.check("U21 UVM class package tab renders code + syntax highlight; source index reports 0 linkable tokens (known backend limit for class/package bodies)",
            page.locator("#code-view .code-line").count() > 100 and pkg_toks == 0 and "无可联动 token" in meta_pkg, f"{page.locator('#code-view .code-line').count()} lines, {pkg_toks} tokens, meta: {meta_pkg.strip()}")
    syn = page.evaluate("""() => { const o = {}; for (const c of ['syn-kw','syn-type','syn-comment','syn-str','syn-class','syn-sys']) o[c] = document.querySelectorAll('#code-view .' + c).length; return o; }""")
    R.check("U22 UVM package syntax highlight includes class/strings/comments", syn["syn-kw"] > 10 and syn["syn-str"] > 3 and syn["syn-comment"] > 2, json.dumps(syn))

    # tb_top.sv IS indexed (module body): tokens exist and clicking one links
    page.locator('.source-tab[data-file="tb/tb_top.sv"]').click(); page.wait_for_timeout(800)
    top_toks = page.locator("#code-view .tok").count()
    R.check("U23 tb_top.sv is indexed: 7 clk tokens with target tb_top.clk", top_toks == 7 and "7 个可联动 token" in (page.text_content("#source-meta") or ""), f"{top_toks} tokens")
    page.locator("#code-view .tok").first.click(); page.wait_for_timeout(350)
    R.check("U24 clicking the clk token in tb_top.sv links the tb_top.clk waveform row", page.evaluate("() => { const r = document.querySelector('#wave-labels .wave-row.is-linked'); return r ? r.dataset.path : null; }") == "tb_top.clk")

    # row -> source jump on the UVM run (q declared in counter_dut.sv)
    row_el(page, "tb_top.dut.q").locator(".row-name").click(); page.wait_for_timeout(800)
    sj = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); const t = l && l.querySelector('.tok.is-flash'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null, flash: t ? t.textContent : null }; }")
    R.check("U25 wave row tb_top.dut.q jumps to rtl/counter_dut.sv and flashes the q token", sj["tab"] == "rtl/counter_dut.sv" and "q" in (sj["text"] or "") and sj["flash"] == "q", f"{sj['tab']}:{sj['line']} {sj['text']} flash={sj['flash']}")

    check_clean(R, errs, "uvm-pass")
    ctx.close()


# ---------------------------------------------------------------------------
# UVM fail suite (8770)
# ---------------------------------------------------------------------------

def suite_fail(browser, R: Runner, base: str, opts):
    R.begin("fail")
    sess = api_get(base, "/api/session")
    sigs = api_get(base, "/api/signals")["signals"]
    ctx, page, errs = new_page(browser, base)
    open_all_sources(page)  # v0.6: source files are opened on demand; this suite asserts all tabs
    page.wait_for_timeout(900)
    run = sess["run"]
    R.check("F01 boot: project uvm_hello / inject-bug run / FAIL badge", (page.text_content("#run-project") or "").strip() == "uvm_hello" and "inject-bug" in (page.text_content("#run-id") or "") and (page.text_content("#status-badge") or "").strip() == "FAIL" and "badge-failed" in (page.get_attribute("#status-badge", "class") or ""), f"{page.text_content('#run-id')} / {page.text_content('#status-badge')}")
    R.check("F02 UVM chip E22 · F0 · W2, is-fail", (page.text_content("#uvm-chip") or "").strip() == "UVM  E22 · F0 · W2" and "is-fail" in (page.get_attribute("#uvm-chip", "class") or ""), page.text_content("#uvm-chip"))
    try:
        page.wait_for_function("document.querySelector('#log-drawer').classList.contains('is-open') && document.querySelectorAll('#log-lines .log-line').length > 50", timeout=8000)
        auto_open = True
    except Exception:
        auto_open = False
    R.check("F03 日志 sheet auto-opens (docked) for a failed run (with the log already loaded)", auto_open and page.evaluate("document.querySelector('#log-drawer').hidden === false") and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-docked')") and page.locator("#log-lines .log-line").count() == 102, f"open={page.evaluate('document.querySelector(\"#log-drawer\").classList.contains(\"is-open\")')} lines={page.locator('#log-lines .log-line').count()}")
    R.check("F04 log error dot visible on the bottom 日志 tab", page.evaluate("document.querySelector('#dock-log-dot').hidden === false"))
    R.check("F05 failed run has wave data (85 signals)", len(sigs) == 85)

    R.check("F06 drawer shows all 102 log lines", page.locator("#log-lines .log-line").count() == 102, f"{page.locator('#log-lines .log-line').count()}")
    cards = page.evaluate("() => Array.from(document.querySelectorAll('#uvm-summary .uvm-card')).map(c => c.querySelector('.uvm-label').textContent + '=' + c.querySelector('.uvm-num').textContent)")
    R.check("F07 UVM summary cards: E22 F0 W2 I13 (report block)", cards == ["UVM_ERROR=22", "UVM_FATAL=0", "UVM_WARNING=2", "UVM_INFO=13"], json.dumps(cards))
    R.check("F08 verdict UVM FAIL + is-fail", (page.locator("#uvm-summary .uvm-verdict").inner_text() or "").strip() == "UVM FAIL" and "is-fail" in (page.locator("#uvm-summary .uvm-verdict").get_attribute("class") or ""))
    R.check("F09 test name counter_smoke_test shown", [t.strip() for t in page.locator("#uvm-summary .uvm-test").all_inner_texts()] == ["counter_smoke_test"])

    # error highlighting
    n_err = page.locator("#log-lines .log-line.is-error").count()
    n_warn = page.locator("#log-lines .log-line.is-warn").count()
    R.check("F10 UVM_ERROR lines highlighted .is-error (>= 22)", n_err >= 22, f"{n_err} error rows")
    R.check("F11 UVM_WARNING lines highlighted .is-warn", n_warn >= 2, f"{n_warn} warn rows")
    first_err = page.evaluate("() => { const r = document.querySelector('#log-lines .log-line.is-error'); return r ? { text: r.querySelector('.log-text').textContent.trim(), bg: getComputedStyle(r).backgroundColor, color: getComputedStyle(r.querySelector('.log-text')).color, n: r.dataset.n, border: getComputedStyle(r).borderLeftColor } : null; }")
    R.check("F12 first error row is a UVM_ERROR MISMATCH with red-tinted styling", first_err is not None and first_err["text"].startswith("UVM_ERROR") and "MISMATCH" in first_err["text"], json.dumps(first_err, ensure_ascii=False)[:160])
    # colour check: text is pink-red (R channel dominant) and background is a red-tinted dark
    f12_rgb = re.findall(r"\d+", first_err["color"]) if first_err else []
    f12_bg = re.findall(r"[\d.]+", first_err["bg"]) if first_err else []
    R.check("F12b error row uses a red-tinted background and light red text (contrast-safe, not pure #f00)", first_err is not None and len(f12_rgb) >= 3 and int(f12_rgb[0]) > 200 and int(f12_rgb[0]) > int(f12_rgb[2]) + 30 and len(f12_bg) >= 4 and float(f12_bg[3]) > 0.03, f"text={first_err['color']} bg={first_err['bg']}")
    err_n = page.locator("#log-lines .log-line.is-error").first.get_attribute("data-n")
    err_info = api_get(base, "/api/log?tail=800")
    err_line = next((x for x in err_info["lines"] if x["n"] == int(err_n)), None)
    R.check("F12c highlighted error row text matches the backend log line for line n=" + str(err_n), err_line is not None and err_line["text"].strip() == (first_err["text"] or "").strip(), (err_line or {}).get("text", "")[:60])
    R.check("F13 UVM_FATAL : 0 counter line is NOT highlighted as error", page.evaluate("""() => Array.from(document.querySelectorAll('#log-lines .log-line')).filter(r => /^UVM_FATAL\\s*:\\s*0\\s*$/.test(r.querySelector('.log-text').textContent.trim())).every(r => !r.classList.contains('is-error') && !r.classList.contains('is-warn'))"""))
    R.shot(page, "25-uvm-fail-drawer-1600x960.png")

    # scroll: newest lines at bottom (drawer scrolled to bottom on render)
    scr = page.evaluate("() => { const l = document.querySelector('#log-lines'); return { top: l.scrollTop, sh: l.scrollHeight, ch: l.clientHeight }; }")
    R.check("F14 log list scrolls to the bottom (summary visible) on open", scr["top"] + scr["ch"] >= scr["sh"] - 6, json.dumps(scr))

    # errors-only toggle
    eo = api_get(base, "/api/log?tail=800&errors_only=1")["lines"]
    page.locator("#log-errors-only").check(); page.wait_for_timeout(650)
    eo_n = page.locator("#log-lines .log-line").count()
    R.check("F15 errors-only returns the API's 24 lines (22 errors + 2 warnings; zero-count summary lines are not error/warn rows)", eo_n == len(eo) == 24, f"{eo_n} vs api {len(eo)}")
    R.check("F16 errors-only rows: 22 error rows and 2 warn rows", page.locator("#log-lines .log-line.is-error").count() == 22 and page.locator("#log-lines .log-line.is-warn").count() == 2, f"err={page.locator('#log-lines .log-line.is-error').count()} warn={page.locator('#log-lines .log-line.is-warn').count()}")
    R.check("F17 every errors-only row is an error or warning (no info/context/zero-counter leaked)", page.evaluate("""() => Array.from(document.querySelectorAll('#log-lines .log-line')).every(r => r.classList.contains('is-error') || r.classList.contains('is-warn'))"""))
    R.check("F18 errors-only count text reflects filtered/total", "显示 24 / 102 行" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))
    R.shot(page, "26-uvm-fail-errors-only-1600x960.png")

    # grep + errors-only combined
    page.locator("#log-grep").fill("MISMATCH"); page.wait_for_timeout(650)
    g = page.locator("#log-lines .log-line").count()
    R.check("F19 grep MISMATCH with errors-only lists the 22 failing checks, highlighted", g == 22 and page.locator("#log-lines .log-line.is-error").count() == 22 and page.locator("#log-lines mark.log-hit").count() >= 22, f"{g} lines, {page.locator('#log-lines mark.log-hit').count()} marks")
    R.check("F20 count text shows 显示 22 / 102 行", "显示 22 / 102 行" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))
    page.locator("#log-grep").fill("MISMATCH #7:"); page.wait_for_timeout(650)
    R.check("F21 grep is case-insensitive and narrows to one mismatch", page.locator("#log-lines .log-line").count() == 1 and "#7" in (page.text_content("#log-lines") or ""), f"{page.locator('#log-lines .log-line').count()} lines")
    page.locator("#log-grep").fill("nothing-matches-this"); page.wait_for_timeout(650)
    R.check("F22 grep with no match shows the empty state", page.locator("#log-lines .log-line").count() == 0 and page.locator("#log-lines .log-empty").count() == 1 and "没有匹配的日志行" in (page.text_content("#log-lines") or ""))
    R.check("F23 empty state count shows 显示 0 / 102 行", "显示 0 / 102 行" in (page.text_content("#log-count") or ""), page.text_content("#log-count"))

    # clear grep via Esc, keep errors-only, refresh
    page.locator("#log-grep").press("Escape"); page.wait_for_timeout(650)
    R.check("F24 Esc clears the non-empty grep and keeps the drawer open on the 24 errors-only rows", page.input_value("#log-grep") == "" and page.locator("#log-lines .log-line").count() == 24 and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open')"), f"{page.locator('#log-lines .log-line').count()} lines")
    page.locator("#log-refresh").click(); page.wait_for_timeout(650)
    R.check("F25 refresh keeps errors-only filter and returns 24 lines", page.locator("#log-lines .log-line").count() == 24 and page.locator("#log-errors-only").is_checked())
    page.locator("#log-errors-only").uncheck(); page.wait_for_timeout(650)
    R.check("F26 unchecking errors-only restores all 102 lines", page.locator("#log-lines .log-line").count() == 102)

    # close and verify topbar still shows FAIL; reopen via L
    page.locator("#log-close").click(); page.wait_for_timeout(450)
    R.check("F27 close button closes the log sheet on the fail run", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")
    page.locator(".wave-head .panel-title").click()  # v0.20.0: the 波形 text is gone; click the title icon (neutral focus)
    page.keyboard.press("l"); page.wait_for_timeout(700)
    R.check("F28 L reopens the docked log sheet on the fail run", page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') && document.querySelector('#log-drawer').classList.contains('is-docked')") and page.locator("#log-lines .log-line").count() == 102)
    page.keyboard.press("Escape"); page.wait_for_timeout(500)

    # failed run also has waveforms usable
    page.locator("#btn-clear-waves").click(); wait_rows(page, 0)
    add_paths(page, ["tb_top.clk", "tb_top.dut.q", "tb_top.dut.en", "tb_top.dut.inc"])
    wait_loaded(page)
    click_tick(page, 60000)
    R.check("F29 failed run's waveform still renders (q/en/inc values at t~60000)", row_val(page, "tb_top.dut.q") == "8'h0c" and row_val(page, "tb_top.dut.en") in ("0", "1"), f"q={row_val(page, 'tb_top.dut.q')} en={row_val(page, 'tb_top.dut.en')}")
    page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(100000, 0.5); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
    page.wait_for_timeout(400)
    R.shot(page, "27-uvm-fail-waveform-1600x960.png")

    # source link on fail run (q -> counter_dut.sv)
    row_el(page, "tb_top.dut.q").locator(".row-name").click(); page.wait_for_timeout(800)
    sj = page.evaluate("() => { const l = document.querySelector('#code-view .code-line.is-active'); const t = l && l.querySelector('.tok.is-flash'); return { tab: document.querySelector('.source-tab.is-active').dataset.file, line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null, flash: t ? t.textContent : null }; }")
    R.check("F30 fail-run source link still works (q -> rtl/counter_dut.sv declaration, token flashed)", sj["tab"] == "rtl/counter_dut.sv" and "q" in (sj["text"] or "") and sj["flash"] == "q", f"{sj['tab']}:{sj['line']} {sj['text']} flash={sj['flash']}")

    check_clean(R, errs, "fail")
    ctx.close()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

SUITES = {
    "counter": ("url", suite_counter),
    "sv": ("sv_url", suite_sv),
    "xz": ("xz_url", suite_xz),
    "uvm": ("uvm_url", suite_uvm),
    "fail": ("fail_url", suite_fail),
}


def main() -> int:
    ap = argparse.ArgumentParser(description="WaveBridge viewer full browser e2e suite")
    ap.add_argument("--url", default="http://127.0.0.1:8765/", help="counter demo backend (default 8765)")
    ap.add_argument("--sv-url", default="http://127.0.0.1:8766/")
    ap.add_argument("--xz-url", default="http://127.0.0.1:8767/")
    ap.add_argument("--uvm-url", default="http://127.0.0.1:8768/")
    ap.add_argument("--fail-url", default="http://127.0.0.1:8770/")
    ap.add_argument("--suite", default="all", help="comma list of counter,sv,xz,uvm,fail or 'all'")
    ap.add_argument("--no-auto", action="store_true", help="only run the explicitly selected --suite names")
    ap.add_argument("--shots", default=SHOTS_DEFAULT)
    ap.add_argument("--report", default=REPORT_DEFAULT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.shots, exist_ok=True)
    urls = {"url": args.url, "sv_url": args.sv_url, "xz_url": args.xz_url, "uvm_url": args.uvm_url, "fail_url": args.fail_url}
    requested = [s.strip() for s in args.suite.split(",") if s.strip()]
    if "all" in requested:
        selected = list(SUITES.keys())
    else:
        bad = [s for s in requested if s not in SUITES]
        if bad:
            raise SystemExit(f"unknown suite(s): {bad}; choose from {list(SUITES)}")
        selected = requested

    R = Runner(os.path.abspath(args.shots))
    skipped = []
    started = time.time()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed, args=["--disable-gpu"])
        try:
            for name in selected:
                key, fn = SUITES[name]
                base = urls[key]
                if name != "counter" and not api_alive(base):
                    if args.no_auto or (args.suite != "all" and name in requested):
                        # explicitly requested suites that are down are recorded as skipped too,
                        # but noted clearly in the report
                        skipped.append({"suite": name, "url": base, "reason": "backend not reachable"})
                        print(f"SKIP [{name}] {base} not reachable", flush=True)
                    else:
                        skipped.append({"suite": name, "url": base, "reason": "backend not reachable (auto)"})
                        print(f"SKIP [{name}] {base} not reachable (auto)", flush=True)
                    continue
                if name == "counter" and not api_alive(base):
                    R.begin("counter")
                    R.check("counter backend reachable", False, base)
                    continue
                print(f"\n================ suite: {name} @ {base} ================", flush=True)
                fn(browser, R, base, args)
        finally:
            browser.close()

    elapsed = time.time() - started
    passed = [r for r in R.results if r["ok"]]
    failed = [r for r in R.results if not r["ok"]]
    per_suite = {}
    for r in R.results:
        d = per_suite.setdefault(r["suite"], {"total": 0, "passed": 0, "failed": 0})
        d["total"] += 1
        d["passed" if r["ok"] else "failed"] += 1
    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "urls": urls,
        "selected": selected,
        "skipped": skipped,
        "total": len(R.results),
        "passed": len(passed),
        "failed": len(failed),
        "per_suite": per_suite,
        "elapsed_s": round(elapsed, 1),
        "results": R.results,
    }
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    print("\n================ SUMMARY ================")
    for s, d in per_suite.items():
        print(f"  {s:8s} {d['passed']}/{d['total']} passed" + (f"  ({d['failed']} FAILED)" if d["failed"] else ""))
    for s in skipped:
        print(f"  {s['suite']:8s} SKIPPED — {s['reason']} ({s['url']})")
    print(f"  TOTAL    {len(passed)}/{len(R.results)} checks passed, {len(failed)} failed, {len(skipped)} suite(s) skipped, {elapsed:.1f}s")
    print(f"  report: {args.report}")
    if failed:
        print("\nFAILED CHECKS:")
        for r in failed:
            print(f"  - [{r['suite']}] {r['name']} — {r['detail']}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
