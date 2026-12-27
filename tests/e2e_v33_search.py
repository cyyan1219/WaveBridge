# -*- coding: utf-8 -*-
"""v0.33 E2E: in-file string search in the source panel + removal of the 来源实例 chip.

Run:  python tests/e2e_v33_search.py [--shots DIR] [--report FILE] [--headed] [--port N]

Checks:
  A. boot: #btn-source-find is a magnifier ICON button (tool-btn/hist-btn, svg,
   no text) placed right after #btn-source-forward; title mentions Ctrl+F
     (input / count / prev / next / case / close) exist, bar hidden by default;
     #src-context is gone from the DOM.
  B. open rtl/counter.v → 查找 opens the bar, focuses the input; typing q_next
     highlights all 5 hits with <mark class="src-hit"> (current = is-current),
     count '1 / 5', line text / 59 .code-line rows / 39 .tok spans unchanged
     (marks are injected INSIDE the token spans via text-node splitting).
  C. Enter / ↓ / ↑ / Shift+Enter wrap around; only .is-current is toggled on
     stepping (no re-render); the current hit is scrolled into view.
  D. case toggle: Q_NEXT matches 5 case-insensitively and 0 with Aa on;
     'Counter' matches 4 vs 0; a missing string shows 「无结果」 with 0 marks and
     no JS error; empty query hides the counter; prev/next disabled on 0 hits.
  E. a hit crossing token spans ('q_next = q') is wrapped as several adjacent
     marks sharing data-hit-index; count '1 / 1'; tokens keep _token / draggable.
  F. Esc / close button hide the bar, clear every mark and the query, leave
     the source untouched and trigger no save; Ctrl+F (non-edit) opens + focuses
     the box (idempotent, selects the existing query); Ctrl+F in edit mode is
     NOT stolen.
  G. lifecycle: switching files re-runs the same query on the new file (tb.v
     load_value 7 hits, counter.v 2), reload / edit-cancel / save re-apply the
     highlights, close-all → empty state → reopen re-applies.
  Z. zero page-level JS errors.

The test runs against a PRIVATE backend on an ephemeral port (default 8865)
serving a temporary copy of examples/counter, so it never modifies the
repository's example sources.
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
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v33_search_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
DEFAULT_PORT = 8865
PAGE_ERRORS: list[str] = []


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def wait_health(port, timeout=90):
    base = "http://127.0.0.1:%d/" % port
    for _ in range(int(timeout / 0.2)):
        try:
            with urllib.request.urlopen(base + "api/health", timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def http_json(url, timeout=15.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def start_viewer(run_dir, port, env):
    log = open(os.path.join(os.environ["TEMP"], "wb_e2e_v33_%d.log" % port), "wb")
    return subprocess.Popen([sys.executable, "-m", "wavebridge", "view", str(run_dir), "--port", str(port), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_viewer(proc):
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def make_counter_run(tmp: Path, name="counter") -> Path:
    src = ROOT / "examples" / "counter"
    dst = tmp / name
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp / ("run_" + name)
    run_dir.mkdir()
    shutil.copy2(src / "runs" / "demo" / "wave.vcd", run_dir / "wave.vcd")
    run = json.loads((src / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(dst)
    run["run_dir"] = str(run_dir)
    run["wave_file"] = "wave.vcd"
    run["waveform"] = "wave.vcd"
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


def wait_ready(page, timeout=90000):
    end = time.time() + timeout / 1000
    while time.time() < end:
        try:
            st = page.evaluate("""() => { const w=window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.session;
                return {sess: !!w, busy: document.querySelector('#app') ? document.querySelector('#app').getAttribute('aria-busy') : null}; }""")
        except Exception:
            page.wait_for_timeout(200)
            continue
        if st["sess"] and st["busy"] == "false":
            return st
        page.wait_for_timeout(150)
    return None


STATE_JS = """() => {
  const q = (s) => document.querySelector(s);
  const bar = q('#source-find'), inp = q('#source-find-input'), cnt = q('#source-find-count');
  const all = Array.from(document.querySelectorAll('#code-view mark.src-hit'));
  const cur = all.filter((m) => m.classList.contains('is-current'));
  const rect = (n) => { if (!n) return null; const r = n.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom}; };
  const sc = q('#code-scroll'), sr = sc ? sc.getBoundingClientRect() : null;
  return {
    barHidden: !bar || bar.hidden,
    barVisible: !!bar && !bar.hidden && bar.getBoundingClientRect().height >= 20,
    barRect: rect(bar),
    panelRect: rect(q('#source-panel')),
    inputRect: rect(inp),
    value: inp ? inp.value : null,
    count: cnt ? cnt.textContent : null,
    countHidden: cnt ? cnt.hidden : null,
    countCls: cnt ? cnt.className : null,
    marks: all.length,
    hitIdx: all.map((m) => m.dataset.hitIndex),
    hitLines: all.map((m) => Number(m.closest('.code-line').dataset.line)),
    hitTexts: all.map((m) => m.textContent),
    curMarks: cur.length,
    curIdx: Array.from(new Set(cur.map((m) => m.dataset.hitIndex))),
    curLines: Array.from(new Set(cur.map((m) => Number(m.closest('.code-line').dataset.line)))),
    curText: cur.map((m) => m.textContent),
    curJoined: cur.map((m) => m.textContent).join(''),
    curInView: cur.length ? cur.every((m) => { const r = m.getBoundingClientRect(); return sr && r.top >= sr.top - 1 && r.bottom <= sr.bottom + 1; }) : null,
    toks: document.querySelectorAll('#code-view .tok').length,
    lines: document.querySelectorAll('#code-view .code-line').length,
    activeFile: window.__wavebridge.app.source.activeFile,
    editing: window.__wavebridge.app.source.editing,
    dirty: window.__wavebridge.app.source.dirty,
    focused: document.activeElement ? document.activeElement.id : null,
    sel: inp ? [inp.selectionStart, inp.selectionEnd] : null,
    scrollTop: sc ? sc.scrollTop : null,
    prevDisabled: q('#source-find-prev').disabled,
    nextDisabled: q('#source-find-next').disabled,
    casePressed: q('#source-find-case').getAttribute('aria-pressed'),
    caseOn: q('#source-find-case').classList.contains('is-on'),
    btnExpanded: q('#btn-source-find').getAttribute('aria-expanded'),
    btnOn: q('#btn-source-find').classList.contains('is-on'),
    ctx: q('#src-context') === null,
  };
}"""


def state(page):
    return page.evaluate(STATE_JS)


def line_texts(page):
    return page.evaluate("() => Array.from(document.querySelectorAll('#code-view .lc')).map((n) => n.textContent)")


def wait_count(page, text, timeout=5000):
    page.wait_for_function(
        """(t) => { const c = document.querySelector('#source-find-count');
                    return !!c && !c.hidden && c.textContent === t; }""",
        arg=text, timeout=timeout)


def wait_marks(page, n, timeout=5000):
    page.wait_for_function(
        """(n) => document.querySelectorAll('#code-view mark.src-hit').length === n""",
        arg=n, timeout=timeout)


def wait_file(page, file, timeout=15000):
    page.wait_for_function(
        """(f) => { const s = window.__wavebridge.app.source;
                    return s && s.activeFile === f && !!document.querySelector('#code-view .code-line .tok'); }""",
        arg=file, timeout=timeout)
    page.wait_for_timeout(250)


def open_via_picker(page, file):
    page.locator("#btn-source-files").click()
    item = page.locator('.context-menu .ctx-item[data-cmd="src-file-%s"]' % file)
    item.wait_for(timeout=4000)
    item.click()
    wait_file(page, file)


def fill(page, text, expect_count=None, expect_marks=None):
    page.locator("#source-find-input").fill(text)
    if expect_count is not None:
        wait_count(page, expect_count)
    if expect_marks is not None:
        wait_marks(page, expect_marks)
    page.wait_for_timeout(80)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args()
    port = args.port
    shots = os.path.abspath(args.shots) if args.shots else ""
    if shots:
        os.makedirs(shots, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.report)) or ".", exist_ok=True)

    started = time.time()
    results, errors, console_errors, shot_files = [], [], [], []
    base = "http://127.0.0.1:%d" % port

    def check(name, ok, detail=""):
        ok = bool(ok)
        results.append({"name": name, "ok": ok, "detail": str(detail)[:1200]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:700]) if not ok else ""), flush=True)
        return ok

    def shot(page, name):
        if not shots:
            return
        try:
            page.screenshot(path=os.path.join(shots, name))
            if name not in shot_files:
                shot_files.append(name)
        except Exception:
            pass

    tmp = Path(tempfile.mkdtemp(prefix="wb_v33_e2e_"))
    run_counter = make_counter_run(tmp)
    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "storecache")

    pw = sync_playwright().start()
    chrome = find_chrome()
    browser = pw.chromium.launch(headless=not args.headed, executable_path=chrome) if chrome else pw.chromium.launch(headless=not args.headed)
    proc = None
    page = None
    try:
        proc = start_viewer(run_counter, port, env)
        assert wait_health(port), "viewer did not start on port %d" % port
        ctx = browser.new_context(viewport={"width": 1500, "height": 950})
        page = ctx.new_page()
        page.on("pageerror", lambda e: (errors.append("p%d: %s" % (port, e)), PAGE_ERRORS.append(str(e))))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.goto(base + "/", wait_until="domcontentloaded")
        assert wait_ready(page), "app never became ready"
        page.wait_for_timeout(500)

        # --- network log for "search never triggers a save" -------------------
        page.evaluate("""() => {
            window.__wbFetchLog = [];
            const of = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                try { window.__wbFetchLog.push(((init && init.method) || 'GET') + ' ' + String((input && input.url) || input)); } catch (e) {}
                return of(input, init);
            };
        }""")
        orig_text = http_json(base + "/api/code?file=" + urllib.parse.quote("rtl/counter.v", safe=""))["text"]
        orig_lines = orig_text.split("\n")
        tb_text = http_json(base + "/api/code?file=" + urllib.parse.quote("tb/tb.v", safe=""))["text"]
        tb_lines = tb_text.split("\n")

        # =====================================================================
        # A. boot: entry button + bar skeleton + 来源实例框已移除
        # =====================================================================
        boot = page.evaluate("""() => {
            const q = (s) => document.querySelector(s);
            const btn = q('#btn-source-find');
            const bar = q('#source-find');
            const inp = q('#source-find-input');
            return {
                btn: !!btn, btnText: btn ? btn.textContent.trim() : '', btnTitle: btn ? btn.title : '',
                btnMini: !!btn && btn.classList.contains('mini-btn'),
                btnIcon: !!btn && !!btn.querySelector('svg'),
                btnTool: !!btn && btn.classList.contains('tool-btn'),
                btnAria: btn ? (btn.getAttribute('aria-label') || '') : '',
                prevId: btn && btn.previousElementSibling ? btn.previousElementSibling.id : '',
                nextId: btn && btn.nextElementSibling ? btn.nextElementSibling.id : '',
                btnInTools: !!btn && !!btn.closest('.panel-tools'),
                panelTools: !!q('#source-panel .panel-tools'),
                bar: !!bar, barHidden: !!bar && bar.hidden,
                afterMeta: !!bar && !!q('#source-tabs') && (q('#source-tabs').compareDocumentPosition(bar) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
                afterTabs: !!bar && !!q('#source-tabs') && (q('#source-tabs').compareDocumentPosition(bar) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
                beforeCode: !!bar && !!q('#code-scroll') && (bar.compareDocumentPosition(q('#code-scroll')) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
                input: !!inp, placeholder: inp ? inp.placeholder : '',
                count: !!q('#source-find-count'), prev: !!q('#source-find-prev'), next: !!q('#source-find-next'),
                caseBtn: !!q('#source-find-case'), closeBtn: !!q('#source-find-close'),
                casePressed: q('#source-find-case') ? q('#source-find-case').getAttribute('aria-pressed') : null,
                ctx: q('#src-context') === null,
                ctxHiddenLeftover: Array.from(document.querySelectorAll('[id="src-context"], .src-ctx')).length,
                countHidden: q('#source-find-count') ? q('#source-find-count').hidden : null,
                hasEdit: !!q('#btn-source-edit'), hasSave: !!q('#btn-source-save'), hasCount: !!q('#source-count'),
                hasEmpty: !!q('#code-empty'),
            };
        }""")
        # v0.34.0 (user request): the text 「查找」 button became a magnifier ICON button
        # (same tool-btn style as the ←/→ history arrows) placed right after →.
        check("A1 入口：#btn-source-find 是放大镜图形按钮（tool-btn + svg、无文字），紧挨在 → (#btn-source-forward) 右边、位于面板工具条；title/aria-label 提到 Ctrl+F；保留 编辑/保存/源文件数 等既有控件",
              boot["btn"] and boot["btnText"] == "" and boot["btnIcon"] and boot["btnTool"] and boot["btnInTools"] and boot["panelTools"]
              and boot["prevId"] == "btn-source-forward" and boot["nextId"] == "btn-source-files"
              and "Ctrl+F" in boot["btnTitle"] and "Ctrl+F" in boot["btnAria"] and not boot["btnMini"]
              and boot["hasEdit"] and boot["hasSave"] and boot["hasCount"] and boot["hasEmpty"],
              json.dumps({k: boot[k] for k in ("btn", "btnText", "btnTitle", "btnIcon", "btnTool", "prevId", "nextId", "btnMini", "btnInTools")}, ensure_ascii=False))
        # v0.35.0: #source-meta row removed (path moved to the title row) → the bar now sits after #source-tabs
        check("A2 搜索条 #source-find 默认 hidden，位于 #source-tabs 之后、#code-scroll 之前；输入框/计数/上一下一/大小写/关闭齐全，大小写默认关、空输入计数隐藏",
              boot["bar"] and boot["barHidden"] and boot["afterMeta"] and boot["beforeCode"]
              and boot["input"] and "当前文件" in boot["placeholder"] and "搜索" in boot["placeholder"]
              and boot["count"] and boot["prev"] and boot["next"] and boot["caseBtn"] and boot["closeBtn"]
              and boot["casePressed"] == "false" and boot["countHidden"] is True,
              json.dumps(boot, ensure_ascii=False)[:500])
        check("A3 来源实例框已移除：#src-context 不存在（DOM 中也没有任何 .src-ctx 残留），源码面板照常启动到空态",
              boot["ctx"] and boot["ctxHiddenLeftover"] == 0 and boot["hasEmpty"], json.dumps({"ctx": boot["ctx"], "left": boot["ctxHiddenLeftover"]}))

        # =====================================================================
        # B. open rtl/counter.v → 查找 → q_next
        # =====================================================================
        open_via_picker(page, "rtl/counter.v")
        opened = state(page)
        check("B1 通过 源文件 ▾ 打开 rtl/counter.v：59 行 .code-line、39 个 .tok，搜索条仍隐藏，来源实例框仍不存在",
              opened["activeFile"] == "rtl/counter.v" and opened["lines"] == len(orig_lines) and opened["toks"] == 39
              and opened["barHidden"] and opened["ctx"],
              json.dumps({"lines": opened["lines"], "toks": opened["toks"], "barHidden": opened["barHidden"], "ctx": opened["ctx"]}))
        orig_rendered = line_texts(page)
        check("B2 初始渲染的每行文本与 /api/code 一致（拆行基准，供后续校验 mark 注入不丢字）",
              len(orig_rendered) == len(orig_lines) and orig_rendered == orig_lines,
              "rendered==orig: %s (%d vs %d)" % (orig_rendered == orig_lines, len(orig_rendered), len(orig_lines)))
        baseline = page.evaluate("""() => ({
            draggable: document.querySelectorAll('#code-view .tok[draggable="true"]').length,
            allBound: Array.from(document.querySelectorAll('#code-view .tok')).every((t) => !!t._token),
            tok: document.querySelectorAll('#code-view .tok').length })""")

        page.locator("#btn-source-find").click()
        page.wait_for_function("() => !document.querySelector('#source-find').hidden")
        page.wait_for_timeout(120)
        s = state(page)
        check("B3 点「查找」打开搜索条并聚焦 #source-find-input；按钮 aria-expanded=true/.is-on；空查询不显示计数、无 mark",
              s["barVisible"] and s["focused"] == "source-find-input" and s["btnExpanded"] == "true" and s["btnOn"]
              and s["countHidden"] is True and s["marks"] == 0 and s["prevDisabled"] and s["nextDisabled"],
              json.dumps({k: s[k] for k in ("barVisible", "focused", "btnExpanded", "btnOn", "countHidden", "marks", "prevDisabled", "nextDisabled")}, ensure_ascii=False))

        fill(page, "q_next", expect_count="1 / 5", expect_marks=5)
        s = state(page)
        # mark 是否在 token span 内部（文本节点切分，而非整段 innerHTML 重写）
        nest = page.evaluate("""() => {
            const marks = Array.from(document.querySelectorAll('#code-view mark.src-hit'));
            const tok = marks[0] ? marks[0].closest('.tok') : null;
            return { inTok: marks.filter((m) => !!m.closest('.tok')).length,
                     tokText: tok ? tok.textContent : null,
                     tokData: tok ? tok.dataset.text : null,
                     tokToken: !!(tok && tok._token),
                     tokDraggable: tok ? tok.getAttribute('draggable') : null,
                     draggableAll: document.querySelectorAll('#code-view .tok[draggable="true"]').length,
                     tokenAll: Array.from(document.querySelectorAll('#code-view .tok')).every((t) => !!t._token) };
        }""")
        check("B4 输入 q_next → 计数 '1 / 5'，5 个 mark.src-hit 全在 5 行（21/26/29/31/45），第 1 个带 is-current，行文本/39 tok 不变",
              s["count"] == "1 / 5" and s["marks"] == 5 and s["curMarks"] == 1 and s["curIdx"] == ["0"]
              and s["curLines"] == [21] and s["hitTexts"] == ["q_next"] * 5
              and sorted(s["hitLines"]) == [21, 26, 29, 31, 45] and sorted(s["hitIdx"]) == ["0", "1", "2", "3", "4"]
              and s["toks"] == 39 and s["lines"] == len(orig_lines) and line_texts(page) == orig_lines,
              json.dumps({k: s[k] for k in ("count", "marks", "curMarks", "curIdx", "curLines", "hitLines", "toks", "lines")}, ensure_ascii=False))
        check("B5 高亮由遍历 .lc 文本节点切分包裹：mark 嵌在 .tok 内，token 仍是原 span（_token 挂载 / data-text 不变 / draggable 不变），全部 39 个 token 绑定完好",
              nest["inTok"] == 5 and nest["tokText"] == "q_next" and nest["tokData"] == "q_next" and nest["tokToken"]
              and nest["tokDraggable"] == "true" and nest["draggableAll"] == baseline["draggable"]
              and nest["tokenAll"] is True and baseline["allBound"] is True,
              json.dumps(nest, ensure_ascii=False) + " baseline=%r" % baseline)
        check("B6 搜索条适配面板宽度：位于面板内、输入框仍可用（宽度 > 100px）、工具条按钮完整可见",
              s["barRect"] and s["panelRect"] and s["barRect"]["x"] >= s["panelRect"]["x"] - 1
              and s["barRect"]["right"] <= s["panelRect"]["right"] + 1 and s["inputRect"] and s["inputRect"]["w"] > 100
              and s["barRect"]["h"] >= 24,
              json.dumps({"bar": s["barRect"], "panel": s["panelRect"], "input": s["inputRect"]}))
        # narrow window: the bar must not overflow the panel or hide the buttons
        page.set_viewport_size({"width": 1100, "height": 780})
        page.wait_for_timeout(300)
        sn0 = state(page)
        check("B7 窄窗口（1100×780）下搜索条仍不撑破面板：bar 在面板内、输入框仍可输入（>60px）、文档无横向溢出、计数仍 '1 / 5'",
              sn0["barRect"] and sn0["panelRect"] and sn0["barRect"]["right"] <= sn0["panelRect"]["right"] + 1
              and sn0["inputRect"] and sn0["inputRect"]["w"] > 60 and sn0["count"] == "1 / 5"
              and page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth"),
              json.dumps({"bar": sn0["barRect"], "panel": sn0["panelRect"], "input": sn0["inputRect"], "scrollW": page.evaluate("() => document.documentElement.scrollWidth")}))
        page.set_viewport_size({"width": 1500, "height": 950})
        page.wait_for_timeout(300)
        shot(page, "v33-01-search-q-next.png")

        # =====================================================================
        # C. Enter / next / prev / Shift+Enter / wrap / scroll
        # =====================================================================
        page.keyboard.press("Enter")
        page.wait_for_timeout(150)
        s2 = state(page)
        check("C1 Enter：跳到下一个 '2 / 5'（line 26），仅 1 个 is-current；仍是 5 个 mark、39 tok（切换只改 class，不重渲染）",
              s2["count"] == "2 / 5" and s2["curMarks"] == 1 and s2["curLines"] == [26] and s2["curIdx"] == ["1"]
              and s2["marks"] == 5 and s2["toks"] == 39 and s2["hitTexts"] == ["q_next"] * 5,
              json.dumps({k: s2[k] for k in ("count", "curMarks", "curLines", "curIdx", "marks", "toks")}, ensure_ascii=False))
        page.keyboard.press("Enter")
        page.wait_for_timeout(120)
        s3 = state(page)
        check("C2 再按 Enter → '3 / 5'（line 29）", s3["count"] == "3 / 5" and s3["curLines"] == [29] and s3["curMarks"] == 1,
              json.dumps({"count": s3["count"], "curLines": s3["curLines"]}))
        page.locator("#source-find-next").click()
        page.wait_for_timeout(120)
        s4 = state(page)
        check("C3 点「下一个」→ '4 / 5'（line 31）", s4["count"] == "4 / 5" and s4["curLines"] == [31] and s4["curMarks"] == 1,
              json.dumps({"count": s4["count"], "curLines": s4["curLines"]}))
        page.locator("#source-find-next").click()
        page.wait_for_timeout(250)
        s5 = state(page)
        check("C4 跳到末尾 '5 / 5'（line 45）：当前项被 scrollIntoView 滚到 #code-scroll 可视区中部（scrollTop>0 且 rect 在视口内）",
              s5["count"] == "5 / 5" and s5["curLines"] == [45] and s5["scrollTop"] > 0 and s5["curInView"] is True,
              json.dumps({k: s5[k] for k in ("count", "curLines", "scrollTop", "curInView")}))
        shot(page, "v33-02-search-last-hit.png")
        page.locator("#source-find-prev").click()
        page.wait_for_timeout(120)
        s6 = state(page)
        check("C5 点「上一个」→ '4 / 5'（line 31）", s6["count"] == "4 / 5" and s6["curLines"] == [31] and s6["curMarks"] == 1,
              json.dumps({"count": s6["count"], "curLines": s6["curLines"]}))
        page.locator("#source-find-input").focus()
        page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(120)
        s7 = state(page)
        check("C6 Shift+Enter：回退到 '3 / 5'（line 29），输入框值仍为 q_next（没有插入换行）",
              s7["count"] == "3 / 5" and s7["curLines"] == [29] and s7["value"] == "q_next",
              json.dumps({"count": s7["count"], "curLines": s7["curLines"], "value": s7["value"]}))
        page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(100)
        page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(100)
        s8 = state(page)
        page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(200)
        s9 = state(page)
        check("C7 Shift+Enter 连续回退到 '1 / 5' 后循环到 '5 / 5'（首尾回绕），当前项仍是唯一 is-current",
              s8["count"] == "1 / 5" and s8["curLines"] == [21] and s9["count"] == "5 / 5" and s9["curLines"] == [45] and s9["curMarks"] == 1,
              json.dumps({"s8": s8["count"], "s9": s9["count"], "cur": s9["curLines"]}))
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        s10 = state(page)
        check("C8 末尾再按 Enter 回到 '1 / 5'（line 21）", s10["count"] == "1 / 5" and s10["curLines"] == [21] and s10["curMarks"] == 1,
              json.dumps({"count": s10["count"], "curLines": s10["curLines"]}))

        # =====================================================================
        # D. case toggle / no result / empty query
        # =====================================================================
        fill(page, "Q_NEXT", expect_count="1 / 5", expect_marks=5)
        s = state(page)
        check("D1 默认不区分大小写：Q_NEXT 也命中 5 处，计数 '1 / 5'，5 个 mark 显示原文小写 q_next",
              s["count"] == "1 / 5" and s["marks"] == 5 and s["hitTexts"] == ["q_next"] * 5,
              json.dumps({"count": s["count"], "marks": s["marks"], "texts": s["hitTexts"]}))
        page.locator("#source-find-case").click()
        wait_count(page, "无结果")
        wait_marks(page, 0)
        sc = state(page)
        check("D2 点 Aa 开启区分大小写（aria-pressed=true/.is-on）：Q_NEXT → 「无结果」，0 个 mark，计数可见且带 .is-empty，上/下一个禁用",
              sc["casePressed"] == "true" and sc["caseOn"] and sc["count"] == "无结果" and sc["countHidden"] is False
              and "is-empty" in (sc["countCls"] or "") and sc["marks"] == 0 and sc["prevDisabled"] and sc["nextDisabled"],
              json.dumps({k: sc[k] for k in ("casePressed", "caseOn", "count", "countHidden", "countCls", "marks", "prevDisabled", "nextDisabled")}, ensure_ascii=False))
        page.locator("#source-find-case").click()
        wait_count(page, "1 / 5")
        wait_marks(page, 5)
        sc2 = state(page)
        check("D3 再点 Aa 关闭区分大小写：Q_NEXT 恢复 '1 / 5'、5 个 mark，aria-pressed=false",
              sc2["casePressed"] == "false" and sc2["caseOn"] is False and sc2["marks"] == 5,
              json.dumps({"casePressed": sc2["casePressed"], "marks": sc2["marks"]}))
        fill(page, "Counter", expect_count="1 / 4", expect_marks=4)
        page.locator("#source-find-case").click()
        wait_count(page, "无结果")
        wait_marks(page, 0)
        sc3 = state(page)
        page.locator("#source-find-case").click()
        wait_count(page, "1 / 4")
        wait_marks(page, 4)
        sc4 = state(page)
        check("D4 真实大小写差异：Counter 不区分大小写命中 4 处（counter/Counter），开启 Aa 后「无结果」0 mark，关闭后恢复 4 处",
              sc3["count"] == "无结果" and sc3["marks"] == 0 and sc4["count"] == "1 / 4" and sc4["marks"] == 4,
              json.dumps({"on": sc3["count"], "off": sc4["count"], "marksOff": sc4["marks"]}))
        fill(page, "zzz_no_such_string_zzz", expect_count="无结果", expect_marks=0)
        sn = state(page)
        check("D5 搜索不存在的串 → 「无结果」、0 个 mark、无报错、上/下一个禁用；源码与 39 个 tok 原样",
              sn["count"] == "无结果" and sn["countHidden"] is False and "is-empty" in (sn["countCls"] or "")
              and sn["marks"] == 0 and sn["prevDisabled"] and sn["nextDisabled"] and sn["toks"] == 39
              and line_texts(page) == orig_lines and len(errors) == 0,
              json.dumps({k: sn[k] for k in ("count", "marks", "prevDisabled", "nextDisabled", "toks")}, ensure_ascii=False) + " errors=%r" % errors[:2])
        fill(page, "", expect_marks=0)
        se = state(page)
        check("D6 清空输入（空查询）：不报错，计数隐藏、0 mark、上/下一个禁用；源码不变",
              se["countHidden"] is True and se["marks"] == 0 and se["prevDisabled"] and se["nextDisabled"]
              and se["toks"] == 39 and line_texts(page) == orig_lines and len(errors) == 0,
              json.dumps({k: se[k] for k in ("countHidden", "marks", "prevDisabled", "nextDisabled", "toks")}, ensure_ascii=False))
        # regex metacharacters are searched literally (no RegExp injection / crash)
        lit_n = sum(t.count("[WIDTH-1:0]") for t in orig_lines)
        page.locator("#source-find-input").fill("[WIDTH-1:0]")
        wait_count(page, "1 / %d" % lit_n)
        page.wait_for_timeout(150)
        sl = state(page)
        lit_join = page.evaluate("""() => { const by = new Map();
            for (const m of document.querySelectorAll('#code-view mark.src-hit')) {
                const k = m.dataset.hitIndex; by.set(k, (by.get(k) || '') + m.textContent); }
            return { distinct: by.size, texts: Array.from(by.values()), lines: Array.from(new Set(Array.from(document.querySelectorAll('#code-view mark.src-hit')).map(m => Number(m.closest('.code-line').dataset.line)))) }; }""")
        check("D7 正则元字符按字面量搜索：[WIDTH-1:0] → 计数 '1 / %d'、%d 个逻辑命中（按 data-hit-index 合并碎片后逐字为 [WIDTH-1:0]）、落在 9/15/16/21 行，无 JS 报错" % (lit_n, lit_n),
              lit_n > 0 and sl["count"] == "1 / %d" % lit_n and lit_join["distinct"] == lit_n
              and lit_join["texts"] == ["[WIDTH-1:0]"] * lit_n and sorted(lit_join["lines"]) == [9, 15, 16, 21]
              and sl["curMarks"] >= 1 and len(errors) == 0 and line_texts(page) == orig_lines,
              json.dumps({k: sl[k] for k in ("count", "marks", "curMarks")}, ensure_ascii=False) + " " + json.dumps(lit_join, ensure_ascii=False)[:300] + " errors=%r" % errors[:2])
        fill(page, "", expect_marks=0)

        # =====================================================================
        # E. cross-token hit 'q_next = q' (line 31: token q_next + ' = ' + token q)
        # =====================================================================
        fill(page, "q_next = q", expect_count="1 / 1", expect_marks=3)
        sx = state(page)
        cross = page.evaluate("""() => {
            const marks = Array.from(document.querySelectorAll('#code-view mark.src-hit'));
            const tok = marks[0] ? marks[0].closest('.tok') : null;
            return {
                idx: marks.map((m) => m.dataset.hitIndex),
                cur: marks.filter((m) => m.classList.contains('is-current')).length,
                parents: marks.map((m) => m.parentNode && m.parentNode.className || m.parentNode.nodeName),
                tokens: marks.map((m) => { const t = m.closest('.tok'); return t ? t.dataset.text : null; }),
                tokOk: Array.from(document.querySelectorAll('#code-view .tok')).every((t) => !!t._token),
                draggable: document.querySelectorAll('#code-view .tok[draggable="true"]').length,
                line31: (document.querySelector('#code-view .code-line[data-line="31"] .lc') || {}).textContent || '',
            };
        }""")
        check("E1 跨 token 命中 'q_next = q'（line 31：q_next token + 纯文本 ' = ' + q token）→ 计数 '1 / 1'，3 段相邻 mark 共享 data-hit-index=0 且都带 is-current，拼接文本 = 'q_next = q'",
              sx["count"] == "1 / 1" and sx["marks"] == 3 and sorted(sx["hitIdx"]) == ["0", "0", "0"]
              and sx["curMarks"] == 3 and sx["curIdx"] == ["0"] and sx["curLines"] == [31] and sx["curJoined"] == "q_next = q"
              and cross["cur"] == 3 and cross["idx"] == ["0", "0", "0"],
              json.dumps({k: sx[k] for k in ("count", "marks", "hitIdx", "curMarks", "curIdx", "curLines", "curJoined")}, ensure_ascii=False) + " " + json.dumps(cross, ensure_ascii=False)[:300])
        check("E2 跨节点高亮后：第 31 行文本与原文完全一致，39 个 token 仍各自绑定 _token、可拖拽数不变（未破坏事件/拖拽绑定）",
              cross["line31"] == orig_lines[30] and cross["tokOk"] and cross["draggable"] == baseline["draggable"]
              and sx["toks"] == 39 and sx["lines"] == len(orig_lines) and line_texts(page) == orig_lines
              and sorted(t for t in cross["tokens"] if t) == ["q", "q_next"] and cross["tokens"][1] is None,
              json.dumps({"line31ok": cross["line31"] == orig_lines[30], "tokOk": cross["tokOk"], "draggable": cross["draggable"], "tokens": cross["tokens"]}, ensure_ascii=False) + " baseline=%r" % baseline["draggable"])
        check("E3 跨节点命中的 mark 分布：q_next token 内 1 段、纯文本 ' = ' 1 段、q token 内 1 段",
              len(cross["parents"]) == 3 and str(cross["parents"][0]).startswith("tok ") and cross["parents"][1] == "lc"
              and str(cross["parents"][2]).startswith("tok ") and cross["tokens"] == ["q_next", None, "q"]
              and cross["parents"][0] == "tok tok-signal" and cross["parents"][2] == "tok tok-port",
              json.dumps(cross["parents"], ensure_ascii=False) + " " + json.dumps(cross["tokens"], ensure_ascii=False))
        shot(page, "v33-03-search-cross-node.png")

        # =====================================================================
        # F. Esc / close / Ctrl+F / no save
        # =====================================================================
        fetch_before = page.evaluate("() => window.__wbFetchLog.length")
        page.locator("#source-find-input").focus()
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.querySelector('#source-find').hidden")
        page.wait_for_timeout(150)
        sf = state(page)
        fetches = page.evaluate("(n) => window.__wbFetchLog.slice(n)", fetch_before)
        check("F1 Esc 关闭搜索条：条隐藏、所有 mark 清除（0 个）、输入框清空、计数隐藏；39 tok / 59 行 / 源码文本与原文一致",
              sf["barHidden"] and not sf["barVisible"] and sf["marks"] == 0 and sf["value"] == "" and sf["countHidden"] is True
              and sf["toks"] == 39 and sf["lines"] == len(orig_lines) and line_texts(page) == orig_lines
              and sf["btnExpanded"] == "false" and sf["btnOn"] is False,
              json.dumps({k: sf[k] for k in ("barHidden", "marks", "value", "countHidden", "toks", "btnExpanded")}, ensure_ascii=False))
        check("F2 关闭高亮不触发保存：期间没有任何 /api/code/save 请求，editing=false、dirty=false，磁盘/接口文本未变",
              not any("/api/code/save" in f for f in fetches) and sf["editing"] is False and sf["dirty"] is False
              and http_json(base + "/api/code?file=" + urllib.parse.quote("rtl/counter.v", safe=""))["text"] == orig_text,
              "fetches=%r editing=%r dirty=%r" % (fetches, sf["editing"], sf["dirty"]))

        # reopen via button; query was cleared → count hidden; then close via button
        page.locator("#btn-source-find").click()
        page.wait_for_function("() => !document.querySelector('#source-find').hidden")
        page.wait_for_timeout(100)
        so = state(page)
        check("F3 关闭后再点「查找」重新打开：输入框聚焦、空查询（计数隐藏、0 mark、上/下一个禁用），搜索条正常可用",
              so["barVisible"] and so["focused"] == "source-find-input" and so["value"] == "" and so["countHidden"] is True
              and so["marks"] == 0 and so["prevDisabled"] and so["nextDisabled"] and so["btnExpanded"] == "true",
              json.dumps({k: so[k] for k in ("barVisible", "focused", "value", "countHidden", "marks")}, ensure_ascii=False))
        fill(page, "q_next", expect_count="1 / 5", expect_marks=5)
        page.locator("#source-find-close").click()
        page.wait_for_function("() => document.querySelector('#source-find').hidden")
        page.wait_for_timeout(120)
        sc0 = state(page)
        check("F4 关闭按钮（✕）收起搜索条：mark 清零、输入框清空、计数隐藏，源码不变",
              sc0["barHidden"] and sc0["marks"] == 0 and sc0["value"] == "" and sc0["countHidden"] is True
              and sc0["toks"] == 39 and line_texts(page) == orig_lines,
              json.dumps({k: sc0[k] for k in ("barHidden", "marks", "value", "countHidden", "toks")}, ensure_ascii=False))

        # Ctrl+F from the code view (non-edit)
        page.locator('#code-view .code-line[data-line="10"] .ln').click()
        page.wait_for_timeout(100)
        page.keyboard.press("Control+f")
        page.wait_for_function("() => !document.querySelector('#source-find').hidden")
        page.wait_for_timeout(120)
        sk = state(page)
        check("F5 非编辑态在源码区按 Ctrl+F：打开搜索条并聚焦输入框（阻止浏览器默认查找），空查询无计数",
              sk["barVisible"] and sk["focused"] == "source-find-input" and sk["btnExpanded"] == "true"
              and sk["countHidden"] is True and sk["marks"] == 0,
              json.dumps({k: sk[k] for k in ("barVisible", "focused", "btnExpanded", "countHidden")}, ensure_ascii=False))
        fill(page, "always", expect_count="1 / 3", expect_marks=3)
        page.locator('#code-view .code-line[data-line="40"] .ln').click()
        page.wait_for_timeout(100)
        page.keyboard.press("Control+f")
        page.wait_for_timeout(150)
        sk2 = state(page)
        check("F6 搜索条已打开时再按 Ctrl+F：输入框重新聚焦并全选已有查询词（selection 0..len），高亮保留 3 个/计数仍 '1 / 3'",
              sk2["focused"] == "source-find-input" and sk2["value"] == "always" and sk2["sel"] == [0, 6]
              and sk2["marks"] == 3 and sk2["count"] == "1 / 3",
              json.dumps({k: sk2[k] for k in ("focused", "value", "sel", "marks", "count")}, ensure_ascii=False))
        # query matching a token that is a module-name range flash target: ensure re-render safety
        fill(page, "counter", expect_count="1 / 4", expect_marks=4)
        skc = state(page)
        check("F7 查询 counter（同时是模块名）→ '1 / 4'、4 个 mark，行文本不变",
              skc["count"] == "1 / 4" and skc["marks"] == 4 and line_texts(page) == orig_lines,
              json.dumps({"count": skc["count"], "marks": skc["marks"]}))

        # =====================================================================
        # G. lifecycle: file switch / tab switch / reload / edit / save / close-all
        # =====================================================================
        fill(page, "load_value", expect_count="1 / 2", expect_marks=2)
        open_via_picker(page, "tb/tb.v")
        wait_count(page, "1 / 7")
        wait_marks(page, 7)
        g1 = state(page)
        tb_hit_lines = sorted(n + 1 for n, t in enumerate(tb_lines) for _ in range(t.count("load_value")))
        check("G1 搜索条保持打开时切到 tb/tb.v：同一 query（load_value）在新文件上重新搜索 → '1 / 7'、7 个 mark，全部在 tb.v 的行上，输入框值不变",
              g1["barVisible"] and g1["activeFile"] == "tb/tb.v" and g1["value"] == "load_value" and g1["count"] == "1 / 7"
              and g1["marks"] == 7 and g1["curLines"] == [tb_hit_lines[0]] and sorted(g1["hitLines"]) == tb_hit_lines
              and g1["curMarks"] == 1 and g1["toks"] > 0,
              json.dumps({k: g1[k] for k in ("activeFile", "value", "count", "marks", "curLines", "hitLines", "toks")}, ensure_ascii=False) + " expect=%r" % tb_hit_lines)
        # Ctrl+F in edit mode must NOT be taken over by the source find bar
        page.locator("#source-find-close").click()
        page.wait_for_function("() => document.querySelector('#source-find').hidden")
        page.locator("#btn-source-edit").click()
        page.wait_for_function("() => !document.querySelector('#code-editor-wrap').hidden && document.activeElement.id === 'code-editor'", timeout=5000)
        page.wait_for_timeout(150)
        page.keyboard.press("Control+f")
        page.wait_for_timeout(200)
        ge = page.evaluate("""() => ({ editing: window.__wavebridge.app.source.editing,
            barHidden: document.querySelector('#source-find').hidden,
            focused: document.activeElement && document.activeElement.id })""")
        check("G2 编辑态（textarea 聚焦）按 Ctrl+F 不被源码搜索抢占：搜索条保持隐藏、焦点仍在 #code-editor（留给浏览器/编辑器默认查找）",
              ge["editing"] is True and ge["barHidden"] is True and ge["focused"] == "code-editor",
              json.dumps(ge, ensure_ascii=False))
        page.keyboard.press("Escape")
        page.wait_for_function("() => window.__wavebridge.app.source.editing === false && !document.querySelector('#code-view').hidden", timeout=5000)
        page.wait_for_timeout(200)

        # reopen search on tb.v, then switch back via tab
        page.locator("#btn-source-find").click()
        page.wait_for_function("() => !document.querySelector('#source-find').hidden")
        fill(page, "load_value", expect_count="1 / 7", expect_marks=7)
        page.locator('#source-tabs .source-tab[data-file="rtl/counter.v"]').click()
        wait_file(page, "rtl/counter.v")
        wait_count(page, "1 / 2")
        wait_marks(page, 2)
        g2 = state(page)
        check("G3 点标签页切回 rtl/counter.v：同一 query 同样重搜 → '1 / 2'、2 个 mark，当前项为首个命中（line 15），7 个 tb 命中 mark 已清掉",
              g2["activeFile"] == "rtl/counter.v" and g2["value"] == "load_value" and g2["count"] == "1 / 2"
              and g2["marks"] == 2 and g2["curLines"] == [15] and sorted(g2["hitLines"]) == [15, 29]
              and g2["toks"] == 39 and g2["barVisible"],
              json.dumps({k: g2[k] for k in ("activeFile", "value", "count", "marks", "curLines", "hitLines", "toks")}, ensure_ascii=False))
        # reload() re-renders → highlights re-applied
        page.evaluate("() => window.__wavebridge.app.source.reload()")
        page.wait_for_function("""() => window.__wavebridge.app.source.activeFile === 'rtl/counter.v'
            && document.querySelectorAll('#code-view .code-line').length === 59
            && document.querySelectorAll('#code-view mark.src-hit').length === 2""", timeout=10000)
        page.wait_for_timeout(150)
        g3 = state(page)
        check("G4 文件重新渲染（reload）后搜索条仍打开 → 自动重新应用高亮：'1 / 2'、2 个 mark、39 tok、行文本与原文一致",
              g3["count"] == "1 / 2" and g3["marks"] == 2 and g3["toks"] == 39 and g3["curMarks"] == 1
              and line_texts(page) == orig_lines and g3["value"] == "load_value",
              json.dumps({k: g3[k] for k in ("count", "marks", "toks", "curMarks", "value")}, ensure_ascii=False))

        # edit → cancel: bar stays open, no error, highlights still there afterwards
        page.locator("#btn-source-edit").click()
        page.wait_for_function("() => !document.querySelector('#code-editor-wrap').hidden", timeout=5000)
        page.wait_for_timeout(180)
        gm = state(page)
        check("G5 进入编辑态：搜索条保留可见（高亮失效无妨），无 pageerror",
              gm["editing"] is True and gm["barVisible"] and gm["value"] == "load_value" and len(errors) == 0,
              json.dumps({k: gm[k] for k in ("editing", "barVisible", "value")}, ensure_ascii=False) + " errors=%r" % errors[:2])
        page.keyboard.press("Escape")
        page.wait_for_function("() => window.__wavebridge.app.source.editing === false && !document.querySelector('#code-view').hidden", timeout=5000)
        page.wait_for_timeout(250)
        gc = state(page)
        check("G6 取消编辑退出（Esc）后：搜索条仍开、高亮仍在（'1 / 2'、2 个 mark），源码未变",
              gc["editing"] is False and gc["barVisible"] and gc["count"] == "1 / 2" and gc["marks"] == 2
              and line_texts(page) == orig_lines and gc["toks"] == 39,
              json.dumps({k: gc[k] for k in ("editing", "barVisible", "count", "marks", "toks")}, ensure_ascii=False))

        # edit → append comment → Ctrl+S: save re-renders → highlights re-applied
        page.locator("#btn-source-edit").click()
        page.wait_for_function("() => !document.querySelector('#code-editor-wrap').hidden && document.activeElement.id === 'code-editor'", timeout=5000)
        page.keyboard.press("Control+End")
        page.keyboard.press("Enter")
        page.keyboard.type("// search-save-probe find-me")
        page.wait_for_timeout(200)
        page.keyboard.press("Control+s")
        page.wait_for_function("""() => { const s = window.__wavebridge.app.source;
            return s.editing === false && !document.querySelector('#code-view').hidden
                   && (document.querySelector('#code-view').textContent || '').includes('search-save-probe'); }""", timeout=15000)
        page.wait_for_function("""() => { const c = document.querySelector('#source-find-count');
            return !!c && !c.hidden && c.textContent === '1 / 2' && document.querySelectorAll('#code-view mark.src-hit').length === 2; }""", timeout=6000)
        page.wait_for_timeout(200)
        gs = state(page)
        saved_lines = line_texts(page)
        check("G7 编辑保存（Ctrl+S）重新渲染后：搜索条仍开、load_value 高亮重新应用（'1 / 2'、2 mark）、新增注释行在渲染结果里（60 行）",
              gs["editing"] is False and gs["value"] == "load_value" and gs["count"] == "1 / 2" and gs["marks"] == 2
              and gs["lines"] == len(orig_lines) + 1 and gs["toks"] == 39
              and saved_lines[-1] == "// search-save-probe find-me" and saved_lines == orig_lines + ["// search-save-probe find-me"],
              json.dumps({k: gs[k] for k in ("editing", "value", "count", "marks", "lines", "toks")}, ensure_ascii=False) + " last=%r" % (saved_lines[-1:] or []))
        fill(page, "find-me", expect_count="1 / 1", expect_marks=1)
        gf = state(page)
        check("G8 保存后继续搜新增内容 find-me → '1 / 1'、1 个 mark 落在第 60 行",
              gf["count"] == "1 / 1" and gf["marks"] == 1 and gf["curLines"] == [60],
              json.dumps({k: gf[k] for k in ("count", "marks", "curLines")}, ensure_ascii=False))
        fill(page, "load_value", expect_count="1 / 2", expect_marks=2)

        # close all → empty state → reopen counter.v via picker
        page.locator("#btn-source-close-all").click()
        page.wait_for_function("() => window.__wavebridge.app.source.activeFile === null && !!document.querySelector('#code-empty')", timeout=6000)
        page.wait_for_timeout(200)
        g9 = state(page)
        check("G9 关闭全部文件 → 空态：无 mark、无报错、计数隐藏（无当前文件时不显示「无结果」），搜索条仍在但可安全重开文件",
              g9["marks"] == 0 and g9["toks"] == 0 and g9["lines"] == 0 and g9["activeFile"] is None
              and g9["countHidden"] is True and g9["value"] == "load_value" and len(errors) == 0,
              json.dumps({k: g9[k] for k in ("marks", "toks", "lines", "activeFile", "countHidden", "value")}, ensure_ascii=False) + " errors=%r" % errors[:2])
        open_via_picker(page, "rtl/counter.v")
        wait_count(page, "1 / 2")
        wait_marks(page, 2)
        g10 = state(page)
        check("G10 空态后重新打开 rtl/counter.v：同一 query 自动重搜 → '1 / 2'、2 个 mark，命中在第 15/29 行",
              g10["count"] == "1 / 2" and g10["marks"] == 2 and sorted(g10["hitLines"]) == [15, 29] and g10["curMarks"] == 1
              and line_texts(page) == saved_lines,
              json.dumps({k: g10[k] for k in ("count", "marks", "hitLines", "curMarks")}, ensure_ascii=False))
        page.locator("#source-find-input").focus()
        page.keyboard.press("Escape")
        page.wait_for_function("() => document.querySelector('#source-find').hidden")
        page.wait_for_timeout(150)
        gz = state(page)
        check("G11 收尾再按 Esc：搜索条隐藏、mark 清零、输入框清空；源码面板仍停留在 rtl/counter.v 且可编辑",
              gz["barHidden"] and gz["marks"] == 0 and gz["value"] == "" and gz["countHidden"] is True
              and gz["activeFile"] == "rtl/counter.v" and gz["toks"] == 39 and gz["editing"] is False
              and page.locator("#btn-source-edit").is_enabled(),
              json.dumps({k: gz[k] for k in ("barHidden", "marks", "value", "countHidden", "activeFile", "toks")}, ensure_ascii=False))
        shot(page, "v33-04-after-close.png")

        check("Z01 zero page-level JS errors", errors == [], errors[:5])
        if console_errors:
            print("console errors seen (informational):", console_errors[:5], flush=True)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        check("EXCEPTION (test aborted)", False, "%s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            page and page.close()
        except Exception:
            pass
        try:
            stop_viewer(proc)
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "console_errors": console_errors, "screenshots": shot_files,
              "note": "v0.33: in-file search in the source panel + removal of the 来源实例 chip"}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:100] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
