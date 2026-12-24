# -*- coding: utf-8 -*-
"""v0.12 E2E: drag a waveform row onto the source panel → jump to its declaration.

Covers requirement 3 of v0.12 on the REAL backend (examples/counter/runs/demo):

  * real mouse drag (page.mouse down/move/up → native HTML5 DnD) from a
    #wave-labels .wave-row onto the source panel: hover highlight
    (#source-panel.is-src-drop-target + dashed accent outline + the
    #src-drop-hint pill "松开跳转到 <file>:<line>"), drop → the declaration is
    revealed (tab opened/switched, .code-line.is-active + .is-flash token);
  * dropping onto code-empty (no file opened yet), #code-view, #source-tabs
    and .panel-head all work; dragging a derived row does NOT switch source
    and toasts 「派生信号没有源码位置」; a bit row (row.isBit) uses its
    parent's src;
  * the synthetic DragEvent path (DataTransfer + row id) still works and the
    dragstart-capture / wave._dragRowId fallbacks are exercised;
  * regressions: row reorder inside #wave-labels still works and never lights
    up the source panel; a source token dragged over the source panel is NOT
    hijacked (no highlight / no preventDefault) and still drops onto the wave.

Usage:
    python tests/e2e_v12_drag.py [--url http://127.0.0.1:8781/]
                                 [--shots docs/screenshots] [--report FILE]
                                 [--headed]

`--shots` defaults to docs/screenshots (80/81/82 series).  Pass `--shots ""`
to skip screenshots.  The default report is tests/e2e_v12_drag_report.json.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

try:  # the default Windows console is GBK; never let a ▸ / → / — char abort the run
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v12_drag_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(HERE, "..", "docs", "screenshots"))

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# known transient from earlier releases: older running viewers may 404 /api/arrays
KNOWN_PENDING_CONSOLE = ("/api/arrays",)

PATHS = ["tb.clk", "tb.dut.q", "tb.en", "tb.dut.q_next"]

# source state: active line is really the revealed declaration and the hover
# highlight is gone again.
WAIT_ACTIVE = """(e) => {
  const s = window.__wavebridge && window.__wavebridge.app.source;
  if (!s || !s.active || s.activeFile !== e.file) return false;
  if (Number(s.active.line) !== Number(e.line)) return false;
  const lines = document.querySelectorAll('#code-view .code-line.is-active');
  if (lines.length !== 1) return false;
  if (Number(lines[0].dataset.line) !== Number(e.line)) return false;
  if (document.querySelector('#source-panel').classList.contains('is-src-drop-target')) return false;
  return true;
}"""


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def wait_until(page, expr, arg=None, timeout=7000):
    """wait_for_function that returns False instead of raising on timeout."""
    try:
        page.wait_for_function(expr, arg=arg, timeout=timeout, polling=50)
        return True
    except PWTimeout:
        return False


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


def wait_no_toasts(page, timeout=5000):
    return wait_until(page, "() => document.querySelectorAll('.toast').length === 0", timeout=timeout)


def png_size(path):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        return (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"))
    except Exception:
        return None


def row_sel(path):
    return '#wave-labels .wave-row[data-path="%s"]' % path


def row_start(page, path, sub=".row-main"):
    """Viewport point on a wave row (scrolls the labels list first if needed)."""
    loc = page.locator("#wave-labels .wave-row[data-path='%s'] %s" % (path.replace("'", "\\'"), sub)).first
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(60)
    b = loc.bounding_box()
    if not b:
        raise RuntimeError("no bounding box for row %s %s" % (path, sub))
    return (b["x"] + b["width"] / 2.0, b["y"] + b["height"] / 2.0)


def elem_center(page, selector):
    loc = page.locator(selector).first
    loc.scroll_into_view_if_needed()
    page.wait_for_timeout(40)
    b = loc.bounding_box()
    if not b:
        raise RuntimeError("no bounding box for %s" % selector)
    return (b["x"] + b["width"] / 2.0, b["y"] + b["height"] / 2.0)


def mouse_drag_start_to(page, path, xy, steps=16, settle=350, sub=".row-main"):
    """Press on a wave row, move away to trigger native HTML5 drag, hover at xy.

    The mouse button stays DOWN until mouse_release()/mouse_cancel() — callers
    can inspect the hover state (and take a screenshot) before releasing.
    """
    sx, sy = row_start(page, path, sub)
    page.mouse.move(sx, sy)
    page.wait_for_timeout(80)
    page.mouse.down()
    page.wait_for_timeout(90)
    page.mouse.move(sx + 8, sy, steps=4)
    page.wait_for_timeout(90)
    page.mouse.move(xy[0], xy[1], steps=steps)
    page.wait_for_timeout(settle)


def mouse_release(page, settle=120):
    page.mouse.up()
    page.wait_for_timeout(settle)


def mouse_cancel_drag(page):
    """Escape cancels the native drag; release the button afterwards."""
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)
    page.mouse.up()
    page.wait_for_timeout(150)


def state(page):
    """Snapshot of everything the drag-to-source feature can touch."""
    return page.evaluate(
        """() => {
          const q = (s) => document.querySelector(s);
          const s = window.__wavebridge.app.source, p = q('#source-panel'), h = q('#src-drop-hint');
          const a = q('#code-view .code-line.is-active');
          const tab = q('#source-tabs .source-tab.is-active');
          const aLines = Array.from(document.querySelectorAll('#code-view .code-line.is-active')).map(n => n.dataset.line);
          const flash = Array.from(document.querySelectorAll('#code-view .is-flash')).map(n => ({
            cls: n.className, text: (n.textContent || '').slice(0, 40), tok: n.classList.contains('tok') }));
          const e = q('#code-empty');
          const ps = getComputedStyle(p), hs = h ? getComputedStyle(h) : null;
          const pr = p.getBoundingClientRect(), hr = h ? h.getBoundingClientRect() : null;
          const w = window.__wavebridge.app.wave;
          const audit = window.__dragAudit || { starts: [], enters: [], overs: [], drops: [] };
          return {
            panelCls: p.className, hasTarget: p.classList.contains('is-src-drop-target'),
            hint: h ? { text: h.textContent, display: hs.display, warn: h.classList.contains('is-warn'),
              rect: { x: hr.x, y: hr.y, w: hr.width, h: hr.height },
              inside: !!(hr && hr.width > 0 && hr.x >= pr.x - 1 && hr.right <= pr.right + 1 && hr.y >= pr.y - 1 && hr.bottom <= pr.bottom + 1) } : null,
            outline: { style: ps.outlineStyle, width: ps.outlineWidth, color: ps.outlineColor },
            afterContent: getComputedStyle(p, '::after').content,
            active: s.active ? { file: s.active.file, line: s.active.line, col: s.active.col, endCol: s.active.endCol } : null,
            activeFile: s.activeFile, openFiles: (s.openFiles || []).slice(),
            tab: tab ? { file: tab.dataset.file, text: tab.textContent } : null,
            tabCount: document.querySelectorAll('#source-tabs .source-tab').length,
            activeLines: aLines,
            activeLine: a ? { data: a.dataset.line, text: a.textContent, cls: a.className } : null,
            flash: flash,
            codeLines: document.querySelectorAll('#code-view .code-line').length,
            empty: e ? { exists: true, display: getComputedStyle(e).display, hidden: !!e.hidden, visible: e.getClientRects().length > 0 } : { exists: false, visible: false },
            rows: w.rows.map(r => r.sig.path),
            rowIds: w.rows.map(r => r.id),
            dragging: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-dragging')).map(n => n.dataset.path),
            dropMarks: document.querySelectorAll('#wave-labels .drop-before, #wave-labels .drop-after').length,
            dragRowId: w._dragRowId == null ? null : String(w._dragRowId),
            lastDrag: window.__wavebridge.lastDragResult ? JSON.parse(JSON.stringify(window.__wavebridge.lastDragResult)) : null,
            toasts: Array.from(document.querySelectorAll('.toast .toast-msg')).map(n => n.textContent),
            audit: { starts: audit.starts.slice(), enters: audit.enters.slice(), overs: audit.overs.slice(), drops: audit.drops.slice() },
            scrollTop: q('#code-scroll').scrollTop,
            viewport: { w: window.innerWidth, h: window.innerHeight },
          };
        }"""
    )


def reset_audit(page):
    page.evaluate("() => { if (window.__dragAudit) { window.__dragAudit.starts.length = 0; window.__dragAudit.enters.length = 0; window.__dragAudit.overs.length = 0; window.__dragAudit.drops.length = 0; } }")


def src_of(page, path):
    return page.evaluate(
        """(p) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig && r.sig.path === p);
          if (!r) return null; return { id: r.id, path: r.sig.path, name: r.sig.name, src: r.sig.src ? JSON.parse(JSON.stringify(r.sig.src)) : null,
            isBit: !!r.isBit, bitOf: r.bitOf == null ? null : r.bitOf, expr: r.expr ? r.expr.text : null, width: r.sig.width }; }""",
        path,
    )


def active_is(st, src):
    """True when the source panel located exactly `src` and the declaration line is active."""
    return bool(
        st["activeFile"] == src["file"]
        and st["active"] and st["active"]["file"] == src["file"]
        and st["active"]["line"] == src["line"]
        and st["activeLines"] == [str(src["line"])]
        and st["activeLine"] and st["activeLine"]["data"] == str(src["line"])
        and st["tab"] and st["tab"]["file"] == src["file"]
        and not st["hasTarget"]
    )


def flash_has(st, token_text=None):
    """At least one .is-flash (line or token/flash range); optionally on a token with text."""
    fl = st.get("flash") or []
    if not fl:
        return False
    if token_text is None:
        return True
    return any((f.get("tok") and f.get("text", "").strip() == token_text) for f in fl)


def line_has_word(text, word):
    import re
    return re.search(r"(?<![A-Za-z0-9_$])" + re.escape(word) + r"(?![A-Za-z0-9_$])", text or "") is not None


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8781/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS, help="screenshot directory (default docs/screenshots; '' = skip)")
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots_dir = os.path.abspath(args.shots) if args.shots else None
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
    base = args.url.rstrip("/") + "/"

    started = datetime.now()
    results: list[dict] = []
    console_errors: list[str] = []
    known_console: list[str] = []
    page_errors: list[str] = []
    shot_files: list[str] = []
    shot_info: list[tuple] = []
    info: dict = {"url": base, "signals": {}}

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:420]) if detail != "" else ""), flush=True)
        return bool(ok)

    def note_console(msg):
        if msg.type != "error":
            return
        loc = (msg.location or {}).get("url", "") or ""
        blob = msg.text + " @ " + loc
        if any(k in blob for k in KNOWN_PENDING_CONSOLE) or "favicon" in blob:
            known_console.append(blob)
            return
        console_errors.append(blob)

    def snap(page, name):
        if not shots_dir:
            return None
        p = os.path.join(shots_dir, name)
        page.screenshot(path=p)
        shot_files.append(name)
        shot_info.append((name, os.path.exists(p), os.path.getsize(p) if os.path.exists(p) else 0, png_size(p)))
        return p

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("console", note_console)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        try:
            # =================================================================
            # A. boot, empty source state, add the four signals
            # =================================================================
            print("\n--- A. boot / empty source panel / add signals ---", flush=True)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
            page.reload(wait_until="domcontentloaded")
            wait_ready(page)

            st = state(page)
            check("A01 boot: app ready; source starts EMPTY (no activeFile/tab, #code-empty visible, 0 code lines)",
                  page.get_attribute("#app", "aria-busy") == "false" and st["activeFile"] is None and st["tabCount"] == 0
                  and st["empty"]["exists"] and st["empty"]["visible"] and st["codeLines"] == 0,
                  {"activeFile": st["activeFile"], "tabCount": st["tabCount"], "empty": st["empty"], "codeLines": st["codeLines"]})
            check("A02 #source-panel starts without the drop highlight and with a hidden #src-drop-hint pill",
                  not st["hasTarget"] and st["hint"] is not None and st["hint"]["display"] == "none" and st["hint"]["rect"]["w"] == 0,
                  st["hint"])

            added = page.evaluate("(ps) => ps.map(p => !!window.__wavebridge.addSignalByPath(p))", PATHS)
            page.wait_for_timeout(400)
            wait_loaded(page)
            st = state(page)
            check("A03 addSignalByPath adds all four rows (tb.clk, tb.dut.q, tb.en, tb.dut.q_next); all series loaded",
                  added == [True, True, True, True] and st["rows"] == PATHS
                  and page.evaluate("() => window.__wavebridge.app.wave.rows.every(r => !!(r.series || r.error))") is True,
                  {"added": added, "rows": st["rows"]})

            q_row = src_of(page, "tb.dut.q")
            qn_row = src_of(page, "tb.dut.q_next")
            clk_row = src_of(page, "tb.clk")
            en_row = src_of(page, "tb.en")
            info["signals"] = {"tb.dut.q": q_row, "tb.dut.q_next": qn_row, "tb.clk": clk_row, "tb.en": en_row}
            qsrc, qnsrc, clksrc, ensrc = q_row["src"], qn_row["src"], clk_row["src"], en_row["src"]
            print("  sig.src:", json.dumps({k: v["src"] for k, v in info["signals"].items()}, ensure_ascii=False), flush=True)

            check("A04 tb.dut.q sig.src is usable and lands on the real declaration (file rtl/counter.v, line > 0, col present)",
                  bool(qsrc) and qsrc.get("file") == "rtl/counter.v" and isinstance(qsrc.get("line"), int) and qsrc["line"] > 0
                  and qsrc.get("col") is not None and qsrc.get("end_col", qsrc.get("endCol")) is not None,
                  qsrc)
            check("A05 dynamic src for all four rows: tb.dut.q_next shares counter.v on a DIFFERENT line; tb.clk / tb.en have their own file:line",
                  bool(qnsrc) and qnsrc.get("file") == qsrc["file"] and qnsrc["line"] != qsrc["line"]
                  and bool(clksrc and clksrc.get("file") and isinstance(clksrc.get("line"), int))
                  and bool(ensrc and ensrc.get("file") and isinstance(ensrc.get("line"), int))
                  and {qsrc["file"]: qsrc["line"], qnsrc["file"]: qnsrc["line"], clksrc["file"]: clksrc["line"], ensrc["file"]: ensrc["line"]}
                  != {} and (ensrc["file"], ensrc["line"]) != (qsrc["file"], qsrc["line"]),
                  {"q": qsrc, "q_next": qnsrc, "clk": clksrc, "en": ensrc})

            dom = page.evaluate(
                """() => { const e = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]');
                  if (!e) return null;
                  const n = e.querySelector('.row-name'), m = e.querySelector('.row-main');
                  return { draggable: e.getAttribute('draggable'), id: e.dataset.id, path: e.dataset.path,
                    name: n ? n.textContent : null, hasMain: !!m, hasName: !!n }; }"""
            )
            check("A06 tb.dut.q row is draggable=true, data-id matches wave.rows, and has .row-name + .row-main",
                  bool(dom) and dom["draggable"] == "true" and dom["id"] == q_row["id"] and dom["path"] == "tb.dut.q"
                  and dom["hasMain"] and dom["hasName"] and "q" in (dom["name"] or ""),
                  dom)

            # audit listeners are registered AFTER app.js so they observe post-handler values
            page.evaluate(
                """() => {
                  window.__dragAudit = { starts: [], enters: [], overs: [], drops: [] };
                  const labels = document.querySelector('#wave-labels');
                  labels.addEventListener('dragstart', (ev) => {
                    const t = ev.target, row = t && t.closest ? t.closest('.wave-row') : null, dt = ev.dataTransfer;
                    window.__dragAudit.starts.push({ row: row ? row.dataset.path : null, rowId: row ? row.dataset.id : null,
                      allowed: dt ? dt.effectAllowed : null, types: dt ? Array.from(dt.types) : [] });
                  });
                  const p = document.querySelector('#source-panel');
                  p.addEventListener('dragenter', (ev) => { const dt = ev.dataTransfer;
                    window.__dragAudit.enters.push({ allowed: dt ? dt.effectAllowed : null, effect: dt ? dt.dropEffect : null, types: dt ? Array.from(dt.types) : [] }); });
                  p.addEventListener('dragover', (ev) => { const dt = ev.dataTransfer;
                    window.__dragAudit.overs.push({ allowed: dt ? dt.effectAllowed : null, effect: dt ? dt.dropEffect : null, types: dt ? Array.from(dt.types) : [] }); });
                  // CAPTURE phase on document: the app's drop handler starts the
                  // async reveal immediately, which re-renders #code-view and
                  // detaches the original drop target — so classify the target
                  // BEFORE app.js's handler runs.
                  document.addEventListener('drop', (ev) => {
                    const dt = ev.dataTransfer, t = ev.target;
                    if (!dt || !(t && t.closest && t.closest('#source-panel'))) return;
                    window.__dragAudit.drops.push({
                      target: t ? (t.id || (typeof t.className === 'string' ? t.className : '') || t.tagName) : '',
                      row: dt.getData('application/x-wavebridge-row'), types: Array.from(dt.types),
                      effect: dt.dropEffect,
                      inCodeView: !!t.closest('#code-view'),
                      inCodeScroll: !!t.closest('#code-scroll'),
                      inPanelHead: !!t.closest('#source-panel .panel-head'),
                      inSourceTabs: !!t.closest('#source-tabs') });
                  }, true);
                }"""
            )

            # =================================================================
            # B. REAL mouse drag tb.dut.q → #code-scroll while the source panel is empty
            # =================================================================
            print("\n--- B. real mouse drag tb.dut.q → empty source panel (#code-empty) ---", flush=True)
            reset_audit(page)
            cs = elem_center(page, "#code-scroll")
            mouse_drag_start_to(page, "tb.dut.q", cs)
            st = state(page)
            check("B01 during real mouse drag over #code-scroll: #source-panel gets .is-src-drop-target with a 2px dashed accent outline",
                  st["hasTarget"] and "is-src-drop-target" in st["panelCls"] and st["outline"]["style"] == "dashed"
                  and st["outline"]["width"].startswith("2px") and st["outline"]["color"] == "rgb(94, 230, 168)",
                  {"cls": st["panelCls"], "outline": st["outline"]})
            check("B02 hover pill #src-drop-hint is visible, inside the panel, not warn, and reads 「松开跳转到 rtl/counter.v:<q line>」",
                  st["hint"]["display"] != "none" and st["hint"]["inside"] and not st["hint"]["warn"]
                  and ("松开跳转到 " + qsrc["file"] + ":" + str(qsrc["line"])) in st["hint"]["text"],
                  st["hint"])
            check("B03 native drag actually started from tb.dut.q: row has .is-dragging, audit sees effectAllowed=copyMove + row payload, dropdown effect=copy",
                  "tb.dut.q" in st["dragging"] and len(st["audit"]["starts"]) >= 1
                  and st["audit"]["starts"][-1]["row"] == "tb.dut.q" and st["audit"]["starts"][-1]["allowed"] == "copyMove"
                  and "application/x-wavebridge-row" in st["audit"]["starts"][-1]["types"]
                  and len(st["audit"]["overs"]) >= 1
                  and all(o["effect"] == "copy" for o in st["audit"]["overs"][-3:])
                  and st["audit"]["overs"][-1]["allowed"] == "copyMove",
                  {"dragging": st["dragging"], "starts": st["audit"]["starts"], "overs": st["audit"]["overs"][-2:]})

            # release → native drop
            mouse_release(page, 100)
            reached = wait_until(page, WAIT_ACTIVE, {"file": qsrc["file"], "line": qsrc["line"]})
            st = state(page)
            info["q_jump"] = {"ok": reached, "active": st["active"]}
            check("B04 drop on the empty state opens rtl/counter.v: active tab = counter.v / src.file, tabCount=1, source.active.line = src.line",
                  reached and active_is(st, qsrc) and st["tabCount"] == 1
                  and "counter.v" in (st["tab"]["text"] if st["tab"] else ""),
                  {"active": st["active"], "activeFile": st["activeFile"], "tab": st["tab"], "tabCount": st["tabCount"]})
            check("B05 exactly one .code-line.is-active, data-line = src.line, text is the q declaration (output reg … q), col/endCol match sig.src",
                  len(st["activeLines"]) == 1 and st["activeLine"]["data"] == str(qsrc["line"])
                  and "output reg" in st["activeLine"]["text"] and line_has_word(st["activeLine"]["text"], "q")
                  and st["active"]["col"] == qsrc.get("col")
                  and st["active"]["endCol"] == qsrc.get("end_col", qsrc.get("endCol")),
                  {"activeLine": st["activeLine"], "active": st["active"]})
            check("B06 reveal flash is visible: active line .is-flash + the q token .tok.is-flash on the active line",
                  flash_has(st, "q") and any("is-flash" in f["cls"] for f in st["flash"]) and "is-flash" in st["activeLine"]["cls"],
                  st["flash"])
            check("B07 after drop: highlight removed, pill hidden, .is-dragging cleared, row drop marks cleared, wave._dragRowId null",
                  not st["hasTarget"] and st["hint"]["display"] == "none" and st["dragging"] == []
                  and st["dropMarks"] == 0 and st["dragRowId"] is None and st["afterContent"] == "none",
                  {"hasTarget": st["hasTarget"], "hint": st["hint"]["display"], "dragging": st["dragging"], "dragRowId": st["dragRowId"]})
            check("B08 empty state replaced by code: #code-empty is gone/hidden and #code-view has real code lines",
                  (not st["empty"]["exists"] or not st["empty"]["visible"]) and st["codeLines"] >= 10,
                  {"empty": st["empty"], "codeLines": st["codeLines"]})
            d0 = st["audit"]["drops"][-1] if st["audit"]["drops"] else None
            check("B09 audit: the native drop landed inside #code-view / #code-scroll with row payload = q id; lastDragResult records ok + file/line",
                  bool(d0) and d0["inCodeView"] and d0["inCodeScroll"] and d0["row"] == q_row["id"]
                  and st["lastDrag"] and st["lastDrag"]["ok"] is True and st["lastDrag"]["rowId"] == q_row["id"]
                  and st["lastDrag"]["file"] == qsrc["file"] and st["lastDrag"]["line"] == qsrc["line"]
                  and st["lastDrag"]["reason"] == "ok",
                  {"drop": d0, "lastDrag": st["lastDrag"]})

            # =================================================================
            # C. REAL mouse drag tb.dut.q_next, hover screenshot 82, then drop
            # =================================================================
            print("\n--- C. real mouse drag tb.dut.q_next (hover screenshot 82) → #code-scroll ---", flush=True)
            reset_audit(page)
            cs = elem_center(page, "#code-scroll")
            mouse_drag_start_to(page, "tb.dut.q_next", cs)
            st = state(page)
            check("C01 hover over loaded code: highlight + pill reads 「松开跳转到 rtl/counter.v:<q_next line>」 (hint updates per row), q_next row is-dragging",
                  st["hasTarget"] and st["outline"]["style"] == "dashed" and st["hint"]["display"] != "none"
                  and ("松开跳转到 " + qnsrc["file"] + ":" + str(qnsrc["line"])) in st["hint"]["text"]
                  and not st["hint"]["warn"] and "tb.dut.q_next" in st["dragging"],
                  {"hint": st["hint"], "outline": st["outline"], "dragging": st["dragging"]})
            # 82: dragover in progress (mouse still down) — highlight + hint + is-dragging row
            shot82 = snap(page, "82-wave-drag-hover.png")
            st_after_shot = state(page)
            check("C02 screenshot 82-wave-drag-hover.png taken DURING the drag (mouse still down; highlight survives the screenshot)",
                  (shot82 is None) or (os.path.exists(shot82) and os.path.getsize(shot82) > 20000 and st_after_shot["hasTarget"]
                                       and png_size(shot82) == (1600, 960)),
                  {"shot": shot82, "hasTargetAfterShot": st_after_shot["hasTarget"]})
            mouse_release(page, 100)
            reached = wait_until(page, WAIT_ACTIVE, {"file": qnsrc["file"], "line": qnsrc["line"]})
            st = state(page)
            check("C03 drop tb.dut.q_next → the active line switches to the q_next declaration (rtl/counter.v:<q_next line>) in the SAME counter.v tab",
                  reached and active_is(st, qnsrc) and st["tabCount"] == 1
                  and line_has_word(st["activeLine"]["text"], "q_next") and "reg" in st["activeLine"]["text"],
                  {"active": st["active"], "activeLine": st["activeLine"], "tabCount": st["tabCount"]})
            check("C04 the q declaration is no longer active: only q_next's line is .is-active; flash token q_next is visible (line is-flash)",
                  st["activeLines"] == [str(qnsrc["line"])] and flash_has(st, "q_next")
                  and page.locator("#code-view .code-line[data-line='%d'].is-active" % qsrc["line"]).count() == 0,
                  {"activeLines": st["activeLines"], "flash": st["flash"]})
            check("C05 after q_next drop: no highlight, no toast (quiet success), lastDragResult.rowId = q_next id and reason ok",
                  not st["hasTarget"] and st["hint"]["display"] == "none" and st["dragging"] == []
                  and st["lastDrag"] and st["lastDrag"]["rowId"] == qn_row["id"] and st["lastDrag"]["reason"] == "ok"
                  and st["lastDrag"]["file"] == qnsrc["file"] and st["lastDrag"]["line"] == qnsrc["line"] and st["toasts"] == [],
                  {"lastDrag": st["lastDrag"], "toasts": st["toasts"]})

            # =================================================================
            # D. REAL mouse drag tb.en → a visible point inside #code-view (loaded file)
            # =================================================================
            print("\n--- D. real mouse drag tb.en → loaded #code-view ---", flush=True)
            reset_audit(page)
            pt = page.evaluate(
                """() => { const sc = document.querySelector('#code-scroll').getBoundingClientRect();
                  const x = sc.left + Math.min(380, sc.width * 0.45), y = sc.top + Math.min(150, sc.height * 0.55);
                  const el = document.elementFromPoint(x, y);
                  return { x, y, inCodeView: !!(el && el.closest && el.closest('#code-view')), target: el ? (el.id || el.className || el.tagName) : null }; }"""
            )
            mouse_drag_start_to(page, "tb.en", (pt["x"], pt["y"]))
            st = state(page)
            check("D01 tb.en hovered over a real point INSIDE #code-view (loaded code): highlight + pill 「松开跳转到 <tb.en src.file>:<en line>」; effectAllowed=copyMove/dropEffect=copy",
                  pt["inCodeView"] and st["hasTarget"] and st["hint"]["display"] != "none" and not st["hint"]["warn"]
                  and ("松开跳转到 " + ensrc["file"] + ":" + str(ensrc["line"])) in st["hint"]["text"]
                  and "tb.en" in st["dragging"]
                  and any(e["allowed"] == "copyMove" and e["effect"] == "copy" for e in st["audit"]["enters"][-3:]),
                  {"point": pt, "hint": st["hint"], "enters": st["audit"]["enters"][-2:]})
            mouse_release(page, 100)
            reached = wait_until(page, WAIT_ACTIVE, {"file": ensrc["file"], "line": ensrc["line"]})
            st = state(page)
            check("D02 drop tb.en → jumps to its OWN file/line (tb/tb.v:<en line>); active tab switches to tb.v; source.activeFile = <en src.file>",
                  reached and active_is(st, ensrc) and st["tabCount"] == 2
                  and "tb.v" in (st["tab"]["text"] if st["tab"] else "") and st["activeFile"] == ensrc["file"]
                  and st["openFiles"] == sorted(st["openFiles"], key=st["openFiles"].index) and qsrc["file"] in st["openFiles"],
                  {"active": st["active"], "tab": st["tab"], "openFiles": st["openFiles"]})
            check("D03 tb.en active line text contains the en declaration (reg … en), exactly one active line, flash token en visible",
                  line_has_word(st["activeLine"]["text"], "en") and "reg" in st["activeLine"]["text"]
                  and st["activeLines"] == [str(ensrc["line"])] and flash_has(st, "en"),
                  {"activeLine": st["activeLine"], "flash": st["flash"]})
            check("D04 tb.en jump is a different location from tb.dut.q / q_next (different file and different line)",
                  st["activeFile"] != qsrc["file"] and st["active"]["line"] == ensrc["line"] and ensrc["line"] != qsrc["line"]
                  and ensrc["line"] != qnsrc["line"],
                  {"en": [ensrc["file"], ensrc["line"]], "q": [qsrc["file"], qsrc["line"]], "q_next": [qnsrc["file"], qnsrc["line"]]})
            d0 = st["audit"]["drops"][-1] if st["audit"]["drops"] else None
            check("D05 audit: the tb.en drop really targeted an element inside #code-view; afterward highlight removed, hint hidden, q/q_next lines not active",
                  bool(d0) and d0["inCodeView"] and d0["row"] == en_row["id"]
                  and not st["hasTarget"] and st["hint"]["display"] == "none"
                  and page.locator("#code-view .code-line[data-line='%d'].is-active" % qsrc["line"]).count() == 0,
                  {"drop": d0, "hasTarget": st["hasTarget"]})

            # =================================================================
            # E. REAL mouse drag tb.clk → #source-tabs (panel chrome / tab strip)
            # =================================================================
            print("\n--- E. real mouse drag tb.clk → #source-tabs ---", flush=True)
            reset_audit(page)
            tb = page.locator("#source-tabs").bounding_box()
            tabs_pt = (tb["x"] + tb["width"] * 0.55, tb["y"] + tb["height"] * 0.5)
            mouse_drag_start_to(page, "tb.clk", tabs_pt)
            st = state(page)
            check("E01 drop target on #source-tabs: hover still accepted + highlighted, pill reads 「松开跳转到 <tb.clk src.file>:<clk line>」",
                  st["hasTarget"] and st["hint"]["display"] != "none" and not st["hint"]["warn"]
                  and ("松开跳转到 " + clksrc["file"] + ":" + str(clksrc["line"])) in st["hint"]["text"]
                  and "tb.clk" in st["dragging"],
                  {"hint": st["hint"], "tabs_pt": tabs_pt, "dragging": st["dragging"]})
            mouse_release(page, 100)
            reached = wait_until(page, WAIT_ACTIVE, {"file": clksrc["file"], "line": clksrc["line"]})
            st = state(page)
            d0 = st["audit"]["drops"][-1] if st["audit"]["drops"] else None
            check("E02 drop tb.clk on the tab strip → jumps to tb/tb.v:<clk line>; active tab tb.v, active line text is the clk declaration; audit inSourceTabs",
                  reached and active_is(st, clksrc) and st["tabCount"] == 2
                  and "tb.v" in (st["tab"]["text"] if st["tab"] else "") and line_has_word(st["activeLine"]["text"], "clk")
                  and "reg" in st["activeLine"]["text"] and bool(d0) and d0["inSourceTabs"],
                  {"active": st["active"], "activeLine": st["activeLine"], "drop": d0})
            check("E03 tb.clk jump: exactly one active line, flash token clk visible, both counter.v + tb.v tabs remain open (no duplicate tab)",
                  st["activeLines"] == [str(clksrc["line"])] and flash_has(st, "clk")
                  and sorted(t["file"] for t in page.evaluate("() => Array.from(document.querySelectorAll('#source-tabs .source-tab')).map(t => ({file: t.dataset.file}))")) == sorted([qsrc["file"], ensrc["file"]]),
                  {"activeLines": st["activeLines"], "flash": st["flash"], "tabs": page.evaluate("() => Array.from(document.querySelectorAll('#source-tabs .source-tab')).map(t => t.dataset.file)")})
            check("E04 tb.clk line differs from tb.en line (12 vs 14 in tb.v, dynamic) and highlight/hint are cleaned up after drop",
                  st["active"]["line"] != ensrc["line"] and st["active"]["line"] == clksrc["line"]
                  and not st["hasTarget"] and st["hint"]["display"] == "none" and st["dragging"] == [],
                  {"clk": clksrc, "en": ensrc, "hasTarget": st["hasTarget"]})

            # =================================================================
            # F. synthetic DragEvent drop tb.dut.q_next → .panel-head
            # =================================================================
            print("\n--- F. synthetic DragEvent drop tb.dut.q_next → #source-panel .panel-head ---", flush=True)
            reset_audit(page)
            res = page.evaluate(
                """() => {
                  const rowEl = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q_next"]');
                  const head = document.querySelector('#source-panel .panel-head');
                  const dt = new DataTransfer();
                  const fire = (el, type) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }); el.dispatchEvent(e); return e.defaultPrevented; };
                  const start = fire(rowEl.querySelector('.row-main'), 'dragstart');
                  const types = Array.from(dt.types);
                  const payload = dt.getData('application/x-wavebridge-row');
                  const enter = fire(head, 'dragenter');
                  const over = fire(head, 'dragover');
                  const h = document.querySelector('#src-drop-hint');
                  const mid = { cls: document.querySelector('#source-panel').className, hint: h ? h.textContent : null, hintDisplay: h ? getComputedStyle(h).display : null };
                  const drop = fire(head, 'drop');
                  fire(rowEl.querySelector('.row-main'), 'dragend');
                  return { start, enter, over, drop, types, payload, mid };
                }"""
            )
            reached = wait_until(page, WAIT_ACTIVE, {"file": qnsrc["file"], "line": qnsrc["line"]})
            st = state(page)
            d0 = st["audit"]["drops"][-1] if st["audit"]["drops"] else None
            check("F01 synthetic DataTransfer drag: dragstart carries application/x-wavebridge-row = q_next id; dragenter/dragover on .panel-head are preventDefault'ed and light the panel + pill",
                  res["types"] and "application/x-wavebridge-row" in res["types"] and res["payload"] == qn_row["id"]
                  and res["enter"] is True and res["over"] is True and "is-src-drop-target" in res["mid"]["cls"]
                  and res["mid"]["hintDisplay"] == "flex"
                  and ("松开跳转到 " + qnsrc["file"] + ":" + str(qnsrc["line"])) in (res["mid"]["hint"] or ""),
                  res)
            check("F02 drop on .panel-head navigates to q_next's declaration (rtl/counter.v:<line>); audit inPanelHead + row id; panel-head drop does not add/close tabs (still 2)",
                  reached and active_is(st, qnsrc) and line_has_word(st["activeLine"]["text"], "q_next")
                  and bool(d0) and d0["inPanelHead"] and d0["row"] == qn_row["id"] and st["tabCount"] == 2
                  and st["active"]["file"] == qnsrc["file"],
                  {"active": st["active"], "drop": d0, "tabCount": st["tabCount"]})
            check("F03 after the synthetic dragend: highlight/pill cleaned up, no .is-dragging, no drag marks, wave._dragRowId null, no toast",
                  not st["hasTarget"] and st["hint"]["display"] == "none" and st["dragging"] == []
                  and st["dropMarks"] == 0 and st["dragRowId"] is None and st["toasts"] == [],
                  {"hasTarget": st["hasTarget"], "dragging": st["dragging"], "dragRowId": st["dragRowId"], "toasts": st["toasts"]})

            # =================================================================
            # G. public API + screenshot 81 (drop result: active line + flash) + bad id
            # =================================================================
            print("\n--- G. window.__wavebridge.dragWaveRowToSource + screenshot 81 ---", flush=True)
            had_quiet = wait_no_toasts(page, 5000)
            reset_audit(page)
            ok_api = page.evaluate("async (id) => await window.__wavebridge.dragWaveRowToSource(id)", q_row["id"])
            page.wait_for_timeout(260)
            st = state(page)
            check("G01 __wavebridge.dragWaveRowToSource(q id) resolves true and reveals the q declaration (counter.v active, q line active, q token flash)",
                  ok_api is True and active_is(st, qsrc) and st["active"]["line"] == qsrc["line"]
                  and line_has_word(st["activeLine"]["text"], "q") and flash_has(st, "q")
                  and st["tabCount"] == 2 and "counter.v" in (st["tab"]["text"] if st["tab"] else ""),
                  {"ret": ok_api, "active": st["active"], "activeLine": st["activeLine"], "flash": st["flash"]})
            check("G02 lastDragResult mirrors the API jump: ok=true, rowId=q id, path tb.dut.q, file/line = sig.src, derived=false, reason=ok",
                  bool(st["lastDrag"]) and st["lastDrag"]["ok"] is True and st["lastDrag"]["rowId"] == q_row["id"]
                  and st["lastDrag"]["path"] == "tb.dut.q" and st["lastDrag"]["file"] == qsrc["file"]
                  and st["lastDrag"]["line"] == qsrc["line"] and st["lastDrag"]["derived"] is False and st["lastDrag"]["reason"] == "ok",
                  st["lastDrag"])
            check("G03 screenshot 81 precondition: no toast visible (clean frame), q line still active with flash, no hover highlight",
                  had_quiet and st["toasts"] == [] and flash_has(st, "q") and not st["hasTarget"] and st["activeLines"] == [str(qsrc["line"])],
                  {"toasts": st["toasts"], "flash": st["flash"], "hasTarget": st["hasTarget"]})
            # 81: the drop result — active declaration line + flash, both tabs, waveform rows
            shot81 = snap(page, "81-wave-drag-source.png")
            check("G04 screenshot 81-wave-drag-source.png written, non-trivial, 1600×960, and the active q line is still flashed after the capture",
                  (shot81 is None) or (os.path.exists(shot81) and os.path.getsize(shot81) > 20000 and png_size(shot81) == (1600, 960)
                                       and state(page)["activeLines"] == [str(qsrc["line"])]),
                  {"shot": shot81, "size": os.path.getsize(shot81) if shot81 and os.path.exists(shot81) else 0, "png": png_size(shot81) if shot81 else None})

            ok_bad = page.evaluate("async () => await window.__wavebridge.dragWaveRowToSource('no-such-row')")
            st_bad = state(page)
            check("G05 dragWaveRowToSource('no-such-row') resolves false (no throw), records reason=row-not-found, keeps source put, shows a warning toast",
                  ok_bad is False and st_bad["lastDrag"] and st_bad["lastDrag"]["ok"] is False
                  and st_bad["lastDrag"]["reason"] == "row-not-found"
                  and st_bad["activeFile"] == qsrc["file"] and st_bad["active"]["line"] == qsrc["line"]
                  and any("没有找到对应的波形行" in t for t in st_bad["toasts"]),
                  {"ret": ok_bad, "lastDrag": st_bad["lastDrag"], "toasts": st_bad["toasts"]})

            # =================================================================
            # H. derived row → hover hint + toast, never switches source
            # =================================================================
            print("\n--- H. derived (logic) row: no source location, never switches source ---", flush=True)
            before_h = state(page)
            opened = page.evaluate("(ids) => window.__wavebridge.openLogicDialog(ids)", [q_row["id"], en_row["id"]])
            page.wait_for_timeout(420)
            checked = page.evaluate("() => Array.from(document.querySelectorAll('#logic-signals .logic-sig-check')).filter(n => n.checked).map(n => n.dataset.path)")
            page.fill("#logic-expr", "q & en")
            page.wait_for_timeout(380)
            preview = (page.text_content("#logic-preview") or "").strip()
            apply_disabled = page.is_disabled("#logic-apply")
            page.click("#logic-apply")
            page.wait_for_timeout(700)
            wait_loaded(page)
            derived = page.evaluate(
                """() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => !!r.expr);
                  if (!r) return null;
                  const e = document.querySelector('#wave-labels .wave-row[data-id="' + CSS.escape(r.id) + '"]');
                  return { id: r.id, path: r.sig.path, expr: r.expr.text, width: r.sig.width, src: r.sig.src || null,
                    direction: r.sig.direction || null, scope: r.sig.scope || null, isBit: !!r.isBit,
                    dom: e ? { derived: e.classList.contains('is-derived'), expr: e.dataset.expr, badge: (e.querySelector('.row-expr-badge') || {}).textContent || null } : null }; }"""
            )
            info["derived"] = derived
            check("H01 logic dialog preselects tb.dut.q + tb.en, q & en validates (8 bit) and applies → one derived row (.is-derived, data-expr=1, row.expr set, sig.src null)",
                  opened is True and checked == ["tb.dut.q", "tb.en"] and "结果位宽：8 bit" in preview and not apply_disabled
                  and bool(derived) and derived["expr"] == "q & en" and derived["width"] == 8 and derived["src"] is None
                  and derived["direction"] == "derived" and derived["dom"] and derived["dom"]["derived"] and derived["dom"]["expr"] == "1"
                  and derived["dom"]["badge"] == "逻辑",
                  {"checked": checked, "preview": preview, "derived": derived})
            before_d = state(page)
            reset_audit(page)
            dres = page.evaluate(
                """() => {
                  const w = window.__wavebridge.app.wave, s = window.__wavebridge.app.source;
                  const rowEl = document.querySelector('#wave-labels .wave-row.is-derived');
                  const row = w.rows.find(r => r.id === rowEl.dataset.id);
                  const before = { activeFile: s.activeFile, active: JSON.parse(JSON.stringify(s.active)), open: s.openFiles.slice(),
                    tabs: document.querySelectorAll('#source-tabs .source-tab').length, activeLines: Array.from(document.querySelectorAll('#code-view .code-line.is-active')).map(n => n.dataset.line) };
                  const dt = new DataTransfer();
                  const fire = (el, type) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }); el.dispatchEvent(e); return e.defaultPrevented; };
                  fire(rowEl.querySelector('.row-main'), 'dragstart');
                  const types = Array.from(dt.types);
                  const target = document.querySelector('#code-scroll');
                  const enter = fire(target, 'dragenter');
                  const over = fire(target, 'dragover');
                  const h = document.querySelector('#src-drop-hint');
                  const mid = { cls: document.querySelector('#source-panel').className, hint: h ? h.textContent : null,
                    hintDisplay: h ? getComputedStyle(h).display : null, warn: h ? h.classList.contains('is-warn') : null };
                  const drop = fire(target, 'drop');
                  fire(rowEl.querySelector('.row-main'), 'dragend');
                  return { before, types, enter, over, mid, drop, rowId: rowEl.dataset.id, rowPath: row.sig.path };
                }"""
            )
            page.wait_for_timeout(650)
            after_d = state(page)
            check("H02 dragging a derived row is still a row drag: dragover accepted, panel highlighted, pill reads 「派生信号没有源码位置，无法跳转」 (warn), types include row payload",
                  dres["enter"] is True and dres["over"] is True and "application/x-wavebridge-row" in dres["types"]
                  and "is-src-drop-target" in dres["mid"]["cls"] and dres["mid"]["warn"] is True
                  and dres["mid"]["hintDisplay"] == "flex" and "派生信号没有源码位置，无法跳转" in (dres["mid"]["hint"] or ""),
                  dres["mid"])
            check("H03 derived drop: toast contains 「派生信号没有源码位置」; source does NOT switch / open / close any tab (activeFile, active line, openFiles, tabCount, active code line all unchanged)",
                  any("派生信号没有源码位置" in t for t in after_d["toasts"])
                  and after_d["activeFile"] == before_d["activeFile"] and after_d["active"] == before_d["active"]
                  and after_d["openFiles"] == before_d["openFiles"] and after_d["tabCount"] == before_d["tabCount"]
                  and after_d["activeLines"] == before_d["activeLines"] and after_d["activeFile"] == qsrc["file"]
                  and after_d["active"]["line"] == qsrc["line"],
                  {"toasts": after_d["toasts"], "before": {"f": before_d["activeFile"], "l": before_d["active"]["line"], "open": before_d["openFiles"]},
                   "after": {"f": after_d["activeFile"], "l": after_d["active"]["line"], "open": after_d["openFiles"]}})
            check("H04 after derived drop: highlight removed + pill hidden; lastDragResult = {ok:false, derived:true, reason:'derived', rowId:expr:1}; derived row still in wave.rows",
                  not after_d["hasTarget"] and after_d["hint"]["display"] == "none"
                  and after_d["lastDrag"] and after_d["lastDrag"]["ok"] is False and after_d["lastDrag"]["derived"] is True
                  and after_d["lastDrag"]["reason"] == "derived" and after_d["lastDrag"]["rowId"] == derived["id"]
                  and derived["id"] in after_d["rowIds"] and page.locator("#wave-labels .wave-row.is-derived").count() == 1,
                  {"lastDrag": after_d["lastDrag"], "hasTarget": after_d["hasTarget"]})
            ok_api_derived = page.evaluate("async (id) => await window.__wavebridge.dragWaveRowToSource(id)", derived["id"])
            page.wait_for_timeout(450)
            st_d2 = state(page)
            check("H05 API dragWaveRowToSource(derived id) resolves false, still shows 「派生信号没有源码位置」, source stays on q (activeFile/line unchanged)",
                  ok_api_derived is False and st_d2["activeFile"] == qsrc["file"] and st_d2["active"]["line"] == qsrc["line"]
                  and any("派生信号没有源码位置" in t for t in st_d2["toasts"])
                  and st_d2["lastDrag"] and st_d2["lastDrag"]["reason"] == "derived",
                  {"ret": ok_api_derived, "lastDrag": st_d2["lastDrag"], "toasts": st_d2["toasts"]})

            # =================================================================
            # I. regression: row reorder inside #wave-labels still works, source panel never highlights
            # =================================================================
            print("\n--- I. regression: row reorder inside #wave-labels ---", flush=True)
            before_i = state(page)
            page.evaluate(
                """() => {
                  window.__dragProbe = { srcSeen: false };
                  const p = document.querySelector('#source-panel');
                  new MutationObserver(() => { if (p.classList.contains('is-src-drop-target')) window.__dragProbe.srcSeen = true; })
                    .observe(p, { attributes: true, attributeFilter: ['class'] });
                }"""
            )
            qb = page.evaluate(
                """() => { const q = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]').getBoundingClientRect();
                  const en = document.querySelector('#wave-labels .wave-row[data-path="tb.en"] .row-main').getBoundingClientRect();
                  return { ex: en.x + en.width / 2, ey: en.y + en.height / 2, tx: q.x + 140, ty: q.y + 6 }; }"""
            )
            page.mouse.move(qb["ex"], qb["ey"])
            page.wait_for_timeout(80)
            page.mouse.down()
            page.wait_for_timeout(80)
            page.mouse.move(qb["ex"] + 8, qb["ey"], steps=4)
            page.wait_for_timeout(90)
            page.mouse.move(qb["tx"], qb["ty"], steps=14)
            page.wait_for_timeout(360)
            mid_i = page.evaluate(
                """() => ({ cls: document.querySelector('#source-panel').className,
                  dropBefore: Array.from(document.querySelectorAll('#wave-labels .drop-before')).map(n => n.dataset.path),
                  dropAfter: Array.from(document.querySelectorAll('#wave-labels .drop-after')).map(n => n.dataset.path),
                  dragging: Array.from(document.querySelectorAll('#wave-labels .is-dragging')).map(n => n.dataset.path) })"""
            )
            page.mouse.up()
            page.wait_for_timeout(650)
            after_i = state(page)
            probe = page.evaluate("() => window.__dragProbe.srcSeen")
            print("  reorder:", before_i["rows"], "→", after_i["rows"], "| dragMid:", mid_i, flush=True)
            en_idx = after_i["rows"].index("tb.en")
            q_idx = after_i["rows"].index("tb.dut.q")
            check("I01 row reorder via real mouse drag inside #wave-labels works: tb.en moved ABOVE tb.dut.q (order changed; drop-before indicator shown)",
                  before_i["rows"] != after_i["rows"] and en_idx < q_idx
                  and before_i["rows"].index("tb.en") > before_i["rows"].index("tb.dut.q")
                  and mid_i["dropBefore"] == ["tb.dut.q"] and "tb.en" in mid_i["dragging"],
                  {"before": before_i["rows"], "after": after_i["rows"], "mid": mid_i})
            check("I02 reorder drag never lights up the source panel: MutationObserver saw .is-src-drop-target = false at every moment; panel class clean after",
                  probe is False and "is-src-drop-target" not in after_i["panelCls"]
                  and not after_i["hasTarget"] and after_i["hint"]["display"] == "none",
                  {"srcSeen": probe, "panelCls": after_i["panelCls"]})
            check("I03 reorder leaves the source panel untouched: activeFile/active line unchanged, no tab added/removed, same rows (no rows lost/duplicated)",
                  after_i["activeFile"] == before_i["activeFile"] and after_i["active"] == before_i["active"]
                  and after_i["tabCount"] == before_i["tabCount"] and after_i["openFiles"] == before_i["openFiles"]
                  and sorted(after_i["rows"]) == sorted(before_i["rows"]) and len(after_i["rows"]) == len(before_i["rows"]),
                  {"activeFile": after_i["activeFile"], "tabCount": after_i["tabCount"], "rows": after_i["rows"]})
            check("I04 reorder drag ended cleanly: no .is-dragging, no drop-before/drop-after marks, wave._dragRowId null, lastDragResult untouched by the reorder",
                  after_i["dragging"] == [] and after_i["dropMarks"] == 0 and after_i["dragRowId"] is None
                  and after_i["lastDrag"] == before_i["lastDrag"],
                  {"dragging": after_i["dragging"], "dropMarks": after_i["dropMarks"], "dragRowId": after_i["dragRowId"], "lastDrag": after_i["lastDrag"]})

            # =================================================================
            # J. regression: source token dragged over the source panel is NOT hijacked; token → wave still adds a row
            # =================================================================
            print("\n--- J. regression: source token dragover/drop (not a row drag) ---", flush=True)
            active_j = state(page)
            tok_sel = '#code-view .tok[data-text="busy"]'
            tok_count = page.locator(tok_sel).count()
            row_count_before = len(active_j["rows"])
            jres = page.evaluate(
                """() => {
                  const s = document.querySelector('#code-view .tok[data-text="busy"]');
                  const d = document.querySelector('#wave-plot');
                  if (!s || !d) return { error: 'missing token or plot' };
                  const w = window.__wavebridge.app.wave, src = window.__wavebridge.app.source;
                  const before = { rows: w.rows.length, activeFile: src.activeFile, activeLine: src.active ? src.active.line : null,
                    tabs: document.querySelectorAll('#source-tabs .source-tab').length };
                  const dt = new DataTransfer();
                  const fire = (el, type, extra = {}) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra }); el.dispatchEvent(e); return e.defaultPrevented; };
                  fire(s, 'dragstart');
                  const types = Array.from(dt.types);
                  const payload = dt.getData('application/x-wavebridge-signal');
                  const cs = document.querySelector('#code-scroll'); const r0 = cs.getBoundingClientRect();
                  const px0 = r0.left + 200, py0 = r0.top + 100;
                  const target0 = document.elementFromPoint(px0, py0) || cs;
                  const enter0 = fire(target0, 'dragenter', { clientX: px0, clientY: py0 });
                  const over0 = fire(target0, 'dragover', { clientX: px0, clientY: py0 });
                  const mid0 = { cls: document.querySelector('#source-panel').className,
                    hintDisplay: getComputedStyle(document.querySelector('#src-drop-hint')).display };
                  const dr = d.getBoundingClientRect(); const px = dr.left + dr.width / 2, py = dr.top + dr.height / 2;
                  const target = document.elementFromPoint(px, py) || d;
                  const enter = fire(target, 'dragenter', { clientX: px, clientY: py });
                  const over = fire(target, 'dragover', { clientX: px, clientY: py });
                  const drop = fire(target, 'drop', { clientX: px, clientY: py });
                  fire(s, 'dragend');
                  return { before, types, payload, enter0, over0, mid0, enter, over, drop, target: target ? (target.id || target.className || target.tagName) : null };
                }"""
            )
            page.wait_for_timeout(1300)
            wait_loaded(page)
            after_j = state(page)
            new_rows = [p for p in after_j["rows"] if p not in active_j["rows"]]
            check("J01 source token 'busy' dragstart produces a token payload (application/x-wavebridge-signal), NOT a row payload",
                  tok_count >= 1 and "error" not in jres and "application/x-wavebridge-signal" in (jres.get("types") or [])
                  and "application/x-wavebridge-row" not in (jres.get("types") or []) and bool(jres.get("payload")),
                  {"tok_count": tok_count, "types": jres.get("types"), "payload": (jres.get("payload") or "")[:120]})
            check("J02 token dragover over #code-scroll is NOT intercepted by the source-drop handler: defaultPrevented=false, no .is-src-drop-target, hint stays display:none",
                  jres.get("enter0") is False and jres.get("over0") is False
                  and "is-src-drop-target" not in jres["mid0"]["cls"] and jres["mid0"]["hintDisplay"] == "none",
                  jres.get("mid0"))
            check("J03 token dropped on the wave plot STILL adds a signal (1 new row ending in busy; wave accepted the drop; source panel untouched)",
                  "error" not in jres and jres.get("drop") is True and len(after_j["rows"]) == row_count_before + 1
                  and len(new_rows) == 1 and new_rows[0].endswith("busy")
                  and after_j["activeFile"] == active_j["activeFile"] and after_j["active"]["line"] == active_j["active"]["line"]
                  and after_j["tabCount"] == active_j["tabCount"],
                  {"newRows": new_rows, "rowsBefore": row_count_before, "rowsAfter": len(after_j["rows"]), "target": jres.get("target")})
            check("J04 token drag did not leave any source-drop state behind: panel class clean, hint hidden, no .is-dragging in #wave-labels",
                  not after_j["hasTarget"] and after_j["hint"]["display"] == "none" and after_j["dragging"] == []
                  and after_j["dropMarks"] == 0,
                  {"cls": after_j["panelCls"], "hint": after_j["hint"]["display"], "dragging": after_j["dragging"]})

            # =================================================================
            # K. fallback: empty DataTransfer, rely on wave._dragRowId; bad-id / API path
            # =================================================================
            print("\n--- K. fallback: wave._dragRowId with an empty DataTransfer ---", flush=True)
            ok_pre = page.evaluate("async (id) => await window.__wavebridge.dragWaveRowToSource(id)", clk_row["id"])
            page.wait_for_timeout(300)
            pre_k = state(page)
            kres = page.evaluate(
                """(qid) => {
                  const w = window.__wavebridge.app.wave;
                  const before = { activeFile: window.__wavebridge.app.source.activeFile, rowId: w._dragRowId };
                  w._dragRowId = qid;   // simulate wave.js's own drag state with an unreadable payload
                  const dt = new DataTransfer();
                  const fire = (el, type) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }); el.dispatchEvent(e); return e.defaultPrevented; };
                  const target = document.querySelector('#code-scroll');
                  const types = Array.from(dt.types);
                  const enter = fire(target, 'dragenter');
                  const over = fire(target, 'dragover');
                  const h = document.querySelector('#src-drop-hint');
                  const mid = { cls: document.querySelector('#source-panel').className, hint: h ? h.textContent : null, hintDisplay: h ? getComputedStyle(h).display : null };
                  const drop = fire(target, 'drop');
                  return { before, types, enter, over, mid, drop };
                }""",
                q_row["id"],
            )
            reached = wait_until(page, WAIT_ACTIVE, {"file": qsrc["file"], "line": qsrc["line"]})
            page.evaluate(
                """() => { const w = window.__wavebridge.app.wave; w._dragRowId = null;
                  const r = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]');
                  if (r) r.dispatchEvent(new Event('dragend', { bubbles: true })); }"""
            )
            page.wait_for_timeout(250)
            st_k = state(page)
            check("K01 fallback works: with an EMPTY DataTransfer (no types/getData) and only wave._dragRowId set, dragover highlights + pill shows q src, drop jumps to q",
                  ok_pre is True and pre_k["activeFile"] == clksrc["file"]
                  and kres["types"] == [] and kres["enter"] is True and kres["over"] is True
                  and "is-src-drop-target" in kres["mid"]["cls"] and kres["mid"]["hintDisplay"] == "flex"
                  and ("松开跳转到 " + qsrc["file"] + ":" + str(qsrc["line"])) in (kres["mid"]["hint"] or "")
                  and reached and active_is(st_k, qsrc) and st_k["lastDrag"]["rowId"] == q_row["id"],
                  {"before": kres["before"], "mid": kres["mid"], "active": st_k["active"], "lastDrag": st_k["lastDrag"]})
            check("K02 after the fallback drop + synthetic dragend: highlight off, hint hidden, wave._dragRowId null, no drag marks, active tab counter.v only 2 tabs total",
                  not st_k["hasTarget"] and st_k["hint"]["display"] == "none" and st_k["dragRowId"] is None
                  and st_k["dropMarks"] == 0 and st_k["tabCount"] == 2 and st_k["tab"]["file"] == qsrc["file"]
                  and st_k["activeLines"] == [str(qsrc["line"])],
                  {"hasTarget": st_k["hasTarget"], "dragRowId": st_k["dragRowId"], "tab": st_k["tab"]})
            check("K03 no success toast was raised on drag jumps (only flash/active line); after the invalid-id test earlier the source still shows the q declaration",
                  not any(("已跳转" in t) or ("派生信号" in t) or ("没有找到" in t) or ("没有源码位置" in t) for t in st_k["toasts"])
                  and st_k["activeFile"] == qsrc["file"] and st_k["active"]["line"] == qsrc["line"]
                  and st_k["activeLines"] == [str(qsrc["line"])],
                  {"toasts": st_k["toasts"], "active": st_k["active"]})

            # =================================================================
            # L. bit row (row.isBit) uses the parent's src: expand q, drag a bit row → q declaration
            # =================================================================
            print("\n--- L. bit row (row.isBit) drag → parent declaration ---", flush=True)
            ok_pre_l = page.evaluate("async (id) => await window.__wavebridge.dragWaveRowToSource(id)", clk_row["id"])
            page.wait_for_timeout(250)
            pre_l = state(page)
            toggle = page.locator("#wave-labels .wave-row[data-path='tb.dut.q'] .row-bits-toggle").first
            toggle.click()
            page.wait_for_timeout(600)
            wait_loaded(page)
            bit = page.evaluate(
                """(qid) => { const w = window.__wavebridge.app.wave;
                  const r = w.rows.find(r => r.isBit && r.bitOf === qid);
                  if (!r) return null;
                  return { id: r.id, path: r.sig.path, name: r.sig.name, src: r.sig.src ? JSON.parse(JSON.stringify(r.sig.src)) : null, isBit: !!r.isBit, bitOf: r.bitOf }; }""",
                q_row["id"],
            )
            info["bit"] = bit
            check("L01 expanding tb.dut.q creates bit rows (row.isBit=true) that inherit the parent's sig.src (same file/line/col as tb.dut.q)",
                  ok_pre_l is True and pre_l["activeFile"] == clksrc["file"] and bool(bit)
                  and bit["isBit"] and bit["bitOf"] == q_row["id"] and "tb.dut.q[" in bit["path"]
                  and bit["src"] and bit["src"].get("file") == qsrc["file"] and bit["src"].get("line") == qsrc["line"]
                  and bit["src"].get("col") == qsrc.get("col"),
                  bit)
            reset_audit(page)
            cs = elem_center(page, "#code-scroll")
            mouse_drag_start_to(page, bit["path"], cs, sub=".row-main")
            st_l = state(page)
            hover_ok = (st_l["hasTarget"] and st_l["hint"]["display"] != "none"
                        and ("松开跳转到 " + qsrc["file"] + ":" + str(qsrc["line"])) in st_l["hint"]["text"]
                        and bit["path"] in st_l["dragging"])
            mouse_release(page, 100)
            reached = wait_until(page, WAIT_ACTIVE, {"file": qsrc["file"], "line": qsrc["line"]})
            end_l = state(page)
            check("L02 real mouse drag of a bit row (tb.dut.q[0], row.isBit) to #code-scroll: hover pill points at the PARENT declaration, drop jumps to rtl/counter.v:<q line>",
                  hover_ok and reached and active_is(end_l, qsrc) and line_has_word(end_l["activeLine"]["text"], "q")
                  and end_l["lastDrag"] and end_l["lastDrag"]["rowId"] == bit["id"] and end_l["lastDrag"]["path"] == bit["path"]
                  and end_l["lastDrag"]["ok"] is True and end_l["lastDrag"]["derived"] is False,
                  {"hover": {"hint": st_l["hint"]["text"] if st_l["hint"] else None, "dragging": st_l["dragging"], "hasTarget": st_l["hasTarget"]},
                   "active": end_l["active"], "lastDrag": end_l["lastDrag"]})

            # =================================================================
            # M. screenshots, console/page errors, final sanity
            # =================================================================
            print("\n--- M. screenshots / console / page errors ---", flush=True)
            if shots_dir:
                info["shot_info"] = shot_info
                for nm, want in (("81-wave-drag-source.png", True), ("82-wave-drag-hover.png", True)):
                    found = next((x for x in shot_info if x[0] == nm), None)
                    check("M-%s screenshot %s written, >20 KB, 1600×960 (docs/screenshots)" % ("01" if nm.startswith("81") else "02", nm),
                          bool(found) and found[1] and found[2] > 20000 and found[3] == (1600, 960),
                          found)
            else:
                check("M01 screenshots skipped because --shots '' was passed", True, "shots disabled")

            st_end = state(page)
            check("M03 no page errors (uncaught exceptions) during the whole run",
                  page_errors == [], page_errors[:5])
            check("M04 no console errors (favicon 404 / known /api/arrays 404 ignored)",
                  console_errors == [], console_errors[:5])
            check("M05 final sanity: source panel clean (no hover class, hint hidden, 2 tabs), active line = q declaration, wave still has the original 4 rows + derived + busy + q bits",
                  not st_end["hasTarget"] and st_end["hint"]["display"] == "none" and st_end["tabCount"] == 2
                  and st_end["activeFile"] == qsrc["file"] and st_end["active"]["line"] == qsrc["line"]
                  and all(p in st_end["rows"] for p in PATHS + [derived["id"], new_rows[0]])
                  and any(r.get("isBit") for r in page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => ({isBit: !!r.isBit}))")),
                  {"active": st_end["active"], "tabCount": st_end["tabCount"], "rows": st_end["rows"], "hasTarget": st_end["hasTarget"]})

        finally:
            browser.close()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": elapsed,
        "url": base,
        "viewport": {"width": 1600, "height": 960},
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "checks": results,
        "info": info,
        "console_errors": console_errors,
        "known_pending_console": known_console,
        "page_errors": page_errors,
        "screenshots": shot_files,
        "shot_info": shot_info,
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
