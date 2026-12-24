# -*- coding: utf-8 -*-
"""v0.11 shell E2E (lead): dialog dragging, full log (no tail cap), removed
top-bar logic button, compact bottom bar / help button, no-wave empty state.

Groups:
  A  #btn-logic removed (right-click only); bottom bar is one help button; help opens
  B  draggable dialogs: help / logic / search / theme / trace (by header, clamped,
     remembered on reopen, double-click resets); buttons inside header do not drag
  C  full log: a run with a 1200-line sim.log renders ALL lines in the 日志 sheet
     (the OLD tail=800 truncation is gone; /api/log?all=1 == total_lines)
  D  no-wave run: the empty-state message is visible despite the hint cleanup
  E  console / page errors zero

Usage: python tests/e2e_v11_shell.py [--url http://127.0.0.1:8765/] [--report FILE] [--shots DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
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
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v11_shell_report.json")
DEFAULT_SHOTS = os.path.join(ROOT, "docs", "screenshots")


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.isfile(c):
            return c
    raise SystemExit("no Chrome/Edge found")


class R:
    def __init__(self, report):
        self.report = report
        self.checks = []
        self.page_errors = []
        self.console = []
        self.t0 = datetime.now()

    def check(self, name, cond, detail=""):
        ok = bool(cond)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:500]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:280]) if (detail and not ok) else ""), flush=True)
        return ok

    def save(self):
        passed = sum(1 for c in self.checks if c["ok"])
        data = {"generated_at": self.t0.strftime("%Y-%m-%d %H:%M:%S"),
                "elapsed_s": round((datetime.now() - self.t0).total_seconds(), 1),
                "total": len(self.checks), "passed": passed, "failed": len(self.checks) - passed,
                "checks": self.checks, "page_errors": self.page_errors, "console_errors": self.console}
        with open(self.report, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"\n==== {passed}/{len(self.checks)} checks passed ====  report: {self.report}", flush=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_viewer(run_dir: str, port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(ROOT, "src")
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(port), "--no-browser"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, cwd=ROOT)
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1).read()
            return proc
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("viewer did not start")


def make_run_copy(tmp: str, name: str, log_lines: int | None = None, no_wave: bool = False) -> str:
    src = os.path.join(ROOT, "examples", "counter", "runs", "demo")
    dst = os.path.join(tmp, name)
    shutil.copytree(src, dst)
    rj = os.path.join(dst, "run.json")
    with open(rj, encoding="utf-8") as fh:
        run = json.load(fh)
    run["run_dir"] = dst
    run["project_dir"] = os.path.join(ROOT, "examples", "counter")
    if log_lines is not None:
        base = os.path.join(dst, "sim.log")
        with open(base, "a", encoding="utf-8") as fh:
            for i in range(1, int(log_lines) + 1):
                fh.write(f"APPENDED log line {i:05d}: info message payload for the full-log test\n")
        run["log_file"] = "sim.log"
    if no_wave:
        run["waveform"] = None
        run["wave_file"] = None
        run["status"] = "passed"
    with open(rj, "w", encoding="utf-8") as fh:
        json.dump(run, fh, ensure_ascii=False, indent=1)
    return dst


def load(page, url, R):
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=25000)
    page.wait_for_timeout(1000)


def modal_rect(page, modal_id):
    return page.evaluate("""(id) => { const m = document.getElementById(id); if (!m) return null; const c = m.querySelector('.modal-card') || m; const r = c.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom }; }""", modal_id)


def drag_header(page, modal_id, dx, dy):
    """Drag the dialog's header (on a spot that is not a button) by (dx, dy)."""
    head = page.locator(f"#{modal_id} .modal-head")
    hb = head.bounding_box()
    # pick a point on the left part of the header away from the title text: 12px in from left+title end is risky;
    # use a point 55% across (usually empty header space).
    sx = hb["x"] + hb["width"] * 0.55
    sy = hb["y"] + hb["height"] / 2
    page.mouse.move(sx, sy)
    page.mouse.down()
    page.mouse.move(sx + dx, sy + dy, steps=10)
    page.mouse.up()
    page.wait_for_timeout(300)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    RR = R(args.report)
    chrome = find_chrome()
    tmp = tempfile.mkdtemp(prefix="wb_v11_shell_")
    procs = []

    def attach(page):
        page.on("pageerror", lambda e: RR.page_errors.append(str(e)))
        page.on("console", lambda m: RR.console.append(m.text[:240]) if m.type == "error" else None)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chrome, headless=not args.headed,
                                         args=["--disable-gpu", "--force-device-scale-factor=1"])
            ctx = browser.new_context(viewport={"width": 1600, "height": 960})
            page = ctx.new_page()
            attach(page)

            # ================= A. removed top-bar logic button / compact bottom bar ==========
            print("\n--- A. top-bar logic button removed / compact bottom bar / help ---", flush=True)
            load(page, args.url, RR)
            RR.check("A01 #btn-logic is gone from the top bar / wave head; #btn-log / #btn-theme gone too; #btn-side + #btn-help remain",
                     page.locator("#btn-logic").count() == 0 and page.locator(".wave-head #btn-logic").count() == 0 and page.locator("#btn-log").count() == 0 and page.locator("#btn-theme").count() == 0
                     and page.locator("#btn-side").count() == 1 and page.locator("#btn-help").count() == 1)
            bb = page.evaluate("""() => { const b = document.querySelector('.bottombar'); const l = b.querySelector('.bb-left'); const items = b.querySelectorAll('.bb-item').length;
                const help = document.getElementById('bb-help'); return { items, leftKids: l ? Array.from(l.children).map(n => n.id || n.tagName) : [], help: help ? help.textContent.trim() : null,
                kbdInLeft: l ? l.querySelectorAll('kbd').length : -1, txt: (l ? l.innerText : '').trim() }; }""")
            RR.check("A02 bottom bar is no longer a wall of shortcut hints: .bb-left holds only the help button #bb-help; no .bb-item / kbd list remains in it",
                     bb["items"] == 0 and bb["kbdInLeft"] == 0 and bb["leftKids"] == ["bb-help"] and "快捷键与帮助" in (bb["help"] or ""), json.dumps(bb, ensure_ascii=False))
            page.locator("#bb-help").click()
            page.wait_for_timeout(600)
            RR.check("A03 clicking the bottom-bar help button opens the full help dialog (#help-modal visible)",
                     page.locator("#help-modal").is_visible() and "快捷键与操作指南" in (page.text_content("#help-title") or ""))
            RR.check("A04 v0.17 concise help still covers the key operations (逻辑运算 / 搜索数值 / 信号追踪 / 终端 / 编辑 / 主色调)",
                     all(k in (page.text_content("#help-modal") or "") for k in ["逻辑运算", "搜索数值", "信号追踪", "终端", "编辑", "主色调"]))
            page.keyboard.press("Escape"); page.wait_for_timeout(400)

            # ================= B. draggable dialogs ==========================================
            print("\n--- B. draggable dialogs ---", flush=True)
            RR.check("B01 modaldrag.js loaded (window.__wavebridgeModalDrag + drag cursor style on .modal-head)",
                     page.evaluate("() => !!window.__wavebridgeModalDrag") and page.evaluate("getComputedStyle(document.querySelector('#help-modal .modal-head')).cursor") == "move")
            # --- help dialog ---
            page.locator("#btn-help").click(); page.wait_for_timeout(500)
            r0 = modal_rect(page, "help-modal")
            drag_header(page, "help-modal", -120, 40)
            r1 = modal_rect(page, "help-modal")
            RR.check("B02 help dialog can be dragged by its header (moved by about -120,+40; position: fixed)",
                     abs((r1["x"] - r0["x"]) + 120) <= 6 and abs((r1["y"] - r0["y"]) - 40) <= 6 and page.evaluate("getComputedStyle(document.querySelector('#help-modal .modal-card')).position") == "fixed",
                     f"({r0['x']:.0f},{r0['y']:.0f}) -> ({r1['x']:.0f},{r1['y']:.0f})")
            # buttons in the header must not start a drag: click the × (close) after moving back? use fresh dialog for close button test
            page.keyboard.press("Escape"); page.wait_for_timeout(350)
            page.locator("#btn-help").click(); page.wait_for_timeout(500)
            r2 = modal_rect(page, "help-modal")
            RR.check("B03 the dragged position is remembered when the dialog is reopened", abs(r2["x"] - r1["x"]) <= 2 and abs(r2["y"] - r1["y"]) <= 2, f"({r2['x']:.0f},{r2['y']:.0f}) vs ({r1['x']:.0f},{r1['y']:.0f})")
            page.locator('#help-modal .modal-head').dblclick(position={"x": 30, "y": 12})
            page.wait_for_timeout(400)
            r3 = modal_rect(page, "help-modal")
            RR.check("B04 double-click on the header resets the dialog to its default centred position", abs(r3["x"] - r0["x"]) <= 2 and abs(r3["y"] - r0["y"]) <= 2, f"({r3['x']:.0f},{r3['y']:.0f}) vs ({r0['x']:.0f},{r0['y']:.0f})")
            # dragging far off-screen clamps the dialog (header stays reachable)
            hb = page.locator("#help-modal .modal-head").bounding_box()
            page.mouse.move(hb["x"] + hb["width"] * 0.55, hb["y"] + hb["height"] / 2); page.mouse.down()
            page.mouse.move(2600, 1800, steps=6); page.mouse.up(); page.wait_for_timeout(300)
            r4 = modal_rect(page, "help-modal")
            RR.check("B05 dragging beyond the viewport is clamped: the dialog stays inside 1600×960 (right/bottom edges visible, header still on screen)",
                     r4["x"] < 1600 and r4["y"] < 960 and r4["x"] + r4["w"] <= 1601 and r4["y"] + r4["h"] <= 961 and r4["x"] >= 0 and r4["y"] >= 0, json.dumps({k: round(v) for k, v in r4.items()}))
            page.locator('#help-modal .modal-head').dblclick(position={"x": 30, "y": 12}); page.wait_for_timeout(300)
            page.locator("#help-close").click(); page.wait_for_timeout(400)
            RR.check("B06 clicking the × button in a dragged header still closes the dialog (header buttons never start a drag)", page.evaluate("document.getElementById('help-modal').hidden === true"))

            # --- logic dialog (via row right-click 逻辑运算) ---
            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.dut.q')"); page.wait_for_timeout(500)
            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.en')"); page.wait_for_timeout(500)
            page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click(button="right"); page.wait_for_timeout(400)
            item = page.locator('.context-menu .ctx-item[data-cmd="row-logic"]')
            RR.check("B07 row right-click menu has 逻辑运算 (row-logic) — the only logic entry now", item.count() == 1 and item.inner_text().strip().startswith("逻辑运算"), item.inner_text() if item.count() else "")
            item.click(); page.wait_for_timeout(600)
            l0 = modal_rect(page, "logic-modal")
            drag_header(page, "logic-modal", 90, -60)
            l1 = modal_rect(page, "logic-modal")
            RR.check("B08 logic dialog can be dragged by its header (moved about +90,-60) so it no longer covers the signals",
                     abs((l1["x"] - l0["x"]) - 90) <= 6 and abs((l1["y"] - l0["y"]) + 60) <= 6, f"({l0['x']:.0f},{l0['y']:.0f}) -> ({l1['x']:.0f},{l1['y']:.0f})")
            # type into the expression field after dragging: the dragged dialog stays and is usable
            page.fill("#logic-expr", "q & 8'h0F"); page.wait_for_timeout(600)
            RR.check("B09 after dragging, the logic dialog is still fully usable (expression input + preview validate: 8 bit)",
                     page.locator("#logic-modal").is_visible() and "8 bit" in (page.locator("#logic-preview").inner_text() or "") and page.locator("#logic-apply").is_enabled(), page.locator("#logic-preview").inner_text()[:80])
            page.locator("#logic-close").click(); page.wait_for_timeout(400)
            page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click(button="right"); page.wait_for_timeout(350)
            page.locator('.context-menu .ctx-item[data-cmd="row-logic"]').click(); page.wait_for_timeout(500)
            l2 = modal_rect(page, "logic-modal")
            RR.check("B10 logic dialog remembers its dragged position across reopen", abs(l2["x"] - l1["x"]) <= 2 and abs(l2["y"] - l1["y"]) <= 2, f"({l2['x']:.0f},{l2['y']:.0f}) vs ({l1['x']:.0f},{l1['y']:.0f})")
            page.keyboard.press("Escape"); page.wait_for_timeout(350)

            # --- search dialog ---
            page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click(button="right"); page.wait_for_timeout(350)
            page.locator('.context-menu .ctx-item[data-cmd="row-search"]').click(); page.wait_for_timeout(650)
            s0 = modal_rect(page, "search-modal")
            drag_header(page, "search-modal", -140, 30)
            s1 = modal_rect(page, "search-modal")
            RR.check("B11 value-search dialog can be dragged by its header", abs((s1["x"] - s0["x"]) + 140) <= 6 and abs((s1["y"] - s0["y"]) - 30) <= 6, f"({s0['x']:.0f},{s0['y']:.0f}) -> ({s1['x']:.0f},{s1['y']:.0f})")
            page.keyboard.press("Escape"); page.wait_for_timeout(350)

            # --- theme dialog ---
            page.evaluate("() => window.__wavebridgeTheme.set('violet')"); page.wait_for_timeout(300)
            page.evaluate("() => window.__wavebridgeTheme.open()"); page.wait_for_timeout(500)
            t0 = modal_rect(page, "theme-modal")
            drag_header(page, "theme-modal", 60, 50)
            t1 = modal_rect(page, "theme-modal")
            RR.check("B12 theme dialog can be dragged by its header", abs((t1["x"] - t0["x"]) - 60) <= 6 and abs((t1["y"] - t0["y"]) - 50) <= 6, f"({t0['x']:.0f},{t0['y']:.0f}) -> ({t1['x']:.0f},{t1['y']:.0f})")
            page.keyboard.press("Escape"); page.wait_for_timeout(350)
            page.evaluate("() => window.__wavebridgeTheme.reset()"); page.wait_for_timeout(300)

            # --- trace modal (Shift+dblclick = 全部出处) ---
            page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')"); page.wait_for_timeout(1200)
            page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.setCursor(25000, 'a'); w.selectRow(w.rows[0].id); }"""); page.wait_for_timeout(400)
            page.keyboard.down("Shift")
            page.locator('#code-view .tok[data-text="q"]').first.dblclick()
            page.keyboard.up("Shift")
            page.wait_for_timeout(1500)
            tr0 = modal_rect(page, "trace-modal")
            drag_header(page, "trace-modal", 80, -40)
            tr1 = modal_rect(page, "trace-modal")
            RR.check("B13 trace (全部出处) dialog can be dragged by its header", page.locator("#trace-modal").is_visible() and abs((tr1["x"] - tr0["x"]) - 80) <= 8 and abs((tr1["y"] - tr0["y"]) + 40) <= 8, f"({tr0['x']:.0f},{tr0['y']:.0f}) -> ({tr1['x']:.0f},{tr1['y']:.0f})")
            page.keyboard.press("Escape"); page.wait_for_timeout(350)
            # screenshot: logic dialog dragged off-centre so the signals behind stay visible
            page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click(button="right"); page.wait_for_timeout(350)
            page.locator('.context-menu .ctx-item[data-cmd="row-logic"]').click(); page.wait_for_timeout(700)
            page.screenshot(path=os.path.join(args.shots, "77-v11-logic-dragged.png"))
            page.keyboard.press("Escape"); page.wait_for_timeout(300)

            # ================= C. full log (no 800-line tail cap) ============================
            print("\n--- C. full log (1200 extra lines) ---", flush=True)
            run_full = make_run_copy(tmp, "full_log", log_lines=1200)
            port = free_port()
            procs.append(start_viewer(run_full, port))
            ctx2 = browser.new_context(viewport={"width": 1600, "height": 960})
            p2 = ctx2.new_page(); attach(p2)
            load(p2, f"http://127.0.0.1:{port}/", RR)
            api_all = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/log?all=1", timeout=10).read())
            api_tail = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/log?tail=800", timeout=10).read())
            RR.check("C01 API: /api/log?all=1 returns every line (1213 = 13 original + 1200 appended) while tail=800 is capped at 800",
                     api_all["total_lines"] == 1213 and len(api_all["lines"]) == 1213 and len(api_tail["lines"]) == 800, f"all={len(api_all['lines'])} tail800={len(api_tail['lines'])}")
            p2.locator("#dock-tab-log").click(); p2.wait_for_timeout(1600)
            lg = p2.evaluate("""() => ({ lines: document.querySelectorAll('#log-lines .log-line').length, count: (document.getElementById('log-count').textContent || '').trim(),
                last: (() => { const a = document.querySelectorAll('#log-lines .log-line .log-text'); return a.length ? a[a.length - 1].textContent : ''; })(),
                first: (() => { const a = document.querySelectorAll('#log-lines .log-line .log-text'); return a.length ? a[0].textContent : ''; })() })""")
            RR.check("C02 日志 sheet renders ALL 1213 lines (the old 800-line tail / 50000 cap is gone); count shows '1213 行'",
                     lg["lines"] == 1213 and lg["count"] == "1213 行", f"lines={lg['lines']} count={lg['count']}")
            RR.check("C03 the log is complete: first line is the original compile command and the last line is APPENDED log line 01200",
                     "WaveBridge compile" in lg["first"] and "APPENDED log line 01200" in lg["last"], (lg["first"][:40], lg["last"][:50]))
            # grep still works on the whole log (not just the tail)
            p2.locator("#log-grep").fill("APPENDED log line 00042"); p2.wait_for_timeout(700)
            g42 = p2.locator("#log-lines .log-line").count()
            RR.check("C04 searching the log finds a line near the very beginning (line 42 is beyond the old 800-line tail): grep APPENDED 00042 → 1 row",
                     g42 == 1 and "APPENDED log line 00042" in (p2.locator("#log-lines").inner_text() or ""), f"rows={g42}")
            p2.locator("#log-grep").fill(""); p2.wait_for_timeout(500)
            p2.screenshot(path=os.path.join(args.shots, "78-v11-full-log.png"))
            ctx2.close()

            # ================= D. no-wave run: empty state message is visible ================
            print("\n--- D. no-wave run empty state ---", flush=True)
            run_nw = make_run_copy(tmp, "no_wave", no_wave=True)
            port2 = free_port()
            procs.append(start_viewer(run_nw, port2))
            ctx3 = browser.new_context(viewport={"width": 1600, "height": 960})
            p3 = ctx3.new_page(); attach(p3)
            load(p3, f"http://127.0.0.1:{port2}/", RR)
            nw = p3.evaluate("""() => { const e = document.getElementById('wave-empty'); const sub = e ? e.querySelector('.empty-sub') : null; const cs = sub ? getComputedStyle(sub) : null;
                return { cls: e ? e.className : null, subDisplay: cs ? cs.display : null, subText: sub ? (sub.innerText || sub.textContent || '') : '', title: (e ? (e.querySelector('.empty-title') || {}).textContent : '') || '',
                         hintDisplay: (() => { const h = e ? e.querySelector('.empty-drop-hint') : null; return h ? getComputedStyle(h).display : null; })() }; }""")
            RR.check("D01 no-wave run: #wave-empty.no-wave is set and the explanatory .empty-sub message is visible again (not hidden by the hint cleanup)",
                     "no-wave" in (nw["cls"] or "") and nw["subDisplay"] == "block" and len(nw["subText"].strip()) > 8, json.dumps(nw, ensure_ascii=False)[:240])
            RR.check("D02 no-wave run: title says 本次运行没有可用的波形; the drag hint / 如何添加信号 button are hidden; normal hint texts stay hidden",
                     "没有可用的波形" in (nw["title"] or "") and nw["hintDisplay"] == "none" and p3.evaluate("getComputedStyle(document.getElementById('empty-help')).display") == "none", (nw["title"], nw["hintDisplay"]))
            ctx3.close()

            # ================= E. errors ======================================================
            print("\n--- E. errors ---", flush=True)
            benign = [c for c in RR.console if "favicon" not in c.lower() and "Failed to load resource" not in c]
            RR.check("E01 zero pageerrors", len(RR.page_errors) == 0, str(RR.page_errors[:2]))
            RR.check("E02 zero unexpected console errors (favicon/404 resource lines ignored)", len(benign) == 0, json.dumps(benign[:4], ensure_ascii=False))
            RR.check("E03 screenshots 77/78 written", all(os.path.isfile(os.path.join(args.shots, n)) and os.path.getsize(os.path.join(args.shots, n)) > 8000 for n in ["77-v11-logic-dragged.png", "78-v11-full-log.png"]))
            ctx.close()
            browser.close()
    finally:
        for pr in procs:
            try:
                pr.terminate()
            except Exception:
                pass
        time.sleep(0.6)
        for pr in procs:
            try:
                if pr.poll() is None:
                    pr.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)
        RR.save()
    return 0 if all(c["ok"] for c in RR.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
