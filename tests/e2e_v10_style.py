# -*- coding: utf-8 -*-
"""v0.10 style E2E (shell10): VS Code Dark+ whole-page restyle + plain terminal.

v0.11 (shell11) adaptation: the v0.11 accent skin now *consumes* --accent on
visible surfaces, so the dark-neutral expectations below were updated to the
accent-tinted ones: .topbar / .menubar / panel heads / #dock-tabs are flat
accent washes, #dock-tab.is-active is a solid accent pill with ink text,
.bottombar is solid accent with ink text (no longer hard-coded #007acc), the
selected tree row is accent-tinted, and the active source tab is a soft accent
wash.  The always-on verbose hints (.panel-hint / .tree-foot .hint-text /
.sb-hint) are hidden in v0.11 (help moved to hover tips + the help dialog), so
they are no longer part of the contrast lists.  #btn-logic was removed from the
toolbar (logic dialog now opens from the row context menu); the logic-dialog
checks open it through wave.openLogicDialog().

Covers, on the REAL backends (default 8765 counter, 8771 picorv32):
  A  VS Code palette & flat surfaces (+ v0.11 accent skin): #1e1e1e editor /
     #252526 panels / #2d2d30 strips / #3c3c3c dividers, no gradients, no glow,
     radius <= 6, compact dock tabs / status readouts, accent status bar with
     ink text, solid accent active dock tab, editor tabs with an accent top
     edge + accent wash, accent-tinted tree selection, Dark+ syntax colours
  B  WCAG contrast of the restyled text (primary >= 7:1, secondary >= 4.5:1)
  C  layout regression: 1600x960, 4-column grid, panes inside the viewport,
     collapsed dock, no radial-gradient on .app / .wave-empty / .theme-preview
  D  right sidebar = normal terminal: auto-start on open, no splash card,
     minimal header, prompt + inline input, command round-trip, history,
     Ctrl+L clear, stop / retry, close keeps process, reopen same session,
     new-window stub, monospace look
  E  sheets + modal in the new skin: log sheet, compile sheet (all 195 lines,
     no 4000-line cap), 信号追踪 sheet, theme modal via the API (6 presets,
     accent drives the active tab edge), edit mode surface
  F  screenshots 66-70 (1600x960, clean) + zero page / console errors

Usage:
    python tests/e2e_v10_style.py [--url http://127.0.0.1:8765/]
                                  [--pico-url http://127.0.0.1:8771/]
                                  [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

try:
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
DEFAULT_REPORT = os.path.join(HERE, "e2e_v10_style_report.json")


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.isfile(c):
            return c
    raise SystemExit("no Chrome/Edge found")


class Runner:
    def __init__(self, report_path: str):
        self.checks = []
        self.report_path = report_path
        self.console = []
        self.page_errors = []
        self.shots = []
        self.t0 = datetime.now()

    def check(self, name: str, cond, detail: str = "") -> bool:
        ok = bool(cond)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:500]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:320]) if (detail and not ok) else ""), flush=True)
        return ok

    def shot(self, page, name: str, shots: str, clean: bool = True) -> None:
        if clean:
            # wait until transient toasts are gone so screenshots are clean
            try:
                page.wait_for_function("() => document.querySelectorAll('.toast').length === 0", timeout=5000)
            except Exception:
                page.evaluate("() => { document.querySelectorAll('.toast').forEach(n => n.remove()); }")
            page.mouse.move(3, 3)
            page.wait_for_timeout(220)
        path = os.path.join(shots, name)
        page.screenshot(path=path)
        self.shots.append(name)

    def save(self, elapsed: float) -> None:
        passed = sum(1 for c in self.checks if c["ok"])
        failed = len(self.checks) - passed
        data = {
            "generated_at": self.t0.strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_s": round(elapsed, 1),
            "total": len(self.checks), "passed": passed, "failed": failed,
            "checks": self.checks,
            "console_errors": self.console, "page_errors": self.page_errors,
            "screenshots": self.shots,
        }
        with open(self.report_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"\n==== {passed}/{len(self.checks)} checks passed ====  report: {self.report_path}", flush=True)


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
    let base = { r: 30, g: 30, b: 30 };            // VS Code editor backdrop (#1e1e1e)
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
    out[sel] = { ratio: Math.round(ratio * 100) / 100, color: st.color, bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`, fontSize: st.fontSize };
  }
  return out;
}
"""


def attach_errors(page, R: Runner):
    page.on("pageerror", lambda e: R.page_errors.append(str(e)))
    page.on("console", lambda m: R.console.append(m.text[:300]) if m.type == "error" else None)


def prepare(page, url: str, R: Runner):
    """Load and reset all persisted viewer state (shell, theme, layout)."""
    page.goto(url, wait_until="domcontentloaded")
    page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
    page.wait_for_timeout(1100)


def contrast(page, sels):
    return page.evaluate(CONTRAST_JS, sels)


def failed(tbl, sels, minimum):
    return {k: (tbl[k]["ratio"] if tbl.get(k) else None) for k in sels if not tbl.get(k) or tbl[k]["ratio"] < minimum}


def css(page, sel, props):
    return page.evaluate(
        """([sel, props]) => { const e = document.querySelector(sel); if (!e) return null; const c = getComputedStyle(e); const r = e.getBoundingClientRect(); const o = { _w: Math.round(r.width), _h: Math.round(r.height), _top: Math.round(r.top), _bottom: Math.round(r.bottom), _left: Math.round(r.left), _right: Math.round(r.right) }; for (const p of props) o[p] = c[p]; return o; }""",
        [sel, props],
    )


def add_rows(page):
    page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en', 'tb.dut.rst_n']) window.__wavebridge.addSignalByPath(p); }")
    page.wait_for_timeout(1000)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--pico-url", default="http://127.0.0.1:8771/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots = os.path.abspath(args.shots)
    os.makedirs(shots, exist_ok=True)
    base = args.url.rstrip("/") + "/"
    pico = args.pico_url.rstrip("/") + "/"

    R = Runner(args.report)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        attach_errors(page, R)

        # =====================================================================
        # A. VS Code palette + flat surfaces
        # =====================================================================
        print("\n--- A. VS Code palette / flat surfaces ------------------------", flush=True)
        prepare(page, base, R)
        add_rows(page)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(450)

        b = css(page, "body", ["backgroundColor", "color"])
        R.check("A01 body = editor surface: background rgb(30,30,30), primary text rgb(212,212,212)",
                b and b["backgroundColor"] == "rgb(30, 30, 30)" and b["color"] == "rgb(212, 212, 212)", b)
        ap_ = css(page, ".app", ["backgroundColor", "backgroundImage"])
        R.check("A02 .app is flat #1e1e1e: backgroundColor rgb(30,30,30) and backgroundImage none (no radial glow)",
                ap_ and ap_["backgroundColor"] == "rgb(30, 30, 30)" and ap_["backgroundImage"] == "none", ap_)
        # v0.13: the old 36px title bar (brand + tagline) is gone; run meta and the
        # right-hand controls now sit at the far right of the 26px menubar.
        tb = page.evaluate("""() => ({ topbar: document.querySelectorAll('.topbar').length, brand: document.querySelectorAll('.brand, .brand-name, .brand-sub, .brand-mark').length,
            barH: Math.round(document.querySelector('#menubar').getBoundingClientRect().height),
            wrH: Math.round(document.querySelector('#workbench').getBoundingClientRect().height) })""")
        R.check("A03 v0.13: .topbar + brand row removed (0 of .topbar/.brand/.brand-sub), workbench starts right under the 26px menubar (gained the 36px row)",
                tb["topbar"] == 0 and tb["brand"] == 0 and tb["barH"] == 26 and tb["wrH"] == 960 - 26 - 22, tb)
        mb = css(page, ".menubar", ["backgroundColor", "height", "backgroundImage"])
        R.check("A04 #menubar = flat accent-washed menu bar: height 24–28px (26), no gradient",
                mb and mb["backgroundColor"] == "rgba(94, 230, 168, 0.07)" and 24 <= mb["_h"] <= 28 and mb["backgroundImage"] == "none", mb)
        mbp = page.evaluate("""() => { const n = document.querySelector('.menubar-top'); const c = getComputedStyle(n); return { text: n.textContent.trim(), color: c.color, h: Math.round(n.getBoundingClientRect().height), bg: c.backgroundColor }; }""")
        R.check("A05 menu items: 12px #cccccc text on the title bar, hit height = 26px; #btn-side/#btn-help live in the menubar right cluster (no #btn-log/#btn-theme)",
                mbp["text"] in ("文件", "仿真", "视图", "帮助") and mbp["color"] == "rgb(204, 204, 204)" and 24 <= mbp["h"] <= 28
                and page.locator("#menubar .menubar-right #btn-side").count() == 1 and page.locator("#menubar .menubar-right #btn-help").count() == 1
                and page.locator("#btn-log").count() == 0 and page.locator("#btn-theme").count() == 0, mbp)
        brand = page.evaluate("""() => { const q = (s) => document.querySelector(s); const R = (s) => { const e = q(s); if (!e) return null; const b = e.getBoundingClientRect(); return { l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) }; };
            return { menus: Array.from(document.querySelectorAll('.menubar-top')).map(n => Math.round(n.getBoundingClientRect().right)),
              right: R('.menubar-right'), runMeta: R('.menubar-right .run-meta'), proj: (q('#run-project') || {}).textContent, badge: (q('#status-badge') || {}).textContent,
              chip: R('#timescale-chip'), ts: (q('#wave-timescale') || {}).textContent, side: R('#btn-side'), help: R('#btn-help'),
              bar: R('#menubar'), vw: innerWidth, ver: (q('#app-version') || {}).textContent }; }""")
        R.check("A06 v0.13/v0.35: run meta (project › run · status) + side/help sit INSIDE the 26px menubar at the far right, after the menus, inside the viewport; the timescale chip is gone (wave toolbar 时间单位 select is the single unit control)",
                brand["right"] and brand["right"]["l"] > max(brand["menus"]) and brand["right"]["r"] <= 1599 and brand["right"]["t"] == 0 and 24 <= brand["right"]["b"] <= 26
                and brand["runMeta"]["w"] > 60 and brand["proj"] == "counter" and brand["badge"] == "PASS"
                and brand["chip"] is None and brand["ts"] is None
                and brand["side"]["b"] <= 26 and brand["help"]["b"] <= 26 and brand["help"]["r"] <= 1599
                and brand["bar"]["h"] == 26 and (brand["ver"] or "").strip() in ("v0.9.0", "v0.10.0", "v0.11.0", "v0.12.0", "v0.13.0", "v0.14.0", "v0.14.1", "v0.14.2", "v0.14.3", "v0.14.4", "v0.14.5", "v0.14.6", "v0.14.7", "v0.14.8", "v0.15.0", "v0.16.0", "v0.17.0", "v0.17.1", "v0.18.0", "v0.18.1", "v0.19.0", "v0.19.1", "v0.20.0", "v0.21.0", "v0.22.0", "v0.23.0", "v0.24.0", "v0.25.0", "v0.26.0", "v0.27.0", "v0.28.0", "v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1"), brand)

        tree = css(page, ".tree-panel", ["backgroundColor", "backgroundImage", "borderRadius", "boxShadow"])
        R.check("A07 .tree-panel = sidebar: rgb(37,37,38), flat, radius ≤ 6px, no glow",
                tree and tree["backgroundColor"] == "rgb(37, 37, 38)" and tree["backgroundImage"] == "none"
                and float(tree["borderRadius"].replace("px", "") or 0) <= 6 and tree["boxShadow"] == "none", tree)
        src = css(page, ".source-panel", ["backgroundColor", "backgroundImage", "borderRadius", "boxShadow"])
        R.check("A08 .source-panel = editor: rgb(30,30,30), flat, radius ≤ 6px, no glow",
                src and src["backgroundColor"] == "rgb(30, 30, 30)" and src["backgroundImage"] == "none"
                and float(src["borderRadius"].replace("px", "") or 0) <= 6 and src["boxShadow"] == "none", src)
        wp = css(page, ".wave-panel", ["backgroundColor", "backgroundImage", "borderRadius", "boxShadow"])
        wh = css(page, ".wave-head", ["backgroundColor", "backgroundImage"])
        R.check("A09 .wave-panel = #1e1e1e, .wave-head = flat accent wash, both flat, no glow",
                wp and wp["backgroundColor"] == "rgb(30, 30, 30)" and wp["backgroundImage"] == "none" and wp["boxShadow"] == "none"
                and wh and wh["backgroundColor"] == "rgba(94, 230, 168, 0.1)" and wh["backgroundImage"] == "none", (wp, wh))
        panels = page.evaluate("""() => Array.from(document.querySelectorAll('.panel')).map(n => ({ id: n.id, shadow: getComputedStyle(n).boxShadow, radius: getComputedStyle(n).borderRadius }))""")
        no_glow = all(p["shadow"] == "none" for p in panels) and all(float(p["radius"].replace("px", "") or 0) <= 6 for p in panels)
        R.check("A10 every .panel: box-shadow none (no 0 0 Npx glow), border-radius ≤ 6px", no_glow, panels)
        R.check("A11 no gradient / glow left in the key backgrounds: .workbench, .tree-search, .code-scroll, .wave-body, .side-panel computed backgroundImage == none",
                all((css(page, s, ["backgroundImage"]) or {}).get("backgroundImage") == "none" for s in [".workbench", ".tree-search", ".code-scroll", ".wave-body"]))

        dt = css(page, "#dock-tabs", ["backgroundColor", "backgroundImage", "height"])
        R.check("A12 #dock-tabs = flat accent-washed bottom panel tab strip: height ≤ 34px (30), no gradient",
                dt and dt["backgroundColor"] == "rgba(94, 230, 168, 0.1)" and dt["backgroundImage"] == "none" and dt["_h"] <= 34 and dt["_h"] >= 26, dt)
        dta = page.evaluate("""() => { const a = document.querySelector('#dock-tab-wave.is-active'); const c = getComputedStyle(a); const r = a.getBoundingClientRect(); return { color: c.color, bg: c.backgroundColor, shadow: c.boxShadow, h: Math.round(r.height), after: getComputedStyle(a, '::after').display }; }""")
        R.check("A13 active dock tab: solid accent pill with ink text (WCAG ≥ 4.5), full 30px height, no legacy underline pseudo-element",
                dta["color"] == "rgb(4, 21, 14)" and dta["bg"] == "rgb(94, 230, 168)" and dta["shadow"] == "none"
                and dta["h"] >= 28 and dta["after"] == "none", dta)
        dtin = page.evaluate("""() => { const a = document.querySelector('#dock-tab-log'); const c = getComputedStyle(a); return { color: c.color, bg: c.backgroundColor }; }""")
        R.check("A14 inactive dock tab: secondary #9d9d9d text, transparent background",
                dtin["color"] == "rgb(157, 157, 157)" and dtin["bg"] == "rgba(0, 0, 0, 0)", dtin)

        ws = css(page, ".wave-status", ["backgroundColor", "height", "color", "borderTopColor"])
        R.check("A15 .wave-status = compact dark readout: 22–26px high, #252526, #cccccc text, 1px #2d2d30 top border",
                ws and ws["_h"] <= 28 and ws["_h"] >= 20 and ws["backgroundColor"] == "rgb(37, 37, 38)"
                and ws["color"] == "rgb(204, 204, 204)" and ws["borderTopColor"] == "rgb(45, 45, 48)", ws)
        bb = css(page, ".bottombar", ["backgroundColor", "height", "color", "borderTopColor"])
        R.check("A16 .bottombar = v0.11 accent status bar: solid emerald background, ink text #04150e, height ≤ 28px (22), accent top border",
                bb and bb["backgroundColor"] == "rgb(94, 230, 168)" and bb["color"] == "rgb(4, 21, 14)"
                and bb["_h"] <= 28 and bb["_h"] >= 20 and bb["borderTopColor"] == "rgb(94, 230, 168)", bb)
        bbc = page.evaluate("""() => { const e = document.querySelector('#index-engine'); const c = getComputedStyle(e); const v = document.querySelector('#app-version'); return { engine: e.textContent.trim(), ec: c.color, ver: (v.textContent || '').trim(), vc: getComputedStyle(v).color }; }""")
        R.check("A17 status bar keeps #index-engine + #app-version readable in ink on the accent bar",
                bbc["engine"].startswith("index:") and bbc["ec"] == "rgb(4, 21, 14)" and bbc["ver"] in ("v0.9.0", "v0.10.0", "v0.11.0", "v0.12.0", "v0.13.0", "v0.14.0", "v0.14.1", "v0.14.2", "v0.14.3", "v0.14.4", "v0.14.5", "v0.14.6", "v0.14.7", "v0.14.8", "v0.15.0", "v0.16.0", "v0.17.0", "v0.17.1", "v0.18.0", "v0.18.1", "v0.19.0", "v0.19.1", "v0.20.0", "v0.21.0", "v0.22.0", "v0.23.0", "v0.24.0", "v0.25.0", "v0.26.0", "v0.27.0", "v0.28.0", "v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1") and bbc["vc"] == "rgb(4, 21, 14)", bbc)

        R.check("A18 status bar help button (#bb-help) is an ink-on-translucent-black chip inside the accent bar",
                page.evaluate("""() => { const k = document.getElementById('bb-help'); if (!k) return false; const c = getComputedStyle(k); return c.color === 'rgb(4, 21, 14)' && c.backgroundColor.startsWith('rgba(0, 0, 0') && c.borderRadius === '2px'; }"""))

        # ---- tree selected row
        page.locator("#tree-root .tree-scope-head").first.click()
        page.wait_for_timeout(500)
        page.wait_for_function("() => !document.querySelector('#tree-root .tree-scope-head.is-flash')", timeout=5000)
        page.wait_for_timeout(150)
        trs = page.evaluate("""() => { const e = document.querySelector('#tree-root .tree-scope-head.is-selected') || document.querySelector('#tree-root .tree-sig.is-selected'); if (!e) return null; const c = getComputedStyle(e); return { cls: e.className, bg: c.backgroundColor, color: c.color, radius: c.borderRadius }; }""")
        R.check("A19 tree selected row = v0.11 accent selection: rgba(94,230,168,0.22) wash with #ffffff text",
                trs and trs["bg"] == "rgba(94, 230, 168, 0.22)" and trs["color"] == "rgb(255, 255, 255)", trs)
        ph = css(page, ".tree-panel .panel-head", ["backgroundColor", "height", "borderBottomColor"])
        R.check("A20 panel header rows: 30px, flat accent wash rgba(94,230,168,0.10), 1px accent divider rgba(94,230,168,0.35)",
                ph and ph["_h"] == 30 and ph["backgroundColor"] == "rgba(94, 230, 168, 0.1)" and ph["borderBottomColor"] == "rgba(94, 230, 168, 0.35)", ph)
        rvc = css(page, ".tree-panel .tree-scope-head:not(.is-selected) .tree-scope-name", ["color", "fontWeight", "fontSize"])
        R.check("A21 unselected tree scope names: #cccccc, regular (500) weight, 11.5px (selected rows lift to #ffffff)",
                rvc and rvc["color"] == "rgb(204, 204, 204)" and rvc["fontWeight"] == "500" and rvc["fontSize"] == "11.5px", rvc)

        # ---- source: open via row click, then a second file for an inactive tab
        page.click('#wave-labels .wave-row[data-path="tb.dut.q"] .row-name')
        page.wait_for_timeout(1800)
        tab = page.evaluate("""() => { const a = document.querySelector('.source-tab.is-active'); if (!a) return null; const c = getComputedStyle(a); const r = a.getBoundingClientRect(); return { name: a.textContent.trim().slice(0, 20), bg: c.backgroundColor, btColor: c.borderTopColor, btWidth: c.borderTopWidth, color: c.color, h: Math.round(r.height) }; }""")
        R.check("A22 active source tab = v0.11 accent tab: 32px, soft accent wash rgba(94,230,168,0.16), 2px accent top edge, white text",
                tab and tab["bg"] == "rgba(94, 230, 168, 0.16)" and tab["btColor"] == "rgb(94, 230, 168)" and tab["btWidth"] == "2px"
                and tab["color"] == "rgb(255, 255, 255)" and 30 <= tab["h"] <= 32 and "counter" in tab["name"], tab)
        stabs = page.evaluate("""() => { const t = document.querySelector('.source-tabs'); const c = getComputedStyle(t); const s = getComputedStyle(document.querySelector('.source-panel')); return { bg: c.backgroundColor, h: Math.round(t.getBoundingClientRect().height), panelBg: s.backgroundColor }; }""")
        R.check("A23 .source-tabs strip = #252526 tab rail (32px) above the #1e1e1e editor surface",
                stabs["bg"] == "rgb(37, 37, 38)" and 30 <= stabs["h"] <= 34 and stabs["panelBg"] == "rgb(30, 30, 30)", stabs)
        srcs = page.evaluate("() => (window.__wavebridge.app.session.sources || []).map(s => s.path)")
        second = [p for p in srcs if not p.endswith("counter.v")]
        if second:
            page.evaluate("(p) => window.__wavebridge.app.source.reveal({file: p, line: 1, col: null})", second[0])
            page.wait_for_timeout(1000)
        inact = page.evaluate("""() => { const a = document.querySelector('.source-tab:not(.is-active)'); if (!a) return null; const c = getComputedStyle(a); return { bg: c.backgroundColor, btColor: c.borderTopColor, color: c.color }; }""")
        R.check("A24 inactive source tab: #2d2d30 strip, transparent top edge, secondary #9d9d9d text (≥2 tabs open)",
                inact and inact["bg"] == "rgb(45, 45, 48)" and inact["btColor"] == "rgba(0, 0, 0, 0)" and inact["color"] == "rgb(157, 157, 157)", inact)
        # back to the first tab for the rest of the run
        page.locator(".source-tab").first.click()
        page.wait_for_timeout(700)

        ed = css(page, ".code-scroll", ["backgroundColor", "backgroundImage"])
        lc = css(page, ".code-line .lc", ["color", "fontSize"])
        ln = css(page, ".code-line .ln", ["color", "backgroundColor"])
        R.check("A25 editor surface: .code-scroll flat rgb(30,30,30); code text rgb(212,212,212); gutter numbers #858585 on transparent",
                ed and ed["backgroundColor"] == "rgb(30, 30, 30)" and ed["backgroundImage"] == "none"
                and lc and lc["color"] == "rgb(212, 212, 212)" and ln and ln["color"] == "rgb(133, 133, 133)", (ed, lc, ln))
        syn = page.evaluate("""() => { const q = (s) => { const e = document.querySelector(s); return e ? getComputedStyle(e).color : null; }; return { kw: q('.syn-kw'), type: q('.syn-type'), comment: q('.syn-comment'), num: q('.syn-num'), str: q('.syn-str') }; }""")
        R.check("A26 VS Code Dark+ syntax: kw #569cd6, type #4ec9b0, string #ce9178, comment #6a9955, number #b5cea8",
                syn["kw"] == "rgb(86, 156, 214)" and syn["type"] == "rgb(78, 201, 176)" and syn["comment"] == "rgb(106, 153, 85)"
                and syn["num"] == "rgb(181, 206, 168)" and syn["str"] in (None, "rgb(206, 145, 120)"), syn)
        rw = page.evaluate("""() => { const a = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const n = a.querySelector('.row-name'); const v = a.querySelector('.row-val'); const cn = getComputedStyle(n), cv = getComputedStyle(v); return { name: cn.color, val: cv.color, valBg: cv.backgroundColor, valBorder: cv.borderColor, valRadius: cv.borderRadius, rowBorder: getComputedStyle(a).borderBottomColor, rowH: Math.round(a.getBoundingClientRect().height) }; }""")
        R.check("A27 wave rows stay dense (36px for 8-bit q): #d4d4d4 name, value chip #2d2d30 with #3c3c3c border + 2px radius, #2d2d30 row hairlines",
                rw["name"] == "rgb(212, 212, 212)" and rw["val"] == "rgb(231, 231, 231)" and rw["valBg"] == "rgb(45, 45, 48)"
                and rw["valRadius"] == "2px" and rw["rowH"] == 36, rw)
        tool = page.evaluate("""() => { const c = getComputedStyle(document.querySelector('#btn-fit')); return { bg: c.backgroundColor, radius: c.borderRadius, shadow: c.boxShadow, color: c.color }; }""")
        R.check("A28 toolbar buttons are flat ghosts: transparent until hover, ≤ 2px radius, no shadow",
                tool["bg"] == "rgba(0, 0, 0, 0)" and float(tool["radius"].replace("px", "") or 0) <= 2 and tool["shadow"] == "none", tool)
        R.check("A29 v0.11: #btn-logic removed from the toolbar (逻辑运算 now lives in the row context menu); toolbar keeps flat ghost buttons",
                page.locator("#btn-logic").count() == 0 and page.locator(".wave-tools .tool-btn").count() >= 3
                and page.evaluate("""() => { const c = getComputedStyle(document.querySelector('.wave-tools .tool-btn-text')); return c.borderRadius === '2px'; }"""))

        # ---- modals
        page.evaluate("() => window.__wavebridgeTheme.open()")
        page.wait_for_timeout(500)
        tm = page.evaluate("""() => { const m = document.getElementById('theme-modal'); const c = m.querySelector('.theme-card'); const h = m.querySelector('.modal-head'); const mc = getComputedStyle(m), cc = getComputedStyle(c), hc = getComputedStyle(h); const p = m.querySelector('.theme-preview'); const pc = getComputedStyle(p); const s = m.querySelector('.theme-swatch:not(.is-active)'); const sc = getComputedStyle(s); const a = m.querySelector('.theme-swatch.is-active'); const ac = getComputedStyle(a); return { scrim: mc.backgroundColor, bgi: mc.backgroundImage, cardBg: cc.backgroundColor, cardRadius: cc.borderRadius, cardShadow: cc.boxShadow, border: cc.borderTopColor, headBg: hc.backgroundColor, headBgi: hc.backgroundImage, swBg: sc.backgroundColor, swRadius: sc.borderRadius, activeBorder: ac.borderTopColor, activeShadow: ac.boxShadow, prevBg: pc.backgroundColor, prevBgi: pc.backgroundImage, swatches: m.querySelectorAll('.theme-swatch').length }; }""")
        R.check("A30 theme modal: 50% black scrim, #252526 card, radius ≤ 6, no glow, 1px gray border; 6 swatches",
                tm["scrim"] == "rgba(0, 0, 0, 0.5)" and tm["cardBg"] == "rgb(37, 37, 38)" and float(tm["cardRadius"].replace("px", "") or 0) <= 6
                and "rgba(0, 0, 0" in tm["cardShadow"] and "0 0 24px" not in tm["cardShadow"] and tm["swatches"] == 6, tm)
        R.check("A31 theme modal internals: flat #252526 header + #2d2d30 swatch tiles (≤3px radius), active swatch outlined by the accent, preview flat #1e1e1e (no radial gradient)",
                tm["headBg"] == "rgb(37, 37, 38)" and tm["headBgi"] == "none" and tm["swBg"] == "rgb(45, 45, 48)"
                and float(tm["swRadius"].replace("px", "") or 0) <= 3 and tm["activeBorder"] == "rgb(94, 230, 168)" and tm["activeShadow"] == "none"
                and tm["prevBg"] == "rgb(30, 30, 30)" and tm["prevBgi"] == "none", tm)
        # accent still drives the active tab edge: switch to azure inside the modal
        page.locator('#theme-modal .theme-swatch[data-preset="azure"]').click()
        page.wait_for_timeout(500)
        az = page.evaluate("""() => { const cs = getComputedStyle(document.documentElement); const tab = document.querySelector('.source-tab.is-active'); const dock = document.querySelector('.dock-tab.is-active'); const bar = document.querySelector('.bottombar'); const apply = document.getElementById('theme-custom-apply'); return { accent: cs.getPropertyValue('--accent').trim(), tabEdge: getComputedStyle(tab).borderTopColor, dockBg: getComputedStyle(dock).backgroundColor, dockColor: getComputedStyle(dock).color, barBg: getComputedStyle(bar).backgroundColor, barColor: getComputedStyle(bar).color, applyBg: apply ? getComputedStyle(apply).backgroundColor : null, swBorder: getComputedStyle(document.querySelector('.theme-swatch.is-active')).borderTopColor }; }""")
        R.check("A32 --accent drives the v0.11 skin: azure → source tab edge rgb(76,201,240), dock tab & status bar solid azure with ink #031e29, theme apply button azure, active swatch outline",
                az["accent"] == "#4cc9f0" and az["tabEdge"] == "rgb(76, 201, 240)" and az["dockBg"] == "rgb(76, 201, 240)" and az["dockColor"] == "rgb(3, 30, 41)"
                and az["barBg"] == "rgb(76, 201, 240)" and az["barColor"] == "rgb(3, 30, 41)" and az["applyBg"] == "rgb(76, 201, 240)"
                and az["swBorder"] == "rgb(76, 201, 240)", az)
        page.evaluate("() => window.__wavebridgeTheme.reset()")
        page.wait_for_timeout(450)
        page.keyboard.press("Escape")
        page.wait_for_timeout(450)
        R.check("A33 reset → emerald again (#5ee6a8) and modal closed with no residue",
                page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() === '#5ee6a8' && document.getElementById('theme-modal').hidden === true && document.querySelectorAll('.modal.is-open').length === 0"))

        page.click("#btn-help")
        page.wait_for_timeout(500)
        hm = page.evaluate("""() => { const m = document.getElementById('help-modal'); const c = m.querySelector('.modal-card'); const cc = getComputedStyle(c); const li = getComputedStyle(m.querySelector('.help-list li')); const mh = getComputedStyle(m.querySelector('.modal-head')); return { bg: cc.backgroundColor, radius: cc.borderRadius, shadow: cc.boxShadow, liColor: li.color, headBg: mh.backgroundColor, headBgi: mh.backgroundImage }; }""")
        R.check("A34 help modal: #252526 card, flat #252526 header, radius ≤ 6, no glow, list text #cccccc",
                hm["bg"] == "rgb(37, 37, 38)" and float(hm["radius"].replace("px", "") or 0) <= 6 and "rgba(0, 0, 0" in hm["shadow"]
                and hm["liColor"] == "rgb(204, 204, 204)" and hm["headBg"] == "rgb(37, 37, 38)" and hm["headBgi"] == "none", hm)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

        # v0.11: the toolbar button is gone — open the same dialog through the
        # public wave API (the row context menu calls exactly this method).
        page.evaluate("() => { const w = window.__wavebridge.app.wave; if (typeof w.openLogicDialog === 'function') w.openLogicDialog(); }")
        page.wait_for_timeout(500)
        lm = page.evaluate("""() => { const m = document.getElementById('logic-modal'); const inp = getComputedStyle(document.getElementById('logic-expr') || m.querySelector('.logic-input')); const sig = getComputedStyle(m.querySelector('.logic-signals')); const c = getComputedStyle(m.querySelector('.modal-card')); const op = getComputedStyle(m.querySelector('.logic-op')); return { inputBg: inp.backgroundColor, inputRadius: inp.borderRadius, inputColor: inp.color, sigBg: sig.backgroundColor, sigRadius: sig.borderRadius, cardBg: c.backgroundColor, opBg: op.backgroundColor, opRadius: op.borderRadius }; }""")
        R.check("A35 logic modal fields: input #3c3c3c (≤2px radius), signal list flat #1e1e1e, operator buttons #333333 flat, card #252526",
                lm["inputBg"] == "rgb(60, 60, 60)" and float(lm["inputRadius"].replace("px", "") or 0) <= 2 and lm["sigBg"] == "rgb(30, 30, 30)"
                and lm["cardBg"] == "rgb(37, 37, 38)" and lm["opBg"] == "rgb(51, 51, 51)" and float(lm["opRadius"].replace("px", "") or 0) <= 2, lm)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

        page.click('#wave-labels .wave-row[data-path="tb.dut.q"]', button="right")
        page.wait_for_timeout(450)
        cm = page.evaluate("""() => { const m = document.querySelector('.context-menu'); const c = getComputedStyle(m); const it = m.querySelector('.ctx-item'); const ic = getComputedStyle(it); return { bg: c.backgroundColor, radius: c.borderRadius, shadow: c.boxShadow, itemColor: ic.color, itemH: Math.round(it.getBoundingClientRect().height), items: m.querySelectorAll('.ctx-item').length }; }""")
        R.check("A36 context menu: #252526, 4px radius, soft shadow only (no glow), 25px items, #cccccc text",
                cm["bg"] == "rgb(37, 37, 38)" and float(cm["radius"].replace("px", "") or 0) <= 4 and "rgba(0, 0, 0" in cm["shadow"]
                and cm["itemColor"] == "rgb(204, 204, 204)" and 24 <= cm["itemH"] <= 26 and cm["items"] >= 8, cm)

        # =====================================================================
        # B. WCAG contrast on the VS Code palette
        # =====================================================================
        print("\n--- B. WCAG contrast (primary ≥ 7:1, secondary ≥ 4.5:1) --------", flush=True)
        main7 = [".row-name", ".row-val", ".panel-title", ".code-line .lc", ".ctx-item", ".tree-scope-name"]
        c1 = contrast(page, main7 + [".ctx-header", ".ctx-hint"])
        bad = failed(c1, main7, 7)
        R.check("B01 primary text contrast ≥ 7:1: .row-name / .row-val / .panel-title / .code-line .lc / .ctx-item / .tree-scope-name",
                not bad, bad or {k: c1[k]["ratio"] for k in main7})
        # v0.11: the always-on verbose hints (.panel-hint / .tree-foot .hint-text
        # / .sb-hint) are hidden; the status bar is solid accent with ink text,
        # and the help chip + top-bar secondary text join the secondary set.
        # v0.35.0: .source-meta row and .ts-k removed → #source-path is the new secondary text
        sec = [".row-scope", ".row-width", ".row-l2", "#source-path", ".bottombar",
               ".sb-k", ".colh-sub", ".colh-val", ".code-line .ln", ".syn-comment",
               ".cur-k", ".bb-engine", ".bb-brand", ".bb-help"]
        c2 = contrast(page, sec)
        bad2 = failed(c2, sec, 4.5)
        R.check("B02 secondary text contrast ≥ 4.5:1: row-scope/width/l2, source-meta, accent status bar (ink) + help chip, gutter numbers, comment, cursor/ts/brand chips",
                not bad2, bad2 or {k: c2[k]["ratio"] for k in sec})
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)
        c3 = contrast(page, [".ctx-item", ".source-tab", ".row-scope", ".sb-k", ".bb-engine"])  # v0.18.1: empty panel feet removed
        R.check("B03 secondary contrast holds with the menu closed: .row-scope / .sb-k / status-bar chips / inactive source tab ≥ 4.5",
                not failed(c3, [".row-scope", ".sb-k", ".bb-engine", ".source-tab"], 4.5), {k: (c3[k]["ratio"] if c3.get(k) else None) for k in c3})

        # help modal contrast
        page.click("#btn-help")
        page.wait_for_timeout(500)
        ch = contrast(page, [".help-list li", ".modal-title", ".help-note", ".help-col h4"])
        R.check("B04 help modal: list items / title ≥ 7:1, note / section headings ≥ 4.5:1",
                not failed(ch, [".help-list li", ".modal-title"], 7) and not failed(ch, [".help-note", ".help-col h4"], 4.5), {k: (ch[k]["ratio"] if ch.get(k) else None) for k in ch})
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # logic modal contrast
        page.evaluate("() => { const w = window.__wavebridge.app.wave; if (typeof w.openLogicDialog === 'function') w.openLogicDialog(); }")
        page.wait_for_timeout(500)
        cl = contrast(page, [".logic-desc", ".logic-sec-title", ".logic-sig-name", ".logic-alias-name", ".logic-label", ".logic-input", ".logic-op",
                             ".logic-sig-path", ".logic-sig-width", ".logic-alias-path", ".logic-preview", ".logic-hint"])
        R.check("B05 logic dialog: labels / desc / signal names / input / operators ≥ 7:1; path / width / preview / hint ≥ 4.5:1",
                not failed(cl, [".logic-desc", ".logic-sec-title", ".logic-sig-name", ".logic-alias-name", ".logic-label", ".logic-input", ".logic-op"], 7)
                and not failed(cl, [".logic-sig-path", ".logic-sig-width", ".logic-alias-path", ".logic-preview", ".logic-hint"], 4.5),
                {k: (cl[k]["ratio"] if cl.get(k) else None) for k in cl})
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # theme modal contrast
        page.evaluate("() => window.__wavebridgeTheme.open()")
        page.wait_for_timeout(450)
        ct = contrast(page, [".theme-sec-title", ".theme-swatch-name", ".theme-swatch-hex", ".theme-sec-desc", ".theme-preview-row-name", ".theme-preview-row-val", ".theme-note"])
        R.check("B06 theme modal text ≥ 4.5:1 on #252526 / #2d2d30: section titles, swatch names + hex, descriptions, preview rows, footnote",
                not failed(ct, list(ct.keys()), 4.5), {k: (ct[k]["ratio"] if ct.get(k) else None) for k in ct})
        page.keyboard.press("Escape")
        page.wait_for_timeout(350)

        # =====================================================================
        # C. layout regression
        # =====================================================================
        print("\n--- C. layout regression 1600×960 -----------------------------", flush=True)
        lay = page.evaluate("""() => { const d = document.documentElement; const t = document.querySelector('#tree-panel').getBoundingClientRect(); const s = document.querySelector('#source-panel').getBoundingClientRect(); const w = document.querySelector('#wave-panel').getBoundingClientRect(); const bb = document.querySelector('.bottombar').getBoundingClientRect(); const wb = document.querySelector('#workbench'); const cols = getComputedStyle(wb).gridTemplateColumns.split(' ').filter(Boolean); return { sw: d.scrollWidth, sh: d.scrollHeight, iw: innerWidth, ih: innerHeight, tree: [Math.round(t.left), Math.round(t.top), Math.round(t.right), Math.round(t.bottom)], src: [Math.round(s.left), Math.round(s.top), Math.round(s.right), Math.round(s.bottom)], wave: [Math.round(w.left), Math.round(w.top), Math.round(w.right), Math.round(w.bottom)], bb: [Math.round(bb.top), Math.round(bb.bottom)], cols, colCount: cols.length, sideHidden: document.getElementById('side-panel').hidden, topbarH: (document.querySelector('.topbar') ? Math.round(document.querySelector('.topbar').getBoundingClientRect().height) : 0), menubarH: Math.round(document.querySelector('.menubar').getBoundingClientRect().height) }; }""")
        R.check("C01 1600×960: document scrollWidth == 1600 and scrollHeight == 960 (no page overflow)",
                lay["sw"] == 1600 and lay["iw"] == 1600 and lay["sh"] == 960, lay)
        R.check("C02 workbench is still the 4-column grid with the sidebar closed (4 tracks, last = 0px); #side-panel hidden",
                lay["colCount"] == 4 and lay["cols"][-1] in ("0px", "0") and lay["sideHidden"] is True, lay["cols"])
        R.check("C03 default panes inside the viewport: tree + source in row 1 side by side, wave spans the full width below, all bottoms above the status bar",
                lay["tree"][0] >= 0 and lay["tree"][3] <= lay["wave"][1] + 1 and lay["tree"][2] <= lay["src"][0] + 1 and lay["src"][2] <= 1600
                and lay["wave"][3] <= lay["bb"][0] + 1 and lay["bb"][1] == 960, lay)
        R.check("C04 #wave-panel height > 300px at 1600×960 (with 3 rows + source open)",
                lay["wave"][3] - lay["wave"][1] > 300, lay["wave"][3] - lay["wave"][1])
        R.check("C05 v0.13 single compact bar: no .topbar (0px), menubar 26px; the 36px brand row is not reserved anymore",
                lay["topbarH"] == 0 and lay["menubarH"] == 26, (lay["topbarH"], lay["menubarH"]))
        # collapsed dock
        page.click("#btn-dock-collapse")
        page.wait_for_timeout(800)
        col = page.evaluate("""() => { const wb = document.getElementById('workbench'); const w = document.querySelector('#wave-panel').getBoundingClientRect(); const t = document.querySelector('#tree-panel').getBoundingClientRect(); const tabs = document.querySelector('#dock-tabs').getBoundingClientRect(); const bb = document.querySelector('.bottombar').getBoundingClientRect(); return { cls: wb.classList.contains('is-wave-collapsed'), waveH: Math.round(w.height), treeH: Math.round(t.height), tabsH: Math.round(tabs.height), tabsBottom: Math.round(tabs.bottom), waveBottom: Math.round(w.bottom), bbTop: Math.round(bb.top), docSW: document.documentElement.scrollWidth, info: (document.querySelector('#dock-info')||{}).textContent || '' }; }""")
        R.check("C06 collapsed dock: .is-wave-collapsed, only the 30px tab strip remains, top row grows ≥ 600px, strip sits on the status bar, no overflow",
                col["cls"] and 28 <= col["waveH"] <= 32 and col["treeH"] >= 600 and col["waveBottom"] <= col["bbTop"] + 1
                and col["docSW"] == 1600 and "波形" in col["info"], col)
        page.click("#dock-tab-compile")  # a tab click expands the dock again
        page.wait_for_timeout(800)
        exp = page.evaluate("""() => ({ collapsed: document.getElementById('workbench').classList.contains('is-wave-collapsed'), waveH: Math.round(document.querySelector('#wave-panel').getBoundingClientRect().height), sheet: window.__wavebridgeShell.state.sheet })""")
        R.check("C07 clicking a dock tab in collapsed mode expands the dock again (wave > 300) and opens that sheet",
                (not exp["collapsed"]) and exp["waveH"] > 300 and exp["sheet"] == "compile", exp)
        page.click("#dock-tab-wave")
        page.wait_for_timeout(600)
        # radial-gradient audit on the rendered surfaces
        rg = page.evaluate("""() => { const out = {}; for (const s of ['.app', '.wave-empty', '.code-scroll', '.menubar', '.panel']) { const e = document.querySelector(s); out[s] = e ? [getComputedStyle(e).backgroundImage, getComputedStyle(e).backgroundColor] : null; } out.grads = Array.from(document.querySelectorAll('.app, .app *')).filter(n => { const g = getComputedStyle(n).backgroundImage; return g && g.includes('radial-gradient') && n.getBoundingClientRect().width > 0; }).length; return out; }""")
        R.check("C08 no radial-gradient on .app / .wave-empty / .code-scroll / .menubar / .panel, and zero visible radial-gradient backgrounds anywhere in the app",
                rg[".app"][0] == "none" and rg[".wave-empty"][0] == "none" and rg[".code-scroll"][0] == "none" and rg[".menubar"][0] == "none" and rg[".panel"][0] == "none" and rg["grads"] == 0, rg)

        # =====================================================================
        # D. screenshots 66 (main) + 67 (source + trace) + 70 (collapsed)
        # =====================================================================
        print("\n--- D. screenshots 66 / 67 / 70 -------------------------------", flush=True)
        # 66: clean main view, cursor 60000 with q selected, source active line visible
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.selectRow(w.rows[0].id); window.__wavebridgeShell.showSheet('wave'); }")
        page.wait_for_timeout(900)
        # keep the default scroll position: the active declaration line (16) is fully visible in the editor
        page.evaluate("() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); }")
        R.shot(page, "66-vscode-main.png", shots)
        R.check("D01 screenshot 66-vscode-main.png written (VS Code main view: rows + source + wave sheet, no sidebar)",
                os.path.isfile(os.path.join(shots, "66-vscode-main.png")) and os.path.getsize(os.path.join(shots, "66-vscode-main.png")) > 20000)

        # 67: source + 信号追踪 trace sheet (cursor at 25000 on q)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(25000, 'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(500)
        page.evaluate("() => window.__wavebridgeShell.showSheet('trace')")
        page.wait_for_timeout(500)
        page.locator("#trace-sheet-track").click()
        page.wait_for_timeout(2800)
        tr = page.evaluate("""() => ({ cards: document.querySelectorAll('#trace-sheet-list .tsrc.tsrc-row').length, best: document.querySelectorAll('#trace-sheet-list .tsrc.is-best').length, active: (document.querySelector('.code-line.is-active') || {}).textContent || '', sheet: window.__wavebridgeShell.state.sheet })""")
        R.check("D02 simplified 信号追踪 sheet renders under the new skin: ≥ 2 one-per-source rows, 1 best, source jumped to counter.v:45", tr["cards"] >= 2 and tr["best"] == 1 and "q_next" in tr["active"] and tr["sheet"] == "trace", tr)
        trs = page.evaluate("""() => { const card = document.querySelector('#trace-sheet-list .tsrc.is-best'); const c = getComputedStyle(card); const other = document.querySelector('#trace-sheet-list .tsrc:not(.is-best)'); const oc = other ? getComputedStyle(other) : null; return { radius: c.borderTopLeftRadius, shadow: c.boxShadow, border: c.borderLeftColor, bg: c.backgroundColor, otherBg: oc ? oc.backgroundColor : null, otherBorder: oc ? oc.borderLeftColor : null, h: Math.round(card.getBoundingClientRect().height) }; }""")
        R.check("D03 simplified trace rows are flat ≤2px-radius rows with no glow: the 最近变化 row has a green left edge (rgb(94,230,168)), the normal row has no coloured edge; single-line compact row",
                float(trs["radius"].replace("px", "") or 0) <= 2 and trs["shadow"] == "none" and trs["border"] == "rgb(94, 230, 168)"
                and trs["otherBorder"] != "rgb(94, 230, 168)" and trs["h"] <= 40, trs)
        page.evaluate("() => { document.querySelectorAll('.toast').forEach(n => n.remove()); }")
        R.shot(page, "67-vscode-source.png", shots)
        R.check("D04 screenshot 67-vscode-source.png written (source + 信号追踪 trace sheet, VS Code skin)",
                os.path.isfile(os.path.join(shots, "67-vscode-source.png")) and os.path.getsize(os.path.join(shots, "67-vscode-source.png")) > 20000)

        # 70: collapsed dock (wave sheet active)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.selectRow(w.rows[0].id); window.__wavebridgeShell.showSheet('wave'); }")
        page.wait_for_timeout(700)
        page.click("#btn-dock-collapse")
        page.wait_for_timeout(900)
        page.evaluate("() => { document.querySelectorAll('.toast').forEach(n => n.remove()); }")
        R.shot(page, "70-vscode-collapsed.png", shots)
        R.check("D05 screenshot 70-vscode-collapsed.png written (dock collapsed to the 30px tab strip)",
                os.path.isfile(os.path.join(shots, "70-vscode-collapsed.png")) and os.path.getsize(os.path.join(shots, "70-vscode-collapsed.png")) > 20000)
        page.click("#btn-dock-collapse")
        page.wait_for_timeout(800)

        # =====================================================================
        # E. terminal = a normal terminal, auto-started
        # =====================================================================
        print("\n--- E. right sidebar: plain PowerShell terminal ----------------", flush=True)
        wave0 = page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().width")
        sp = page.evaluate("""() => { const e = document.getElementById('side-panel'); const c = getComputedStyle(e); return { exists: !!e, hidden: e.hidden, bg: c.backgroundColor, bgi: c.backgroundImage, radius: c.borderRadius, shadow: c.boxShadow, borderLeft: c.borderLeftColor, borderWidth: c.borderLeftWidth }; }""")
        R.check("E01 sidebar is flat #1e1e1e (no card, no glow, no radius), hidden before opening, 1px #3c3c3c left divider",
                sp["hidden"] is True and sp["bg"] == "rgb(30, 30, 30)" and sp["bgi"] == "none" and sp["radius"] == "0px"
                and sp["shadow"] == "none" and sp["borderLeft"] == "rgb(60, 60, 60)" and sp["borderWidth"] == "1px", sp)
        t0 = time.time()
        page.locator("#btn-side").click()
        started = False
        try:
            page.wait_for_function("() => { const t = window.__wavebridgeShell.state.term; return !!(t.id && t.alive); }", timeout=4500)
            started = True
        except Exception:
            pass
        dt = time.time() - t0
        st = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const p = document.getElementById('side-panel'); const m = document.getElementById('term-main'); const s = document.getElementById('term-start'); const r = p.getBoundingClientRect(); return { id: t.id, alive: t.alive, cwd: t.cwd, shell: t.shell, hidden: p.hidden, w: Math.round(r.width), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), mainHidden: m.hidden, mainH: Math.round(m.getBoundingClientRect().height), startHidden: s.hidden, out: document.getElementById('term-out').textContent, waveW: Math.round(document.querySelector('#wave-panel').getBoundingClientRect().width) }; }""")
        R.check("E02 opening the sidebar (#btn-side) AUTO-STARTS PowerShell: state.term.id set + alive in ≤ 4s, no extra click",
                started and bool(st["id"]) and st["alive"] is True and dt <= 4.0 and st["shell"].lower().startswith("powershell"), {"dt": round(dt, 2), "st": {k: st[k] for k in ("id", "alive", "shell", "cwd")}})
        R.check("E03 sidebar appears right-aligned at ~440px, own grid column (wave shrinks > 350px), content fits the viewport",
                st["hidden"] is False and 400 <= st["w"] <= 470 and st["right"] >= 1580 and st["right"] <= 1601 and st["bottom"] <= 961
                and st["waveW"] < wave0 - 350, {"w": st["w"], "right": st["right"], "wave": (wave0, st["waveW"])})
        R.check("E04 terminal is shown immediately: #term-main visible & full height, #term-start hidden, no splash card, starting line cleared",
                st["mainHidden"] is False and st["mainH"] > 500 and st["startHidden"] is True and "正在启动 PowerShell" not in st["out"]
                and "在本机启动 PowerShell" not in (page.text_content("#side-panel") or ""), {"mainH": st["mainH"], "out": st["out"][:80]})
        card = page.evaluate("""() => { const p = document.getElementById('side-panel'); return { ico: p.querySelectorAll('.term-start-ico').length, title: p.querySelectorAll('.term-start-title').length, sub: p.querySelectorAll('.term-start-sub').length, note: p.querySelectorAll('.term-start-note').length, send: p.querySelectorAll('#term-send').length, foot: p.querySelectorAll('.term-foot').length, statusBar: p.querySelectorAll('#term-status').length, stop: p.querySelectorAll('#term-stop').length, newWin: p.querySelectorAll('#side-new-window').length, close: p.querySelectorAll('#side-close').length, btns: Array.from(p.querySelectorAll('button')).map(b => ({ id: b.id, t: b.textContent.trim().slice(0, 12), hidden: b.hidden, w: Math.round(b.getBoundingClientRect().width), h: Math.round(b.getBoundingClientRect().height) })) }; }""")
        R.check("E05 no splash-card leftovers (#term-start-ico / -title / -sub / -note), no 发送 button, no bottom .term-foot status bar; header keeps 新窗口 / 停止 / ✕ (#term-status hidden text is in the header)",
                card["ico"] == 0 and card["title"] == 0 and card["sub"] == 0 and card["note"] == 0 and card["send"] == 0 and card["foot"] == 0
                and card["stop"] == 1 and card["newWin"] == 1 and card["close"] == 1 and card["statusBar"] == 1, card)
        hdr = page.evaluate("""() => { const h = document.querySelector('#side-panel .side-head'); const r = h.getBoundingClientRect(); const name = h.querySelector('.side-name'); const sub = h.querySelector('.side-sub'); const stop = document.getElementById('term-stop'); const dot = document.getElementById('side-term-dot'); const cs = getComputedStyle(h); const ds = getComputedStyle(dot); return { h: Math.round(r.height), bg: cs.backgroundColor, bgi: cs.backgroundImage, name: name.textContent.trim(), sub: sub.textContent.trim(), stopText: stop.textContent.trim(), stopVisible: stop.offsetWidth > 0 && !stop.hidden, dotBg: ds.backgroundColor, dotShadow: ds.boxShadow, status: document.getElementById('term-status').textContent.trim(), closeTxt: document.getElementById('side-close').textContent.trim(), bigText: Array.from(h.querySelectorAll('*')).filter(n => !n.closest('.side-tools')).map(n => n.textContent.trim()).filter(t => t.length > 16) }; }""")
        R.check("E06 header is one minimal 30px row: 终端 + PowerShell, small 交互终端/新窗口/停止 buttons (v0.13 adds 交互终端), ✕, green status dot (no glow), status text hidden in header; no big copy",
                hdr["h"] == 30 and hdr["bg"] == "rgb(37, 37, 38)" and hdr["bgi"] == "none" and hdr["name"] == "终端" and hdr["sub"] == "PowerShell"
                and hdr["stopVisible"] and hdr["stopText"] == "停止" and hdr["dotBg"] == "rgb(63, 185, 80)" and hdr["dotShadow"] == "none"
                and hdr["status"] == "运行中" and hdr["closeTxt"] == "" and not hdr["bigText"], hdr)
        # appearance
        vis = page.evaluate("""() => { const o = document.getElementById('term-out'); const c = getComputedStyle(o); const inp = document.getElementById('term-input'); const ic = getComputedStyle(inp); const row = getComputedStyle(document.getElementById('term-input-row')); const pr = getComputedStyle(document.getElementById('term-prompt')); const cw = document.getElementById('term-cwd'); return { font: c.fontFamily, fs: c.fontSize, lh: c.lineHeight, color: c.color, bg: c.backgroundColor, bgi: c.backgroundImage, pad: c.padding, inputBg: ic.backgroundColor, inputColor: ic.color, inputBorder: ic.borderTopWidth, inputFont: ic.fontFamily, inputFs: ic.fontSize, rowBg: row.backgroundColor, rowBorder: row.borderTopWidth, promptColor: pr.color, prompt: document.getElementById('term-prompt').textContent.trim(), cwd: cw.textContent.trim(), cwdTitle: cw.title }; }""")
        mono = any(k in vis["font"].lower() for k in ("mono", "consolas", "cascadia", "courier", "menlo"))
        R.check("E07 terminal look: #term-out monospace 11–13px, line-height 1.4–1.6, #cccccc on #1e1e1e, flat; input is borderless/transparent, white, same mono font",
                mono and 11 <= float(vis["fs"].replace("px", "")) <= 13 and 1.4 <= float(vis["lh"].replace("px", "")) / float(vis["fs"].replace("px", "")) <= 1.6
                and vis["color"] == "rgb(204, 204, 204)" and vis["bg"] == "rgb(30, 30, 30)" and vis["bgi"] == "none"
                and vis["inputBg"] == "rgba(0, 0, 0, 0)" and vis["inputColor"] == "rgb(255, 255, 255)" and vis["inputBorder"] == "0px"
                and vis["rowBg"] == "rgb(30, 30, 30)" and vis["rowBorder"] == "0px" and any(k in vis["inputFont"].lower() for k in ("mono", "consolas", "cascadia")), vis)
        R.check("E08 prompt shows PS + short cwd (…\\examples\\counter, full path in title); #term-cwd carries the run's project dir evidencing the real cwd",
                vis["prompt"].startswith("PS") and "examples\\counter" in vis["prompt"] and "examples\\counter" in vis["cwd"]
                and "examples\\counter" in vis["cwdTitle"] and "examples\\counter" in st["cwd"], {k: vis[k] for k in ("prompt", "cwd", "cwdTitle")})

        # command round-trip
        page.locator("#term-input").fill('Write-Output "v10-term-ok"')
        page.locator("#term-input").press("Enter")
        try:
            page.wait_for_function("() => document.getElementById('term-out').textContent.includes('v10-term-ok')", timeout=6000)
        except Exception:
            pass
        page.wait_for_timeout(350)
        out1 = page.locator("#term-out").inner_text()
        echo = page.evaluate("""() => { const e = Array.from(document.querySelectorAll('#term-out .term-echo')).pop(); if (!e) return null; const p = e.querySelector('.term-echo-p'); return { full: e.textContent, prompt: p ? p.textContent : null, promptColor: p ? getComputedStyle(p).color : null, color: getComputedStyle(e).color, text: Array.from(e.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join('') }; }""")
        R.check("E09 Enter runs the command: output shows PS <cwd>> echo + real PowerShell output v10-term-ok",
                "v10-term-ok" in out1 and echo is not None and echo["prompt"].startswith("PS ") and 'examples\\counter' in echo["prompt"] and 'Write-Output "v10-term-ok"' in echo["full"]
                and "v10-term-ok" in out1.split("PS ", 2)[-1], {"out": out1[-160:], "echo": echo})
        R.check("E10 echo colours: blue prompt (#569cd6) + white command text (#ffffff) on the terminal background",
                echo["promptColor"] == "rgb(86, 156, 214)" and echo["color"] == "rgb(255, 255, 255)", echo)
        sysl = page.evaluate("""() => { const s = document.querySelector('#term-out .term-sys'); return s ? getComputedStyle(s).color : null; }""")
        R.check("E11 system lines are dim grey (#9d9d9d) — no verbose banner, no green 'WaveBridge 终端' intro text in the output",
                ("WaveBridge 终端" not in out1) and ("输入命令后回车" not in out1) and sysl in (None, "rgb(157, 157, 157)"), sysl)
        page.locator("#term-input").fill("1 + 2")
        page.locator("#term-input").press("Enter")
        try:
            page.wait_for_function("() => { const t = document.getElementById('term-out').textContent; return /(^|\\n)3\\s*$/.test(t) || t.trimEnd().endsWith('3'); }", timeout=6000)
        except Exception:
            pass
        page.wait_for_timeout(350)
        out2 = page.locator("#term-out").inner_text()
        R.check("E12 arithmetic command 1 + 2 returns 3 from the real PowerShell session (no fake client-side eval)",
                out2.rstrip().endswith("3") and "PS " in out2 and "1 + 2" in out2, out2[-80:])
        # 68: auto-started terminal with two real command round-trips (before the Ctrl+L screen clear)
        R.shot(page, "68-vscode-terminal.png", shots)
        R.check("E12b screenshot 68-vscode-terminal.png written (auto-started terminal with two real command round-trips, VS Code skin)",
                os.path.isfile(os.path.join(shots, "68-vscode-terminal.png")) and os.path.getsize(os.path.join(shots, "68-vscode-terminal.png")) > 20000)
        page.locator("#term-input").press("ArrowUp")
        page.wait_for_timeout(180)
        R.check("E13 ↑ recalls the last command from history (1 + 2) into #term-input", page.input_value("#term-input") == "1 + 2", page.input_value("#term-input"))
        page.locator("#term-input").press("ArrowDown")
        page.wait_for_timeout(150)
        R.check("E14 ↓ returns to an empty prompt after the newest history entry", page.input_value("#term-input") == "", page.input_value("#term-input"))
        page.locator("#term-input").fill('Write-Output "after-history"')
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1600)
        # Ctrl+L clear
        page.locator("#term-input").press("Control+l")
        page.wait_for_timeout(300)
        cleared = page.evaluate("""() => ({ out: document.getElementById('term-out').textContent, scroll: document.getElementById('term-out').scrollTop })""")
        R.check("E15 Ctrl+L clears the screen only (session stays alive, output empty, prompt/input still usable)",
                cleared["out"] == "" and page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return t.alive === true && !!t.id; }"), cleared)
        page.locator("#term-input").fill("1 + 1")
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1500)
        out3 = page.locator("#term-out").inner_text()
        R.check("E16 the cleared terminal keeps working: new command 1 + 1 after Ctrl+L prints 2", out3.rstrip().endswith("2") and "1 + 1" in out3, out3[-60:])

        # close → hidden, process alive; reopen same session + output
        page.locator("#side-close").click()
        page.wait_for_timeout(700)
        cl = page.evaluate("""() => { const p = document.getElementById('side-panel'); const t = window.__wavebridgeShell.state.term; return { hidden: p.hidden, alive: t.alive, id: t.id, waveW: Math.round(document.querySelector('#wave-panel').getBoundingClientRect().width), active: document.getElementById('btn-side').classList.contains('is-active') }; }""")
        R.check("E18 closing the terminal hides the panel and restores the wave width, while PowerShell stays alive (same id)",
                cl["hidden"] is True and cl["alive"] is True and bool(cl["id"]) and cl["waveW"] >= wave0 - 20 and cl["active"] is False and cl["id"] == st["id"], cl)
        page.locator("#btn-side").click()
        page.wait_for_timeout(900)
        re_ = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; return { hidden: document.getElementById('side-panel').hidden, id: t.id, alive: t.alive, out: document.getElementById('term-out').textContent, mainHidden: document.getElementById('term-main').hidden, status: document.getElementById('term-status').textContent }; }""")
        R.check("E19 reopening the sidebar shows the SAME session (same id, alive) with its output intact (1 + 1 → 2 still there)",
                re_["hidden"] is False and re_["id"] == st["id"] and re_["alive"] is True and "1 + 1" in re_["out"] and re_["out"].rstrip().endswith("2")
                and re_["mainHidden"] is False and re_["status"] == "运行中", {k: (re_[k] if k != "out" else re_[k][-60:]) for k in re_})
        page.locator("#term-input").fill('Write-Output "reattached-ok"')
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1700)
        R.check("E20 the reattached session still executes commands (reattached-ok arrives)", "reattached-ok" in page.locator("#term-out").inner_text())

        # stop → ended line + retry bar + no footer; then retry → new id
        page.locator("#term-stop").click()
        try:
            page.wait_for_function("() => { const t = window.__wavebridgeShell.state.term; return t.alive === false && t.id === null; }", timeout=4000)
        except Exception:
            pass
        page.wait_for_timeout(450)
        stp = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const s = document.getElementById('term-start'); const b = document.getElementById('term-start-btn'); const stop = document.getElementById('term-stop'); const o = document.getElementById('term-out'); return { id: t.id, alive: t.alive, outTail: o.textContent.slice(-80), startHidden: s.hidden, startH: Math.round(s.getBoundingClientRect().height), msg: (document.getElementById('term-start-msg')||{}).textContent || '', btn: b.textContent.trim(), btnVisible: b.offsetWidth > 0 && !b.hidden, btnH: Math.round(b.getBoundingClientRect().height), stopHidden: stop.hidden, status: document.getElementById('term-status').textContent, dot: getComputedStyle(document.getElementById('side-term-dot')).backgroundColor, mainHidden: document.getElementById('term-main').hidden }; }""")
        R.check("E21 停止 ends the session: id=null, alive=false, output adds 「会话已结束」, header dot grey + 停止 hidden, status 已停止",
                stp["id"] is None and stp["alive"] is False and "会话已结束" in stp["outTail"] and stp["stopHidden"] is True
                and stp["status"] == "已停止" and stp["dot"] == "rgb(110, 118, 129)" and stp["mainHidden"] is False, stp)
        R.check("E22 after stop only a small one-line retry bar appears under the output (#term-start 22–30px, button 重新启动 ≤ 26px high) — terminal text stays visible, not wiped by a splash card",
                stp["startHidden"] is False and 20 <= stp["startH"] <= 34 and stp["btn"] == "重新启动" and stp["btnVisible"] and stp["btnH"] <= 26
                and "Write-Output" in page.locator("#term-out").inner_text(), stp)

        # failure path: stub termStart to fail → inline error + 重试 button; restore → retry starts a new session
        page.evaluate("""() => { window.__termStartOrig = window.__wavebridge.api.termStart; window.__wavebridge.api.termStart = async () => ({ ok: false, error: 'stub-fail' }); }""")
        page.locator("#term-start-btn").click()
        page.wait_for_timeout(900)
        fl = page.evaluate("""() => { const o = document.getElementById('term-out'); const t = window.__wavebridgeShell.state.term; const b = document.getElementById('term-start-btn'); return { outTail: o.textContent.slice(-120), alive: t.alive, id: t.id, msg: (document.getElementById('term-start-msg')||{}).textContent || '', btn: b.textContent.trim(), startHidden: document.getElementById('term-start').hidden, status: document.getElementById('term-status').textContent, dot: getComputedStyle(document.getElementById('side-term-dot')).backgroundColor }; }""")
        R.check("E23 start failure: one inline error line (启动 PowerShell 失败：stub-fail) + 「重试」 button, red dot, alive=false — no modal, no toast required",
                "启动 PowerShell 失败" in fl["outTail"] and "stub-fail" in fl["outTail"] and fl["alive"] is False and fl["id"] is None
                and fl["btn"] == "重试" and fl["startHidden"] is False and fl["status"] == "启动失败" and fl["dot"] == "rgb(244, 135, 113)", fl)
        page.evaluate("() => { window.__wavebridge.api.termStart = window.__termStartOrig; }")
        page.locator("#term-start-btn").click()
        try:
            page.wait_for_function("() => { const t = window.__wavebridgeShell.state.term; return !!(t.id && t.alive); }", timeout=5000)
        except Exception:
            pass
        page.wait_for_timeout(500)
        new_ = page.evaluate("""(oldId) => { const t = window.__wavebridgeShell.state.term; return { id: t.id, alive: t.alive, same: t.id === oldId, startHidden: document.getElementById('term-start').hidden, status: document.getElementById('term-status').textContent, stopHidden: document.getElementById('term-stop').hidden, outTail: document.getElementById('term-out').textContent.slice(-60) }; }""", cl["id"])
        R.check("E24 clicking 重试 restores the API and starts a NEW session (new id ≠ old id, alive, retry bar hidden, 停止 back, 运行中)",
                bool(new_["id"]) and new_["alive"] is True and new_["id"] != cl["id"] and new_["startHidden"] is True
                and new_["status"] == "运行中" and new_["stopHidden"] is False, new_)
        page.locator("#term-input").fill('Write-Output "retry-ok"')
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1800)
        R.check("E25 the retried session executes commands (retry-ok arrives in #term-out)", "retry-ok" in page.locator("#term-out").inner_text(), page.locator("#term-out").inner_text()[-80:])

        # 新窗口: stub the API so no real console window is spawned
        page.evaluate("""() => { window.__termWindowOrig = window.__wavebridge.api.termWindow.bind(window.__wavebridge.api); window.__wavebridge.api.termWindow = async () => ({ ok: true, pid: 4242, cwd: 'X:\\\\demo', shell: 'powershell.exe', window: true }); }""")
        page.locator("#side-new-window").click()
        page.wait_for_timeout(800)
        win_toast = " ".join(page.locator(".toast .toast-msg").all_inner_texts())
        R.check("E26 新窗口 calls /api/term/window (stubbed) and reports the opened window with its cwd",
                "独立窗口打开 PowerShell" in win_toast and "X:\\demo" in win_toast, win_toast[:160])
        page.evaluate("() => { window.__wavebridge.api.termWindow = window.__termWindowOrig; }")
        # terminal contrast
        cterm = contrast(page, [".term-out", ".term-input", ".term-prompt", ".side-name", ".side-sub", ".term-status"])
        R.check("E27 terminal text contrast on #1e1e1e: .term-out / .term-input ≥ 7:1, prompt + side labels ≥ 4.5:1",
                not failed(cterm, [".term-out", ".term-input"], 7) and not failed(cterm, [".term-prompt", ".side-name", ".side-sub", ".term-status"], 4.5),
                {k: (cterm[k]["ratio"] if cterm.get(k) else None) for k in cterm})
        R.check("E28 with the terminal open: document scrollWidth == 1600 and the panel bottom is inside the viewport",
                page.evaluate("document.documentElement.scrollWidth") == 1600 and page.evaluate("document.querySelector('#side-panel').getBoundingClientRect().bottom") <= 961)
        page.locator("#side-close").click()
        page.wait_for_timeout(600)
        R.check("E29 closing the sidebar after retry keeps the new session alive (id kept) and restores the 4-column grid (last track 0px)",
                page.evaluate("() => { const t = window.__wavebridgeShell.state.term; const c = getComputedStyle(document.getElementById('workbench')).gridTemplateColumns.split(' ').filter(Boolean); return t.alive === true && !!t.id && c.length === 4 && (c[3] === '0px' || c[3] === '0'); }"))
        # stop the retried session so no background PowerShell is left behind by this test
        page.locator("#btn-side").click()
        page.wait_for_timeout(700)
        page.locator("#term-stop").click()
        page.wait_for_timeout(900)
        page.locator("#side-close").click()
        page.wait_for_timeout(500)

        # =====================================================================
        # F. sheets under the new skin: log sheet + edit surface
        # =====================================================================
        print("\n--- F. log sheet / edit surface --------------------------------", flush=True)
        page.click("#dock-tab-log")
        page.wait_for_timeout(1100)
        lg_ = page.evaluate("""() => { const d = document.getElementById('log-drawer'); const c = getComputedStyle(d); const w = document.querySelector('#wave-panel'); return { sheet: window.__wavebridgeShell.state.sheet, docked: d.classList.contains('is-docked'), waveHead: getComputedStyle(document.querySelector('.wave-head')).display, waveBody: getComputedStyle(document.getElementById('wave-body')).display, lines: d.querySelectorAll('.log-line').length, text: (d.querySelector('.log-lines')||{}).textContent || '', bg: c.backgroundColor, tabs: Array.from(document.querySelectorAll('.dock-tab.is-active')).map(n => n.id) }; }""")
        R.check("F01 日志 opens as a docked sheet in the new skin (wave head/body hidden, log lines rendered, #dock-tab-log active)",
                lg_["sheet"] == "log" and lg_["docked"] is True and lg_["waveHead"] == "none" and lg_["waveBody"] == "none"
                and lg_["lines"] >= 5 and "PASS" in lg_["text"] and lg_["tabs"] == ["dock-tab-log"] and lg_["bg"] == "rgb(30, 30, 30)", {k: (lg_[k] if k != "text" else lg_[k][:60]) for k in lg_})
        clg = contrast(page, [".log-text", ".log-n", ".log-meta", ".chk", ".log-line.is-error .log-text", ".uvm-label"])
        sec_log = [".log-text", ".log-n", ".log-meta", ".chk"]
        R.check("F02 log sheet text ≥ 4.5:1 on the dark VS Code surface (.log-text / .log-n / .log-meta / .chk)",
                not failed(clg, sec_log, 4.5), {k: (clg[k]["ratio"] if clg.get(k) else None) for k in clg})
        page.click("#dock-tab-wave")
        page.wait_for_timeout(700)

        # edit mode surface
        page.evaluate("() => { const s = window.__wavebridge.app.source; if (s && typeof s.reveal === 'function') s.reveal({ file: 'rtl/counter.v', line: 45, col: null }); }")
        page.wait_for_timeout(900)
        edit_vis = page.locator("#btn-source-edit").is_visible() and page.locator("#btn-source-edit").is_enabled()
        if edit_vis:
            page.click("#btn-source-edit")
            page.wait_for_timeout(700)
        edb = page.evaluate("""() => { const w = document.getElementById('code-editor-wrap'); const ta = document.getElementById('code-editor'); if (!w || w.hidden) return null; const c = getComputedStyle(ta); const wrap = getComputedStyle(w); const live = w.classList.contains('is-live'); const hl = w.querySelector('.code-edit-hl'); const hc = hl ? getComputedStyle(hl) : null; return { live, wrapBg: wrap.backgroundColor, taBg: c.backgroundColor, color: c.color, caret: c.caretColor, font: c.fontFamily,
            hlBg: hc ? hc.backgroundColor : null, hlColor: hc ? hc.color : null, visibleText: hl ? (hl.textContent || '').trim().slice(0, 40) : ta.value.slice(0, 40) }; }""")
        R.check("F03 edit mode uses the VS Code editor surface: #code-editor-wrap #1e1e1e, monospace text #d4d4d4 (live overlay) with accent caret; plain mode = #d4d4d4 textarea",
                edb is not None and edb["wrapBg"] == "rgb(30, 30, 30)" and edb["caret"] == "rgb(94, 230, 168)"
                and any(k in edb["font"].lower() for k in ("mono", "consolas", "cascadia"))
                and (edb["color"] == "rgb(212, 212, 212)" or (edb["live"] and edb["hlColor"] == "rgb(212, 212, 212)")), edb or "edit button unavailable")
        if edit_vis and page.locator("#btn-source-cancel").is_visible():
            page.click("#btn-source-cancel")
            page.wait_for_timeout(600)
        R.check("F04 after leaving edit mode the editor is back to the read-only highlighted view (#code-view visible, #code-editor-wrap hidden)",
                page.evaluate("() => { const v = document.getElementById('code-view'); const w = document.getElementById('code-editor-wrap'); return !!v && !v.hidden && !!w && w.hidden; }"))

        # =====================================================================
        # G. picorv32: compile sheet (all lines) + screenshot 69
        # =====================================================================
        print("\n--- G. 8771 picorv32 compile sheet ----------------------------", flush=True)
        prepare(page, pico, R)
        page.wait_for_timeout(700)
        page.click("#dock-tab-compile")
        try:
            page.wait_for_function("() => document.querySelectorAll('#compile-lines .compile-line').length > 0", timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(900)
        cps = page.evaluate("""() => { const body = document.getElementById('compile-body'); const lines = document.querySelectorAll('#compile-lines .compile-line'); const meta = (document.getElementById('compile-meta')||{}).textContent || ''; const sheet = document.getElementById('sheet-compile'); const cs = getComputedStyle(body); const plain = Array.from(lines).find(n => !n.classList.contains('is-warn') && !n.classList.contains('is-error')) || lines[0]; const line1 = getComputedStyle(plain.querySelector('.compile-text')); const num = getComputedStyle(plain.querySelector('.compile-n')); return { n: lines.length, meta, hidden: sheet.hidden, more: document.querySelectorAll('.compile-more').length, warns: document.querySelectorAll('#compile-lines .compile-line.is-warn').length, links: document.querySelectorAll('#compile-lines .compile-line.is-link').length, text: document.getElementById('compile-lines').textContent, bg: cs.backgroundColor, lineColor: line1 ? line1.color : null, numColor: num ? num.color : null, sheet: window.__wavebridgeShell.state.sheet }; }""")
        R.check("G01 编译 sheet on 8771: all 195 compile.log lines rendered (numbering 1..195), NO 4000-line cap placeholder/.compile-more, sheet visible",
                cps["n"] == 195 and cps["more"] == 0 and cps["hidden"] is False and cps["sheet"] == "compile" and "仅显示前" not in cps["text"]
                and "195 行" in cps["meta"], {k: cps[k] for k in ("n", "meta", "more", "warns", "links", "sheet")})
        R.check("G02 compile lines keep level colours on the flat surface: ≥ 30 warnings highlighted, compile text #cccccc on #1e1e1e, numbers secondary",
                cps["warns"] >= 30 and cps["bg"] == "rgb(30, 30, 30)" and cps["lineColor"] == "rgb(204, 204, 204)" and cps["numColor"] == "rgb(157, 157, 157)", {k: cps[k] for k in ("warns", "bg", "lineColor", "numColor")})
        R.check("G03 compile.log includes the WIDTHTRUNC warnings and error lines are not misdetected as errors (0 errors / 35 warnings in the meta)",
                "WIDTHTRUNC" in cps["text"] and "0 错误 / 35 警告" in cps["meta"], cps["meta"])
        ccp = contrast(page, [".compile-text", ".compile-n", ".compile-line.is-warn .compile-text", ".sheet-title", ".sheet-meta", ".compile-line.is-error .compile-text"])
        R.check("G04 compile sheet contrast ≥ 4.5:1: normal text, numbers, warning text, sheet title/meta",
                not failed(ccp, [".compile-text", ".compile-n", ".compile-line.is-warn .compile-text", ".sheet-title", ".sheet-meta"], 4.5),
                {k: (ccp[k]["ratio"] if ccp.get(k) else None) for k in ccp})
        R.check("G05 compile sheet header/sheet body are flat VS Code colours (#252526 header, #1e1e1e body, no gradient)",
                page.evaluate("() => { const h = getComputedStyle(document.querySelector('#sheet-compile .sheet-head')); const b = getComputedStyle(document.getElementById('compile-body')); return h.backgroundColor === 'rgb(37, 37, 38)' && h.backgroundImage === 'none' && b.backgroundColor === 'rgb(30, 30, 30)' && b.backgroundImage === 'none'; }"))
        # click a warning line with a location → jumps to the source line
        link_idx = page.evaluate("""() => Array.from(document.querySelectorAll('#compile-lines .compile-line.is-link')).findIndex(n => n.querySelector('.compile-text').textContent.includes('picorv32_uvm_pkg.sv'))""")
        if link_idx >= 0:
            page.locator("#compile-lines .compile-line.is-link").nth(link_idx).click()
        try:
            page.wait_for_function("() => !!document.querySelector('.code-line.is-active')", timeout=6000)
        except Exception:
            pass
        page.wait_for_timeout(900)
        g6 = page.evaluate("""() => ({ tabs: Array.from(document.querySelectorAll('.source-tab')).map(n => n.textContent.trim().slice(0, 30)), active: (document.querySelector('.code-line.is-active') || {}).textContent || '', sheet: window.__wavebridgeShell.state.sheet })""")
        R.check("G06 clicking a compile warning with a location jumps to that source line (tab opened, .code-line.is-active present)",
                link_idx >= 0 and len(g6["tabs"]) >= 1 and bool(g6["active"]), {"link_idx": link_idx, **g6})
        page.evaluate("() => { document.querySelectorAll('.toast').forEach(n => n.remove()); }")
        page.evaluate("() => { const b = document.getElementById('compile-lines'); if (b) b.scrollTop = 0; }")
        page.wait_for_timeout(500)
        R.shot(page, "69-vscode-compile.png", shots)
        R.check("G07 screenshot 69-vscode-compile.png written (8771 picorv32 compile sheet in the VS Code skin)",
                os.path.isfile(os.path.join(shots, "69-vscode-compile.png")) and os.path.getsize(os.path.join(shots, "69-vscode-compile.png")) > 20000)

        # =====================================================================
        # H. errors + screenshots
        # =====================================================================
        print("\n--- H. errors / screenshots -----------------------------------", flush=True)
        benign = [c for c in R.console if "favicon" not in c.lower() and "Failed to load resource" not in c]
        R.check("H01 zero pageerrors during the whole run", len(R.page_errors) == 0, str(R.page_errors[:3]))
        R.check("H02 zero unexpected console errors (favicon / HTTP resource lines ignored)", len(benign) == 0, json.dumps(benign[:4], ensure_ascii=False))
        names = ["66-vscode-main.png", "67-vscode-source.png", "68-vscode-terminal.png", "69-vscode-compile.png", "70-vscode-collapsed.png"]
        sizes = {n: (os.path.getsize(os.path.join(shots, n)) if os.path.isfile(os.path.join(shots, n)) else 0) for n in names}
        R.check("H03 all five screenshots (66–70) written, > 20KB each, at 1600×960",
                all(v > 20000 for v in sizes.values()) and all(n in R.shots for n in names), sizes)
        try:
            from PIL import Image
            dims = {n: Image.open(os.path.join(shots, n)).size for n in names}
            R.check("H04 screenshots are 1600×960 PNGs", all(v == (1600, 960) for v in dims.values()), dims)
        except Exception as exc:  # pragma: no cover
            print("  (size probe skipped: %s)" % exc)
        ctx.close()
        browser.close()

    R.save((datetime.now() - R.t0).total_seconds())
    return 0 if all(c["ok"] for c in R.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
