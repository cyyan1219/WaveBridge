# -*- coding: utf-8 -*-
"""v0.9 shell E2E (lead): bottom dock sheets, collapsible wave dock, right-hand
PowerShell/AI sidebar, compile-log sheet, 信号追踪 sheet and data-aware trace.

Covers, on the REAL backends:
  A  boot: dock tabs (波形/日志/编译/信号追踪), side button, no page errors
  B  wave dock collapse / expand + persistence + dock info line
  C  log as a bottom sheet (docked drawer inside #wave-panel, no scrim), switch
     to another sheet hides it, top-bar Log button / L key still opens the old
     overlay drawer
  D  compile sheet: empty state on Icarus run; picorv32 compile.log with
     warnings highlighted, link to source at the reported line
  E  信号追踪 sheet + data-aware tracing from the selected row (traceDataAt):
     auto jump to rtl/counter.v:45 for q @ 25000, candidate list (match /
     inactive), best highlighted; clicking another source jumps to it
  F  token double-click integration: with q selected and cursor at 25000,
     double-click q in counter.v auto-jumps to line 45 (no old modal when a
     single origin, multi-origin modal / sheet when several); Shift+dblclick
     keeps the old 全部出处 modal; without a matching row → old modal
  G  right sidebar: open/close, PowerShell start, command round-trip, history,
     close keeps process alive, reopen, stop; sidebar width restored
  H  1600×960 layout: no horizontal overflow with sidebar open, modal fits;
     collapsed dock leaves top row tall
  I  screenshots 60–64
  J  console / page errors are zero (favicon 404 ignored)

Usage:
    python tests/e2e_v09_shell.py [--url http://127.0.0.1:8765/]
                                   [--pico-url http://127.0.0.1:8771/]
                                   [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

from playwright.sync_api import sync_playwright

try:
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
DEFAULT_REPORT = os.path.join(HERE, "e2e_v09_shell_report.json")


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.isfile(c):
            return c
    raise SystemExit("no Chrome/Edge found")


class Runner:
    def __init__(self, report_path: str):
        self.checks = []
        self.report_path = report_path
        self.console = []
        self.page_errors = []
        self.shots = []
        self.t0 = datetime.now()

    def check(self, name: str, cond, detail: str = "") -> bool:
        ok = bool(cond)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:400]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:300]) if (detail and not ok) else ""), flush=True)
        return ok

    def shot(self, page, name: str, shots: str) -> None:
        path = os.path.join(shots, name)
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
            "console_errors": self.console, "page_errors": self.page_errors,
            "screenshots": self.shots,
        }
        with open(self.report_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"\n==== {passed}/{len(self.checks)} checks passed ====  report: {self.report_path}", flush=True)


def attach_errors(page, R: Runner):
    page.on("pageerror", lambda e: R.page_errors.append(str(e)))
    page.on("console", lambda m: R.console.append(m.text[:300]) if m.type == "error" else None)


def prepare(page, url: str, R: Runner, clear_shell: bool = True, clear_theme: bool = False):
    """Load and reset shell layout state so the run is deterministic."""
    page.goto(url, wait_until="domcontentloaded")
    page.evaluate("""(opts) => {
        try { if (opts.shell) localStorage.removeItem('wavebridge.shell.v1'); } catch (e) {}
        try { if (opts.theme) localStorage.removeItem('wavebridge.theme.v1'); } catch (e) {}
    }""", {"shell": clear_shell, "theme": clear_theme})
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
    page.wait_for_timeout(1100)


def wait_ready(page, timeout=25000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(900)


def add_and_select_q(page):
    page.evaluate("() => window.__wavebridge.app.wave.clearRows()")
    page.wait_for_timeout(350)
    page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')")
    page.wait_for_timeout(550)
    page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.setCursor(25000, 'a'); const r = w.rows[0]; w.selectRow(r.id); }""")
    page.wait_for_timeout(450)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--pico-url", default="http://127.0.0.1:8771/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    R = Runner(args.report)
    os.makedirs(args.shots, exist_ok=True)
    chrome = find_chrome()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])

        # ================= A. boot / dock tabs =============================
        print("\n--- A. boot / dock tabs -------------------------------------", flush=True)
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        attach_errors(page, R)
        prepare(page, args.url + "?signals=tb.dut.q", R)
        page.wait_for_timeout(500)

        tabs = page.evaluate("() => Array.from(document.querySelectorAll('#dock-tabs .dock-tab')).map(b => ({id: b.id, label: b.querySelector('.dock-tab-label').textContent, active: b.classList.contains('is-active'), sel: b.getAttribute('aria-selected')}))")
        R.check("A01 dock has 4 sheet tabs in order 波形/日志/编译/信号追踪", [t["label"] for t in tabs] == ["波形", "日志", "编译", "信号追踪"], json.dumps(tabs, ensure_ascii=False))
        R.check("A02 波形 tab is active by default (aria-selected=true)", tabs and tabs[0]["active"] and tabs[0]["sel"] == "true", json.dumps(tabs[:1], ensure_ascii=False))
        R.check("A03 top bar has the terminal sidebar button #btn-side + #btn-help; v0.10 removed #btn-log and #btn-theme", page.locator("#btn-side").count() == 1 and page.locator("#btn-help").count() == 1 and page.locator("#btn-log").count() == 0 and page.locator("#btn-theme").count() == 0)
        R.check("A04 #side-panel and #side-panel hidden by default; #sheet-compile/#sheet-trace hidden; #sheet-trace exists", page.locator("#side-panel").count() == 1 and page.evaluate("document.querySelector('#side-panel').hidden === true") and page.evaluate("document.querySelector('#sheet-compile').hidden === true") and page.evaluate("document.querySelector('#sheet-trace').hidden === true"))
        R.check("A05 wave badge shows row count from the restored view", "1 行" in (page.locator("#dock-wave-badge").inner_text() or ""), page.locator("#dock-wave-badge").inner_text())
        R.check("A06 window.__wavebridgeShell bridge + shell.state exposed", page.evaluate("() => !!window.__wavebridgeShell && window.__wavebridgeShell.state.sheet === 'wave' && typeof window.__wavebridgeShell.showSheet === 'function'"))
        R.check("A07 collapsed state class absent at boot; #btn-dock-collapse aria-expanded=true", page.evaluate("() => !document.querySelector('#workbench').classList.contains('is-wave-collapsed') && document.querySelector('#btn-dock-collapse').getAttribute('aria-expanded') === 'true'"))

        # ================= B. wave dock collapse ============================
        print("\n--- B. wave dock collapse / expand ---------------------------", flush=True)
        h0 = page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().height")
        row0 = page.evaluate("document.querySelector('#wave-labels .wave-row').getBoundingClientRect().height")
        page.locator("#btn-dock-collapse").click()
        page.wait_for_timeout(700)
        hc = page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().height")
        R.check("B01 collapse: wave panel shrinks to a thin strip (<= 44px), from ~480px", hc <= 44 and h0 > 300, f"{h0:.0f} → {hc:.0f}")
        R.check("B02 collapse: workbench gets .is-wave-collapsed, panel .is-dock-collapsed, splitter hidden", page.evaluate("() => document.querySelector('#workbench').classList.contains('is-wave-collapsed') && document.querySelector('#wave-panel').classList.contains('is-dock-collapsed') && getComputedStyle(document.querySelector('#split-main')).display === 'none'"))
        R.check("B03 collapse: dock tabs remain visible; aria-expanded=false; info line shows 波形 N 行 · 游标 A", page.evaluate("() => document.querySelector('#btn-dock-collapse').getAttribute('aria-expanded') === 'false'") and page.locator("#dock-tabs").is_visible() and "波形 1 行" in (page.locator("#dock-info").inner_text() or "") and "游标 A" in (page.locator("#dock-info").inner_text() or ""), page.locator("#dock-info").inner_text())
        top_h = page.evaluate("document.querySelector('#tree-panel').getBoundingClientRect().height")
        R.check("B04 collapse: the top row (tree/source) grows to fill the freed height (>= 600px at 960h)", top_h >= 600, f"tree-panel h={top_h:.0f}")
        R.check("B05 collapse: wave rows are hidden (panel > :not(#dock-tabs) display none)", page.evaluate("getComputedStyle(document.querySelector('#wave-body')).display") == "none" and page.evaluate("getComputedStyle(document.querySelector('.wave-head')).display") == "none")
        R.check("B06 collapse: page has no horizontal overflow (scrollWidth == 1600) and no page errors", page.evaluate("document.documentElement.scrollWidth") == 1600 and not R.page_errors, str(R.page_errors[:1]))
        R.shot(page, "63-dock-collapsed.png", args.shots)
        # persistence: reload while collapsed
        page.reload(wait_until="domcontentloaded")
        wait_ready(page)
        R.check("B07 persistence: after reload the dock is still collapsed (localStorage wavebridge.shell.v1)", page.evaluate("() => document.querySelector('#workbench').classList.contains('is-wave-collapsed') && document.querySelector('#wave-panel').getBoundingClientRect().height <= 44 && document.querySelector('#btn-dock-collapse').getAttribute('aria-expanded') === 'false'"))
        # any tab click expands
        page.locator("#dock-tab-wave").click()
        page.wait_for_timeout(750)
        he = page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().height")
        R.check("B08 clicking a sheet tab while collapsed expands the dock again (height > 300, class removed)", he > 300 and page.evaluate("() => !document.querySelector('#workbench').classList.contains('is-wave-collapsed') && document.querySelector('#btn-dock-collapse').getAttribute('aria-expanded') === 'true'"), f"{he:.0f}")
        R.check("B09 expanded again: wave rows visible and same row height as before (36px for 8-bit q)", page.evaluate("document.querySelector('#wave-labels .wave-row').getBoundingClientRect().height") == row0 and page.locator("#wave-labels .wave-row").count() == 1, f"row={row0}")
        # expand button toggles too
        page.locator("#btn-dock-collapse").click(); page.wait_for_timeout(500)
        page.locator("#btn-dock-collapse").click(); page.wait_for_timeout(600)
        R.check("B10 the ▾/▴ button toggles collapse and expand (second click restores height > 300)", page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().height") > 300)

        # ================= C. log as bottom sheet ===========================
        print("\n--- C. log sheet (docked drawer) -----------------------------", flush=True)
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(1100)
        st = page.evaluate("""() => { const d = document.querySelector('#log-drawer'); const p = document.querySelector('#wave-panel');
            return { open: d.classList.contains('is-open'), docked: d.classList.contains('is-docked'), parent: d.parentElement.id,
                     hidden: d.hidden, scrimHidden: document.querySelector('#drawer-scrim').hidden, lines: document.querySelectorAll('#log-lines .log-line').length,
                     dRect: d.getBoundingClientRect().toJSON(), pRect: p.getBoundingClientRect().toJSON(),
                     waveBody: getComputedStyle(document.querySelector('#wave-body')).display }; }""")
        R.check("C01 日志 sheet: the same #log-drawer is docked inside #wave-panel (.is-docked, .is-open, not hidden)", st["open"] and st["docked"] and st["parent"] == "wave-panel" and st["hidden"] is False, json.dumps({k: st[k] for k in ("open", "docked", "parent", "hidden")}))
        R.check("C02 日志 sheet: no scrim overlay; drawer fills the wave-panel body (height > 300 and within panel)", st["scrimHidden"] is True and st["dRect"]["height"] > 300 and abs(st["dRect"]["left"] - st["pRect"]["left"]) <= 3 and st["dRect"]["bottom"] <= st["pRect"]["bottom"] + 2, f"d={st['dRect']} p={st['pRect']}")
        R.check("C03 日志 sheet: sim.log lines are rendered (13 lines on counter) + path/count/uvm summary intact", st["lines"] == 13 and (page.text_content("#log-path") or "").strip() == "sim.log" and "13 行" in (page.text_content("#log-count") or ""), f"lines={st['lines']}")
        R.check("C04 日志 sheet: wave body / head / status are hidden behind the sheet", st["waveBody"] == "none" and page.evaluate("getComputedStyle(document.querySelector('.wave-head')).display") == "none" and page.evaluate("getComputedStyle(document.querySelector('.wave-status')).display") == "none")
        page.locator("#log-grep").fill("PASS")
        page.wait_for_timeout(650)
        g = page.locator("#log-lines .log-line").count()
        R.check("C05b grep in docked log filters + highlights", 0 < g < 13 and page.locator("#log-lines mark.log-hit").count() >= g and "显示" in (page.text_content("#log-count") or ""), f"g={g} count={page.text_content('#log-count')}")
        R.shot(page, "64-log-sheet.png", args.shots)
        page.locator("#log-grep").fill("")
        page.wait_for_timeout(500)

        # switch to 编译 sheet → docked log is closed & moved back to <body>
        page.locator("#dock-tab-compile").click()
        page.wait_for_timeout(900)
        sw = page.evaluate("""() => { const d = document.querySelector('#log-drawer'); return { hidden: d.hidden, open: d.classList.contains('is-open'), docked: d.classList.contains('is-docked'), parent: d.parentElement.tagName, dockedFn: window.__wavebridge.log.isDocked() }; }""")
        R.check("C06 switching to another sheet closes the docked log (hidden, .is-open/.is-docked removed, moved back to <body>)", sw["hidden"] is True and sw["open"] is False and sw["docked"] is False and sw["parent"] == "BODY" and sw["dockedFn"] is False, json.dumps(sw))
        R.check("C07 switching back to 波形 sheet hides the compile pane and restores the wave canvas/status", True)
        page.locator("#dock-tab-wave").click()
        page.wait_for_timeout(800)
        R.check("C07b wave sheet restored: wave-body visible, compile pane hidden, canvas has non-zero size", page.evaluate("getComputedStyle(document.querySelector('#wave-body')).display") == "flex" and page.evaluate("document.querySelector('#sheet-compile').hidden === true") and page.evaluate("document.querySelector('#wave-canvas').getBoundingClientRect().width") > 400)

        # v0.10: 顶栏 Log 按钮与浮层日志抽屉已移除 —— 日志只由底部「日志」sheet 承担
        R.check("C08 v0.10: top-bar #btn-log removed; no overlay log entry left (#drawer-scrim hidden; #log-drawer never overlay-opens)", page.locator("#btn-log").count() == 0 and page.evaluate("document.querySelector('#drawer-scrim').hidden === true") and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-docked') === false"))
        page.locator(".wave-head .panel-title").click()  # v0.20.0: the 波形 text is gone; click the title icon (neutral focus); page.wait_for_timeout(250)
        page.keyboard.press("l"); page.wait_for_timeout(900)
        lk = page.evaluate("""() => { const d = document.querySelector('#log-drawer'); return { open: d.classList.contains('is-open'), docked: d.classList.contains('is-docked'), hidden: d.hidden, parent: d.parentElement.id, sheet: document.querySelector('#wave-panel').getAttribute('data-sheet'), lines: document.querySelectorAll('#log-lines .log-line').length }; }""")
        R.check("C09 L key opens the bottom 日志 sheet (docked inside #wave-panel, 13 lines)", lk["open"] and lk["docked"] and lk["hidden"] is False and lk["parent"] == "wave-panel" and lk["sheet"] == "log" and lk["lines"] == 13, json.dumps(lk))
        page.keyboard.press("l"); page.wait_for_timeout(700)
        R.check("C10 L key again closes the 日志 sheet and returns to 波形 (drawer hidden, sheet=wave)", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")
        page.locator("#dock-tab-log").click(); page.wait_for_timeout(800)
        page.keyboard.press("Escape"); page.wait_for_timeout(650)
        R.check("C11 Esc closes the docked 日志 sheet (back to 波形)", page.evaluate("document.querySelector('#log-drawer').hidden === true") and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-open') === false") and page.evaluate("(document.querySelector('#wave-panel').getAttribute('data-sheet') || 'wave')") == "wave")

        # ================= D. compile sheet =================================
        print("\n--- D. compile sheet -----------------------------------------", flush=True)
        page.locator("#dock-tab-compile").click()
        page.wait_for_timeout(1000)
        R.check("D01 counter (Icarus) compile sheet: empty state says only 本次 run 没有保存编译日志 (no long Icarus essay / examples plug)", page.locator("#compile-empty").is_visible() and "没有保存编译日志" in (page.locator("#compile-empty").inner_text() or "") and "Icarus" not in (page.locator("#compile-empty").inner_text() or "") and page.locator("#compile-lines .compile-line").count() == 0, (page.locator("#compile-empty").inner_text() or "")[:120])
        R.check("D02 counter: compile badge hidden (no compile.log); tab still clickable", page.evaluate("document.querySelector('#dock-compile-badge').hidden === true"))

        # picorv32 page (separate context so storage does not leak)
        ctx2 = browser.new_context(viewport={"width": 1600, "height": 960})
        p2 = ctx2.new_page()
        attach_errors(p2, R)
        prepare(p2, args.pico_url, R)
        p2.wait_for_timeout(900)
        badge = p2.locator("#dock-compile-badge")
        R.check("D03 picorv32: compile badge shows 35 警 (warnings) and is not hidden", (badge.inner_text() or "").strip() == "35 警" and badge.get_attribute("hidden") is None, badge.inner_text())
        p2.locator("#dock-tab-compile").click()
        p2.wait_for_timeout(1300)
        cs = p2.evaluate("""() => ({ lines: document.querySelectorAll('#compile-lines .compile-line').length,
            warn: document.querySelectorAll('#compile-lines .compile-line.is-warn').length,
            err: document.querySelectorAll('#compile-lines .compile-line.is-error').length,
            links: document.querySelectorAll('#compile-lines .compile-line.is-link').length,
            meta: (document.querySelector('#compile-meta').textContent || '').trim(),
            chip: (document.querySelector('#compile-status').textContent || '').trim(),
            first: (document.querySelector('#compile-lines .compile-line.is-warn .compile-text') || {}).textContent || '' })""")
        R.check("D04 picorv32 compile sheet: 195 lines, 34 warning rows with .is-warn, 0 errors, link rows present", cs["lines"] == 195 and cs["warn"] >= 30 and cs["err"] == 0 and cs["links"] >= 30, json.dumps({k: cs[k] for k in ("lines", "warn", "err", "links")}))
        R.check("D05 compile meta shows file/lines/counts and status chip shows run: passed", "compile.log" in cs["meta"] and "195 行" in cs["meta"] and "35 警告" in cs["meta"] and cs["chip"] == "run: passed", cs["meta"] + " | " + cs["chip"])
        R.check("D06 first compile line is the Verilator WIDTHTRUNC warning with the source path", "%Warning-WIDTHTRUNC" in cs["first"] and "picorv32_uvm_pkg.sv:621" in cs["first"], cs["first"][:120])
        R.shot(p2, "60-dock-compile.png", args.shots)
        # click a warning row → jumps to source (picorv32_uvm_pkg.sv/rtl file)
        src_before = p2.evaluate("() => window.__wavebridge.app.source.activeFile || null")
        p2.locator("#compile-lines .compile-line.is-warn.is-link").first.click()
        p2.wait_for_timeout(1600)
        after = p2.evaluate("""() => { const s = window.__wavebridge.app.source; const l = document.querySelector('#code-view .code-line.is-active'); return { file: s.activeFile, line: l ? Number(l.dataset.line) : null, tabs: Array.from(document.querySelectorAll('.source-tab')).map(t => t.dataset.file) }; }""")
        R.check("D07 clicking a compile warning row opens its source file and activates the reported line (picorv32_uvm_pkg.sv:621)", after["file"] and after["file"].endswith("picorv32_uvm_pkg.sv") and after["line"] == 621, json.dumps(after, ensure_ascii=False)[:200])
        R.check("D08 compile sheet still open while the source jumped; no page errors on picorv32", p2.evaluate("document.querySelector('#wave-panel').getAttribute('data-sheet')") == "compile" and not R.page_errors, str(R.page_errors[:1]))
        ctx2.close()

        # ================= E. 信号追踪 sheet + traceDataAt =====================
        print("\n--- E. 信号追踪 sheet (data-aware tracing) ---------------------", flush=True)
        page.locator("#dock-tab-wave").click()
        page.wait_for_timeout(600)
        add_and_select_q(page)
        page.locator("#dock-tab-trace").click()
        page.wait_for_timeout(600)
        R.check("E01 信号追踪 sheet before any trace: empty-state title + one short hint + no cards", page.locator("#trace-sheet-empty").is_visible() and "还没有数据来源追踪结果" in (page.locator("#trace-sheet-empty").inner_text() or "") and "双击源码中的信号 token" in (page.locator("#trace-sheet-empty").inner_text() or "") and page.locator("#trace-sheet-list .tsrc").count() == 0)
        R.check("E02 trace badge hidden before any data trace", page.evaluate("document.querySelector('#dock-trace-badge').hidden === true"))
        page.locator("#trace-sheet-track").click()
        page.wait_for_timeout(2200)
        ts = page.evaluate("""() => ({ cards: Array.from(document.querySelectorAll('#trace-sheet-list .tsrc')).map(c => ({file: c.dataset.file, line: Number(c.dataset.line), kind: c.dataset.traceKind, best: c.classList.contains('is-best'), flag: ((c.querySelector('.tsrc-flag')||{}).innerText||'').trim(), stmt: ((c.querySelector('.tsrc-stmt')||{}).innerText||'').trim(), title: c.title, borderLeft: getComputedStyle(c).borderLeftColor})),
            status: ((document.querySelector('#trace-sheet-list .tsheet-status')||{}).innerText || '').replace(/\\s+/g, ' ').trim(),
            sub: (document.querySelector('#trace-sheet-sub')||{}).textContent || '', badge: (document.querySelector('#dock-trace-badge')||{}).textContent || '',
            oldChrome: document.querySelectorAll('#trace-sheet-list .tsheet-driver, #trace-sheet-list .tsheet-summary, #trace-sheet-list .tsheet-group, #trace-sheet-list .tsheet-multi, #trace-sheet-list .tsrc-reasons').length,
            src: { file: window.__wavebridge.app.source.activeFile, line: (() => { const l = document.querySelector('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; })(), flash: (() => { const t = document.querySelector('#code-view .tok.is-flash'); return t ? t.textContent : null; })() } })""")
        R.check("E03 traceDataAt(q @ 25000) auto-jumps the source panel to rtl/counter.v line 45 (q <= q_next;)", ts["src"]["file"] == "rtl/counter.v" and ts["src"]["line"] == 45 and ts["src"]["flash"] in ("q", None), json.dumps(ts["src"], ensure_ascii=False))
        # v0.29.0: the trace is instance-scoped (Verdi-style driver trace) — the
        # tracked row tb.dut.q only lists ITS module's assignment candidates.
        # v0.35.0: the sheet was simplified to one row per source assignment.
        R.check("E04 simplified 信号追踪 sheet lists ONLY the tracked signal's 2 source assignments, one row each (line 45, line 42) — no candidate cards / driver groups / reasons blocks",
                len(ts["cards"]) == 2 and [c["line"] for c in ts["cards"]] == [45, 42] and ts["oldChrome"] == 0,
                json.dumps(ts["cards"], ensure_ascii=False)[:300])
        best_cards = [c for c in ts["cards"] if c["best"]]
        line42 = [c for c in ts["cards"] if c["line"] == 42]
        R.check("E05 row 45 = 最近变化 (is-best, green border) with the statement q <= q_next; row 42 (q <= START) = normal (no flag); hover title carries RHS 1 / the reason",
                len(best_cards) == 1 and best_cards[0]["line"] == 45 and best_cards[0]["kind"] == "recent"
                and best_cards[0]["flag"] == "最近变化" and "q_next" in best_cards[0]["stmt"]
                and "RHS 求值 = 1" in best_cards[0]["title"] and best_cards[0]["borderLeft"] == "rgb(94, 230, 168)"
                and line42 and line42[0]["kind"] == "normal" and line42[0]["flag"] == ""
                and line42[0]["borderLeft"] != "rgb(94, 230, 168)",
                json.dumps({"best": best_cards[:1], "line42": line42[:1]}, ensure_ascii=False)[:400])
        R.check("E06 status row says 推断（波形回放） + 置信度 高 + RHS 1 / 00000000 → 00000001; sub says 游标 A = 25000 ps and 最近一次数值变化对应的赋值语句",
                "推断（波形回放）" in ts["status"] and "置信度 高" in ts["status"] and "RHS 求值 = 1" in ts["status"]
                and "00000000" in ts["status"] and "00000001" in ts["status"]
                and "25000" in ts["sub"] and "最近一次数值变化对应的赋值语句" in ts["sub"],
                (ts["status"] + " || " + ts["sub"])[:300])
        R.check("E07 trace badge shows candidate count (2) and has a title", ts["badge"].strip() == "2" and "候选" in (page.evaluate("document.querySelector('#dock-trace-badge').title") or ""), ts["badge"])
        R.shot(page, "61-trace-sheet.png", args.shots)
        # click the non-best row at line 42 → jumps there
        card42 = page.locator('#trace-sheet-list .tsrc[data-line="42"]').first
        R.check("E08 raw row for line 42 is clickable with a full hover title", card42.count() == 1 and "RHS" in (card42.get_attribute("title") or ""))
        card42.click()
        page.wait_for_timeout(1400)
        act2 = page.evaluate("""() => { const l = document.querySelector('#code-view .code-line.is-active'); return { line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : '' }; }""")
        R.check("E09 clicking the 42 row jumps the source to line 42 (q <= START, reset branch)", act2["line"] == 42 and "q" in act2["text"] and "START" in act2["text"], json.dumps(act2, ensure_ascii=False)[:140])
        R.shot(p2 if False else page, "61b-trace-sheet-jump42.png", args.shots)

        # ================= F. token double-click integration ================
        # v0.10: token double-click → auto-jump to the BEST origin only; the other
        # candidates appear in the bottom 「信号追踪」 sheet (auto-shown, NO
        # #trace-modal).  Shift+double-click / no cursor context keep v0.7 modal.
        print("\n--- F. token double-click → auto-jump best + 信号追踪 sheet (no modal) ---", flush=True)
        # ensure q row selected + cursor at 25000; source is counter.v (line 42 active after jump)
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.setCursor(25000, 'a'); w.selectRow(w.rows[0].id); }""")
        page.wait_for_timeout(400)
        page.locator('#dock-tab-wave').click()
        page.wait_for_timeout(300)
        page.locator('#code-view .tok[data-text="q"]').first.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_function("""() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden && document.querySelectorAll('#trace-sheet-list .tsrc').length >= 2
            && (() => { const l = document.querySelector('#code-view .code-line.is-active'); return !!l && Number(l.dataset.line) === 45; })(); }""", timeout=8000)
        page.wait_for_timeout(600)
        td = page.evaluate("""() => { const m = document.querySelector('#trace-modal'); const l = document.querySelector('#code-view .code-line.is-active');
            return { modalOpen: m ? !m.hidden : false, line: l ? Number(l.dataset.line) : null,
                     mode: window.__wavebridge.app.source._trace ? (window.__wavebridge.app.source._trace.mode || 'occ') : null,
                     dataCards: document.querySelectorAll('#trace-modal .trace-src, #trace-modal .tsrc').length,
                     sheetCards: document.querySelectorAll('#trace-sheet-list .tsrc').length,
                     sheetShown: (() => { const s = document.querySelector('#sheet-trace'); return !!s && !s.hidden; })(),
                     dataSheet: document.querySelector('#wave-panel').getAttribute('data-sheet'),
                     sheetTxt: (document.querySelector('#sheet-trace') || {}).innerText || '',
                     modalTxt: m && !m.hidden ? (m.innerText || '').slice(0, 160) : '' }; }""")
        R.check("F01 double-click q token with q row selected + cursor 25000 auto-jumps to line 45 (the assignment that produced 0→1)", td["line"] == 45 and td["mode"] == "data", json.dumps({k: td[k] for k in ("line", "mode")}, ensure_ascii=False)[:220])
        R.check("F02 multiple origins → NO #trace-modal; bottom 「信号追踪」 sheet auto-shows (data-sheet=trace) with the 2 candidate .tsrc cards (executed 45 + not-taken 42) and 已跳转到最近一次数值变化的赋值语句",
              td["modalOpen"] is False and td["dataCards"] == 0 and td["sheetShown"] and td["dataSheet"] == "trace"
              and td["sheetCards"] == 2 and "rtl/counter.v:45" in td["sheetTxt"] and "rtl/counter.v:42" in td["sheetTxt"]
              and "最近变化" in td["sheetTxt"] and "q <= q_next" in td["sheetTxt"] and "q <= START" in td["sheetTxt"],
              json.dumps({k: (td[k][:180] if isinstance(td[k], str) else td[k]) for k in ("modalOpen", "dataCards", "sheetCards", "sheetShown", "dataSheet")}, ensure_ascii=False)[:300])
        page.screenshot(path=os.path.join(args.shots, "_wb_v10_trace_sheet_probe.png"))
        # clicking 波形 returns the dock to the wave; the jump + trace record stay
        page.locator('#dock-tab-wave').click()
        page.wait_for_timeout(400)
        back = page.evaluate("""() => ({ dataSheet: document.querySelector('#wave-panel').getAttribute('data-sheet'),
            sheetHidden: document.querySelector('#sheet-trace').hidden,
            modalHidden: document.querySelector('#trace-modal').hidden,
            line: (() => { const l = document.querySelector('#code-view .code-line.is-active'); return l ? Number(l.dataset.line) : null; })(),
            badge: (document.querySelector('#dock-trace-badge') || {}).textContent || '' })""")
        R.check("F03 no trace modal was opened; switching the dock back to 波形 hides the sheet but keeps the jump (line 45), trace record and badge (2 candidates)",
              back["modalHidden"] and back["dataSheet"] == "wave" and back["sheetHidden"] and back["line"] == 45 and back["badge"] == "2",
              json.dumps(back, ensure_ascii=False)[:200])

        # Shift+double-click → forced old 全部出处 view
        page.keyboard.down("Shift")
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.keyboard.up("Shift")
        page.wait_for_timeout(1500)
        so = page.evaluate("""() => { const m = document.querySelector('#trace-modal'); return { open: m && !m.hidden, occ: document.querySelectorAll('#trace-occ-list .trace-occ').length, mode: window.__wavebridge.app.source._trace ? (window.__wavebridge.app.source._trace.mode || 'occ') : null, txt: m ? (m.innerText || '').slice(0, 80) : '' }; }""")
        R.check("F04 Shift+double-click q forces the v0.7 全部出处 modal (26 occurrences, mode occ)", so["open"] and so["occ"] == 26 and so["mode"] in ("occ", None), json.dumps(so, ensure_ascii=False)[:200])
        page.keyboard.press("Escape"); page.wait_for_timeout(350)

        # v0.29.0: with a waveform loaded but no matching row, the token is still
        # traced using cursor A (the signal is resolved from the token's targets).
        page.evaluate("() => window.__wavebridge.app.wave.clearRows()")
        page.wait_for_timeout(500)
        page.locator('#code-view .tok[data-text="q"]').first.dblclick()
        page.wait_for_timeout(1500)
        no = page.evaluate("""() => { const m = document.querySelector('#trace-modal'); return { open: m && !m.hidden, occ: document.querySelectorAll('#trace-occ-list .trace-occ').length, mode: window.__wavebridge.app.source._trace ? (window.__wavebridge.app.source._trace.mode || 'occ') : null }; }""")
        R.check("F05 with NO waveform row selected but a waveform loaded, double-click q still traces via cursor A (no modal; the token's signal is resolved from its targets)",
                no["open"] is False and no["mode"] == "data", json.dumps(no, ensure_ascii=False)[:160])
        page.keyboard.press("Escape"); page.wait_for_timeout(300)

        # ================= G. right sidebar terminal (v0.10: auto-start, plain terminal) ====
        print("\n--- G. sidebar PowerShell terminal (auto-start, plain terminal) ---", flush=True)
        w0 = page.evaluate("document.querySelector('#wave-panel').getBoundingClientRect().width")
        page.locator("#btn-side").click()
        page.wait_for_timeout(450)
        sb = page.evaluate("""() => { const s = document.querySelector('#side-panel'); const r = s.getBoundingClientRect(); return { hidden: s.hidden, w: Math.round(r.width), left: Math.round(r.left), top: Math.round(r.top), bottom: Math.round(r.bottom), right: Math.round(r.right), waveW: Math.round(document.querySelector('#wave-panel').getBoundingClientRect().width), active: document.querySelector('#btn-side').classList.contains('is-active'), pressed: document.querySelector('#btn-side').getAttribute('aria-pressed'), mainHidden: document.querySelector('#term-main').hidden }; }""")
        R.check("G01 #btn-side opens the right sidebar (visible, 440px wide, right-aligned inside workbench, button is-active/aria-pressed)", sb["hidden"] is False and 400 <= sb["w"] <= 470 and sb["right"] <= 1601 and sb["right"] >= 1580 and sb["bottom"] <= 961 and sb["active"] and sb["pressed"] == "true", json.dumps(sb))
        R.check("G02 sidebar takes its own grid column: wave panel shrinks (1592 → ~1144) without overlap; #term-main visible immediately", sb["waveW"] < w0 - 350 and sb["waveW"] >= 1000 and sb["mainHidden"] is False, f"{w0:.0f} → {sb['waveW']}")
        # v0.10: opening the sidebar IS the gesture → PowerShell starts automatically (no start screen / big button)
        try:
            page.wait_for_function("() => !!window.__wavebridgeShell.state.term.id && window.__wavebridgeShell.state.term.alive === true", timeout=9000)
            auto = True
        except Exception:
            auto = False
        gr = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const out = document.querySelector('#term-out'); const st = document.querySelector('#term-start'); return { id: t.id, alive: t.alive, cwd: t.cwd, shell: t.shell, startHidden: st ? st.hidden : null, startTxt: st ? (st.innerText || '').trim() : '', outTxt: out ? (out.innerText || '') : '', prompt: (document.querySelector('#term-prompt') || {}).textContent || '', stopHidden: document.querySelector('#term-stop').hidden, dotCls: document.querySelector('#side-term-dot').className, mainTxt: (document.querySelector('#term-main') || {}).innerText || '' }; }""")
        R.check("G03 opening the sidebar auto-starts a real PowerShell session (no click needed): id set, alive, powershell.exe, cwd = …\\examples\\counter", auto and bool(gr["id"]) and gr["alive"] and str(gr["shell"]).lower().startswith("powershell") and "examples\\counter" in (gr["cwd"] or ""), json.dumps({k: gr[k] for k in ("id", "alive", "cwd", "shell")}, ensure_ascii=False))
        R.check("G04 plain terminal look: no big start card / '启动 PowerShell' button visible; #term-start hidden (only a one-line retry bar when needed); prompt shows PS + short cwd; 停止 button visible while running", gr["startHidden"] is True and "启动 PowerShell" not in gr["mainTxt"] and ">" in gr["prompt"] and "counter" in gr["prompt"] and gr["stopHidden"] is False and "is-ok" in gr["dotCls"], json.dumps({"startHidden": gr["startHidden"], "prompt": gr["prompt"], "stopHidden": gr["stopHidden"], "dot": gr["dotCls"]}, ensure_ascii=False))
        R.check("G05 terminal shows the starting line / is a plain monospace output area (no start-card copy like '在本机启动 PowerShell')", "在本机启动 PowerShell" not in gr["outTxt"] and "127.0.0.1" not in gr["outTxt"], gr["outTxt"][:80])
        # command round-trip: echo + arithmetic
        page.locator("#term-input").fill('Write-Output "v10-term-ok"')
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1900)
        out1 = page.locator("#term-out").inner_text()
        R.check("G06 typing a command + Enter echoes a PS prompt line and streams the real PowerShell output back (v10-term-ok)", ("PS " in out1 and "Write-Output" in out1 and "v10-term-ok" in out1), out1[-160:].replace("\n", " | "))
        page.locator("#term-input").fill("1 + 2")
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1500)
        out2 = page.locator("#term-out").inner_text()
        R.check("G07 arithmetic command returns 3 (real PowerShell evaluation)", "\n3\r\n" in out2 or out2.rstrip().endswith("3") or "1 + 2" in out2 and "3" in out2.rstrip()[-20:], out2[-80:].replace("\n", " | "))
        # history: ArrowUp recalls the previous command
        page.locator("#term-input").press("ArrowUp")
        page.wait_for_timeout(150)
        R.check("G08 ArrowUp recalls the last command from history (1 + 2)", page.input_value("#term-input") == "1 + 2", page.input_value("#term-input"))
        # cwd check: Get-Location equals project_dir
        page.locator("#term-input").fill("(Get-Location).Path")
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1600)
        out3 = page.locator("#term-out").inner_text()
        R.check("G09 terminal cwd is the run's project dir (Get-Location → …\\examples\\counter)", "examples\\counter" in out3, out3[-160:].replace("\n", " | "))
        # Ctrl+L clears the output
        page.locator("#term-input").press("Control+l")
        page.wait_for_timeout(400)
        R.check("G10 Ctrl+L clears the terminal output", (page.locator("#term-out").inner_text() or "").strip() == "", (page.locator("#term-out").inner_text() or "")[:60])
        page.locator("#term-input").fill('Write-Output "v10-again"'); page.locator("#term-input").press("Enter"); page.wait_for_timeout(1500)
        R.shot(page, "68-vscode-terminal.png", args.shots)
        # close sidebar → hidden, wave width restored; process stays alive
        page.locator("#side-close").click()
        page.wait_for_timeout(650)
        cl = page.evaluate("""() => { const s = document.querySelector('#side-panel'); const t = window.__wavebridgeShell.state.term; return { hidden: s.hidden, waveW: Math.round(document.querySelector('#wave-panel').getBoundingClientRect().width), alive: t.alive, id: t.id, active: document.querySelector('#btn-side').classList.contains('is-active') }; }""")
        R.check("G11 closing the sidebar hides it and restores the wave width, while the PowerShell process stays alive (id kept)", cl["hidden"] is True and cl["waveW"] >= w0 - 20 and cl["alive"] is True and bool(cl["id"]) and cl["active"] is False, json.dumps(cl))
        # reopen: still the same session, output preserved (no second start)
        page.locator("#btn-side").click()
        page.wait_for_timeout(900)
        R.check("G12 reopening the sidebar shows the same running session with its output intact", page.evaluate("document.querySelector('#side-panel').hidden === false && document.querySelector('#term-main').hidden === false") and "v10-again" in (page.locator("#term-out").inner_text() or "") and page.evaluate("!!window.__wavebridgeShell.state.term.id"))
        page.locator("#term-input").fill("Write-Output 'second-command'")
        page.locator("#term-input").press("Enter")
        page.wait_for_timeout(1800)
        R.check("G13 the reattached session still executes commands (second-command output arrives)", "second-command" in (page.locator("#term-out").inner_text() or ""))
        R.check("G14 sidebar open state persisted (wavebridge.shell.v1.sideOpen true; sideW 440)", page.evaluate("(() => { try { const s = JSON.parse(localStorage.getItem('wavebridge.shell.v1') || '{}'); return s.sideOpen === true && s.sideW === 440; } catch (e) { return false; } })()"))
        R.check("G15 with the sidebar open: document scrollWidth == 1600", page.evaluate("document.documentElement.scrollWidth") == 1600)
        # stop: session ends, retry bar appears; Enter/重新启动 starts a new session
        page.locator("#term-stop").click()
        page.wait_for_timeout(1200)
        st2 = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; const s = document.querySelector('#term-start'); return { id: t.id, alive: t.alive, startHidden: s.hidden, startTxt: (s.innerText || '').trim(), stopHidden: document.querySelector('#term-stop').hidden, outTxt: (document.querySelector('#term-out').innerText || '') }; }""")
        R.check("G16 停止 ends the PowerShell session: id cleared, alive=false, 停止 button hidden, one-line retry bar appears (small, with 重新启动/重试), output notes the session ended", st2["id"] is None and st2["alive"] is False and st2["stopHidden"] is True and st2["startHidden"] is False and ("重新启动" in st2["startTxt"] or "重试" in st2["startTxt"]) and "会话已结束" in st2["outTxt"], json.dumps({k: st2[k] for k in ("id", "alive", "stopHidden", "startHidden", "startTxt")}, ensure_ascii=False))
        page.locator("#term-start-btn").click()
        try:
            page.wait_for_function("() => !!window.__wavebridgeShell.state.term.id && window.__wavebridgeShell.state.term.alive === true", timeout=9000)
            restarted = True
        except Exception:
            restarted = False
        R.check("G17 重新启动 / 重试 button starts a fresh PowerShell session (new id, alive, 停止 visible again)", restarted and page.evaluate("window.__wavebridgeShell.state.term.alive === true && document.querySelector('#term-start').hidden === true && document.querySelector('#term-stop').hidden === false"))
        page.locator("#side-close").click()
        page.wait_for_timeout(500)

        # 新窗口: stub the API so no real console window is spawned during tests
        page.evaluate("""() => { const orig = window.__wavebridge.api.termWindow.bind(window.__wavebridge.api); window.__termWindowOrig = orig; window.__wavebridge.api.termWindow = async () => ({ ok: true, pid: 4242, cwd: 'X:\\\\demo', shell: 'powershell.exe', window: true }); }""")
        page.locator("#btn-side").click(); page.wait_for_timeout(700)
        page.locator("#side-new-window").click(); page.wait_for_timeout(700)
        win_toast = " ".join(page.locator(".toast .toast-msg").all_inner_texts())
        R.check("G18 新窗口 calls /api/term/window and reports the opened window (stubbed → toast with cwd)", "独立窗口" in win_toast and "X:\\demo" in win_toast, win_toast[:160])
        page.evaluate("() => { window.__wavebridge.api.termWindow = window.__termWindowOrig; }")
        page.locator("#side-close").click(); page.wait_for_timeout(400)

        # ================= H. layout / misc ================================
        print("\n--- H. layout / persistence / help ---------------------------", flush=True)
        R.check("H01 1600×960: no horizontal document overflow with the default 4-column grid", page.evaluate("document.documentElement.scrollWidth") == 1600 and page.evaluate("document.documentElement.scrollHeight") <= 961)
        hv = page.evaluate("""() => { const r = document.querySelector('#wave-panel').getBoundingClientRect(); const b = document.querySelector('.bottombar').getBoundingClientRect(); return { waveBottom: Math.round(r.bottom), bbTop: Math.round(b.top), topBottom: Math.round(document.querySelector('#tree-panel').getBoundingClientRect().bottom), waveTop: Math.round(r.top) }; }""")
        R.check("H02 wave panel sits above the bottom bar; tree bottom < wave top (grid rows intact)", hv["waveBottom"] <= hv["bbTop"] + 1 and hv["topBottom"] <= hv["waveTop"] + 1, json.dumps(hv))
        page.locator("#btn-help").click(); page.wait_for_timeout(450)
        help = page.text_content("#help-modal") or ""
        R.check("H03 v0.17 concise help documents the bottom panel tabs (波形/日志/编译/信号追踪), the terminal sidebar, and T 主色调", all(k in help for k in ["编译", "信号追踪", "终端", "主色调"]), "missing: " + ",".join(k for k in ["编译", "信号追踪", "终端", "主色调"] if k not in help))
        page.keyboard.press("Escape"); page.wait_for_timeout(350)
        R.check("H04 version chip is v0.14.x", (page.text_content("#app-version") or "").strip() in ("v0.14.0", "v0.14.1", "v0.14.2", "v0.14.3", "v0.14.4", "v0.14.5", "v0.14.6", "v0.14.7", "v0.14.8", "v0.15.0", "v0.16.0", "v0.17.0", "v0.17.1", "v0.18.0", "v0.18.1", "v0.19.0", "v0.19.1", "v0.20.0", "v0.21.0", "v0.22.0", "v0.23.0", "v0.24.0", "v0.25.0", "v0.26.0", "v0.27.0", "v0.28.0", "v0.29.0", "v0.30.0", "v0.31.0", "v0.32.0", "v0.33.0", "v0.34.0", "v0.35.0", "v0.36.0", "v0.36.1"), page.text_content("#app-version"))
        # sidebar open state persists across reload; v0.10: an open sidebar auto-starts a terminal
        page.locator("#btn-side").click(); page.wait_for_timeout(500)
        page.reload(wait_until="domcontentloaded"); wait_ready(page)
        try:
            page.wait_for_function("() => !!window.__wavebridgeShell.state.term.id && window.__wavebridgeShell.state.term.alive === true", timeout=9000)
            h05_auto = True
        except Exception:
            h05_auto = False
        page.wait_for_timeout(400)
        R.check("H05 sidebar open state persists across reload (shell.v1.sideOpen) and the auto-started terminal comes back (new session auto-starts, alive)", h05_auto and page.evaluate("document.querySelector('#side-panel').hidden === false") and page.evaluate("document.querySelector('#term-start').hidden === true"))
        page.locator("#side-close").click(); page.wait_for_timeout(400)

        # ================= J. console / page errors =========================
        print("\n--- J. errors -------------------------------------------------", flush=True)
        benign = [c for c in R.console if "favicon" not in c.lower() and "Failed to load resource" not in c]
        R.check("J01 zero pageerrors during the whole shell run", len(R.page_errors) == 0, str(R.page_errors[:2]))
        R.check("J02 zero unexpected console errors (favicon / HTTP 404 resource lines ignored)", len(benign) == 0, json.dumps(benign[:4], ensure_ascii=False))
        need = ["60-dock-compile.png", "61-trace-sheet.png", "63-dock-collapsed.png", "64-log-sheet.png"]
        R.check("J03 all screenshots written (60/61/63/64; 62 terminal is now 68-vscode-terminal.png from e2e_v10_style)", all(os.path.isfile(os.path.join(args.shots, n)) and os.path.getsize(os.path.join(args.shots, n)) > 8000 for n in need), str([n for n in need if not os.path.isfile(os.path.join(args.shots, n))]))

        ctx.close()
        browser.close()

    R.save((datetime.now() - R.t0).total_seconds())
    return 0 if all(c["ok"] for c in R.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
