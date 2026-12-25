# -*- coding: utf-8 -*-
"""v0.22.0 E2E: hierarchy top-level name was clipped
("tb_picorv…", module badge "tb_picorv…", top chip "top: tb_picorv…")
  - hierarchy.js no longer renders a module badge that merely repeats the instance name
  - .tree-scope-name gets priority over .hier-module (badge shrinks first)
  - #tree-top-chip may use the whole header width (was max-width:60%)
Also: xterm row height is now tight (ceil(char height)) — checked in e2e_v15 B01b/B04/B05.

Run: python tests/e2e_v22.py  (viewers: 8765 counter demo, 8771 picorv32_uvm long names)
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
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--long-url", default="http://127.0.0.1:8771/")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--shots", default=os.path.join(os.environ.get("TEMP", "."), "wb_v22_shots"))
    ap.add_argument("--report", default=os.path.join(os.environ.get("TEMP", "."), "wb_v22_reports", "e2e_v22.json"))
    args = ap.parse_args()
    os.makedirs(args.shots, exist_ok=True)
    os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)

    started = time.time()
    results = []
    page_errors = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
        print(("PASS " if ok else "FAIL ") + name + ("  — " + str(detail)[:300] if not ok else ""), flush=True)

    def measure(page):
        return page.evaluate("""() => {
            const chip = document.getElementById('tree-top-chip');
            const rows = Array.from(document.querySelectorAll('#tree-root .tree-scope-head'));
            return {
              chip: chip ? { text: chip.textContent, clip: chip.scrollWidth > chip.clientWidth + 1, maxW: getComputedStyle(chip).maxWidth } : null,
              rows: rows.map(h => {
                const n = h.querySelector('.tree-scope-name'); const mod = h.querySelector('.hier-module');
                return { path: h.dataset.path, name: n ? n.textContent : '', clip: n ? (n.scrollWidth > n.clientWidth + 1) : true,
                         mod: mod ? mod.textContent : null, modClip: mod ? (mod.scrollWidth > mod.clientWidth + 1) : null,
                         nameKey: n ? n.textContent : '', modKey: mod ? mod.textContent : '' };
              }),
              nameClips: rows.filter(h => { const n = h.querySelector('.tree-scope-name'); return n && n.scrollWidth > n.clientWidth + 1; })
                               .map(h => h.dataset.path)
            };
        }""")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())

        # ------------------------------------------------------- counter demo
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(900)
        m = measure(page)
        check("A01 counter: the tree top chip is not clipped (scrollWidth <= clientWidth) — max-width 100% instead of 60%",
              m["chip"] and m["chip"]["clip"] is False, m["chip"])
        tb = next((r for r in m["rows"] if r["path"] == "tb"), None)
        dut = next((r for r in m["rows"] if r["path"] == "tb.dut"), None)
        check("A02 counter top row: name 'tb' is not clipped and there is NO module badge repeating the instance name (module == name)",
              tb and tb["name"] == "tb" and tb["clip"] is False and tb["mod"] is None, tb)
        check("A03 other rows keep their module badge (tb.dut → counter), not clipped",
              dut and dut["mod"] == "counter" and dut["modClip"] is False and dut["clip"] is False, dut)
        # narrow the tree panel: the name must win, the module badge shrinks first
        page.evaluate("() => { const p = document.getElementById('tree-panel'); p.style.width = '190px'; p.style.flex = 'none'; }")
        page.wait_for_timeout(300)
        narrow = measure(page)
        check("A04 when the hierarchy is narrow the instance names still win over module badges: .tree-scope-name flex-shrink 0, .hier-module flex-shrink 1000",
              page.evaluate("""() => { const n = document.querySelector('#tree-root .tree-scope-head .tree-scope-name'); const b = document.querySelector('#tree-root .tree-scope-head .hier-module'); const cs = n ? getComputedStyle(n) : null; const cb = b ? getComputedStyle(b) : null;
                  return !!cs && !!cb && cs.flexShrink === '0' && cb.flexShrink === '1000' && parseFloat(cb.maxWidth) <= 999; }"""),
              narrow.get("nameClips"))
        page.evaluate("() => { const p = document.getElementById('tree-panel'); p.style.width = ''; p.style.flex = ''; }")
        ctx.close()

        # ------------------------------------------------------- long-name demo
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(args.long_url, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(900)
        L = measure(page)
        check("B01 picorv32_uvm: top chip shows the full top name, no clip", L["chip"] and L["chip"]["clip"] is False, L["chip"])
        check("B02 no hierarchy name is clipped anywhere (was: tb_top / genblk1.pcpi_mul / top chip)", L["nameClips"] == [], L["nameClips"])
        top = next((r for r in L["rows"] if r["path"] == "tb_top"), None)
        check("B03 top row tb_top has no duplicate module badge (module == name)", top and top["mod"] is None and top["name"] == "tb_top", top)
        with_mod = [r for r in L["rows"] if r.get("mod")]
        check("B04 rows whose module differs keep a badge (e.g. u_dut → picorv32); badges may ellipsize but names never do",
              len(with_mod) >= 1 and all(r["clip"] is False for r in L["rows"]), [r["path"] for r in with_mod][:3])
        page.screenshot(path=os.path.join(args.shots, "121-v22-hierarchy-names.png"))
        ctx.close()

        check("C01 no page-level JS error occurred", page_errors == [], page_errors[:3])
        browser.close()

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": args.url, "long_url": args.long_url, "total": len(results), "passed": passed,
              "failed": len(results) - passed, "checks": results, "page_errors": page_errors}
    try:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    except Exception as e:
        print("report write failed:", e)
    print(f"==== {passed}/{len(results)} checks passed ====", flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
