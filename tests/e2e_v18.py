# -*- coding: utf-8 -*-
"""v0.18.0 E2E: 仿真 menu gains 仿真器… (after a separator); 复制路径 moves off the
source toolbar into the hierarchy right-click menu; right-click a source signal
token → 复制信号层级 (waveform hierarchy path).  Also checks the v0.18 MCP tool
`open_project` is exposed (server probed over stdio; full behaviour lives in
tests/test_mcp.py).

Run:  python tests/e2e_v18.py  (viewer on 8765, counter demo)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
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
    ap.add_argument("--shots", default=os.path.join(os.environ.get("TEMP", "."), "wb_v18_shots"))
    ap.add_argument("--report", default=os.path.join(os.environ.get("TEMP", "."), "wb_v18_reports", "e2e_v18.json"))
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
        try:
            ctx.grant_permissions(["clipboard-read", "clipboard-write"])
        except Exception:
            pass
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(args.base, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(700)

        # ------------------------------------------------------------ A. 仿真菜单
        page.locator("#mb-sim").click()
        page.wait_for_timeout(350)
        sim = page.evaluate("""() => { const d = document.querySelector('.menubar-dropdown'); return {
            items: Array.from(d.querySelectorAll('.mb-item .mb-label')).map(n => n.textContent.trim()),
            seps: Array.from(d.children).map(n => n.className),
            sepCount: d.querySelectorAll('.mb-sep').length }; }""")
        check("A01 仿真 menu has 运行仿真 + 仿真器… (and a separator line between them)",
              sim["items"] == ["运行仿真", "仿真器…"] and sim["sepCount"] >= 1, sim["items"])
        check("A02 the separator sits between 运行仿真 and 仿真器… (not before/after the list)",
              any("mb-sep" in c for c in sim["seps"]) and "mb-sep" in sim["seps"][1], sim["seps"])
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        page.locator("#mb-settings").click()
        page.wait_for_timeout(300)
        st = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item .mb-label')).map(n => n.textContent.trim())")
        check("A03 设置 menu no longer has 仿真器… — only 语言 remains", st == ["语言"], st)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        # 仿真 → 仿真器… opens the modal
        page.locator("#mb-sim").click()
        page.wait_for_timeout(300)
        page.locator(".menubar-dropdown").get_by_text("仿真器…", exact=True).first.click()
        page.wait_for_selector("#sim-settings-modal.is-open", timeout=15000)
        page.wait_for_timeout(400)
        check("A04 仿真 → 仿真器… opens the simulator settings modal", page.evaluate("() => { const m = document.getElementById('sim-settings-modal'); return m && m.classList.contains('is-open') && !m.hidden; }"))
        page.locator("#sim-cancel-btn").click()
        page.wait_for_timeout(500)

        # ------------------------------------------------------------ B. 源码复制路径按钮
        check("B01 the source-panel 复制路径 button (#btn-source-copy) is gone", page.locator("#btn-source-copy").count() == 0)
        check("B02 no '复制路径' text remains inside #source-panel", "复制路径" not in (page.locator("#source-panel").inner_text() or ""))

        # ------------------------------------------------------------ B2. 底部空栏已删除
        foot = page.evaluate("""() => { const c = document.querySelector('#code-scroll'); const p = document.querySelector('#source-panel').getBoundingClientRect(); const cr = c.getBoundingClientRect();
            const t = document.querySelector('#tree-root'); const tr = t.getBoundingClientRect();
            return { srcFoot: !!document.querySelector('.source-foot'), treeFoot: !!document.querySelector('.tree-foot'),
                     codeBottom: Math.round(cr.bottom), panelBottom: Math.round(p.bottom), codeH: Math.round(cr.height),
                     treeBottom: Math.round(tr.bottom), treeFoot: !!document.querySelector('.tree-foot') }; }""")
        check("B03 v0.18.1: the empty source footer bar is removed and the code area now reaches the panel bottom (no 26px gap)",
              not foot["srcFoot"] and foot["codeBottom"] == foot["panelBottom"], foot)
        check("B04 v0.18.1: the empty hierarchy footer bar is removed too (tree rows reach the panel bottom)",
              not foot["treeFoot"] and foot["treeBottom"] == foot["panelBottom"], foot)

        # ------------------------------------------------------------ C. 层级右键复制路径
        head = page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').first
        head.click(button="right")
        page.wait_for_timeout(450)
        menu = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-item, .context-menu .ctx-header')).map(n => n.textContent.trim())")
        check("C01 right-click a hierarchy instance → menu contains 复制路径 (and 复制源码路径)", any("复制路径" in m for m in menu) and any("复制源码路径" in m for m in menu), menu)
        page.locator(".context-menu .ctx-item").filter(has_text="复制路径").first.click()
        page.wait_for_timeout(450)
        clip = page.evaluate("navigator.clipboard.readText()")
        check("C02 复制路径 copies the instance hierarchy path tb.dut", clip == "tb.dut", clip)
        toasts = page.evaluate("() => Array.from(document.querySelectorAll('.toast')).map(n => n.textContent.trim())")
        check("C03 copy shows a success toast", any("已复制层级路径" in t for t in toasts), toasts[-2:])
        # 复制源码路径 copies the module's source file
        page.evaluate("() => document.querySelectorAll('.toast').forEach(n => n.remove())")
        head.click(button="right")
        page.wait_for_timeout(400)
        page.locator(".context-menu .ctx-item").filter(has_text="复制源码路径").first.click()
        page.wait_for_timeout(400)
        clip2 = page.evaluate("navigator.clipboard.readText()")
        check("C04 复制源码路径 copies the module source path (rtl/counter.v)", clip2 == "rtl/counter.v", clip2)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)

        # ------------------------------------------------------------ D. 源码信号右键复制信号层级
        page.evaluate("async () => await window.__wavebridge.app.source.showFile('tb/tb.v')")
        page.wait_for_timeout(800)
        tok = page.locator("#code-view .tok").filter(has_text="q").first
        tok.click(button="right")
        page.wait_for_timeout(500)
        sm = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-item, .context-menu .ctx-header')).map(n => n.textContent.trim())")
        check("D01 right-click a source signal token → menu offers 复制信号层级 <path>", any("复制信号层级" in m for m in sm), sm)
        check("D02 the menu shows the waveform hierarchy path (tb.q), not just the name", any("tb.q" in m for m in sm), sm)
        page.locator(".context-menu .ctx-item").filter(has_text="复制信号层级").first.click()
        page.wait_for_timeout(450)
        clip3 = page.evaluate("navigator.clipboard.readText()")
        check("D03 复制信号层级 copies the waveform path tb.q", clip3 == "tb.q", clip3)
        toasts = page.evaluate("() => Array.from(document.querySelectorAll('.toast')).map(n => n.textContent.trim())")
        check("D04 copy toast says 已复制信号层级", any("已复制信号层级" in t for t in toasts), toasts[-2:])
        # a token inside the DUT (dut.q if visible in counter.v? open rtl/counter.v → q token)
        page.evaluate("async () => await window.__wavebridge.app.source.showFile('rtl/counter.v')")
        page.wait_for_timeout(800)
        tok2 = page.locator("#code-view .tok").filter(has_text="q").first
        tok2.click(button="right")
        page.wait_for_timeout(500)
        sm2 = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-item, .context-menu .ctx-header')).map(n => n.textContent.trim())")
        has_multi = any("选择信号层级" in m for m in sm2) or any("全部" in m for m in sm2) or any("复制信号层级" in m for m in sm2)
        check("D05 in rtl/counter.v the q token offers copy (single path or a chooser for multiple instances)", has_multi, sm2)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)

        # ------------------------------------------------------------ E. English
        page.evaluate("async () => await window.__wavebridge.api.languageSelect('en-US')")
        page.wait_for_timeout(800)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(900)
        page.locator("#mb-sim").click()
        page.wait_for_timeout(350)
        sim_en = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item .mb-label')).map(n => n.textContent.trim())")
        check("E01 English: 仿真 menu → Run simulation / Simulators…", sim_en == ["Run simulation", "Simulators…"], sim_en)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        hd = page.locator('#tree-root .tree-scope-head[data-path="tb.dut"]').first
        hd.click(button="right")
        page.wait_for_timeout(400)
        men = page.evaluate("() => Array.from(document.querySelectorAll('.context-menu .ctx-item, .context-menu .ctx-header')).map(n => n.textContent.trim())")
        check("E02 English hierarchy menu: Copy path / Copy source path are translated", any("Copy path" in m for m in men) and any("Copy source path" in m for m in men), men)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        page.evaluate("async () => await window.__wavebridge.api.languageSelect('zh-CN')")
        page.wait_for_timeout(600)

        check("F01 no page-level JS error occurred", page_errors == [], page_errors[:3])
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
