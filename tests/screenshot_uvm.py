"""Capture screenshots of the UVM hello run (UVM badge + log drawer summary)."""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "docs", "screenshots")


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8768/"
    os.makedirs(SHOTS, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROME, headless=True, args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = b.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        page.goto(url, wait_until="networkidle")
        page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
        page.wait_for_selector("#code-view .code-line", timeout=10000)
        page.wait_for_timeout(500)

        badge = page.text_content("#status-badge")
        chip = page.text_content("#uvm-chip")
        print("badge:", badge, "| uvm chip:", chip)
        page.screenshot(path=os.path.join(SHOTS, "14-uvm-empty.png"))

        # switch source tab to the testbench package to show UVM class code
        tabs = page.locator(".source-tab")
        print("tabs:", [tabs.nth(i).text_content() for i in range(tabs.count())])
        for i in range(tabs.count()):
            if "uvm_hello_pkg" in (tabs.nth(i).text_content() or ""):
                tabs.nth(i).click()
                break
        page.wait_for_timeout(600)

        # filter hierarchy to the DUT signals
        page.locator("#tree-search").fill("tb_top.dut")
        page.wait_for_timeout(500)
        names = ["tb_top.clk", "tb_top.dut.rst_n", "tb_top.dut.en", "tb_top.dut.inc", "tb_top.dut.q"]
        added = page.evaluate("""(names) => {
            const wb = window.__wavebridge; const out = [];
            for (const p of names) { if (wb.addSignalByPath(p)) out.push(p); }
            return out;
        }""", names)
        page.wait_for_timeout(900)
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }""")
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(SHOTS, "15-uvm-waveform.png"))

        page.locator("#btn-log").click()
        page.wait_for_timeout(800)
        page.screenshot(path=os.path.join(SHOTS, "16-uvm-log-drawer.png"))

        print("added:", added, "errors:", errs[:5])
        b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
