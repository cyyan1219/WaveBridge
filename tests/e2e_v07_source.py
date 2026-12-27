"""End-to-end browser test for WaveBridge v0.7 — source panel (edit/save + tracing).

Usage:
    python tests/e2e_v07_source.py [--shots DIR] [--report FILE] [--live-url URL]

What it covers
--------------
A. Source editing & saving (user feature #8)
   * 编辑 button disabled with no open file; enabled after opening rtl/counter.v
   * edit mode: #code-editor textarea replaces the highlighted #code-view, value
     equals the /api/code text, save/cancel buttons + line-number gutter appear
   * typing flips the dirty marker (#source-dirty) and enables 保存
   * global shortcuts (f / l / ?) do NOT fire while typing in the textarea
   * Ctrl+S saves → toast "已保存 ...", highlighted `.code-line` view returns,
     disk file + /api/code contain the change, tokens/index are rebuilt (39)
   * reload → source panel is on-demand empty again → opening tb.dut shows the
     persisted edited text; 来源实例框已移除（instancePath 仍保留）
   * 取消 (button) and Esc discard the edit and leave disk untouched
   * failed save (HTTP 500 via route interception): error toast, edit mode +
     unsaved text + dirty marker are kept, disk untouched; retry via 保存 works
B. Code tracing (user feature #9)
   * double-click a token = trace ONLY (no candidate menu, no waveform rows added)
   * 12 occurrences for rst_n (declaration marked 声明/当前), 26 for q, 17 for clk
   * trace modal lists every occurrence (data-file/line/col/role) and every mapped
     signal (data-add-path / data-signal-id) with 声明 link + 复制 button
   * adding signals from the modal keeps the modal open; buttons flip to 已在波形中
   * clicking an occurrence jumps to the source line (same file) / switches tab
     and highlights the declaration line (cross-file clk → rtl/counter.v:11)
   * 当前 marker follows the double-clicked occurrence (q on a later line)
   * empty-signals state, loading state, Esc / backdrop / close button close,
     keyboard ↑↓ / Home / End / Enter navigation
   * signal-row click (not on a button) also adds; 跳到声明 jumps + closes modal

The test runs against a PRIVATE backend on an ephemeral port serving a temporary
copy of examples/counter (run.json project_dir/run_dir rewritten), so it never
modifies the repository's example sources and never touches port 8765.  At the
end it also smoke-loads the live viewer URL (default http://127.0.0.1:8765/) to
make sure the shared web/ files load without page errors.

No repository files are modified by the test (only the temp dir + --shots).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from wavebridge.server import make_server  # noqa: E402

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

EDIT_LINE = "// wb-edit-test: edited in WaveBridge"
ORIG_COUNTER = os.path.join(ROOT, "examples", "counter", "rtl", "counter.v")


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def http_json(url: str, data=None, timeout: float = 15.0):
    headers = {}
    body = None
    method = "GET"
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def norm(s: str) -> str:
    return (s or "").replace("\r\n", "\n")


def token_sel(text: str, line=None, col=None) -> str:
    sel = f'#code-view .tok[data-text="{text}"]'
    if line is not None:
        sel = f'#code-view .code-line[data-line="{line}"] .tok[data-text="{text}"]'
    if col is not None:
        sel += f'[data-col="{col}"]'
    return sel


def active_line(page):
    return page.evaluate(
        """() => { const n = document.querySelector('#code-view .code-line.is-active');
                   return n ? Number(n.dataset.line) : null; }"""
    )


def toast_texts(page):
    return [t.strip() for t in page.locator("#toast-host .toast .toast-msg").all_inner_texts()]


def wait_toast(page, needle: str, timeout: int = 8000):
    page.wait_for_function(
        """(needle) => Array.from(document.querySelectorAll('#toast-host .toast .toast-msg'))
                          .some((n) => (n.textContent || '').includes(needle))""",
        arg=needle, timeout=timeout)


def modal_open(page):
    return page.evaluate(
        """() => { const m = document.querySelector('#trace-modal');
                   return !!m && !m.hidden && m.classList.contains('is-open'); }"""
    )


def wait_trace_ready(page, timeout: int = 8000):
    page.wait_for_function(
        """() => { const m = document.querySelector('#trace-modal');
                   if (!m || m.hidden) return false;
                   return !!document.querySelector('#trace-occ-list') || !!document.querySelector('#trace-occ-empty'); }""",
        timeout=timeout)


def wait_trace_closed(page, timeout: int = 5000):
    page.wait_for_function(
        """() => { const m = document.querySelector('#trace-modal');
                   return !m || m.hidden; }""", timeout=timeout)


def add_signal(page, path: str):
    page.locator(f'#wave-labels .wave-row[data-path="{path}"]').wait_for(timeout=5000)


def open_counter(page):
    """Double-click hierarchy instance tb.dut → opens rtl/counter.v and flashes."""
    page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').first.dblclick()
    page.wait_for_function(
        """() => { const s = window.__wavebridge.app.source;
                   return s && s.activeFile === 'rtl/counter.v'
                          && !!document.querySelector('#code-view .code-line .tok'); }""",
        timeout=15000)
    page.wait_for_function(
        """() => { const n = document.querySelector('#code-view .code-line.is-active'); return !!n; }""",
        timeout=6000)


def open_tb(page):
    """Open tb/tb.v via the 源文件 ▾ picker (not currently tabbed)."""
    page.locator("#btn-source-files").click()
    item = page.locator('.context-menu .ctx-item[data-cmd="src-file-tb/tb.v"]')
    item.wait_for(timeout=4000)
    item.click()
    page.wait_for_function(
        """() => { const s = window.__wavebridge.app.source;
                   return s && s.activeFile === 'tb/tb.v'
                          && !!document.querySelector('#code-view .code-line .tok'); }""",
        timeout=12000)
    page.wait_for_timeout(150)


def wait_editor_visible(page, want=True, timeout=4000):
    page.wait_for_function(
        """(want) => { const ta = document.querySelector('#code-editor');
                       if (!ta) return false;
                       const r = ta.getBoundingClientRect();
                       const vis = r.width > 0 && r.height > 0 && !document.querySelector('#code-editor-wrap').hidden;
                       return vis === want; }""",
        arg=want, timeout=timeout)


def wait_render_visible(page, timeout=6000):
    page.wait_for_function(
        """() => { const cv = document.querySelector('#code-view');
                   const ta = document.querySelector('#code-editor');
                   const r = cv.getBoundingClientRect();
                   return !cv.hidden && r.width > 0 && r.height > 0 && !!ta && document.querySelector('#code-editor-wrap').hidden; }""",
        timeout=timeout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default=os.path.join(ROOT, "docs", "screenshots"))
    ap.add_argument("--report", default=os.path.join(ROOT, "tests", "e2e_v07_source_report.json"))
    ap.add_argument("--live-url", default="http://127.0.0.1:8765/")
    ap.add_argument("--no-live", action="store_true", help="skip the live 8765 smoke check")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.shots, exist_ok=True)

    results = []

    def check(name: str, cond, detail: str = ""):
        ok = bool(cond)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:500]})
        if ok:
            print(f"PASS  {name}")
        else:
            print(f"FAIL  {name}  [{str(detail)[:300]}]")
        return ok

    # ------------------------------------------------------------------ temp project
    tmp_root = tempfile.mkdtemp(prefix="wb-v07-source-")
    proj = os.path.join(tmp_root, "counter")
    run_dir = os.path.join(proj, "runs", "demo")
    srv = None
    srv_thread = None
    try:
        os.makedirs(os.path.join(proj, "runs"), exist_ok=True)
        shutil.copytree(os.path.join(ROOT, "examples", "counter", "rtl"), os.path.join(proj, "rtl"))
        shutil.copytree(os.path.join(ROOT, "examples", "counter", "tb"), os.path.join(proj, "tb"))
        shutil.copy2(os.path.join(ROOT, "examples", "counter", "wavebridge.json"), os.path.join(proj, "wavebridge.json"))
        shutil.copytree(os.path.join(ROOT, "examples", "counter", "runs", "demo"), run_dir)
        rj_path = os.path.join(run_dir, "run.json")
        with open(rj_path, "r", encoding="utf-8") as fh:
            rj = json.load(fh)
        rj["project_dir"] = proj
        rj["run_dir"] = run_dir
        with open(rj_path, "w", encoding="utf-8") as fh:
            json.dump(rj, fh, ensure_ascii=False, indent=2)

        srv = make_server(run_dir, port=0)
        port = srv.server_address[1]
        srv_thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        srv_thread.start()
        base = f"http://127.0.0.1:{port}"
        counter_path = os.path.join(proj, "rtl", "counter.v")
        tb_path = os.path.join(proj, "tb", "tb.v")
        with open(counter_path, "r", encoding="utf-8") as fh:
            orig_text = fh.read()
        with open(tb_path, "r", encoding="utf-8") as fh:
            tb_orig = fh.read()

        # API baselines (editing tests compare against these)
        code0 = http_json(f"{base}/api/code?file=rtl/counter.v")
        idx0 = http_json(f"{base}/api/source-index?file=rtl/counter.v")
        trace_q0 = http_json(f"{base}/api/trace?text=q&file=rtl/counter.v&line=16&col=28")
        trace_rst0 = http_json(f"{base}/api/trace?text=rst_n&file=rtl/counter.v&line=12&col=28")
        trace_clk0 = http_json(f"{base}/api/trace?text=clk&file=tb/tb.v&line=26&col=9")
        print(f"[tmp] project={proj}  server={base}  orig_lines={len(orig_text.splitlines())} "
              f"tokens={len(idx0.get('tokens', []))} q_occ={len(trace_q0['occurrences'])} "
              f"rst_occ={len(trace_rst0['occurrences'])} clk_occ={len(trace_clk0['occurrences'])}")

        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                        args=["--force-device-scale-factor=1", "--hide-scrollbars"])
            ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
            page = ctx.new_page()
            page_errors = []
            console_errors = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            section = "boot"

            def section_head(name):
                nonlocal section
                section = name
                print(f"\n--- {name} ---")

            try:
                # ================================================================
                section_head("A. boot / edit entry")
                page.goto(base + "/", wait_until="domcontentloaded")
                page.wait_for_function(
                    """() => window.__wavebridge && !!window.__wavebridge.app.session
                             && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                    timeout=25000)
                page.wait_for_timeout(300)

                check("boot: source panel starts in on-demand empty state (#code-empty visible, no tabs)",
                      page.locator("#code-empty").is_visible() and page.locator("#source-tabs .source-tab").count() == 0,
                      f"empty={page.locator('#code-empty').is_visible()} tabs={page.locator('#source-tabs .source-tab').count()}")
                check("edit entry: #btn-source-edit exists and is DISABLED while no file is open",
                      page.locator("#btn-source-edit").count() == 1 and page.locator("#btn-source-edit").is_disabled(),
                      f"count={page.locator('#btn-source-edit').count()} disabled={page.locator('#btn-source-edit').is_disabled()}")
                check("edit entry: 保存 / 取消 / 未保存 marker / editor textarea are hidden at boot",
                      page.locator("#btn-source-save").is_hidden() and page.locator("#btn-source-cancel").is_hidden()
                      and page.locator("#source-dirty").is_hidden() and page.locator("#code-editor").is_hidden(),
                      f"save={page.locator('#btn-source-save').is_visible()} cancel={page.locator('#btn-source-cancel').is_visible()} "
                      f"dirty={page.locator('#source-dirty').is_visible()} ta={page.locator('#code-editor').is_visible()}")
                check("trace modal skeleton exists (#trace-modal[role=dialog][aria-modal=true], hidden at boot)",
                      page.evaluate("""() => { const m = document.querySelector('#trace-modal');
                            return !!m && m.hidden && m.getAttribute('role') === 'dialog'
                                   && m.getAttribute('aria-modal') === 'true'
                                   && !!document.querySelector('#trace-title')
                                   && !!document.querySelector('#trace-body'); }"""))
                check("help modal documents double-click = trace and source editing",
                      page.evaluate("""() => { const t = document.querySelector('#help-modal').innerText || '';
                            return t.includes('双击信号 token') && (t.includes('代码追踪') || t.includes('信号追踪'))
                                   && t.includes('编辑源码') && t.includes('Ctrl'); }"""))

                # ================================================================
                section_head("B. open counter.v from hierarchy → edit entry enabled")
                open_counter(page)
                page.wait_for_timeout(200)
                check("hierarchy double-click tb.dut opens rtl/counter.v with tokens rendered",
                      page.evaluate("() => window.__wavebridge.app.source.activeFile") == "rtl/counter.v"
                      and page.locator("#code-view .tok").count() == 39,
                      f"file={page.evaluate('() => window.__wavebridge.app.source.activeFile')} toks={page.locator('#code-view .tok').count()}")
                check("edit entry: 编辑 is enabled once a file is open; 保存/取消 still hidden",
                      page.locator("#btn-source-edit").is_enabled() and page.locator("#btn-source-edit").is_visible()
                      and page.locator("#btn-source-save").is_hidden() and page.locator("#btn-source-cancel").is_hidden())
                check("来源实例框已移除（只保留源码工具栏）",
                      page.evaluate("() => document.querySelector('#src-context') === null")
                      and page.evaluate("() => window.__wavebridge.app.source.instancePath") == "tb.dut",
                      page.evaluate("() => ({ctx: !!document.querySelector('#src-context'), instancePath: window.__wavebridge.app.source.instancePath})"))
                v35_meta = page.evaluate("""() => ({ path: (document.getElementById('source-path') || {}).textContent || '',
                    pathHidden: (document.getElementById('source-path') || {}).hidden,
                    inTitle: !!document.querySelector('#source-panel .panel-title #source-path'),
                    metaRow: !!document.getElementById('source-meta'),
                    tokCount: document.querySelectorAll('#code-view .tok').length })""")
                check("source path is shown in the panel title row (#source-path = rtl/counter.v); the old #source-meta row and its token counter are gone; 58 lines rendered as 59 .code-line rows, 39 .tok",
                      page.locator("#code-view .code-line").count() == len(orig_text.split("\n"))
                      and v35_meta["path"] == "rtl/counter.v" and v35_meta["pathHidden"] is False
                      and v35_meta["inTitle"] and v35_meta["metaRow"] is False and v35_meta["tokCount"] == 39,
                      f"lines={page.locator('#code-view .code-line').count()} v35={v35_meta!r}")

                # ================================================================
                # v0.29.0: screenshots 49 / 50 documented the OLD v0.7 全部出处 modal,
                # now only reachable via Shift+double-click / tokens without an assignment.
                # The current signal trace is covered by tests/e2e_v29_features.py.
                if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") == "1":
                    section_head("B2. documentation screenshots 49 / 50 on the CLEAN (unedited) project")
                    # Taken before any edit so the documented line numbers match the repo's
                    # examples/counter: q decl rtl/counter.v:16, clk decls tb/tb.v:12 + rtl/counter.v:11.
                    def dismiss_toasts():
                        try:
                            page.evaluate("() => document.querySelectorAll('#toast-host .toast .toast-x').forEach(b => b.click())")
                            page.wait_for_timeout(260)
                        except Exception:
                            pass

                    page.locator(token_sel("q", 16, 28)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(250)
                    dismiss_toasts()
                    page.screenshot(path=os.path.join(args.shots, "49-code-trace.png"))
                    shot49 = os.path.join(args.shots, "49-code-trace.png")
                    check("screenshot 49-code-trace.png saved (baseline q trace: 26 occurrences, decl rtl/counter.v:16, 3 signals)",
                          os.path.exists(shot49) and os.path.getsize(shot49) > 30000
                          and page.evaluate("""() => { const n = document.querySelector('#trace-occ-list .trace-occ'); return n && n.dataset.line === '16' && n.dataset.role === 'decl'; }"""),
                          os.path.getsize(shot49) if os.path.exists(shot49) else "missing")
                    page.keyboard.press("Escape")
                    wait_trace_closed(page)

                    open_tb(page)
                    page.wait_for_timeout(250)
                    page.locator(token_sel("clk", 26, 9)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(250)
                    dismiss_toasts()
                    page.screenshot(path=os.path.join(args.shots, "50-code-trace-multi.png"))
                    shot50 = os.path.join(args.shots, "50-code-trace-multi.png")
                    check("screenshot 50-code-trace-multi.png saved (baseline cross-file clk trace: 17 occurrences in tb.v + counter.v)",
                          os.path.exists(shot50) and os.path.getsize(shot50) > 30000
                          and page.evaluate("""() => { const occ = Array.from(document.querySelectorAll('#trace-occ-list .trace-occ')); return occ.length === 17 && new Set(occ.map(n => n.dataset.file)).size === 2; }"""),
                          os.path.getsize(shot50) if os.path.exists(shot50) else "missing")
                    page.keyboard.press("Escape")
                    wait_trace_closed(page)
                    # back to rtl/counter.v for the editing section (click the existing tab)
                    page.locator('#source-tabs .source-tab[data-file="rtl/counter.v"]').click()
                    page.wait_for_function(
                        """() => { const s = window.__wavebridge.app.source;
                                   return s.activeFile === 'rtl/counter.v' && !!document.querySelector('#code-view .code-line .tok'); }""",
                        timeout=8000)
                    page.wait_for_timeout(200)

                # v0.29.0: the legacy B2 block above is skipped by default; open the
                # counter tab for section C (it used to be done at the end of B2).
                if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") != "1":
                    page.evaluate("() => window.__wavebridge.app.source.showFile('rtl/counter.v')")
                    page.wait_for_function(
                        """() => { const s = window.__wavebridge.app.source;
                                   return s.activeFile === 'rtl/counter.v' && !!document.querySelector('#code-view .code-line .tok'); }""",
                        timeout=8000)
                    page.wait_for_timeout(250)

                # ================================================================
                section_head("C. edit mode → dirty → shortcuts → Ctrl+S save")
                page.locator("#btn-source-edit").click()
                wait_editor_visible(page, True)
                ta_val = page.locator("#code-editor").input_value()
                check("edit mode: #code-editor textarea replaces the highlighted view (value == /api/code text)",
                      norm(ta_val) == norm(orig_text) and page.locator("#code-view").is_hidden()
                      and page.locator("#code-view .code-line:visible").count() == 0,
                      f"len={len(ta_val)} orig={len(orig_text)} codeViewHidden={page.locator('#code-view').is_hidden()}")
                check("edit mode: 保存 + 取消 visible, 编辑 hidden, dirty marker hidden; gutter shows 59 line numbers",
                      page.locator("#btn-source-save").is_visible() and page.locator("#btn-source-save").is_enabled()
                      and page.locator("#btn-source-cancel").is_visible()
                      and page.locator("#btn-source-edit").is_hidden() and page.locator("#source-dirty").is_hidden()
                      and page.evaluate("""() => (document.querySelector('#code-editor-ln-inner').textContent || '').split('\\n').length""") == 59,
                      f"ln={page.evaluate('() => (document.querySelector(\"#code-editor-ln-inner\").textContent || \"\").split(\"\\\\n\").length')}")
                check("edit mode: app.source.editing == true, dirty == false, textarea focused",
                      page.evaluate("() => { const s = window.__wavebridge.app.source; return s.editing === true && s.dirty === false; }")
                      and page.evaluate("() => document.activeElement && document.activeElement.id === 'code-editor'"),
                      page.evaluate("() => ({a: document.activeElement && document.activeElement.id, e: window.__wavebridge.app.source.editing})"))

                # append a new comment line at the end (line-preserving edit first;
                # a line-shifting edit is exercised separately after the reload)
                page.keyboard.press("Control+End")
                page.keyboard.press("Enter")
                page.keyboard.type(EDIT_LINE)
                page.wait_for_timeout(120)
                edited_text = page.locator("#code-editor").input_value()
                check("typing: textarea value gets the appended comment line at the end (original text intact)",
                      edited_text == orig_text + "\n" + EDIT_LINE,
                      f"tail={edited_text[-60:]!r}")
                check("typing: dirty marker (#source-dirty) visible, 保存 gets .is-dirty, gutter grows to 60 lines",
                      page.locator("#source-dirty").is_visible() and "未保存" in page.locator("#source-dirty").inner_text()
                      and page.evaluate("() => document.querySelector('#btn-source-save').classList.contains('is-dirty')")
                      and page.evaluate("() => window.__wavebridge.app.source.dirty === true")
                      and page.evaluate("""() => (document.querySelector('#code-editor-ln-inner').textContent || '').split('\\n').length""") == 60,
                      f"dirty={page.locator('#source-dirty').is_visible()} count={page.evaluate('() => (document.querySelector(\"#code-editor-ln-inner\").textContent || \"\").split(\"\\\\n\").length')}")

                # screenshot 48: edit mode with unsaved changes (scroll the textarea
                # back to the top so the module header is visible behind the gutter)
                page.evaluate("""() => { const ta = document.querySelector('#code-editor');
                                         ta.scrollTop = 0; ta.dispatchEvent(new Event('scroll')); }""")
                page.wait_for_timeout(150)
                page.locator("#source-panel").scroll_into_view_if_needed()
                page.screenshot(path=os.path.join(args.shots, "48-source-edit.png"))
                check("screenshot 48-source-edit.png saved (1600x960)",
                      os.path.exists(os.path.join(args.shots, "48-source-edit.png"))
                      and os.path.getsize(os.path.join(args.shots, "48-source-edit.png")) > 20000,
                      os.path.getsize(os.path.join(args.shots, "48-source-edit.png")) if os.path.exists(os.path.join(args.shots, "48-source-edit.png")) else "missing")

                # global single-key shortcuts must be inert while typing in the textarea
                page.keyboard.type("fl?")
                page.wait_for_timeout(150)
                typed = page.locator("#code-editor").input_value()
                check("shortcuts: f / l / ? are typed into the textarea — no fit, no log drawer, no help modal",
                      "fl?" in typed and page.evaluate("() => document.querySelector('#help-modal').hidden")
                      and page.evaluate("() => document.querySelector('#log-drawer').hidden")
                      and page.evaluate("() => document.activeElement.id === 'code-editor'"),
                      f"has={('fl?' in typed)} help={page.evaluate('() => document.querySelector(\"#help-modal\").hidden')} "
                      f"log={page.evaluate('() => document.querySelector(\"#log-drawer\").hidden')}")
                page.keyboard.press("Backspace")
                page.keyboard.press("Backspace")
                page.keyboard.press("Backspace")
                edited_text = page.locator("#code-editor").input_value()
                check("shortcuts: backspacing restores the clean edited text (appended comment line only)",
                      edited_text == orig_text + "\n" + EDIT_LINE and page.locator("#source-dirty").is_visible(),
                      f"tail={edited_text[-50:]!r}")

                # Ctrl+S saves
                page.keyboard.press("Control+s")
                wait_toast(page, "已保存")
                wait_render_visible(page)
                page.wait_for_function(
                    """() => { const s = window.__wavebridge.app.source;
                               return s.editing === false && !document.querySelector('#code-editor').offsetParent; }""",
                    timeout=6000)
                toasts = toast_texts(page)
                saved_toast = next((t for t in toasts if "已保存" in t), "")
                exp_lines = len(edited_text.splitlines())
                exp_bytes = len(edited_text.encode("utf-8"))
                exp_size = f"{exp_bytes} B" if exp_bytes < 1024 else f"{exp_bytes / 1024:.1f} KB"
                check("Ctrl+S: success toast '已保存 rtl/counter.v（59 行，1.6 KB）'",
                      f"已保存 rtl/counter.v（{exp_lines} 行，{exp_size}）" in saved_toast,
                      f"toasts={toasts} expected_lines={exp_lines} expected_size={exp_size}")
                page.wait_for_timeout(300)
                check("save: edit mode left — .code-line view is back, 编辑 visible+enabled, 保存/取消/dirty hidden",
                      page.locator("#code-view .code-line").count() == len(edited_text.split("\n"))
                      and page.locator("#btn-source-edit").is_visible() and page.locator("#btn-source-edit").is_enabled()
                      and page.locator("#btn-source-save").is_hidden() and page.locator("#btn-source-cancel").is_hidden()
                      and page.locator("#source-dirty").is_hidden(),
                      f"lines={page.locator('#code-view .code-line').count()} editVis={page.locator('#btn-source-edit').is_visible()}")
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_text = fh.read()
                api_code = http_json(f"{base}/api/code?file=rtl/counter.v")
                check("save: temp disk file + GET /api/code contain the edited text (comment line at end)",
                      norm(disk_text) == norm(edited_text) and norm(api_code.get("text", "")) == norm(edited_text),
                      f"disk_eq={norm(disk_text) == norm(edited_text)} api_eq={norm(api_code.get('text', '')) == norm(edited_text)}")
                src_state = page.evaluate(
                    """() => { const s = window.__wavebridge.app.source; const e = s.cache.get('rtl/counter.v') || {};
                               return { text: e.text || '', tokens: (e.tokens || []).length, loaded: !!e.loaded,
                                        editing: s.editing, dirty: s.dirty,
                                        chipExists: !!document.querySelector('#src-context'),
                                        instancePath: s.instancePath,
                                        path: (document.getElementById('source-path') || {}).textContent || '',
                                        metaRow: !!document.getElementById('source-meta'),
                                        domTok: document.querySelectorAll('#code-view .tok').length }; }"""
                )
                idx_after = http_json(f"{base}/api/source-index?file=rtl/counter.v")
                check("save: cache refreshed from server — tokens rebuilt (39), 39 .tok spans, path still rtl/counter.v in the title row (no #source-meta row / token counter)",
                      src_state["tokens"] == 39 and src_state["domTok"] == 39 and src_state["loaded"]
                      and norm(src_state["text"]) == norm(edited_text)
                      and len(idx_after.get("tokens", [])) == 39 and src_state["path"] == "rtl/counter.v" and src_state["metaRow"] is False,
                      f"tokens={src_state['tokens']} dom={src_state['domTok']} api={len(idx_after.get('tokens', []))} path={src_state['path']!r}")
                check("save: 来源实例框已移除，instancePath 保留为 'tb.dut'（保存后不丢失）",
                      src_state["chipExists"] is False
                      and src_state["instancePath"] == "tb.dut"
                      and page.evaluate("() => window.__wavebridge.app.source.activeFile") == "rtl/counter.v",
                      f"ctxExists={src_state['chipExists']} instancePath={src_state['instancePath']!r}")
                check("save: app.source.editing == false, dirty == false after save",
                      src_state["editing"] is False and src_state["dirty"] is False)

                # v0.29.0: old v0.7 全部出处 modal check after save — gated (legacy trace UI).
                if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") == "1":
                    # trace still works right after the save (index/tokens rebuilt)
                    page.locator(token_sel("q", 16, 28)).first.dblclick()
                    wait_trace_ready(page)
                    occ_after = page.evaluate("() => window.__wavebridge.app.source._trace.occurrences.length")
                    trace_after = http_json(f"{base}/api/trace?text=q&file=rtl/counter.v&line=16&col=28")
                    check("save → trace still works: double-click q (still at line 16, line-preserving edit) lists 26 occurrences + 3 signals",
                          occ_after == 26 and len(trace_after["occurrences"]) == 26 and len(trace_after["signals"]) == 3,
                          f"modal_occ={occ_after} api_occ={len(trace_after['occurrences'])} api_sig={len(trace_after['signals'])}")
                    check("save → trace: declaration occurrence is rtl/counter.v:16 (role decl)",
                          trace_after["occurrences"][0]["role"] == "decl" and trace_after["occurrences"][0]["line"] == 16,
                          f"first={trace_after['occurrences'][0]['line']}/{trace_after['occurrences'][0]['role']}")
                    page.keyboard.press("Escape")
                    wait_trace_closed(page)

                # ================================================================
                section_head("D. reload → persisted edit; cancel (button + Esc); save failure + retry")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_function(
                    """() => window.__wavebridge && !!window.__wavebridge.app.session
                             && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                    timeout=25000)
                page.wait_for_timeout(350)
                check("reload: source panel is on-demand empty again (#code-empty visible, 0 tabs) — persisted wave view may restore rows",
                      page.locator("#code-empty").is_visible() and page.locator("#source-tabs .source-tab").count() == 0
                      and page.locator("#btn-source-edit").is_disabled())
                open_counter(page)
                page.wait_for_timeout(250)
                rendered_text = page.locator("#code-view").inner_text()
                check("reload → open tb.dut: the saved edit is rendered (comment line present, 60 .code-line rows)",
                      EDIT_LINE in rendered_text and page.locator("#code-view .code-line").count() == len(edited_text.split("\n"))
                      and page.locator("#code-view .tok").count() == 39,
                      f"hasComment={EDIT_LINE in rendered_text} lines={page.locator('#code-view .code-line').count()}")
                check("reload → open tb.dut: 来源实例框已移除，实例上下文与 编辑 按钮仍在",
                      page.evaluate("""() => { const s = window.__wavebridge.app.source;
                            return document.querySelector('#src-context') === null && s.instancePath === 'tb.dut'; }""")
                      and page.locator("#btn-source-edit").is_enabled())

                # --- cancel via button: Tab inserts 2 spaces, then 取消 discards ---
                page.locator("#btn-source-edit").click()
                wait_editor_visible(page, True)
                page.keyboard.press("Control+End")
                page.keyboard.press("Enter")
                page.keyboard.press("Tab")
                page.keyboard.type("// CANCEL-ME")
                tab_val = page.locator("#code-editor").input_value()
                check("cancel flow: Tab inserts two spaces (not focus change) and text becomes dirty",
                      tab_val.endswith("\n  // CANCEL-ME") and page.locator("#source-dirty").is_visible()
                      and page.evaluate("() => document.activeElement.id === 'code-editor'"),
                      f"tail={tab_val[-24:]!r}")
                page.locator("#btn-source-cancel").click()
                wait_render_visible(page)
                wait_toast(page, "已取消编辑")
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_after_cancel = fh.read()
                check("取消: edit mode exits, rendered text has no CANCEL-ME, disk unchanged, toast '已取消编辑'",
                      "CANCEL-ME" not in page.locator("#code-view").inner_text()
                      and norm(disk_after_cancel) == norm(edited_text) and "CANCEL-ME" not in disk_after_cancel
                      and page.locator("#btn-source-edit").is_enabled() and page.locator("#source-dirty").is_hidden()
                      and any("已取消编辑" in t for t in toast_texts(page)),
                      f"toasts={toast_texts(page)} disk_eq={norm(disk_after_cancel) == norm(edited_text)}")
                check("取消: editor textarea is cleared and hidden; 39 tokens re-rendered",
                      page.locator("#code-editor").input_value() == "" and page.locator("#code-editor").is_hidden()
                      and page.locator("#code-view .tok").count() == 39)

                # --- cancel via Esc ---
                page.locator("#btn-source-edit").click()
                wait_editor_visible(page, True)
                page.keyboard.press("Control+End")
                page.keyboard.type("\n// ESC-ME")
                check("Esc flow: edit is dirty before pressing Escape",
                      page.locator("#source-dirty").is_visible()
                      and "ESC-ME" in page.locator("#code-editor").input_value())
                page.keyboard.press("Escape")
                wait_render_visible(page)
                wait_toast(page, "已取消编辑")
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_after_esc = fh.read()
                check("Esc: cancels the edit (no ESC-ME in source or on disk), editor hidden, 编辑 back",
                      "ESC-ME" not in page.locator("#code-view").inner_text()
                      and norm(disk_after_esc) == norm(edited_text)
                      and page.locator("#code-editor").is_hidden() and page.locator("#btn-source-edit").is_visible()
                      and page.locator("#help-modal").is_hidden(),   # Esc must not leak to the global handler
                      f"visible_edit={page.locator('#btn-source-edit').is_visible()} helpHidden={page.locator('#help-modal').is_hidden()}")

                # --- save failure via route interception (HTTP 500) → keep editing + text ---
                def fail_save(route):
                    route.fulfill(status=500, content_type="application/json",
                                  body=json.dumps({"ok": False, "error": "模拟保存失败（e2e）"}))

                page.route("**/api/code/save", fail_save)
                page.locator("#btn-source-edit").click()
                wait_editor_visible(page, True)
                page.keyboard.press("Control+End")
                page.keyboard.type("\n// FAIL-ME")
                fail_text = page.locator("#code-editor").input_value()
                page.locator("#btn-source-save").click()
                wait_toast(page, "保存失败")
                page.wait_for_timeout(300)
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_after_fail = fh.read()
                st = page.evaluate(
                    """() => { const s = window.__wavebridge.app.source; const ta = document.querySelector('#code-editor');
                               return { editing: s.editing, dirty: s.dirty, value: ta.value,
                                        taVis: ta.getBoundingClientRect().height > 0,
                                        dirtyVis: !document.querySelector('#source-dirty').hidden,
                                        saveText: document.querySelector('#btn-source-save').textContent,
                                        saveDisabled: document.querySelector('#btn-source-save').disabled,
                                        errToast: Array.from(document.querySelectorAll('#toast-host .toast.toast-error .toast-msg')).map(n => n.textContent) }; }"""
                )
                check("save failure (500): error toast '保存失败：…' and edit mode + unsaved text + dirty marker are KEPT",
                      st["editing"] is True and st["dirty"] is True and st["value"] == fail_text and st["taVis"]
                      and st["dirtyVis"] and st["saveDisabled"] is False and st["saveText"] == "保存"
                      and any("保存失败" in t for t in st["errToast"]),
                      json.dumps({k: st[k] for k in ("editing", "dirty", "taVis", "dirtyVis", "saveText", "saveDisabled", "errToast")}, ensure_ascii=False))
                check("save failure (500): disk file untouched (no FAIL-ME), textarea still focused content intact",
                      norm(disk_after_fail) == norm(edited_text) and "FAIL-ME" not in disk_after_fail and "FAIL-ME" in st["value"])
                page.unroute("**/api/code/save", fail_save)
                page.locator("#btn-source-save").click()
                wait_toast(page, "已保存")
                wait_render_visible(page)
                page.wait_for_timeout(350)
                fail_saved_text = fail_text + ""
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_after_retry = fh.read()
                check("save retry via 保存 button: succeeds — toast 已保存, rendered view back, disk contains FAIL-ME",
                      norm(disk_after_retry) == norm(fail_saved_text) and "FAIL-ME" in disk_after_retry
                      and page.locator("#code-editor").is_hidden()
                      and page.locator("#code-view .code-line").count() == len(fail_saved_text.split("\n"))
                      and page.locator("#btn-source-edit").is_visible() and page.locator("#btn-source-edit").is_enabled()
                      and any("已保存" in t for t in toast_texts(page)),
                      f"disk_eq={norm(disk_after_retry) == norm(fail_saved_text)} lines={page.locator('#code-view .code-line').count()}")
                page.wait_for_timeout(150)
                edited_text = fail_saved_text
                cur_counter_text = edited_text

                # ------------------------------------------------------------------
                # line-SHIFTING edit: prepend a comment line at the top.  The saved
                # index must be rebuilt from the new text (declarations shift by +1
                # line): 39 tokens, trace q = 26 occurrences with decl at line 17.
                # ------------------------------------------------------------------
                page.locator("#btn-source-edit").click()
                wait_editor_visible(page, True)
                page.keyboard.press("Control+Home")
                page.keyboard.type(EDIT_LINE + "\n")
                shifted_text = page.locator("#code-editor").input_value()
                page.wait_for_timeout(120)
                check("line-shift edit: comment prepended at the top → textarea = comment + original + appended lines",
                      shifted_text == EDIT_LINE + "\n" + orig_text + "\n" + EDIT_LINE + "\n// FAIL-ME",
                      f"head={shifted_text[:50]!r}")
                page.locator("#btn-source-save").click()
                wait_toast(page, "已保存")
                wait_render_visible(page)
                page.wait_for_timeout(450)
                with open(counter_path, "r", encoding="utf-8") as fh:
                    disk_shift = fh.read()
                shift_state = page.evaluate(
                    """() => { const s = window.__wavebridge.app.source; const e = s.cache.get('rtl/counter.v') || {};
                               return { tokens: (e.tokens || []).length, domTok: document.querySelectorAll('#code-view .tok').length,
                                        lines: document.querySelectorAll('#code-view .code-line').length,
                                        firstLine: (document.querySelector('#code-view .code-line') || {innerText:''}).innerText.trim(),
                                        editing: s.editing,
                                        path: (document.getElementById('source-path') || {}).textContent || '',
                                        metaRow: !!document.getElementById('source-meta') }; }"""
                )
                shift_idx = http_json(f"{base}/api/source-index?file=rtl/counter.v")
                shift_trace = http_json(f"{base}/api/trace?text=q&file=rtl/counter.v&line=17&col=28")
                check("line-shift save: disk + rendered text contain the prepended comment; 60 .code-line rows",
                      norm(disk_shift) == norm(shifted_text) and EDIT_LINE in shift_state["firstLine"]
                      and shift_state["lines"] == len(shifted_text.split("\n")) and shift_state["editing"] is False,
                      f"disk_eq={norm(disk_shift) == norm(shifted_text)} first={shift_state['firstLine'][:40]!r} lines={shift_state['lines']}")
                check("line-shift save: server rebuilt the index after the line shift — 39 tokens (cache/DOM/API); path still in the title row, no #source-meta row",
                      shift_state["tokens"] == 39 and shift_state["domTok"] == 39
                      and len(shift_idx.get("tokens", [])) == 39 and shift_state["path"] == "rtl/counter.v" and shift_state["metaRow"] is False,
                      f"cache={shift_state['tokens']} dom={shift_state['domTok']} api={len(shift_idx.get('tokens', []))} path={shift_state['path']!r}")
                # v0.29.0: old v0.7 trace-occurrence count after line shift — gated (legacy trace UI).
                if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") == "1":
                    check("line-shift save: trace q still returns 26 occurrences; declaration moved to rtl/counter.v:17 (was 16)",
                          len(shift_trace["occurrences"]) == 26 and shift_trace["occurrences"][0]["role"] == "decl"
                          and shift_trace["occurrences"][0]["line"] == 17 and len(shift_trace["signals"]) == 3,
                          f"occ={len(shift_trace['occurrences'])} first={shift_trace['occurrences'][0]['line']}/{shift_trace['occurrences'][0]['role']} sig={len(shift_trace['signals'])}")
                edited_text = shifted_text

                # reload after the line-shift save: rendered source must include the new
                # line numbers and every token must still be linked (39) → trace from
                # the freshly loaded page.
                page.reload(wait_until="domcontentloaded")
                page.wait_for_function(
                    """() => window.__wavebridge && !!window.__wavebridge.app.session
                             && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                    timeout=25000)
                page.wait_for_timeout(350)
                open_counter(page)
                page.wait_for_timeout(300)
                re_idx = page.evaluate(
                    """() => ({ toks: document.querySelectorAll('#code-view .tok').length,
                               lines: document.querySelectorAll('#code-view .code-line').length,
                               hasComment: (document.querySelector('#code-view .code-line') || {innerText:''}).innerText.includes('wb-edit-test') })"""
                )
                check("reload after line-shift save: counter.v renders 61 lines / 39 tokens, comment first line (index rebuilt from disk)",
                      re_idx["toks"] == 39 and re_idx["lines"] == len(shifted_text.split("\n")) and re_idx["hasComment"],
                      json.dumps(re_idx, ensure_ascii=False))

                # ================================================================
                # v0.29.0: sections E–I below exercised the OLD v0.7 全部出处 modal, which is
                # now only a fallback for tokens without any assignment (Shift+double-click).
                # The current signal trace is covered by tests/e2e_v29_features.py and
                # tests/test_v29_sigtrace.py; the old modal is gated behind this env var.
                if os.environ.get("WAVEBRIDGE_LEGACY_TRACE_E2E") == "1":
                    section_head("E. code tracing — q (26 occurrences, 3 signals, same file)")
                    page.evaluate("() => window.__wavebridge.app.source.closeTraceModal()") if modal_open(page) else None
                    occ_q = http_json(f"{base}/api/trace?text=q&file=rtl/counter.v&line=17&col=28")["occurrences"]
                    rows_before = page.locator("#wave-labels .wave-row").count()
                    page.locator(token_sel("q", 17, 28)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(200)
                    q_state = page.evaluate(
                        """() => { const m = document.querySelector('#trace-modal');
                                   const occ = Array.from(document.querySelectorAll('#trace-occ-list .trace-occ'));
                                   const sigs = Array.from(document.querySelectorAll('#trace-sig-list .trace-sig'));
                                   return { open: !m.hidden && m.classList.contains('is-open'),
                                            title: document.querySelector('#trace-title').textContent,
                                            sub: document.querySelector('#trace-sub').innerText,
                                            occCount: occ.length,
                                            first: occ[0] ? { file: occ[0].dataset.file, line: occ[0].dataset.line,
                                                              role: occ[0].dataset.role, kind: occ[0].dataset.kind,
                                                              text: occ[0].querySelector('.trace-occ-text').textContent,
                                                              roleText: occ[0].querySelector('.trace-role').textContent,
                                                              cur: occ[0].classList.contains('is-current') } : null,
                                            curCount: document.querySelectorAll('#trace-occ-list .trace-occ.is-current').length,
                                            curLine: (document.querySelector('#trace-occ-list .trace-occ.is-current') || {dataset:{}}).dataset.line || null,
                                            sigs: sigs.map(s => ({ path: s.dataset.path, id: s.dataset.id,
                                                                   add: s.querySelector('[data-add-path]').dataset.addPath,
                                                                   text: s.innerText.replace(/\\s+/g, ' ').trim() })),
                                            rows: document.querySelectorAll('#wave-labels .wave-row').length,
                                            candMenus: document.querySelectorAll('.candidate-menu, #candidate-menu').length,
                                            occListMaxH: (() => { const l = document.querySelector('#trace-occ-list'); return l ? getComputedStyle(l).overflowY : ''; })() }; }"""
                    )
                    check("double-click q: trace modal opens (role=dialog, .is-open) — NO candidate menu, NO waveform rows added",
                          q_state["open"] and q_state["rows"] == rows_before and q_state["candMenus"] == 0,
                          f"open={q_state['open']} rows={q_state['rows']} before={rows_before} cand={q_state['candMenus']}")
                    check("trace q: title '代码追踪 · q'; subtitle says 26 处出处 + 3 个波形信号",
                          q_state["title"] == "代码追踪 · q" and "26 处出处" in q_state["sub"] and "3 个波形信号" in q_state["sub"],
                          f"title={q_state['title']!r} sub={q_state['sub']!r}")
                    check("trace q: 26 occurrence rows listed, identical to /api/trace occurrences",
                          q_state["occCount"] == 26 and len(occ_q) == 26,
                          f"dom={q_state['occCount']} api={len(occ_q)}")
                    check("trace q: first row is rtl/counter.v:17 声明 (green badge, kind port, line text), marked 当前",
                          q_state["first"] and q_state["first"]["file"] == "rtl/counter.v" and q_state["first"]["line"] == "17"
                          and q_state["first"]["role"] == "decl" and q_state["first"]["roleText"] == "声明"
                          and q_state["first"]["kind"] == "port" and "output" in q_state["first"]["text"]
                          and q_state["first"]["cur"] is True and q_state["curCount"] == 1,
                          json.dumps(q_state["first"], ensure_ascii=False))
                    check("trace q: all 3 signals listed with add buttons (tb.dut.q / tb.u_small.q / tb.q, 8/4/8 bit, 声明 links)",
                          [s["path"] for s in q_state["sigs"]] == ["tb.dut.q", "tb.u_small.q", "tb.q"]
                          and all(s["add"] == s["path"] for s in q_state["sigs"])
                          and "8 bit" in q_state["sigs"][0]["text"] and "4 bit" in q_state["sigs"][1]["text"]
                          and "声明" in q_state["sigs"][0]["text"] and "rtl/counter.v:17" in q_state["sigs"][0]["text"],
                          json.dumps(q_state["sigs"], ensure_ascii=False))
                    check("trace q: occurrence list is scrollable (overflow-y auto) and rows carry data-file/line/col/role",
                          q_state["occListMaxH"] == "auto"
                          and page.evaluate("""() => { const n = document.querySelector('#trace-occ-list .trace-occ'); return ['file','line','col','role'].every(k => n.dataset[k] !== undefined); }"""))
                    # (screenshot 49 was captured from the clean baseline in section B2)

                    # page-level single-key shortcuts are inert while the trace dialog is open
                    page.keyboard.press("f")
                    page.keyboard.press("l")
                    page.keyboard.press("?")
                    page.wait_for_timeout(150)
                    swallowed = page.evaluate(
                        """() => ({ trace: !document.querySelector('#trace-modal').hidden,
                                   help: !document.querySelector('#help-modal').hidden,
                                   log: !document.querySelector('#log-drawer').hidden })"""
                    )
                    check("trace modal open: page shortcuts f / l / ? are swallowed (help + log stay closed, modal stays open)",
                          swallowed["trace"] and not swallowed["help"] and not swallowed["log"],
                          json.dumps(swallowed))

                    # keyboard: ArrowDown moves .is-active, ArrowUp back
                    page.keyboard.press("ArrowDown")
                    page.wait_for_timeout(80)
                    k1 = page.evaluate("""() => { const n = document.querySelector('#trace-occ-list .trace-occ.is-active'); return n ? Number(n.dataset.index) : -1; }""")
                    page.keyboard.press("ArrowUp")
                    page.wait_for_timeout(80)
                    k2 = page.evaluate("""() => { const n = document.querySelector('#trace-occ-list .trace-occ.is-active'); return n ? Number(n.dataset.index) : -1; }""")
                    check("trace keyboard: ArrowDown → active index 1, ArrowUp → back to 0",
                          k1 == 1 and k2 == 0, f"down={k1} up={k2}")

                    # add signals from modal (stays open)
                    page.locator('#trace-sig-list [data-add-path="tb.dut.q"]').click()
                    add_signal(page, "tb.dut.q")
                    page.wait_for_timeout(250)
                    add1 = page.evaluate(
                        """() => { const b = document.querySelector('#trace-sig-list [data-add-path="tb.dut.q"]');
                                   return { open: !document.querySelector('#trace-modal').hidden,
                                            act: b.querySelector('.trace-sig-act').textContent,
                                            pressed: b.getAttribute('aria-pressed'),
                                            cls: b.classList.contains('is-added'),
                                            rows: document.querySelectorAll('#wave-labels .wave-row').length,
                                            ids: window.__wavebridge.app.wave.ids().length }; }"""
                    )
                    check("trace q: click 添加 tb.dut.q → row added, modal stays open, button flips to 已在波形中 (aria-pressed=true)",
                          add1["rows"] == rows_before + 1 and add1["ids"] == rows_before + 1 and add1["open"]
                          and add1["act"] == "已在波形中" and add1["pressed"] == "true" and add1["cls"],
                          json.dumps(add1, ensure_ascii=False))
                    check("trace q: adding from the trace modal does NOT add the other instances (only the chosen one)",
                          page.locator("#wave-labels .wave-row[data-path='tb.u_small.q']").count() == 0
                          and page.locator("#wave-labels .wave-row[data-path='tb.dut.q']").count() == 1)
                    # clicking the (already added) signal row / button again only flashes, row count unchanged
                    page.locator('#trace-sig-list [data-add-path="tb.dut.q"]').click()
                    page.wait_for_timeout(250)
                    check("trace q: clicking an already-added signal keeps 1 row (flash only) and toast says 已在波形中",
                          page.locator("#wave-labels .wave-row[data-path='tb.dut.q']").count() == 1
                          and any("已在波形中" in t for t in toast_texts(page)),
                          f"rows={page.locator('#wave-labels .wave-row').count()} toasts={toast_texts(page)}")
                    # click the signal row text (not the button) adds another instance
                    page.locator('#trace-sig-list .trace-sig[data-path="tb.u_small.q"] .trace-sig-copy').click()  # copy button: no add
                    page.wait_for_timeout(150)
                    check("trace q: 复制 button copies path instead of adding a row",
                          page.locator("#wave-labels .wave-row").count() == rows_before + 1)
                    page.locator('#trace-sig-list .trace-sig[data-path="tb.u_small.q"] .trace-sig-width').click()
                    add_signal(page, "tb.u_small.q")
                    page.wait_for_timeout(250)
                    check("trace q: clicking the signal row itself (tb.u_small.q) also adds it; modal still open",
                          page.locator("#wave-labels .wave-row[data-path='tb.u_small.q']").count() == 1
                          and page.locator("#wave-labels .wave-row").count() == rows_before + 2 and modal_open(page),
                          f"rows={page.locator('#wave-labels .wave-row').count()} open={modal_open(page)}")

                    # click a 引用 occurrence (later line) → modal closes, source jumps to that line
                    use_occ = next(o for o in occ_q if o["role"] == "use" and o["line"] >= 30)
                    page.locator(f'#trace-occ-list .trace-occ[data-line="{use_occ["line"]}"][data-role="use"]').first.click()
                    wait_trace_closed(page)
                    page.wait_for_timeout(450)
                    check(f"trace q: click 引用 rtl/counter.v:{use_occ['line']} → modal closes, .code-line.is-active is line {use_occ['line']}, token flashes",
                          active_line(page) == use_occ["line"]
                          and page.locator(f'#code-view .code-line[data-line="{use_occ["line"]}"].is-active.is-flash').count() >= 1,
                          f"active={active_line(page)} expected={use_occ['line']} flash={page.locator('#code-view .code-line.is-flash').count()}")

                    # re-trace q at that line → 当前 marker is the use occurrence, not the decl
                    page.locator(token_sel("q", use_occ["line"], use_occ["col"])).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(180)
                    cur = page.evaluate(
                        """() => { const n = document.querySelector('#trace-occ-list .trace-occ.is-current');
                                   const a = document.querySelector('#trace-occ-list .trace-occ.is-active');
                                   return { line: n ? n.dataset.line : null, role: n ? n.dataset.role : null,
                                            badge: n ? (n.querySelector('.trace-cur') || {}).textContent : null,
                                            count: document.querySelectorAll('#trace-occ-list .trace-occ.is-current').length,
                                            activeIdx: a ? a.dataset.index : null,
                                            firstLine: document.querySelector('#trace-occ-list .trace-occ').dataset.line }; }"""
                    )
                    check(f"trace q at line {use_occ['line']}: 当前 badge sits on that use row (not on the declaration); only one .is-current",
                          cur["line"] == str(use_occ["line"]) and cur["role"] == "use" and cur["badge"] == "当前"
                          and cur["count"] == 1 and cur["firstLine"] == "17",
                          json.dumps(cur))
                    page.keyboard.press("Escape")
                    wait_trace_closed(page)
                    check("trace modal: Esc closes it and focus returns to the page (modal hidden, locked class removed)",
                          not modal_open(page) and page.evaluate("() => document.querySelector('#trace-modal').hidden"))

                    # ================================================================
                    section_head("F. code tracing — rst_n (12 occurrences) → add both instances; keyboard Enter")
                    # fresh trace (rtl/counter.v shifted +1 line after the prepended comment)
                    occ_rst = http_json(f"{base}/api/trace?text=rst_n&file=rtl/counter.v&line=13&col=28")["occurrences"]
                    rows_now = page.locator("#wave-labels .wave-row").count()
                    page.locator(token_sel("rst_n", 13, 28)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(200)
                    rst_state = page.evaluate(
                        """() => { const occ = Array.from(document.querySelectorAll('#trace-occ-list .trace-occ'));
                                   const sigs = Array.from(document.querySelectorAll('#trace-sig-list .trace-sig'));
                                   return { occ: occ.length, decl: occ[0].dataset.role, declLine: occ[0].dataset.line,
                                            cur: (document.querySelector('#trace-occ-list .trace-occ.is-current') || {dataset:{}}).dataset.line || null,
                                            sigs: sigs.map(s => s.dataset.path),
                                            rows: document.querySelectorAll('#wave-labels .wave-row').length,
                                            title: document.querySelector('#trace-title').textContent }; }"""
                    )
                    check("double-click rst_n (line 13, decl): trace lists 12 occurrences; first = 声明 line 13; 当前 on it; no rows auto-added",
                          rst_state["occ"] == len(occ_rst) == 12 and rst_state["decl"] == "decl" and rst_state["declLine"] == "13"
                          and rst_state["cur"] == "13" and rst_state["sigs"] == ["tb.dut.rst_n", "tb.u_small.rst_n", "tb.rst_n"]
                          and rst_state["rows"] == rows_now and rst_state["title"] == "代码追踪 · rst_n",
                          json.dumps(rst_state, ensure_ascii=False))
                    page.locator('#trace-sig-list [data-add-path="tb.dut.rst_n"]').click()
                    add_signal(page, "tb.dut.rst_n")
                    page.wait_for_timeout(200)
                    check("trace rst_n: 添加 tb.dut.rst_n → row added while modal stays open",
                          page.locator("#wave-labels .wave-row[data-path='tb.dut.rst_n']").count() == 1
                          and page.locator("#wave-labels .wave-row").count() == rows_now + 1 and modal_open(page))
                    page.locator('#trace-sig-list [data-add-path="tb.u_small.rst_n"]').click()
                    add_signal(page, "tb.u_small.rst_n")
                    page.wait_for_timeout(200)
                    check("trace rst_n: 添加 tb.u_small.rst_n → 2 rows added from one trace modal; still open; both buttons 已在波形中",
                          page.locator("#wave-labels .wave-row[data-path='tb.u_small.rst_n']").count() == 1
                          and page.locator("#wave-labels .wave-row").count() == rows_now + 2 and modal_open(page)
                          and page.evaluate("""() => Array.from(document.querySelectorAll('#trace-sig-list [data-add-path]'))
                                .filter(b => b.dataset.addPath.endsWith('rst_n') && b.dataset.addPath !== 'tb.rst_n')
                                .every(b => b.classList.contains('is-added') && b.querySelector('.trace-sig-act').textContent === '已在波形中')"""))
                    # keyboard: focus list item then Enter on index 1 → jumps to occurrence #2
                    page.locator('#trace-occ-list .trace-occ').nth(1).focus()
                    page.keyboard.press("Enter")
                    wait_trace_closed(page)
                    page.wait_for_timeout(450)
                    check(f"trace keyboard: Enter on occurrence #2 (line {occ_rst[1]['line']}) closes modal and jumps there (active line + .is-flash)",
                          active_line(page) == occ_rst[1]["line"]
                          and page.locator(f'#code-view .code-line[data-line="{occ_rst[1]["line"]}"].is-active.is-flash').count() >= 1,
                          f"active={active_line(page)} expected={occ_rst[1]['line']}")

                    # 跳到声明 inside the signal list: open trace on rst_n again → click src link
                    page.locator(token_sel("rst_n", 13, 28)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(150)
                    page.locator('#trace-sig-list .trace-sig[data-path="tb.dut.rst_n"] .trace-sig-src').click()
                    wait_trace_closed(page)
                    page.wait_for_timeout(450)
                    check("trace: 跳到声明 (signal src button) closes modal and jumps to its declaration line (rtl/counter.v:13)",
                          active_line(page) == 13 and page.locator('#code-view .code-line[data-line="13"].is-active.is-flash').count() >= 1,
                          f"active={active_line(page)}")

                    # ================================================================
                    section_head("G. cross-file trace — clk from tb/tb.v → rtl/counter.v declaration")
                    open_tb(page)
                    page.wait_for_timeout(200)
                    # NOTE: rtl/counter.v had a comment line prepended in section D, so
                    # its declarations shifted by +1 — take the expected lines from the
                    # live /api/trace response rather than hard-coding baseline numbers.
                    occ_clk = http_json(f"{base}/api/trace?text=clk&file=tb/tb.v&line=26&col=9")["occurrences"]
                    rtl_decl = next(o for o in occ_clk if o["file"] == "rtl/counter.v" and o["role"] == "decl")
                    tb_decl = next(o for o in occ_clk if o["file"] == "tb/tb.v" and o["role"] == "decl")
                    rtl_decl_line = rtl_decl["line"]
                    rows_before_clk = page.locator("#wave-labels .wave-row").count()
                    # double-click the `clk` in `.clk(clk)` on line 26, col 9 (first token)
                    page.locator(token_sel("clk", 26, 9)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(200)
                    clk_state = page.evaluate(
                        """() => { const occ = Array.from(document.querySelectorAll('#trace-occ-list .trace-occ'));
                                   return { open: !document.querySelector('#trace-modal').hidden,
                                            count: occ.length,
                                            files: [...new Set(occ.map(n => n.dataset.file))],
                                            decls: occ.filter(n => n.dataset.role === 'decl').map(n => n.dataset.file + ':' + n.dataset.line),
                                            cur: (document.querySelector('#trace-occ-list .trace-occ.is-current') || {dataset:{}}).dataset.file + ':' +
                                                 ((document.querySelector('#trace-occ-list .trace-occ.is-current') || {dataset:{}}).dataset.line || ''),
                                            sub: document.querySelector('#trace-sub').innerText,
                                            sigs: Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(s => s.dataset.path),
                                            rows: document.querySelectorAll('#wave-labels .wave-row').length }; }"""
                    )
                    check("cross-file clk: 17 occurrences spanning tb/tb.v + rtl/counter.v; both files' declarations marked 声明",
                          clk_state["open"] and clk_state["count"] == len(occ_clk) == 17
                          and clk_state["files"] == ["tb/tb.v", "rtl/counter.v"]
                          and sorted(clk_state["decls"]) == sorted([f"rtl/counter.v:{rtl_decl_line}", f"tb/tb.v:{tb_decl['line']}"])
                          and clk_state["rows"] == rows_before_clk,
                          json.dumps({k: clk_state[k] for k in ("count", "files", "decls", "cur", "rows")}, ensure_ascii=False) + f" expected_rtl={rtl_decl_line}")
                    check(f"cross-file clk: 当前 marker on the double-clicked tb/tb.v:26 use occurrence; first row is tb/tb.v:{tb_decl['line']} 声明 (decl-first ordering)",
                          clk_state["cur"] == "tb/tb.v:26"
                          and page.evaluate("""() => { const n = document.querySelector('#trace-occ-list .trace-occ'); return n.dataset.file + ':' + n.dataset.line + ':' + n.dataset.role; }""") == f"tb/tb.v:{tb_decl['line']}:decl",
                          f"cur={clk_state['cur']}")
                    check("cross-file clk: 3 signals (tb.clk, tb.dut.clk, tb.u_small.clk) with per-instance 声明 links",
                          clk_state["sigs"] == ["tb.clk", "tb.dut.clk", "tb.u_small.clk"], json.dumps(clk_state["sigs"]))
                    # (screenshot 50 was captured from the clean baseline in section B2)

                    # click the rtl/counter.v declaration occurrence → switches tab + active decl line
                    page.locator('#trace-occ-list .trace-occ[data-file="rtl/counter.v"][data-role="decl"]').first.click()
                    wait_trace_closed(page)
                    page.wait_for_function(
                        """() => window.__wavebridge.app.source.activeFile === 'rtl/counter.v'""", timeout=8000)
                    page.wait_for_timeout(500)
                    tab_state = page.evaluate(
                        """() => { const tabs = Array.from(document.querySelectorAll('#source-tabs .source-tab'));
                                   const ft = document.querySelector('#code-view .tok.is-flash');
                                   return { active: window.__wavebridge.app.source.activeFile,
                                            tabs: tabs.map(t => t.dataset.file + (t.classList.contains('is-active') ? '*' : '')),
                                            activeLine: (() => { const n = document.querySelector('#code-view .code-line.is-active'); return n ? Number(n.dataset.line) : null; })(),
                                            flash: document.querySelectorAll('#code-view .code-line.is-flash').length,
                                            flashTok: ft ? (ft.dataset.text || null) : null }; }"""
                    )
                    check(f"cross-file jump: clicking rtl/counter.v:{rtl_decl_line} 声明 switches to rtl/counter.v tab, active line {rtl_decl_line}, clk token flashes",
                          tab_state["active"] == "rtl/counter.v" and tab_state["activeLine"] == rtl_decl_line and tab_state["flash"] >= 1
                          and tab_state["flashTok"] == "clk"
                          and tab_state["tabs"] == ["rtl/counter.v*", "tb/tb.v"]
                          and page.locator(f'#code-view .code-line[data-line="{rtl_decl_line}"] .tok[data-text="clk"]').count() == 1,
                          json.dumps(tab_state, ensure_ascii=False) + f" expected_line={rtl_decl_line}")

                    # ================================================================
                    section_head("H. empty-signals state, loading state, backdrop close, error state")
                    # mock /api/trace to return zero signals → empty state message, occurrences still listed
                    def empty_signals(route):
                        resp = route.fetch()
                        data = resp.json()
                        data["signals"] = []
                        route.fulfill(status=200, content_type="application/json", body=json.dumps(data, ensure_ascii=False))

                    page.route("**/api/trace?**", empty_signals)
                    page.locator(token_sel("q", 17, 28)).first.dblclick()
                    wait_trace_ready(page)
                    page.wait_for_timeout(180)
                    empty_state = page.evaluate(
                        """() => { const e = document.querySelector('#trace-signals-empty');
                                   return { empty: !!e && e.offsetParent !== null, text: e ? e.innerText : '',
                                            occ: document.querySelectorAll('#trace-occ-list .trace-occ').length,
                                            addBtns: document.querySelectorAll('#trace-sig-list [data-add-path]').length,
                                            sigCount: document.querySelector('#trace-sig-count').textContent }; }"""
                    )
                    check("no mapped signals: 出处列表 still lists 26 rows; signal column shows empty-state hint (0 个 / no add buttons)",
                          empty_state["empty"] and "没有对应的波形信号" in empty_state["text"]
                          and empty_state["occ"] == 26 and empty_state["addBtns"] == 0 and empty_state["sigCount"] == "0 个",
                          json.dumps(empty_state, ensure_ascii=False))
                    page.unroute("**/api/trace?**", empty_signals)
                    page.keyboard.press("Escape")
                    wait_trace_closed(page)

                    # loading state: delay the JS-side trace call by 800ms and check the
                    # #trace-loading placeholder while the request is in flight.
                    page.evaluate(
                        """() => { const api = window.__wavebridge.app.source.api;
                                   window.__wbOrigTrace = api.traceToken.bind(api);
                                   api.traceToken = (...a) => new Promise((res, rej) => {
                                       setTimeout(() => window.__wbOrigTrace(...a).then(res, rej), 800); }); }"""
                    )
                    page.locator(token_sel("rst_n", 13, 28)).first.dblclick()
                    page.wait_for_selector("#trace-loading", timeout=3000)
                    loading = page.evaluate(
                        """() => { const n = document.querySelector('#trace-loading');
                                   return { text: n ? n.innerText : '', open: !document.querySelector('#trace-modal').hidden,
                                            title: document.querySelector('#trace-title').textContent }; }"""
                    )
                    check("loading: while /api/trace is in flight the modal shows '正在追踪…' (spinner + title 代码追踪 · rst_n)",
                          "正在追踪" in loading["text"] and "rst_n" in loading["text"] and loading["open"]
                          and loading["title"] == "代码追踪 · rst_n",
                          json.dumps(loading, ensure_ascii=False))
                    wait_trace_ready(page)
                    page.evaluate("() => { const api = window.__wavebridge.app.source.api; if (window.__wbOrigTrace) api.traceToken = window.__wbOrigTrace; delete window.__wbOrigTrace; }")
                    page.wait_for_timeout(150)
                    # backdrop click closes
                    page.mouse.click(6, 6)
                    wait_trace_closed(page)
                    check("backdrop click closes the trace modal", not modal_open(page))

                    # trace request error → inline error state, not a crash
                    def fail_trace(route):
                        route.fulfill(status=500, content_type="application/json",
                                      body=json.dumps({"ok": False, "error": "模拟追踪失败（e2e）"}))

                    page.route("**/api/trace?**", fail_trace)
                    page.locator(token_sel("q", 17, 28)).first.dblclick()
                    page.wait_for_selector("#trace-error", timeout=5000)
                    err_state = page.evaluate(
                        """() => { const n = document.querySelector('#trace-error');
                                   return { text: n ? n.innerText : '', open: !document.querySelector('#trace-modal').hidden }; }"""
                    )
                    check("trace error (500): modal stays open and shows inline error '代码追踪失败：…' (no page crash)",
                          "代码追踪失败" in err_state["text"] and "模拟追踪失败" in err_state["text"] and err_state["open"],
                          json.dumps(err_state, ensure_ascii=False))
                    page.unroute("**/api/trace?**", fail_trace)
                    page.locator("#trace-close").click()
                    wait_trace_closed(page)
                    check("trace modal: × close button closes it", not modal_open(page))

                    # Alt+double-click still opens the v0.6 candidate menu (escape hatch) and adds the picked signal
                    rows_alt = page.locator("#wave-labels .wave-row").count()
                    page.locator(token_sel("q", 17, 28)).first.dblclick(modifiers=["Alt"])
                    page.wait_for_selector(".candidate-menu, #candidate-menu, .cand-menu", timeout=4000)
                    cand = page.evaluate("""() => { const m = document.querySelector('.candidate-menu, #candidate-menu, .cand-menu');
                                const r = m ? m.getBoundingClientRect() : null;
                                return { visible: !!m && !!r && r.width > 0 && r.height > 0, text: m ? m.innerText : '',
                                         traceOpen: !document.querySelector('#trace-modal').hidden }; }""")
                    check("Alt+double-click token = v0.6 candidate menu escape hatch (does NOT open the trace modal)",
                          cand["visible"] and "q" in cand["text"] and ("tb.dut.q" in cand["text"] or "tb.q" in cand["text"])
                          and not cand["traceOpen"] and page.locator("#wave-labels .wave-row").count() == rows_alt,
                          json.dumps(cand, ensure_ascii=False))
                    # close candidate menu with Escape (do not pick; keep state simple)
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(200)

                    # ================================================================
                    section_head("I. console / page errors")
                    allowed = [c for c in console_errors
                               if ("Failed to load resource" in c and ("500" in c or "status of 500" in c))]
                    unexpected = [c for c in console_errors if c not in allowed]
                    check("no pageerror during the whole private-backend run", len(page_errors) == 0, json.dumps(page_errors[:3], ensure_ascii=False))
                    check("no unexpected console errors (only the deliberately mocked 500 save/trace resource errors)",
                          len(unexpected) == 0,
                          json.dumps({"unexpected": unexpected[:4], "allowed": allowed[:4]}, ensure_ascii=False))
            except Exception as exc:  # noqa: BLE001
                tb = traceback.format_exc()
                check(f"FATAL in section [{section}] — {type(exc).__name__}: {exc}", False, tb[-900:])
                print(tb)
                try:
                    page.screenshot(path=os.path.join(args.shots, "_v07_source_fatal.png"))
                except Exception:
                    pass
            finally:
                ctx.close()

            # ================================================================
            # I. live viewer smoke (8765) — verifies the shared web/ files boot
            if not args.no_live:
                print("\n--- J. live viewer smoke (shared web assets) ---")
                live_errors, live_console = [], []
                lctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
                lpage = lctx.new_page()
                lpage.on("pageerror", lambda e: live_errors.append(str(e)))
                lpage.on("console", lambda m: live_console.append(m.text) if m.type == "error" else None)
                try:
                    lpage.goto(args.live_url, wait_until="domcontentloaded", timeout=20000)
                    lpage.wait_for_function(
                        """() => window.__wavebridge && !!window.__wavebridge.app.session
                                 && document.querySelector('#app').getAttribute('aria-busy') === 'false'""",
                        timeout=25000)
                    lpage.wait_for_timeout(500)
                    live = lpage.evaluate(
                        """() => ({ edit: !!document.querySelector('#btn-source-edit'),
                                    editDisabled: (document.querySelector('#btn-source-edit') || {}).disabled,
                                    editor: !!document.querySelector('#code-editor'),
                                    trace: !!document.querySelector('#trace-modal') && document.querySelector('#trace-modal').hidden,
                                    hint: (document.querySelector('#source-panel .panel-hint') || {}).textContent || '',
                                    app: !!window.__wavebridge.app.source && !!window.__wavebridge.app.wave })"""
                    )
                    check("live 8765: page boots; edit button + editor + trace modal present; edit disabled before opening a file",
                          live["edit"] and live["editDisabled"] and live["editor"] and live["trace"] and live["app"]
                          and "追踪" in live["hint"],
                          json.dumps(live, ensure_ascii=False))
                    check("live 8765: no pageerror / no console errors on boot (shared app.js + index.html + style.css + source.js)",
                          len(live_errors) == 0 and len(live_console) == 0,
                          json.dumps({"page": live_errors[:3], "console": live_console[:3]}, ensure_ascii=False))
                except Exception as exc:  # noqa: BLE001
                    check(f"live 8765 smoke failed — {type(exc).__name__}: {exc}", False, traceback.format_exc()[-700:])
                finally:
                    lctx.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        check(f"FATAL setup — {type(exc).__name__}: {exc}", False, traceback.format_exc()[-900:])
        print(traceback.format_exc())
    finally:
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if srv_thread is not None:
            srv_thread.join(timeout=5)
        shutil.rmtree(tmp_root, ignore_errors=True)

    failed = [r for r in results if not r["ok"]]
    print(f"\n==== {len(results) - len(failed)}/{len(results)} checks passed ====")
    if failed:
        for r in failed:
            print("  FAILED:", r["name"], "::", r["detail"][:300])
    try:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump({"passed": len(results) - len(failed), "total": len(results), "results": results},
                      fh, ensure_ascii=False, indent=2)
        print("report:", args.report)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
