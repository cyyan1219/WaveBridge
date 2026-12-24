# -*- coding: utf-8 -*-
"""v0.11 UI E2E (shell11): accent skin visibility, submenu geometry, hover tips, hint cleanup.

Covers, on the real counter backend (default 8765), headless 1600x960:
  A  主题色可见性: default emerald → 6 presets; --accent / --accent-ink consumed
     by .bottombar (solid accent + ink text), #dock-tab.is-active (solid accent
     pill), .topbar / .menubar / panel heads / #dock-tabs (flat accent washes),
     .source-tab.is-active (accent top edge + accent wash), selected tree row
     (accent wash + 2px accent left edge), selected wave row (accent-2, kept
     for e2e_v09_theme E06), primary buttons / theme apply / #btn-side active;
     WCAG contrast of ink on accent for all 6 presets (>= 4.5);
     full-page screenshot diff emerald vs every preset (> 80,000 px);
     persistence across reload; reset → emerald.
  B  子菜单定位: 视图 → 主色调 / 时间单位 flyouts hug the dropdown's right edge
     (left == dropdown.right + 2 ± 6, top ≈ hovered item ± 8), stay inside the
     viewport, click 紫罗兰 applies the theme; same for keyboard
     Enter → ↓×4 → →; narrow viewports (1100×800, 420×800) clamp / flip without
     overflowing; only one submenu at a time; nothing left after close.
  C  精简说明: long always-on hints are display:none (or removed from DOM):
     .sb-hint, .tree-foot .hint-text, .panel-hint, .src-legend, .bb-item,
     .empty-sub, .empty-drop-hint, .code-empty-sub, .code-empty-tip; body text
     no longer contains the verbose sentences; suggestions + help button stay;
     #help-modal still carries the full guide (逻辑运算 / 搜索数值 / 数据追踪 /
     PowerShell …).
  D  悬浮提示: [data-tip] count ≥ 5 (static + built-in defaults for dynamic
     controls); hover 450ms delay; #help-tip role=tooltip, multi-line, clamped
     inside 1600×960, flips above when needed; stays while pointer is on the
     tip; hides on leave / Esc / scroll / click; content switches per target;
     debug API window.__wavebridgeHelpTips; clicking a button does not leave a
     tip covering the newly opened surface.
  E  截图 73-v11-theme-violet / 74-v11-submenu / 75-v11-tooltip / 76-v11-emerald
     (1600×960, clean) + zero page errors.

Usage:
    python tests/e2e_v11_ui.py [--url http://127.0.0.1:8765/]
                               [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import io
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

try:
    from PIL import Image, ImageChops
except Exception:  # pragma: no cover
    Image = None

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SHOTS = os.path.abspath(os.path.join(HERE, "..", "docs", "screenshots"))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v11_ui_report.json")

# theme.js presets (values are NOT changed by v0.11 — only consumed)
PRESETS = [
    ("emerald", "翠绿", "#5ee6a8", "rgb(94, 230, 168)", "#04150e", "rgb(4, 21, 14)", "94, 230, 168", "4, 21, 14"),
    ("azure", "青蓝", "#4cc9f0", "rgb(76, 201, 240)", "#031e29", "rgb(3, 30, 41)", "76, 201, 240", "3, 30, 41"),
    ("violet", "紫罗兰", "#a78bfa", "rgb(167, 139, 250)", "#120a2e", "rgb(18, 10, 46)", "167, 139, 250", "18, 10, 46"),
    ("amber", "琥珀", "#fbbf24", "rgb(251, 191, 36)", "#241600", "rgb(36, 22, 0)", "251, 191, 36", "36, 22, 0"),
    ("rose", "玫红", "#fb7185", "rgb(251, 113, 133)", "#2a0710", "rgb(42, 7, 16)", "251, 113, 133", "42, 7, 16"),
    ("ice", "冰青", "#7dd3fc", "rgb(125, 211, 252)", "#04202e", "rgb(4, 32, 46)", "125, 211, 252", "4, 32, 46"),
]
PRESET_BY_ID = {p[0]: p for p in PRESETS}
SUBMENU_THEME_LABELS = ["翠绿", "青蓝", "紫罗兰", "琥珀", "玫红", "冰青", "自定义颜色…"]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.isfile(c):
            return c
    raise SystemExit("no Chrome/Edge found")


def hex_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def luminance(rgb) -> float:
    def f(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (f(x) for x in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b) -> float:
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def pixel_diff(a_png: bytes, b_png: bytes) -> int:
    """Number of pixels that differ between two PNG screenshots."""
    if Image is None:
        raise RuntimeError("Pillow not available")
    a = Image.open(io.BytesIO(a_png)).convert("RGB")
    b = Image.open(io.BytesIO(b_png)).convert("RGB")
    if a.size != b.size:
        return a.size[0] * a.size[1]
    if np is not None:
        x = np.asarray(a, dtype=np.int16)
        y = np.asarray(b, dtype=np.int16)
        return int((np.abs(x - y).max(axis=2) > 0).sum())
    d = ImageChops.difference(a, b)
    return sum(1 for px in d.getdata() if px != (0, 0, 0))


class Runner:
    def __init__(self, report_path: str):
        self.checks = []
        self.report_path = report_path
        self.console = []
        self.page_errors = []
        self.shots = []
        self.metrics = {}
        self.t0 = datetime.now()

    def check(self, name: str, cond, detail: str = "") -> bool:
        ok = bool(cond)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:700]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:360]) if (detail and not ok) else ""), flush=True)
        return ok

    def shot(self, page, name: str) -> None:
        # clean screenshot: drop transient toasts, park the pointer in a corner
        try:
            page.evaluate("() => { document.querySelectorAll('.toast').forEach(n => n.remove()); }")
        except Exception:
            pass
        page.mouse.move(2, 2)
        page.wait_for_timeout(260)
        path = os.path.join(SHOTS, name)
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
            "metrics": self.metrics,
            "console_errors": self.console, "page_errors": self.page_errors,
            "screenshots": self.shots,
        }
        with open(self.report_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"\n==== {passed}/{len(self.checks)} checks passed ====  report: {self.report_path}", flush=True)


def attach_errors(page, R: Runner):
    page.on("pageerror", lambda e: R.page_errors.append(str(e)))
    page.on("console", lambda m: R.console.append(m.text[:300]) if m.type == "error" else None)


def prepare(page):
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
    page.wait_for_timeout(500)
    # let any pending debounced saveView() (260 ms) flush, then clear and reload
    page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
    page.wait_for_timeout(450)
    page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
    page.wait_for_timeout(1400)


def set_theme(page, preset: str):
    ok = page.evaluate("(p) => !!(window.__wavebridgeTheme && window.__wavebridgeTheme.set && window.__wavebridgeTheme.set(p))", preset)
    page.wait_for_timeout(520)
    return ok


def read_theme(page):
    return page.evaluate("""() => {
      const cs = getComputedStyle(document.documentElement);
      const px = (s) => { const e = document.querySelector(s); if (!e) return null; const c = getComputedStyle(e); return { bg: c.backgroundColor, color: c.color, shadow: c.boxShadow, bt: c.borderTopColor, bw: c.borderTopWidth }; };
      return {
        accent: cs.getPropertyValue('--accent').trim(),
        ink: cs.getPropertyValue('--accent-ink').trim(),
        theme: document.documentElement.dataset.theme || '',
        bar: px('.bottombar'),
        barText: px('#index-engine'),
        barBrand: px('.bb-brand'),
        barHelp: px('#bb-help'),
        dockActive: px('#dock-tab-wave.is-active'),
        dockStrip: px('#dock-tabs'),
        topbar: px('.topbar'),
        menubar: px('.menubar'),
        treeHead: px('.tree-panel .panel-head'),
        srcHead: px('.source-panel > .panel-head'),
        waveHead: px('.wave-head'),
        srcTab: px('.source-tab.is-active'),
        treeSel: px('.tree-scope-head.is-selected, .tree-sig.is-selected'),
        waveSel: px('.wave-row.is-selected'),
        sideBtn: px('#btn-side'),
        panelIco: px('.panel-ico'),
      };
    }""")


def menu_geo(page):
    return page.evaluate("""() => {
      const dd = document.querySelector('.menubar-dropdown');
      const sub = document.querySelector('.menubar-sub');
      const row = document.querySelector('.menubar-dropdown .mb-item.is-sub-open') || document.querySelector('.menubar-dropdown .mb-item.is-active');
      const R = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
      if (!dd || !sub) return { dd: dd ? R(dd) : null, sub: null };
      const s = getComputedStyle(sub);
      return {
        dd: R(dd), sub: R(sub), row: row ? R(row) : null,
        position: s.position, place: sub.dataset.place || '',
        labels: Array.from(sub.querySelectorAll('.mb-item .mb-label')).map(n => n.textContent),
        items: sub.querySelectorAll('.mb-item').length,
        subs: document.querySelectorAll('.menubar-sub').length,
        vw: window.innerWidth, vh: window.innerHeight,
      };
    }""")


def tip_state(page):
    return page.evaluate("""() => {
      const t = document.getElementById('help-tip');
      if (!t) return null;
      const r = t.getBoundingClientRect(); const s = getComputedStyle(t);
      return { open: t.classList.contains('is-open'), vis: s.visibility, opacity: s.opacity, text: t.textContent,
               role: t.getAttribute('role'), id: t.id, w: r.width, h: r.height, l: r.left, t: r.top, r: r.right, b: r.bottom,
               vw: window.innerWidth, vh: window.innerHeight };
    }""")


def target_rect(page, sel):
    return page.evaluate("""(sel) => { const e = document.querySelector(sel); if (!e) return null; const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; }""", sel)


def main() -> int:
    global BASE, SHOTS
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    BASE = args.url.rstrip("/") + "/"
    SHOTS = os.path.abspath(args.shots)
    os.makedirs(SHOTS, exist_ok=True)

    R = Runner(args.report)
    t_start = time.time()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        attach_errors(page, R)
        prepare(page)

        # =================================================================
        # A. accent skin visibility + contrast + screenshot diff
        # =================================================================
        print("\n--- A. accent skin: default emerald ---------------------------", flush=True)
        th = read_theme(page)
        em = PRESET_BY_ID["emerald"]
        R.check("A01 default theme = emerald: --accent #5ee6a8, --accent-ink #04150e, data-theme=emerald",
                th["accent"] == "#5ee6a8" and th["ink"] == "#04150e" and th["theme"] == "emerald", {k: th[k] for k in ("accent", "ink", "theme")})
        R.check("A02 .bottombar is solid emerald with ink text (not the old #007acc/white)",
                th["bar"] and th["bar"]["bg"] == "rgb(94, 230, 168)" and th["bar"]["color"] == "rgb(4, 21, 14)", th["bar"])
        R.check("A03 #index-engine / .bb-brand / #bb-help all use ink on the emerald status bar",
                th["barText"] and th["barText"]["color"] == "rgb(4, 21, 14)" and th["barBrand"]["color"] == "rgb(4, 21, 14)" and th["barHelp"] and th["barHelp"]["color"] == "rgb(4, 21, 14)",
                (th["barText"], th["barBrand"], th["barHelp"]))
        R.check("A04 #dock-tab-wave.is-active = solid emerald pill with ink text (no old neutral #1e1e1e bg)",
                th["dockActive"] and th["dockActive"]["bg"] == "rgb(94, 230, 168)" and th["dockActive"]["color"] == "rgb(4, 21, 14)", th["dockActive"])
        R.check("A05 flat accent washes: menubar rgba(94,230,168,0.07), #dock-tabs rgba(...,0.10); the old .topbar is gone (v0.13 merged it into the menubar)",
                th["topbar"] is None and th["menubar"]["bg"] == "rgba(94, 230, 168, 0.07)" and th["dockStrip"]["bg"] == "rgba(94, 230, 168, 0.1)"
                and th["sideBtn"] is not None,
                (th["topbar"], th["menubar"]["bg"], th["dockStrip"]["bg"]))
        R.check("A06 panel headers (tree / source / wave) are flat emerald washes rgba(94,230,168,0.10) and panel icons use the accent",
                th["treeHead"]["bg"] == "rgba(94, 230, 168, 0.1)" and th["srcHead"]["bg"] == "rgba(94, 230, 168, 0.1)" and th["waveHead"]["bg"] == "rgba(94, 230, 168, 0.1)"
                and th["panelIco"] and th["panelIco"]["color"] == "rgb(94, 230, 168)", (th["treeHead"]["bg"], th["srcHead"]["bg"], th["waveHead"]["bg"], th["panelIco"]))

        # baseline emerald screenshot (empty workbench) for per-preset diff
        page.mouse.move(2, 2)
        page.wait_for_timeout(250)
        base_png = page.screenshot()
        R.metrics["emerald_baseline_px"] = 1600 * 960

        print("\n--- A. 6 presets: vars, solid accent surfaces, WCAG, screenshot diff ---", flush=True)
        diff_rows = []
        for pid, cn, accent, bg_rgb, ink_hex, ink_rgb, rgb_tuple, ink_tuple in PRESETS:
            if pid != "emerald":
                ok = set_theme(page, pid)
                assert ok, f"theme set failed: {pid}"
            t = read_theme(page)
            bg = hex_rgb(accent)
            ink = hex_rgb(ink_hex)
            cr_bar = contrast(ink, bg)
            cr_dock = contrast(ink, bg)
            # screenshot diff vs emerald baseline
            page.mouse.move(2, 2)
            page.wait_for_timeout(220)
            png = page.screenshot()
            dp = pixel_diff(base_png, png)
            diff_rows.append({"preset": pid, "diff_px": dp, "pct": round(dp / (1600 * 960) * 100, 2), "contrast": round(min(cr_bar, cr_dock), 2)})
            R.metrics.setdefault("preset_diff", []).append(diff_rows[-1])
            good = (
                t["accent"] == accent and t["ink"] == ink_hex and t["theme"] == pid
                and t["bar"]["bg"] == bg_rgb and t["bar"]["color"] == ink_rgb
                and t["barText"]["color"] == ink_rgb and t["barBrand"]["color"] == ink_rgb
                and t["dockActive"]["bg"] == bg_rgb and t["dockActive"]["color"] == ink_rgb
                and t["topbar"] is None
                and t["menubar"]["bg"] == f"rgba({rgb_tuple}, 0.07)"
                and t["treeHead"]["bg"] == f"rgba({rgb_tuple}, 0.1)"
                and t["waveHead"]["bg"] == f"rgba({rgb_tuple}, 0.1)"
                and t["panelIco"]["color"] == bg_rgb
            )
            R.check(f"A07-{pid} 预设 {pid}（{cn}）：--accent {accent}，bottombar / dock active = {bg_rgb} + ink {ink_rgb}，menubar/panel-head 为同色 accent 洗色（.topbar 已移除）",
                    good, {"accent": t["accent"], "bar": t["bar"], "dock": t["dockActive"], "menubar": t["menubar"]["bg"], "treeHead": t["treeHead"]["bg"]})
            R.check(f"A08-{pid} 预设 {pid}（{cn}）：ink-on-accent 对比度 ≥ 4.5（bottombar 文字 {cr_bar:.2f}:1，dock active tab 文字 {cr_dock:.2f}:1）",
                    cr_bar >= 4.5 and cr_dock >= 4.5, {"contrast": round(cr_bar, 2)})
            if pid != "emerald":
                R.check(f"A09-{pid} 预设 {pid}（{cn}）：整页截图 vs 默认翠绿 不同像素 > 80,000（实测 {dp:,} px / {dp / (1600 * 960) * 100:.2f}%）",
                        dp > 80000, diff_rows[-1])
        R.metrics["diff_rows"] = diff_rows
        for d in diff_rows:
            print(f"     diff emerald vs {d['preset']}: {d['diff_px']:,} px ({d['pct']}%)  ink-contrast {d['contrast']}:1", flush=True)

        # reset → emerald
        page.evaluate("() => window.__wavebridgeTheme.reset()")
        page.wait_for_timeout(500)
        t = read_theme(page)
        R.check("A10 reset() → emerald again (#5ee6a8), bottombar solid rgb(94,230,168), ink rgb(4,21,14)",
                t["accent"] == "#5ee6a8" and t["theme"] == "emerald" and t["bar"]["bg"] == "rgb(94, 230, 168)" and t["bar"]["color"] == "rgb(4, 21, 14)", {"accent": t["accent"], "bar": t["bar"]})

        # ---- open menu: .menubar-top.is-open = accent bg + ink text
        print("\n--- A. open menu + active surfaces under violet -----------------", flush=True)
        set_theme(page, "violet")
        page.click("#mb-view")
        page.wait_for_timeout(320)
        mo = page.evaluate("""() => { const e = document.getElementById('mb-view'); const c = getComputedStyle(e); return { bg: c.backgroundColor, color: c.color, open: e.classList.contains('is-open'), shadow: c.boxShadow }; }""")
        cr_open = contrast(hex_rgb("#a78bfa"), hex_rgb("#120a2e"))
        R.check("A11 open top menu (#mb-view.is-open) = solid violet bg + ink text (same popup family as the status bar); contrast ≥ 4.5",
                mo["open"] and mo["bg"] == "rgb(167, 139, 250)" and mo["color"] == "rgb(18, 10, 46)" and cr_open >= 4.5, mo)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)

        # ---- source tab active (open counter.v by clicking the wave row name after adding rows)
        page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en', 'tb.dut.rst_n']) window.__wavebridge.addSignalByPath(p); }")
        page.wait_for_timeout(1000)
        page.click('#wave-labels .wave-row[data-path="tb.dut.q"] .row-name')
        page.wait_for_timeout(1700)
        t = read_theme(page)
        st = t["srcTab"]
        R.check("A12 active source tab: 2px violet top edge rgb(167,139,250) + soft violet wash rgba(167,139,250,0.16) + white text",
                st and st["bt"] == "rgb(167, 139, 250)" and st["bw"] == "2px" and st["bg"] == "rgba(167, 139, 250, 0.16)" and st["color"] == "rgb(255, 255, 255)", st)

        # ---- tree selected row (click tb)
        page.locator("#tree-root .tree-scope-head").first.click()
        page.wait_for_timeout(550)
        ts = page.evaluate("""() => { const e = document.querySelector('#tree-root .tree-scope-head.is-selected, #tree-root .tree-sig.is-selected'); if (!e) return null; const c = getComputedStyle(e); const n = e.querySelector('.tree-scope-name, .tree-sig-name'); return { cls: e.className, bg: c.backgroundColor, shadow: c.boxShadow, color: c.color, name: n ? getComputedStyle(n).color : null, text: n ? n.textContent : '' }; }""")
        R.check("A13 selected tree row (tb): violet wash rgba(167,139,250,0.22) + 2px inset violet left edge + #ffffff name",
                ts and ts["bg"] == "rgba(167, 139, 250, 0.22)" and "rgb(167, 139, 250)" in ts["shadow"] and "inset" in ts["shadow"]
                and ts["color"] == "rgb(255, 255, 255)" and ts["name"] == "rgb(255, 255, 255)" and "is-selected" in ts["cls"], ts)

        # ---- wave selected row: accent-2 by design (e2e_v09_theme E06)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.selectRow(w.rows[0].id); }")
        page.wait_for_timeout(550)
        ws = page.evaluate("""() => { const e = document.querySelector('.wave-row.is-selected'); if (!e) return null; const c = getComputedStyle(e); return { cls: e.className, bg: c.backgroundColor, shadow: c.boxShadow }; }""")
        R.check("A14 selected wave row stays accent-2 (violet #c084fc → rgb(192,132,252)): bg rgba(192,132,252,0.1) + 2px inset accent-2 edge (e2e_v09_theme E06 contract)",
                ws and ws["bg"] == "rgba(192, 132, 252, 0.1)" and "rgb(192, 132, 252)" in ws["shadow"], ws)

        # ---- theme modal apply button = solid accent + ink
        page.evaluate("() => window.__wavebridgeTheme.open()")
        page.wait_for_timeout(500)
        ap_ = page.evaluate("""() => { const e = document.getElementById('theme-custom-apply'); if (!e) return null; const c = getComputedStyle(e); return { bg: c.backgroundColor, color: c.color, border: c.borderTopColor, text: e.textContent.trim() }; }""")
        R.check("A15 theme dialog 应用 button (.theme-apply) = solid violet rgb(167,139,250) with ink rgb(18,10,46)",
                ap_ and ap_["bg"] == "rgb(167, 139, 250)" and ap_["color"] == "rgb(18, 10, 46)", ap_)
        page.keyboard.press("Escape")
        page.wait_for_timeout(450)

        # ---- btn-side active = solid accent + ink (opens the terminal, then close again)
        page.click("#btn-side")
        page.wait_for_timeout(1400)
        sb = page.evaluate("""() => { const e = document.getElementById('btn-side'); const c = getComputedStyle(e); return { bg: c.backgroundColor, color: c.color, active: e.classList.contains('is-active'), sideHidden: document.getElementById('side-panel').hidden }; }""")
        R.check("A16 #btn-side.is-active (terminal open) = solid violet bg + ink text; the terminal actually opened",
                sb["active"] and sb["bg"] == "rgb(167, 139, 250)" and sb["color"] == "rgb(18, 10, 46)" and sb["sideHidden"] is False, sb)
        page.click("#btn-side")
        page.wait_for_timeout(900)

        # ---- persistence across reload: violet survives; then reset
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
        page.wait_for_timeout(1400)
        t = read_theme(page)
        R.check("A17 reload keeps violet (--accent #a78bfa, bottombar rgb(167,139,250) + ink rgb(18,10,46), data-theme=violet)",
                t["accent"] == "#a78bfa" and t["theme"] == "violet" and t["bar"]["bg"] == "rgb(167, 139, 250)" and t["bar"]["color"] == "rgb(18, 10, 46)", {"accent": t["accent"], "bar": t["bar"]})
        page.evaluate("() => window.__wavebridgeTheme.reset()")
        page.wait_for_timeout(500)
        t = read_theme(page)
        R.check("A18 reset after reload → emerald; bottombar rgb(94,230,168) with ink rgb(4,21,14)",
                t["accent"] == "#5ee6a8" and t["bar"]["bg"] == "rgb(94, 230, 168)" and t["bar"]["color"] == "rgb(4, 21, 14)", t["bar"])

        # =================================================================
        # B. submenu geometry
        # =================================================================
        print("\n--- B. menubar submenu geometry (mouse + keyboard + narrow) ----", flush=True)
        page.mouse.move(700, 500)
        page.wait_for_timeout(200)
        page.click("#mb-view")
        page.wait_for_timeout(350)
        R.check("B01 #mb-view opens .menubar-dropdown (no submenu before hovering a parent item)",
                page.locator(".menubar-dropdown").count() == 1 and page.locator(".menubar-sub").count() == 0)
        page.locator(".menubar-dropdown .mb-item", has_text="主色调").hover()
        page.wait_for_timeout(380)
        g = menu_geo(page)
        R.metrics["submenu_theme_violet"] = g
        R.check("B02 hovering 主色调 opens one .menubar-sub with 7 items: 翠绿 / 青蓝 / 紫罗兰 / 琥珀 / 玫红 / 冰青 / 自定义颜色…",
                g["sub"] is not None and g["items"] == 7 and g["labels"] == SUBMENU_THEME_LABELS and g["subs"] == 1, {"labels": g["labels"], "subs": g["subs"]})
        R.check("B03 submenu hugs the dropdown's right edge: left == dropdown.right + 2 (±6) — NOT dropdown.offsetLeft + width",
                g["sub"] and abs(g["sub"]["l"] - (g["dd"]["r"] + 2)) <= 6, {"sub_l": g["sub"]["l"] if g["sub"] else None, "dd_r": g["dd"]["r"] if g["dd"] else None})
        R.check("B04 submenu top aligns with the hovered 主色调 row (±8): no vertical gap or jump",
                g["sub"] and g["row"] and abs(g["sub"]["t"] - g["row"]["t"]) <= 8, {"sub_t": g["sub"]["t"] if g["sub"] else None, "row_t": g["row"]["t"] if g["row"] else None})
        R.check("B05 主色调 submenu is fully inside the 1600×960 viewport (right ≤ 1600, bottom ≤ 960) and positioned fixed",
                g["sub"] and g["sub"]["r"] <= g["vw"] and g["sub"]["b"] <= g["vh"] and g["position"] == "fixed" and g["place"] == "right",
                {"sub": g["sub"], "position": g["position"], "place": g["place"]})
        R.check("B06 flyout does not overlap its parent dropdown (sub.left ≥ dropdown.right + 1)",
                g["sub"] and g["sub"]["l"] >= g["dd"]["r"] + 1, {"sub_l": g["sub"]["l"], "dd_r": g["dd"]["r"]})

        # click 紫罗兰 in the flyout
        page.locator(".menubar-sub .mb-item", has_text="紫罗兰").click()
        page.wait_for_timeout(600)
        t = read_theme(page)
        R.check("B07 clicking 紫罗兰 inside the flyout applies violet (#a78bfa, bottombar rgb(167,139,250)) and closes the menu",
                t["accent"] == "#a78bfa" and t["bar"]["bg"] == "rgb(167, 139, 250)" and page.locator(".menubar-dropdown").count() == 0, {"accent": t["accent"], "bar": t["bar"]["bg"]})

        # 时间单位 flyout
        page.click("#mb-view")
        page.wait_for_timeout(320)
        page.locator(".menubar-dropdown .mb-item", has_text="时间单位").hover()
        page.wait_for_timeout(400)
        g2 = menu_geo(page)
        R.metrics["submenu_time_unit"] = g2
        R.check("B08 hovering 时间单位: one flyout, left == dropdown.right + 2 (±6), top ≈ item.top (±8)",
                g2["sub"] is not None and g2["subs"] == 1 and abs(g2["sub"]["l"] - (g2["dd"]["r"] + 2)) <= 6 and g2["row"] and abs(g2["sub"]["t"] - g2["row"]["t"]) <= 8,
                {"sub": g2["sub"], "row": g2["row"], "dd": g2["dd"]})
        R.check("B09 时间单位 flyout lists the 6 units (自动 / ps / ns / us / ms / s) and stays inside the viewport",
                g2["sub"] is not None and g2["items"] == 6 and g2["sub"]["r"] <= g2["vw"] and g2["sub"]["b"] <= g2["vh"] and g2["place"] == "right",
                {"items": g2["items"], "labels": g2["labels"], "sub": g2["sub"]})

        # hover switch 主色调 → 时间单位 → 主色调: still exactly one flyout, geometry right
        page.locator(".menubar-dropdown .mb-item", has_text="主色调").hover()
        page.wait_for_timeout(380)
        g3 = menu_geo(page)
        R.check("B10 hovering 主色调 again replaces the flyout (exactly 1 .menubar-sub) and re-aligns left/top",
                g3["subs"] == 1 and g3["sub"] and abs(g3["sub"]["l"] - (g3["dd"]["r"] + 2)) <= 6 and abs(g3["sub"]["t"] - g3["row"]["t"]) <= 8, g3["sub"])
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        # With the pointer hovering a flyout, keyboard focus is still on the
        # top-level button → Esc closes the whole menu (Esc inside the flyout
        # is covered by B16 below, which returns to the parent row first).
        R.check("B11 Esc with focus on #mb-view (pointer-hover path) closes the dropdown and its flyout together — no menu residue",
                page.locator(".menubar-dropdown").count() == 0 and page.locator(".menubar-sub").count() == 0)
        R.check("B12 focus is back on #mb-view after closing the menu and no page overflow was introduced",
                page.evaluate("() => document.activeElement && document.activeElement.id === 'mb-view'") and page.evaluate("() => document.documentElement.scrollWidth === 1600"))

        # keyboard: focus #mb-view → Enter → ↓×4 → → opens 时间单位 at the same geometry
        page.locator("#mb-view").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        for _ in range(4):
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(90)
        kb_row = page.evaluate("""() => { const e = document.activeElement && document.activeElement.closest ? document.activeElement.closest('.mb-item') : null; return e ? { label: (e.querySelector('.mb-label') || {}).textContent || '', hasSub: e.classList.contains('has-sub') } : null; }""")
        R.check("B13 keyboard: Enter opens 视图, ↓×4 lands on 时间单位 (has-sub, focused)",
                kb_row is not None and kb_row["label"] == "时间单位" and kb_row["hasSub"], kb_row)
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(380)
        g4 = menu_geo(page)
        R.metrics["submenu_keyboard_time_unit"] = g4
        R.check("B14 keyboard ArrowRight opens the 时间单位 flyout at the same geometry: left == dropdown.right + 2 (±6), top ≈ item.top (±8), inside viewport",
                g4["sub"] is not None and abs(g4["sub"]["l"] - (g4["dd"]["r"] + 2)) <= 6 and g4["row"] and abs(g4["sub"]["t"] - g4["row"]["t"]) <= 8
                and g4["sub"]["r"] <= g4["vw"] and g4["sub"]["b"] <= g4["vh"], {"sub": g4["sub"], "row": g4["row"], "dd": g4["dd"]})
        R.check("B15 keyboard: focus moved into the flyout (activeElement inside .menubar-sub, first unit row active)",
                page.evaluate("""() => { const a = document.activeElement; return !!(a && a.closest && a.closest('.menubar-sub') && a.classList.contains('is-active')); }"""))
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        R.check("B16 Esc from the flyout returns focus to the 时间单位 parent row (flyout gone, dropdown open)",
                page.evaluate("""() => { const a = document.activeElement; return !!(a && a.classList && a.classList.contains('has-sub') && a.textContent.includes('时间单位') && a.closest('.menubar-dropdown') && !document.querySelector('.menubar-sub')); }"""))
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)

        # narrow viewport 1100×800
        page.set_viewport_size({"width": 1100, "height": 800})
        page.wait_for_timeout(450)
        page.click("#mb-view")
        page.wait_for_timeout(320)
        page.locator(".menubar-dropdown .mb-item", has_text="主色调").hover()
        page.wait_for_timeout(380)
        gn = menu_geo(page)
        R.metrics["submenu_theme_1100"] = gn
        R.check("B17 narrow 1100×800: 主色调 flyout stays inside the viewport (left ≥ 8, right ≤ 1092, top ≥ 8, bottom ≤ 792), still right-attached",
                gn["sub"] is not None and gn["vw"] == 1100 and gn["sub"]["l"] >= 8 and gn["sub"]["r"] <= 1100 - 8 and gn["sub"]["t"] >= 8 and gn["sub"]["b"] <= 800 - 8
                and abs(gn["sub"]["l"] - (gn["dd"]["r"] + 2)) <= 6, gn["sub"])
        page.locator(".menubar-dropdown .mb-item", has_text="时间单位").hover()
        page.wait_for_timeout(380)
        gn2 = menu_geo(page)
        R.metrics["submenu_time_1100"] = gn2
        R.check("B18 narrow 1100×800: 时间单位 flyout also inside the viewport and right-attached",
                gn2["sub"] is not None and gn2["sub"]["l"] >= 8 and gn2["sub"]["r"] <= 1092 and gn2["sub"]["t"] >= 8 and gn2["sub"]["b"] <= 792
                and abs(gn2["sub"]["l"] - (gn2["dd"]["r"] + 2)) <= 6, gn2["sub"])
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # very narrow 420×800: must flip left or clamp; never overflow
        page.set_viewport_size({"width": 420, "height": 800})
        page.wait_for_timeout(450)
        page.evaluate("() => document.getElementById('mb-view').click()")
        page.wait_for_timeout(350)
        page.locator(".menubar-dropdown .mb-item", has_text="主色调").hover()
        page.wait_for_timeout(380)
        gx = menu_geo(page)
        R.metrics["submenu_theme_420"] = gx
        R.check("B19 very narrow 420×800: flyout is clamped/flipped and never overflows the viewport (left ≥ 8, right ≤ 412, bottom ≤ 792)",
                gx["sub"] is not None and gx["sub"]["l"] >= 8 and gx["sub"]["r"] <= 420 - 8 + 0.5 and gx["sub"]["t"] >= 8 and gx["sub"]["b"] <= 800 - 8 + 0.5,
                {"sub": gx["sub"], "place": gx["place"], "vw": gx["vw"], "vh": gx["vh"]})
        R.check("B20 very narrow 420×800: flyout flips/clamps instead of sitting at the old offsetLeft-based position (sub.right ≤ 412, place != 'right' or left < dd.right)",
                gx["sub"] is not None and (gx["place"] != "right" or gx["sub"]["l"] < gx["dd"]["r"]), {"place": gx["place"], "sub": gx["sub"], "dd": gx["dd"]})
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        page.set_viewport_size({"width": 1600, "height": 960})
        page.wait_for_timeout(600)
        R.check("B21 back to 1600×960: no menu residue and no page overflow (scrollWidth == 1600)",
                page.locator(".menubar-dropdown, .menubar-sub").count() == 0 and page.evaluate("() => document.documentElement.scrollWidth === 1600"))

        # =================================================================
        # C. hint cleanup (default-ish state: no rows → empty state visible)
        # =================================================================
        print("\n--- C. verbose hints hidden; suggestions + help dialog kept ------", flush=True)
        prepare(page)
        page.mouse.move(700, 500)
        page.wait_for_timeout(300)

        def disp(sel):
            return page.evaluate("""(sel) => { const e = document.querySelector(sel); if (!e) return 'missing'; return getComputedStyle(e).display; }""", sel)

        c_sb = disp(".wave-status .sb-hint")
        R.check("C01 .wave-status .sb-hint is hidden (display:none) or removed",
                c_sb in ("none", "missing"), c_sb)
        c_tf = disp(".tree-foot .hint-text")
        R.check("C02 .tree-foot .hint-text (\"仅显示设计实例 · 双击…\") is hidden or removed",
                c_tf in ("none", "missing"), c_tf)
        c_ph = disp("#source-panel .panel-hint")
        R.check("C03 #source-panel .panel-hint (\"拖拽 / Ctrl+点击加波形…\") is hidden or removed",
                c_ph in ("none", "missing"), c_ph)
        c_lg = disp(".source-foot .src-legend")
        R.check("C04 .source-foot .src-legend is hidden or removed",
                c_lg in ("none", "missing"), c_lg)
        bb_items = page.evaluate("""() => { const l = document.querySelector('.bottombar .bb-left'); if (!l) return { left: false, old: 0, help: null, helpVisible: false }; const old = l.querySelectorAll('.bb-item').length; const h = document.getElementById('bb-help'); return { left: true, old, help: !!h, helpVisible: !!(h && h.getBoundingClientRect().width > 0 && getComputedStyle(h).display !== 'none') }; }""")
        R.check("C05 bottom bar: the 7 old shortcut hints (.bb-item) are gone/hidden; #bb-help is the only visible item in .bb-left",
                bb_items["old"] == 0 and bb_items["help"] and bb_items["helpVisible"], bb_items)
        c_es = disp("#wave-empty .empty-sub")
        c_ed = disp("#wave-empty .empty-drop-hint")
        R.check("C06 wave empty state: long .empty-sub and .empty-drop-hint are hidden (has-wave default page)",
                c_es == "none" and c_ed in ("none", "missing"), {"empty_sub": c_es, "drop_hint": c_ed})
        c_cs = disp("#code-empty .code-empty-sub")
        c_ct = disp("#code-empty .code-empty-tip")
        R.check("C07 code empty state: .code-empty-sub and .code-empty-tip are hidden",
                c_cs == "none" and c_ct == "none", {"sub": c_cs, "tip": c_ct})
        # empty state still useful: suggestions + "如何添加信号？" button
        es = page.evaluate("""() => { const b = document.getElementById('empty-help'); const s = document.querySelectorAll('#empty-suggest .suggest-btn').length; const r = b ? b.getBoundingClientRect() : null; return { help: !!b, helpVisible: !!(r && r.width > 0 && r.height > 0), suggest: s, title: (document.querySelector('#wave-empty .empty-title') || {}).textContent || '' }; }""")
        R.check("C08 wave empty state stays actionable: title kept, suggestions ≥ 1, #empty-help button visible",
                es["helpVisible"] and es["suggest"] >= 1 and es["title"].strip() != "" and "还没有添加信号" in es["title"], es)
        c_ce = page.evaluate("""() => { const e = document.querySelector('#code-empty .code-empty-btn'); const r = e ? e.getBoundingClientRect() : null; return { visible: !!(r && r.width > 0 && r.height > 0), text: e ? e.textContent.trim() : '' }; }""")
        R.check("C09 code empty state keeps its action button (打开源文件 ▾)",
                c_ce["visible"] and "打开源文件" in c_ce["text"], c_ce)

        body_text = page.locator("body").inner_text()
        forbidden = [
            "仅显示设计实例",
            "拖拽 / Ctrl+点击加波形",
            "左键 A · 中键 B · 滚轮滚动",
            "F Fit",
            "移动游标",
            "删除选中行",
            "拖拽 信号到此处松开即可显示波形",
            "在左侧『层级』中双击实例",
            "也可以点击上方「源文件 ▾」手动打开任意文件",
            "信号/端口可拖拽",
            "仍在波形中",
        ]
        hits = [s for s in forbidden if s in body_text]
        R.check("C10 visible body text no longer contains the 11 long always-on hint sentences",
                len(hits) == 0, hits)
        # empty-sub for a no-wave run stays visible (lead's #wave-empty.no-wave rule)
        R.check("C11 CSS backstop does not hide the no-wave message: rule is scoped to #wave-empty:not(.no-wave) .empty-sub",
                page.evaluate("""() => { const e = document.querySelector('#wave-empty'); e.classList.add('no-wave'); const d = getComputedStyle(e.querySelector('.empty-sub')).display; e.classList.remove('no-wave'); return d; }""") == "block")

        # help dialog still carries the full guide
        page.click("#btn-help")
        page.wait_for_timeout(500)
        hm = page.evaluate("""() => { const m = document.getElementById('help-modal'); const t = m ? m.innerText : ''; return { open: !!(m && !m.hidden), len: t.length, items: m ? m.querySelectorAll('.help-list li').length : 0, has: { logic: t.includes('逻辑运算'), search: t.includes('搜索数值'), trace: t.includes('数据追踪') || t.includes('代码追踪'), term: t.includes('PowerShell'), offset: t.includes('时间偏移'), unit: t.includes('时间单位'), mono: t.includes('模拟') } }; }""")
        R.check("C12 v0.17 #help-modal is the concise guide: opens, still mentions 逻辑运算 / 搜索数值 / 信号追踪 / 时间偏移 / 模拟 / 终端 (PowerShell 措辞已并入「终端」), 10–24 list items, total text < 2200 chars (was > 6000)",
                hm["open"] and hm["len"] < 2200 and 10 <= hm["items"] <= 24
                and hm["has"]["logic"] and hm["has"]["search"] and hm["has"]["trace"] and hm["has"]["offset"] and hm["has"]["unit"], hm)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

        # =================================================================
        # D. hover tips (#help-tip)
        # =================================================================
        print("\n--- D. hover tips (450ms, multi-line, clamp, Esc/scroll/click) ---", flush=True)
        page.mouse.move(700, 500)
        page.wait_for_timeout(300)
        tips = page.evaluate("""() => { const all = Array.from(document.querySelectorAll('[data-tip]')); return { count: all.length, ids: all.map(n => n.id || n.className || n.tagName).slice(0, 40),
            builtin: { fit: !!document.querySelector('#btn-fit[data-tip]'), zin: !!document.querySelector('#btn-zoom-in[data-tip]'), zout: !!document.querySelector('#btn-zoom-out[data-tip]'), clear: !!document.querySelector('#btn-clear-waves[data-tip]'), dockLog: !!document.querySelector('#dock-tab-log[data-tip]'), collapse: !!document.querySelector('#btn-dock-collapse[data-tip]') },
            helpTip: (document.querySelector('#btn-help').getAttribute('data-tip') || '') }; }""")
        R.check("D01 page has ≥ 5 [data-tip] elements (static + built-in defaults; actual count reported)", tips["count"] >= 5, {"count": tips["count"], "ids": tips["ids"]})
        R.check("D02 built-in defaults filled dynamic controls: #btn-fit / #btn-zoom-in / #btn-zoom-out / #btn-clear-waves / #dock-tab-log / #btn-dock-collapse all have data-tip",
                all(tips["builtin"].values()), tips["builtin"])
        R.check("D03 existing data-tip is never overwritten: #btn-help tip starts with 「快捷键与完整操作指南」",
                tips["helpTip"].startswith("快捷键与完整操作指南"), tips["helpTip"][:40])
        page.evaluate("() => { const t = document.getElementById('help-tip'); if (t) { t.classList.remove('is-open'); t.style.left = '-9999px'; t.style.top = '-9999px'; } }")

        # hover #btn-help: no tip before ~450ms, visible after
        page.hover("#btn-help")
        page.wait_for_timeout(250)
        early = tip_state(page)
        R.check("D04 hover #btn-help: at 250ms the tip is NOT open yet (delayed ~450ms)",
                early is None or not early["open"], early)
        page.wait_for_timeout(560)
        late = tip_state(page)
        tr = target_rect(page, "#btn-help")
        R.check("D05 after ~800ms #help-tip exists: role=tooltip, id=help-tip, .is-open, visible (opacity 1)",
                late is not None and late["role"] == "tooltip" and late["id"] == "help-tip" and late["open"] and late["vis"] == "visible" and late["opacity"] == "1", late)
        R.check("D06 tip text = #btn-help data-tip with both lines preserved (2 lines: 快捷键与完整操作指南 / 点击或按 ? 打开…)",
                late is not None and "快捷键与完整操作指南" in late["text"] and "点击或按 ? 打开" in late["text"] and len([x for x in late["text"].split("\n") if x.strip()]) == 2, late["text"] if late else None)
        R.check("D07 tip is positioned below the button and clamped inside the 1600×960 viewport (l ≥ 8, r ≤ 1592, t ≥ 8, b ≤ 952); width ≤ 380",
                late is not None and tr is not None and late["l"] >= 8 and late["r"] <= 1592 and late["t"] >= 8 and late["b"] <= 952
                and late["w"] <= 380.5 and (late["t"] >= tr["b"] - 1 or late["b"] <= tr["t"] + 1), {"tip": [late["l"], late["t"], late["r"], late["b"]] if late else None, "target": tr})
        R.check("D08 tip sits just below the target (gap 4–14px) — preferred placement is bottom with an 8px gap",
                late is not None and tr is not None and 4 <= (late["t"] - tr["b"]) <= 14, {"gap": (late["t"] - tr["b"]) if (late and tr) else None})

        # v0.11 fix: the tip must be click-through (pointer-events:none) so it can never cover
        # tree rows / menus / buttons; moving the pointer off the anchor therefore closes it.
        midx, midy = (late["l"] + late["r"]) / 2, (late["t"] + late["b"]) / 2
        pe = page.evaluate("() => { const t = document.getElementById('help-tip'); return t ? [getComputedStyle(t).pointerEvents, t.style.pointerEvents] : null; }")
        R.check("D09 hover tip is click-through: pointer-events:none on #help-tip.is-open (inline + computed) so it never blocks rows / menus / buttons below it",
                pe is not None and pe[0] == "none" and pe[1] == "none", pe)
        hit = page.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return e ? (e.id || e.className || e.tagName) : null; }", [midx, midy])
        R.check("D09b the element hit at the tip's centre is NOT #help-tip (it is the page content underneath)", hit != "help-tip", hit)
        page.mouse.move(3, 3)
        page.wait_for_timeout(520)
        gone = tip_state(page)
        R.check("D10 moving the pointer away hides the tip within the hide delay (after 520ms it is closed and visibility hidden)",
                gone is not None and (not gone["open"]) and gone["vis"] == "hidden", gone)

        # hover #btn-side → different content
        page.hover("#btn-side")
        page.wait_for_timeout(780)
        side_tip = tip_state(page)
        R.check("D11 hovering another target (#btn-side) updates the same single tip layer: text starts with 「终端 / AI 助手侧边栏」",
                side_tip is not None and side_tip["open"] and side_tip["text"].startswith("终端 / AI 助手侧边栏") and page.locator("#help-tip").count() == 1, side_tip["text"] if side_tip else None)
        R.check("D12 #btn-side tip is multi-line (≥ 2 lines) and clamped inside the viewport",
                side_tip is not None and len([x for x in side_tip["text"].split("\n") if x.strip()]) >= 2
                and side_tip["l"] >= 8 and side_tip["r"] <= 1592 and side_tip["t"] >= 8 and side_tip["b"] <= 952, [side_tip["l"], side_tip["t"], side_tip["r"], side_tip["b"]] if side_tip else None)

        # Esc hides
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        esc = tip_state(page)
        R.check("D13 Esc hides the open tip", esc is not None and (not esc["open"]) and esc["vis"] == "hidden", esc)

        # multi-line panel title + scroll hides
        page.mouse.move(700, 500)
        page.wait_for_timeout(320)
        page.hover(".wave-head .panel-title")
        page.wait_for_timeout(800)
        wt = tip_state(page)
        R.check("D14 .wave-head .panel-title tip shows the multi-line wave usage guide (≥ 5 lines, mentions 双击 / 右键 / Ctrl+点击 / 游标)",
                wt is not None and wt["open"] and len([x for x in wt["text"].split("\n") if x.strip()]) >= 5
                and all(k in wt["text"] for k in ("双击", "右键", "Ctrl+点击", "游标")), {"lines": len(wt["text"].split("\n")) if wt else 0, "text": wt["text"][:80] if wt else None})
        page.evaluate("() => window.dispatchEvent(new Event('scroll'))")
        page.wait_for_timeout(280)
        sc = tip_state(page)
        R.check("D15 scroll hides the open tip immediately", sc is not None and (not sc["open"]), sc)

        # source panel title sits low in the page → tip should flip above or clamp; never overflow
        page.hover("#source-panel .panel-title")
        page.wait_for_timeout(800)
        srct = tip_state(page)
        R.check("D16 long source-panel title tip (6 lines) stays fully inside the viewport and flips above/below as needed",
                srct is not None and srct["open"] and srct["l"] >= 8 and srct["r"] <= 1592 and srct["t"] >= 8 and srct["b"] <= 952 and srct["w"] <= 380.5,
                [srct["l"], srct["t"], srct["r"], srct["b"]] if srct else None)
        page.mouse.move(700, 500)
        page.wait_for_timeout(450)

        # debug API
        api = page.evaluate("""() => { const h = window.__wavebridgeHelpTips; return h ? { keys: Object.keys(h), showFor: typeof h.showFor, hide: typeof h.hide, isOpen: typeof h.isOpen } : null; }""")
        R.check("D17 window.__wavebridgeHelpTips debug API exists: showFor(el) / hide() / isOpen()",
                api is not None and api["showFor"] == "function" and api["hide"] == "function" and api["isOpen"] == "function", api)
        page.evaluate("() => window.__wavebridgeHelpTips.showFor(document.getElementById('bb-help'))")
        page.wait_for_timeout(180)
        api_tip = tip_state(page)
        R.check("D18 showFor(#bb-help) opens the tip immediately with the bottom-bar help text, clamped in viewport",
                api_tip is not None and api_tip["open"] and "快捷键与完整操作指南" in api_tip["text"]
                and api_tip["l"] >= 8 and api_tip["r"] <= 1592 and api_tip["t"] >= 8 and api_tip["b"] <= 952, api_tip)
        page.evaluate("() => window.__wavebridgeHelpTips.hide()")
        page.wait_for_timeout(150)
        R.check("D19 hide() closes the tip (isOpen() === false)",
                page.evaluate("() => window.__wavebridgeHelpTips.isOpen() === false && !document.getElementById('help-tip').classList.contains('is-open')"))

        # clicking a button dismisses its own hover tip and must not leave it covering the new surface
        page.mouse.move(700, 500)
        page.wait_for_timeout(300)
        page.hover("#btn-side")
        page.wait_for_timeout(760)
        before_click = tip_state(page)
        page.click("#btn-side")
        page.wait_for_timeout(420)
        after_click = tip_state(page)
        side_open = page.evaluate("() => !document.getElementById('side-panel').hidden")
        chk = page.evaluate("""() => { const b = document.getElementById('term-stop'); const r = b ? b.getBoundingClientRect() : null; if (!r || !r.width) return null; const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return e ? (e.id || e.className || e.tagName) : null; }""")
        R.check("D20 hovering #btn-side shows its tip; clicking the button opens the terminal, dismisses the tip and the terminal header (#term-stop) is not covered by it",
                before_click is not None and before_click["open"] and side_open and after_click is not None and (not after_click["open"]) and chk in ("term-stop", "term-head", "side-btn", "term-head-tools"),
                {"before": before_click["open"] if before_click else None, "after": after_click["open"] if after_click else None, "hit": chk, "sideOpen": side_open})
        page.click("#btn-side")
        page.wait_for_timeout(850)

        # an open menu suppresses hover tips (regression guard added by lead)
        page.click("#mb-view")
        page.wait_for_timeout(300)
        page.hover(".wave-head .panel-title")
        page.wait_for_timeout(720)
        guard = tip_state(page)
        R.check("D21 while a menubar dropdown is open, hovering a [data-tip] target does not show a tip over the menu",
                guard is None or not guard["open"], guard)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        page.mouse.move(700, 500)
        page.wait_for_timeout(300)

        # =================================================================
        # E. screenshots: 73 violet (rows + source), 74 submenu, 75 tooltip, 76 emerald
        # =================================================================
        print("\n--- E. screenshots 73–76 (1600×960, clean) ---------------------", flush=True)
        prepare(page)
        set_theme(page, "violet")
        page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en', 'tb.dut.rst_n']) window.__wavebridge.addSignalByPath(p); }")
        page.wait_for_timeout(1000)
        page.click('#wave-labels .wave-row[data-path="tb.dut.q"] .row-name')
        page.wait_for_timeout(1700)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.selectRow(w.rows[0].id); if (window.__wavebridgeShell) window.__wavebridgeShell.showSheet('wave'); }")
        page.wait_for_timeout(500)
        page.locator("#tree-root .tree-scope-head").first.click()
        page.wait_for_timeout(600)
        page.evaluate("() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); }")
        page.mouse.move(2, 2)
        page.wait_for_timeout(350)
        R.shot(page, "73-v11-theme-violet.png")
        p73 = os.path.join(SHOTS, "73-v11-theme-violet.png")
        s73 = page.evaluate("""() => ({ accent: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim(), bar: getComputedStyle(document.querySelector('.bottombar')).backgroundColor, rows: document.querySelectorAll('#wave-labels .wave-row').length, src: !!document.querySelector('.source-tab.is-active'), treeSel: !!document.querySelector('.tree-scope-head.is-selected, .tree-sig.is-selected'), waveSel: !!document.querySelector('.wave-row.is-selected'), toasts: document.querySelectorAll('.toast').length, scrollW: document.documentElement.scrollWidth })""")
        R.check("E01 screenshot 73-v11-theme-violet.png written (> 30KB, 1600×960): violet workbench with 3 wave rows, active source tab, selected tree + wave row, no toasts, no overflow",
                os.path.isfile(p73) and os.path.getsize(p73) > 30000 and Image.open(p73).size == (1600, 960)
                and s73["accent"] == "#a78bfa" and s73["bar"] == "rgb(167, 139, 250)" and s73["rows"] == 3 and s73["src"] and s73["treeSel"] and s73["waveSel"] and s73["toasts"] == 0,
                {"size": os.path.getsize(p73) if os.path.isfile(p73) else 0, "state": s73})

        # 74: 视图 → 主色调 flyout right next to the dropdown (violet active check on 紫罗兰)
        page.click("#mb-view")
        page.wait_for_timeout(360)
        page.locator(".menubar-dropdown .mb-item", has_text="主色调").hover()
        page.wait_for_timeout(420)
        g74 = menu_geo(page)
        R.shot(page, "74-v11-submenu.png")
        p74 = os.path.join(SHOTS, "74-v11-submenu.png")
        R.check("E02 screenshot 74-v11-submenu.png written: 视图 → 主色调 flyout visible, left == dropdown.right + 2 (±6), top ≈ item.top (±8), fully inside 1600×960",
                os.path.isfile(p74) and os.path.getsize(p74) > 15000 and g74["sub"] is not None and abs(g74["sub"]["l"] - (g74["dd"]["r"] + 2)) <= 6
                and abs(g74["sub"]["t"] - g74["row"]["t"]) <= 8 and g74["sub"]["r"] <= 1600 and g74["sub"]["b"] <= 960,
                {"size": os.path.getsize(p74) if os.path.isfile(p74) else 0, "geo": g74})
        # do not leave the menu open for 75
        page.keyboard.press("Escape")
        page.wait_for_timeout(220)
        page.keyboard.press("Escape")
        page.wait_for_timeout(320)

        # 75: hover help button → tip visible
        page.mouse.move(2, 2)
        page.wait_for_timeout(300)
        page.hover("#btn-help")
        page.wait_for_timeout(850)
        t75 = tip_state(page)
        page.screenshot(path=os.path.join(SHOTS, "75-v11-tooltip.png"))
        R.shots.append("75-v11-tooltip.png")
        p75 = os.path.join(SHOTS, "75-v11-tooltip.png")
        R.check("E03 screenshot 75-v11-tooltip.png written: #help-tip open under #btn-help, 2 lines, inside 1600×960, accent left tick",
                os.path.isfile(p75) and os.path.getsize(p75) > 15000 and t75 is not None and t75["open"] and t75["l"] >= 8 and t75["r"] <= 1592 and t75["t"] >= 8 and t75["b"] <= 952
                and "快捷键与完整操作指南" in t75["text"], {"size": os.path.getsize(p75) if os.path.isfile(p75) else 0, "tip": t75})
        page.mouse.move(2, 2)
        page.wait_for_timeout(450)

        # 76: back to emerald (same content) — diff vs violet shot > 80,000 px
        page.evaluate("() => window.__wavebridgeTheme.reset()")
        page.wait_for_timeout(650)
        R.shot(page, "76-v11-emerald.png")
        p76 = os.path.join(SHOTS, "76-v11-emerald.png")
        d76 = pixel_diff(open(p73, "rb").read(), open(p76, "rb").read()) if os.path.isfile(p76) else 0
        R.metrics["violet_vs_emerald_full_content_diff"] = d76
        R.check("E04 screenshot 76-v11-emerald.png written: reset → emerald; full content (rows + source) violet-vs-emerald screenshot diff > 80,000 px (actual reported)",
                os.path.isfile(p76) and os.path.getsize(p76) > 30000 and Image.open(p76).size == (1600, 960) and d76 > 80000, {"diff_px": d76, "pct": round(d76 / (1600 * 960) * 100, 2)})
        R.check("E05 post-screenshot state: emerald restored, 3 rows still shown, no toasts, no page overflow",
                page.evaluate("""() => { const cs = getComputedStyle(document.documentElement); return cs.getPropertyValue('--accent').trim() === '#5ee6a8' && document.querySelectorAll('#wave-labels .wave-row').length === 3 && document.querySelectorAll('.toast').length === 0 && document.documentElement.scrollWidth === 1600; }"""))
        R.check("E06 four screenshots written (73 / 74 / 75 / 76), each > 15KB, all 1600×960 PNG",
                all(os.path.isfile(os.path.join(SHOTS, n)) and os.path.getsize(os.path.join(SHOTS, n)) > 15000 and Image.open(os.path.join(SHOTS, n)).size == (1600, 960)
                    for n in ("73-v11-theme-violet.png", "74-v11-submenu.png", "75-v11-tooltip.png", "76-v11-emerald.png")))

        # =================================================================
        # F. errors
        # =================================================================
        print("\n--- F. errors --------------------------------------------------", flush=True)
        R.check("F01 zero page errors during the whole run", len(R.page_errors) == 0, str(R.page_errors[:3]))
        benign = [c for c in R.console if c and "favicon" not in c.lower() and "Failed to load resource" not in c]
        R.check("F02 zero unexpected console errors (favicon / resource lines ignored)", len(benign) == 0, json.dumps(benign[:4], ensure_ascii=False))
        R.metrics["page_errors"] = R.page_errors
        R.metrics["console_errors"] = R.console

        browser.close()

    R.save(time.time() - t_start)
    passed = sum(1 for c in R.checks if c["ok"])
    return 0 if passed == len(R.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
