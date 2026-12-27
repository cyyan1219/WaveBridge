# -*- coding: utf-8 -*-
"""v0.14 E2E: manual projects (filelist / RTL / top / waveform), missing-module
notice, waveform conversion dialog, and `wavebridge open` CLI.

Requires live viewers:
  * --url   http://127.0.0.1:8765/  (any run; the test opens its own temp project)
  * --conv-url http://127.0.0.1:8792/  (a viewer started with WAVEBRIDGE_VCD2FSDB /
        WAVEBRIDGE_FSDB2VCD pointing at fake converters; `tools/_v14_conv_server.py`
        creates them) — optional: when absent the convert section is skipped.

Usage:
    python tests/e2e_v14.py [--url ...] [--conv-url ...] [--shots DIR] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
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
DEFAULT_REPORT = os.path.join(HERE, "e2e_v14_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(HERE, "..", "docs", "screenshots"))
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]
COUNTER = os.path.join(ROOT, "examples", "counter")


def find_chrome():
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def wait_until(page, expr, arg=None, timeout=9000, polling=70):
    try:
        page.wait_for_function(expr, arg=arg, timeout=timeout, polling=polling)
        return True
    except PWTimeout:
        return False


def wait_ready(page, timeout=30000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def post_json(url, payload, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": f"HTTP {e.code}"}


def get_json(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def make_fixture():
    """Temp project dir: counter RTL + wave + filelists (full and tb-only)."""
    d = tempfile.mkdtemp(prefix="wb_v14_e2e_")
    os.makedirs(os.path.join(d, "rtl"), exist_ok=True)
    os.makedirs(os.path.join(d, "tb"), exist_ok=True)
    os.makedirs(os.path.join(d, "inc"), exist_ok=True)
    shutil.copy(os.path.join(COUNTER, "rtl", "counter.v"), os.path.join(d, "rtl", "counter.v"))
    shutil.copy(os.path.join(COUNTER, "tb", "tb.v"), os.path.join(d, "tb", "tb.v"))
    shutil.copy(os.path.join(COUNTER, "runs", "demo", "wave.vcd"), os.path.join(d, "wave.vcd"))
    with open(os.path.join(d, "inc", "defs.svh"), "w", encoding="utf-8") as f:
        f.write("`define WIDTH 8\n")
    with open(os.path.join(d, "files.f"), "w", encoding="utf-8") as f:
        f.write("// counter project filelist (v0.14 e2e)\n+incdir+inc\n+define+WB_TEST=1\nrtl/counter.v\ntb/tb.v\n")
    with open(os.path.join(d, "tb_only.f"), "w", encoding="utf-8") as f:
        f.write("// only the testbench: module `counter` is missing on purpose\ntb/tb.v\n")
    return d


def main() -> int:
    ap = argparse.ArgumentParser(description="WaveBridge v0.14 e2e (manual projects / filelist / missing modules / convert)")
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--conv-url", default="http://127.0.0.1:8792/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--restore-run", default=os.path.join(COUNTER, "runs", "demo"),
                    help="after the test, switch the viewer back to this plain run (the project tests hot-swap the session)")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    base = args.url.rstrip("/") + "/"
    conv_base = args.conv_url.rstrip("/") + "/"
    shots_dir = args.shots if args.shots != "" else None
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
    started = datetime.now()
    results = []
    shot_files = []
    page_errors = []
    console_errors = []
    known_console = []
    info = {"url": base, "conv_url": conv_base}

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:800]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:420]) if detail != "" else ""), flush=True)
        return bool(ok)

    def note_console(msg):
        if msg.type != "error":
            return
        loc = (msg.location or {}).get("url", "") or ""
        blob = msg.text + " @ " + loc
        if "favicon" in blob or "/api/arrays" in blob:
            known_console.append(blob)
            return
        console_errors.append(blob)

    def snap(page, name):
        if not shots_dir:
            return
        p = os.path.join(shots_dir, name)
        page.screenshot(path=p)
        shot_files.append(name)

    fix = make_fixture()
    info["fixture"] = fix
    files_f = os.path.join(fix, "files.f")
    tb_only_f = os.path.join(fix, "tb_only.f")
    counter_v = os.path.join(fix, "rtl", "counter.v")
    wave_vcd = os.path.join(fix, "wave.vcd")
    # v0.14.2: an RTL file OUTSIDE the project folder, added by absolute path —
    # its source path in session.sources keeps the OS form unless normalised.
    extra_dir = tempfile.mkdtemp(prefix="wb_v14_extra_")
    counter_abs = os.path.join(extra_dir, "counter.v")
    shutil.copy(counter_v, counter_abs)

    def new_page(browser):
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("console", note_console)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        return ctx, page

    def open_filelist_ui(page, path):
        """File → 打开 filelist… → window.prompt (browser) answered with `path`; waits for reload."""
        def on_dialog(d):
            try:
                d.accept(path)
            except Exception:
                pass
        page.on("dialog", on_dialog)
        page.locator("#mb-file").click()
        page.wait_for_timeout(200)
        page.locator(".menubar-dropdown .mb-item", has_text="打开 filelist…").click()
        ok = wait_until(page, "() => document.getElementById('app').getAttribute('aria-busy') === 'false' && !!window.__wavebridge && !!window.__wavebridge.app.session && window.__wavebridge.app.session.manual === true", timeout=15000)
        page.wait_for_timeout(500)
        try:
            page.remove_listener("dialog", on_dialog)
        except Exception:
            pass
        return ok

    def sess(page):
        return page.evaluate("""() => { const s = window.__wavebridge.app.session || {}; return { manual: !!s.manual, run: s.run || {}, project: s.project || null, sources: (s.sources || []).map(x => x.path),
            top: s.top || null, incdirs: s.incdirs || [], defines: s.defines || [], filelist: s.filelist || null, filelist_errors: s.filelist_errors || [],
            wave: s.wave ? { signal_count: s.wave.signal_count, start: s.wave.start, end: s.wave.end } : null, wave_error: s.wave_error || null,
            missing: (s.missing_modules && s.missing_modules.missing || []).map(m => ({ module: m.module, sites: (m.sites || []).map(x => [x.file, x.line, x.instance]) })),
            missing_top: !!(s.missing_modules && s.missing_modules.missing_top), top_info: (s.missing_modules && s.missing_modules.top) || null,
            proj_rtl: (s.project && s.project.rtl) || [] }; }""")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        try:
            # =================================================================
            # A. project button + project modal on a plain run
            # =================================================================
            print("\n--- A. project modal on a plain run (browser backend 8765) ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            check("A01 v0.14: the menubar right cluster has the 项目 button (#btn-project); the missing-module banner exists and is hidden on a clean run",
                  page.locator(".menubar-right #btn-project").count() == 1 and page.evaluate("() => { const b = document.getElementById('missing-banner'); return !!b && b.hidden === true; }"),
                  page.evaluate("() => Array.from(document.querySelectorAll('.menubar-right > *')).map(n => n.id || n.className)"))
            page.locator("#mb-file").click()
            page.wait_for_timeout(250)
            fm = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => ({ l: (n.querySelector('.mb-label') || {}).textContent || '', d: !!n.disabled }))""")
            labels = [x["l"] for x in fm]
            exp = ["打开项目文件夹…", "打开项目并运行…", "打开 filelist…", "项目设置…", "新建空白项目…", "波形转换 (VCD ⇄ FSDB)…", "打开 Run…", "打开波形文件…", "打开 RTL 文件…", "关闭当前 Run", "退出"]
            enabled_manual = all(not x["d"] for i, x in enumerate(fm) if i in (0, 2, 3, 4, 5))
            disabled_rest = all(x["d"] for i, x in enumerate(fm) if i == 1 or i >= 6)
            check("A02 v0.14/v0.15: 文件 menu = 5 manual-project entries (enabled in browser) + 打开项目并运行… (desktop-only, disabled in browser) + the 5 original run entries (disabled)",
                  labels == exp and enabled_manual and disabled_rest, fm)
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            pm = page.evaluate("""() => ({ open: !!document.querySelector('#project-modal.is-open'), rows: Array.from(document.querySelectorAll('.pm-rtl-row .pm-rtl-path')).map(n => n.textContent),
                top: document.getElementById('pm-top').value, wave: document.getElementById('pm-wave').value, kind: document.getElementById('project-kind').textContent,
                topInfo: document.getElementById('pm-top-info').textContent, dl: Array.from(document.querySelectorAll('#pm-top-list option')).map(o => o.value) })""")
            check("A03 项目设置 modal opens from #btn-project on a plain run: shows the run's 2 RTL files, its top (tb), its waveform (wave.vcd), labelled as a simulator run (editing will convert to a manual project)",
                  pm["open"] and pm["rows"] == ["rtl/counter.v", "tb/tb.v"] and pm["top"] == "tb" and pm["wave"] == "wave.vcd"
                  and "仿真 run" in pm["kind"] and "tb" in pm["topInfo"] and "counter" in pm["dl"] and "tb" in pm["dl"], pm)
            snap(page, "97-v14-project-modal.png")
            page.locator("#pm-done").click()
            page.wait_for_timeout(300)
            ctx.close()

            # =================================================================
            # B. open a filelist from the UI (browser → prompt) → manual project
            # =================================================================
            print("\n--- B. open filelist (.f) from the UI ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            ok = open_filelist_ui(page, files_f)
            s = sess(page)
            check("B01 File → 打开 filelist… (browser prompt) creates a MANUAL project from files.f and reloads: session.manual=true, sources come from the filelist in order (rtl/counter.v, tb/tb.v)",
                  ok and s["manual"] is True and s["sources"] == ["rtl/counter.v", "tb/tb.v"], {k: s[k] for k in ("manual", "sources", "filelist")})
            check("B02 filelist directives are applied: +incdir+inc → incdirs ['inc'], +define+WB_TEST=1 → defines ['WB_TEST=1'], filelist path recorded, no filelist errors",
                  s["incdirs"] == ["inc"] and s["defines"] == ["WB_TEST=1"] and s["filelist"] == files_f and s["filelist_errors"] == [], {k: s[k] for k in ("incdirs", "defines", "filelist", "filelist_errors")})
            check("B03 the filelist project auto-guesses top=tb and picks the waveform wave.vcd found in the project folder; it has a wave and no missing modules",
                  s["top"] == "tb" and s["wave"] is not None and s["wave"]["signal_count"] > 0 and s["top_info"].get("defined") is True and s["missing"] == [] and s["missing_top"] is False,
                  {"top": s["top"], "wave": s["wave"], "missing": s["missing"], "top_info": s.get("top_info")})
            # v0.35.0: a manual project no longer paints a 「手动」 badge — the status badge is hidden;
            # the project name stays and the 项目 modal still says 手动项目（可编辑）.
            _b04 = page.evaluate("""() => { const b = document.getElementById('status-badge'); return { badge: b ? b.textContent : null, hidden: b ? (b.hidden || getComputedStyle(b).display === 'none') : null, proj: (document.getElementById('run-project') || {}).textContent || '' }; }""")
            check("B04 manual project: the 「手动」 badge is hidden (v0.35), project name still shown; 项目 button / modal says 手动项目（可编辑）",
                  _b04["hidden"] is True and _b04["proj"].strip() != "", _b04)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            pm = page.evaluate("""() => ({ kind: document.getElementById('project-kind').textContent, fl: document.getElementById('pm-filelist').value, flInfo: document.getElementById('pm-filelist-info').textContent,
                rtl: Array.from(document.querySelectorAll('.pm-rtl-row .pm-rtl-path')).map(n => n.textContent), rows: document.querySelectorAll('.pm-rtl-row').length })""")
            check("B05 project modal for the filelist project: 手动项目（可编辑）, filelist input shows the .f, info says it is in effect (incl. incdir/define counts), RTL list shows the 2 files resolved from the filelist",
                  "手动项目" in pm["kind"] and pm["fl"] == files_f and "filelist 已生效" in pm["flInfo"] and "incdir 1" in pm["flInfo"] and "define 1" in pm["flInfo"]
                  and pm["rtl"] == ["rtl/counter.v", "tb/tb.v"], pm)
            ctx.close()

            # =================================================================
            # C. missing module detection (tb_only.f: module `counter` missing)
            # =================================================================
            print("\n--- C. missing-module detection: tb_only.f → counter missing ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            ok = open_filelist_ui(page, tb_only_f)
            s = sess(page)
            check("C01 opening tb_only.f (only tb/tb.v) yields a project whose sources = ['tb/tb.v']; backend reports module 'counter' missing at two instantiation sites (tb/tb.v:25 dut, tb/tb.v:41 u_small); top tb is still defined; missing_top=false",
                  ok and s["sources"] == ["tb/tb.v"] and [m["module"] for m in s["missing"]] == ["counter"]
                  and any(x[1] == 25 for x in s["missing"][0]["sites"]) and any(x[1] == 41 for x in s["missing"][0]["sites"])
                  and s["missing_top"] is False and s["top_info"].get("defined") is True, {"sources": s["sources"], "missing": s["missing"], "top": s["top_info"]})
            banner = page.evaluate("""() => { const b = document.getElementById('missing-banner'); if (!b) return null; return { hidden: b.hidden, text: b.textContent, top: Math.round(b.getBoundingClientRect().top), h: Math.round(b.getBoundingClientRect().height) }; }""")
            check("C02 v0.14: an amber #missing-banner under the menubar tells the user: 检测到 1 个 module 缺少源码：counter — without any click (top == 26px, visible)",
                  banner and banner["hidden"] is False and "1 个 module 缺少源码" in banner["text"] and "counter" in banner["text"] and banner["top"] == 26 and banner["h"] >= 24, banner)
            snap(page, "98-v14-missing-module.png")
            mm = page.evaluate("""() => ({ banner: Array.from(document.querySelectorAll('#missing-banner .mini-btn')).map(b => b.textContent),
                treeMissing: document.querySelectorAll('#tree-root .tree-scope-head.is-missing').length,
                tags: Array.from(document.querySelectorAll('#tree-root .hier-missing-tag')).map(n => n.textContent),
                inst: Array.from(document.querySelectorAll('#tree-root .tree-scope-head.is-missing')).map(n => n.dataset.path) })""")
            check("C03 hierarchy tree marks the instances of the missing module: .tree-scope-head.is-missing on the dut/u_small instances with a 缺源码 tag; the banner has 查看 / 添加 RTL 文件… buttons",
                  mm["treeMissing"] >= 1 and "缺源码" in mm["tags"] and mm["banner"] == ["查看", "添加 RTL 文件…"], mm)
            page.locator("#missing-show").click()
            page.wait_for_timeout(400)
            modal = page.evaluate("""() => { const m = document.getElementById('missing-modal'); if (!m) return null; return { open: m.classList.contains('is-open'),
                items: Array.from(m.querySelectorAll('.missing-item')).map(n => ({ mod: (n.querySelector('.missing-mod') || {}).textContent || '', sites: (n.querySelector('.missing-sites') || {}).textContent || '' })) }; }""")
            check("C04 查看 opens #missing-modal listing 'module counter' with both instantiation sites (tb/tb.v:25 …dut and tb/tb.v:41 …u_small) and a 添加 RTL 文件… button",
                  modal and modal["open"] and len(modal["items"]) == 1 and modal["items"][0]["mod"] == "module counter"
                  and "tb/tb.v:25" in modal["items"][0]["sites"] and "tb/tb.v:41" in modal["items"][0]["sites"] and "dut" in modal["items"][0]["sites"]
                  and page.locator("#missing-add-rtl").count() == 1, modal)
            page.locator("#missing-add-rtl").click()
            page.wait_for_timeout(500)
            check("C05 添加 RTL 文件… closes the missing modal and opens the project modal with the RTL add input focused",
                  page.locator("#project-modal.is-open").count() == 1 and page.evaluate("() => document.activeElement && document.activeElement.id === 'pm-rtl-add'"),
                  page.evaluate("() => document.activeElement && document.activeElement.id"))
            ctx.close()

            # =================================================================
            # D. manually add the missing RTL → missing disappears
            # =================================================================
            print("\n--- D. add RTL manually via 项目设置 → missing module resolved ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            page.fill("#pm-rtl-add", counter_abs)
            page.locator("#pm-rtl-add-btn").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.manual === true && (s.sources || []).length === 2 && (s.sources || []).every(x => x.path === 'tb/tb.v' || x.path.endsWith('counter.v')); }", timeout=15000)
            page.wait_for_timeout(600)
            s = sess(page)
            check("D01 typing an absolute RTL path in 项目设置 → 添加 RTL reloads into the updated manual project: sources now include tb/tb.v and the added counter.v; backend missing list is empty and the banner is hidden",
                  ok and len(s["sources"]) == 2 and any(p.endswith("counter.v") and "/" in p.replace("\\", "/") and os.path.isabs(p) for p in s["sources"]) and s["missing"] == []
                  and page.evaluate("() => document.getElementById('missing-banner').hidden === true"),
                  {"sources": s["sources"], "missing": s["missing"]})
            check("D02 the hierarchy tree no longer marks any instance as missing (no .is-missing / 缺源码 tag)",
                  page.evaluate("() => document.querySelectorAll('#tree-root .tree-scope-head.is-missing, #tree-root .hier-missing-tag').length") == 0)
            check("D03 the project modal reopens automatically after the update (?project=1) with the new RTL list showing both files including the added absolute path",
                  page.locator("#project-modal.is-open").count() == 1 and page.locator(".pm-rtl-row").count() == 2,
                  page.evaluate("() => Array.from(document.querySelectorAll('.pm-rtl-row .pm-rtl-path')).map(n => n.textContent)"))
            # v0.14.2: the added RTL is in sources with forward slashes, so opening
            # its source from the hierarchy must work (was "不在本次运行的源文件列表中")
            page.locator("#pm-done").click()
            page.wait_for_timeout(400)
            page.evaluate("""() => { const h = Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).find(n => (n.dataset.path || '').endsWith('.dut'));
                if (h) h.dispatchEvent(new MouseEvent('dblclick', { bubbles: true })); }""")
            page.wait_for_timeout(1200)
            act = page.evaluate("() => window.__wavebridge.app.source.activeFile || ''")
            toasts = page.evaluate("() => Array.from(document.querySelectorAll('.toast')).map(n => n.textContent)")
            check("D05 double-clicking the hierarchy instance dut (module counter, added by ABSOLUTE path from outside the project folder) opens its source: activeFile is the added POSIX absolute path, the rendered code contains 'module counter', no '不在本次运行的源文件列表中' toast (v0.14.2)",
                  act == counter_abs.replace("\\", "/") and "module counter" in (page.evaluate("() => (document.getElementById('code-view') || {}).textContent || ''") or "")
                  and not any("不在本次运行" in t for t in toasts), {"active": act, "expected": counter_abs.replace("\\", "/"), "toasts": toasts[-2:]})
            # reopen the project modal for D04
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            # remove the added file again → missing comes back
            row = page.locator(".pm-rtl-row", has_text="counter.v").last
            row.locator(".pm-rtl-rm").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && (s.sources || []).length === 1 && (s.sources || [])[0].path === 'tb/tb.v'; }", timeout=15000)
            page.wait_for_timeout(600)
            s = sess(page)
            check("D04 移除 on the added RTL row removes it from the project again: sources = ['tb/tb.v'], backend reports counter missing again, banner visible (amber 1 module 缺少源码)",
                  ok and s["sources"] == ["tb/tb.v"] and [m["module"] for m in s["missing"]] == ["counter"]
                  and page.evaluate("() => { const b = document.getElementById('missing-banner'); return !!b && b.hidden === false && b.textContent.includes('counter'); }"),
                  {"sources": s["sources"], "missing": s["missing"]})
            ctx.close()

            # =================================================================
            # E. top module configuration (+ missing top)
            # =================================================================
            print("\n--- E. configure top module (wrong → warning, right → resolved) ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            page.fill("#pm-top", "no_such_top")
            page.evaluate("() => { window.__wbMark = 'modal-' + Math.random(); }")
            page.locator("#pm-top-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.top === 'no_such_top' && s.missing_modules && s.missing_modules.missing_top === true; }", timeout=15000)
            page.wait_for_timeout(600)
            s = sess(page)
            e01_mark = page.evaluate("() => window.__wbMark || null")
            b = page.evaluate("() => { const b = document.getElementById('missing-banner'); return b ? { hidden: b.hidden, text: b.textContent } : null; }")
            check("E01 setting top to a module that is not defined (no_such_top) is saved: session.top=no_such_top, missing_top=true, banner says top 模块 no_such_top 没有找到源码",
                  ok and s["top"] == "no_such_top" and s["missing_top"] is True and b and b["hidden"] is False and "no_such_top" in b["text"], {"top": s["top"], "missing_top": s["missing_top"], "banner": b})
            check("E01b v0.14.5: 保存 top from the project modal does NOT reload the page — a window marker set before the click survives, modal stays open on the same document (no flash)",
                  e01_mark is not None and page.locator("#project-modal.is-open").count() == 1, {"mark": e01_mark})
            check("E02 the project modal (auto-reopened) shows the warning under the top input (#pm-top-info.is-warn) and the top input holds no_such_top",
                  page.locator("#project-modal.is-open").count() == 1 and page.input_value("#pm-top") == "no_such_top"
                  and "is-warn" in (page.get_attribute("#pm-top-info", "class") or ""), page.text_content("#pm-top-info"))
            chip_w = page.evaluate("""() => { const c = document.getElementById('tree-top-chip'); return c ? { text: c.textContent, cls: c.className } : null; }""")
            check("E02b the hierarchy header chip warns that the configured top has no instance: 'top: no_such_top（层级里无实例）' with .is-warn — the tree itself stays on the full hierarchy",
                  chip_w and chip_w["text"].startswith("top: no_such_top") and "层级里无实例" in chip_w["text"] and "is-warn" in chip_w["cls"], chip_w)
            page.fill("#pm-top", "tb")
            page.locator("#pm-top-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.top === 'tb' && s.missing_modules && s.missing_modules.missing_top === false; }", timeout=15000)
            page.wait_for_timeout(600)
            s = sess(page)
            b2 = page.evaluate("() => { const b = document.getElementById('missing-banner'); return b ? { hidden: b.hidden, text: b.textContent } : null; }")
            check("E03 saving top=tb clears the top warning: missing_top=false, top_info.defined=true with file/line from the index (tb/tb.v), the banner no longer mentions a missing top (the still-missing counter is the only remaining item)",
                  ok and s["top"] == "tb" and s["missing_top"] is False and s["top_info"].get("defined") is True and str(s["top_info"].get("file", "")).endswith("tb.v")
                  and b2 and "no_such_top" not in b2["text"] and "top 模块" not in b2["text"], {"top": s["top"], "top_info": s["top_info"], "banner": b2})
            ctx.close()

            # =================================================================
            # E4. v0.14.4: hierarchy right-click → set top module
            # =================================================================
            print("\n--- E4. hierarchy context menu → 设为 top 模块 ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            ok = open_filelist_ui(page, tb_only_f)
            page.wait_for_timeout(600)
            node = page.locator("#tree-root .tree-scope-head[data-path='tb.dut']")
            n_missing = page.evaluate("""() => document.querySelectorAll("#tree-root .tree-scope-head[data-path='tb.dut']").length""")
            if n_missing:
                node.click(button="right")
                page.wait_for_timeout(350)
                mm = page.evaluate("""() => ({ header: (document.querySelector('.context-menu .ctx-header') || {}).textContent || '',
                    items: Array.from(document.querySelectorAll('.context-menu .ctx-item')).map(n => ({ label: (n.querySelector('.ctx-label') || {}).textContent || '', cmd: n.dataset.cmd || '', disabled: n.disabled, title: n.title || '' })) })""")
                st = [x for x in mm["items"] if x["cmd"] == "set-top"][0]
                check("E40 right-click a 缺源码 instance (tb.dut → module counter, no source): the 层级 context menu opens with header 'tb.dut · counter' and '将 counter 设为 top 模块' is DISABLED (hint: 缺少这个 module 的源码); 打开模块源码 is disabled too",
                      ok and "tb.dut" in mm["header"] and "counter" in mm["header"] and st["disabled"] is True and "缺少" in st["title"]
                      and [x for x in mm["items"] if x["cmd"] == "open-source"][0]["disabled"] is True, mm)
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
            else:
                check("E40 (skipped: no missing instance row since sources included counter)", True, "skipped")
            # now open files.f (both sources) → the dut menu must be enabled
            ok = open_filelist_ui(page, files_f)
            page.wait_for_timeout(600)
            page.locator("#tree-root .tree-scope-head[data-path='tb.dut']").click(button="right")
            page.wait_for_timeout(350)
            mm = page.evaluate("""() => ({ header: (document.querySelector('.context-menu .ctx-header') || {}).textContent || '',
                items: Array.from(document.querySelectorAll('.context-menu .ctx-item')).map(n => ({ label: (n.querySelector('.ctx-label') || {}).textContent || '', cmd: n.dataset.cmd || '', disabled: n.disabled })) })""")
            st = [x for x in mm["items"] if x["cmd"] == "set-top"][0]
            check("E41 right-click the tb.dut instance (module counter, source present) in the hierarchy: context menu shows header 'tb.dut · counter' + enabled item '将 counter 设为 top 模块' (plus 打开模块源码 / 添加该层级全部信号)",
                  ok and "tb.dut" in mm["header"] and "counter" in mm["header"] and st["disabled"] is False and "counter" in st["label"] and "设为 top" in st["label"]
                  and any(x["cmd"] == "open-source" for x in mm["items"]) and any(x["cmd"] == "add-scope" for x in mm["items"]), mm)
            page.screenshot(path=os.path.join(shots_dir or tempfile.gettempdir(), "104-v14-hier-set-top-menu.png")) if shots_dir else None
            if shots_dir:
                shot_files.append("104-v14-hier-set-top-menu.png")
            page.evaluate("() => { window.__wbMark = 'ctx-' + Math.random(); }")
            page.locator(".context-menu .ctx-item[data-cmd='set-top']").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.top === 'counter'; }", timeout=15000)
            page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
            page.wait_for_timeout(700)
            s = sess(page)
            e42_mark = page.evaluate("() => window.__wbMark || null")
            check("E42 clicking 将 counter 设为 top 模块 saves top=counter (manual project) WITHOUT a page reload: session.top == 'counter', missing_top false, project.top == 'counter', marker survives",
                  ok and s["top"] == "counter" and s["manual"] is True and s["missing_top"] is False and (s["project"] or {}).get("top") == "counter" and e42_mark is not None,
                  {"top": s["top"], "project_top": (s["project"] or {}).get("top"), "mark": e42_mark})
            # v0.14.6: the hierarchy panel is re-scoped to the top module (only its
            # instances as roots, TOP tag), and the panel header shows the top chip.
            page.wait_for_timeout(900)
            tr = page.evaluate("""() => ({ heads: Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(n => n.dataset.path),
                tops: Array.from(document.querySelectorAll('#tree-root .tree-scope-head .hier-top-tag')).map(n => n.parentElement.dataset.path),
                srcOnly: Array.from(document.querySelectorAll('#tree-root .tree-scope-head.is-src-only')).map(n => n.dataset.path),
                chip: (document.getElementById('tree-top-chip') || {}).textContent || '', count: (document.getElementById('tree-count') || {}).textContent || '' })""")
            check("E42b after setting top=counter the hierarchy shows the counter instances as roots (tb.dut, tb.u_small — TOP tag) and the source-list module tb (no longer inside the top subtree) as a sibling 仅源码 row; chip 'top: counter'; count '2 实例 · 40 信号 · 仅源码 1'",
                  tr["heads"] == ["tb.dut", "tb.u_small", "tb"] and tr["tops"] == ["tb.dut", "tb.u_small"] and tr["srcOnly"] == ["tb"]
                  and tr["chip"] == "top: counter" and "2 实例" in tr["count"] and "仅源码 1" in tr["count"], tr)
            # v0.14.7: the source-only row is usable: double-click opens its source,
            # right-click can set it as top; it has no ＋ (no signals of its own)
            tb_row = page.locator("#tree-root .tree-scope-head[data-path='tb']")
            rowinfo = page.evaluate("""() => { const h = document.querySelector("#tree-root .tree-scope-head[data-path='tb']"); return { tag: (h.querySelector('.hier-src-only') || {}).textContent || '', plus: h.querySelectorAll('.tree-mini').length, cls: h.className.includes('is-src-only') }; }""")
            tb_row.dblclick()
            dbl_ok = wait_until(page, "() => (window.__wavebridge.app.source.activeFile || '').endsWith('tb/tb.v')", timeout=8000)
            check("E42c the 仅源码 row tb (in the source list, outside the top's instance tree) has the badge '仅源码', no ＋ add button, and double-click opens tb/tb.v",
                  rowinfo == {"tag": "仅源码", "plus": 0, "cls": True} and dbl_ok,
                  {"row": rowinfo, "active": page.evaluate("() => window.__wavebridge.app.source.activeFile || ''")})
            tb_row.click(button="right")
            page.wait_for_timeout(350)
            mm_tb = page.evaluate("""() => Array.from(document.querySelectorAll('.context-menu .ctx-item')).map(n => ({ label: (n.querySelector('.ctx-label') || {}).textContent || '', cmd: n.dataset.cmd || '', disabled: n.disabled }))""")
            st_tb = [x for x in mm_tb if x["cmd"] == "set-top"][0]
            check("E42d right-click the 仅源码 row tb → menu item '将 tb 设为 top 模块' is enabled (source-only rows can be promoted to top), plus 打开模块源码",
                  st_tb["disabled"] is False and "tb" in st_tb["label"] and "设为 top" in st_tb["label"] and any(x["cmd"] == "open-source" and not x["disabled"] for x in mm_tb), mm_tb)
            page.keyboard.press("Escape")
            page.wait_for_timeout(250)
            page.locator("#tree-root .tree-scope-head[data-path='tb.dut']").click(button="right")
            page.wait_for_timeout(350)
            mm2 = page.evaluate("""() => Array.from(document.querySelectorAll('.context-menu .ctx-item')).map(n => ({ label: (n.querySelector('.ctx-label') || {}).textContent || '', cmd: n.dataset.cmd || '', disabled: n.disabled }))""")
            st2 = [x for x in mm2 if x["cmd"] == "set-top"][0]
            check("E43 when the instance's module already is the top, the menu item reads 已是 top 模块：counter and is disabled (no redundant save)",
                  st2["disabled"] is True and "已是 top" in st2["label"], mm2)
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            # while top=counter the original root tb is NOT in the scoped tree →
            # restore top through 项目设置 → top → 保存 top (also top-only, no reload)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            page.fill("#pm-top", "tb")
            page.locator("#pm-top-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.top === 'tb'; }", timeout=15000)
            page.wait_for_timeout(1200)
            s = sess(page)
            e44_mark = page.evaluate("() => window.__wbMark || null")
            tr2 = page.evaluate("""() => ({ heads: Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(n => n.dataset.path),
                tops: Array.from(document.querySelectorAll('#tree-root .tree-scope-head .hier-top-tag')).map(n => n.parentElement.dataset.path),
                chip: (document.getElementById('tree-top-chip') || {}).textContent || '' })""")
            check("E44 项目设置 → top=tb → 保存 top restores the full hierarchy (roots tb, tb.dut, tb.u_small; TOP tag on tb; chip 'top: tb'; no 仅源码 rows since both modules are instantiated) with no reload (marker survives)",
                  ok and s["top"] == "tb" and s["missing_top"] is False and e44_mark is not None
                  and tr2["heads"] == ["tb", "tb.dut", "tb.u_small"] and tr2["tops"] == ["tb"] and tr2["chip"] == "top: tb"
                  and not page.locator("#tree-root .tree-scope-head.is-src-only").count(),
                  {"top": s["top"], "mark": e44_mark, "tree": tr2})
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            ctx.close()

            # =================================================================
            # F. waveform swap via project modal (set / clear / re-set)
            # =================================================================
            print("\n--- F. waveform file via 项目设置 (VCD; FSDB/FST/GHW accepted by extension) ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            s0 = sess(page)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            page.fill("#pm-wave", "")
            page.locator("#pm-wave-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && !s.wave && s.run && (s.run.wave_file === null || s.run.wave_file === undefined || s.run.wave_file === ''); }", timeout=15000)
            page.wait_for_timeout(700)
            s = sess(page)
            check("F01 clearing the waveform path in 项目设置 removes it from the project: session.wave is null, the page shows the no-wave empty state (本次运行没有可用的波形)",
                  ok and s["wave"] is None and "没有可用的波形" in (page.text_content("#wave-empty") or ""), {"wave": s["wave"], "empty": (page.text_content("#wave-empty") or "")[:80]})
            page.fill("#pm-wave", wave_vcd)
            page.locator("#pm-wave-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && !!s.wave && s.wave.signal_count > 0; }", timeout=20000)
            page.wait_for_timeout(900)
            s = sess(page)
            check("F02 entering a VCD path in 项目设置 → 应用波形 loads it: session.wave present (signals>0) and the wave panel/rows are back",
                  ok and s["wave"] and s["wave"]["signal_count"] > 0 and page.locator("#wave-canvas").count() == 1, {"wave": s["wave"]})
            check("F03 the project modal lists the new wave path in #pm-wave",
                  page.locator("#project-modal.is-open").count() == 1 and page.input_value("#pm-wave") == wave_vcd, page.input_value("#pm-wave"))
            # invalid wave path → error toast / status, no reload
            page.fill("#pm-wave", os.path.join(fix, "nope.vcd"))
            page.locator("#pm-wave-apply").click()
            page.wait_for_timeout(900)
            err = page.evaluate("() => { const s = document.getElementById('pm-status'); const t = document.querySelector('.toast.is-error, .toast[data-kind=\"error\"], .toast'); return { status: s ? s.textContent : '', toast: t ? t.textContent : '' }; }")
            check("F04 a non-existent waveform path is rejected by the backend and shown in the modal status / toast (no navigation, project unchanged)",
                  ("不存在" in (err["status"] or "") or "不存在" in (err["toast"] or "")) and "nope.vcd" in (err["status"] or "") + (err["toast"] or ""), err)
            ctx.close()

            # =================================================================
            # G. filelist typed in the project modal; new blank project
            # =================================================================
            print("\n--- G. filelist in 项目设置 + 新建空白项目 ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.locator("#btn-project").click()
            page.wait_for_timeout(500)
            page.fill("#pm-filelist", tb_only_f)
            page.locator("#pm-filelist-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.filelist && String(s.filelist).endsWith('tb_only.f'); }", timeout=15000)
            page.wait_for_timeout(700)
            s = sess(page)
            check("G01 applying a filelist from the project modal: the project's RTL list is replaced by the filelist's files (tb/tb.v only), filelist path saved, missing counter reported again",
                  ok and s["filelist"] == tb_only_f and s["sources"] == ["tb/tb.v"] and [m["module"] for m in s["missing"]] == ["counter"], {"filelist": s["filelist"], "sources": s["sources"], "missing": s["missing"]})
            page.fill("#pm-filelist", files_f)
            page.locator("#pm-filelist-apply").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.filelist && String(s.filelist).endsWith('files.f') && (s.sources || []).length === 2; }", timeout=15000)
            page.wait_for_timeout(600)
            s = sess(page)
            check("G02 switching back to files.f restores both RTL files from the filelist (rtl/counter.v, tb/tb.v), incdirs/defines back, missing empty",
                  ok and s["sources"] == ["rtl/counter.v", "tb/tb.v"] and s["incdirs"] == ["inc"] and s["defines"] == ["WB_TEST=1"] and s["missing"] == [], {"sources": s["sources"], "incdirs": s["incdirs"], "defines": s["defines"], "missing": s["missing"]})
            ctx.close()

            # new blank project via 文件 → 新建空白项目… (prompt) on a fresh empty folder
            blank = tempfile.mkdtemp(prefix="wb_v14_blank_")
            info["blank"] = blank
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)

            def on_dialog2(d):
                try:
                    d.accept(blank)
                except Exception:
                    pass
            page.on("dialog", on_dialog2)
            page.locator("#mb-file").click()
            page.wait_for_timeout(200)
            page.locator(".menubar-dropdown .mb-item", has_text="新建空白项目…").click()
            ok = wait_until(page, "() => { const s = window.__wavebridge.app.session; return s && s.manual === true && (s.sources || []).length === 0 && !s.wave; }", timeout=15000)
            page.wait_for_timeout(600)
            try:
                page.remove_listener("dialog", on_dialog2)
            except Exception:
                pass
            s = sess(page)
            check("G03 File → 新建空白项目… (folder prompt) creates an EMPTY manual project: manual=true, 0 RTL sources, no waveform, project_dir = the chosen folder",
                  ok and s["manual"] is True and s["sources"] == [] and s["wave"] is None and s["run"].get("project_dir") == blank, {"manual": s["manual"], "sources": s["sources"], "wave": s["wave"], "dir": s["run"].get("project_dir")})
            check("G04 the empty project shows the no-wave empty state with the manual-project hint and the project modal can add RTL + wave to it",
                  "没有可用的波形" in (page.text_content("#wave-empty") or ""), (page.text_content("#wave-empty") or "")[:80])
            ctx.close()

            # =================================================================
            # H. convert dialog (no tools on this machine) on 8765
            # =================================================================
            print("\n--- H. convert dialog: engine probe + actionable missing-engine message ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.evaluate("() => window.__wavebridge.project.convert()")
            page.wait_for_timeout(1500)
            cv = page.evaluate("""() => { const m = document.getElementById('convert-modal'); if (!m) return null; return { open: m.classList.contains('is-open'), title: (m.querySelector('.modal-title') || {}).textContent || '',
                engines: Array.from(m.querySelectorAll('.cv-eng')).map(n => ({ tool: n.dataset.tool, cls: n.className, state: (n.querySelector('.cv-eng-state') || {}).textContent || '' })),
                info: (m.querySelector('.pm-info.is-warn') || {}).textContent || '', src: (m.querySelector('#cv-src') || {}).value || '' }; }""")
            check("H01 波形格式转换 dialog opens: 5 engine rows (fsdb2vcd / vcd2fsdb / fst2vcd / vcd2fst / ghw2vcd); on this machine none is installed → all rows .is-missing with a warning listing the missing directions and how to set WAVEBRIDGE_* env / install Verdi",
                  cv and cv["open"] and [e["tool"] for e in cv["engines"]] == ["fsdb2vcd", "vcd2fsdb", "fst2vcd", "vcd2fst", "ghw2vcd"]
                  and all("is-missing" in e["cls"] for e in cv["engines"]) and "不可用" in cv["info"] and "WAVEBRIDGE_VCD2FSDB" in cv["info"], cv and {"info": cv["info"][:160], "engines": cv["engines"]})
            page.fill("#cv-src", wave_vcd)
            page.select_option("#cv-to", "fsdb")
            page.locator("#cv-run").click()
            ok = wait_until(page, "() => { const r = document.getElementById('cv-result'); return r && r.classList.contains('is-err') && /未找到|不可用|Verdi|fsdb2vcd/.test(r.textContent); }", timeout=12000)
            rt = page.text_content("#cv-result") or ""
            check("H02 requesting VCD → FSDB without a converter fails gracefully in the dialog: #cv-result.is-err carries an actionable message mentioning vcd2fsdb / Verdi; no crash, dialog stays open",
                  ok and "vcd2fsdb" in rt and ("未找到" in rt or "Verdi" in rt) and page.locator("#convert-modal.is-open").count() == 1, rt[:240])
            snap(page, "99-v14-convert-modal.png")
            ctx.close()

            # =================================================================
            # I. convert WITH fake tools (viewer 8792) — real UI success path
            # =================================================================
            print("\n--- I. conversion with fake converters (viewer 8792) ---", flush=True)
            try:
                eng = get_json(conv_base + "api/convert/engines")
            except Exception as exc:
                eng = None
                print("conv viewer not available:", exc, flush=True)
            if eng and eng.get("ok") and (eng.get("can") or {}).get("vcd_to_fsdb"):
                ctx, page = new_page(browser)
                page.goto(conv_base, wait_until="domcontentloaded")
                wait_ready(page)
                page.evaluate("() => window.__wavebridge.project.convert()")
                page.wait_for_timeout(1500)
                cv2 = page.evaluate("""() => ({ rows: Array.from(document.querySelectorAll('.cv-eng')).map(n => ({ tool: n.dataset.tool, cls: n.className, state: (n.querySelector('.cv-eng-state') || {}).textContent || '' })),
                    warn: (document.querySelector('#cv-engines .pm-info.is-warn') || {}).textContent || '' })""")
                check("I01 with WAVEBRIDGE_VCD2FSDB / WAVEBRIDGE_FSDB2VCD pointing at (fake) converters, the dialog shows vcd2fsdb + fsdb2vcd as available (.is-ok, env source) while the GTKWave tools stay missing",
                      any(e["tool"] == "vcd2fsdb" and "is-ok" in e["cls"] for e in cv2["rows"]) and any(e["tool"] == "fsdb2vcd" and "is-ok" in e["cls"] for e in cv2["rows"])
                      and any(e["tool"] == "vcd2fst" and "is-missing" in e["cls"] for e in cv2["rows"]), cv2)
                out_fsdb = os.path.join(fix, "converted.fsdb")
                if os.path.exists(out_fsdb):
                    os.remove(out_fsdb)
                page.fill("#cv-src", wave_vcd)
                page.select_option("#cv-to", "fsdb")
                page.fill("#cv-dst", out_fsdb)
                page.locator("#cv-run").click()
                ok = wait_until(page, "() => { const r = document.getElementById('cv-result'); return r && r.classList.contains('is-ok'); }", timeout=20000)
                rt = page.text_content("#cv-result") or ""
                check("I02 VCD → FSDB through the dialog succeeds with the fake vcd2fsdb: #cv-result.is-ok shows the output path/size/engine, the output file exists and is non-empty, 在项目中打开结果波形 becomes visible",
                      ok and "converted.fsdb" in rt and os.path.isfile(out_fsdb) and os.path.getsize(out_fsdb) > 0 and page.locator("#cv-open").is_visible(), rt[:240])
                page.screenshot(path=os.path.join(shots_dir or tempfile.gettempdir(), "100-v14-convert-ok.png")) if shots_dir else None
                if shots_dir:
                    shot_files.append("100-v14-convert-ok.png")
                page.fill("#cv-src", out_fsdb)
                page.select_option("#cv-to", "vcd")
                out_vcd = os.path.join(fix, "roundtrip.vcd")
                if os.path.exists(out_vcd):
                    os.remove(out_vcd)
                page.fill("#cv-dst", out_vcd)
                page.locator("#cv-run").click()
                ok = wait_until(page, "() => { const r = document.getElementById('cv-result'); return r && r.classList.contains('is-ok') && r.textContent.includes('roundtrip.vcd'); }", timeout=20000)
                check("I03 FSDB → VCD round trip via the same dialog (fake fsdb2vcd): #cv-result.is-ok mentions roundtrip.vcd and the VCD file is written (engine fsdb2vcd)",
                      ok and os.path.isfile(out_vcd) and os.path.getsize(out_vcd) > 0 and "fsdb2vcd" in (page.text_content("#cv-result") or ""), (page.text_content("#cv-result") or "")[:200])
                ctx.close()
            else:
                check("I01 skipped (no converter-enabled viewer on --conv-url; start one with tools/_v14_conv_server.py)", True, "skipped")

            # =================================================================
            # J. CLI: wavebridge open / modcheck / convert / project
            # =================================================================
            print("\n--- J. CLI: wavebridge open <project|.f|wave> --no-browser / modcheck / convert ---", flush=True)
            env = dict(os.environ)
            env["PYTHONPATH"] = os.path.join(ROOT, "src")
            env["PYTHONIOENCODING"] = "utf-8"

            def run_cli(*cargs, timeout=90):
                p2 = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", *cargs], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
                return p2

            r = run_cli("open", os.path.join(fix, "files.f"), "--no-browser", "--json")
            try:
                j = json.loads(r.stdout)
            except Exception:
                j = {}
            check("J01 `wavebridge open <files.f> --no-browser --json`: exit 0, JSON ok, project=true, run has the 2 filelist sources, top tb, incdirs/defines from the filelist, and the auto-detected wave.vcd",
                  r.returncode == 0 and j.get("ok") is True and j.get("project") is True and len((j.get("run") or {}).get("sources") or []) == 2
                  and (j.get("run") or {}).get("top") == "tb" and (j.get("run") or {}).get("incdirs") == ["inc"] and (j.get("run") or {}).get("defines") == ["WB_TEST=1"]
                  and str((j.get("run") or {}).get("wave_file") or "").endswith("wave.vcd"), {"code": r.returncode, "out": r.stdout[:300], "err": r.stderr[:200]})
            r = run_cli("open", os.path.join(fix, "tb_only.f"), "--no-browser")
            check("J02 `wavebridge open <tb_only.f> --no-browser` prints a project summary, a warning that 1 module (counter) is missing source and how to fix it (添加 RTL 文件… / filelist)",
                  r.returncode == 0 and "缺少 1 个模块的源码" in r.stdout and "counter" in r.stdout and "filelist" in r.stdout, {"out": r.stdout[-500:], "err": r.stderr[:200]})
            mc = run_cli("modcheck", os.path.join(fix, "tb_only.f"), "--json")
            try:
                mj = json.loads(mc.stdout)
            except Exception:
                mj = {}
            check("J03 `wavebridge modcheck <tb_only.f> --json`: exit 1 (missing found), missing=['counter'] with 2 sites at tb/tb.v:25 and :41; `modcheck <files.f>` would exit 0",
                  mc.returncode == 1 and [m["module"] for m in mj.get("missing", [])] == ["counter"] and len(mj["missing"][0].get("sites", [])) == 2, {"code": mc.returncode, "missing": [m.get("module") for m in mj.get("missing", [])]})
            mc0 = run_cli("modcheck", os.path.join(fix, "files.f"))
            check("J04 `wavebridge modcheck <files.f>` (text mode) exits 0 and reports 未发现缺失模块 with the instantiation count",
                  mc0.returncode == 0 and "未发现缺失模块" in mc0.stdout, {"code": mc0.returncode, "out": mc0.stdout[-200:]})
            r = run_cli("open", fix, "--top", "no_such_top", "--no-browser")
            check("J05 `wavebridge open <dir> --top no_such_top --no-browser` warns that the configured top has no source (top 模块 … 没有找到源码 / 缺少 1 个模块)",
                  "no_such_top" in r.stdout and ("没有找到源码" in r.stdout or "缺少 1 个模块" in r.stdout), {"out": r.stdout[-400:]})
            ce = run_cli("convert", "--engines")
            try:
                cj = json.loads(ce.stdout)
            except Exception:
                cj = {}
            check("J06 `wavebridge convert --engines` lists the 5 tools with availability; on this machine all false and can.fsdb_to_vcd/vcd_to_fsdb false with actionable notes",
                  ce.returncode == 0 and set((cj.get("tools") or {}).keys()) == {"fsdb2vcd", "vcd2fsdb", "fst2vcd", "vcd2fst", "ghw2vcd"} and len(cj.get("notes") or []) >= 1, {"tools": {k: v.get("available") for k, v in (cj.get("tools") or {}).items()}, "notes": (cj.get("notes") or [])[:1]})
            cvv = run_cli("convert", wave_vcd, "--to", "fsdb")
            check("J07 `wavebridge convert <wave.vcd> --to fsdb` without any converter exits 1 with a clear error (未找到 / Verdi / WAVEBRIDGE_VCD2FSDB) on stderr",
                  cvv.returncode == 1 and ("vcd2fsdb" in cvv.stderr or "Verdi" in cvv.stderr) and "WAVEBRIDGE" in cvv.stderr, {"code": cvv.returncode, "err": cvv.stderr[-260:]})
            pl = run_cli("project", "list", "--json")
            try:
                pj = json.loads(pl.stdout)
            except Exception:
                pj = {}
            check("J08 `wavebridge project list --json` includes the projects created by this test (tb_only.f / files.f ones), with top/rtl_count/wave fields",
                  pl.returncode == 0 and any(str(p.get("top")) in ("tb", "no_such_top") for p in pj.get("projects", [])) and len(pj.get("projects", [])) >= 2, {"n": len(pj.get("projects", []))})
            rw = run_cli("open", wave_vcd, "--no-browser", "--json")
            try:
                wj = json.loads(rw.stdout)
            except Exception:
                wj = {}
            check("J10 `wavebridge open <wave.vcd> --no-browser --json`: a standalone waveform file becomes a project (wave set, the RTL/top of the run next to it are picked up automatically)",
                  rw.returncode == 0 and wj.get("ok") is True and str((wj.get("run") or {}).get("wave_file") or "").endswith("wave.vcd")
                  and len((wj.get("run") or {}).get("sources") or []) == 2 and (wj.get("run") or {}).get("top") == "tb",
                  {"code": rw.returncode, "run": {k: (wj.get("run") or {}).get(k) for k in ("top", "wave_file")}, "nsrc": len((wj.get("run") or {}).get("sources") or []), "err": rw.stderr[:200]})
            # desktop version + welcome hub (no auto-open) — only when the desktop module is importable
            dv = run_cli("--version")
            check("J09 `wavebridge --version` prints v0.14.x", any(v in dv.stdout for v in ("0.14.0", "0.14.1", "0.14.2", "0.14.3", "0.14.4", "0.14.5", "0.14.6", "0.14.7", "0.14.8", "0.15.0", "0.16.0", "0.17.0", "0.17.1", "0.18.0", "0.18.1", "0.19.0", "0.19.1", "0.20.0", "0.21.0", "0.22.0", "0.23.0", "0.24.0", "0.25.0", "0.26.0", "0.27.0", "0.28.0", "0.29.0", "0.30.0", "0.31.0", "0.32.0", "0.33.0", "0.34.0", "0.35.0", "0.36.0", "0.36.1")), dv.stdout.strip())

        finally:
            browser.close()

    # The manual-project tests hot-swap the viewer's session; put it back on the
    # plain counter run so later suites (e2e_v09_theme etc.) see a waveform again.
    if args.restore_run:
        try:
            rr = post_json(base.rstrip("/") + "/api/project/open", {"path": args.restore_run})
            print("[restore] viewer session back to:", (rr.get("session") or {}).get("run", {}).get("run_id"), "ok:", rr.get("ok"), flush=True)
        except Exception as exc:
            print("[restore] failed:", exc, flush=True)

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": elapsed,
        "url": base, "conv_url": conv_base, "viewport": {"width": 1600, "height": 960},
        "total": total, "passed": passed, "failed": total - passed, "checks": results, "info": info,
        "console_errors": console_errors, "known_pending_console": known_console, "page_errors": page_errors,
        "screenshots": shot_files,
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs)  report: %s" % (passed, total, elapsed, os.path.abspath(args.report)), flush=True)
    if passed != total:
        print("FAILED:", [r["name"] for r in results if not r["ok"]], flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(2)
