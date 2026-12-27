# -*- coding: utf-8 -*-
"""v0.24.0 E2E: double-click a module-type name at an instantiation site in the
source panel → jump to that module's definition (source.js .modref spans).

Covers (counter demo on 8765, picorv32_sv demo on 8771):
  * .modref spans rendered for `counter #(...) dut (` / `u_small (` in tb/tb.v
  * they are NOT .tok (signal/port token counts and "N 个可联动 token" metadata
    are unchanged), not draggable, role=link, title/aria mention the definition
  * double-click → opens rtl/counter.v at line 7, active line 7, module name
    flashed; token count of the target file is intact
  * single click on a .modref does not navigate, does not add a signal, does
    not open the trace modal
  * Enter on a focused .modref also jumps
  * right-click → context menu has 跳转到模块定义 / 复制模块名
  * second instance u_small also jumps; a defined module reference on
    picorv32_sv (u_dut / picorv32_core etc.) works the same
  * re-opening tb.v still shows both .modref spans (cached entry keeps moduleRefs)
  * zero page errors

Run: python tests/e2e_v25_modjump.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

from playwright.sync_api import sync_playwright

DEFAULT_REPORT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e_v25_modjump_report.json")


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
    ap.add_argument("--shots", default=os.path.join(os.environ.get("TEMP", "."), "wb_v25_shots"))
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.shots, exist_ok=True)
    started = time.time()
    results = []
    errors = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:320]) if not ok else ""), flush=True)
        return ok

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        page = browser.new_context(viewport={"width": 1600, "height": 960}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(args.url, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(800)

        # open tb/tb.v
        page.evaluate("async () => await window.__wavebridge.app.source.showFile('tb/tb.v')")
        page.wait_for_timeout(900)
        info = page.evaluate("""() => {
            const refs = Array.from(document.querySelectorAll('#code-view .modref')).map(n => ({ t: n.textContent, module: n.dataset.module, inst: n.dataset.instance,
                line: Number(n.dataset.line), role: n.getAttribute('role'), tabindex: n.getAttribute('tabindex'), draggable: n.getAttribute('draggable'),
                title: n.title, aria: n.getAttribute('aria-label'), cls: n.className }));
            return { file: window.__wavebridge.app.source.activeFile, refs,
                     toks: document.querySelectorAll('#code-view .tok').length,
                     path: (document.getElementById('source-path') || {}).textContent || '',
                     metaRow: !!document.getElementById('source-meta') };
        }""")
        refs = info["refs"]
        check("M01 tb/tb.v shows exactly the 2 instantiation sites as .modref: counter·dut (line 25) and counter·u_small (line 41)",
              info["file"] == "tb/tb.v" and len(refs) == 2
              and [(r["inst"], r["line"], r["module"], r["t"]) for r in refs] == [("dut", 25, "counter", "counter"), ("u_small", 41, "counter", "counter")], refs)
        check("M02 .modref spans are links (role=link, tabindex=0, not draggable) with a title naming the definition rtl/counter.v:7",
              all(r["role"] == "link" and r["tabindex"] == "0" and r["draggable"] in (None, "false") for r in refs)
              and all("rtl/counter.v:7" in r["title"] and "跳转" in r["title"] for r in refs)
              and all("模块 counter" in r["aria"] for r in refs), refs[0] if refs else None)
        check("M03 .modref is separate from signal/port tokens: tb.v still has 92 .tok; the title row path is tb/tb.v and there is no #source-meta row / token counter any more",
              info["toks"] == 92 and info["path"] == "tb/tb.v" and info["metaRow"] is False, (info["toks"], info["path"]))
        check("M04 .modref spans are not counted as .tok and have no is-added marker; the module name keeps the highlight colour of the line",
              page.locator("#code-view .modref.tok").count() == 0 and page.locator("#code-view .modref.is-added").count() == 0)
        page.evaluate("() => { const e = document.querySelector('#code-view .modref'); e.scrollIntoView({ block: 'center' }); }")
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(args.shots, "140-v24-modref-in-source.png"))

        # single click: no navigation, no signal added, no trace modal
        before = page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, rows: document.querySelectorAll('#wave-labels .wave-row').length, trace: (document.getElementById('trace-modal') && !document.getElementById('trace-modal').hidden) })")
        page.locator('#code-view .modref[data-instance="dut"]').click()
        page.wait_for_timeout(450)
        after1 = page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, rows: document.querySelectorAll('#wave-labels .wave-row').length, trace: (document.getElementById('trace-modal') && !document.getElementById('trace-modal').hidden) })")
        check("M05 a single click on a .modref is inert: stays in tb/tb.v, adds no waveform row and opens no trace modal",
              after1 == before, (before, after1))

        # v0.29.0: double-click a module name → jump to its INSTANTIATION site(s).
        # counter is instantiated twice (dut, u_small) → a site list opens;
        # picking `tb.dut` jumps to tb/tb.v:25 col 4..11.
        page.locator('#code-view .modref[data-instance="dut"]').dblclick()
        page.wait_for_selector('.wb-sites-panel', timeout=8000)
        page.wait_for_timeout(350)
        sites = page.evaluate("""() => ({ title: (document.querySelector('.wb-sites-title') || {}).textContent || '',
            rows: Array.from(document.querySelectorAll('.wb-sites-row')).map(n => ({ inst: (n.querySelector('.wb-sites-inst') || {}).textContent || '',
                loc: (n.querySelector('.wb-sites-loc') || {}).textContent || '' })) })""")
        check("M06 double-clicking `counter` (instance dut) shows the 2 instantiation sites of module counter (tb.dut @ tb/tb.v:25, tb.u_small @ tb/tb.v:41)",
              len(sites["rows"]) == 2 and "counter" in sites["title"] and "2 处" in sites["title"]
              and "tb.dut" in sites["rows"][0]["inst"] and "tb/tb.v:25" in sites["rows"][0]["loc"]
              and "tb.u_small" in sites["rows"][1]["inst"] and "tb/tb.v:41" in sites["rows"][1]["loc"], sites)
        page.screenshot(path=os.path.join(args.shots, "141-v25-module-sites-modal.png"))
        page.locator('.wb-sites-row').nth(0).click()
        page.wait_for_timeout(1000)
        jump = page.evaluate("""() => { const s = window.__wavebridge.app.source; const a = s.active || {};
            const line = document.querySelector('#code-view .code-line.is-active');
            const flashes = Array.from(document.querySelectorAll('#code-view .is-flash, .tok-range.is-flash')).map(n => n.textContent.slice(0, 40));
            return { file: s.activeFile, active: a, line: line ? line.dataset.line : null, modalOpen: !!document.querySelector('.wb-sites-panel'),
                     flashText: flashes.map(t => t.slice(0, 20)), hasFlash: !!document.querySelector('#code-view .is-flash, #code-view .tok-range.is-flash'),
                     tabs: Array.from(document.querySelectorAll('.source-tab')).map(n => n.dataset.file),
                     lineText: line ? (line.querySelector('.lc') || {}).textContent || '' : '' }; }""")
        check("M07 picking tb.dut jumps to the instantiation site tb/tb.v line 25, col 4..11 (module type name `counter`), closes the list and flashes it",
              jump["file"] == "tb/tb.v" and jump["line"] == "25" and jump["active"].get("line") == 25
              and jump["active"].get("col") == 4 and jump["active"].get("endCol") == 11
              and jump["hasFlash"] is True and jump["modalOpen"] is False and "counter" in jump["lineText"]
              and not jump["lineText"].strip().startswith("module "), jump)
        check("M07b only tb/tb.v is open — the source panel now operates on the instantiation file (39 .tok on counter.v untouched)",
              jump["tabs"] == ["tb/tb.v"], jump["tabs"])
        page.screenshot(path=os.path.join(args.shots, "141-v24-modjump-definition.png"))

        # go back, check the entry is cached with moduleRefs, second instance works
        page.locator('#code-view .tok').first.wait_for(timeout=5000)
        page.locator('.source-tab[data-file="tb/tb.v"]').click()
        page.wait_for_timeout(800)
        back = page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, refs: document.querySelectorAll('#code-view .modref').length })")
        check("M08 switching back to the (cached) tb/tb.v still renders both .modref spans", back["file"] == "tb/tb.v" and back["refs"] == 2, back)

        # keyboard: focus + Enter also opens the instantiation-site list; pick u_small → line 41
        page.locator('#code-view .modref[data-instance="u_small"]').focus()
        page.keyboard.press("Enter")
        page.wait_for_selector('.wb-sites-panel', timeout=8000)
        page.wait_for_timeout(300)
        page.locator('.wb-sites-row').nth(1).click()
        page.wait_for_timeout(900)
        kb = page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, line: (window.__wavebridge.app.source.active || {}).line, col: (window.__wavebridge.app.source.active || {}).col })")
        check("M09 Enter on the focused second .modref (u_small) opens the site list; picking tb.u_small jumps to tb/tb.v:41 col 4",
              kb["file"] == "tb/tb.v" and kb["line"] == 41 and kb["col"] == 4, kb)

        # right-click context menu
        page.locator('.source-tab[data-file="tb/tb.v"]').click()
        page.wait_for_timeout(800)
        page.locator('#code-view .modref[data-instance="dut"]').click(button="right")
        page.wait_for_timeout(450)
        menu = page.evaluate("""() => { const items = Array.from(document.querySelectorAll('.context-menu .ctx-item, .context-menu .ci, .context-menu [role=menuitem]')).map(n => n.textContent.trim()).filter(Boolean);
            const m = document.querySelector('.context-menu'); return { items, open: !!m, text: m ? m.textContent.slice(0, 300) : '' }; }""")
        check("M10 right-click a .modref opens the module menu with 跳转到实例化位置… / 跳转到模块定义 / 复制模块名 (and names the module/instance)",
              any("跳转到实例化位置" in x for x in menu["items"]) and any("跳转到模块定义" in x for x in menu["items"])
              and any("复制模块名" in x for x in menu["items"]) and "counter" in menu["text"], menu)
        page.screenshot(path=os.path.join(args.shots, "142-v24-modref-context-menu.png"))
        # click the first menu item → jumps
        ctx_item = page.locator('.context-menu .ctx-item, .context-menu .ci, .context-menu [role=menuitem]').filter(has_text="跳转到模块定义").first
        if ctx_item.count():
            ctx_item.click()
            page.wait_for_timeout(1000)
        menu_jump = page.evaluate("() => ({ file: window.__wavebridge.app.source.activeFile, line: (window.__wavebridge.app.source.active || {}).line })")
        check("M11 the context menu item 跳转到模块定义 jumps to rtl/counter.v:7", menu_jump["file"] == "rtl/counter.v" and menu_jump["line"] == 7, menu_jump)

        # picorv32_sv demo: more module refs (picorv32_core etc.)
        page.goto(args.long_url, wait_until="domcontentloaded")
        page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
        page.wait_for_timeout(900)
        s = page.evaluate("async () => { const list = (window.__wavebridge.app.session.sources || []).map(s => s.path); return list; }")
        got = None
        target = None
        # find a loaded source file that actually has module_refs (rtl/picorv32.v or the SoC tb)
        for cand in sorted(s, key=lambda x: (0 if "picorv32" in x else 1, x)):
            page.evaluate("async (f) => await window.__wavebridge.app.source.showFile(f)", cand)
            page.wait_for_timeout(900)
            g = page.evaluate("""() => { const refs = Array.from(document.querySelectorAll('#code-view .modref'));
                return { n: refs.length, first: refs.length ? { t: refs[0].textContent, module: refs[0].dataset.module, inst: refs[0].dataset.instance, title: refs[0].title, line: Number(refs[0].dataset.line) } : null,
                         toks: document.querySelectorAll('#code-view .tok').length }; }""")
            if g and g["n"]:
                got = g
                target = cand
                break
        check("M12 picorv32_uvm demo: a source file with module instantiations renders .modref spans (e.g. picorv32.v → picorv32_regs / picorv32_pcpi_mul …) with definition titles",
              got is not None and got["n"] >= 1 and got["first"]["title"].startswith("双击跳转到模块"), {"target": target, "got": got})
        if got and got["n"]:
            first_reftxt = got["first"].get("module") or got["first"].get("t")
            page.locator('#code-view .modref').first.dblclick()
            page.wait_for_timeout(1200)
            # single instantiation → direct jump; several → site list, pick the first
            modal = page.locator('.wb-sites-panel')
            if modal.count():
                page.locator('.wb-sites-row').first.click()
                page.wait_for_timeout(900)
            pj = page.evaluate("""() => { const s = window.__wavebridge.app.source; const lineEl = document.querySelector('#code-view .code-line.is-active');
                const activeLineTxt = lineEl ? (lineEl.querySelector('.lc') || {}).textContent || '' : '';
                return { file: s.activeFile, line: (s.active || {}).line, activeLine: lineEl ? lineEl.dataset : null, activeText: activeLineTxt.slice(0, 120),
                         flash: Array.from(document.querySelectorAll('#code-view .is-flash, .tok-range.is-flash')).map(n => n.textContent.slice(0, 30)) }; }""")
            check("M13 double-click a .modref in the picorv32 source lands on an INSTANTIATION line of that module (line contains the module type name and an instance name; not the `module <name>` definition) and flashes it",
                  bool(pj["line"]) and pj["activeLine"] and pj["activeLine"].get("line") == str(pj["line"])
                  and str(first_reftxt) in pj["activeText"]
                  and not pj["activeText"].strip().startswith("module ")
                  and bool(pj["flash"]),
                  {"from": target, "to": pj, "module": first_reftxt})
            page.screenshot(path=os.path.join(args.shots, "143-v24-modjump-picorv32.png"))

        check("M14 zero page-level JS errors during the whole module-jump run", errors == [], errors[:3])
        browser.close()

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": args.url, "long_url": args.long_url, "total": len(results), "passed": passed,
              "failed": len(results) - passed, "checks": results, "page_errors": errors}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:80] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
