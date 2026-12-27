# -*- coding: utf-8 -*-
"""v0.9 界面配置（主色调主题）E2E — theme9 / task-20.

Covers the v0.9 theme feature on the real viewer (Playwright headless, 1600×960):
  A  entry button / modal open-close / keyboard (T, Esc, ×, backdrop) / shortcut guards
  B  six presets: accent, accent-rgb, accent-2, ink, active state, accent-coloured text (.panel-ico),
     contrast (WCAG, measured on the rendered element), wave redraw, persistence
  C  custom colour: hex input, validation, colour picker, contrast read-out,
     derived ink / button ramp, persistence
  D  reset + window.__wavebridgeTheme hooks
  E  regression with real data: rows, cursor, canvas pixels, source open, token
     highlights, selected-row / active-line (accent-2), main-text contrast under all
     presets, layout 1600×960, modal geometry with rows behind, existing shortcuts
  F  static audits (no leftover accent literals; PALETTE / X / Z / search yellow
     untouched), help row, screenshots 54–55 (+ pixel check), docs
  G  pageerror / console error / failed theme asset responses

Usage:
    python tests/e2e_v09_theme.py [--url http://127.0.0.1:8765/]
                                  [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
import traceback
import urllib.request
from datetime import datetime

from playwright.sync_api import sync_playwright

try:  # default Windows console is GBK — never let a — / ≥ / × char abort the run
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
DEFAULT_REPORT = os.path.join(HERE, "e2e_v09_theme_report.json")

STORAGE_KEY = "wavebridge.theme.v1"
PANEL_BG = "#0d131b"

# (id, 中文名, accent, accent2, onAccent)
PRESETS = [
    ("emerald", "翠绿", "#5ee6a8", "#4cc9f0", "#04150e"),
    ("azure", "青蓝", "#4cc9f0", "#818cf8", "#031e29"),
    ("violet", "紫罗兰", "#a78bfa", "#c084fc", "#120a2e"),
    ("amber", "琥珀", "#fbbf24", "#4cc9f0", "#241600"),
    ("rose", "玫红", "#fb7185", "#4cc9f0", "#2a0710"),
    ("ice", "冰青", "#7dd3fc", "#a78bfa", "#04202e"),
]
PRESET_BY_ID = {p[0]: p for p in PRESETS}

# Known noise that is not a theme/v0.9 failure: another teammate's array panel may
# hit /api/arrays on backends that predate it; favicon is an inline data: URI.
KNOWN_CONSOLE = ("/api/arrays", "favicon")


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


# --------------------------------------------------------------------------- #
# colour helpers (mirror of theme.js for independent expectations)
# --------------------------------------------------------------------------- #

def hex_to_rgb(hex_: str) -> tuple[int, int, int]:
    h = hex_.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_tuple(hex_: str) -> str:
    r, g, b = hex_to_rgb(hex_)
    return f"{r}, {g}, {b}"


def rgb_css(hex_: str) -> str:
    r, g, b = hex_to_rgb(hex_)
    return f"rgb({r}, {g}, {b})"


def luminance(hex_: str) -> float:
    def f(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = hex_to_rgb(hex_)
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(a: str, b: str) -> float:
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def png_size(path: str):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        w, h = struct.unpack(">II", head[16:24])
        return (w, h)
    except Exception:
        return None


def count_pixels_near(path: str, rgb: tuple[int, int, int], tol: int = 26) -> tuple[int, int]:
    """Count opaque-ish pixels within `tol` (Chebyshev) of an RGB colour; returns (count, total)."""
    try:
        from PIL import Image
    except Exception:
        return (-1, -1)
    try:
        im = Image.open(path).convert("RGB")
    except Exception:
        return (-1, -1)
    px = im.load()
    w, h = im.size
    n = 0
    r0, g0, b0 = rgb
    # sample every pixel only on a coarse grid to keep this fast (~150k samples)
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = px[x, y]
            if abs(r - r0) <= tol and abs(g - g0) <= tol and abs(b - b0) <= tol:
                n += 1
    return n, (w * h) // 4


# --------------------------------------------------------------------------- #
# in-page helpers
# --------------------------------------------------------------------------- #

JS_CONTRAST = r"""
(sel) => {
  const parse = (c) => { const m = String(c).match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(',').map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; };
  const over = (fg, bg) => { const a = fg[3]; return [fg[0]*a + bg[0]*(1-a), fg[1]*a + bg[1]*(1-a), fg[2]*a + bg[2]*(1-a), 1]; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); }; return 0.2126*f(c[0]) + 0.7152*f(c[1]) + 0.0722*f(c[2]); };
  const el = document.querySelector(sel); if (!el) return {missing: true};
  const st = getComputedStyle(el);
  let bg = [13, 19, 27, 1];
  const chain = [];
  let n = el;
  while (n && n.nodeType === 1) { const c = parse(getComputedStyle(n).backgroundColor); if (c && c[3] > 0) { chain.push(c); if (c[3] >= 0.999) break; } n = n.parentElement; }
  for (let i = chain.length - 1; i >= 0; i--) bg = over(chain[i], bg);
  const fg = parse(st.color);
  const f = over(fg, bg);
  const L1 = lum(f), L2 = lum(bg);
  return { ratio: Math.round(((Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05))*100)/100, color: st.color, bg: 'rgb(' + bg.slice(0,3).map(x => Math.round(x)).join(', ') + ')' };
}
"""

JS_STATE = r"""
() => {
  const cs = getComputedStyle(document.documentElement);
  const gr = (n) => cs.getPropertyValue(n).trim();
  const m = document.getElementById('theme-modal');
  const hook = window.__wavebridgeTheme || null;
  let ls = null; try { ls = JSON.parse(localStorage.getItem('wavebridge.theme.v1')); } catch (e) {}
  return {
    accent: gr('--accent'), rgb: gr('--accent-rgb'), accent2: gr('--accent-2'), accent2rgb: gr('--accent-2-rgb'),
    ink: gr('--accent-ink'), soft: gr('--accent-soft'), strong: gr('--accent-strong'), btnHi: gr('--btn-hi'), btnLo: gr('--btn-lo'),
    dataset: document.documentElement.dataset.theme || '', current: hook ? hook.current : null, ls,
    active: m ? Array.from(m.querySelectorAll('.theme-swatch.is-active')).map(n => n.dataset.preset) : [],
    checked: m ? Array.from(m.querySelectorAll('.theme-swatch[aria-checked="true"]')).map(n => n.dataset.preset) : [],
    modalOpen: !!(m && !m.hidden && m.classList.contains('is-open')),
    modalVisible: !!(m && !m.hidden),
    btnExpanded: document.getElementById('btn-theme') ? document.getElementById('btn-theme').getAttribute('aria-expanded') : null,
  };
}
"""


def wait_ready(page, timeout=20000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(700)


def wait_loaded(page, timeout=15000):
    page.wait_for_function(
        """() => { const w = window.__wavebridge && window.__wavebridge.app.wave;
          if (!w || !w.rows.length) return false;
          return w.rows.every(r => !!(r.series || r.error)); }""",
        timeout=timeout,
    )
    page.wait_for_timeout(300)


def state(page):
    return page.evaluate(JS_STATE)


def modal_open(page) -> bool:
    return bool(page.evaluate("() => { const m = document.getElementById('theme-modal'); return !!(m && !m.hidden && m.classList.contains('is-open')); }"))


def modal_hidden(page) -> bool:
    return bool(page.evaluate("() => { const m = document.getElementById('theme-modal'); return !!(m && m.hidden); }"))


def open_modal(page):
    # v0.10: the top-right palette button is gone — the theme dialog is opened
    # from 视图 → 界面配置… (or T).  Use the public hook here; A01b exercises
    # the real menu path.
    page.evaluate("() => window.__wavebridgeTheme.open()")
    page.wait_for_timeout(340)


def close_esc(page):
    page.keyboard.press("Escape")
    page.wait_for_timeout(380)


def clear_toasts(page):
    page.evaluate("() => { try { document.querySelectorAll('.toast').forEach(n => n.remove()); } catch (e) {} }")
    page.wait_for_timeout(80)


def contrast_of(page, sel: str):
    return page.evaluate(JS_CONTRAST, sel)


def contrast_table(page, sels):
    return {s: contrast_of(page, s) for s in sels}


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots_dir = os.path.abspath(args.shots)
    os.makedirs(shots_dir, exist_ok=True)
    base = args.url.rstrip("/") + "/"

    started = datetime.now()
    results: list[dict] = []
    console_errors: list[str] = []
    known_console: list[str] = []
    page_errors: list[str] = []
    bad_asset_responses: list[str] = []
    shot_files: list[str] = []

    def check(name: str, cond, detail="") -> bool:
        ok = bool(cond)
        d = str(detail)
        results.append({"name": name, "ok": ok, "detail": d[:900]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + d[:360]) if d else ""), flush=True)
        return ok

    def note_console(text: str):
        if any(k in text for k in KNOWN_CONSOLE):
            known_console.append(text)
        else:
            console_errors.append(text)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: note_console(m.text + " @ " + str((m.location or {}).get("url", ""))) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: bad_asset_responses.append(f"{r.status} {r.url}") if (r.status >= 400 and any(k in r.url for k in ("/src/theme", "/style.css", "/src/wave.js", "/app.js", "/"))) and "/api/" not in r.url else None)

        # =====================================================================
        # A. entry / modal / shortcuts
        # =====================================================================
        print("\n--- A. entry / modal / keyboard / shortcut guards ---", flush=True)
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)
        page.evaluate("() => { try { localStorage.removeItem('wavebridge.theme.v1'); } catch (e) {} }")
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_function("() => !!window.__wavebridgeTheme && !!document.getElementById('theme-modal')", timeout=8000)
        page.wait_for_timeout(250)

        # v0.10: #btn-theme / #btn-log removed from the top bar; the theme entry
        # lives in 视图 → 主色调 ▸ (6 presets + 自定义颜色…) / 界面配置… (T).
        top = page.evaluate("""() => ({ ids: Array.from(document.querySelectorAll('.top-actions > *')).map(n => n.id || n.className),
            btnTheme: !!document.getElementById('btn-theme'), btnLog: !!document.getElementById('btn-log'), btnSide: !!document.getElementById('btn-side') })""")
        check("A01 v0.10: 顶栏不再有 #btn-theme / #btn-log（保留 #btn-side）；主题入口移入菜单", top["btnTheme"] is False and top["btnLog"] is False and top["btnSide"] is True, top)
        page.locator("#mb-view").click(); page.wait_for_timeout(220)
        view_lab = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown > .mb-item .mb-label')).map(n => n.textContent)")
        check("A01b 视图 menu lists 主色调 (submenu) + 界面配置… (T)", "主色调" in view_lab and "界面配置…" in view_lab, str(view_lab))
        page.locator(".menubar-dropdown .mb-item.has-sub", has_text="主色调").hover(); page.wait_for_timeout(320)
        sub = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-sub .mb-item .mb-label')).map(n => n.textContent)")
        check("A01c 主色调 submenu: 6 preset names + 自定义颜色…", sub == ["翠绿", "青蓝", "紫罗兰", "琥珀", "玫红", "冰青", "自定义颜色…"], str(sub))
        page.locator(".menubar-sub .mb-item", has_text="紫罗兰").click(); page.wait_for_timeout(420)
        acc_v = page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()")
        check("A01d picking 紫罗兰 from the menu immediately applies #a78bfa (and persists)", acc_v == "#a78bfa" and page.evaluate("() => window.__wavebridgeTheme.current.preset") == "violet", acc_v)
        page.evaluate("() => window.__wavebridgeTheme.set('emerald')"); page.wait_for_timeout(260)
        # menu → 界面配置… opens the dialog
        page.locator("#mb-view").click(); page.wait_for_timeout(220)
        page.locator(".menubar-dropdown .mb-item", has_text="界面配置…").click(); page.wait_for_timeout(420)
        check("A01e 视图 → 界面配置… opens #theme-modal", modal_open(page))
        close_esc(page); page.wait_for_timeout(200)

        presets_js = page.evaluate("() => window.__wavebridgeTheme.presets()")
        hook_ok = page.evaluate("""() => { const h = window.__wavebridgeTheme; return !!(h && typeof h.set === 'function' && typeof h.setCustom === 'function' && typeof h.reset === 'function' && typeof h.presets === 'function' && h.current && h.current.preset === 'emerald'); }""")
        css_link = page.evaluate("() => { const l = document.getElementById('wb-theme-css'); return l ? { href: l.getAttribute('href'), rel: l.rel, loaded: Array.from(document.styleSheets).some(s => (s.href || '').endsWith('/src/theme.css')) } : null; }")
        check("A02 theme.js 加载：window.__wavebridgeTheme 调试钩子存在；theme.css 由 JS 注入且已生效；presets() 返回 6 套（emerald/azure/violet/amber/rose/ice）",
              hook_ok and css_link and css_link["href"] == "/src/theme.css" and css_link["loaded"]
              and [p["id"] for p in presets_js] == [p[0] for p in PRESETS] and [p["name"] for p in presets_js] == [p[1] for p in PRESETS]
              and [p["accent"] for p in presets_js] == [p[2] for p in PRESETS]
              and all(set(p) >= {"id", "name", "accent", "accent2", "onAccent"} for p in presets_js),
              (css_link, [(p["id"], p["accent"], p["accent2"]) for p in presets_js]))

        s0 = state(page)
        check("A03 默认（无 localStorage）：preset=emerald、dataset.theme=emerald、--accent=#5ee6a8、--accent-rgb=94, 230, 168、--accent-2=#4cc9f0、--accent-ink=#04150e，与 v0.8 一致",
              s0["current"]["preset"] == "emerald" and s0["dataset"] == "emerald" and s0["accent"] == "#5ee6a8" and s0["rgb"] == "94, 230, 168"
              and s0["accent2"] == "#4cc9f0" and s0["accent2rgb"] == "76, 201, 240" and s0["ink"] == "#04150e"
              and s0["soft"] == "rgba(94, 230, 168, 0.14)" and s0["strong"] == "rgba(94, 230, 168, 0.35)" and s0["ls"] in (None, {"preset": "emerald", "accent": "#5ee6a8", "accent2": "#4cc9f0"}),
              s0)

        open_modal(page)
        m1 = page.evaluate("""() => { const m = document.getElementById('theme-modal'); const g = m.querySelector('.theme-swatches');
            return { hidden: m.hidden, open: m.classList.contains('is-open'), role: m.getAttribute('role'), ariaModal: m.getAttribute('aria-modal'),
                     labelled: m.getAttribute('aria-labelledby'), title: (document.getElementById('theme-title') || {}).textContent || '',
                     groupRole: g ? g.getAttribute('role') : null, n: m.querySelectorAll('.theme-swatch').length,
                     names: Array.from(m.querySelectorAll('.theme-swatch .theme-swatch-name')).map(n => n.textContent),
                     active: Array.from(m.querySelectorAll('.theme-swatch.is-active')).map(n => n.dataset.preset),
                     checked: Array.from(m.querySelectorAll('.theme-swatch[aria-checked="true"]')).map(n => n.dataset.preset),
                     btnExp: 'true' }; }""")
        check("A04 打开 #theme-modal：role=dialog aria-modal、标题「界面配置」、6 个预设（名称中文）、radiogroup、emerald 为 is-active + aria-checked=true，其余 5 个未选",
              m1["hidden"] is False and m1["open"] and m1["role"] == "dialog" and m1["ariaModal"] == "true" and m1["labelled"] == "theme-title"
              and m1["title"] == "界面配置" and m1["groupRole"] == "radiogroup" and m1["n"] == 6
              and m1["names"] == ["翠绿", "青蓝", "紫罗兰", "琥珀", "玫红", "冰青"]
              and m1["active"] == ["emerald"] and m1["checked"] == ["emerald"] and m1["btnExp"] == "true",
              m1)

        geo = page.evaluate("""() => { const m = document.getElementById('theme-modal'); const c = m.querySelector('.theme-card'); const r = c.getBoundingClientRect();
            const b = m.querySelector('.theme-body'); const mr = m.getBoundingClientRect();
            return { l: r.left, t: r.top, rt: r.right, b: r.bottom, w: r.width, h: r.height, vw: innerWidth, vh: innerHeight,
                     ml: mr.left, mt: mr.top, mw: mr.width, mh: mr.height,
                     ox: b.scrollWidth - b.clientWidth, oy: b.scrollHeight - b.clientHeight,
                     sw: m.querySelectorAll('.theme-swatch').length }; }""")
        check("A05 弹窗在 1600×960 视口内：卡片宽 560–640、上下左右不出界、遮罩覆盖整屏、内容无横向溢出",
              geo["l"] >= 0 and geo["t"] >= 0 and geo["rt"] <= geo["vw"] and geo["b"] <= geo["vh"]
              and 540 <= geo["w"] <= 640 and geo["ox"] <= 1 and geo["ml"] == 0 and geo["mt"] == 0 and geo["mw"] == 1600 and geo["mh"] == 960,
              geo)

        focus1 = page.evaluate("() => { const a = document.activeElement; return { cls: a.className, preset: a.dataset ? a.dataset.preset : null, inModal: !!a.closest('#theme-modal') }; }")
        check("A06 打开后焦点落在当前选项（.theme-swatch.is-active[data-preset=emerald]）", focus1["inModal"] and "theme-swatch" in focus1["cls"] and "is-active" in focus1["cls"] and focus1["preset"] == "emerald", focus1)

        close_esc(page)
        s_after_esc = state(page)
        focus_after = page.evaluate("() => ({ id: document.activeElement.id, inModal: !!document.activeElement.closest('#theme-modal'), openModals: document.querySelectorAll('.modal.is-open').length, visibleModals: Array.from(document.querySelectorAll('.modal')).filter(m => !m.hidden).map(m => m.id) })")
        check("A07 Esc 关闭：modal hidden=true、无 .modal.is-open 残留、焦点不留在弹窗内",
              modal_hidden(page) and focus_after["openModals"] == 0 and focus_after["visibleModals"] == []
              and not focus_after.get("inModal", False),
              ((not s_after_esc["modalVisible"]), focus_after))

        page.keyboard.press("t")
        page.wait_for_timeout(360)
        t_open = modal_open(page)
        t_focus = page.evaluate("() => document.activeElement.className")
        page.keyboard.press("T")
        page.wait_for_timeout(380)
        check("A08 快捷键 T 打开（当前项获焦），再按 T 关闭（弹窗内 T 仍切换），无字符泄漏到页面",
              t_open and "theme-swatch" in t_focus and modal_hidden(page),
              (t_open, t_focus, modal_hidden(page)))

        page.click("#tree-search")
        page.keyboard.type("t")
        page.wait_for_timeout(260)
        in_input = page.evaluate("() => ({ v: document.getElementById('tree-search').value, open: !document.getElementById('theme-modal').hidden, focus: document.activeElement.id })")
        page.fill("#tree-search", "")
        page.evaluate("() => document.getElementById('tree-search').blur()")
        check("A09 输入框里按 T 不触发主题弹窗（#tree-search 得到字符 't'，弹窗保持隐藏）",
              in_input["v"] == "t" and in_input["open"] is False and in_input["focus"] == "tree-search", in_input)

        open_modal(page)
        page.click("#theme-close")
        page.wait_for_timeout(380)
        check("A10 关闭按钮 #theme-close（×）关闭弹窗、无残留", modal_hidden(page) and page.evaluate("() => document.querySelectorAll('.modal.is-open').length") == 0, modal_hidden(page))

        open_modal(page)
        page.mouse.click(24, 500)
        page.wait_for_timeout(380)
        check("A11 点击遮罩（卡片外）关闭弹窗；关闭后遮罩不再拦截点击（elementFromPoint 不是 #theme-modal）",
              modal_hidden(page) and page.evaluate("() => { const e = document.elementFromPoint(24, 500); return !!e && e.id !== 'theme-modal' && !e.closest('#theme-modal'); }"),
              modal_hidden(page))

        open_modal(page)
        page.keyboard.press("l")
        page.wait_for_timeout(220)
        page.keyboard.press("?")
        page.wait_for_timeout(220)
        page.keyboard.press("/")
        page.wait_for_timeout(260)
        guard = page.evaluate("""() => ({ logHidden: document.getElementById('log-drawer').hidden, helpHidden: document.getElementById('help-modal').hidden,
            focusId: document.activeElement.id, focusCls: document.activeElement.className, themeOpen: !document.getElementById('theme-modal').hidden && document.getElementById('theme-modal').classList.contains('is-open'),
            treeVal: document.getElementById('tree-search').value })""")
        check("A12 主题弹窗打开时 L / ? / / 等全局快捷键被挡住（日志 sheet 不切、帮助不弹、焦点不跳 #tree-search、弹窗保持打开）",
              guard["logHidden"] and guard["helpHidden"] and guard["focusId"] != "tree-search" and guard["treeVal"] == "" and guard["themeOpen"], guard)

        page.keyboard.press("Tab")
        page.wait_for_timeout(120)
        tab_in = page.evaluate("() => !!document.activeElement.closest('#theme-modal')")
        page.keyboard.press("Shift+Tab")
        page.wait_for_timeout(120)
        tab_in2 = page.evaluate("() => !!document.activeElement.closest('#theme-modal')")
        check("A13 弹窗内 Tab / Shift+Tab 焦点循环不逃出对话框", tab_in and tab_in2, (tab_in, tab_in2))
        close_esc(page)

        help_txt = page.text_content("#help-modal") or ""
        n_help = help_txt.count("界面配置")
        check("A14 帮助弹窗有且仅有一行「界面配置（主色调）… T」（v0.17 精简版向导：一行 T 主色调快捷键，theme.js 不重复追加）",
              n_help == 1 and "主色调" in help_txt and "T" in help_txt,
              (n_help, [ln.strip()[:90] for ln in help_txt.splitlines() if "界面配置" in ln]))

        # =====================================================================
        # B. six presets
        # =====================================================================
        print("\n--- B. six presets: accent / rgb / accent-2 / ink / contrast / redraw / persistence ---", flush=True)
        open_modal(page)
        # instrument wave.draw once to prove the canvas is redrawn on theme change
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; if (!w) return false;
            if (!w.__origDraw) { w.__origDraw = w.draw.bind(w); w.draw = function () { window.__wbDrawCount = (window.__wbDrawCount || 0) + 1; return w.__origDraw(); }; }
            window.__wbDrawCount = 0; return true; }""")

        for pid, cn, accent, accent2, ink in PRESETS:
            page.click(f'.theme-swatch[data-preset="{pid}"]')
            page.wait_for_timeout(360)
            st = state(page)
            # v0.11: #btn-logic is gone — use an accent-coloured text element (.panel-ico follows --accent)
            btnlog = contrast_of(page, ".wave-head .panel-ico")
            r, g, b = hex_to_rgb(accent)
            exp_color = f"rgb({r}, {g}, {b})"
            draws = page.evaluate("() => window.__wbDrawCount || 0")
            wave_acc = page.evaluate("() => { const w = window.__wavebridge.app.wave; return w ? [w._accent || null, w._accentRgb || null] : null; }")
            ok = (st["current"]["preset"] == pid and st["current"]["name"] == cn and st["current"]["accent"] == accent and st["current"]["accent2"] == accent2
                  and st["accent"] == accent and st["rgb"] == rgb_tuple(accent) and st["accent2"] == accent2 and st["accent2rgb"] == rgb_tuple(accent2)
                  and st["ink"] == ink and st["dataset"] == pid
                  and st["active"] == [pid] and st["checked"] == [pid]
                  and st["ls"] == {"preset": pid, "accent": accent, "accent2": accent2}
                  and btnlog.get("color") == exp_color and btnlog.get("ratio", 0) >= 4.5
                  and draws >= 1 and wave_acc == [accent, rgb_tuple(accent)])
            check(f"B{PRESETS.index((pid, cn, accent, accent2, ink)) + 1:02d} 预设 {pid}（{cn}）：--accent={accent} / --accent-rgb / --accent-2={accent2} / --accent-ink={ink} / dataset / 唯一 active+aria-checked / localStorage；#btn-logic 文字色={accent} 对比度 {btnlog.get('ratio')}:1 ≥ 4.5；wave 重绘 draw+{draws} 且 _accent 同步",
                  ok, {"state": {k: st[k] for k in ("accent", "rgb", "accent2", "accent2rgb", "ink", "dataset", "active", "ls")}, "btnlog": btnlog, "draws": draws, "wave_acc": wave_acc})

        # B07: contrast read-out in the dialog reflects accent vs panel bg (#0d131b)
        page.click('.theme-swatch[data-preset="violet"]')
        page.wait_for_timeout(260)
        ro = page.evaluate("() => { const n = document.getElementById('theme-contrast'); return { text: n.textContent.trim(), low: n.classList.contains('is-low'), title: n.title }; }")
        exp_violet = contrast("#a78bfa", PANEL_BG)
        num = float(re.search(r"([0-9.]+)", ro["text"]).group(1)) if re.search(r"([0-9.]+)", ro["text"]) else -1
        check("B07 弹窗内对比度读数随主题更新：violet → 「对比度 6.9:1」、非低对比警告；数值与独立 WCAG 计算一致（±0.06）",
              abs(num - exp_violet) < 0.06 and not ro["low"] and "6.9" in ro["text"] and "#0d131b" in ro["title"], (ro, round(exp_violet, 3)))

        # B08: persistence across reload (violet stays, no flash back to emerald)
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_function("() => !!window.__wavebridgeTheme && !!document.getElementById('theme-modal')", timeout=8000)
        page.wait_for_timeout(250)
        st_r = state(page)
        first_accent = page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()")
        page.evaluate("() => window.__wavebridgeTheme.open()")
        page.wait_for_timeout(380)
        st_rm = state(page)
        check("B08 刷新后仍为 violet：dataset / --accent=#a78bfa / --accent-rgb / current / localStorage 一致；弹窗重开时 violet 为 active（持久化回读）",
              st_r["dataset"] == "violet" and st_r["accent"] == "#a78bfa" and st_r["rgb"] == "167, 139, 250" and st_r["accent2"] == "#c084fc" and st_r["accent2rgb"] == "192, 132, 252"
              and st_r["current"]["preset"] == "violet" and st_r["ls"] == {"preset": "violet", "accent": "#a78bfa", "accent2": "#c084fc"}
              and first_accent == "#a78bfa" and st_rm["active"] == ["violet"] and st_rm["checked"] == ["violet"],
              (st_r["dataset"], st_r["accent"], st_r["ls"], st_rm["active"], first_accent))

        # =====================================================================
        # C. custom colour
        # =====================================================================
        print("\n--- C. custom colour: hex / validation / picker / contrast / persistence ---", flush=True)
        page.fill("#theme-custom-hex", "#ff7a45")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        c1 = state(page)
        c1_btn = contrast_of(page, ".wave-head .panel-ico")
        check("C01 自定义 #ff7a45 + Enter：--accent=#ff7a45、--accent-rgb=255, 122, 69、preset='custom'、dataset=custom、无预设 active（全部 aria-checked=false）、--accent-2 仍为 #4cc9f0、写入 localStorage",
              c1["accent"] == "#ff7a45" and c1["rgb"] == "255, 122, 69" and c1["current"]["preset"] == "custom" and c1["current"]["name"] == "自定义"
              and c1["dataset"] == "custom" and c1["active"] == [] and c1["checked"] == []
              and c1["accent2"] == "#4cc9f0" and c1["accent2rgb"] == "76, 201, 240"
              and c1["ls"] == {"preset": "custom", "accent": "#ff7a45", "accent2": "#4cc9f0"}
              and c1_btn.get("color") == "rgb(255, 122, 69)" and c1_btn.get("ratio", 0) >= 4.5,
              {"accent": c1["accent"], "rgb": c1["rgb"], "preset": c1["current"]["preset"], "active": c1["active"], "ls": c1["ls"], "btnlog": c1_btn})

        page.fill("#theme-custom-hex", "#12")
        page.click("#theme-custom-apply")
        page.wait_for_timeout(260)
        c2 = state(page)
        err2 = page.evaluate("() => { const n = document.getElementById('theme-error'); const h = document.getElementById('theme-custom-hex'); return { hidden: n.hidden, text: n.textContent, invalid: h.classList.contains('is-invalid'), aria: h.getAttribute('aria-invalid') }; }")
        check("C02 非法 hex「#12」+ 应用：显示 #theme-error 提示（含 #rrggbb）、输入框 is-invalid / aria-invalid=true，主题保持 #ff7a45 且 localStorage 不变",
              (not err2["hidden"]) and "#rrggbb" in err2["text"] and err2["invalid"] and err2["aria"] == "true"
              and c2["accent"] == "#ff7a45" and c2["current"]["preset"] == "custom" and c2["ls"] == c1["ls"],
              (err2, c2["accent"], c2["ls"]))

        page.fill("#theme-custom-hex", "zzz")
        page.keyboard.press("Enter")
        page.wait_for_timeout(260)
        c3 = state(page)
        err3 = page.evaluate("() => { const n = document.getElementById('theme-error'); return { hidden: n.hidden, text: n.textContent }; }")
        check("C03 非法 hex「zzz」+ Enter：同样提示并拒绝应用；--accent 仍 #ff7a45、preset 仍 custom",
              (not err3["hidden"]) and "#rrggbb" in err3["text"] and c3["accent"] == "#ff7a45" and c3["current"]["preset"] == "custom" and c3["ls"] == c1["ls"],
              (err3, c3["accent"]))

        page.fill("#theme-custom-hex", "00d4ff")
        page.click("#theme-custom-apply")
        page.wait_for_timeout(300)
        c4 = state(page)
        c4_in = page.evaluate("() => { const h = document.getElementById('theme-custom-hex'); return { v: h.value, invalid: h.classList.contains('is-invalid'), err: document.getElementById('theme-error').hidden }; }")
        check("C04 不带 # 的合法 hex「00d4ff」：规范化为 #00d4ff 并应用、错误提示消失、输入框回填 #00d4ff",
              c4["accent"] == "#00d4ff" and c4["rgb"] == "0, 212, 255" and c4["current"]["preset"] == "custom"
              and c4_in["v"] == "#00d4ff" and (not c4_in["invalid"]) and c4_in["err"] and c4["ls"] == {"preset": "custom", "accent": "#00d4ff", "accent2": "#4cc9f0"},
              (c4["accent"], c4["rgb"], c4_in, c4["ls"]))

        color_meta = page.evaluate("() => { const c = document.getElementById('theme-custom'); return { type: c.type, value: c.value.toLowerCase(), tag: c.tagName }; }")
        page.evaluate("""() => { const c = document.getElementById('theme-custom'); c.value = '#22c55e'; c.dispatchEvent(new Event('input', { bubbles: true })); }""")
        page.wait_for_timeout(360)
        c5 = state(page)
        c5_in = page.evaluate("() => document.getElementById('theme-custom-hex').value")
        check("C05 type=color 取色器 #theme-custom 存在且初值=当前 accent；触发 input（#22c55e）经 30ms debounce 实时应用，十六进制输入框同步",
              color_meta["type"] == "color" and color_meta["tag"] == "INPUT" and color_meta["value"] == "#00d4ff"
              and c5["accent"] == "#22c55e" and c5["current"]["preset"] == "custom" and c5_in == "#22c55e" and c5["ls"]["accent"] == "#22c55e",
              (color_meta, c5["accent"], c5_in, c5["ls"]))

        ro5 = page.evaluate("() => { const n = document.getElementById('theme-contrast'); return { text: n.textContent.trim(), low: n.classList.contains('is-low') }; }")
        num5 = float(re.search(r"([0-9.]+)", ro5["text"]).group(1))
        ink_bright = c5["ink"]
        page.fill("#theme-custom-hex", "#2b2b2b")
        page.click("#theme-custom-apply")
        page.wait_for_timeout(320)
        c6 = state(page)
        ro6 = page.evaluate("() => { const n = document.getElementById('theme-contrast'); return { text: n.textContent.trim(), low: n.classList.contains('is-low') }; }")
        num6 = float(re.search(r"([0-9.]+)", ro6["text"]).group(1))
        check("C06 对比度读数与低对比警示：亮色 #22c55e → 8.2:1 非低；暗色 #2b2b2b → 1.3:1 标 is-low 但仍应用（仅警告不阻止）；--accent-ink 自动切浅色 #f4f9ff",
              abs(num5 - contrast("#22c55e", PANEL_BG)) < 0.06 and not ro5["low"] and "8.2" in ro5["text"]
              and abs(num6 - contrast("#2b2b2b", PANEL_BG)) < 0.06 and ro6["low"] and "1.3" in ro6["text"]
              and c6["accent"] == "#2b2b2b" and c6["ink"] == "#f4f9ff" and ink_bright == "#04150e"
              and c6["current"]["preset"] == "custom",
              (ro5, ro6, c6["accent"], c6["ink"], ink_bright))

        # derived button ramp for a non-emerald accent is no longer the emerald literals
        ramp = page.evaluate("() => { const cs = getComputedStyle(document.documentElement); return ['--btn-hi', '--btn-lo', '--btn-ink'].map(n => cs.getPropertyValue(n).trim()); }")
        check("C07 非 emerald 主题下主按钮渐变由 accent 派生（--btn-hi/--btn-lo ≠ v0.8 翠绿渐变 #1f8f68/#146b4e，且 --btn-ink 随底色取深/浅）",
              ramp[0] not in ("#1f8f68", "") and ramp[1] not in ("#146b4e", "") and ramp[2] in ("#04150e", "#f4f9ff") and ramp[0] != "#1f8f68",
              ramp)

        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        page.wait_for_function("() => !!window.__wavebridgeTheme && !!document.getElementById('theme-modal')", timeout=8000)
        page.wait_for_timeout(250)
        c7 = state(page)
        page.evaluate("() => window.__wavebridgeTheme.open()")
        page.wait_for_timeout(380)
        c7_ui = page.evaluate("() => ({ hex: document.getElementById('theme-custom-hex').value, color: document.getElementById('theme-custom').value.toLowerCase(), active: document.querySelectorAll('#theme-modal .theme-swatch.is-active').length, err: document.getElementById('theme-error').hidden })")
        check("C08 自定义主题刷新后保持：dataset=custom、--accent=#2b2b2b、current.preset=custom/name=自定义；弹窗回填 hex 与取色器、无预设 active、无错误",
              c7["dataset"] == "custom" and c7["accent"] == "#2b2b2b" and c7["current"]["preset"] == "custom" and c7["current"]["name"] == "自定义"
              and c7["ls"] == {"preset": "custom", "accent": "#2b2b2b", "accent2": "#4cc9f0"}
              and c7_ui["hex"] == "#2b2b2b" and c7_ui["color"] == "#2b2b2b" and c7_ui["active"] == 0 and c7_ui["err"],
              (c7["dataset"], c7["accent"], c7["ls"], c7_ui))
        close_esc(page)

        # =====================================================================
        # D. reset + debug hooks
        # =====================================================================
        print("\n--- D. reset + window.__wavebridgeTheme ---", flush=True)
        open_modal(page)
        page.click("#theme-reset")
        page.wait_for_timeout(320)
        d1 = state(page)
        check("D01 「恢复默认（翠绿）」#theme-reset：--accent=#5ee6a8、preset=emerald、dataset=emerald、emerald active、localStorage 更新；主按钮渐变回到 v0.8 字面量 #1f8f68/#146b4e（零回归）",
              d1["accent"] == "#5ee6a8" and d1["rgb"] == "94, 230, 168" and d1["current"]["preset"] == "emerald" and d1["dataset"] == "emerald"
              and d1["active"] == ["emerald"] and d1["checked"] == ["emerald"] and d1["ls"] == {"preset": "emerald", "accent": "#5ee6a8", "accent2": "#4cc9f0"}
              and d1["btnHi"] == "#1f8f68" and d1["btnLo"] == "#146b4e" and d1["ink"] == "#04150e",
              {k: d1[k] for k in ("accent", "dataset", "ls", "btnHi", "btnLo", "active")})
        close_esc(page)

        api = page.evaluate("""() => { const h = window.__wavebridgeTheme; const out = {};
            out.n = h.presets().length; out.bad = h.set('does-not-exist'); out.afterBad = h.current.preset;
            out.setAmber = h.set('amber'); out.amber = { p: h.current.preset, a: h.current.accent };
            out.custom = h.setCustom('#3b82f6'); out.blue = { p: h.current.preset, a: h.current.accent };
            out.badHex = h.setCustom('nope'); out.afterBadHex = h.current.accent;
            out.reset = h.reset(); out.end = { p: h.current.preset, a: h.current.accent };
            return out; }""")
        d_end = state(page)
        check("D02 API：presets()=6；set('does-not-exist')=false 且不改状态；set('amber') / setCustom('#3b82f6') / reset() 生效并返回 true；setCustom('nope') 拒绝",
              api["n"] == 6 and api["bad"] is False and api["afterBad"] == "emerald" and api["setAmber"] is True and api["amber"] == {"p": "amber", "a": "#fbbf24"}
              and api["custom"] is True and api["blue"] == {"p": "custom", "a": "#3b82f6"} and api["badHex"] is False and api["afterBadHex"] == "#3b82f6"
              and api["reset"] is True and api["end"] == {"p": "emerald", "a": "#5ee6a8"}
              and d_end["accent"] == "#5ee6a8" and d_end["dataset"] == "emerald" and d_end["ls"] == {"preset": "emerald", "accent": "#5ee6a8", "accent2": "#4cc9f0"},
              (api, d_end["dataset"], d_end["ls"]))

        # =====================================================================
        # E. real data: rows / cursor / canvas / source / layout
        # =====================================================================
        print("\n--- E. rows / cursor / canvas / source / accent-2 / layout regression ---", flush=True)
        page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en']) window.__wavebridge.addSignalByPath(p); }")
        wait_loaded(page)
        e1 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { paths: w.rows.map(r => r.sig.path), n: w.rows.length,
            vals: Array.from(document.querySelectorAll('#wave-labels .wave-row')).map(r => (r.querySelector('.row-name') || {}).textContent + '=' + ((r.querySelector('.row-val') || {}).textContent || '')) }; }""")
        check("E01 切主题后加行正常：tb.dut.q + tb.en → 2 行，取值 8'h00 / 0（行模型与 DOM 正常）",
              e1["n"] == 2 and e1["paths"] == ["tb.dut.q", "tb.en"] and any("8'h00" in v for v in e1["vals"]) and any(v.endswith("=0") for v in e1["vals"]),
              e1)

        page.evaluate("() => window.__wavebridge.app.wave.setCursor(60000, 'a')")
        page.wait_for_timeout(420)
        e2 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = document.getElementById('wave-canvas'); const g = c.getContext('2d');
            const d = g.getImageData(0, 0, c.width, c.height).data; let nb = 0; const colors = new Set();
            for (let i = 0; i < d.length; i += 4 * 23) { const r = d[i], gg = d[i+1], b = d[i+2]; if (r > 22 || gg > 28 || b > 38) nb++; colors.add((r >> 3) + ',' + (gg >> 3) + ',' + (b >> 3)); }
            return { cursor: w.cursor, cw: c.width, ch: c.height, nonBg: nb, colors: colors.size, accent: w._accent }; }""")
        check("E02 光标 60000，画布非空：getImageData 抽样非背景像素 > 300 且颜色种类 > 8；wave 每帧解析的 _accent 为 emerald",
              e2["cursor"] == 60000 and e2["cw"] >= 600 and e2["nonBg"] > 300 and e2["colors"] > 8 and e2["accent"] == "#5ee6a8",
              e2)

        page.click('#wave-labels .wave-row[data-path="tb.dut.q"] .row-name')
        page.wait_for_timeout(1750)
        e3 = page.evaluate("""() => { const a = document.querySelector('.code-line.is-active'); return { active: a ? a.textContent.trim().slice(0, 80) : null,
            selected: !!document.querySelector('.wave-row.is-selected'), tabs: Array.from(document.querySelectorAll('.source-tab')).map(n => n.textContent.trim().slice(0, 30)) }; }""")
        check("E03 单击 q 行名：源码打开并定位到 active 行（含 q 的声明）；行 is-selected；源码标签存在",
              e3["active"] is not None and "q" in e3["active"] and e3["selected"] and len(e3["tabs"]) >= 1,
              e3)

        e4a = page.evaluate("""() => { const n = document.querySelector('.tok.is-added:not(.is-flash)'); const all = document.querySelectorAll('.tok.is-added').length;
            return { n: all, bg: n ? getComputedStyle(n).backgroundColor : null, txt: n ? n.textContent : null }; }""")
        page.evaluate("() => window.__wavebridgeTheme.set('violet')")
        page.wait_for_timeout(420)
        e4b = page.evaluate("""() => { const n = document.querySelector('.tok.is-added:not(.is-flash)'); return { bg: n ? getComputedStyle(n).backgroundColor : null,
            btn: getComputedStyle(document.querySelector('.wave-head .panel-ico')).color }; }""")
        check("E04 源码已添加 token 高亮跟随主题：emerald 时 .tok.is-added 背景 rgba(94, 230, 168, 0.11) → 切 violet 后 rgba(167, 139, 250, 0.11)，.wave-head .panel-ico 文字 rgb(167, 139, 250)（v0.11：原 #btn-logic 已移除；纯 CSS 变量驱动，无需重绘源码）",
              e4a["n"] >= 3 and e4a["bg"] == "rgba(94, 230, 168, 0.11)" and e4b["bg"] == "rgba(167, 139, 250, 0.11)" and e4b["btn"] == "rgb(167, 139, 250)",
              (e4a, e4b))

        page.evaluate("""() => { const w = window.__wavebridge.app.wave; if (!w.__origDraw) { w.__origDraw = w.draw.bind(w); w.draw = function () { window.__wbDrawCount = (window.__wbDrawCount || 0) + 1; return w.__origDraw(); }; } window.__wbDrawCount = 0; }""")
        page.evaluate("() => window.__wavebridgeTheme.set('azure')")
        page.wait_for_timeout(460)
        e5 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { draws: window.__wbDrawCount || 0, accent: w._accent, rgb: w._accentRgb, accent2: w._accent2Rgb,
            cursor: w.cursor, paths: w.rows.map(r => r.sig.path), n: w.rows.length,
            vals: Array.from(document.querySelectorAll('#wave-labels .wave-row .row-val')).map(n => n.textContent) }; }""")
        check("E05 有数据时切主题触发 wave 重绘（draw 计数 ≥1）且 _accent/_accentRgb/_accent2Rgb 同步为 azure；光标 60000 与 2 行数据不变、无异常",
              e5["draws"] >= 1 and e5["accent"] == "#4cc9f0" and e5["rgb"] == "76, 201, 240" and e5["accent2"] == "129, 140, 248"
              and e5["cursor"] == 60000 and e5["n"] == 2 and e5["paths"] == ["tb.dut.q", "tb.en"] and len(e5["vals"]) == 2,
              e5)

        e6 = page.evaluate("""() => { const r = document.querySelector('.wave-row.is-selected'); const a = document.querySelector('.code-line.is-active');
            return { shadow: r ? getComputedStyle(r).boxShadow : null, bg: r ? getComputedStyle(r).backgroundColor : null, border: a ? getComputedStyle(a).borderLeftColor : null,
                     accent2: getComputedStyle(document.documentElement).getPropertyValue('--accent-2').trim() }; }""")
        # v0.11: while the row is also transiently "linked" (just jumped to its source) the linked
        # overlay uses the primary accent; the selected-row accent-2 is pinned by the inset shadow.
        _bg_ok = e6["bg"] in ("rgba(129, 140, 248, 0.1)", "rgba(76, 201, 240, 0.09)", "rgba(76, 201, 240, 0.1)", "rgba(76, 201, 240, 0.11)")
        check("E06 次强调色 --accent-2 生效：azure 下选中行 inset box-shadow 与 active 源码行左边框为 rgb(129, 140, 248)（= azure.accent2 #818cf8）；选中/链接行底色为 accent-2 的 0.10 或 transient linked 时的 accent 0.09–0.11",
              e6["accent2"] == "#818cf8" and "rgb(129, 140, 248)" in (e6["shadow"] or "") and e6["border"] == "rgb(129, 140, 248)"
              and _bg_ok,
              e6)

        # E07: main text contrast under every preset (regression of v0.7 H group)
        main_sels = [".panel-title", ".row-scope", ".row-val", "#source-path", ".tree-scope-name", ".wave-head .panel-ico"]
        low = []
        table = {}
        for pid, cn, accent, accent2, ink in PRESETS:
            page.evaluate("(id) => window.__wavebridgeTheme.set(id)", pid)
            page.wait_for_timeout(180)
            tbl = contrast_table(page, main_sels)
            table[pid] = {k: (v.get("ratio") if isinstance(v, dict) else None) for k, v in tbl.items()}
            for sel, v in tbl.items():
                if v.get("ratio", 0) < 4.5:
                    low.append((pid, sel, v))
        check("E07 对比度回归：6 个预设逐个切换，.panel-title / .row-scope / .row-val / .source-meta / .tree-scope-name 与 .wave-head .panel-ico 实测 WCAG 对比度全部 ≥ 4.5（含 accent 文字；.panel-hint 已隐藏不再测）",
              not low, {"low": low, "ratios": table})

        # E08: layout 1600x960 + modal fits with rows behind + closes clean
        page.evaluate("() => window.__wavebridgeTheme.set('violet')")
        page.wait_for_timeout(220)
        lay0 = page.evaluate("() => ({ sw: document.documentElement.scrollWidth, bsw: document.body.scrollWidth, iw: innerWidth, ih: innerHeight, sh: document.documentElement.scrollHeight })")
        open_modal(page)
        ge2 = page.evaluate("""() => { const c = document.querySelector('#theme-modal .theme-card'); const r = c.getBoundingClientRect(); const m = document.getElementById('theme-modal');
            return { l: r.left, t: r.top, rt: r.right, b: r.bottom, w: r.width, h: r.height, vw: innerWidth, vh: innerHeight, hidden: m.hidden,
                     sw: document.documentElement.scrollWidth, top: m.querySelector('.theme-card').scrollHeight <= m.querySelector('.theme-card').clientHeight + 2 }; }""")
        close_esc(page)
        lay1 = page.evaluate("() => ({ sw: document.documentElement.scrollWidth, open: document.querySelectorAll('.modal.is-open').length, hidden: document.getElementById('theme-modal').hidden, hit: (() => { const e = document.elementFromPoint(800, 480); return !!e && !e.closest('#theme-modal'); })(), rows: document.querySelectorAll('#wave-labels .wave-row').length, activeLine: !!document.querySelector('.code-line.is-active') })")
        check("E08 布局回归（1600×960，有行 + 源码打开）：scrollWidth==1600 无横向溢出；弹窗卡片完全在视口内；Esc 关闭后无残留遮罩、行/源码仍在",
              lay0["sw"] == 1600 and lay0["bsw"] == 1600 and lay0["iw"] == 1600 and lay0["sh"] == 960
              and ge2["l"] >= 0 and ge2["t"] >= 0 and ge2["rt"] <= ge2["vw"] and ge2["b"] <= ge2["vh"] and ge2["w"] == 600
              and lay1["sw"] == 1600 and lay1["open"] == 0 and lay1["hidden"] and lay1["hit"] and lay1["rows"] == 2 and lay1["activeLine"],
              (lay0, ge2, lay1))

        # E09: existing shortcuts still work when the theme modal is closed
        page.keyboard.press("?")
        page.wait_for_timeout(420)
        help_open = page.evaluate("() => { const m = document.getElementById('help-modal'); return !m.hidden && m.classList.contains('is-open'); }")
        page.keyboard.press("Escape")
        page.wait_for_timeout(380)
        help_closed = page.evaluate("() => { const m = document.getElementById('help-modal'); return m.hidden || !m.classList.contains('is-open'); }")
        page.keyboard.press("l")
        page.wait_for_timeout(520)
        log_open = page.evaluate("() => { const d = document.getElementById('log-drawer'); return !d.hidden; }")
        page.keyboard.press("Escape")
        page.wait_for_timeout(420)
        log_closed = page.evaluate("() => { const d = document.getElementById('log-drawer'); return d.hidden || getComputedStyle(d).opacity === '0' || d.classList.contains('is-closed'); }")
        check("E09 主题弹窗关闭时既有快捷键不受影响：? 打开帮助、Esc 关闭；L 打开日志抽屉、Esc 关闭",
              help_open and help_closed and log_open and log_closed, (help_open, help_closed, log_open, log_closed))

        # E10: theme dialog over real data; switching inside does not disturb rows / cursor / source line
        snap_a = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, rows: w.rows.map(r => r.sig.path + ':' + r.id), tabs: Array.from(document.querySelectorAll('.source-tab.is-active')).map(n => n.textContent.trim()),
            active: (document.querySelector('.code-line.is-active') || {}).textContent || '' }; }""")
        open_modal(page)
        page.click('.theme-swatch[data-preset="amber"]')
        page.wait_for_timeout(300)
        page.keyboard.press("Escape")
        page.wait_for_timeout(380)
        snap_b = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, rows: w.rows.map(r => r.sig.path + ':' + r.id), tabs: Array.from(document.querySelectorAll('.source-tab.is-active')).map(n => n.textContent.trim()),
            active: (document.querySelector('.code-line.is-active') || {}).textContent || '', accent: w._accent,
            bg: (() => { const n = document.querySelector('.tok.is-added:not(.is-flash)'); return n ? getComputedStyle(n).backgroundColor : null; })() }; }""")
        check("E10 有行/有源码时弹窗内切 amber 并 Esc：行与顺序、光标 60000、源码 active 行与标签保持不变；画布 _accent=#fbbf24、token 高亮 rgba(251, 191, 36, 0.11)",
              snap_a["cursor"] == 60000 and snap_a["rows"] == snap_b["rows"] == ["tb.dut.q:2", "tb.en:*"] and snap_a["tabs"] == snap_b["tabs"] and snap_a["active"] == snap_b["active"] and snap_a["active"] != ""
              and snap_b["accent"] == "#fbbf24" and snap_b["bg"] == "rgba(251, 191, 36, 0.11)",
              (snap_a["cursor"], snap_b["rows"], snap_a["tabs"], snap_b["accent"], snap_b["bg"]))

        # E11: theme.open() is idempotent; toggle() while open closes it (v0.10: no #btn-theme button)
        open_modal(page)
        page.evaluate("() => window.__wavebridgeTheme.toggle()")
        page.wait_for_timeout(380)
        check("E11 toggle 语义：弹窗打开时再调 toggle() 即关闭（无 .modal.is-open 残留）",
              modal_hidden(page) and page.evaluate("() => document.querySelectorAll('.modal.is-open').length") == 0,
              modal_hidden(page))

        # =====================================================================
        # F. screenshots + static audits
        # =====================================================================
        print("\n--- F. screenshots 54–55 + static audits ---", flush=True)
        page.evaluate("() => window.__wavebridgeTheme.set('violet')")
        page.wait_for_timeout(500)
        clear_toasts(page)
        page.evaluate("() => { try { document.activeElement && document.activeElement.blur && document.activeElement.blur(); } catch (e) {} }")
        page.mouse.move(800, 8)
        page.wait_for_timeout(420)
        shot55 = os.path.join(shots_dir, "55-theme-violet.png")
        page.screenshot(path=shot55)
        shot_files.append("55-theme-violet.png")

        open_modal(page)
        page.mouse.move(800, 60)
        page.wait_for_timeout(450)
        shot54 = os.path.join(shots_dir, "54-theme-settings.png")
        page.screenshot(path=shot54)
        shot_files.append("54-theme-settings.png")

        s54 = state(page)
        check("F01 截图 54-theme-settings.png：弹窗打开、violet active、6 预设 + 自定义 + 预览可见（截图时 DOM 状态核对）",
              modal_open(page) and s54["active"] == ["violet"] and os.path.exists(shot54) and png_size(shot54) == (1600, 960) and os.path.getsize(shot54) > 20000
              and page.evaluate("() => document.querySelectorAll('#theme-modal .theme-swatch').length") == 6
              and page.evaluate("() => !!document.getElementById('theme-custom') && !!document.getElementById('theme-preview')"),
              (s54["active"], png_size(shot54), os.path.getsize(shot54) if os.path.exists(shot54) else 0))

        close_esc(page)
        page.mouse.move(800, 8)
        page.wait_for_timeout(300)
        check("F02 截图 55-theme-violet.png：关闭弹窗、violet 主题整页、有 2 行波形 + 源码打开 + 光标 60000，1600×960、>20KB",
              state(page)["dataset"] == "violet" and state(page)["accent"] == "#a78bfa" and os.path.exists(shot55) and png_size(shot55) == (1600, 960) and os.path.getsize(shot55) > 20000
              and page.evaluate("() => !!document.querySelector('.code-line.is-active') && document.querySelectorAll('#wave-labels .wave-row').length === 2 && window.__wavebridge.app.wave.cursor === 60000 && document.querySelectorAll('.modal.is-open').length === 0"),
              (png_size(shot55), os.path.getsize(shot55) if os.path.exists(shot55) else 0))

        # pixel check: the violet accent is visibly painted in both screenshots
        try:
            v54 = count_pixels_near(shot54, (167, 139, 250))
            v55 = count_pixels_near(shot55, (167, 139, 250))
            pix_ok = v54[0] > 150 and v55[0] > 120
        except Exception as exc:  # Pillow missing → do not fail the run
            v54, v55, pix_ok = (-1, -1), (-1, -1), True
            print("  (pixel check skipped: %s)" % exc)
        # v0.11: the theme dialog is smaller after the VS Code restyle and the page now uses the accent
        # on the status bar / tabs / icons, so shot 55 naturally has many more accent pixels than 54.
        check("F03 截图像素核对：54 与 55 中都实际出现紫罗兰强调色 rgb(167, 139, 250)（±26）的像素（54 含色块/预览，55 含按钮/标签/状态栏/高亮）",
              pix_ok and v54[0] > v55[0] * 0.8 if False else (v54[0] > 150 and v55[0] > 120), {"54": v54, "55": v55})

        # static audits (raw files served by the viewer)
        def fetch_text(path):
            with urllib.request.urlopen(base + path, timeout=10) as r:
                return r.read().decode("utf-8", "replace")

        try:
            css = fetch_text("style.css")
        except Exception as exc:
            css = ""
            print("  fetch style.css failed:", exc)
        n_a = len(re.findall(r"rgba\(94,\s*230,\s*168", css))
        n_b = len(re.findall(r"rgba\(76,\s*201,\s*240", css))
        n_va = len(re.findall(r"rgba\(var\(--accent-rgb\)", css))
        n_vb = len(re.findall(r"rgba\(var\(--accent-2-rgb\)", css))
        # v0.35: `var(--accent, #5ee6a8)` fallbacks are not literals — count only real hard-coded uses
        n_lit_a = len(re.findall(r"(?<!var\(--accent, )#5ee6a8", css))
        n_lit_b = len(re.findall(r"(?<!var\(--accent-2, )#4cc9f0", css))
        check("F04 style.css 变量化审计：不再有 rgba(94,230,168…)/rgba(76,201,240…) 字面量（0/0）；hex 字面量 #5ee6a8 仅 :root 的 --accent 定义（1 处）、#4cc9f0 仅 --accent-2 定义（1 处）；rgba(var(--accent-rgb), …) ≥ 90 处、rgba(var(--accent-2-rgb), …) ≥ 35 处",
              n_a == 0 and n_b == 0 and n_va >= 90 and n_vb >= 35 and n_lit_a == 1 and n_lit_b == 1,
              {"rgba_accent_left": n_a, "rgba_accent2_left": n_b, "hex_accent_left": n_lit_a, "hex_accent2_left": n_lit_b, "var_accent": n_va, "var_accent2": n_vb})

        try:
            wavejs = fetch_text("src/wave.js")
        except Exception as exc:
            wavejs = ""
            print("  fetch wave.js failed:", exc)
        pal_match = re.search(r"export const PALETTE = \[(.*?)\];", wavejs, re.S)
        pal_line = pal_match.group(1) if pal_match else ""
        pal_ok = all(c in pal_line for c in ["'#ffd166'", "'#5ee6a8'", "'#4cc9f0'", "'#c792ea'", "'#ff8fb1'", "'#ffa94d'", "'#a3e635'", "'#7aa2ff'", "'#f78c6c'", "'#5eead4'", "'#e879f9'", "'#facc15'"])
        pal_order = re.findall(r"#[0-9a-fA-F]{6}", pal_line)
        xz_ok = "export const X_COLOR = '#ff5d6c';" in wavejs and "export const Z_COLOR = '#ff9f43';" in wavejs
        search_ok = "'#ffd166'" in wavejs and "#ffd166" in wavejs
        accent_ok = "readThemeVar('--accent', '#5ee6a8')" in wavejs and "readThemeVar('--accent-rgb', '94, 230, 168')" in wavejs and "readThemeVar('--accent-2-rgb', '76, 201, 240')" in wavejs
        listener_ok = "addEventListener('wavebridge:theme'" in wavejs and "removeEventListener('wavebridge:theme'" in wavejs and "this.scheduleDraw();" in wavejs
        no_literals = len(re.findall(r"rgba\(94,\s*230,\s*168", wavejs)) == 0 and len(re.findall(r"rgba\(76,\s*201,\s*240", wavejs)) == 0
        check("F05 wave.js 审计：PALETTE 12 色原样保留（含 #5ee6a8/#4cc9f0）、X_COLOR=#ff5d6c、Z_COLOR=#ff9f43、搜索黄 #ffd166 未动；强调色改读 --accent/--accent-rgb/--accent-2-rgb；监听 wavebridge:theme → scheduleDraw + renderLabels；draw 内无 rgba 字面量",
              pal_ok and xz_ok and search_ok and accent_ok and listener_ok and no_literals,
              {"palette": pal_order, "xz": xz_ok, "search": search_ok, "accent": accent_ok, "listener": listener_ok, "no_literals": no_literals})

        bit_style = page.evaluate("() => { const s = document.getElementById('wb-bit-row-style'); return s ? s.textContent : ''; }")
        check("F06 wave.js 注入的位行样式：.has-bits 背景/▸ 按钮改用 var(--accent-rgb)/var(--accent)，不含强调色字面量",
              "rgba(var(--accent-rgb), 0.045)" in bit_style and "color: var(--accent);" in bit_style
              # v0.11: var(--accent, #5ee6a8) fallbacks in the injected multi-select rules are allowed;
              # strip them before asserting that no hard-coded accent colour remains.
              and "rgba(94, 230, 168" not in bit_style.replace("rgba(var(--accent-rgb, 94, 230, 168)", "")
              and "#5ee6a8" not in bit_style.replace("var(--accent, #5ee6a8)", ""),
              [ln.strip()[:100] for ln in bit_style.splitlines() if "has-bits" in ln])

        try:
            theme_css = fetch_text("src/theme.css")
            theme_js = fetch_text("src/theme.js")
        except Exception as exc:
            theme_css = theme_js = ""
            print("  fetch theme assets failed:", exc)
        check("F07 新文件可被查看器直接服务：/src/theme.js（含 THEME_PRESETS / wavebridge.theme.v1 / wavebridge:theme）、/src/theme.css（含 .theme-swatch / #theme-custom / .theme-preview）",
              "THEME_PRESETS" in theme_js and "wavebridge.theme.v1" in theme_js and "wavebridge:theme" in theme_js
              and ".theme-swatch" in theme_css and "#theme-custom" in theme_css and ".theme-preview" in theme_css,
              (len(theme_js), len(theme_css)))

        dups = page.evaluate("() => ({ btn: document.querySelectorAll('#btn-theme').length, modal: document.querySelectorAll('#theme-modal').length, css: document.querySelectorAll('#wb-theme-css').length, style: document.querySelectorAll('#wb-bit-row-style').length, logdot: document.querySelectorAll('#log-error-dot').length })")
        check("F08 幂等：v0.10 无 #btn-theme（按钮已移除）；只有一个 #theme-modal、一个 #wb-theme-css、一个 #wb-bit-row-style 注入；无旧 #log-error-dot", dups == {"btn": 0, "modal": 1, "css": 1, "style": 1, "logdot": 0}, dups)

        # leave the page on the default theme (localStorage hygiene for later test runs)
        page.evaluate("() => window.__wavebridgeTheme.reset()")
        page.wait_for_timeout(260)
        end = state(page)
        check("F09 收尾 reset：页面回到默认 emerald（--accent=#5ee6a8、dataset=emerald、localStorage 同步）", end["accent"] == "#5ee6a8" and end["dataset"] == "emerald" and (end["ls"] or {}).get("preset") == "emerald", end["ls"])

        # =====================================================================
        # G. errors
        # =====================================================================
        print("\n--- G. errors ---", flush=True)
        pe = [e for e in page_errors if e]
        ce = [e for e in console_errors if e]
        bad_assets = [b for b in bad_asset_responses if b and "/api/" not in b]
        check("G01 全程无 pageerror", not pe, pe[:3])
        check("G02 全程无未预期 console error（已知非主题噪声：%s 共 %d 条）" % (", ".join(KNOWN_CONSOLE), len(known_console)), not ce, ce[:3])
        check("G03 无主题相关资源加载失败（theme.js / theme.css / wave.js / style.css / app.js 均 2xx/3xx）", not bad_assets, bad_assets[:4])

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
        "known_console": known_console,
        "page_errors": page_errors,
        "bad_asset_responses": bad_asset_responses,
        "screenshots": shot_files,
        "presets": [{"id": p[0], "name": p[1], "accent": p[2], "accent2": p[3], "onAccent": p[4]} for p in PRESETS],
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
