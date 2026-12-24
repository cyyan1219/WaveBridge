"""Capture a screenshot of the sv_features run (X/Z rendering + SV hierarchy)."""
from __future__ import annotations

import os
import sys

from playwright.sync_api import sync_playwright

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.join(ROOT, "docs", "screenshots")


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8766/"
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

        # switch to the interface source to show SV tokens in the source panel
        page.locator(".source-tab", has_text="stream_proc").click()
        page.wait_for_timeout(500)
        # add signals via the public debug hook (same path as drag&drop)
        names = ["tb.clk", "tb.rst_n", "tb.shared_bus", "tb.unresolved", "tb.dut.state_dbg",
                 "tb.dut.s.valid", "tb.dut.s.ready", "tb.dut.s.data", "tb.dut.result", "tb.dut.work"]
        added = page.evaluate("""(names) => {
            const wb = window.__wavebridge; const out = [];
            for (const p of names) { if (wb.addSignalByPath(p)) out.push(p); }
            return out;
        }""", names)
        page.wait_for_timeout(1000)
        page.screenshot(path=os.path.join(SHOTS, "10-sv-features.png"))

        # zoom to the X/Z window: 0 .. 60ns of 305ns => zoom ~5x around left
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.zoomAt(45000, 0.28); w.setCursor(10000, 'a'); w.setCursor(50000, 'b'); }""")
        page.wait_for_timeout(500)
        page.screenshot(path=os.path.join(SHOTS, "11-sv-xz-zoom.png"))
        print("added:", added)
        print("errors:", errs[:5])
        b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
