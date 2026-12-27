# -*- coding: utf-8 -*-
"""v0.20.0 E2E: UI declutter —
  1) hierarchy 展开/折叠 buttons removed
  2) menu items ending in … are intentional (open a dialog), and no menu item is clipped
  3) wave-toolbar 数组 button removed
  4) the duplicate wave head '波形 N 行' label removed (dock badge is the single row count)
  5) Fit is a [100] box icon (like Verdi's zoom-fit), keyboard F / title / aria-label intact
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8765/"


def find_chrome():
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(p):
            return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--shots", default=os.path.join(os.environ.get("TEMP", "."), "wb_v20_shots"))
    ap.add_argument("--report", default=os.path.join(os.environ.get("TEMP", "."), "wb_v20_reports", "e2e_v20.json"))
    args = ap.parse_args()
    os.makedirs(args.shots, exist_ok=True)
    os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)

    started = time.time()
    results = []
    page_errors = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
        print(("PASS " if ok else "FAIL ") + name + ("  — " + str(detail)[:300] if not ok else ""), flush=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(args.base, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(700)
        page.evaluate("async () => await window.__wavebridge.api.languageSelect('zh-CN')")
        page.wait_for_timeout(500)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(700)

        # ---------------------------------------------------------- 1. tree buttons
        t = page.evaluate("""() => ({ exp: !!document.getElementById('btn-tree-expand'), col: !!document.getElementById('btn-tree-collapse'),
            tools: document.querySelector('#tree-panel .panel-tools') ? document.querySelector('#tree-panel .panel-tools').children.length : -1,
            chevrons: document.querySelectorAll('#tree-root .tree-chevron').length,
            heads: document.querySelectorAll('#tree-root .tree-scope-head').length })""")
        check("1a the hierarchy panel no longer has 展开 / 折叠 buttons (no #btn-tree-expand / #btn-tree-collapse, no .panel-tools)",
              not t["exp"] and not t["col"] and t["tools"] == -1, t)
        check("1b per-row chevrons are still there (expand/collapse still works row by row)", t["chevrons"] >= 1 and t["heads"] >= 1, t)
        # collapse root row via chevron then expand it again (no buttons involved)
        root = page.locator("#tree-root .tree-scope-head").first
        before_heads = t["heads"]
        if t["chevrons"]:
            root.locator(".tree-chevron").click()
            page.wait_for_timeout(400)
            collapsed = page.locator("#tree-root .tree-scope-head").count()
            root.locator(".tree-chevron").click()
            page.wait_for_timeout(400)
            expanded = page.locator("#tree-root .tree-scope-head").count()
            check("1c clicking the root chevron collapses (1 row) and expands again (all rows)",
                  collapsed == 1 and expanded == before_heads, (collapsed, expanded, before_heads))

        # ---------------------------------------------------------- 2. menu ellipsis / clipping
        menus = {}
        for mid in ["mb-file", "mb-sim", "mb-settings", "mb-view", "mb-help"]:
            page.locator("#" + mid).click()
            page.wait_for_timeout(280)
            items = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-dropdown > .mb-item')).map(n => {
                const lab = n.querySelector('.mb-label'); const r = n.getBoundingClientRect();
                return { label: lab ? lab.textContent.trim() : '', clipW: n.scrollWidth > n.clientWidth + 1, clipH: n.scrollHeight > n.clientHeight + 1,
                         labClip: lab ? (lab.scrollWidth > lab.clientWidth + 1) : false, w: Math.round(r.width) }; })""")
            menus[mid] = items
            page.keyboard.press("Escape")
            page.wait_for_timeout(180)
        all_items = [it for v in menus.values() for it in v]
        clipped = [it for it in all_items if it["clipW"] or it["clipH"] or it["labClip"]]
        check("2a no menu item is clipped (no horizontal or vertical overflow anywhere in the 5 menus — nothing is truncated)",
              clipped == [], clipped[:6])
        els = [it["label"] for it in all_items if it["label"].endswith("…")]
        check("2b items ending in … are intentional dialog triggers, not truncated text (打开项目文件夹… / 项目设置… / 仿真器… / 界面配置… 等 11 项，菜单全宽 234px 内文字未裁切)",
              len(els) >= 8 and all(not it["clipW"] and not it["labClip"] for it in all_items if it["label"].endswith("…")),
              els)
        check("2c the old tree 展开/折叠层级 item is gone from the 视图 menu",
              "展开/折叠层级" not in [it["label"] for it in menus["mb-view"]], [it["label"] for it in menus["mb-view"]])

        # ---------------------------------------------------------- 3. array button gone
        a = page.evaluate("""() => ({ btn: !!document.getElementById('btn-array-panel'), arrTool: document.querySelectorAll('.arr-tool').length,
            tools: Array.from(document.querySelectorAll('.wave-tools .tool-btn')).map(b => b.id) })""")
        check("3a the wave toolbar 数组 button (#btn-array-panel / .arr-tool) is removed", not a["btn"] and a["arrTool"] == 0, a)
        check("3b wave toolbar now = zoom-out, zoom-in, pan-left, pan-right, fit(100 icon), clear, close-wave (v0.25.0 added the two pan buttons; v0.29 added close-wave)",
              a["tools"] == ["btn-zoom-out", "btn-zoom-in", "btn-pan-left", "btn-pan-right", "btn-fit", "btn-clear-waves", "btn-close-wave"], a["tools"])

        # ---------------------------------------------------------- 4. no duplicate 波形 N 行
        w = page.evaluate("""() => ({ count: !!document.getElementById('wave-row-count'), titleText: (document.querySelector('.wave-head .panel-title') || {}).innerText || '',
            titleTexts: Array.from(document.querySelectorAll('.wave-head .panel-title *')).map(n => n.textContent.trim()).filter(Boolean),
            hasIcon: !!document.querySelector('.wave-head .panel-title .panel-ico svg'), dockBadge: (document.getElementById('dock-wave-badge') || {}).textContent || '' })""")
        check("4a #wave-row-count is gone and the wave head no longer prints '波形' (the dock tab already says 波形)", not w["count"] and w["titleText"].strip() == "", w)
        check("4b the accent wave icon remains in the wave head and the dock badge still shows the row count (0 行)", w["hasIcon"] and w["dockBadge"].strip() == "0 行", w)
        page.evaluate("() => { for (const p of ['tb.clk','tb.dut.q','tb.en']) window.__wavebridge.addSignalByPath(p); }")
        page.wait_for_timeout(1300)
        badge = page.evaluate("() => (document.getElementById('dock-wave-badge') || {}).textContent || ''")
        check("4c after adding 3 signals the dock badge updates to '3 行' (synced on rows change, not only by the poll)", badge.strip() == "3 行", badge)

        # ---------------------------------------------------------- 5. Fit icon (100 box)
        f = page.evaluate("""() => { const b = document.getElementById('btn-fit'); if (!b) return null; const s = b.querySelector('svg'); const tx = s ? s.querySelector('text') : null;
            return { hasSvg: !!s, textInSvg: tx ? tx.textContent : null, text: b.textContent.trim(), cls: b.className, title: b.title,
                     aria: b.getAttribute('aria-label'), w: Math.round(b.getBoundingClientRect().width), h: Math.round(b.getBoundingClientRect().height),
                     rect: s ? !!s.querySelector('rect') : false }; }""")
        check("5a #btn-fit is now a [100] box icon: svg with rect + <text>100</text>, button text is '100' (not 'Fit'), not a text button",
              f and f["hasSvg"] and f["rect"] and f["textInSvg"] == "100" and f["text"] == "100"
              and "tool-btn-text" not in f["cls"] and f["title"] == "适应全部范围 (F)" and f["aria"] == "适应全部范围 (F)"
              and 24 <= f["w"] <= 30 and 20 <= f["h"] <= 30, f)
        # fit still works: zoom in then click the icon
        page.evaluate("() => window.__wavebridge.app.wave.zoomAt(60000, 0.4)")
        page.wait_for_timeout(250)
        z = page.evaluate("() => { const w = window.__wavebridge.app.wave; return [w.view.t0, w.view.t1]; }")
        page.locator("#btn-fit").click()
        page.wait_for_timeout(400)
        full = page.evaluate("() => { const w = window.__wavebridge.app.wave; return Math.abs(w.view.t0 - w.wave.start) < 0.01 && Math.abs(w.view.t1 - w.wave.end) < 0.01; }")
        check("5b clicking the [100] icon still restores the full time range", full is True, z)
        page.keyboard.press("f")
        page.wait_for_timeout(200)
        check("5c F shortcut still fits", page.evaluate("() => { const w = window.__wavebridge.app.wave; return Math.abs(w.view.t0 - w.wave.start) < 0.01 && Math.abs(w.view.t1 - w.wave.end) < 0.01; }") is True)

        # English: aria-label translated, icon text stays 100
        page.evaluate("async () => await window.__wavebridge.api.languageSelect('en-US')")
        page.wait_for_timeout(900)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(700)
        en = page.evaluate("""() => { const b = document.getElementById('btn-fit'); return { aria: b ? b.getAttribute('aria-label') : null, text: b ? b.textContent.trim() : null,
            waveText: (document.querySelector('.wave-head .panel-title') || {}).innerText || '', title: b ? b.title : null }; }""")
        check("5d English: Fit icon aria-label = 'Fit all (F)', text still 100 (not translated to gibberish)", en["aria"] == "Fit all (F)" and en["text"] == "100", en)
        page.evaluate("async () => await window.__wavebridge.api.languageSelect('zh-CN')")
        page.wait_for_timeout(700)

        page.screenshot(path=os.path.join(args.shots, "120-v20-wave-head.png"))
        check("6 no page-level JS error occurred", page_errors == [], page_errors[:3])
        browser.close()

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": args.base, "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": page_errors}
    try:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    except Exception as e:
        print("report write failed:", e)
    print(f"==== {passed}/{len(results)} checks passed ====", flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
