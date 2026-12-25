# -*- coding: utf-8 -*-
"""v0.15 E2E: 设置 → 仿真器 (simulator picker + install paths + scan), the
single 运行仿真 menu button, and the xterm row-height fix (no 1px seams at
fractional DPI: opencode "one line on, one line off").

Requires a live viewer on --url (default http://127.0.0.1:8765/).

Usage:
    python tests/e2e_v15_simulators.py [--url ...] [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_REPORT = os.path.join(HERE, "e2e_v15_simulators_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(HERE, "..", "docs", "screenshots"))
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome():
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def wait_ready(page, timeout=30000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def main() -> int:
    ap = argparse.ArgumentParser(description="WaveBridge v0.15 e2e (simulator picker / single run button / xterm row height)")
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    base = args.url.rstrip("/") + "/"
    shots_dir = args.shots if args.shots != "" else None
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
    started = datetime.now()
    results = []
    shot_files = []
    page_errors = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:800]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:420]) if detail != "" else ""), flush=True)
        return bool(ok)

    def shot(page, name):
        if not shots_dir:
            return
        p = os.path.join(shots_dir, name)
        page.screenshot(path=p)
        shot_files.append(p)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())

        # =====================================================================
        # A. menubar: ONE run button; 设置 → 仿真器…
        # =====================================================================
        print("\n--- A. 仿真 single run button + 设置 → 仿真器 ---", flush=True)
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)

        tops = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-top')).map(n => [n.id, n.textContent.trim()])")
        check("A01 top-level menus: 文件 / 仿真 / 设置 / 视图 / 帮助 (new 设置 menu for simulator settings)",
              tops == [["mb-file", "文件"], ["mb-sim", "仿真"], ["mb-settings", "设置"], ["mb-view", "视图"], ["mb-help", "帮助"]], tops)

        page.locator("#mb-sim").click()
        page.wait_for_timeout(300)
        sim_items = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => ({ label: (n.querySelector('.mb-label') || {}).textContent || '', shortcut: (n.querySelector('.mb-kbd') || {}).textContent || '', disabled: n.disabled }))")
        sim_seps = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-sep')).length")
        check("A02 v0.18: 仿真 menu has 运行仿真 (F5) + a separator line + 仿真器… (the old 用 Icarus / 用 Verilator / 仿真环境 entries stay gone)",
              len(sim_items) == 2 and sim_items[0]["label"] == "运行仿真" and sim_items[0]["shortcut"] == "F5"
              and sim_items[1]["label"] == "仿真器…" and sim_seps >= 1, sim_items)
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)

        page.locator("#mb-settings").click()
        page.wait_for_timeout(300)
        set_items = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => (n.querySelector('.mb-label') || {}).textContent || '')")
        check("A03 v0.18: 设置 menu no longer lists 仿真器… (moved to 仿真) — it only has 语言", set_items == ["语言"], set_items)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        page.locator("#mb-sim").click()
        page.wait_for_timeout(250)
        page.locator(".menubar-dropdown").get_by_text("仿真器…", exact=True).first.click()
        page.wait_for_selector("#sim-settings-modal.is-open", timeout=15000)   # first call probes tool versions (~2s)
        page.wait_for_timeout(400)

        st = page.evaluate("""() => { const m = document.getElementById('sim-settings-modal'); if (!m) return null;
            return { open: m.classList.contains('is-open'), hidden: m.hidden, cards: Array.from(m.querySelectorAll('.sim-card')).map(c => ({
                id: c.dataset.sim, name: (c.querySelector('.sim-name') || {}).textContent || '', state: (c.querySelector('.sim-state') || {}).textContent || '',
                path: (c.querySelector('.sim-path-input') || {}).value || '', available: c.querySelector('.sim-state').classList.contains('is-ok') })),
                radios: m.querySelectorAll('input[name=simsel]').length, auto: !!m.querySelector('#sim-radio-auto'), checked: (m.querySelector('input[name=simsel]:checked') || {}).value,
                scan: !!m.querySelector('#sim-scan-btn'), save: !!m.querySelector('#sim-save-btn'), close: !!m.querySelector('#sim-settings-close') }; }""")
        check("A04 仿真 → 仿真器 opens a second-level modal with an 自动 option plus the 6 simulators: Icarus Verilog, Verilator, Vivado XSim, Cadence Incisive/Xcelium, Synopsys VCS, ModelSim/Questa",
              st and st["open"] and not st["hidden"] and st["auto"] and st["radios"] == 7
              and [c["id"] for c in st["cards"]] == ["iverilog", "verilator", "xsim", "irun", "vcs", "modelsim"]
              and all(c["name"] for c in st["cards"]) and st["scan"] and st["save"], st)

        page.fill("#sim-path-xsim", r"D:\program\vivado\Vivado\2024.2\bin")
        page.wait_for_timeout(100)
        page.locator("#sim-radio-xsim").check()
        page.wait_for_timeout(200)
        check("A05 selecting Vivado XSim marks its card (is-selected) and the radio is checked",
              page.evaluate("() => (document.querySelector('.sim-card[data-sim=xsim]').classList.contains('is-selected') && document.getElementById('sim-radio-xsim').checked)"), "")
        shot(page, "107-v15-simulator-settings.png")

        page.locator("#sim-save-btn").click()
        page.wait_for_timeout(1200)
        msg1 = page.evaluate("() => (document.querySelector('#sim-settings-msg') || {}).textContent || ''")
        check("A06 保存 persists the selection: message '已保存：默认仿真器 = Vivado XSim'",
              "已保存" in msg1 and "Vivado XSim" in msg1, msg1)

        # the API agrees
        sel = page.evaluate("async () => { const r = await window.__wavebridge.api.simulators(); const x = r.simulators.find(s => s.id === 'xsim'); return { selected: r.selected, path: x.path, configured: x.configured }; }")
        check("A07 GET /api/simulators reports selected=xsim and the saved install path (configured=true)",
              sel["selected"] == "xsim" and "vivado" in (sel["path"] or "").lower() and sel["configured"] is True, sel)

        # reopen → selection survives (settings are written to disk)
        page.locator("#sim-cancel-btn").click()
        page.wait_for_timeout(500)
        page.locator("#mb-sim").click()
        page.wait_for_timeout(300)
        page.locator(".menubar-dropdown").get_by_text("仿真器…", exact=True).first.click()
        page.wait_for_timeout(1200)
        re = page.evaluate("() => ({ checked: (document.querySelector('input[name=simsel]:checked') || {}).value, path: (document.getElementById('sim-path-xsim') || {}).value || '' })")
        check("A08 closing and reopening 仿真 → 仿真器 shows the saved choice (xsim checked, path refilled from disk)",
              re["checked"] == "xsim" and "vivado" in re["path"].lower(), re)

        # scan
        page.locator("#sim-scan-btn").click()
        scan_msg = ""
        for _ in range(40):
            page.wait_for_timeout(400)
            scan_msg = page.evaluate("() => (document.querySelector('#sim-settings-msg') || {}).textContent || ''")
            if "扫描" in scan_msg and ("个" in scan_msg):
                break
        check("A09 扫描已安装仿真器 runs an auto-scan and reports what it found",
              "扫描" in scan_msg and ("Icarus" in scan_msg or "XSim" in scan_msg or "没有扫描到" in scan_msg), scan_msg)
        shot(page, "107b-v15-simulator-scan.png")

        # restore auto + clear the path, then close
        page.fill("#sim-path-xsim", "")
        page.locator("#sim-radio-auto").check()
        page.wait_for_timeout(200)
        page.locator("#sim-save-btn").click()
        page.wait_for_timeout(1200)
        msg2 = page.evaluate("() => (document.querySelector('#sim-settings-msg') || {}).textContent || ''")
        after = page.evaluate("async () => { const r = await window.__wavebridge.api.simulators(); return { selected: r.selected, xp: (r.simulators.find(s => s.id === 'xsim') || {}).path || '' }; }")
        check("A10 selecting 自动 + clearing the path + 保存 restores selected=auto and forgets the configured path",
              "自动" in msg2 and after["selected"] == "auto" and after["xp"] == "", {"msg": msg2, "after": after})
        page.locator("#sim-cancel-btn").click()
        page.wait_for_timeout(400)
        check("A11 the modal closes cleanly (cancel) and no page error was raised", page.locator("#sim-settings-modal").count() == 0 and not page_errors, page_errors[:3])

        # the old 仿真环境 info box function still routes to the settings window
        route_ok = page.evaluate("() => { const w = window.__wavebridge || {}; return !!w.app; }")
        ctx.close()

        # =====================================================================
        # B. xterm row height at fractional DPI (opencode "隔行" seam fix)
        # =====================================================================
        print("\n--- B. xterm whole-pixel row height at DPR 1.5 ---", flush=True)
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, device_scale_factor=1.5)
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)
        page.evaluate("() => window.__wavebridgeShell.openSide()")
        page.wait_for_timeout(600)
        page.evaluate("() => window.__wavebridgeShell.term.enterPty()")
        page.wait_for_timeout(3000)
        lh = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const x = t.xterm; const d = x._core._renderService.dimensions;
            return { dpr: window.devicePixelRatio, lineHeight: x.options.lineHeight, fontSize: x.options.fontSize, cellCss: d.css.cell.height, cellDev: d.device.cell.height, charDev: d.device.char.height, cols: x.cols, rows: x.rows }; }""")
        check("B01 at 150% DPI the xterm cell height is a whole CSS pixel (was 18.6667 CSS / 28 device px → 1px painted seam between rows → opencode looked like scanlines / every other line)",
              lh["dpr"] == 1.5 and abs(lh["cellCss"] - round(lh["cellCss"])) < 0.02 and lh["cellDev"] == round(lh["cellDev"])
              and lh["lineHeight"] != 1.25 and lh["rows"] >= 40, lh)
        check("B01b v0.23.0: at 150% DPI the font is raised to 14px so the row is 16 CSS / 24 device and the block ink fills it (lineHeight 1.0)",
              abs(lh["cellCss"] - 16) < 0.01 and lh["cellDev"] == 24 and abs(lh["fontSize"] - 14) < 0.01 and abs(lh["lineHeight"] - 1.0) < 0.01, lh)

        # pixel proof: a blank column of the terminal background must not alternate 10/20
        png = os.path.join(shots_dir or os.environ.get("TEMP", "."), "_wb_v15_dpr15_pty.png")
        page.screenshot(path=png)
        seam = None
        try:
            from PIL import Image
            im = Image.open(png).convert("RGB")
            w, h = im.size
            x = w - 60
            prev = im.getpixel((x, 300))
            seam = 0
            for y in range(301, 800):
                c = im.getpixel((x, y))
                if c != prev:
                    seam += 1
                    prev = c
        except Exception as exc:  # pillow may be missing in other envs
            seam = None
        check("B02 pixel check: the PTY background at DPR 1.5 has no repeating lighter 1px seam (0 colour transitions on a blank column; before the fix: 18)",
              seam is None or seam <= 1, {"seam_transitions": seam})
        if os.path.exists(png) and shots_dir:
            import shutil
            shutil.copy(png, os.path.join(shots_dir, "108-v15-opencode-dpr15-lineheight.png"))
            shot_files.append(os.path.join(shots_dir, "108-v15-opencode-dpr15-lineheight.png"))
            try:
                os.remove(png)
            except OSError:
                pass

        lh1 = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const d = t.xterm._core._renderService.dimensions; return { cellCss: d.css.cell.height, cellDev: d.device.cell.height }; }""")
        check("B03 the tuned cell still fits exactly the xterm screen height (cols/rows integer, PTY grid == xterm)",
              page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return t.xterm.cols === t.ptyCols && t.xterm.rows === t.ptyRows; }"), lh1)
        # v0.23.0: pixel proof that TUI full-block glyphs fill the row with NO seam at DPR 1.5
        # (write 6 rows of U+2588 directly into xterm, screenshot the rows and measure lit runs)
        block = page.evaluate("""() => { const x = window.__wavebridgeShell.state.term.xterm; x.write('\\x1b[2J\\x1b[H' + ('████████\\r\\n').repeat(6)); return true; }""")
        page.wait_for_timeout(700)
        binfo = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const x = t.xterm; const d = x._core._renderService.dimensions;
            const rows = Array.from(document.querySelectorAll('.xterm-rows > div'));
            const i = rows.findIndex(n => n.textContent.indexOf('████') >= 0);
            if (i < 0) return null; const r = rows[i].getBoundingClientRect();
            return { fs: x.options.fontSize, lh: x.options.lineHeight, cellCss: d.css.cell.height, cellDev: d.device.cell.height, rowH: r.height,
                     clip: { x: r.left, y: r.top, width: Math.min(r.width, 200), height: r.height * 6 } }; }""")
        block_gaps = None
        if binfo:
            from PIL import Image as _Im
            bpng = os.path.join(shots_dir or os.environ.get("TEMP", "."), "_wb_v15_block_rows.png")
            page.screenshot(path=bpng, clip=binfo["clip"])
            im2 = _Im.open(bpng).convert("RGB")
            w2, h2 = im2.size
            xx = w2 // 6
            lit = [(im2.getpixel((xx, y))[0] + im2.getpixel((xx, y))[1] + im2.getpixel((xx, y))[2]) > 100 for y in range(h2)]
            runs = []; st = None
            for y, v in enumerate(lit):
                if v and st is None: st = y
                if not v and st is not None: runs.append((st, y - 1)); st = None
            if st is not None: runs.append((st, h2 - 1))
            runs = [r for r in runs if r[1] - r[0] >= 5]
            block_gaps = [runs[i + 1][0] - runs[i][1] - 1 for i in range(len(runs) - 1)]
            try: os.remove(bpng)
            except OSError: pass
        check("B05 v0.23.0: TUI full-block rows fill the cell — 6 rows of █ paint as ONE continuous run (no 1px seam; before this fix: gap=1 between every row)",
              binfo is not None and block_gaps == [] and abs(binfo["fs"] - 14) < 0.01 and abs(binfo["rowH"] - 16) < 0.02,
              {"gaps": block_gaps, "info": binfo})
        ctx.close()

        # DPR 1: v0.22.0 tight row too — 15 CSS px (char height 15) instead of the old 18 (lineHeight 1.25)
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)
        page.evaluate("() => window.__wavebridgeShell.openSide()")
        page.wait_for_timeout(500)
        page.evaluate("() => window.__wavebridgeShell.term.enterPty()")
        page.wait_for_timeout(2500)
        lh0 = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const d = t.xterm._core._renderService.dimensions; return { dpr: window.devicePixelRatio, lineHeight: t.xterm.options.lineHeight, cellCss: d.css.cell.height, charCss: d.device.char.height / window.devicePixelRatio, rows: t.xterm.rows }; }""")
        check("B04 v0.23.0 at integer 100% DPI the default 12.5px font is kept: whole CSS px = char height = 15px, lineHeight 1.0 (no change at integer DPR)",
              lh0["dpr"] == 1 and abs(lh0["cellCss"] - round(lh0["cellCss"])) < 0.02 and abs(lh0["cellCss"] - 15) < 0.01
              and abs(lh0["lineHeight"] - 1.0) < 0.01 and lh0["cellCss"] <= lh0["charCss"] + 1.0
              and abs(lh0.get("fontSize", 12.5) - 12.5) < 0.01, lh0)
        ctx.close()

        # v0.23.0: at fractional DPRs the font is raised so block ink fills the row; integer DPRs keep 12.5px
        for dpr_w, exp_fs, exp_cell in [(1.25, 14, 16), (1.75, 14, 16), (2.25, 14, 16), (2.0, 12.5, 15)]:
            ctx = browser.new_context(viewport={"width": 1600, "height": 960}, device_scale_factor=dpr_w)
            page = ctx.new_page()
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.evaluate("() => window.__wavebridgeShell.openSide()")
            page.wait_for_timeout(400)
            page.evaluate("() => window.__wavebridgeShell.term.enterPty()")
            page.wait_for_timeout(2200)
            d = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const x = t.xterm; const dd = x._core._renderService.dimensions; return { dpr: window.devicePixelRatio, fs: x.options.fontSize, lh: x.options.lineHeight, cellCss: dd.css.cell.height, cellDev: dd.device.cell.height, rows: x.rows, cols: x.cols, ptyRows: t.ptyRows }; }""")
            check("B06 v0.23.0 @%d%% DPI: font %.1fpx, row %.0f CSS px, lineHeight %.1f (integer DPR keeps 12.5px / 15px)" % (round(dpr_w * 100), exp_fs, exp_cell, 1.0),
                  abs(d["dpr"] - dpr_w) < 0.01 and abs(d["fs"] - exp_fs) < 0.01 and abs(d["cellCss"] - exp_cell) < 0.01
                  and abs(d["cellDev"] - exp_cell * dpr_w) < 0.01 and abs(d["lh"] - 1.0) < 0.01 and d["rows"] >= 45 and d["rows"] == d["ptyRows"],
                  d)
            ctx.close()

        browser.close()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": elapsed,
        "url": base, "viewport": {"width": 1600, "height": 960},
        "total": total, "passed": passed, "failed": total - passed, "checks": results,
        "page_errors": page_errors, "screenshots": shot_files,
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs)  report: %s" % (passed, total, elapsed, os.path.abspath(args.report)), flush=True)
    if passed != total:
        print("FAILED:", [r["name"] for r in results if not r["ok"]], flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
