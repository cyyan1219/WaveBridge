"""Capture screenshots of the xz_demo run (4-state X/Z rendering)."""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "docs", "screenshots")


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8767/"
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
        page.wait_for_timeout(500)
        names = ["tb.clk", "tb.data_x", "tb.unknown_bit", "tb.partial_x", "tb.tri_bus", "tb.bus_oe", "tb.bus_drv", "tb.counter"]
        added = page.evaluate("""(names) => {
            const wb = window.__wavebridge; const out = [];
            for (const p of names) { if (wb.addSignalByPath(p)) out.push(p); }
            return out;
        }""", names)
        page.wait_for_timeout(900)
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.setCursor(30000, 'a'); w.setCursor(50000, 'b'); }""")
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(SHOTS, "12-xz-4state.png"))
        # switch to BIN radix to show raw bits incl. x/z
        page.locator("#radix-group button[data-radix='bin']").click()
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(SHOTS, "13-xz-binary.png"))
        print("added:", added)
        print("errors:", errs[:5])
        b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
