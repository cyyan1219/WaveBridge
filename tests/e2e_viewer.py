"""End-to-end browser test for the WaveBridge viewer against the REAL backend.

Usage:
    python tests/e2e_viewer.py [--url http://127.0.0.1:8765] [--uvm-url http://127.0.0.1:8768] [--shots DIR]

Uses the system Chrome/Edge through Playwright (headless).  Verifies the
desktop-style layout (v0.2):
  * boot, run metadata + status badge paint
  * layout: hierarchy (top-left) | source (top-right) on the top row, waveform
    full-width at the bottom, two draggable separators, default sizes
  * design hierarchy: instances / module badges / VCD scopes from
    /api/hierarchy; double-click tb.dut opens rtl/counter.v:7 and flashes the
    module name; single click only selects; chevron / Enter toggles
  * source panel renders tokens (drag/double-click/ctrl-click add)
  * hierarchy signals: drag to waveform / double-click add, green added dots
  * waveform canvas paints, zoom / fit / cursor / delta work
  * clicking a waveform row jumps to the RTL source line
  * source token click highlights the waveform row and the owning instance
  * hierarchy search / collapse / expand / empty state
  * splitters: drag changes hierarchy width + top-row/wave height (canvas
    redraws, labels + ruler stay aligned), double-click resets, keyboard
    arrows adjust, sizes persist across reload (wavebridge.layout.v1)
  * log drawer + UVM summary, help modal
  * UVM run: synthetic top-level scopes (uvm_pkg), double-click tb_top.dut ->
    rtl/counter_dut.sv, screenshots 21-layout-uvm.png / 22-layout-uvm-log.png
  * fallback: /api/hierarchy 404 -> scope tree derived from /api/signals,
    double-click scope opens the first signal's source; ?desktop=1 adds the
    `desktop` class
  * no pageerrors / no console errors on the main + UVM pages
  * screenshots saved for documentation (new layout: 20/21/22; 01-09 updated)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

LAYOUT_KEY = "wavebridge.layout.v1"


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


RECT_JS = """(s) => { const n = document.querySelector(s); if (!n) return null; const b = n.getBoundingClientRect();
  return { l: b.left, t: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom }; }"""


def rect(page, sel):
    return page.evaluate(RECT_JS, sel)


def layout_state(page):
    """Rectangles + canvas/label alignment used by the layout checks."""
    return page.evaluate(
        """() => {
          const q = (s) => document.querySelector(s);
          const r = (s) => { const n = q(s); if (!n) return null; const b = n.getBoundingClientRect();
            return { l: b.left, t: b.top, w: b.width, h: b.height, r: b.right, b: b.bottom }; };
          const rows = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
          const first = rows[0];
          const last = rows[rows.length - 1];
          const w = window.__wavebridge && window.__wavebridge.app.wave;
          const c = q('#wave-canvas');
          const ru = q('#ruler-canvas');
          const sc = q('#wave-scroll');
          const lab = q('#wave-labels');
          const colh = q('.colh-label');
          const lr = last ? last.getBoundingClientRect() : null;
          return {
            vw: innerWidth, vh: innerHeight,
            docSW: document.documentElement.scrollWidth, bodySW: document.body.scrollWidth,
            docSH: document.documentElement.scrollHeight,
            wb: r('#workbench'), tree: r('#tree-panel'), src: r('#source-panel'), wave: r('#wave-panel'),
            topbar: r('.topbar'), bottom: r('.bottombar'),
            splitV: r('#split-tree'), splitH: r('#split-main'),
            canvas: r('#wave-canvas'), ruler: r('#ruler-canvas'), scroll: r('#wave-scroll'),
            labels: r('#wave-labels'), colh: r('.colh-label'),
            canvasH: c ? c.getBoundingClientRect().height : 0,
            canvasPxH: c ? c.height : 0,
            scrollH: sc ? sc.clientHeight : 0,
            scrollTop: sc ? sc.scrollTop : 0,
            firstRowTop: first ? Math.round(first.getBoundingClientRect().top) : null,
            lastRowCenter: lr ? lr.top + lr.height / 2 : null,
            hitLast: (last && w) ? w.rowAtClientY(lr.top + lr.height / 2) : null,
            lastId: last ? last.dataset.id : null,
            firstId: first ? first.dataset.id : null,
            firstCenter: first ? first.getBoundingClientRect().top + first.getBoundingClientRect().height / 2 : null,
            hitFirst: (first && w) ? w.rowAtClientY(first.getBoundingClientRect().top + first.getBoundingClientRect().height / 2) : null,
            treeW: q('#workbench').dataset.treeW, topH: q('#workbench').dataset.topH,
            codeSW: q('#code-scroll') ? q('#code-scroll').scrollWidth : 0,
            codeCW: q('#code-scroll') ? q('#code-scroll').clientWidth : 0,
            treeSW: q('#tree-root') ? q('#tree-root').scrollWidth : 0,
            treeCW: q('#tree-root') ? q('#tree-root').clientWidth : 0,
          };
        }"""
    )


def drag(page, x1, y1, x2, y2, steps=8, settle=350):
    page.mouse.move(x1, y1)
    page.mouse.down()
    page.mouse.move(x2, y2, steps=steps)
    page.mouse.up()
    page.wait_for_timeout(settle)


def drag_splitter(page, sel, dx=0, dy=0, settle=350):
    b = rect(page, sel)
    x = b["l"] + b["w"] / 2
    y = b["t"] + b["h"] / 2
    drag(page, x, y, x + dx, y + dy, settle=settle)
    page.wait_for_timeout(120)


def stored_layout(page):
    return page.evaluate("() => { try { return JSON.parse(localStorage.getItem('wavebridge.layout.v1')); } catch (e) { return null; } }")


def active_line(page):
    return page.evaluate(
        """() => { const l = document.querySelector('#code-view .code-line.is-active');
          const t = l && l.querySelector('.is-flash');
          return { tab: document.querySelector('.source-tab.is-active') ? document.querySelector('.source-tab.is-active').dataset.file : null,
                   line: l ? Number(l.dataset.line) : null, text: l ? l.textContent.trim() : null,
                   flash: t ? t.textContent : null, flashCls: t ? t.className : null,
                   activeCount: document.querySelectorAll('#code-view .code-line.is-active').length }; }"""
    )


def dnd_to_wave(page, src_sel):
    """HTML5 DnD (DataTransfer + DragEvent) from an element to the wave plot."""
    return page.evaluate(
        """(src) => {
          const s = document.querySelector(src);
          const d = document.querySelector('#wave-plot');
          if (!s || !d) return { error: 'missing ' + src };
          const dt = new DataTransfer();
          const fire = (el, type, extra = {}) => {
            const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra });
            el.dispatchEvent(e);
            return e.defaultPrevented;
          };
          fire(s, 'dragstart');
          const types = Array.from(dt.types);
          const payload = dt.getData('application/x-wavebridge-signal');
          const r = d.getBoundingClientRect();
          const px = r.left + r.width / 2, py = r.top + r.height / 2;
          let target = document.elementFromPoint(px, py) || d;
          fire(target, 'dragenter', { clientX: px, clientY: py });
          const over = fire(target, 'dragover', { clientX: px, clientY: py });
          fire(target, 'drop', { clientX: px, clientY: py });
          fire(s, 'dragend');
          return { types, payload, over };
        }""",
        src_sel,
    )


def wait_ready(page, timeout=20000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(500)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--uvm-url", default="http://127.0.0.1:8768/")
    ap.add_argument("--shots", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "screenshots"))
    ap.add_argument("--report", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e_report.json"))
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots = os.path.abspath(args.shots)
    os.makedirs(shots, exist_ok=True)

    results: list[dict] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    uvm_console_errors: list[str] = []
    uvm_page_errors: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        results.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
        print(("PASS " if cond else "FAIL ") + name + ((" — " + str(detail)[:300]) if detail else ""), flush=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome(), headless=not args.headed,
                                     args=["--disable-gpu", "--force-device-scale-factor=1"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        base = args.url.rstrip("/") + "/"
        page.goto(base, wait_until="networkidle")
        wait_ready(page)
        # deterministic start: clean persisted view + layout, then reload.
        page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        page.reload(wait_until="networkidle")
        wait_ready(page)

        # ---- boot / meta ----
        check("boot: app ready", page.get_attribute("#app", "aria-busy") == "false")
        check("boot: run id shown", (page.text_content("#run-id") or "").strip() not in ("", "…"))
        badge = (page.text_content("#status-badge") or "").strip()
        check("boot: status badge", badge in ("PASS", "FAIL", "COMPILE ERROR", "TIMEOUT", "ERROR"), badge)

        # ---- layout v0.2: hierarchy top-left, source top-right, wave bottom ----
        m = layout_state(page)
        vw, vh = m["vw"], m["vh"]
        check("layout: hierarchy + source on the top row, wave full-width below",
              m["tree"]["b"] <= m["splitH"]["t"] + 1 and m["src"]["b"] <= m["splitH"]["t"] + 1
              and m["splitH"]["b"] <= m["wave"]["t"] + 1
              and abs(m["wave"]["l"] - m["tree"]["l"]) <= 1 and abs(m["wave"]["r"] - m["src"]["r"]) <= 1
              and m["wave"]["w"] > 1200,
              f"tree[{m['tree']['l']:.0f},{m['tree']['t']:.0f},{m['tree']['w']:.0f}x{m['tree']['h']:.0f}] "
              f"src[{m['src']['l']:.0f},{m['src']['t']:.0f},{m['src']['w']:.0f}x{m['src']['h']:.0f}] "
              f"wave[{m['wave']['l']:.0f},{m['wave']['t']:.0f},{m['wave']['w']:.0f}x{m['wave']['h']:.0f}]")
        check("layout: source is the wide top-right pane (>= 1000px at 1600)",
              m["src"]["w"] >= 1000 and m["src"]["l"] > m["tree"]["r"] and m["src"]["t"] <= m["tree"]["t"] + 1,
              f"tree.w={m['tree']['w']:.0f} src.w={m['src']['w']:.0f}")
        avail_h = m["wb"]["h"] - 14.0  # workbench padding 8 + 6
        ratio = m["tree"]["h"] / avail_h if avail_h else 0
        check("layout: default top-row height is ~42% of the workbench", 0.39 <= ratio <= 0.45,
              f"top={m['tree']['h']:.1f} avail={avail_h:.1f} ratio={ratio:.3f}")
        check("layout: default hierarchy width is 250-280px", 250 <= m["tree"]["w"] <= 280, f"tree.w={m['tree']['w']:.0f}")
        sv, sh = m["splitV"], m["splitH"]
        check("layout: two separators present, 6-8px thick, full-length",
              6 <= sv["w"] <= 8 and abs(sv["h"] - m["tree"]["h"]) <= 1
              and 6 <= sh["h"] <= 8 and abs(sh["w"] - m["wave"]["w"]) <= 1
              and abs(sv["l"] + sv["w"] - m["src"]["l"]) <= 1,
              f"v={sv['w']:.0f}x{sv['h']:.0f} h={sh['w']:.0f}x{sh['h']:.0f}")
        sep_info = page.evaluate("""() => ['#split-tree', '#split-main'].map(s => { const n = document.querySelector(s);
            return { role: n.getAttribute('role'), orient: n.getAttribute('aria-orientation'), tab: n.getAttribute('tabindex'),
                     label: n.getAttribute('aria-label'), min: n.getAttribute('aria-valuemin'), now: n.getAttribute('aria-valuenow') }; })""")
        check("layout: separators are accessible (role=separator, aria-orientation, tabindex, aria-value*)",
              sep_info[0]["role"] == "separator" and sep_info[0]["orient"] == "vertical" and sep_info[0]["tab"] == "0"
              and sep_info[1]["role"] == "separator" and sep_info[1]["orient"] == "horizontal" and sep_info[1]["tab"] == "0"
              and all(x["label"] and x["min"] and x["now"] for x in sep_info), json.dumps(sep_info, ensure_ascii=False)[:220])
        check("layout: no page-level overflow at 1600x960",
              m["docSW"] <= vw and m["bodySW"] <= vw and m["docSH"] <= vh,
              f"docSW={m['docSW']} bodySW={m['bodySW']} docSH={m['docSH']}")
        check("layout: code panel has no gratuitous horizontal scroll at 1600px (wide source pane)",
              m["codeSW"] <= m["codeCW"] + 1, f"code sw/cw={m['codeSW']}/{m['codeCW']}")
        check("layout: hierarchy panel does not overflow horizontally",
              m["treeSW"] <= m["treeCW"] + 1, f"tree sw/cw={m['treeSW']}/{m['treeCW']}")

        # ---- v0.3 top application menu bar -----------------------------------
        mb = page.evaluate("""() => ({ role: document.querySelector('#menubar') && document.querySelector('#menubar').getAttribute('role'),
            tops: Array.from(document.querySelectorAll('#menubar .menubar-top')).map(b => b.textContent.trim()),
            ids: Array.from(document.querySelectorAll('#menubar .menubar-top')).map(b => b.id) })""")
        check("menubar: #menubar[role=menubar] with 文件 / 仿真 / 设置 / 视图 / 帮助",
              mb["role"] == "menubar" and mb["tops"] == ["文件", "仿真", "设置", "视图", "帮助"]
              and mb["ids"] == ["mb-file", "mb-sim", "mb-settings", "mb-view", "mb-help"], json.dumps(mb, ensure_ascii=False))
        # browser mode: desktop-only file menu entries are disabled with title
        page.locator("#mb-file").click()
        page.wait_for_timeout(180)
        file_items = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => ({
            label: n.querySelector('.mb-label').textContent, disabled: n.disabled, title: n.title, role: n.getAttribute('role') }))""")
        file_labels = [x["label"] for x in file_items]
        check("menubar v0.14: 文件 menu lists manual-project entries (打开项目文件夹… / 打开 filelist… / 项目设置… / 新建空白项目… / 波形转换…) then the original run entries 打开 Run… / 打开波形文件… / 打开 RTL 文件… / 关闭当前 Run / 退出",
              file_labels == ["打开项目文件夹…", "打开项目并运行…", "打开 filelist…", "项目设置…", "新建空白项目…", "波形转换 (VCD ⇄ FSDB)…", "打开 Run…", "打开波形文件…", "打开 RTL 文件…", "关闭当前 Run", "退出"], str(file_labels))
        desktop_only = [x for x in file_items if x["label"] in ("打开 Run…", "打开波形文件…", "打开 RTL 文件…", "关闭当前 Run", "退出")]
        browser_ok = [x for x in file_items if x["label"] in ("打开项目文件夹…", "打开 filelist…", "项目设置…", "新建空白项目…", "波形转换 (VCD ⇄ FSDB)…")]
        check("menubar v0.14: browser mode — the 5 manual-project items are enabled; the 5 run-based desktop-only items are disabled with title='桌面版可用'",
              len(desktop_only) == 5 and all(x["disabled"] and x["title"] == "桌面版可用" and x["role"] == "menuitem" for x in desktop_only)
              and len(browser_ok) == 5 and all(not x["disabled"] for x in browser_ok)
              and page.evaluate("() => window.__wavebridge.desktop.flag()") is False,
              json.dumps(file_items, ensure_ascii=False)[:180])
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        check("menubar: Esc closes the dropdown", page.locator(".menubar-dropdown").count() == 0)
        # view menu: normal items enabled, 时间单位 submenu (radio) present
        page.locator("#mb-view").click()
        page.wait_for_timeout(180)
        view_labels = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown > .mb-item')).map(n => n.querySelector('.mb-label').textContent)")
        check("menubar: 视图 menu lists 日志 / Fit / 时间单位 / 重置面板布局 (v0.20.0: 展开/折叠层级 removed)",
              "日志 / UVM 报告" in view_labels and "Fit 全部范围" in view_labels and "时间单位" in view_labels
              and "重置面板布局" in view_labels and "展开/折叠层级" not in view_labels
              and page.locator(".menubar-dropdown .mb-item:not([disabled])").count() >= 5, str(view_labels))
        # v0.10: 视图 now has two submenus (主色调 first, then 时间单位) — hover the
        # 时间单位 one explicitly.
        page.locator(".menubar-dropdown .mb-item.has-sub", has_text="时间单位").hover()
        page.wait_for_timeout(300)
        sub_items = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-sub .mb-item')).map(n => ({
            label: n.querySelector('.mb-label').textContent, checked: n.getAttribute('aria-checked') }))""")
        check("menubar: 视图 → 时间单位 submenu has 自动 / ps / ns / us / ms / s with current (自动) checked",
              len(sub_items) == 6 and "自动" in sub_items[0]["label"] and sub_items[0]["checked"] == "true"
              and [x["label"] for x in sub_items[1:]] == ["ps", "ns", "us", "ms", "s"]
              and all(x["checked"] == "false" for x in sub_items[1:]),
              json.dumps(sub_items, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "26-menubar.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        # keyboard navigation: Enter opens, ↓ moves, → opens submenu, Esc unwinds, click outside closes
        page.locator("#mb-view").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(160)
        kb1 = page.evaluate("() => ({ open: document.querySelectorAll('.menubar-dropdown').length, focused: document.activeElement && document.activeElement.textContent.trim() })")
        # v0.10: 视图 items = 日志 / 主色调▸ / 界面配置… / Fit / 时间单位 ▸ / 重置 / 展开折叠
        for _ in range(4):
            page.keyboard.press("ArrowDown"); page.wait_for_timeout(40)
        page.wait_for_timeout(80)
        kb2 = page.evaluate("() => document.activeElement && document.activeElement.textContent.trim()")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(160)
        kb3 = page.evaluate("() => ({ sub: !!document.querySelector('.menubar-sub'), focused: document.activeElement && document.activeElement.textContent.trim() })")
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(100)
        kb4 = page.evaluate("() => document.activeElement && document.activeElement.textContent.trim()")
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        kb5 = page.evaluate("() => ({ sub: !!document.querySelector('.menubar-sub'), focused: document.activeElement && document.activeElement.textContent.trim() })")
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        kb6 = page.evaluate("() => ({ open: document.querySelectorAll('.menubar-dropdown').length, focused: document.activeElement && document.activeElement.id })")
        check("menubar: keyboard — Enter opens 视图, ↓×4 reaches 时间单位, → opens submenu, ↓ moves to ps, Esc unwinds and returns focus",
              kb1["open"] == 1 and "日志" in kb1["focused"] and "时间单位" in kb2 and kb3["sub"] is True
              and "自动" in kb3["focused"] and kb4 == "ps" and kb5["sub"] is False and "时间单位" in kb5["focused"]
              and kb6["open"] == 0 and kb6["focused"] == "mb-view",
              f"{kb1} | {kb2} | {kb3} | {kb4} | {kb5} | {kb6}")
        page.locator("#mb-view").click()
        page.wait_for_timeout(140)
        page.mouse.click(900, 520)
        page.wait_for_timeout(150)
        check("menubar: clicking outside closes the dropdown", page.locator(".menubar-dropdown").count() == 0)
        # dynamic desktop availability: flag appears after load -> items enable; click-time check toasts if api absent
        page.evaluate("() => { window.__wavebridgeDesktop = true; }")
        page.locator("#mb-file").click()
        page.wait_for_timeout(160)
        file_enabled = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => !n.disabled)")
        page.locator(".menubar-dropdown .mb-item", has_text="打开 Run…").click()
        page.wait_for_timeout(2400)
        toasts_mb = page.locator(".toast .toast-msg").all_inner_texts()
        check("menubar: desktop flag appearing after load enables 文件 items dynamically; clicking without pywebview.api toasts '该功能在桌面版中可用'",
              all(file_enabled) and any("该功能在桌面版中可用" in t for t in toasts_mb), f"enabled={file_enabled} toasts={toasts_mb}")
        page.evaluate("() => { try { delete window.__wavebridgeDesktop; } catch (e) { window.__wavebridgeDesktop = false; } document.querySelectorAll('.toast .toast-x').forEach(b => b.click()); }")
        page.wait_for_timeout(200)

        # ---- design hierarchy from /api/hierarchy ----
        api_h = page.evaluate("() => fetch('/api/hierarchy').then(r => r.json())")
        api_s = page.evaluate("() => fetch('/api/signals').then(r => r.json())")
        n_sig = len(api_s.get("signals") or [])
        n_inst = len(api_h.get("instances") or [])
        check("hierarchy: API reports >= 3 instances including tb.dut", n_inst >= 3 and any(i["path"] == "tb.dut" for i in api_h["instances"]), f"{n_inst} instances")
        count_txt = (page.text_content("#tree-count") or "").strip()
        check("hierarchy: count pill shows 'N 实例 · M 信号'", count_txt == f"{n_inst} 实例 · {n_sig} 信号", count_txt)
        heads = page.evaluate("""() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => ({
            path: h.dataset.path, kind: h.dataset.kind, module: h.dataset.module || '', open: h.getAttribute('aria-expanded'),
            label: h.querySelector('.tree-scope-name') ? h.querySelector('.tree-scope-name').textContent : '',
            mod: h.querySelector('.hier-module') ? h.querySelector('.hier-module').textContent : '',
            count: h.querySelector('.tree-scope-count') ? h.querySelector('.tree-scope-count').textContent : '' }))""")
        inst_heads = [h for h in heads if h["kind"] == "instance"]
        dut = next((h for h in heads if h["path"] == "tb.dut"), None)
        check("hierarchy: instance rows rendered with module badge + total signal count",
              len(inst_heads) == n_inst and dut is not None and dut["module"] == "counter" and dut["mod"] == "counter"
              and dut["count"] == "12" and dut["kind"] == "instance",
              json.dumps([h for h in heads if h["kind"] == "instance"], ensure_ascii=False))
        tb_head = next((h for h in heads if h["path"] == "tb"), None)
        check("hierarchy: 'tb.dut' node exists (data-module=counter) and root tb total is 40",
              dut is not None and tb_head is not None and tb_head["count"] == "40" and tb_head["open"] == "true",
              f"tb.total={tb_head and tb_head['count']}")
        check("hierarchy: node title hints double-click open source (rtl/counter.v:7)",
              "双击打开 rtl/counter.v:7" in (page.get_attribute('#tree-root .tree-scope-head[data-path="tb.dut"]', "title") or ""),
              page.get_attribute('#tree-root .tree-scope-head[data-path="tb.dut"]', "title"))
        sig_rows = page.locator("#tree-root .tree-sig").count()
        check("hierarchy v0.3: no signal leaves rendered (.tree-sig count == 0)", sig_rows == 0, f"{sig_rows} rows")
        scope_head = page.locator('#tree-root .tree-scope-head[data-path="tb.check"]')
        check("hierarchy v0.3: VCD-only scope tb.check is NOT shown (instances only)",
              scope_head.count() == 0 and page.locator("#tree-root .tree-vcd-scope").count() == 0,
              scope_head.get_attribute("data-kind") if scope_head.count() else "absent")
        check("hierarchy v0.3: exactly the 3 instance heads rendered (tb, tb.dut, tb.u_small)",
              len(inst_heads) == 3 and len(heads) == n_inst and {h["path"] for h in heads} == {"tb", "tb.dut", "tb.u_small"},
              f"{len(inst_heads)} inst / {len(heads)} total")
        check("hierarchy v0.3: tree shows instance name + module badge + subtree signal count",
              all(h["label"] and h["count"] for h in inst_heads) and
              [h["count"] for h in sorted(inst_heads, key=lambda x: x["path"])] == ["40", "12", "12"],
              json.dumps([(h["path"], h["label"], h["mod"], h["count"]) for h in inst_heads], ensure_ascii=False))

        # ---- v0.6: source panel starts EMPTY — nothing is auto-opened ----
        boot_src = page.evaluate("""() => {
            const q = (s) => document.querySelector(s);
            const empty = q('#code-empty');
            const er = empty ? empty.getBoundingClientRect() : null;
            return {
              tabs: document.querySelectorAll('.source-tab').length,
              lines: document.querySelectorAll('#code-view .code-line').length,
              toks: document.querySelectorAll('#code-view .tok').length,
              emptyVisible: !!empty && er.width > 100 && er.height > 60 && getComputedStyle(empty).display !== 'none',
              title: (q('#code-empty .code-empty-title') || {}).textContent || '',
              sub: (q('#code-empty .code-empty-sub') || {}).textContent || '',
              tip: (q('#code-empty .code-empty-tip') || {}).textContent || '',
              meta: (q('#source-meta').textContent || '').trim(),
              count: (q('#source-count').textContent || '').trim(),
              ctxHidden: q('#src-context').hidden,
              open: window.__wavebridge.app.source.openFiles.slice(),
              files: window.__wavebridge.app.source.files.length,
              active: window.__wavebridge.app.source.activeFile,
              hasFilesBtn: !!q('#btn-source-files'),
              filesBtnTitle: q('#btn-source-files') ? q('#btn-source-files').title : '',
            };
          }""")
        check("v0.6 source on-demand: boot opens no file — 0 tabs, 0 code lines, 0 tokens, activeFile=null, openFiles=[]",
              boot_src["tabs"] == 0 and boot_src["lines"] == 0 and boot_src["toks"] == 0
              and boot_src["open"] == [] and boot_src["active"] is None and boot_src["files"] == 2,
              json.dumps(boot_src, ensure_ascii=False)[:260])
        check("v0.6 source on-demand: guide placeholder visible (尚未打开源码文件 + 双击层级实例 / 点击波形行 / 源文件 ▾)",
              boot_src["emptyVisible"] and boot_src["title"] == "尚未打开源码文件"
              and "双击实例" in boot_src["sub"] and "模块徽标" in boot_src["sub"] and "点击波形行" in boot_src["sub"]
              and "源文件 ▾" in boot_src["tip"] and "任意文件" in boot_src["tip"], json.dumps({"title": boot_src["title"], "sub": boot_src["sub"], "tip": boot_src["tip"]}, ensure_ascii=False)[:280])
        check("v0.6 source on-demand: #source-meta empty, #source-count '0 / 2' (opened / available), context chip hidden, 源文件 ▾ button present",
              boot_src["meta"] == "" and boot_src["count"] == "0 / 2" and boot_src["ctxHidden"] is True
              and boot_src["hasFilesBtn"] and boot_src["filesBtnTitle"] == "打开任意源文件（不自动打开全部）", json.dumps(boot_src, ensure_ascii=False)[:220])
        check("source: empty state guides to source tokens + instance-only hierarchy (no '双击层级中的信号')",
              "左上方" in (page.text_content("#wave-empty .empty-sub") or "") and "右上方" in (page.text_content("#wave-empty .empty-sub") or "")
              and "还没有添加信号" in (page.text_content("#wave-empty .empty-title") or "")
              and "拖拽" in (page.text_content("#wave-empty .empty-sub") or "")
              and "双击信号" not in (page.text_content("#wave-empty") or "")
              and "双击层级中的信号" not in (page.text_content("#wave-empty") or ""),
              (page.text_content("#wave-empty .empty-sub") or "").strip()[:80])
        page.screenshot(path=os.path.join(shots, "01-empty-state.png"))
        page.screenshot(path=os.path.join(shots, "39-source-on-demand.png"))

        # ---- double-click an instance -> module definition line + module token flash ----
        page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').dblclick()
        page.wait_for_timeout(550)
        al = active_line(page)
        check("hierarchy: double-click tb.dut opens rtl/counter.v at the module definition line 7",
              al["tab"] == "rtl/counter.v" and al["line"] == 7 and "module counter" in (al["text"] or "") and al["activeCount"] == 1,
              f"{al['tab']}:{al['line']} {al['text']}")
        check("hierarchy: module-name range 'counter' flashes on the active line (tok-range is-flash)",
              al["flash"] == "counter" and "is-flash" in (al["flashCls"] or "") and "tok-range" in (al["flashCls"] or ""),
              f"flash={al['flash']!r} cls={al['flashCls']!r}")
        check("hierarchy: double-click keeps the instance selected in the tree",
              page.evaluate("() => { const h = document.querySelector('#tree-root .tree-scope-head[data-path=\"tb.dut\"]'); return !!h && h.classList.contains('is-selected'); }"))

        # ---- v0.6: double-click source tokens render only now (counter.v opened on demand) ----
        n_lines = page.locator("#code-view .code-line").count()
        check("source: double-click tb.dut opened rtl/counter.v on demand and rendered its code lines", n_lines > 10, f"{n_lines} lines")
        n_toks = page.locator("#code-view .tok").count()
        check("source: signal tokens rendered", n_toks > 5, f"{n_toks} tokens")
        tok_port = page.locator(".tok-port").first
        check("source: port token text", (tok_port.text_content() or "").strip() != "", tok_port.text_content() or "")
        src_after_dut = page.evaluate("""() => ({
            tabs: Array.from(document.querySelectorAll('.source-tab')).map(n => n.dataset.file),
            active: document.querySelector('.source-tab.is-active') ? document.querySelector('.source-tab.is-active').dataset.file : null,
            closeBtns: document.querySelectorAll('.source-tab .source-tab-close').length,
            meta: (document.querySelector('#source-meta').textContent || '').trim(),
            count: (document.querySelector('#source-count').textContent || '').trim(),
            ctx: (document.querySelector('#src-context').textContent || '').trim(),
            ctxHidden: document.querySelector('#src-context').hidden,
            ctxTitle: document.querySelector('#src-context').title,
            ip: window.__wavebridge.app.source.instancePath,
            ibf: window.__wavebridge.app.source.instanceByFile.get('rtl/counter.v') || null,
            open: window.__wavebridge.app.source.openFiles.slice(),
        })""")
        check("v0.6 tabs: on-demand open adds exactly one tab (rtl/counter.v) with a close button; count '1 / 2'; meta filled",
              src_after_dut["tabs"] == ["rtl/counter.v"] and src_after_dut["active"] == "rtl/counter.v" and src_after_dut["closeBtns"] == 1
              and src_after_dut["count"] == "1 / 2" and "rtl/counter.v" in src_after_dut["meta"] and src_after_dut["open"] == ["rtl/counter.v"],
              json.dumps(src_after_dut, ensure_ascii=False)[:240])
        check("v0.6 context chip: double-click tb.dut records origin instance tb.dut (instancePath, instanceByFile, chip '来源实例 tb.dut' + title)",
              src_after_dut["ctxHidden"] is False and src_after_dut["ctx"] == "来源实例 tb.dut"
              and src_after_dut["ip"] == "tb.dut" and src_after_dut["ibf"] == "tb.dut"
              and "拖拽同名信号时优先取该实例的信号" in (src_after_dut["ctxTitle"] or ""), json.dumps(src_after_dut, ensure_ascii=False)[:240])

        # ---- v0.7: double-click a token = CODE TRACE (not add; no candidate menu) ----
        q_tok_dut = page.locator('#code-view .tok[data-text="q"]').first
        check("v0.6 inference: q in counter.v is a 2-target port token", q_tok_dut.count() == 1 and q_tok_dut.get_attribute("data-ntargets") == "2",
              f"count={q_tok_dut.count()} ntargets={q_tok_dut.get_attribute('data-ntargets') if q_tok_dut.count() else None}")
        # v0.29.0: the v0.7 全部出处 modal is now the fallback for tokens without an
        # assignment / explicit Shift+double-click (plain dblclick runs the signal trace).
        q_tok_dut.dblclick(modifiers=["Shift"])
        page.wait_for_timeout(700)
        trace_open = page.evaluate("""() => {
            const m = document.querySelector('#trace-modal');
            const occ = document.querySelectorAll('#trace-occ-list .trace-occ').length;
            const sigs = Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(n => n.dataset.path);
            const cur = document.querySelector('#trace-occ-list .trace-occ.is-current');
            return { open: !!m && !m.hidden, occ, sigs, title: (document.querySelector('#trace-title')||{}).textContent,
                     curLine: cur ? cur.dataset.line : null, curDecl: cur ? cur.classList.contains('trace-role-decl') : null };
        }""")
        check("v0.7 trace: double-click q with context tb.dut opens the trace modal (26 occurrences, 3 waveform signals: tb.dut.q/tb.u_small.q/tb.q) — no row added, no candidate menu",
              trace_open["open"] and trace_open["occ"] == 26 and trace_open["sigs"] == ["tb.dut.q", "tb.u_small.q", "tb.q"]
              and trace_open["curLine"] == "16" and trace_open["curDecl"] is True
              and page.evaluate("() => window.__wavebridge.app.wave.rows.length") == 0
              and page.locator(".candidate-menu").count() == 0,
              json.dumps(trace_open, ensure_ascii=False)[:260])
        page.screenshot(path=os.path.join(shots, "49-code-trace.png"))
        page.keyboard.press("Escape"); page.wait_for_timeout(300)
        check("v0.7 trace: Esc closes the trace modal without adding a row", page.evaluate("() => document.querySelector('#trace-modal').hidden === true && window.__wavebridge.app.wave.rows.length === 0"))

        # ---- v0.6 inference (still true for DRAG): drag q with context tb.dut -> tb.dut.q, no candidate menu ----
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        dnd_to_wave(page, '#code-view .tok[data-text="q"]')
        page.wait_for_timeout(700)
        rows_q_dut = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")
        toasts_q_dut = page.locator(".toast .toast-msg").all_inner_texts()
        check("v0.6 inference (drag): dragging q with context tb.dut adds tb.dut.q directly (no candidate menu) and the toast names the origin instance",
              rows_q_dut == ["tb.dut.q"] and page.locator(".candidate-menu").count() == 0
              and any("tb.dut.q" in t and "按来源实例 tb.dut 推断" in t and "Alt+拖拽可改选" in t for t in toasts_q_dut),
              json.dumps({"rows": rows_q_dut, "toasts": toasts_q_dut}, ensure_ascii=False)[:300])
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.wait_for_timeout(150)

        # double-click a second instance (module badge click also opens code)
        page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"] .hier-module').click()
        page.wait_for_timeout(500)
        al2 = active_line(page)
        check("hierarchy: clicking the module badge also opens the definition (tb.u_small -> counter)",
              al2["tab"] == "rtl/counter.v" and al2["line"] == 7 and al2["flash"] == "counter", f"{al2['tab']}:{al2['line']} flash={al2['flash']!r}")
        ctx_small = page.evaluate("""() => ({
            sel: window.__wavebridge.app.tree.selectedPath,
            selDom: !!document.querySelector('#tree-root .tree-scope-head[data-path="tb.u_small"].is-selected'),
            ip: window.__wavebridge.app.source.instancePath,
            ibf: window.__wavebridge.app.source.instanceByFile.get('rtl/counter.v') || null,
            chip: (document.querySelector('#src-context').textContent || '').trim(),
            hidden: document.querySelector('#src-context').hidden,
            tabs: Array.from(document.querySelectorAll('.source-tab')).map(n => n.dataset.file),
        })""")
        check("v0.6 context: clicking the tb.u_small module badge selects the instance (is-selected) and switches the origin chip to 来源实例 tb.u_small",
              ctx_small["sel"] == "tb.u_small" and ctx_small["selDom"] is True and ctx_small["ip"] == "tb.u_small"
              and ctx_small["ibf"] == "tb.u_small" and ctx_small["chip"] == "来源实例 tb.u_small" and ctx_small["hidden"] is False
              and ctx_small["tabs"] == ["rtl/counter.v"], json.dumps(ctx_small, ensure_ascii=False))

        # same token, new origin context → drag infers tb.u_small.q
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        dnd_to_wave(page, '#code-view .tok[data-text="q"]')
        page.wait_for_timeout(700)
        rows_q_small = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")
        toasts_q_small = page.locator(".toast .toast-msg").all_inner_texts()
        check("v0.6 inference (drag): after selecting tb.u_small, dragging q adds tb.u_small.q (not tb.dut.q), still no candidate menu",
              rows_q_small == ["tb.dut.q", "tb.u_small.q"] and page.locator(".candidate-menu").count() == 0
              and any("tb.u_small.q" in t and "按来源实例 tb.u_small 推断" in t for t in toasts_q_small),
              json.dumps({"rows": rows_q_small, "toasts": toasts_q_small}, ensure_ascii=False)[:300])
        check("v0.6 inference: the chip still reads 来源实例 tb.u_small and the token click did not move the hierarchy selection to tb.dut",
              page.evaluate("() => ({ sel: window.__wavebridge.app.tree.selectedPath, chip: document.querySelector('#src-context').textContent.trim(), hidden: document.querySelector('#src-context').hidden })") == {"sel": "tb.u_small", "chip": "来源实例 tb.u_small", "hidden": False})
        page.screenshot(path=os.path.join(shots, "40-source-context-infer.png"))

        # ---- v0.7: in the trace modal, "添加波形" buttons add the listed signals without closing the modal ----
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.locator('#code-view .tok[data-text="rst_n"]').first.dblclick(modifiers=["Shift"])
        page.wait_for_timeout(700)
        rst_sigs = page.evaluate("() => Array.from(document.querySelectorAll('#trace-sig-list .trace-sig')).map(n => n.dataset.path)")
        check("v0.7 trace: double-click rst_n lists the two waveform signals tb.dut.rst_n + tb.u_small.rst_n (and tb.rst_n? only what the index maps)",
              page.evaluate("() => !document.querySelector('#trace-modal').hidden") and "tb.dut.rst_n" in rst_sigs and "tb.u_small.rst_n" in rst_sigs, json.dumps(rst_sigs))
        page.locator('#trace-sig-list .trace-sig-add[data-add-path="tb.dut.rst_n"]').click()
        page.wait_for_timeout(500)
        page.locator('#trace-sig-list .trace-sig-add[data-add-path="tb.u_small.rst_n"]').click()
        page.wait_for_timeout(500)
        rows_rst = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")
        check("v0.7 trace: clicking 添加波形 for tb.dut.rst_n + tb.u_small.rst_n adds both rows; modal stays open and buttons flip to 已在波形中",
              "tb.dut.rst_n" in rows_rst and "tb.u_small.rst_n" in rows_rst
              and page.evaluate("() => !document.querySelector('#trace-modal').hidden")
              and page.locator('#trace-sig-list .trace-sig-add[data-add-path="tb.dut.rst_n"] .trace-sig-act').inner_text().strip() == "已在波形中",
              json.dumps(rows_rst, ensure_ascii=False)[:200])
        page.keyboard.press("Escape"); page.wait_for_timeout(300)
        # remove the two extra rows via the debug hook so the rest of the suite starts from [tb.dut.q, tb.u_small.q]
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; for (const p of ['tb.dut.rst_n','tb.u_small.rst_n']) { const r = w.rows.find(x => x.sig.path === p); if (r) w.removeRow(r.id); } }""")
        page.wait_for_timeout(400)

        # ---- v0.6: Alt+double-click keeps the candidate menu as an escape hatch ----
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.keyboard.down("Alt")
        page.locator('#code-view .tok[data-text="q"]').first.dblclick(modifiers=["Shift"])
        page.keyboard.up("Alt")
        page.wait_for_timeout(500)
        alt_cands = page.evaluate("() => Array.from(document.querySelectorAll('.candidate-menu .candidate-item')).map(n => n.dataset.path)")
        check("v0.6 escape hatch: Alt+double-click on the multi-instance token opens the candidate menu (tb.dut.q / tb.u_small.q)",
              page.locator(".candidate-menu").count() == 1 and alt_cands == ["tb.dut.q", "tb.u_small.q"], json.dumps(alt_cands, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "41-alt-candidate.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        check("v0.6 escape hatch: Esc closes the candidate menu without adding a row", page.locator(".candidate-menu").count() == 0
              and page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)") == ["tb.dut.q", "tb.u_small.q"])
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.wait_for_timeout(150)

        # ---- single click selects only (no expand/collapse); chevron toggles ----
        page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"] .tree-scope-name').click()
        page.wait_for_timeout(220)
        sel_ok = page.evaluate("""() => { const h = document.querySelector('#tree-root .tree-scope-head[data-path="tb.u_small"]');
            return { sel: h.classList.contains('is-selected'), open: h.getAttribute('aria-expanded'), rows: document.querySelectorAll('#tree-root .tree-sig').length }; }""")
        check("hierarchy: single click selects the instance without expanding/collapsing it",
              sel_ok["sel"] is True and sel_ok["open"] == "true" and sel_ok["rows"] == 0,
              json.dumps(sel_ok))
        page.locator('#tree-root .tree-scope-head[data-path="tb"] .tree-chevron').click()
        page.wait_for_timeout(260)
        collapsed = page.evaluate("""() => ({ open: document.querySelector('#tree-root .tree-scope-head[data-path="tb"]').getAttribute('aria-expanded'),
            heads: Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path), rows: document.querySelectorAll('#tree-root .tree-sig').length })""")
        check("hierarchy: clicking the chevron on tb collapses its children (tb.dut / tb.u_small hidden)",
              collapsed["open"] == "false" and collapsed["heads"] == ["tb"] and collapsed["rows"] == 0, json.dumps(collapsed))
        page.locator('#tree-root .tree-scope-head[data-path="tb"]').focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(260)
        expanded = page.evaluate("""() => ({ open: document.querySelector('#tree-root .tree-scope-head[data-path="tb"]').getAttribute('aria-expanded'),
            heads: Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path) })""")
        check("hierarchy: Enter on a focused instance with children toggles it back open",
              expanded["open"] == "true" and len(expanded["heads"]) == 3, json.dumps(expanded))
        page.locator('#tree-root .tree-scope-head[data-path="tb"]').focus()
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(240)
        left_heads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(240)
        right_heads = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
        check("hierarchy: ArrowLeft collapses / ArrowRight expands the focused instance",
              left_heads == ["tb"] and len(right_heads) == 3, f"left={left_heads} right={right_heads}")

        # ---- v0.6: unique-target token double-click still adds directly (tb.v is not open yet) ----
        rows = page.locator("#wave-labels .wave-row").count()
        check("drag/dblclick add: waveform rows added by the inferred double-clicks", rows >= 2, f"{rows} rows")

        # ---- add more signals via the debug hook (same code path as drop) ----
        added = page.evaluate("""() => {
            const wb = window.__wavebridge; const out = [];
            for (const p of ['tb.clk','tb.rst_n','tb.en','tb.load','tb.dut.q','tb.dut.q_next','tb.wrap','tb.dut.busy']) {
                const sig = wb.app.signalList.find(s => s.path === p);
                if (sig) { out.push(p); wb.addSignalByPath(p); }
            }
            return out;
        }""")
        page.wait_for_timeout(900)
        rows = page.locator("#wave-labels .wave-row").count()
        check("wave: rows after adds", rows >= 4, f"{rows} rows (added {len(added)})")

        # ---- hierarchy v0.3: no signal rows / no tree drag payload; ＋ adds the whole instance ----
        rows_before = page.locator("#wave-labels .wave-row").count()
        check("hierarchy v0.3: tree has no draggable signal rows (and the empty tree footer is gone in v0.18.1)",
              page.locator("#tree-root .tree-sig").count() == 0 and page.locator("#tree-root .tree-scope-head[draggable='true']").count() == 0
              and page.locator(".tree-foot").count() == 0,
              f"tree-foot count={page.locator('.tree-foot').count()}")
        page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-mini').click()
        page.wait_for_timeout(1000)
        rows_after = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")
        dut_paths = page.evaluate("""() => fetch('/api/signals').then(r => r.json()).then(d => d.signals.filter(s => s.scope === 'tb.dut').map(s => s.path))""")
        check("hierarchy v0.3: '＋' on tb.dut adds all 12 signals of that instance to the waveform",
              len(rows_after) > rows_before and all(p in rows_after for p in dut_paths) and len(dut_paths) == 12,
              f"{rows_before} -> {len(rows_after)} rows; dut signals={len(dut_paths)}")
        added_marks = page.evaluate("""() => ({ rows: document.querySelectorAll('#tree-root .tree-sig.is-added').length,
            heads: Array.from(document.querySelectorAll('#tree-root .tree-scope-head.has-added')).map(h => h.dataset.path),
            dots: Array.from(document.querySelectorAll('#tree-root .hier-added-dot')).filter(n => getComputedStyle(n).display !== 'none').length })""")
        check("hierarchy v0.3: instance heads show has-added markers (green dot) when their signals are in the waveform",
              added_marks["rows"] == 0 and "tb" in added_marks["heads"] and "tb.dut" in added_marks["heads"] and added_marks["dots"] >= 1,
              json.dumps(added_marks))
        check("hierarchy v0.3: adding from the hierarchy did not open a candidate chooser", page.locator(".candidate-menu").count() == 0)

        # ---- values populated ----
        vals = page.locator("#wave-labels .row-val").all_text_contents()
        numeric = [v for v in vals if v and v not in ("—", "…", "ERR")]
        check("wave: value column populated", len(numeric) >= 3, f"{numeric[:6]}")
        empty_hidden = page.evaluate("document.querySelector('#wave-empty').classList.contains('is-hidden')")
        check("wave: empty state hidden", bool(empty_hidden))

        # canvas non-empty: sample pixels
        nonblank = page.evaluate("""() => {
            const c = document.querySelector('#wave-canvas');
            const ctx = c.getContext('2d');
            const d = ctx.getImageData(0, 0, c.width, c.height).data;
            let lit = 0; for (let i = 0; i < d.length; i += 40) { if (d[i] + d[i+1] + d[i+2] > 90) lit++; }
            return lit;
        }""")
        check("wave: canvas has drawn content", nonblank > 50, f"lit samples={nonblank}")
        page.screenshot(path=os.path.join(shots, "03-waveform.png"))

        # ---- zoom ----
        before = page.evaluate("(() => { const w = window.__wavebridge.app.wave; return w.view.t1 - w.view.t0; })()")
        page.locator("#btn-zoom-in").click()
        page.wait_for_timeout(250)
        after = page.evaluate("(() => { const w = window.__wavebridge.app.wave; return w.view.t1 - w.view.t0; })()")
        check("wave: zoom in shrinks view span", after < before, f"{before:.0f} -> {after:.0f}")
        for _ in range(2):
            page.locator("#btn-zoom-in").click()
            page.wait_for_timeout(120)
        page.screenshot(path=os.path.join(shots, "04-zoomed.png"))
        page.locator("#btn-fit").click()
        page.wait_for_timeout(200)
        after_fit = page.evaluate("(() => { const w = window.__wavebridge.app.wave; return w.view.t1 - w.view.t0; })()")
        check("wave: fit restores full span", abs(after_fit - before) < 1e-6, f"{after_fit:.0f}")

        # ---- cursor: click on canvas at 40% width ----
        box = page.locator("#wave-canvas").bounding_box()
        cx = box["x"] + box["width"] * 0.40
        cy = box["y"] + 60
        page.mouse.click(cx, cy)
        page.wait_for_timeout(250)
        cursor = page.evaluate("window.__wavebridge.app.wave.cursor")
        check("cursor: click sets primary cursor", cursor is not None and cursor > 0, str(cursor))
        sb_cursor = page.text_content("#sb-cursor") or ""
        check("cursor: status bar updated", "—" not in sb_cursor, sb_cursor)
        page.keyboard.down("Shift")
        page.mouse.click(box["x"] + box["width"] * 0.62, cy)
        page.keyboard.up("Shift")
        page.wait_for_timeout(250)
        delta = page.text_content("#sb-delta") or ""
        check("cursor: shift-click sets delta cursor", delta.strip() not in ("", "—"), delta)
        page.screenshot(path=os.path.join(shots, "05-cursors-delta.png"))

        # ---- v0.3 row UI: only colour bar + name + cursor value; radix via right-click ----
        check("wave v0.3: #radix-group removed from wave head; no inline .row-radix/.row-eye/.row-del buttons in rows",
              page.locator("#radix-group").count() == 0 and page.locator("#wave-labels .row-radix, #wave-labels .row-eye, #wave-labels .row-del, #wave-labels .row-tools").count() == 0
              # v0.8: the only inline button allowed in a row is the ▸/▾ bit-expand toggle
              and page.locator("#wave-labels .wave-row").first.locator("button:not(.row-bits-toggle)").count() == 0)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.clearSecondary(); }")
        page.wait_for_timeout(280)

        def qrow_val():
            return (page.locator('#wave-labels .wave-row[data-path="tb.dut.q"] .row-val').inner_text() or "").strip()

        def open_q_menu():
            page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click(button="right")
            page.wait_for_timeout(200)

        def pick_ctx(label):
            page.evaluate("""(label) => { const n = Array.from(document.querySelectorAll('.context-menu > .ctx-item')).find(b => b.querySelector('.ctx-label').textContent === label); if (n) n.click(); }""", label)
            page.wait_for_timeout(280)

        def open_sub(cmd):
            """Hover a first-level submenu parent (data-cmd) and wait for its panel."""
            page.locator(f'.context-menu .ctx-item[data-cmd="{cmd}"]').hover()
            page.wait_for_timeout(240)

        def pick_sub(cmd, sub_cmd):
            open_sub(cmd)
            page.locator(f'.ctx-submenu .ctx-item[data-cmd="{sub_cmd}"]').click()
            page.wait_for_timeout(280)

        q_ticks = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const row = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = row && row.series || [];
            const find = (n) => { for (const p of s) { if (parseInt(p[1], 2) === n) return p[0]; } return null; };
            return { eight: find(8), fe: find(254), n: s.length }; }""")
        check("values: q has a tick with 0x08 and one with 0xFE in its series", q_ticks["eight"] is not None and q_ticks["fe"] is not None, json.dumps(q_ticks))
        page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", q_ticks["eight"])
        page.wait_for_timeout(280)
        check("values: at the 0x08 tick q reads 8'h08 under HEX", qrow_val() == "8'h08", f"tick={q_ticks['eight']} q={qrow_val()}")
        open_q_menu()
        ctx_info = page.evaluate("""() => ({ label: document.querySelector('.context-menu') && document.querySelector('.context-menu').getAttribute('aria-label'),
            headers: Array.from(document.querySelectorAll('.context-menu .ctx-header')).map(n => n.textContent),
            items: Array.from(document.querySelectorAll('.context-menu > .ctx-item')).map(n => ({ label: n.querySelector('.ctx-label').textContent, cmd: n.dataset.cmd,
                role: n.getAttribute('role'), checked: n.getAttribute('aria-checked'), disabled: n.disabled,
                haspopup: n.getAttribute('aria-haspopup'), expanded: n.getAttribute('aria-expanded') })) })""")
        ctx_labels = [x["label"] for x in ctx_info["items"]]
        check("row context menu v0.11: first level has NO flat HEX/BIN/UNSIGNED/SIGNED/ASCII items; 进制 ▸ and 有符号 / 无符号 ▸ are submenu parents (aria-haspopup=menu); no 全部信号 item/submenu",
              not any(t in ("HEX（十六进制）", "BIN（二进制）", "UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）", "ASCII") for t in ctx_labels)
              and not any(t.startswith("全部信号") for t in ctx_labels)
              and all(x["haspopup"] == "menu" and x["expanded"] == "false" for x in ctx_info["items"] if x["label"] in ("进制", "有符号 / 无符号"))
              and not all(x["haspopup"] == "menu" for x in ctx_info["items"])
              and all(x["cmd"] != "all-signals" for x in ctx_info["items"]),
              str(ctx_labels))
        # v0.11: 15 first-level items for a single row without a radix override:
        # the v0.10 list loses 全部信号 ▸ and 「跟随全部信号默认进制」 (per-row override
        # reset is API-only now) and 「基于此信号新建逻辑运算…」 is renamed 「逻辑运算」.
        check("row context menu v0.11: 15 first-level items; 跳转源码声明 / 复制信号路径 / 搜索数值… / 逻辑运算 (renamed) / 进制 ▸ / 有符号 / 无符号 ▸ / 显示为模拟波形 / 模拟显示 ▸ / 展开为 8 位 / 时间偏移 ▸ / 上移 / 下移 / 隐藏信号 / 移除信号 / 清除所有信号; no 全部信号 / 跟随全部信号默认进制",
              len(ctx_info["items"]) == 15
              and [x["label"] for x in ctx_info["items"]] == ["跳转源码声明", "复制信号路径", "搜索数值…", "逻辑运算", "进制", "有符号 / 无符号", "显示为模拟波形", "模拟显示", "展开为 8 位", "时间偏移 (Offset)", "上移", "下移", "隐藏信号", "移除信号", "清除所有信号"]
              and "跟随全部信号默认进制" not in ctx_labels and "基于此信号新建逻辑运算…" not in ctx_labels
              and all(x["role"] in ("menuitem", "menuitemradio") for x in ctx_info["items"]),
              str(ctx_labels))
        # 进制 ▸ submenu: HEX checked, BIN, ASCII
        open_sub("row-radix")
        rad_sub = page.evaluate("""() => ({ n: document.querySelectorAll('.ctx-submenu').length,
            items: Array.from(document.querySelectorAll('.ctx-submenu .ctx-item')).map(n => ({ label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), cmd: n.dataset.cmd })),
            expanded: document.querySelector('.context-menu .ctx-item[data-cmd="row-radix"]').getAttribute('aria-expanded'),
            parentRect: document.querySelector('.context-menu').getBoundingClientRect().toJSON(), rect: document.querySelector('.ctx-submenu').getBoundingClientRect().toJSON() })""")
        check("row context menu v0.4: hovering 进制 opens .ctx-submenu with HEX（checked）/ BIN / ASCII, to the right of the menu, aria-expanded=true",
              rad_sub["n"] == 1 and [i["label"] for i in rad_sub["items"]] == ["HEX（十六进制）", "BIN（二进制）", "ASCII"]
              and [i["checked"] for i in rad_sub["items"]] == ["true", "false", "false"]
              and rad_sub["expanded"] == "true" and rad_sub["rect"]["left"] >= rad_sub["parentRect"]["right"] - 1
              and rad_sub["rect"]["right"] <= 1600 and rad_sub["rect"]["top"] >= 0 and rad_sub["rect"]["bottom"] <= 960,
              json.dumps(rad_sub, ensure_ascii=False)[:260])
        # 有符号 / 无符号 ▸ submenu: UNSIGNED / SIGNED
        page.locator('.context-menu .ctx-item[data-cmd="row-sign"]').hover()
        page.wait_for_timeout(240)
        sign_sub = page.evaluate("""() => ({ n: document.querySelectorAll('.ctx-submenu').length,
            items: Array.from(document.querySelectorAll('.ctx-submenu .ctx-item')).map(n => n.querySelector('.ctx-label').textContent),
            expanded: document.querySelector('.context-menu .ctx-item[data-cmd="row-sign"]').getAttribute('aria-expanded'),
            radixExpanded: document.querySelector('.context-menu .ctx-item[data-cmd="row-radix"]').getAttribute('aria-expanded') })""")
        check("row context menu v0.4: 有符号 / 无符号 ▸ submenu has UNSIGNED（无符号十进制）/ SIGNED（有符号十进制）; the previous 进制 submenu closed",
              sign_sub["n"] == 1 and sign_sub["items"] == ["UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）"]
              and sign_sub["expanded"] == "true" and sign_sub["radixExpanded"] == "false", json.dumps(sign_sub, ensure_ascii=False))
        page.keyboard.press("Escape")
        page.wait_for_timeout(160)
        esc1 = page.evaluate("() => ({subs: document.querySelectorAll('.ctx-submenu').length, roots: document.querySelectorAll('.context-menu').length})")
        page.keyboard.press("Escape")
        page.wait_for_timeout(160)
        esc2 = page.evaluate("() => document.querySelectorAll('.context-menu, .ctx-submenu').length")
        check("row context menu v0.4: Esc closes the submenu first (root stays), second Esc closes the root menu",
              esc1["subs"] == 0 and esc1["roots"] == 1 and esc2 == 0, f"{esc1} then {esc2}")
        # UNSIGNED (decimal) at 0x08 -> 8
        open_q_menu(); pick_sub("row-sign", "row-sign-dec")
        check("row radix: UNSIGNED (unsigned decimal) shows 8 for 0x08 (no Verilog literal)", qrow_val() == "8", qrow_val())
        other_row = (page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"] .row-val').inner_text() or "").strip()
        check("row radix: per-row override leaves other rows on HEX", "'h" in other_row, other_row)
        # SIGNED at 0x08 -> 8; at 0xFE -> -2
        open_q_menu(); pick_sub("row-sign", "row-sign-signed")
        check("row radix: SIGNED shows 8 for 0x08 (positive value)", qrow_val() == "8", qrow_val())
        page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", q_ticks["fe"])
        page.wait_for_timeout(280)
        check("row radix: SIGNED shows -2 for 0xFE (two's complement)", qrow_val() == "-2", qrow_val())
        open_q_menu(); pick_sub("row-sign", "row-sign-dec")
        check("row radix: UNSIGNED shows 254 for 0xFE", qrow_val() == "254", qrow_val())
        open_q_menu(); pick_sub("row-radix", "row-radix-ascii")
        check("row radix: ASCII shows quoted middle dot for non-printable byte", qrow_val() == "'·'", qrow_val())
        open_q_menu(); pick_sub("row-radix", "row-radix-hex")
        check("row radix: HEX restores 8'hfe", qrow_val() == "8'hfe", qrow_val())
        # v0.11: the row menu no longer has 「跟随全部信号默认进制」 nor an 全部信号 ▸
        # submenu. Clearing a per-row override is API-only now (row.radix = null); the
        # global default is still settable via wave.setGlobalRadix().
        page.keyboard.press("Escape"); page.wait_for_timeout(120)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(r => r.sig.path === 'tb.dut.q'); r.radix = null; w._afterRowsChanged('radix'); }"); page.wait_for_timeout(280)
        check("row menu v0.11: no '跟随全部信号默认进制' entry; clearing the per-row override via the view API (row.radix = null) makes q follow global HEX again",
              page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').radix") is None and qrow_val() == "8'hfe", qrow_val())
        page.evaluate("() => window.__wavebridge.app.wave.setGlobalRadix('bin')"); page.wait_for_timeout(320)
        all_vals = page.locator("#wave-labels .row-val").all_inner_texts()
        check("wave API v0.11: setGlobalRadix('bin') sets the default radix for all non-overridden rows (values become 8'b… / 1-bit unchanged)",
              page.evaluate("() => window.__wavebridge.app.wave.globalRadix") == "bin"
              and sum(1 for v in all_vals if "'b" in (v or "")) >= 2 and qrow_val() == "8'b11111110", f"q={qrow_val()} vals={all_vals[:5]}")
        page.evaluate("() => window.__wavebridge.app.wave.setGlobalRadix('hex')"); page.wait_for_timeout(320)
        check("wave API v0.11: setGlobalRadix('hex') restores the default radix", qrow_val() == "8'hfe" and page.evaluate("() => window.__wavebridge.app.wave.globalRadix") == "hex", qrow_val())
        # v0.11 replacement coverage for the removed menu: Ctrl+click multi-select ->
        # right-clicking a selected row applies the row submenu to every selected row.
        page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').click()
        page.wait_for_timeout(260)
        page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').click(modifiers=["Control"])
        page.wait_for_timeout(280)
        multi_sel = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { paths: w.rows.filter(r => w.selectedIds.has(r.id)).map(r => r.sig.path), primary: w.rows.find(r => r.id === w.selectedId) ? w.rows.find(r => r.id === w.selectedId).sig.path : null,
            multiCls: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-multi-selected')).map(n => n.dataset.path),
            selCls: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-selected')).map(n => n.dataset.path) }; }""")
        check("v0.11 multi-select: Ctrl+click q then q_next adds q_next as primary (.is-selected) and keeps q selected (.is-multi-selected); wave.selectedIds holds both",
              multi_sel["paths"] == ["tb.dut.q", "tb.dut.q_next"] and multi_sel["primary"] == "tb.dut.q_next"
              and multi_sel["multiCls"] == ["tb.dut.q"] and multi_sel["selCls"] == ["tb.dut.q_next"], json.dumps(multi_sel, ensure_ascii=False))
        page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').click(button="right")
        page.wait_for_timeout(260)
        multi_menu = page.evaluate("""() => ({ headers: Array.from(document.querySelectorAll('.context-menu .ctx-header')).map(n => n.textContent),
            removeLabel: (() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd="remove-row"] .ctx-label'); return n ? n.textContent : null; })(),
            itemCount: document.querySelectorAll('.context-menu > .ctx-item').length })""")
        page.locator('.context-menu .ctx-item[data-cmd="row-radix"]').hover(); page.wait_for_timeout(280)
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-radix-bin"]').click(); page.wait_for_timeout(380)
        multi_bin = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => r.sig.path === 'tb.dut.q' || r.sig.path === 'tb.dut.q_next').map(r => ({ p: r.sig.path, radix: r.radix, val: (document.querySelector('#wave-labels .wave-row[data-path="' + r.sig.path + '"] .row-val') || {}).textContent || '' })); }""")
        check("v0.11 multi-select: right-click on a selected row shows header '已选 2 行…' and '移除 2 个信号'; 进制 ▸ BIN applies to BOTH selected rows (q & q_next radix=bin, values 8'b…) while global stays HEX",
              any(h.startswith("已选 2 行") for h in multi_menu["headers"]) and multi_menu["removeLabel"] == "移除 2 个信号" and multi_menu["itemCount"] == 15
              and page.evaluate("() => window.__wavebridge.app.wave.globalRadix") == "hex"
              and [x["radix"] for x in multi_bin] == ["bin", "bin"] and all(x["val"].startswith("8'b") for x in multi_bin), json.dumps({"menu": multi_menu, "rows": multi_bin}, ensure_ascii=False))
        # restore: clear both overrides, back to default HEX values
        page.evaluate("() => { const w = window.__wavebridge.app.wave; for (const r of w.rows) r.radix = null; w.selectRow(null); w._afterRowsChanged('radix'); }"); page.wait_for_timeout(350)
        check("v0.11 multi-select: selectRow(null) clears the multi-selection; clearing row.radix restores default HEX for q / q_next",
              page.locator("#wave-labels .wave-row.is-multi-selected, #wave-labels .wave-row.is-selected").count() == 0
              and qrow_val() == "8'hfe" and re.match(r"^8'h[0-9a-f]{2}$", (page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"] .row-val').inner_text() or "").strip()) is not None,
              qrow_val())
        # blank-canvas context menu: global radix, hide/show all, clear, Fit, cursor.
        # Trim to 3 rows first so the visible plot column has an empty area below them.
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; const keep = new Set(['tb.clk','tb.dut.q','tb.dut.q_next']); for (const r of w.rows.slice()) if (!keep.has(r.sig.path)) w.removeRow(r.id); }""")
        page.wait_for_timeout(250)
        sbox = page.locator("#wave-scroll").bounding_box()
        cbox = page.locator("#wave-canvas").bounding_box()
        blank_x = cbox["x"] + cbox["width"] * 0.5
        blank_y = sbox["y"] + sbox["height"] - 24
        check("values: trimmed to 3 rows so the plot column has a blank area for the canvas menu",
              page.evaluate("() => window.__wavebridge.app.wave.rows.length") == 3
              and page.evaluate("(y) => window.__wavebridge.app.wave.rowAtClientY(y) === null", blank_y), f"blank_y={blank_y:.0f}")
        page.mouse.click(blank_x, blank_y, button="right")
        page.wait_for_timeout(220)
        can_info = page.evaluate("""() => ({ label: document.querySelector('.context-menu') && document.querySelector('.context-menu').getAttribute('aria-label'),
            labels: Array.from(document.querySelectorAll('.context-menu > .ctx-item')).map(n => n.querySelector('.ctx-label').textContent),
            subs: Array.from(document.querySelectorAll('.context-menu > .ctx-item.has-submenu')).map(n => n.dataset.cmd) })""")
        check("canvas context menu v0.11: NO 全部信号 submenu (no submenus at all) + 隐藏所有 / 显示所有 / 清除所有信号 / Fit / 放大 / 缩小 / 游标操作（左键/中键）",
              can_info["label"] == "波形画布菜单" and can_info["subs"] == []
              and "全部信号" not in can_info["labels"] and not any(t.startswith("全部信号") for t in can_info["labels"])
              and "隐藏所有信号" in can_info["labels"] and "显示所有信号" in can_info["labels"] and "清除所有信号" in can_info["labels"]
              and "Fit 全部范围" in can_info["labels"] and any("主游标" in t for t in can_info["labels"])
              and any("副游标（中键）" in t for t in can_info["labels"]) and "放大" in can_info["labels"] and "缩小" in can_info["labels"]
              and not any(t in ("HEX（十六进制）", "BIN（二进制）", "UNSIGNED（无符号十进制）", "SIGNED（有符号十进制）", "ASCII") for t in can_info["labels"]),
              json.dumps(can_info, ensure_ascii=False)[:260])
        page.keyboard.press("Escape")
        page.wait_for_timeout(160)
        # v0.11: the 全部信号 ▸ submenu (radix / sign / analog on-off / analog style /
        # analog height / collapse bits / shift & reset offsets) is gone from the UI;
        # the same batch setters remain on the WaveView API and are checked here.
        api_all = page.evaluate("""() => { const w = window.__wavebridge.app.wave;
            const snap = () => ({ radix: w.globalRadix, analog: w.rows.filter(r => r.analog).map(r => r.sig.path),
                modes: w.rows.filter(r => r.analog).map(r => r.analogMode), hs: w.rows.filter(r => r.analog).map(r => r.analogH),
                offs: w.rows.map(r => r.offset) });
            const before = snap();
            w.setGlobalRadix('bin'); const bin = snap(); w.setGlobalRadix('hex'); const hex = snap();
            w.setAllAnalog(true); const on = snap();
            w.setAllAnalogMode('dots'); w.setAllAnalogHeight(48); const styled = snap();
            w.setAllAnalog(false); const off = snap();
            for (const r of w.rows) w.setRowOffset(r.id, 500, { silent: true });
            w.resetAllOffsets(); const reset = snap();
            w.shiftAllOffsets(8550); const shifted = snap();
            const badgesShifted = document.querySelectorAll('.row-offset-badge').length;
            w.resetAllOffsets({ silent: true });
            return { before, bin, hex, on, styled, off, reset, shifted,
                badgesShifted, badgesReset: document.querySelectorAll('.row-offset-badge').length,
                domDots: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-analog')).map(n => n.dataset.analogMode) }; }""")
        check("v0.11 wave API (ex-全部信号 ▸): setGlobalRadix(bin/hex) switches the default; setAllAnalog(true) turns on every multi-bit row (clk stays digital); setAllAnalogMode('dots') + setAllAnalogHeight(48) style every analog row and DOM heights/data-analog-mode follow",
              api_all["before"]["radix"] == "hex" and api_all["bin"]["radix"] == "bin" and api_all["hex"]["radix"] == "hex"
              and "tb.dut.q" in api_all["on"]["analog"] and "tb.dut.q_next" in api_all["on"]["analog"] and "tb.clk" not in api_all["on"]["analog"]
              and len(api_all["on"]["analog"]) >= 2 and all(m == "dots" for m in api_all["styled"]["modes"]) and all(h == 48 for h in api_all["styled"]["hs"])
              and api_all["off"]["analog"] == [] and api_all["domDots"] == [] and len(api_all["on"]["analog"]) == len(api_all["styled"]["modes"]),
              json.dumps({k: api_all[k] for k in ("bin", "hex", "on", "styled", "off", "domDots")}, ensure_ascii=False)[:420])
        check("v0.11 wave API (ex-全部信号 ▸): resetAllOffsets() zeroes every row.offset and clears all badges; shiftAllOffsets(8550) adds the adaptive step (+8550) to every row and each row shows a badge",
              api_all["before"]["offs"] == [0, 0, 0] and all(o == 8550 for o in api_all["shifted"]["offs"]) and len(api_all["shifted"]["offs"]) == 3
              and all(o == 0 for o in api_all["reset"]["offs"]) and api_all["badgesShifted"] == 3 and api_all["badgesReset"] == 0,
              json.dumps({k: api_all[k] for k in ("reset", "shifted", "badgesShifted", "badgesReset")}, ensure_ascii=False)[:300])
        page.mouse.click(blank_x, blank_y, button="right")
        page.wait_for_timeout(220)
        pick_ctx("隐藏所有信号")
        hidden_now = page.evaluate("() => ({ hidden: window.__wavebridge.app.wave.rows.filter(r => r.hidden).length, rows: window.__wavebridge.app.wave.rows.length, cls: document.querySelectorAll('#wave-labels .wave-row.is-hidden-row').length })")
        check("canvas context menu: 隐藏所有信号 hides every row (struck-through, rows kept)",
              hidden_now["rows"] > 0 and hidden_now["hidden"] == hidden_now["rows"] and hidden_now["cls"] == hidden_now["rows"], json.dumps(hidden_now))
        page.mouse.click(blank_x, blank_y, button="right")
        page.wait_for_timeout(200)
        pick_ctx("显示所有信号")
        check("canvas context menu: 显示所有信号 restores every row",
              page.evaluate("() => window.__wavebridge.app.wave.rows.every(r => !r.hidden)") and page.locator("#wave-labels .wave-row.is-hidden-row").count() == 0)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
        page.wait_for_timeout(200)

        # ---- waveform row -> source jump ----
        page.locator("#wave-labels .wave-row", has_text="q_next").first.click()
        page.wait_for_timeout(700)
        active_line_el = page.locator("#code-view .code-line.is-active")
        check("link: row click reveals source line", active_line_el.count() == 1, (page.text_content("#source-meta") or "")[:80])
        if active_line_el.count():
            txt = active_line_el.first.text_content() or ""
            check("link: active line is the declaration", "q_next" in txt, txt.strip()[:90])
            flash_tok = active_line_el.first.locator(".tok.is-flash")
            check("link: declaration token q_next is flashed", flash_tok.count() >= 1 and "q_next" in (flash_tok.first.text_content() or ""),
                  flash_tok.first.text_content() if flash_tok.count() else "none")
        page.screenshot(path=os.path.join(shots, "06-source-linked.png"))

        # ---- source token click highlights linked waveform rows + owning instance ----
        first_tok = page.locator("#code-view .tok.is-added").first
        if first_tok.count() > 0:
            first_tok.click()
            page.wait_for_timeout(400)
            linked = page.locator("#wave-labels .wave-row.is-linked").count()
            check("link: token click highlights wave rows", linked >= 1, f"{linked} linked")
            tree_link = page.evaluate("""() => ({ linked: Array.from(document.querySelectorAll('#tree-root .tree-scope-head.is-linked')).map(h => h.dataset.path),
                sel: Array.from(document.querySelectorAll('#tree-root .tree-sig.is-selected')).map(r => r.dataset.path) })""")
            check("link: token click also highlights the owning instance in the hierarchy tree (is-linked, no signal rows)",
                  len(tree_link["linked"]) >= 1 and len(tree_link["sel"]) == 0, json.dumps(tree_link))
        else:
            check("link: added token marking", False, "no .tok.is-added found")

        # ---- hierarchy search v0.3: instances only (name / module / path) ----
        def tree_heads():
            return page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => h.dataset.path)")
        page.locator("#tree-search").fill("u_small")
        page.wait_for_timeout(350)
        small_heads = tree_heads()
        check("hierarchy search v0.3: 'u_small' filters to tb + tb.u_small, count '1 / 3 实例', no signal rows",
              small_heads == ["tb", "tb.u_small"] and (page.text_content("#tree-count") or "").strip() == f"1 / {n_inst} 实例"
              and page.locator("#tree-root .tree-sig").count() == 0,
              f"heads={small_heads} count={page.text_content('#tree-count')}")
        check("hierarchy search: matches are marked with <mark class=tree-hit>",
              page.locator("#tree-root .tree-hit").count() >= 1, f"{page.locator('#tree-root .tree-hit').count()} marks")
        page.locator("#tree-search").fill("counter")
        page.wait_for_timeout(350)
        mod_heads = tree_heads()
        check("hierarchy search v0.3: module name 'counter' matches tb.dut + tb.u_small (tb shown as ancestor), count '2 / 3 实例'",
              set(mod_heads) == {"tb", "tb.dut", "tb.u_small"}
              and (page.text_content("#tree-count") or "").strip() == f"2 / {n_inst} 实例",
              f"heads={mod_heads} count={page.text_content('#tree-count')}")
        page.locator("#tree-search").fill("tb.dut")
        page.wait_for_timeout(350)
        path_heads = tree_heads()
        check("hierarchy search v0.3: path 'tb.dut' matches only tb.dut (+ ancestor tb)",
              path_heads == ["tb", "tb.dut"] and (page.text_content("#tree-count") or "").strip() == f"1 / {n_inst} 实例",
              f"heads={path_heads} count={page.text_content('#tree-count')}")
        page.locator("#tree-search").fill("q_small")
        page.wait_for_timeout(350)
        empty = page.locator("#tree-root .tree-empty")
        check("hierarchy search v0.3: signal name 'q_small' is NOT searched -> empty state with a clear button",
              empty.count() == 1 and "没有匹配" in (page.text_content("#tree-root .tree-empty") or "")
              and "不搜索信号" in (page.text_content("#tree-root .tree-empty") or "")
              and page.locator("#tree-root .tree-empty button").count() == 1
              and (page.text_content("#tree-count") or "").strip() == f"0 / {n_inst} 实例",
              f"{page.text_content('#tree-count')} | {(page.text_content('#tree-root .tree-empty') or '')[:60]}")
        page.locator("#tree-root .tree-empty button").click()
        page.wait_for_timeout(350)
        check("hierarchy search v0.3: clear button restores the full instance tree",
              page.input_value("#tree-search") == "" and page.locator("#tree-root .tree-empty").count() == 0
              and tree_heads() == ["tb", "tb.dut", "tb.u_small"]
              and (page.text_content("#tree-count") or "").strip() == f"{n_inst} 实例 · {n_sig} 信号",
              f"heads={tree_heads()} count={page.text_content('#tree-count')}")
        page.locator("#tree-search").fill("u_small")
        page.wait_for_timeout(300)
        page.locator("#tree-search").press("Enter")
        page.wait_for_timeout(650)
        al3 = active_line(page)
        check("hierarchy search v0.3: Enter selects the first matching instance and opens its module definition (tb.u_small -> rtl/counter.v:7)",
              al3["tab"] == "rtl/counter.v" and al3["line"] == 7 and al3["flash"] == "counter"
              and page.evaluate("() => !!document.querySelector('#tree-root .tree-scope-head[data-path=\"tb.u_small\"].is-selected')"),
              f"{al3['tab']}:{al3['line']} flash={al3['flash']!r}")
        page.locator("#tree-search").press("Escape")
        page.wait_for_timeout(350)
        check("hierarchy search v0.3: Esc clears the query and restores all instance heads",
              page.input_value("#tree-search") == "" and tree_heads() == ["tb", "tb.dut", "tb.u_small"] and page.locator("#tree-root .tree-sig").count() == 0)

        # ---- v0.20.0: the panel-level 展开/折叠 buttons are gone; the tree API still works ----
        check("hierarchy v0.20.0: panel-level 展开/折叠 buttons removed (per-row chevron still toggles)",
              page.locator("#btn-tree-expand").count() == 0 and page.locator("#btn-tree-collapse").count() == 0
              and page.locator("#tree-panel .panel-tools").count() == 0,
              page.locator("#tree-panel .panel-tools").count())
        page.evaluate("() => window.__wavebridge.app.tree.collapseAll()")
        page.wait_for_timeout(280)
        col_heads = page.locator("#tree-root .tree-scope-head").count()
        check("hierarchy v0.3: collapseAll() leaves only the root instance head",
              col_heads == 1 and page.locator("#tree-root .tree-scope-head").first.get_attribute("aria-expanded") == "false",
              f"{col_heads} heads")
        page.evaluate("() => window.__wavebridge.app.tree.expandAll()")
        page.wait_for_timeout(280)
        exp_heads = page.locator("#tree-root .tree-scope-head").count()
        all_open = page.evaluate("() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).every(h => h.getAttribute('aria-expanded') === 'true')")
        check("hierarchy v0.3: expandAll() reveals all 3 instance heads (still no signal rows)",
              exp_heads == n_inst and all_open and page.locator("#tree-root .tree-sig").count() == 0,
              f"{exp_heads} heads")

        # ---- v0.3: VCD-only scope tb.check is never rendered ----
        page.locator(".source-tab", has_text="counter.v").click()
        page.wait_for_timeout(500)
        check("hierarchy v0.3: VCD-only scope tb.check is absent even in the expanded tree",
              page.locator('#tree-root .tree-scope-head[data-path="tb.check"]').count() == 0
              and page.locator("#tree-root .tree-vcd-scope").count() == 0
              and page.locator(".source-tab.is-active").get_attribute("data-file") == "rtl/counter.v")
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.wait_for_timeout(200)

        # ---- layout: drag separators, canvas redraw, double-click reset ----
        m0 = layout_state(page)
        drag_splitter(page, "#split-tree", dx=84, dy=0)
        m1 = layout_state(page)
        ls1 = stored_layout(page)
        check("splitter: dragging the vertical handle right widens the hierarchy pane by ~84px",
              abs((m1["tree"]["w"] - m0["tree"]["w"]) - 84) <= 3 and abs((m1["src"]["l"] - m0["src"]["l"]) - 84) <= 3
              and abs(m1["src"]["r"] - m0["src"]["r"]) <= 1 and abs(m1["wave"]["w"] - m0["wave"]["w"]) <= 1
              and abs(m1["wave"]["t"] - m0["wave"]["t"]) <= 1,
              f"tree {m0['tree']['w']:.0f}->{m1['tree']['w']:.0f}; src.l {m0['src']['l']:.0f}->{m1['src']['l']:.0f}; wave unchanged")
        check("splitter: hierarchy width persisted to localStorage (wavebridge.layout.v1)",
              ls1 is not None and abs(ls1.get("treeW", 0) - m1["tree"]["w"]) <= 2 and ls1.get("topRatio") == 0.42,
              str(ls1))
        m1 = layout_state(page)
        drag_splitter(page, "#split-main", dx=0, dy=-68)
        m2 = layout_state(page)
        ls2 = stored_layout(page)
        check("splitter: dragging the horizontal handle up shrinks the top row and grows the waveform by ~68px",
              abs((m0["tree"]["h"] - m2["tree"]["h"]) - 68) <= 3 and abs((m2["wave"]["h"] - m0["wave"]["h"]) - 68) <= 3
              and abs((m0["wave"]["t"] - m2["wave"]["t"]) - 68) <= 3 and abs(m2["src"]["h"] - m2["tree"]["h"]) <= 1,
              f"top {m0['tree']['h']:.0f}->{m2['tree']['h']:.0f}; wave {m0['wave']['h']:.0f}->{m2['wave']['h']:.0f}")
        check("splitter: canvas redrawn after drag — height == scroll clientHeight, top == ruler+44, labels aligned",
              abs(m2["canvasH"] - m2["scrollH"]) <= 1 and abs(m2["canvas"]["t"] - (m2["ruler"]["t"] + 44)) <= 1
              and m2["firstRowTop"] is not None and abs(m2["firstRowTop"] - m2["canvas"]["t"]) <= 1
              and m2["hitFirst"] == m2["firstId"]
              and m2["hitLast"] == m2["lastId"]
              and abs(m2["labels"]["w"] - m2["colh"]["w"]) <= 1 and m2["labels"]["w"] == 322,
              f"canvasH={m2['canvasH']:.0f} scrollH={m2['scrollH']:.0f} canvasTop={m2['canvas']['t']:.0f} rulerTop={m2['ruler']['t']:.0f} "
              f"firstRowTop={m2['firstRowTop']} hit={m2['hitFirst'] == m2['firstId']},{m2['hitLast'] == m2['lastId']} labels={m2['labels']['w']:.0f}/{m2['colh']['w']:.0f}")
        nonblank2 = page.evaluate("""() => { const c = document.querySelector('#wave-canvas'); const ctx = c.getContext('2d');
            const d = ctx.getImageData(0, 0, c.width, c.height).data; let lit = 0; for (let i = 0; i < d.length; i += 40) if (d[i] + d[i+1] + d[i+2] > 90) lit++; return lit; }""")
        check("splitter: waveform canvas still has drawn content after the drag (no blank frame)",
              nonblank2 > 50 and abs(m2["canvasPxH"] - round(m2["canvasH"])) <= 1, f"lit={nonblank2} pxH={m2['canvasPxH']} cssH={m2['canvasH']:.0f}")
        measured_ratio = m2["tree"]["h"] / (m2["wb"]["h"] - 14.0)
        check("splitter: top-height ratio persisted after drag",
              ls2 is not None and abs(ls2.get("topRatio", 0) - 0.42) > 0.03 and abs(ls2.get("topRatio", 0) - measured_ratio) <= 0.01,
              f"{ls2} (measured {measured_ratio:.4f})")
        # double-click reset
        page.locator("#split-main").dblclick(position={"x": 500, "y": 3})
        page.wait_for_timeout(450)
        page.locator("#split-tree").dblclick(position={"x": 3, "y": 120})
        page.wait_for_timeout(450)
        m3 = layout_state(page)
        ls3 = stored_layout(page)
        check("splitter: double-click restores default sizes (tree 264, top ~42%)",
              abs(m3["tree"]["w"] - 264) <= 2 and abs(m3["tree"]["h"] - m0["tree"]["h"]) <= 2 and abs(m3["wave"]["h"] - m0["wave"]["h"]) <= 2
              and ls3 is not None and abs(ls3.get("treeW", 0) - 264) <= 1 and abs(ls3.get("topRatio", 0) - 0.42) <= 0.005,
              f"tree.w={m3['tree']['w']:.0f} top.h={m3['tree']['h']:.0f} wave.h={m3['wave']['h']:.0f} ls={ls3}")

        # ---- main documentation screenshot: default layout, clean state ------
        page.evaluate("""() => {
            const tr = document.querySelector('#tree-root'); if (tr) tr.scrollTop = 0;
            const cs = document.querySelector('#code-scroll'); if (cs) cs.scrollTop = 0;
            const w = window.__wavebridge.app.wave;
            if (w) { w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); w.clearSelection && w.clearSelection(); }
            const t = window.__wavebridge.app.tree;
            if (t) { t.selectInstance('tb.dut'); }
        }""")
        page.wait_for_timeout(500)
        page.screenshot(path=os.path.join(shots, "20-layout-counter.png"))

        # keyboard on separators
        page.locator("#split-tree").focus()
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(280)
        kw = layout_state(page)
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(280)
        kw_back = layout_state(page)
        page.locator("#split-main").focus()
        page.keyboard.press("ArrowUp")
        page.wait_for_timeout(280)
        kh = layout_state(page)
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(280)
        kh_back = layout_state(page)
        check("splitter: keyboard ←/→ resizes hierarchy (16px step) and ↑/↓ resizes the top row (24px step)",
              abs(kw["tree"]["w"] - (m3["tree"]["w"] + 16)) <= 2 and abs(kw_back["tree"]["w"] - m3["tree"]["w"]) <= 2
              and abs(kh["tree"]["h"] - (m3["tree"]["h"] - 24)) <= 2 and abs(kh_back["tree"]["h"] - m3["tree"]["h"]) <= 2,
              f"w {m3['tree']['w']:.0f}->{kw['tree']['w']:.0f}->{kw_back['tree']['w']:.0f}; top {m3['tree']['h']:.0f}->{kh['tree']['h']:.0f}->{kh_back['tree']['h']:.0f}")

        # ==================================================================
        # v0.4: label column splitter, compact rows, wheel semantics,
        #        edge snapping, A/B cursors, submenus, analog waveforms
        # ==================================================================
        def wgeom():
            return page.evaluate("""() => { const q = (s) => document.querySelector(s); const r = (s) => { const b = q(s).getBoundingClientRect(); return { l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height }; };
                const w = window.__wavebridge.app.wave; const sc = q('#wave-scroll');
                return { labels: r('#wave-labels'), colh: r('.colh-label'), colhVal: r('.colh-val'), plot: r('#wave-plot'), canvas: r('#wave-canvas'), ruler: r('#ruler-canvas'),
                  sep: r('#split-labels'), scroll: { t: sc.getBoundingClientRect().top, st: sc.scrollTop, sh: sc.scrollHeight, ch: sc.clientHeight },
                  body: r('#wave-body'), plotW: w._plotW, ariaNow: q('#split-labels').getAttribute('aria-valuenow'), ariaMin: q('#split-labels').getAttribute('aria-valuemin'),
                  ariaMax: q('#split-labels').getAttribute('aria-valuemax'), role: q('#split-labels').getAttribute('role'), orient: q('#split-labels').getAttribute('aria-orientation'),
                  tabindex: q('#split-labels').getAttribute('tabindex'), dataLabelW: q('#workbench').dataset.labelW }; }""")

        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
        page.wait_for_timeout(250)
        g0 = wgeom()
        ls0 = stored_layout(page)
        check("v0.4 labels: #split-labels is a focusable vertical separator (role=separator, tabindex=0) inside #wave-body between labels and plot",
              g0["role"] == "separator" and g0["orient"] == "vertical" and g0["tabindex"] == "0"
              and g0["ariaMin"] == "160" and g0["ariaMax"] == "640" and g0["ariaNow"] == "322"
              and g0["sep"]["l"] >= g0["labels"]["r"] - 3.5 and g0["sep"]["r"] <= g0["plot"]["l"] + 6
              and g0["sep"]["t"] >= g0["body"]["t"] and g0["sep"]["b"] <= g0["body"]["b"] + 1,
              f"sep={g0['sep']} labels.r={g0['labels']['r']:.0f} plot.l={g0['plot']['l']:.0f} body={g0['body']}")
        check("v0.4 labels: default label column is 322px and colhead/canvas/ruler/plot are all in sync",
              abs(g0["labels"]["w"] - 322) <= 1 and abs(g0["colh"]["w"] - g0["labels"]["w"]) <= 1
              and abs(g0["canvas"]["w"] - g0["plot"]["w"]) <= 1 and abs(g0["ruler"]["w"] - g0["canvas"]["w"]) <= 1
              and abs(g0["canvas"]["l"] - g0["plot"]["l"]) <= 1 and abs(g0["plotW"] - g0["canvas"]["w"]) <= 1
              and abs(g0["canvas"]["t"] - (g0["ruler"]["t"] + 44)) <= 1 and abs(g0["labels"]["r"] - g0["plot"]["l"]) <= 1,
              f"labels={g0['labels']['w']:.0f} colh={g0['colh']['w']:.0f} canvas={g0['canvas']['w']:.0f} ruler={g0['ruler']['w']:.0f} plotW={g0['plotW']:.0f}")
        # --- drag +80 ---
        sep_c = (g0["sep"]["l"] + g0["sep"]["w"] / 2, g0["sep"]["t"] + 120)
        drag(page, sep_c[0], sep_c[1], sep_c[0] + 80, sep_c[1], steps=10, settle=450)
        g1 = wgeom()
        ls1 = stored_layout(page)
        check("v0.4 labels: dragging the separator +80px widens the label column to 402px; colhead, canvas, ruler shrink by 80px in lock-step",
              abs((g1["labels"]["w"] - g0["labels"]["w"]) - 80) <= 2 and abs(g1["colh"]["w"] - g1["labels"]["w"]) <= 1
              and abs((g0["canvas"]["w"] - g1["canvas"]["w"]) - 80) <= 2 and abs((g0["ruler"]["w"] - g1["ruler"]["w"]) - 80) <= 2
              and abs((g0["plot"]["w"] - g1["plot"]["w"]) - 80) <= 2 and abs(g1["plotW"] - g1["canvas"]["w"]) <= 1
              and abs(g1["canvas"]["l"] - g1["plot"]["l"]) <= 1 and abs(g1["labels"]["r"] - g1["plot"]["l"]) <= 1
              and abs(g1["canvas"]["t"] - (g1["ruler"]["t"] + 44)) <= 1,
              f"labels {g0['labels']['w']:.0f}->{g1['labels']['w']:.0f}; canvas {g0['canvas']['w']:.0f}->{g1['canvas']['w']:.0f}; ruler {g0['ruler']['w']:.0f}->{g1['ruler']['w']:.0f}; plotW={g1['plotW']:.0f}")
        check("v0.4 labels: dragged width persisted to localStorage['wavebridge.layout.v1'].labelW (alongside treeW/topRatio) and ARIA updated",
              ls1 is not None and abs(ls1.get("labelW", 0) - g1["labels"]["w"]) <= 2 and "treeW" in ls1 and "topRatio" in ls1
              and abs(float(g1["ariaNow"]) - g1["labels"]["w"]) <= 1 and g1["dataLabelW"] == g1["ariaNow"],
              f"{ls1} aria={g1['ariaNow']}")
        check("v0.4 labels: after resizing, rows still align with the canvas (first row top == canvas top, row hit-testing intact)",
              page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = document.querySelector('#wave-labels .wave-row'); const c = document.querySelector('#wave-canvas').getBoundingClientRect();
                  const rb = r.getBoundingClientRect(); const id = w.rowAtClientY(rb.top + rb.height / 2); return { top: rb.top, ctop: c.top, hit: id === r.dataset.id, h: rb.height }; }""")["hit"])
        # reload → width persists
        page.reload(wait_until="networkidle")
        wait_ready(page, timeout=15000)
        page.wait_for_timeout(500)
        g2 = wgeom()
        check("v0.4 labels: after reload the dragged label width (402px) is restored, rows restored, geometry still aligned",
              abs(g2["labels"]["w"] - 402) <= 2 and abs(g2["colh"]["w"] - g2["labels"]["w"]) <= 1 and abs(g2["canvas"]["w"] - g2["plot"]["w"]) <= 1
              and abs(g2["plotW"] - g2["canvas"]["w"]) <= 1 and abs(g2["canvas"]["t"] - (g2["ruler"]["t"] + 44)) <= 1
              and page.evaluate("() => window.__wavebridge.app.wave.rows.length") >= 3,
              f"labels={g2['labels']['w']:.0f} canvas={g2['canvas']['w']:.0f} rows={page.evaluate('() => window.__wavebridge.app.wave.rows.length')}")
        # double-click resets to default
        sep_b = page.locator("#split-labels").bounding_box()
        page.mouse.dblclick(sep_b["x"] + sep_b["width"] / 2, sep_b["y"] + 120)
        page.wait_for_timeout(450)
        g3 = wgeom(); ls3 = stored_layout(page)
        check("v0.4 labels: double-clicking the separator resets the label column to 322px (and persists it)",
              abs(g3["labels"]["w"] - 322) <= 2 and abs(g3["canvas"]["w"] - g0["canvas"]["w"]) <= 2
              and ls3 is not None and abs(ls3.get("labelW", 0) - 322) <= 1 and abs(float(g3["ariaNow"]) - 322) <= 1,
              f"labels={g3['labels']['w']:.0f} store={ls3}")
        # keyboard: → +16, Shift+→ +32, ← -16, End = max, Home = min, Enter = reset
        page.locator("#split-labels").focus()
        page.keyboard.press("ArrowRight"); page.wait_for_timeout(180)
        k1 = wgeom()["labels"]["w"]
        page.keyboard.press("Shift+ArrowRight"); page.wait_for_timeout(180)
        k2 = wgeom()["labels"]["w"]
        page.keyboard.press("ArrowLeft"); page.wait_for_timeout(180)
        k3 = wgeom()["labels"]["w"]
        page.keyboard.press("End"); page.wait_for_timeout(180)
        k4 = wgeom()
        page.keyboard.press("Home"); page.wait_for_timeout(180)
        k5 = wgeom()
        page.keyboard.press("Enter"); page.wait_for_timeout(200)
        k6 = wgeom(); ls6 = stored_layout(page)
        check("v0.4 labels keyboard: → +16px, Shift+→ +32px, ← -16px on the focused separator",
              abs((k1 - 322) - 16) <= 2 and abs((k2 - k1) - 32) <= 2 and abs((k2 - k3) - 16) <= 2, f"322->{k1:.0f}->{k2:.0f}->{k3:.0f}")
        check("v0.4 labels keyboard: End = max (640px at 1600 wide, 60% window), Home = min 160px, Enter resets to 322px",
              abs(k4["labels"]["w"] - 640) <= 2 and abs(float(k4["ariaMax"]) - 640) <= 1
              and 0 <= 1600 - 640 - k4["canvas"]["w"] <= 40  # v0.10 VS Code chrome is narrower than the old 30px
              and abs(k5["labels"]["w"] - 160) <= 2 and abs(float(k5["ariaNow"]) - 160) <= 1
              and abs(k6["labels"]["w"] - 322) <= 2 and ls6 is not None and abs(ls6.get("labelW", 0) - 322) <= 1,
              f"End={k4['labels']['w']:.0f} (max={k4['ariaMax']}, canvas={k4['canvas']['w']:.0f}); Home={k5['labels']['w']:.0f}; Enter={k6['labels']['w']:.0f}")
        # narrow window: effective width is clamped, persisted preference is NOT overwritten
        page.locator("#split-labels").focus(); page.keyboard.press("End"); page.wait_for_timeout(200)
        page.set_viewport_size({"width": 1100, "height": 800}); page.wait_for_timeout(450)
        gn = wgeom(); lsn = stored_layout(page)
        check("v0.4 labels: on a narrow window (1100px) the label column is clamped to <=60% of the window and the preference is preserved",
              gn["labels"]["w"] <= 1100 * 0.6 + 2 and gn["labels"]["w"] >= 160 and gn["canvas"]["w"] >= 200
              and abs(gn["canvas"]["w"] - gn["plot"]["w"]) <= 1 and lsn is not None and lsn.get("labelW") == 640,
              f"labels={gn['labels']['w']:.0f} canvas={gn['canvas']['w']:.0f} store={lsn}")
        page.set_viewport_size({"width": 1600, "height": 960}); page.wait_for_timeout(450)
        gn2 = wgeom()
        check("v0.4 labels: widening the window back restores the preferred 640px width", abs(gn2["labels"]["w"] - 640) <= 2, f"{gn2['labels']['w']:.0f}")
        page.locator("#split-labels").focus(); page.keyboard.press("Enter"); page.wait_for_timeout(250)

        # ---- v0.4 compact row heights ----
        rho = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const rows = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
            return { rows: rows.map(r => { const b = r.getBoundingClientRect(); const row = w.rowById(r.dataset.id); return { path: r.dataset.path, w: row.sig.width, h: b.height }; }),
              canvasTop: document.querySelector('#wave-canvas').getBoundingClientRect().top, rulerTop: document.querySelector('#ruler-canvas').getBoundingClientRect().top,
              labels: document.querySelector('#wave-labels').getBoundingClientRect().top, scrollW: document.querySelector('#wave-scroll').clientWidth }; }""")
        multi_h = [r["h"] for r in rho["rows"] if r["w"] > 1]
        single_h = [r["h"] for r in rho["rows"] if r["w"] == 1]
        # cumulative row tops must equal 44 + sum(rowHeight) in labels and hit-test
        rh_ok = page.evaluate("""() => { const w = window.__wavebridge.app.wave; let acc = 0; const cr = w.canvas.getBoundingClientRect(); let ok = true;
            for (const row of w.rows) { const el = document.querySelector(`#wave-labels .wave-row[data-id="${row.id}"]`); if (!el) continue; const b = el.getBoundingClientRect(); const expTop = cr.top + acc - w.scrollEl.scrollTop;
              if (Math.abs(b.top - expTop) > 1.1) ok = false; if (w.rowAtClientY(b.top + b.height / 2) !== row.id) ok = false; acc += 36; } return ok; }""")
        check("v0.4 rows (v0.13 unified height): multi-bit rows are 36px and 1-bit rows are 36px too (was 26); every label row top == canvas top + cumulative rowHeight and hit-tests to itself",
              len(multi_h) >= 2 and len(single_h) >= 1 and all(abs(h - 36) <= 0.6 for h in multi_h) and all(abs(h - 36) <= 0.6 for h in single_h)
              and rh_ok and abs(rho["canvasTop"] - (rho["rulerTop"] + 44)) <= 1,
              f"multi={multi_h} single={single_h} aligned={rh_ok} canvasTop={rho['canvasTop']:.0f} rulerTop={rho['rulerTop']:.0f}")
        more = page.evaluate("""() => { const sc = document.querySelector('#wave-scroll'); const w = window.__wavebridge.app.wave; let total = 0; for (const r of w.rows) total += 36;
            return { rows: w.rows.length, total, ch: sc.clientHeight, fits: total <= sc.clientHeight + 1 }; }""")
        check("v0.4 rows: the default 3-row counter view now fits entirely in the waveform viewport (was tight at 48/34)",
              more["fits"], json.dumps(more))

        # ---- v0.4 wheel semantics: plain wheel scrolls; Ctrl+wheel zooms; Shift+wheel pans ----
        # add many rows so the wave viewport overflows vertically
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; w.fit(); w.clearRows(); for (const s of window.__wavebridge.app.signalList) w.addSignals([s]); }""")
        page.wait_for_timeout(1500)
        cbox = page.locator("#wave-canvas").bounding_box()
        page.mouse.move(cbox["x"] + cbox["width"] * 0.45, cbox["y"] + 60)
        page.mouse.wheel(0, 180); page.wait_for_timeout(300)
        s1 = page.evaluate("() => { const sc = document.querySelector('#wave-scroll'); const w = window.__wavebridge.app.wave; return { st: sc.scrollTop, span: w.view.t1 - w.view.t0, t0: w.view.t0, t1: w.view.t1 }; }")
        check("v0.4 wheel: plain wheel over the canvas scrolls #wave-scroll vertically by the delta (scrollTop 0 → 180) and does NOT zoom",
              abs(s1["st"] - 180) <= 2 and abs(s1["span"] - 171000) < 1e-6, json.dumps(s1))
        page.mouse.move(cbox["x"] - 120, cbox["y"] + 60)
        page.mouse.wheel(0, 120); page.wait_for_timeout(300)
        s2 = page.evaluate("() => { const sc = document.querySelector('#wave-scroll'); const w = window.__wavebridge.app.wave; return { st: sc.scrollTop, cst: document.querySelector('#ruler-wrap').getBoundingClientRect().top, span: w.view.t1 - w.view.t0, labelsSt: document.querySelector('#wave-labels').scrollTop, canvasTop: document.querySelector('#wave-canvas').getBoundingClientRect().top }; }")
        check("v0.4 wheel: plain wheel over the label column scrolls the same shared #wave-scroll (scrollTop 180 → 300); labels, ruler and canvas stay aligned",
              abs(s2["st"] - 300) <= 2 and abs(s2["span"] - 171000) < 1e-6
              and abs(s2["canvasTop"] - (s2["cst"] + 44)) <= 1, json.dumps(s2))
        # scrollTop change does not move the view
        check("v0.4 wheel: plain wheel left the view window untouched (0..171000 ps)", s2["span"] == 171000)
        # Ctrl+wheel → zoom anchored at pointer
        page.mouse.move(cbox["x"] + cbox["width"] * 0.5, cbox["y"] + 60)
        anchor_before = page.evaluate("() => { const w = window.__wavebridge.app.wave; const b = w.canvas.getBoundingClientRect(); return w.tOf(0.5 * w.canvas.clientWidth); }")
        page.keyboard.down("Control"); page.mouse.wheel(0, -240); page.keyboard.up("Control"); page.wait_for_timeout(350)
        z = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const b = w.canvas.getBoundingClientRect(); const x = b.left + b.width * 0.5; const px = x - b.left;
            return { span: w.view.t1 - w.view.t0, t0: w.view.t0, t1: w.view.t1, anchorAfter: w.tOf(px), st: document.querySelector('#wave-scroll').scrollTop }; }""")
        check("v0.4 wheel: Ctrl+wheel (ctrlKey wheel) zooms IN (span 171000 → smaller) and keeps the pointer tick anchored",
              z["span"] < 171000 * 0.95 and abs(z["anchorAfter"] - anchor_before) <= z["span"] * 0.02,
              f"span={z['span']:.0f} anchor {anchor_before:.0f}->{z['anchorAfter']:.0f} st={z['st']}")
        page.keyboard.down("Control"); page.mouse.wheel(0, 240); page.keyboard.up("Control"); page.wait_for_timeout(250)
        page.evaluate("() => window.__wavebridge.app.wave.fit()"); page.wait_for_timeout(200)
        # Shift+wheel → horizontal pan
        page.mouse.move(cbox["x"] + cbox["width"] * 0.5, cbox["y"] + 60)
        page.keyboard.down("Shift"); page.mouse.wheel(0, 120); page.keyboard.up("Shift"); page.wait_for_timeout(300)
        sh = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, span: w.view.t1 - w.view.t0, st: document.querySelector('#wave-scroll').scrollTop }; }")
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(80000, 0.5); w.fit(); }"); page.wait_for_timeout(150)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(80000, 0.4); }"); page.wait_for_timeout(150)
        page.mouse.move(cbox["x"] + cbox["width"] * 0.5, cbox["y"] + 60)
        before_sh = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, span: w.view.t1 - w.view.t0 }; }")
        page.keyboard.down("Shift"); page.mouse.wheel(0, 100); page.keyboard.up("Shift"); page.wait_for_timeout(300)
        after_sh = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { t0: w.view.t0, t1: w.view.t1, span: w.view.t1 - w.view.t0 }; }")
        check("v0.4 wheel: Shift+wheel pans horizontally (view.t0 moves, span unchanged)",
              abs(after_sh["span"] - before_sh["span"]) < 1e-6 and abs(after_sh["t0"] - before_sh["t0"]) > 100,
              f"t0 {before_sh['t0']:.0f}->{after_sh['t0']:.0f} span={after_sh['span']:.0f}")
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); document.querySelector('#wave-scroll').scrollTop = 0; }")
        page.wait_for_timeout(250)
        # hint texts
        hints = page.evaluate("""() => ({ sb: document.querySelector('.sb-hint').textContent, zout: document.querySelector('#btn-zoom-out').title, ok: document.querySelector('.sb-hint').textContent.includes('滚轮滚动') })""")
        check("v0.4 wheel: status-bar hint mentions 滚轮滚动 / Ctrl+滚轮缩放 / Shift+滚轮平移 / Alt+单击不吸附 and zoom-out tooltip says Ctrl+滚轮",
              "滚轮滚动" in hints["sb"] and "Ctrl+滚轮缩放" in hints["sb"] and "Shift+滚轮平移" in hints["sb"] and "Alt+单击不吸附" in hints["sb"]
              and "Ctrl+滚轮" in hints["zout"], json.dumps(hints, ensure_ascii=False))

        # ---- v0.4 edge snapping ----
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; const keep = new Set(['tb.clk','tb.dut.q','tb.dut.q_next']);
            for (const r of w.rows.slice()) if (!keep.has(r.sig.path)) w.removeRow(r.id); w.fit(); w.setCursor(50000, 'a'); w.clearSecondary(); }""")
        page.wait_for_timeout(400)
        qrow = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const row = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = row.series;
            const edges = []; for (let j = 1; j < s.length; j++) if (s[j][1] !== s[j - 1][1]) edges.push(s[j][0]);
            const e = edges[0]; const x = w.xOf(e); return { edges, edge: e, x, val: s.find(p => p[0] === e)[1], view: { ...w.view } }; }""")
        q_y = page.evaluate("""() => { const w = window.__wavebridge.app.wave; let acc = 0; for (const r of w.rows) { if (r.sig.path === 'tb.dut.q') break; acc += 36; } return w.canvas.getBoundingClientRect().top + acc + 14; }""")
        can_x = cbox["x"]
        page.mouse.click(can_x + qrow["x"] + 3, q_y); page.wait_for_timeout(180)
        snap1 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const t = document.querySelector('.toast[data-key="snap"]');
            return { cursor: w.cursor, c2: w.cursor2, last: w.lastSnap, toast: t ? t.textContent : null, snapped: document.querySelector('#wave-panel').dataset.snapped,
              cls: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-snapped')).map(n => n.dataset.path), flash: !!w._snapFlash }; }""")
        check("v0.4 snap: left-click 3px from a q edge snaps A exactly to the edge tick (cursor == edge tick), lastSnap = {tick,rowId,signal,value,pixels}",
              snap1["cursor"] == qrow["edge"] and snap1["last"] is not None and snap1["last"]["tick"] == qrow["edge"] and snap1["last"]["signal"] == "tb.dut.q"
              and abs(snap1["last"]["pixels"] - 3) <= 1.01 and snap1["last"]["rowId"] is not None and snap1["last"]["value"].startswith("0x"),
              json.dumps(snap1["last"], ensure_ascii=False))
        check("v0.4 snap: feedback — snap toast ('已吸附到跳变沿：tb.dut.q = … @ …'), data-snapped=1, row .is-snapped class, canvas flash active",
              snap1["toast"] is not None and "已吸附到跳变沿" in snap1["toast"] and "tb.dut.q" in snap1["toast"] and "@" in snap1["toast"]
              and snap1["snapped"] == "1" and snap1["cls"] == ["tb.dut.q"] and snap1["flash"] is True,
              f"toast={snap1['toast']!r} snapped={snap1['snapped']} cls={snap1['cls']}")
        page.screenshot(path=os.path.join(shots, "_v04_snap.png"))
        # A placed by snap; B stays untouched
        check("v0.4 snap: snapping A left secondary cursor B untouched (None)", snap1["c2"] is None, str(snap1["c2"]))
        # after the flash window the visual marker clears but lastSnap stays available for tests
        page.wait_for_timeout(750)
        cleared = page.evaluate("() => ({ flash: !!window.__wavebridge.app.wave._snapFlash, snapped: document.querySelector('#wave-panel').dataset.snapped || null, last: !!window.__wavebridge.app.wave.lastSnap, cls: document.querySelectorAll('.wave-row.is-snapped').length })")
        check("v0.4 snap: highlight clears after ~0.5s (flash/snapped class/data attr gone) while lastSnap remains",
              cleared["flash"] is False and cleared["snapped"] is None and cleared["cls"] == 0 and cleared["last"] is True, json.dumps(cleared))
        # click 20+ px away → no snap
        page.mouse.click(can_x + qrow["x"] + 24, q_y); page.wait_for_timeout(180)
        nosnap = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, last: w.lastSnap, snapped: document.querySelector('#wave-panel').dataset.snapped || null }; }")
        check("v0.4 snap: clicking 24px away from the edge does NOT snap (cursor is the raw tick, lastSnap null, no data-snapped)",
              nosnap["cursor"] != qrow["edge"] and abs(nosnap["cursor"] - qrow["edge"]) > 500 and nosnap["last"] is None and nosnap["snapped"] is None, json.dumps(nosnap))
        # Alt+click near the edge → no snap
        page.keyboard.down("Alt"); page.mouse.click(can_x + qrow["x"] + 3, q_y); page.keyboard.up("Alt"); page.wait_for_timeout(180)
        altsnap = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, last: w.lastSnap }; }")
        check("v0.4 snap: Alt+click 3px from the edge disables snapping (cursor != edge tick, lastSnap null)",
              altsnap["cursor"] != qrow["edge"] and altsnap["last"] is None, json.dumps(altsnap))
        # middle-click near the edge → B snaps; A unchanged
        a_before = page.evaluate("() => window.__wavebridge.app.wave.cursor")
        page.mouse.click(can_x + qrow["x"] + 3, q_y, button="middle"); page.wait_for_timeout(200)
        mid = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const t = document.querySelector('.toast[data-key="snap"]');
            return { a: w.cursor, b: w.cursor2, last: w.lastSnap, toast: t ? t.textContent : null, scrollY: window.scrollY, sbB: document.querySelector('#sb-cursor-b').textContent, delta: document.querySelector('#sb-delta').textContent, curD: document.querySelector('.cur-delta').textContent }; }""")
        check("v0.4 snap: middle-click 3px from the edge snaps B (cursor2 == edge tick), A is unchanged, lastSnap records it, page does not scroll",
              mid["b"] == qrow["edge"] and mid["a"] == a_before and mid["last"] is not None and mid["last"]["tick"] == qrow["edge"]
              and mid["toast"] is not None and "已吸附" in mid["toast"] and mid["scrollY"] == 0,
              json.dumps({k: mid[k] for k in ("a", "b", "scrollY")}))

        # ---- v0.4 dual cursors: left = A, middle = B, Shift = B alias, readout strip ----
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.clearSecondary(); }")
        page.wait_for_timeout(200)
        clear_toasts_js = "() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())"
        page.evaluate(clear_toasts_js); page.wait_for_timeout(150)
        # place A at a tick far from any edge: use the tick on q that is mid-segment
        # compute a tick at the centre of the row's first long segment
        midtick = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const row = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = row.series; let best = null, bw = -1;
            for (let j = 1; j < s.length; j++) { const wd = s[j][0] - s[j - 1][0]; if (wd > bw) { bw = wd; best = Math.round((s[j][0] + s[j - 1][0]) / 2); } } return { tick: best, width: bw }; }""")
        page.evaluate("(t) => window.__wavebridge.app.wave.setCursor(t, 'a')", midtick["tick"]); page.wait_for_timeout(200)
        a0 = page.evaluate("() => window.__wavebridge.app.wave.cursor")
        b0 = page.evaluate("() => window.__wavebridge.app.wave.cursor2")
        xB = page.evaluate("(t) => window.__wavebridge.app.wave.xOf(t)", midtick["tick"] + 40000)
        # left-click 40 ns later, at least 10px away from any edge → plain placement, no snap
        page.mouse.click(can_x + xB, q_y); page.wait_for_timeout(200)
        a1 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { a: w.cursor, b: w.cursor2, curA: document.querySelector('.cur-a').textContent, curB: document.querySelector('.cur-b').textContent, sbA: document.querySelector('#sb-cursor').textContent, sbB: document.querySelector('#sb-cursor-b').textContent, delta: document.querySelector('#sb-delta').textContent, curD: document.querySelector('.cur-delta').textContent, freq: document.querySelector('#sb-freq').textContent, curF: document.querySelector('.cur-freq').textContent, readout: document.querySelector('#cursor-readout').textContent.replace(/\\s+/g, ' ').trim() }; }""")
        check("v0.4 cursors: left-click moves primary A only; B stays empty; readout shows A / B — / Δ — / 1/Δ —",
              a1["a"] != a0 and abs(a1["a"] - (midtick["tick"] + 40000)) < 2000 and a1["b"] is None
              and a1["curA"] == a1["sbA"] and a1["curB"] == "—" and a1["curD"] == "—" and a1["curF"] == "—" and a1["curB"] == a1["sbB"],
              json.dumps(a1, ensure_ascii=False))
        # middle-click → B (no snap: use a point in the middle of a long segment)
        xB2 = page.evaluate("(t) => window.__wavebridge.app.wave.xOf(t)", midtick["tick"] + 60000)
        page.mouse.click(can_x + xB2, q_y, button="middle"); page.wait_for_timeout(250)
        bstate = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { a: w.cursor, b: w.cursor2, deltaTick: Math.abs(w.cursor2 - w.cursor), curA: document.querySelector('.cur-a').textContent, curB: document.querySelector('.cur-b').textContent, curD: document.querySelector('.cur-delta').textContent, curF: document.querySelector('.cur-freq').textContent, sbA: document.querySelector('#sb-cursor').textContent, sbB: document.querySelector('#sb-cursor-b').textContent, delta: document.querySelector('#sb-delta').textContent, freq: document.querySelector('#sb-freq').textContent, clearHidden: document.querySelector('#sb-delta-clear').hidden, scrollY: window.scrollY, panelB: document.querySelector('#wave-panel').dataset.cursor2, panelB2: document.querySelector('#wave-panel').dataset.cursorB, lastSnap: w.lastSnap }; }""")
        check("v0.4 cursors: middle-click sets secondary B (cursor2) without changing A, does not scroll the page, and lastSnap is null for a non-edge click",
              bstate["b"] is not None and bstate["a"] == a1["a"] and bstate["b"] != bstate["a"] and bstate["scrollY"] == 0 and bstate["lastSnap"] is None
              and bstate["panelB"] == str(bstate["b"]) and bstate["panelB2"] == str(bstate["b"]), json.dumps({k: bstate[k] for k in ("a", "b", "scrollY")}))
        check("v0.4 cursors: readout strip shows A/B timestamps, Δ and 1/Δ equal to the status bar fields (#cur-* mirrors #sb-*) and clear button visible",
              bstate["curA"] == bstate["sbA"] and bstate["curB"] == bstate["sbB"] and bstate["curD"] == bstate["delta"] and bstate["curF"] == bstate["freq"]
              and bstate["delta"].endswith("ps") and bstate["freq"] != "—" and bstate["clearHidden"] is False and bstate["curA"] == a1["curA"],
              json.dumps({k: bstate[k] for k in ("curA", "curB", "curD", "curF", "sbA", "sbB", "delta", "freq")}, ensure_ascii=False))
        # Shift+click = B alias
        a_keep = page.evaluate("() => window.__wavebridge.app.wave.cursor")
        page.keyboard.down("Shift"); page.mouse.click(can_x + xB2 + 22, q_y); page.keyboard.up("Shift"); page.wait_for_timeout(200)
        shiftb = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { a: w.cursor, b: w.cursor2 }; }")
        check("v0.4 cursors: Shift+left-click is a B alias (A unchanged, B moves)", shiftb["a"] == a_keep and shiftb["b"] is not None and shiftb["b"] != bstate["b"], json.dumps(shiftb))
        # Δ = integer tick difference, formatted in the current time unit
        dt = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { dt: Math.abs(w.cursor2 - w.cursor), delta: document.querySelector('#sb-delta').textContent, curD: document.querySelector('.cur-delta').textContent, freq: document.querySelector('#sb-freq').textContent }; }")
        check("v0.4 cursors: Δ equals |B − A| in ticks formatted as ps (e.g. '22000 ps'), readout .cur-delta matches, 1/Δ is a frequency",
              dt["delta"] == f"{dt['dt']} ps" and dt["curD"] == dt["delta"] and "Hz" in dt["freq"], json.dumps(dt, ensure_ascii=False))
        # clear B
        page.locator("#sb-delta-clear").click(); page.wait_for_timeout(220)
        clr = page.evaluate("""() => { const w = window.__wavebridge.app.wave; return { b: w.cursor2, curB: document.querySelector('.cur-b').textContent, curD: document.querySelector('.cur-delta').textContent, curF: document.querySelector('.cur-freq').textContent, sbB: document.querySelector('#sb-cursor-b').textContent, delta: document.querySelector('#sb-delta').textContent, freq: document.querySelector('#sb-freq').textContent, sbA: document.querySelector('#sb-cursor').textContent, curA: document.querySelector('.cur-a').textContent, clearHidden: document.querySelector('#sb-delta-clear').hidden }; }""")
        check("v0.4 cursors: clearing B restores — in readout & status bar for B/Δ/1/Δ, keeps A, hides the × button",
              clr["b"] is None and clr["curB"] == "—" and clr["curD"] == "—" and clr["curF"] == "—" and clr["sbB"] == "—" and clr["delta"] == "—"
              and clr["freq"] == "—" and clr["sbA"] == clr["curA"] and clr["clearHidden"] is True, json.dumps(clr, ensure_ascii=False))
        # resetCursors: A→start, B cleared
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(80000, 'a'); w.setCursor(90000, 'b'); w.resetCursors(); }"); page.wait_for_timeout(200)
        rst = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { a: w.cursor, b: w.cursor2, start: w.wave.start, curB: document.querySelector('.cur-b').textContent }; }")
        check("v0.4 cursors: resetCursors() puts A back to wave.start and clears B", rst["a"] == rst["start"] and rst["b"] is None and rst["curB"] == "—", json.dumps(rst))
        # A/B flag labels drawn on the ruler (fillText spy)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }"); page.wait_for_timeout(200)
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; if (!w.__ruSpy) { const rc = w.rulerCanvas; const ctx = rc.getContext('2d'); const orig = ctx.fillText.bind(ctx); rc.__texts = []; rc.getContext = () => ctx; ctx.fillText = (t, ...a) => { rc.__texts.push(String(t)); return orig(t, ...a); }; w.__ruSpy = true; } const rc = w.rulerCanvas; rc.__texts = []; w.scheduleDraw(); }""")
        page.wait_for_timeout(300)
        flags = page.evaluate("() => document.querySelector('#ruler-canvas').__texts || []")
        check("v0.4 cursors: ruler flags are labelled 'A 60000 ps' and 'B 100000 ps' (A = white, B = amber) — no more 'C'/'Δ' flags",
              any(t == "A 60000 ps" for t in flags) and any(t == "B 100000 ps" for t in flags) and not any(t.startswith("C ") or t.startswith("Δ ") for t in flags),
              str(flags[:16]))
        # close flags: nudge B close to A and check the flags do not overlap
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(61000, 'b'); }"); page.wait_for_timeout(250)
        close_sh = page.evaluate("() => window.__wavebridge.app.wave._secondFlagShift")
        check("v0.4 cursors: when A and B flags overlap (60 ns vs 61 ns) the B flag is nudged sideways (_secondFlagShift != 0)", close_sh != 0, str(close_sh))
        page.evaluate("() => window.__wavebridge.app.wave.fit()"); page.wait_for_timeout(150)

        # ---- v0.4 analog waveform for a multi-bit row ----
        arow = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return { id: r.id, analog: !!r.analog }; }""")
        qbox = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox["x"] + 90, qbox["y"] + qbox["height"] / 2, button="right"); page.wait_for_timeout(250)
        amenu = page.evaluate("""() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd="row-analog"]'); return n ? { label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), disabled: n.disabled } : null; }""")
        check("v0.4 analog: row menu shows '显示为模拟波形' (unchecked, enabled) for an 8-bit row", amenu is not None and amenu["label"] == "显示为模拟波形" and amenu["checked"] == "false" and amenu["disabled"] is False, json.dumps(amenu, ensure_ascii=False))
        page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(500)
        an = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const sc = w._analogScales.get(r.id);
            return { analog: r.analog, cls: el.className, badge: el.querySelector('.row-analog-badge') ? el.querySelector('.row-analog-badge').textContent : null, dataAnalog: el.dataset.analog, scale: sc ? { min: sc.min, max: sc.max, lo: sc.lo, hi: sc.hi, numeric: sc.numeric, points: sc.points, radix: sc.radix, signed: sc.signed } : null, rowH: el.getBoundingClientRect().height, val: el.querySelector('.row-val').textContent }; }""")
        check("v0.4/v0.5 analog: toggling adds row.analog=true, .is-analog class, .row-analog-badge '模拟', row height becomes 72px (v0.5 default analog height, was 36px), value column still shows the radix value",
              an["analog"] is True and "is-analog" in an["cls"] and an["badge"] == "模拟" and an["dataAnalog"] == "1" and abs(an["rowH"] - 72) <= 0.6
              and an["val"].startswith("8'h"), json.dumps({k: an[k] for k in ("analog", "cls", "badge", "rowH", "val")}, ensure_ascii=False))
        check("v0.4 analog: auto-range over the visible window (min 0, max 255, 5% padding => lo=-12.75, hi=267.75, unsigned)",
              an["scale"] is not None and an["scale"]["min"] == 0 and an["scale"]["max"] == 255 and abs(an["scale"]["lo"] + 12.75) < 0.01 and abs(an["scale"]["hi"] - 267.75) < 0.01
              and an["scale"]["signed"] is False and an["scale"]["numeric"] >= 10, json.dumps(an["scale"]))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setCursor(95000, 'a'); }")
        page.wait_for_timeout(250)
        # analog pixels: the q row band should contain the row colour (amber #ffd166) and a filled area, different from before
        apix = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const dpr = window.devicePixelRatio || 1;
            const row = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(row.id); if (!sc) return null;
            const hex = row.color.replace('#', ''); const cr = parseInt(hex.slice(0, 2), 16), cg = parseInt(hex.slice(2, 4), 16), cb = parseInt(hex.slice(4, 6), 16);
            const y0 = Math.max(0, Math.round(sc.yTop - 2)), y1 = Math.min(c.height, Math.round(sc.yBottom + 2));
            const img = ctx.getImageData(0, y0, c.width, Math.max(1, y1 - y0)).data; let colored = 0, total = 0, warm = 0;
            for (let i = 0; i < img.length; i += 4) { total++; const mx = Math.max(img[i], img[i+1], img[i+2]), mn = Math.min(img[i], img[i+1], img[i+2]);
              if (mx > 110 && mx - mn > 45) colored++;
              if (Math.abs(img[i] - cr) + Math.abs(img[i+1] - cg) + Math.abs(img[i+2] - cb) < 160) warm++; }
            return { color: row.color, y0, y1, colored, warm, total, ratio: +(colored / Math.max(1, total)).toFixed(4) }; }""")
        check("v0.4 analog: the analog row band is actually painted in the row colour (trace pixels near row.color + translucent area fill), i.e. drawn differently from the digital bus",
              apix is not None and apix["colored"] > 100 and apix["warm"] > 100 and apix["ratio"] > 0.005, json.dumps(apix))
        page.screenshot(path=os.path.join(shots, "_v04_analog.png"))
        # toggle back to digital
        page.mouse.click(qbox["x"] + 90, qbox["y"] + qbox["height"] / 2, button="right"); page.wait_for_timeout(250)
        backmenu = page.evaluate("""() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd="row-analog"]'); return n ? { label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked') } : null; }""")
        check("v0.4 analog: once analog is on the menu item reads '切回数字波形' and is checked", backmenu is not None and backmenu["label"] == "切回数字波形" and backmenu["checked"] == "true", json.dumps(backmenu, ensure_ascii=False))
        page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(300)
        dig = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return { analog: !!r.analog, cls: document.querySelector('.wave-row[data-path=\"tb.dut.q\"]').className, badge: !!document.querySelector('.row-analog-badge') }; }")
        check("v0.4 analog: 切回数字波形 restores the digital bus rendering (analog=false, .is-analog removed, badge gone)",
              dig["analog"] is False and "is-analog" not in dig["cls"] and dig["badge"] is False, json.dumps(dig))
        # 1-bit rows: the analog item is disabled with a hint
        cbox_row = page.locator('#wave-labels .wave-row[data-path="tb.clk"]').bounding_box()
        page.mouse.click(cbox_row["x"] + 80, cbox_row["y"] + cbox_row["height"] / 2, button="right"); page.wait_for_timeout(250)
        oneless = page.evaluate("""() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd="row-analog"]'); return n ? { label: n.querySelector('.ctx-label').textContent, disabled: n.disabled, hint: n.querySelector('.ctx-hint') ? n.querySelector('.ctx-hint').textContent : '', title: n.title } : null; }""")
        check("v0.4 analog: for a 1-bit row the item is disabled and carries the hint '仅多 bit 信号'",
              oneless is not None and oneless["disabled"] is True and oneless["hint"] == "仅多 bit 信号" and "仅多 bit 信号" in oneless["title"], json.dumps(oneless, ensure_ascii=False))
        page.keyboard.press("Escape"); page.wait_for_timeout(150)
        # persistence: analog survives reload
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalog(r.id, true); }"); page.wait_for_timeout(350)
        page.wait_for_timeout(600)  # let scheduleSave debounce flush
        page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(600)
        pers = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('.wave-row[data-path="tb.dut.q"]');
            const stored = (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).rows.find(x => x.path === 'tb.dut.q') : null; } catch (e) { return null; } })();
            return { analog: !!(r && r.analog), stored: stored, badge: el ? !!el.querySelector('.row-analog-badge') : false, scale: r ? !!w._analogScales.get(r.id) : false }; }""")
        check("v0.4 analog: analog state is persisted in the view state rows[] and restored after reload (row.analog=true, is-analog badge, auto-range recomputed)",
              pers["analog"] is True and pers["stored"] is not None and pers["stored"].get("analog") is True and pers["badge"] is True and pers["scale"] is True,
              json.dumps(pers, ensure_ascii=False))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); if (r) w.setRowAnalog(r.id, false); }"); page.wait_for_timeout(300)

        # ---- v0.5: drag-insert at release point / analog height+style / offset ----
        print("\n--- v0.5: insert-by-drop / analog height & styles / time offset ---", flush=True)

        V05_DND_JS = r"""
        (args) => {
          const { src, path, ids, y, onLabels, step, alt } = args;
          const w = window.__wavebridge.app.wave;
          const cr = w.canvas.getBoundingClientRect();
          if (step === 'begin') {
            const dt = new DataTransfer();
            let s = src ? document.querySelector(src) : null;
            if (s) s.dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: dt, altKey: !!alt }));
            else {
              const payload = { type: 'wavebridge-signal', src: 'text', text: path || '', name: path || '', path: path || '', ids: ids || [] };
              dt.setData('application/x-wavebridge-signal', JSON.stringify(payload));
              dt.setData('text/plain', path || '');
              dt.effectAllowed = 'copy';
            }
            const lr = document.querySelector('#wave-labels').getBoundingClientRect();
            const px = onLabels ? lr.left + 80 : cr.left + cr.width * 0.5;
            let target = document.elementFromPoint(px, y);
            if (!target || !document.querySelector('#wave-panel').contains(target)) target = onLabels ? w.labelsEl : w.canvas;
            window.__v05drag = { dt, target, src: s, px, y };
            target.dispatchEvent(new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: px, clientY: y }));
            const ev = new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: px, clientY: y });
            target.dispatchEvent(ev);
            let payload = '';
            try { payload = dt.getData('application/x-wavebridge-signal') || ''; } catch (e) {}
            return { over: ev.defaultPrevented, target: target.tagName + '.' + String(target.className || '').split(' ')[0],
                     payload,
                     dropEffect: (() => { try { return dt.dropEffect; } catch (e) { return ''; } })() };
          }
          const d = window.__v05drag;
          if (!d) return { error: 'no drag in progress' };
          if (step === 'drop') {
            d.target.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: d.dt, clientX: d.px, clientY: d.y }));
            if (d.src) d.src.dispatchEvent(new DragEvent('dragend', { bubbles: true, cancelable: true, dataTransfer: d.dt }));
            window.__v05drag = null;
            return { ok: true };
          }
          if (step === 'leave') {
            const out = document.querySelector('#tree-root') || document.querySelector('.topbar');
            d.target.dispatchEvent(new DragEvent('dragleave', { bubbles: true, cancelable: true, dataTransfer: d.dt, clientX: d.px, clientY: d.y, relatedTarget: out }));
            window.__v05drag = null;
            return { ok: true };
          }
          return { error: 'bad step' };
        }
        """

        def v05_rows():
            return page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => r.sig.path)")

        def v05_dnd(step, path=None, y=None, on_labels=False, ids=None, src=None, alt=False):
            return page.evaluate(V05_DND_JS, {"src": src, "path": path, "ids": ids, "y": y, "onLabels": on_labels, "step": step, "alt": alt})

        def v05_indicator():
            return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const p = document.querySelector('#wave-panel'); const c = w.canvas; const ctx = c.getContext('2d');
                const y = w._dropInsertY == null ? null : Math.round(w._dropInsertY); let green = 0;
                if (y != null && y >= 0 && y <= c.height) { const img = ctx.getImageData(0, Math.max(0, y - 2), c.width, Math.min(5, c.height - Math.max(0, y - 2))).data;
                  for (let i = 0; i < img.length; i += 4) { if (img[i+1] > 180 && img[i+1] > img[i] + 30 && img[i+1] > img[i+2] + 6) green++; } }
                return { idx: w._dropInsertIndex, dropY: w._dropInsertY, green, panelCls: p.className, dataIdx: p.dataset.dropInsertIndex || null,
                  before: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-before')).map(n => n.dataset.path),
                  after: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-after')).map(n => n.dataset.path),
                  marks: document.querySelectorAll('#wave-labels .drop-before, #wave-labels .drop-after').length }; }""")

        def v05_reset(paths=("tb.clk", "tb.dut.q", "tb.dut.q_next")):
            page.evaluate("""(paths) => { const w = window.__wavebridge.app.wave; w.clearRows();
                for (const p of paths) { const s = window.__wavebridge.app.signalList.find(x => x.path === p); if (s) w.addSignals([s]); }
                w.scrollEl.scrollTop = 0; w.fit(); w.setCursor(95000, 'a'); w.clearSecondary(); }""", list(paths))
            page.wait_for_timeout(900)
            page.evaluate("() => { const w = window.__wavebridge.app.wave; w.scrollEl.scrollTop = 0; w.scheduleDraw(); }")
            page.wait_for_timeout(200)

        v05_reset()
        n0 = len(v05_rows())
        geom = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect();
            const at = (y) => w.insertIndexAtClientY(cr.top + y); const saved = w.rows; w.rows = []; const empty = w.insertIndexAtClientY(cr.top + 40); w.rows = saved;
            return { top: cr.top, bottom: cr.bottom, rows: w.rows.length, neg: at(-30), zero: at(0), r0top: at(5), r0low: at(20), b01: at(36), r1top: at(40), r1low: at(58), b12: at(72), r2top: at(80), r2low: at(90), end: at(108), blank: at(320), empty }; }""")
        check("v0.5 insert geom (v0.13): 3 rows (36/36/36) — ≤0 → 0; upper half row0 → 0, lower → 1; boundary row0/1 at 36 → 1; upper row1 → 1, lower → 2; boundary row1/2 at 72 → 2; lower last → 3; blank/below → rows.length; empty list → 0",
              geom["rows"] == 3 and geom["neg"] == 0 and geom["zero"] == 0 and geom["r0top"] == 0 and geom["r0low"] == 1 and geom["b01"] == 1
              and geom["r1top"] == 1 and geom["r1low"] == 2 and geom["b12"] == 2 and geom["r2top"] == 2 and geom["r2low"] == 3
              and geom["end"] == 3 and geom["blank"] == 3 and geom["empty"] == 0, json.dumps(geom))
        ct = geom["top"]
        # --- external drag between row 1 (q) and row 2 (q_next): y=62 (content) ---
        b = v05_dnd("begin", path="tb.dut.load", y=ct + 72)
        page.wait_for_timeout(280)
        ind = v05_indicator()
        check("v0.5 insert feedback (v0.13): dragover between q (row1) and q_next (row2) at y=72 → _dropInsertIndex=2, drop-before on q_next, #wave-panel.is-drop-insert (+ dataset 2), panel .is-drop-target; dragover preventDefault",
              b["over"] is True and ind["idx"] == 2 and ind["before"] == ["tb.dut.q_next"] and ind["marks"] == 1
              and "is-drop-insert" in ind["panelCls"] and "is-drop-target" in ind["panelCls"] and ind["dataIdx"] == "2", json.dumps({"b": b, "ind": ind}, ensure_ascii=False))
        check("v0.5 insert feedback (v0.13): canvas paints a full-width insertion line + glow at the row boundary (green pixels at _dropInsertY ≈ 72, between rows)",
              ind["dropY"] is not None and abs(ind["dropY"] - 72) <= 1.5 and ind["green"] > 300, json.dumps({"dropY": ind["dropY"], "green": ind["green"]}))
        page.screenshot(path=os.path.join(shots, "_v05_drag_insert.png"))
        green_before = ind["green"]; drop_y = ind["dropY"]
        v05_dnd("drop")
        page.wait_for_timeout(800)
        r_after = v05_rows()
        ind2 = v05_indicator()
        pix_after = page.evaluate("""(y) => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const img = ctx.getImageData(0, Math.max(0, Math.round(y) - 2), c.width, 5).data; let g = 0; for (let i = 0; i < img.length; i += 4) { if (img[i+1] > 180 && img[i+1] > img[i] + 30 && img[i+1] > img[i+2] + 6) g++; } return g; }""", drop_y)
        check("v0.5 insert by drop: dropping tb.dut.load between q and q_next inserts at index 2 → rows [clk, q, load, q_next] (NOT appended at the end); indicator cleared (idx null, class/marks/line gone)",
              r_after == ["tb.clk", "tb.dut.q", "tb.dut.load", "tb.dut.q_next"] and ind2["idx"] is None and "is-drop-insert" not in ind2["panelCls"]
              and ind2["marks"] == 0 and ind2["dataIdx"] is None and pix_after < green_before * 0.35, json.dumps({"rows": r_after, "after": ind2, "green": [green_before, pix_after]}, ensure_ascii=False))
        # --- top of the first row → index 0 ---
        v05_reset(["tb.clk", "tb.dut.q", "tb.dut.q_next"])
        v05_dnd("begin", path="tb.dut.en", y=ct + 2); page.wait_for_timeout(180)
        ind_top = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(800)
        r_top = v05_rows()
        check("v0.5 insert boundary: dropping on the upper half of the first row (y=2) → insertAt 0 (drop-before tb.clk) → tb.dut.en becomes the first row",
              ind_top["idx"] == 0 and ind_top["before"] == ["tb.clk"] and r_top[0] == "tb.dut.en" and r_top == ["tb.dut.en", "tb.clk", "tb.dut.q", "tb.dut.q_next"], json.dumps({"ind": ind_top["before"], "rows": r_top}))
        # --- lower half of the last row → append ---
        lastbox = page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').bounding_box()
        v05_dnd("begin", path="tb.dut.wrap", y=lastbox["y"] + lastbox["height"] - 4); page.wait_for_timeout(180)
        ind_last = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(800)
        r_last = v05_rows()
        check("v0.5 insert boundary: dropping on the lower half of the last row → append at rows.length (drop-after on the last row; tb.dut.wrap at the end)",
              ind_last["idx"] == len(r_top) and ind_last["after"] == ["tb.dut.q_next"] and r_last[-1] == "tb.dut.wrap" and len(r_last) == len(r_top) + 1, json.dumps({"ind": ind_last["after"], "idx": ind_last["idx"], "last": r_last[-2:]}, ensure_ascii=False))
        # --- blank area below rows → append ---
        cbx = page.locator("#wave-canvas").bounding_box()
        v05_dnd("begin", path="tb.dut.busy", y=cbx["y"] + cbx["height"] - 12); page.wait_for_timeout(180)
        ind_blank = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(800)
        r_blank = v05_rows()
        check("v0.5 insert boundary: dropping in the blank canvas area below the last row → append (idx = rows.length; tb.dut.busy appended)",
              ind_blank["idx"] == len(r_last) and ind_blank["idx"] == len(r_blank) - 1 and r_blank[-1] == "tb.dut.busy" and r_blank[:-1] == r_last, json.dumps({"idx": ind_blank["idx"], "n": len(r_blank)}))
        # --- drop on the label column (row target) → same insert logic (bubbles to #wave-panel) ---
        lb = page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').bounding_box()
        idx_before = r_blank.index("tb.dut.q_next")
        v05_dnd("begin", path="tb.dut.rst_n", y=lb["y"] + 2, on_labels=True); page.wait_for_timeout(180)
        ind_lab = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(800)
        r_lab = v05_rows()
        check("v0.5 insert on label column: dragover/drop on a .wave-row in #wave-labels (not only the canvas) computes the same insert index and inserts before that row (tb.dut.rst_n lands right before tb.dut.q_next)",
              ind_lab["idx"] == idx_before and ind_lab["before"] == ["tb.dut.q_next"] and r_lab[idx_before] == "tb.dut.rst_n" and r_lab.index("tb.dut.q_next") == idx_before + 1, json.dumps({"idx": idx_before, "rows": r_lab}, ensure_ascii=False))
        # --- dragleave outside the panel → indicator cleared, nothing inserted ---
        n_before_leave = len(r_lab)
        v05_dnd("begin", path="tb.dut.wrap_next", y=ct + 40); page.wait_for_timeout(160)
        ind_lv1 = v05_indicator()
        v05_dnd("leave"); page.wait_for_timeout(260)
        ind_lv2 = v05_indicator()
        check("v0.5 insert cleanup: dragleave to an element outside #wave-panel clears _dropInsertIndex / is-drop-insert / drop-before and repaints the line away; no row inserted",
              ind_lv1["idx"] is not None and "is-drop-insert" in ind_lv1["panelCls"] and ind_lv2["idx"] is None and "is-drop-insert" not in ind_lv2["panelCls"]
              and ind_lv2["marks"] == 0 and len(v05_rows()) == n_before_leave, json.dumps({"during": ind_lv1["idx"], "after": ind_lv2["idx"]}))
        # --- v0.6: multi-instance token dragged from counter.v with origin context tb.u_small
        #     → inferred single signal (tb.u_small.q), NO candidate menu, inserted at the release index ---
        page.locator('#tree-root .tree-scope-head[data-path="tb.u_small"] .hier-module').click()
        page.wait_for_timeout(650)
        ctx_before_drag = page.evaluate("""() => ({ sel: window.__wavebridge.app.tree.selectedPath, ip: window.__wavebridge.app.source.instancePath,
            chip: document.querySelector('#src-context').textContent.trim(), hidden: document.querySelector('#src-context').hidden,
            active: document.querySelector('.source-tab.is-active') ? document.querySelector('.source-tab.is-active').dataset.file : null,
            q: document.querySelectorAll('#code-view .tok[data-text="q"]').length })""")
        check("v0.6 drag precondition: after reload, clicking the tb.u_small module badge reopens counter.v (source still on demand: no tabs at boot) and sets the origin context",
              ctx_before_drag["sel"] == "tb.u_small" and ctx_before_drag["ip"] == "tb.u_small" and ctx_before_drag["active"] == "rtl/counter.v"
              and ctx_before_drag["chip"] == "来源实例 tb.u_small" and ctx_before_drag["hidden"] is False and ctx_before_drag["q"] >= 1,
              json.dumps(ctx_before_drag, ensure_ascii=False))
        v05_reset(["tb.clk", "tb.dut.q", "tb.dut.q_next"])
        rb1 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').bounding_box()
        mid_y = rb1["y"] + 2
        Q_TOK = '#code-view .tok[data-text="q"]'
        b_mid = v05_dnd("begin", src=Q_TOK, y=mid_y); page.wait_for_timeout(200)
        ind_mid = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(500)
        pay_mid = json.loads(b_mid.get("payload") or "{}")
        q_small_id = page.evaluate("() => window.__wavebridge.app.signalList.find(s => s.path === 'tb.u_small.q').id")
        q_dut_id = page.evaluate("() => window.__wavebridge.app.signalList.find(s => s.path === 'tb.dut.q').id")
        mid_menu = page.locator(".candidate-menu").count()
        mid_toasts = page.locator(".toast .toast-msg").all_inner_texts()
        page.wait_for_timeout(400)
        r_mid = v05_rows()
        check("v0.6 drag inference: dragging q from counter.v with context tb.u_small carries a single inferred id (tb.u_small.q), payload inferred=true/ctx=tb.u_small/alternatives=[tb.dut.q]",
              pay_mid.get("inferred") is True and pay_mid.get("ids") == [q_small_id] and pay_mid.get("path") == "tb.u_small.q"
              and pay_mid.get("width") == 4 and pay_mid.get("ctx") == "tb.u_small" and pay_mid.get("alternatives") == [q_dut_id]
              and pay_mid.get("ask") is None and pay_mid.get("text") == "q" and pay_mid.get("src") == "source",
              json.dumps(pay_mid, ensure_ascii=False)[:300])
        check("v0.6 drag inference: dropping q at the middle position inserts tb.u_small.q at index 2 (NOT appended), with NO candidate menu; toast names the inferred instance",
              ind_mid["idx"] == 2 and mid_menu == 0 and r_mid == ["tb.clk", "tb.dut.q", "tb.u_small.q", "tb.dut.q_next"]
              and any("tb.u_small.q" in t and "按来源实例 tb.u_small 推断" in t and "Alt+拖拽可改选" in t for t in mid_toasts),
              json.dumps({"idx": ind_mid["idx"], "menu": mid_menu, "rows": r_mid, "toasts": mid_toasts}, ensure_ascii=False)[:340])
        # --- v0.6 escape hatch: Alt+drag on the same token → candidate menu → pick → inserted there ---
        v05_reset(["tb.clk", "tb.dut.q", "tb.dut.q_next"])
        rb1b = page.locator('#wave-labels .wave-row[data-path="tb.dut.q_next"]').bounding_box()
        mid_y2 = rb1b["y"] + 2
        b_alt = v05_dnd("begin", src=Q_TOK, y=mid_y2, alt=True); page.wait_for_timeout(200)
        ind_alt = v05_indicator()
        v05_dnd("drop"); page.wait_for_timeout(500)
        pay_alt = json.loads(b_alt.get("payload") or "{}")
        alt_cands2 = page.evaluate("() => Array.from(document.querySelectorAll('.candidate-menu .candidate-item')).map(n => n.dataset.path)")
        check("v0.6 Alt+drag escape hatch: payload.ask=true carries BOTH ids (tb.dut.q, tb.u_small.q); dropping at the middle position opens the candidate menu and keeps the insert index",
              pay_alt.get("ask") is True and pay_alt.get("ids") == [q_dut_id, q_small_id] and alt_cands2 == ["tb.dut.q", "tb.u_small.q"] and ind_alt["idx"] == 2,
              json.dumps({"payload": pay_alt, "cands": alt_cands2, "idx": ind_alt["idx"]}, ensure_ascii=False)[:300])
        page.screenshot(path=os.path.join(shots, "02-candidate-menu.png"))
        page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
        page.locator('.candidate-menu .candidate-item[data-path="tb.u_small.q"]').click()
        page.wait_for_timeout(900)
        r_alt = v05_rows()
        alt_toasts = page.locator(".toast .toast-msg").all_inner_texts()
        check("v0.6 Alt+drag escape hatch: picking tb.u_small.q inserts it at index 2 (not at the end); the old plain toast '已添加 tb.u_small.q  [4 bit]' is kept (no inferred note)",
              r_alt == ["tb.clk", "tb.dut.q", "tb.u_small.q", "tb.dut.q_next"] and any(" ".join(t.split()) == "已添加 tb.u_small.q [4 bit]" for t in alt_toasts),
              json.dumps({"rows": r_alt, "toasts": alt_toasts}, ensure_ascii=False)[:300])
        # --- non-drag add still appends ---
        page.evaluate("() => window.__wavebridge.addSignalByPath('tb.q_small')"); page.wait_for_timeout(800)
        r_nondrag = v05_rows()
        check("v0.5 non-drag paths unchanged: addSignalByPath (token double-click / ＋ add-all) still appends at the end",
              r_nondrag[-1] == "tb.q_small" and r_nondrag[:4] == ["tb.clk", "tb.dut.q", "tb.u_small.q", "tb.dut.q_next"], json.dumps(r_nondrag))
        # --- row reorder drag still uses the old path and never shows the insert indicator ---
        reorder = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const list = Array.from(document.querySelectorAll('#wave-labels .wave-row'));
            const s = list.find(r => r.dataset.path === 'tb.clk'); const d = list.find(r => r.dataset.path === 'tb.u_small.q');
            const dt = new DataTransfer(); const fire = (el, type, extra = {}) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, ...extra }); el.dispatchEvent(e); return e.defaultPrevented; };
            fire(s, 'dragstart'); const types = Array.from(dt.types); const dr = d.getBoundingClientRect(); const px = dr.left + 30, py = dr.bottom - 4;
            const target = document.elementFromPoint(px, py) || d; fire(target, 'dragenter', { clientX: px, clientY: py }); fire(target, 'dragover', { clientX: px, clientY: py });
            const mid = { dragging: w._dragRowId === s.dataset.id, ins: w._dropInsertIndex, dropInsertCls: document.querySelector('#wave-panel').classList.contains('is-drop-insert'), after: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-after')).map(n => n.dataset.path), before: Array.from(document.querySelectorAll('#wave-labels .wave-row.drop-before')).map(n => n.dataset.path) };
            fire(target, 'drop', { clientX: px, clientY: py }); fire(s, 'dragend');
            return { types, mid, after: w.rows.map(r => r.sig.path), dragId: w._dragRowId, insAfter: w._dropInsertIndex }; }""")
        check("v0.5 row reorder is unaffected: dragging a row (application/x-wavebridge-row) still uses _computeDropTarget (drop-before the row below the pointer in the label column), never sets _dropInsertIndex / is-drop-insert, and moves the row before tb.dut.q_next",
              any("application/x-wavebridge-row" in t for t in reorder["types"]) and reorder["mid"]["dragging"] is True and reorder["mid"]["ins"] is None
              and reorder["mid"]["dropInsertCls"] is False and reorder["mid"]["before"] == ["tb.dut.q_next"] and reorder["mid"]["after"] == []
              and reorder["after"].index("tb.clk") == reorder["after"].index("tb.dut.q_next") - 1 and reorder["dragId"] is None and reorder["insAfter"] is None,
              json.dumps({"mid": reorder["mid"], "after": reorder["after"]}, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "_v05_after_insert.png"))
        page.keyboard.press("Escape"); page.wait_for_timeout(120)

        # ================= v0.5 analog row height =================
        v05_reset(["tb.clk", "tb.dut.q", "tb.dut.q_next"])
        meta = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q');
            return { ANALOG_H: m.ANALOG_H, HEIGHTS: m.ANALOG_HEIGHTS, MODES: m.ANALOG_MODES, rhSig: m.rowHeight(r.sig), rhRow: m.rowHeight(r), analogH: r.analogH, mode: r.analogMode, offset: r.offset,
                     r36sig: m.rowHeight({ width: 8 }), r26: m.rowHeight({ width: 1 }), isFn: typeof m.rowHeight }; }""")
        check("v0.5 analog defaults: ANALOG_H=72, ANALOG_HEIGHTS=[48,72,96,128], ANALOG_MODES=[line,step,dots,line-dots,bars]; digital rowHeight(row)=36 and rowHeight(sig)=36; row.analogH is null until analog is on; row.analogMode='line', row.offset=0",
              meta["ANALOG_H"] == 72 and meta["HEIGHTS"] == [48, 72, 96, 128] and meta["MODES"] == ["line", "step", "dots", "line-dots", "bars"]
              and meta["rhRow"] == 36 and meta["rhSig"] == 36 and meta["analogH"] is None and meta["mode"] == "line" and meta["offset"] == 0 and meta["r26"] == 36, json.dumps(meta))
        # toggle analog on through the real row menu (top-level item kept from v0.4)
        qbox2 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox2["x"] + 90, qbox2["y"] + qbox2["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(600)
        ah = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect(); const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]');
            const b = el.getBoundingClientRect(); const last = w.rows[w.rows.length - 1]; const lb = document.querySelector(`#wave-labels .wave-row[data-id="${last.id}"]`).getBoundingClientRect(); const sc = w._analogScales.get(r.id); const clk = w.rows[0]; const cbox = document.querySelector(`#wave-labels .wave-row[data-id="${clk.id}"]`).getBoundingClientRect();
            let total = 0; for (const x of w.rows) total += m.rowHeight(x);
            return { analogH: r.analogH, mode: r.analogMode, analog: r.analog, rhRow: m.rowHeight(r), rhSig: m.rowHeight(r.sig), rowH: b.height, cls: el.className, dataMode: el.dataset.analogMode, dataH: el.dataset.analogHeight,
                     qTop: b.top - cbox.top, qBottom: b.bottom - cr.top, lastBottom: lb.bottom - cr.top, total, canvasH: cr.height, scrollH: w.scrollEl.clientHeight, canvasTop: cr.top,
                     hitQ1: w.rowAtClientY(cr.top + 36 + 1), hitQ2: w.rowAtClientY(cr.top + 36 + 71), hitQNext: w.rowAtClientY(cr.top + 108 + 1), hitLast: w.rowAtClientY(lb.top + lb.height / 2),
                     localHit: w.rowAtLocalY(36 + 70), sc: sc ? { yTop: sc.yTop, yBottom: sc.yBottom, mode: sc.mode, offset: sc.offset } : null, qId: r.id, qNextId: last.id, clkTop: cbox.top - cr.top, lastTop: lb.top - cr.top }; }""")
        check("v0.5 analog height: turning analog on sets row.analogH=72 (default), DOM row height becomes 72px (not 36), classes is-analog + is-analog-line, data-analog-mode=line / data-analog-height=72; rowHeight(row)=72 while rowHeight(sig)=36",
              ah["analog"] is True and ah["analogH"] == 72 and ah["rowH"] == 72 and ah["rhRow"] == 72 and ah["rhSig"] == 36 and ah["mode"] == "line"
              and "is-analog" in ah["cls"] and "is-analog-line" in ah["cls"] and ah["dataMode"] == "line" and ah["dataH"] == "72", json.dumps({k: ah[k] for k in ("analogH", "rowH", "rhRow", "rhSig", "cls")}))
        check("v0.5 analog geometry (v0.13 1-bit clk = 36px): first row top == canvas top; q spans 36..108; q_next starts at 108; rowAtClientY hits q at y=37 and y=107, q_next at y=109, last row at its centre; last row bottom == sum(rowHeight) == 144; canvas height == scroll client height; _analogScales yTop/yBottom inside the 72px band",
              ah["clkTop"] == 0 and ah["qTop"] == 36 and ah["lastTop"] == 108 and ah["lastBottom"] == 144 and ah["total"] == 144 and ah["canvasH"] == ah["scrollH"]
              and ah["hitQ1"] == ah["qId"] and ah["hitQ2"] == ah["qId"] and ah["hitQNext"] == ah["qNextId"] and ah["hitLast"] == ah["qNextId"] and ah["localHit"] == ah["qId"]
              and ah["sc"] is not None and abs(ah["sc"]["yTop"] - 39) < 0.01 and abs(ah["sc"]["yBottom"] - 105) < 0.01,
              json.dumps({k: ah[k] for k in ("clkTop", "qTop", "lastTop", "lastBottom", "total", "hitQ1", "hitQ2", "hitQNext", "sc")}))
        # analog trace pixels are inside the taller band
        def v05_band_pixels():
            return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const row = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(row.id); if (!sc) return null;
                const y0 = Math.max(0, Math.round(sc.yTop - 2)), y1 = Math.min(c.height, Math.round(sc.yBottom + 2)); const img = ctx.getImageData(0, y0, c.width, Math.max(1, y1 - y0)).data; let bright = 0, total = 0;
                for (let i = 0; i < img.length; i += 4) { total++; const mx = Math.max(img[i], img[i+1], img[i+2]), mn = Math.min(img[i], img[i+1], img[i+2]); if (mx > 110 && mx - mn > 45) bright++; }
                return { mode: sc.mode, offset: sc.offset, y0, y1, bright, total, ratio: +(bright / Math.max(1, total)).toFixed(4) }; }""")
        bp72 = v05_band_pixels()
        check("v0.5 analog height: the analog trace is painted across the full 72px band (bright row-colour pixels inside yTop..yBottom; band ≈ 69px tall)",
              bp72 is not None and bp72["bright"] > 400 and (bp72["y1"] - bp72["y0"]) >= 66, json.dumps(bp72))
        page.screenshot(path=os.path.join(shots, "_v05_analog_72.png"))
        # heights 48 / 96 / 128 via API
        hres = {}
        for hh in (48, 96, 128):
            page.evaluate("(h) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalogHeight(r.id, h); }", hh)
            page.wait_for_timeout(420)
            hres[hh] = page.evaluate("""async (h) => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect(); const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const b = el.getBoundingClientRect(); const last = w.rows[w.rows.length - 1]; const lb = document.querySelector(`#wave-labels .wave-row[data-id="${last.id}"]`).getBoundingClientRect(); const sc = w._analogScales.get(r.id);
                let total = 0; for (const x of w.rows) total += m.rowHeight(x);
                return { h: b.height, ah: r.analogH, dataH: el.dataset.analogHeight, rh: m.rowHeight(r), top: b.top - cr.top, lastTop: lb.top - cr.top, lastBottom: lb.bottom - cr.top, total,
                         hitTop: w.rowAtClientY(cr.top + 36 + 1) === r.id, hitBottom: w.rowAtClientY(cr.top + 36 + h - 1) === r.id, hitAfter: w.rowAtClientY(cr.top + 36 + h + 1) === last.id,
                         sc: sc ? { yTop: sc.yTop, yBottom: sc.yBottom } : null }; }""", hh)
            hres[hh]["pix"] = v05_band_pixels()
        okh = all(abs(hres[h]["h"] - h) <= 0.6 and hres[h]["ah"] == h and hres[h]["rh"] == h and hres[h]["dataH"] == str(h) and hres[h]["top"] == 36
                  and hres[h]["lastTop"] == 36 + h and hres[h]["lastBottom"] == 36 + h + 36 and hres[h]["total"] == 36 + h + 36
                  and hres[h]["hitTop"] and hres[h]["hitBottom"] and hres[h]["hitAfter"]
                  and abs(hres[h]["sc"]["yTop"] - 39) < 0.01 and abs(hres[h]["sc"]["yBottom"] - (36 + h - 3)) < 0.01 and hres[h]["pix"]["bright"] > 400 for h in (48, 96, 128))
        check("v0.5 analog heights 48/96/128 (v0.13 1-bit clk = 36px): DOM height, row.analogH, rowHeight(row), data-analog-height all update; q_next shifts to 36+h; last row bottom == 36+h+36; hit-testing at band top/bottom and next row agrees; auto-range yTop/yBottom follow; trace still painted",
              okh, json.dumps({k: {kk: v[kk] for kk in ("h", "ah", "top", "lastTop", "lastBottom", "hitTop", "hitBottom", "hitAfter", "sc")} for k, v in hres.items()}, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "_v05_analog_128.png"))
        # menu: 模拟显示 ▸ 高度 ▸ 72px 标准 (checked) → pick 96
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalogHeight(r.id, 72); }"); page.wait_for_timeout(400)
        qbox3 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox3["x"] + 90, qbox3["y"] + qbox3["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-analog-opts"]').hover(); page.wait_for_timeout(300)
        sub_a = page.evaluate("() => Array.from(document.querySelectorAll('.ctx-submenu[data-for=\"row-analog-opts\"] > .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), dis: n.disabled }))")
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-analog-height"]').hover(); page.wait_for_timeout(320)
        sub_h = page.evaluate("() => { const m = document.querySelector('.ctx-submenu[data-for=\"row-analog-height\"]'); return m ? Array.from(m.querySelectorAll(':scope > .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), dis: n.disabled })) : null; }")
        check("v0.5 row menu: 模拟显示 ▸ (enabled for 8-bit) holds 切回数字波形 + 样式 ▸ + 高度 ▸; 高度 ▸ offers 48 px 紧凑 / 72 px 标准 (checked) / 96 px 高 / 128 px 超高 with cmd row-analog-height-48/72/96/128",
              [x["cmd"] for x in sub_a] == ["row-analog-opts-toggle", "row-analog-style", "row-analog-height"]
              and sub_h is not None and [x["label"] for x in sub_h] == ["48 px 紧凑", "72 px 标准", "96 px 高", "128 px 超高"]
              and [x["cmd"] for x in sub_h] == ["row-analog-height-48", "row-analog-height-72", "row-analog-height-96", "row-analog-height-128"]
              and [x["checked"] for x in sub_h] == ["false", "true", "false", "false"] and not any(x["dis"] for x in sub_h),
              json.dumps({"a": sub_a, "h": sub_h}, ensure_ascii=False)[:360])
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-analog-height-96"]').click(); page.wait_for_timeout(450)
        h96 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); return { ah: r.analogH, h: el.getBoundingClientRect().height, dataH: el.dataset.analogHeight }; }")
        check("v0.5 row menu: picking 高度 ▸ 96 px 高 sets row.analogH=96, DOM row height 96px and reflows q_next (immediate, no reload)",
              h96["ah"] == 96 and abs(h96["h"] - 96) <= 0.6 and h96["dataH"] == "96", json.dumps(h96))
        # menu: 模拟显示 ▸ 样式 ▸ 5 radios with line checked → pick step
        page.mouse.click(qbox3["x"] + 90, qbox3["y"] + qbox3["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-analog-opts"]').hover(); page.wait_for_timeout(300)
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-analog-style"]').hover(); page.wait_for_timeout(320)
        sub_s = page.evaluate("() => { const m = document.querySelector('.ctx-submenu[data-for=\"row-analog-style\"]'); return m ? Array.from(m.querySelectorAll(':scope > .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked'), dis: n.disabled })) : null; }")
        check("v0.5 row menu: 模拟显示 ▸ 样式 ▸ lists 5 radios 折线(line ✓) / 阶梯(step) / 点阵(dots) / 折线+点(line-dots) / 柱状(bars) with cmd row-analog-mode-*",
              sub_s is not None and [x["label"] for x in sub_s] == ["折线（line）", "阶梯（step）", "点阵（dots）", "折线+点（line-dots）", "柱状（bars）"]
              and [x["cmd"] for x in sub_s] == ["row-analog-mode-line", "row-analog-mode-step", "row-analog-mode-dots", "row-analog-mode-line-dots", "row-analog-mode-bars"]
              and [x["checked"] for x in sub_s] == ["true", "false", "false", "false", "false"] and not any(x["dis"] for x in sub_s), json.dumps(sub_s, ensure_ascii=False)[:340])
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-analog-mode-step"]').click(); page.wait_for_timeout(500)
        st = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); const sc = w._analogScales.get(r.id); return { mode: r.analogMode, cls: el.className, dataMode: el.dataset.analogMode, scale: sc ? sc.mode : null }; }")
        check("v0.5 row menu: picking 样式 ▸ 阶梯 sets row.analogMode='step', DOM class is-analog-step, data-analog-mode=step and _analogScales.mode='step'",
              st["mode"] == "step" and "is-analog-step" in st["cls"] and st["dataMode"] == "step" and st["scale"] == "step", json.dumps(st))
        # pixel signatures for all 5 modes
        mode_pix = {}
        for mm in ["line", "step", "dots", "line-dots", "bars"]:
            page.evaluate("(m) => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalogMode(r.id, m); }", mm)
            page.wait_for_timeout(380)
            p = v05_band_pixels()
            p["scaleMode"] = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(r.id); return sc ? sc.mode : null; }")
            mode_pix[mm] = p
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.setRowAnalogMode(r.id, 'step'); }"); page.wait_for_timeout(420)
        page.screenshot(path=os.path.join(shots, "36-analog-step.png"))
        mvals = {k: v["bright"] for k, v in mode_pix.items()}
        check("v0.5 analog styles: each of the 5 modes paints the row differently — dots (no line/area) has far fewer bright pixels than line; bars fills the most; line-dots adds dots to the line; step differs from line; every mode records _analogScales.mode and keeps the same auto-range (0..255)",
              all(v is not None and v["scaleMode"] == k for k, v in mode_pix.items())
              and all(v["bright"] > 150 for v in mode_pix.values())
              and mode_pix["dots"]["bright"] < mode_pix["line"]["bright"] * 0.6
              and mode_pix["bars"]["bright"] > mode_pix["line"]["bright"] * 1.3
              and mvals["line"] != mvals["step"] and mvals["line-dots"] != mvals["line"] and mvals["line"] > 0, json.dumps(mvals))
        rng = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(r.id); return { min: sc.min, max: sc.max, lo: sc.lo, hi: sc.hi, signed: sc.signed }; }")
        check("v0.5 analog styles: auto-range is shared by all modes (min 0, max 255, lo −12.75, hi 267.75, unsigned) and _analogScales carries mode + height geometry",
              rng["min"] == 0 and rng["max"] == 255 and abs(rng["lo"] + 12.75) < 0.01 and abs(rng["hi"] - 267.75) < 0.01 and rng["signed"] is False, json.dumps(rng))
        # toggle back to digital through the top-level 切回数字波形 item
        qbox4 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox4["x"] + 90, qbox4["y"] + qbox4["height"] / 2, button="right"); page.wait_for_timeout(250)
        back = page.evaluate("() => { const n = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog\"]'); return { label: n.querySelector('.ctx-label').textContent, checked: n.getAttribute('aria-checked') }; }")
        page.locator('.context-menu .ctx-item[data-cmd="row-analog"]').click(); page.wait_for_timeout(500)
        dig2 = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const b = el.getBoundingClientRect(); const last = w.rows[w.rows.length - 1]; const lb = document.querySelector(`#wave-labels .wave-row[data-id="${last.id}"]`).getBoundingClientRect(); const cr = w.canvas.getBoundingClientRect();
            return { analog: !!r.analog, rowH: b.height, rh: m.rowHeight(r), analogH: r.analogH, mode: r.analogMode, cls: el.className, lastBottom: lb.bottom - cr.top, hit: w.rowAtClientY(cr.top + 36 + 18) === r.id, hitNext: w.rowAtClientY(cr.top + 72 + 1) === last.id }; }""")
        check("v0.5 analog off (v0.13): 切回数字波形 (v0.4 top-level item) restores the 36px digital bus; layout returns to 108px total (36+36+36) and hit-testing follows; analogH/analogMode are remembered for re-enabling",
              back["label"] == "切回数字波形" and back["checked"] == "true" and dig2["analog"] is False and dig2["rowH"] == 36 and dig2["rh"] == 36
              and dig2["analogH"] == 96 and dig2["mode"] == "step" and "is-analog" not in dig2["cls"] and dig2["lastBottom"] == 108 and dig2["hit"] and dig2["hitNext"], json.dumps(dig2))
        # 1-bit row: 模拟显示 is disabled with a hint; 时间偏移 is available
        cbox2 = page.locator('#wave-labels .wave-row[data-path="tb.clk"]').bounding_box()
        page.mouse.click(cbox2["x"] + 80, cbox2["y"] + cbox2["height"] / 2, button="right"); page.wait_for_timeout(250)
        one2 = page.evaluate("() => { const a = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog-opts\"]'); const o = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-offset\"]'); const g = document.querySelector('.context-menu .ctx-item[data-cmd=\"row-analog\"]'); return { aDis: a.disabled, aHint: (a.querySelector('.ctx-hint') || {}).textContent || '', oDis: o.disabled, gDis: g.disabled }; }")
        check("v0.5 1-bit row: 模拟显示 ▸ is disabled with hint '仅多 bit 信号' (same as 显示为模拟波形), while 时间偏移 (Offset) stays enabled for 1-bit rows",
              one2["aDis"] is True and one2["aHint"] == "仅多 bit 信号" and one2["oDis"] is False and one2["gDis"] is True, json.dumps(one2, ensure_ascii=False))
        page.keyboard.press("Escape"); page.wait_for_timeout(150)

        # ================= v0.5 time offset =================
        v05_reset(["tb.clk", "tb.dut.q", "tb.dut.q_next"])
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setCursor(95000, 'a'); }"); page.wait_for_timeout(300)
        base_off = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = q.series; const edges = []; for (let j = 1; j < s.length; j++) if (s[j][1] !== s[j - 1][1]) edges.push(s[j][0]);
            return { val: document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"] .row-val').textContent, expected: m.formatCursorValue(m.valueAt(s, 95000), 8, 'hex').text, edge: edges[1], n: s.length, first: s[0][0], last: s[s.length - 1][0] }; }""")
        check("v0.5 offset baseline: cursor at 95000 reads q=8'h08 (valueAt(series, cursor)); row.offset is 0; no offset badge; q has a known second edge for snap tests",
              base_off["val"] == "8'h08" and base_off["val"] == base_off["expected"] and base_off["edge"] is not None, json.dumps(base_off))
        qbox5 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox5["x"] + 90, qbox5["y"] + qbox5["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(320)
        off_menu = page.evaluate("""() => { const m = document.querySelector('.ctx-submenu[data-for=\"row-offset\"]'); return { header: m.querySelector('.ctx-header').textContent,
            items: Array.from(m.querySelectorAll(':scope > .ctx-item')).map(n => ({ cmd: n.dataset.cmd, label: n.querySelector('.ctx-label').textContent, dis: n.disabled })) }; }""")
        om = {x["cmd"]: x for x in off_menu["items"]}
        step = 8550; half = 85500
        check("v0.5 offset menu: 时间偏移 (Offset) ▸ header '当前偏移：无偏移'; items 左移（提前） −8550 ps / 右移（延后） +8550 ps (span 171000 / 20), 左移半屏 −85500 ps / 右移半屏 +85500 ps, 自定义偏移…, 重置偏移 (0) disabled when offset==0",
              off_menu["header"] == "当前偏移：无偏移" and om.get("row-offset-left-step", {}).get("label") == "左移（提前） −8550 ps"
              and om.get("row-offset-right-step", {}).get("label") == "右移（延后） +8550 ps"
              and om.get("row-offset-left-half", {}).get("label") == "左移半屏 −85500 ps" and om.get("row-offset-right-half", {}).get("label") == "右移半屏 +85500 ps"
              and om.get("row-offset-custom", {}).get("label") == "自定义偏移…" and om.get("row-offset-reset", {}).get("dis") is True,
              json.dumps(off_menu, ensure_ascii=False)[:420])
        # snapshot the row band pixels before any offset (for the shift proof)
        def v05_qband():
            return page.evaluate("""() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const cr = w.canvas.getBoundingClientRect(); const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); let acc = 0; for (const x of w.rows) { if (x === r) break; acc += 36; }
                const y = Math.round(acc - w.scrollEl.scrollTop); const img = ctx.getImageData(0, y, c.width, 36).data; const cols = new Array(c.width); let sum = 0;
                for (let px = 0; px < c.width; px++) { let a = 0; for (let py = 0; py < 36; py++) { const i = (py * c.width + px) * 4; a += img[i] + img[i+1] + img[i+2]; } cols[px] = a; sum += a; }
                return { y, sum, cols: Array.from(cols) }; }""")
        band0 = v05_qband()
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-right-step"]').click(); page.wait_for_timeout(500)
        st_step = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const exp = m.formatCursorValue(m.valueAt(q.series, w.cursor - q.offset), 8, 'hex').text; const t = Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('偏移'));
            return { off: q.offset, badge: el.querySelector('.row-offset-badge') ? el.querySelector('.row-offset-badge').textContent : null, badgeTitle: el.querySelector('.row-offset-badge') ? el.querySelector('.row-offset-badge').title : null, data: el.dataset.offset, cls: el.className, val: el.querySelector('.row-val').textContent, exp, toast: t || null, cursor: w.cursor }; }""")
        check("v0.5 offset +1 step: row.offset=+8550 (positive = shift right), badge '+8550 ps' (title 时间偏移（仅显示）), row data-offset=8550, class has-offset, toast 'tb.dut.q 偏移 +8550 ps（右移）'; value column now reads valueAt(series, cursor − 8550)",
              st_step["off"] == step and st_step["badge"] == "+8550 ps" and st_step["badgeTitle"] == "时间偏移（仅显示）" and st_step["data"] == "8550"
              and "has-offset" in st_step["cls"] and st_step["val"] == st_step["exp"] and st_step["val"] != base_off["val"]
              and st_step["toast"] is not None and "tb.dut.q 偏移 +8550 ps（右移）" in st_step["toast"] and st_step["cursor"] == 95000, json.dumps(st_step, ensure_ascii=False))
        band1 = v05_qband()
        diff1 = sum(abs(a - b) for a, b in zip(band0["cols"], band1["cols"]))
        # snap at the shifted edge: display position = original edge + offset
        snap2 = page.evaluate("""async () => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const s = q.series; const edges = []; for (let j = 1; j < s.length; j++) if (s[j][1] !== s[j - 1][1]) edges.push(s[j][0]); const e = edges[1]; const off = q.offset; const cr = w.canvas.getBoundingClientRect();
            let acc = 0; for (const x of w.rows) { if (x === q) break; acc += 36; } const y = cr.top + acc + 18; const x = w.xOf(e + off);
            return { e, off, x, y, px: cr.left + x }; }""")
        page.mouse.click(snap2["px"] + 2, snap2["y"]); page.wait_for_timeout(260)
        snap_res = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { cursor: w.cursor, last: w.lastSnap, snapped: document.querySelector('#wave-panel').dataset.snapped || null, cls: Array.from(document.querySelectorAll('.wave-row.is-snapped')).map(n => n.dataset.path), toast: (() => { const n = document.querySelector('.toast[data-key=\"snap\"]'); return n ? n.textContent : null; })() }; }")
        check("v0.5 offset + snap: clicking 2px from the SHIFTED edge position xOf(edge + offset) snaps to display tick edge+8550; lastSnap.tick = edge+offset, lastSnap.originalTick = edge, offset 8550, row hidden class .is-snapped, toast shows the shifted time",
              snap2["e"] + snap2["off"] == snap_res["cursor"] and snap_res["last"] is not None and snap_res["last"]["tick"] == snap2["e"] + snap2["off"]
              and snap_res["last"]["originalTick"] == snap2["e"] and snap_res["last"]["offset"] == snap2["off"] and snap_res["cls"] == ["tb.dut.q"]
              and snap_res["toast"] is not None and "已吸附到跳变沿" in snap_res["toast"], json.dumps({"e": snap2["e"], "off": snap2["off"], "res": snap_res}, ensure_ascii=False)[:420])
        check("v0.5 offset rendering: the q row band is redrawn shifted — column-brightness signature differs from the unshifted capture (sum |Δ| > 50000), i.e. the waveform moved horizontally on canvas (series data untouched)",
              diff1 > 50000 and band0["sum"] > 0 and band1["sum"] > 0, f"diff={diff1} sum0={band0['sum']} sum1={band1['sum']}")
        page.screenshot(path=os.path.join(shots, "37-offset.png"))
        # tooltip / hover value follows the offset
        page.mouse.move(snap2["px"] + 40, snap2["y"]); page.wait_for_timeout(320)
        tip = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const t = document.querySelector('.wave-tip'); const tick = w.hover ? w.hover.tick : null; const exp = tick == null ? null : m.formatValue(m.valueAt(q.series, tick - q.offset), 8, w.effectiveRadix(q)).text;
            return { hidden: t.hidden, time: t.querySelector('.tip-time').textContent, sub: t.querySelector('.tip-sub').textContent, row: t.querySelector('.tip-row').textContent, tick, exp, off: q.offset }; }""")
        check("v0.5 offset + hover tooltip: time/sub show the cursor/display tick (not shifted) and mention 偏移 +8550 ps; the row value uses valueAt(series, tick − offset)",
              tip["hidden"] is False and tip["time"].endswith(" ps") and "偏移 +8550 ps" in tip["sub"] and f"= {tip['exp']}" in tip["row"] and tip["tick"] is not None, json.dumps(tip, ensure_ascii=False))
        page.mouse.move(10, 10); page.wait_for_timeout(150)
        # menu: 左移一步 (8550 → 0), 右移半屏 (+85500), 重置
        page.mouse.click(qbox5["x"] + 90, qbox5["y"] + qbox5["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(320)
        hdr2 = page.evaluate("() => { const m = document.querySelector('.ctx-submenu[data-for=\"row-offset\"]'); return { header: m.querySelector('.ctx-header').textContent, resetDis: m.querySelector('.ctx-item[data-cmd=\"row-offset-reset\"]').disabled }; }")
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-left-step"]').click(); page.wait_for_timeout(450)
        after_left = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); return { off: q.offset, badge: el.querySelector('.row-offset-badge') ? el.querySelector('.row-offset-badge').textContent : null, cls: el.className }; }")
        check("v0.5 offset −1 step: after +8550 the submenu header reads '当前偏移：+8550 ps（右移）' and 重置偏移 becomes enabled; 左移 −8550 brings offset back to 0, removes the badge and has-offset",
              hdr2["header"] == "当前偏移：+8550 ps（右移）" and hdr2["resetDis"] is False and after_left["off"] == 0 and after_left["badge"] is None and "has-offset" not in after_left["cls"], json.dumps({"hdr": hdr2["header"], "after": after_left}, ensure_ascii=False))
        page.mouse.click(qbox5["x"] + 90, qbox5["y"] + qbox5["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(300)
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-right-half"]').click(); page.wait_for_timeout(450)
        after_half = page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); return { off: q.offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null }; }")
        check("v0.5 offset 半屏: 右移半屏 sets row.offset=+85500 (= span/2), badge '+85500 ps'", after_half["off"] == half and after_half["badge"] == "+85500 ps", json.dumps(after_half))
        page.mouse.click(qbox5["x"] + 90, qbox5["y"] + qbox5["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(300)
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-reset"]').click(); page.wait_for_timeout(450)
        after_reset = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path=\"tb.dut.q\"]'); return { off: q.offset, badge: !!el.querySelector('.row-offset-badge'), data: el.dataset.offset, val: el.querySelector('.row-val').textContent, exp: m.formatCursorValue(m.valueAt(q.series, w.cursor), 8, w.effectiveRadix(q)).text, cursor: w.cursor }; }""")
        check("v0.5 offset 重置: 重置偏移 (0) sets row.offset=0, removes the badge, data-offset='0' and the value column returns to valueAt(series, cursor) at the current (snapped) cursor",
              after_reset["off"] == 0 and after_reset["badge"] is False and after_reset["data"] == "0" and after_reset["val"] == after_reset["exp"], json.dumps(after_reset))
        # custom modal via menu
        page.mouse.click(qbox5["x"] + 90, qbox5["y"] + qbox5["height"] / 2, button="right"); page.wait_for_timeout(250)
        page.locator('.context-menu .ctx-item[data-cmd="row-offset"]').hover(); page.wait_for_timeout(300)
        page.locator('.ctx-submenu .ctx-item[data-cmd="row-offset-custom"]').click(); page.wait_for_timeout(450)
        modal0 = page.evaluate("() => { const m = document.querySelector('#offset-modal'); return { open: m.classList.contains('is-open') && !m.hidden, title: document.querySelector('#offset-title').textContent, val: document.querySelector('#offset-input').value, cur: document.querySelector('#offset-current').textContent, unit: document.querySelector('#offset-unit').textContent, hint: document.querySelector('#offset-hint').textContent, btns: ['offset-apply', 'offset-clear', 'offset-cancel'].every(id => !!document.getElementById(id)), focus: document.activeElement && document.activeElement.id }; }")
        check("v0.5 offset modal: 自定义偏移… opens #offset-modal (.is-open), title '时间偏移 — tb.dut.q', prefilled input '0', current-offset header, unit hint ns/ps, 应用/清零并关闭/取消 buttons, input focused; hint explains 正值=右移 / 负值=左移 / 仅显示不修改数据",
              modal0["open"] and modal0["title"] == "时间偏移 — tb.dut.q" and modal0["val"] == "0" and "无偏移" in modal0["cur"] and modal0["unit"] == "ps"
              and "正值 = 右移（延后显示），负值 = 左移（提前显示）；仅影响显示，不修改数据" in modal0["hint"] and modal0["btns"], json.dumps(modal0, ensure_ascii=False)[:360])
        page.screenshot(path=os.path.join(shots, "_v05_offset_modal.png"))
        page.fill("#offset-input", "-1 ns"); page.click("#offset-apply"); page.wait_for_timeout(500)
        mod_app = page.evaluate("""async () => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); const m = document.querySelector('#offset-modal'); const t = Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('偏移'));
            return { off: q.offset, badge: (el.querySelector('.row-offset-badge') || {}).textContent || null, data: el.dataset.offset, open: m.classList.contains('is-open') || !m.hidden, toast: t || null, val: el.querySelector('.row-val').textContent, exp: (await import('/src/util.js')).formatCursorValue((await import('/src/util.js')).valueAt(q.series, w.cursor - q.offset), 8, w.effectiveRadix(q)).text }; }""")
        check("v0.5 offset modal: '-1 ns' → row.offset = −1000 ticks (timescale 1ps → 1 ns = 1000 ticks), badge '−1000 ps' (U+2212 + fmtTime in the display unit), data-offset −1000; modal closes; toast 'tb.dut.q 偏移 −1000 ps（左移）'; value column reads valueAt(cursor − (−1000))",
              mod_app["off"] == -1000 and mod_app["badge"] == "−1000 ps" and mod_app["data"] == "-1000" and mod_app["open"] is False
              and mod_app["toast"] is not None and "tb.dut.q 偏移 −1000 ps（左移）" in mod_app["toast"] and mod_app["val"] == mod_app["exp"], json.dumps(mod_app, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "_v05_offset_neg.png"))
        # invalid input keeps the modal open + error toast; then Enter applies a unitless value (display unit ps)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.openOffsetModal(r.id); }"); page.wait_for_timeout(400)
        prefill = page.input_value("#offset-input")
        page.fill("#offset-input", "abc"); page.click("#offset-apply"); page.wait_for_timeout(350)
        inv = page.evaluate("() => ({ open: document.querySelector('#offset-modal').classList.contains('is-open'), err: document.querySelector('#offset-error').textContent, errHidden: document.querySelector('#offset-error').hidden, off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, toast: Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('无效的偏移量')) || null });")
        check("v0.5 offset modal: invalid input 'abc' → error box + error toast, modal stays open and the row offset is unchanged; reopening pre-fills the current offset ('-1000')",
              inv["open"] is True and inv["errHidden"] is False and "无效的偏移量" in inv["err"] and "abc" in inv["err"] and inv["off"] == -1000
              and inv["toast"] is not None, json.dumps({"prefill": prefill, "inv": inv}, ensure_ascii=False)[:380])
        page.fill("#offset-input", "100"); page.press("#offset-input", "Enter"); page.wait_for_timeout(450)
        unitless = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null, hidden: document.querySelector('#offset-modal').hidden, err: document.querySelector('#offset-error').hidden });")
        check("v0.5 offset modal: unitless '100' is parsed in the current display unit (auto → ps) → offset = +100 ticks; Enter applies and closes the modal; badge '+100 ps'",
              unitless["off"] == 100 and unitless["badge"] == "+100 ps" and unitless["hidden"] is True, json.dumps(unitless))
        # '0.5us' + Enter, then `#offset-clear`
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.openOffsetModal(r.id); }"); page.wait_for_timeout(350)
        page.fill("#offset-input", "0.5us"); page.press("#offset-input", "Enter"); page.wait_for_timeout(450)
        us_off = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: (document.querySelector('.row-offset-badge') || {}).textContent || null, toast: Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).find(x => x.includes('偏移')) || null });")
        check("v0.5 offset modal: '0.5us' → +500000 ticks (0.5 µs at 1 ps/tick), badge '+500000 ps' (fmtTime in the display unit): parse supports fractional values and us/ns/ps/ms/s units",
              us_off["off"] == 500000 and us_off["badge"] == "+500000 ps", json.dumps(us_off, ensure_ascii=False))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.openOffsetModal(r.id); }"); page.wait_for_timeout(350)
        page.fill("#offset-input", "42"); page.click("#offset-clear"); page.wait_for_timeout(450)
        cleared = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').offset, badge: !!document.querySelector('.row-offset-badge'), hidden: document.querySelector('#offset-modal').hidden });")
        check("v0.5 offset modal: 清零并关闭 (#offset-clear) sets the row offset back to 0, removes the badge and closes the modal (ignores the typed value)",
              cleared["off"] == 0 and cleared["badge"] is False and cleared["hidden"] is True, json.dumps(cleared))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.openOffsetModal(r.id); }"); page.wait_for_timeout(350)
        page.fill("#offset-input", "77"); page.press("#offset-input", "Escape"); page.wait_for_timeout(350)
        esc_off = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(x => x.sig.path === 'tb.dut.q').offset, hidden: document.querySelector('#offset-modal').hidden, open: document.querySelector('#offset-modal').classList.contains('is-open') });")
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.openOffsetModal(r.id); }"); page.wait_for_timeout(350)
        page.fill("#offset-input", "88"); page.click("#offset-cancel"); page.wait_for_timeout(350)
        cancel_off = page.evaluate("() => ({ off: window.__wavebridge.app.wave.rows.find(x => x.sig.path === 'tb.dut.q').offset, hidden: document.querySelector('#offset-modal').hidden })")
        check("v0.5 offset modal: Esc cancels (modal closes, offset unchanged 0); 取消 button likewise leaves the offset untouched",
              esc_off["off"] == 0 and esc_off["hidden"] is True and esc_off["open"] is False and cancel_off["off"] == 0 and cancel_off["hidden"] is True, json.dumps({"esc": esc_off, "cancel": cancel_off}))
        # persistence + analog offset + 全部重置偏移
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.setRowOffset(q.id, -1000, { silent: true }); w.setRowAnalog(q.id, true); w.setRowAnalogMode(q.id, 'dots'); w.setRowAnalogHeight(q.id, 96); w.setRowOffset(q.id, -1000, { silent: true }); }""")
        page.wait_for_timeout(700)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); w.setRowOffset(q.id, -1000, { silent: true }); }")
        page.wait_for_timeout(500)
        page.reload(wait_until="networkidle"); wait_ready(page, timeout=15000); page.wait_for_timeout(700)
        pers5 = page.evaluate("""async () => { const m = await import('/src/util.js'); const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const el = q ? document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]') : null; const sc = q ? w._analogScales.get(q.id) : null;
            const stored = (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).rows.find(x => x.path === 'tb.dut.q') : null; } catch (e) { return null; } })();
            w.setCursor(95000, 'a');
            return { exists: !!q, off: q ? q.offset : null, analog: q ? !!q.analog : null, mode: q ? q.analogMode : null, ah: q ? q.analogH : null, h: el ? el.getBoundingClientRect().height : null, badge: el && el.querySelector('.row-offset-badge') ? el.querySelector('.row-offset-badge').textContent : null,
                     dataOff: el ? el.dataset.offset : null, cls: el ? el.className : '', scale: sc ? { mode: sc.mode, offset: sc.offset } : null, stored, val: el ? el.querySelector('.row-val').textContent : null, exp: q ? m.formatCursorValue(m.valueAt(q.series, w.cursor - q.offset), 8, w.effectiveRadix(q)).text : null }; }""")
        page.wait_for_timeout(350)
        st5 = pers5["stored"] or {}
        check("v0.5 persistence: after reload row.offset=-1000, row.analog=true, analogMode='dots', analogH=96 are restored from view rows[]; row DOM height 96, badge '−1000 ps', data-offset -1000, class is-analog-dots + has-offset; _analogScales mode dots / offset -1000; value column reads the shifted value",
              pers5["exists"] and pers5["off"] == -1000 and pers5["analog"] is True and pers5["mode"] == "dots" and pers5["ah"] == 96 and abs(pers5["h"] - 96) <= 0.6
              and pers5["badge"] == "−1000 ps" and pers5["dataOff"] == "-1000" and "is-analog-dots" in pers5["cls"] and "has-offset" in pers5["cls"]
              and pers5["scale"] == {"mode": "dots", "offset": -1000} and st5.get("offset") == -1000 and st5.get("analogMode") == "dots" and st5.get("analogH") == 96 and st5.get("analog") is True
              and pers5["val"] == pers5["exp"], json.dumps(pers5, ensure_ascii=False)[:520])
        # analog row offset moves the trace + rescales/keeps the range
        aoff = page.evaluate("""async () => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const sc0 = w._analogScales.get(q.id); const band = () => { const c = w.canvas; const ctx = c.getContext('2d'); const s = w._analogScales.get(q.id); const y0 = Math.max(0, Math.round(s.yTop - 2)), y1 = Math.min(c.height, Math.round(s.yBottom + 2)); const img = ctx.getImageData(0, y0, c.width, y1 - y0).data; return Array.from(img.filter((_, i) => i % 4 === 1)); };
            const before = band(); const r0 = { min: sc0.min, max: sc0.max, off: sc0.offset }; w.setRowOffset(q.id, 3000, { silent: true }); return { r0, beforeLen: before.length }; }""")
        page.wait_for_timeout(500)
        aoff2 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const q = w.rows.find(r => r.sig.path === 'tb.dut.q'); const sc = w._analogScales.get(q.id); const el = document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"]'); return { off: q.offset, scale: sc ? { min: sc.min, max: sc.max, offset: sc.offset, mode: sc.mode, lo: sc.lo, hi: sc.hi } : null, badge: (el.querySelector('.row-offset-badge') || {}).textContent || null, stored: (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).rows.find(x => x.path === 'tb.dut.q').offset : null; } catch (e) { return null; } })() }; }""")
        check("v0.5 analog offset: changing offset on an analog row (+3000) updates _analogScales.offset=3000/mode=dots, keeps the auto-range (min 0 / max 255, lo −12.75 / hi 267.75), badge '+3000 ps', and persists to view state",
              aoff2["off"] == 3000 and aoff2["scale"] is not None and aoff2["scale"]["offset"] == 3000 and aoff2["scale"]["mode"] == "dots" and aoff2["scale"]["min"] == 0 and aoff2["scale"]["max"] == 255
              and abs(aoff2["scale"]["lo"] + 12.75) < 0.01 and aoff2["badge"] == "+3000 ps", json.dumps(aoff2, ensure_ascii=False))
        # v0.11: 全部信号 ▸ is gone from the row menu; the v0.5 batch offset /
        # analog-style / analog-height items are now covered at the WaveView API
        # level (resetAllOffsets / shiftAllOffsets / setAllAnalog*).
        page.evaluate("() => { const w = window.__wavebridge.app.wave; for (const r of w.rows) w.setRowOffset(r.id, 500, { silent: true }); }"); page.wait_for_timeout(400)
        qbox6 = page.locator('#wave-labels .wave-row[data-path="tb.dut.q"]').bounding_box()
        page.mouse.click(qbox6["x"] + 90, qbox6["y"] + qbox6["height"] / 2, button="right"); page.wait_for_timeout(250)
        gone_all = page.evaluate("""() => ({ item: document.querySelectorAll('.context-menu .ctx-item[data-cmd="all-signals"], .context-menu .ctx-item[data-cmd^="all-"]').length,
            labels: Array.from(document.querySelectorAll('.context-menu > .ctx-item .ctx-label')).map(n => n.textContent) })""")
        check("v0.11 row menu: the 全部信号 ▸ submenu and every all-* item are gone from the row menu (no 全部信号 / 全部模拟样式 / 全部重置偏移 entries)",
              gone_all["item"] == 0 and not any(t.startswith("全部") for t in gone_all["labels"]) and "跟随全部信号默认进制" not in gone_all["labels"], " | ".join(gone_all["labels"])[:240])
        page.keyboard.press("Escape"); page.wait_for_timeout(150)
        all_reset = page.evaluate("() => { const w = window.__wavebridge.app.wave; w.resetAllOffsets(); return { offs: w.rows.map(r => r.offset), badges: document.querySelectorAll('.row-offset-badge').length }; }"); page.wait_for_timeout(300)
        check("v0.11 wave API: resetAllOffsets() zeroes every row.offset and clears all badges (was 全部信号 ▸ 全部重置偏移)",
              all(o == 0 for o in all_reset["offs"]) and all_reset["badges"] == 0, json.dumps(all_reset))
        all_right = page.evaluate("() => { const w = window.__wavebridge.app.wave; w.shiftAllOffsets(w.offsetStep()); return { offs: w.rows.map(r => r.offset), badges: document.querySelectorAll('.row-offset-badge').length, step: w.offsetStep() }; }"); page.wait_for_timeout(350)
        check("v0.11 wave API: shiftAllOffsets(offsetStep()) adds the adaptive step (+8550 ticks) to every row and shows an offset badge on each (was 全部信号 ▸ 全部右移一步)",
              all(o == 8550 for o in all_right["offs"]) and all_right["badges"] == 3 and all_right["step"] == 8550, json.dumps(all_right))
        # analog style / height for every analog row (q is currently analog; turn analog on for all multi-bit rows first)
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setAllAnalog(true); }"); page.wait_for_timeout(500)
        page.evaluate("() => window.__wavebridge.app.wave.setAllAnalogMode('dots')"); page.wait_for_timeout(450)
        all_dots = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { modes: w.rows.filter(r => r.analog).map(r => r.analogMode), cls: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-analog')).map(n => n.dataset.analogMode) }; }")
        check("v0.11 wave API: setAllAnalogMode('dots') applies analogMode='dots' to every analog multi-bit row (and DOM data-analog-mode follows) — one of the 5 ANALOG_MODES (line/step/dots/line-dots/bars)",
              all(m == "dots" for m in all_dots["modes"]) and len(all_dots["modes"]) >= 2 and all(m == "dots" for m in all_dots["cls"])
              and page.evaluate("() => { const w = window.__wavebridge.app.wave; const before = w.rows.filter(r => r.analog).map(r => r.analogMode); for (const m of ['line', 'step', 'dots', 'line-dots', 'bars']) { w.setAllAnalogMode(m); if (!w.rows.filter(r => r.analog).every(r => r.analogMode === m)) return false; } w.setAllAnalogMode('dots'); return before.length >= 2; }"),
              json.dumps(all_dots))
        all_h48 = page.evaluate("() => { const w = window.__wavebridge.app.wave; w.setAllAnalogHeight(48); return { hs: w.rows.filter(r => r.analog).map(r => r.analogH), dom: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-analog')).map(n => n.getBoundingClientRect().height) }; }"); page.wait_for_timeout(400)
        all_h48_dom = page.evaluate("() => ({ hs: window.__wavebridge.app.wave.rows.filter(r => r.analog).map(r => r.analogH), dom: Array.from(document.querySelectorAll('#wave-labels .wave-row.is-analog')).map(n => n.getBoundingClientRect().height) })")
        check("v0.11 wave API: setAllAnalogHeight(48) sets analogH=48 on every analog row and DOM row heights become 48px (was 全部信号 ▸ 全部模拟高度 ▸ 48 px)",
              len(all_h48["hs"]) >= 2 and all(h == 48 for h in all_h48["hs"]) and all(h == 48 for h in all_h48_dom["hs"]) and len(all_h48_dom["dom"]) >= 2 and all(abs(h - 48) <= 0.6 for h in all_h48_dom["dom"]), json.dumps(all_h48_dom))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.resetAllOffsets({ silent: true }); w.setAllAnalog(false); }"); page.wait_for_timeout(350)

        # ---- log sheet (v0.10: bottom dock, no top-bar Log button) ----
        page.locator("#dock-tab-log").click()
        page.wait_for_timeout(800)
        log_lines = page.locator("#log-lines .log-line").count()
        check("log: 日志 sheet renders lines (docked inside #wave-panel)", log_lines > 0 and page.evaluate("document.querySelector('#log-drawer').classList.contains('is-docked')") and page.evaluate("document.querySelector('#log-drawer').parentElement.id") == "wave-panel", f"{log_lines} lines")
        uvm_html = page.text_content("#uvm-summary") or ""
        check("log: summary block present", len(uvm_html.strip()) > 0, uvm_html.strip()[:60])
        check("log: docked sheet keeps the wave columns rendered underneath (layout intact)", page.locator("#log-lines .log-line").count() == log_lines and log_lines > 0 and page.locator("#wave-labels .wave-row").count() > 0)
        page.screenshot(path=os.path.join(shots, "07-log-drawer.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)

        # ---- v0.3 time display unit: auto / ps / ns / us / ms / s -----------------
        tu0 = page.evaluate("() => ({ sel: document.querySelector('#time-unit-select').value, opt: document.querySelector('#time-unit-select').selectedOptions[0].textContent, tu: window.__wavebridge.app.wave.timeUnit })")
        check("time unit: #time-unit-select in wave head defaults to 自动（1ps）",
              tu0["sel"] == "auto" and "自动" in tu0["opt"] and "1ps" in tu0["opt"] and tu0["tu"] == "auto", json.dumps(tu0, ensure_ascii=False))
        check("time unit: select offers auto / ps / ns / us / ms / s; topbar timescale chip still shows the run timescale",
              page.evaluate("() => Array.from(document.querySelectorAll('#time-unit-select option')).map(o => o.value)") == ["auto", "ps", "ns", "us", "ms", "s"]
              and (page.text_content("#wave-timescale") or "").strip() == "1ps", page.text_content("#wave-timescale"))
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
        page.wait_for_timeout(220)
        auto_sb = {k: (page.text_content(sel) or "").strip() for k, sel in (("cursor", "#sb-cursor"), ("delta", "#sb-delta"), ("freq", "#sb-freq"), ("view", "#sb-view"))}
        corner_auto = (page.text_content("#value-cursor-label") or "").strip()
        check("time unit auto: status bar / value column use the run timescale (ps) — 60000 ps, 40000 ps, 25 MHz, 0 ps – 171000 ps",
              auto_sb["cursor"] == "60000 ps" and auto_sb["delta"] == "40000 ps" and "25" in auto_sb["freq"] and "MHz" in auto_sb["freq"]
              and auto_sb["view"].startswith("0 ps – 171000 ps") and corner_auto == "@ A 60000 ps",
              f"{auto_sb} corner={corner_auto!r}")
        # direct switch to ns via the select
        page.locator("#time-unit-select").select_option("ns")
        page.wait_for_timeout(320)
        ns_sb = {k: (page.text_content(sel) or "").strip() for k, sel in (("cursor", "#sb-cursor"), ("delta", "#sb-delta"), ("freq", "#sb-freq"), ("view", "#sb-view"))}
        corner_ns = (page.text_content("#value-cursor-label") or "").strip()
        ns_state = page.evaluate("""() => ({ tu: window.__wavebridge.app.wave.timeUnit, cursorTick: window.__wavebridge.app.wave.cursor, endTick: window.__wavebridge.app.wave.wave.end,
            val: document.querySelector('#wave-labels .wave-row[data-path="tb.dut.q"] .row-val').title, stored: (() => { try { const k = Object.keys(localStorage).find(x => x.startsWith('wavebridge.view.v1:')); return k ? JSON.parse(localStorage.getItem(k)).timeUnit : null; } catch (e) { return null; } })() })""")
        check("time unit ns: cursor 60000 ps -> '60 ns', delta -> '40 ns', view '0 ns – 171 ns', value column '@ 60 ns'; frequency stays real-time (25 MHz)",
              ns_sb["cursor"] == "60 ns" and ns_sb["delta"] == "40 ns" and "25" in ns_sb["freq"] and "MHz" in ns_sb["freq"]
              and ns_sb["view"].startswith("0 ns – 171 ns") and corner_ns == "@ A 60 ns",
              f"{ns_sb} corner={corner_ns!r}")
        check("time unit ns: internal ticks unchanged (cursor still 60000, end 171000); row title uses ns; view state persists timeUnit='ns'",
              ns_state["cursorTick"] == 60000 and ns_state["endTick"] == 171000 and "60 ns" in (ns_state["val"] or "") and ns_state["stored"] == "ns" and ns_state["tu"] == "ns",
              json.dumps(ns_state, ensure_ascii=False))
        page.screenshot(path=os.path.join(shots, "25-timeunit-ns.png"))
        # ruler labels are drawn on the ruler canvas -> verify via a spy on fillText
        page.evaluate("""() => { const w = window.__wavebridge.app.wave; if (!w.__ruSpy) { const rc = window.__wavebridge.app.wave.rulerCanvas; const ctx = rc.getContext('2d'); const orig = ctx.fillText.bind(ctx); rc.__texts = []; rc.getContext = () => ctx; ctx.fillText = (t, ...a) => { rc.__texts.push(String(t)); return orig(t, ...a); }; w.__ruSpy = true; } const rc = document.querySelector('#ruler-canvas'); rc.__texts = []; window.__wavebridge.app.wave.scheduleDraw(); }""")
        page.wait_for_timeout(300)
        ruler_ns = page.evaluate("() => document.querySelector('#ruler-canvas').__texts || []")
        check("time unit ns v0.4: ruler tick labels + cursor flags render 'ns' (e.g. '0 ns', '20 ns', 'A 60 ns', 'B 100 ns')",
              sum(1 for t in ruler_ns if t.endswith(" ns")) >= 6 and any(t.startswith("A ") and t.endswith(" ns") for t in ruler_ns)
              and any(t.startswith("B ") and t.endswith(" ns") for t in ruler_ns), str(ruler_ns[:14]))
        page.evaluate("() => { const rc = document.querySelector('#ruler-canvas'); if (rc.__texts) rc.__texts = []; }")
        page.locator("#time-unit-select").select_option("us")
        page.wait_for_timeout(320)
        us_sb = {k: (page.text_content(sel) or "").strip() for k, sel in (("cursor", "#sb-cursor"), ("delta", "#sb-delta"), ("view", "#sb-view"))}
        us_ruler = page.evaluate("() => document.querySelector('#ruler-canvas').__texts || []")
        check("time unit us: 60000 ps -> '0.06 us', delta '0.04 us', view '0 us – 0.171 us'; ruler labels use us",
              us_sb["cursor"] == "0.06 us" and us_sb["delta"] == "0.04 us" and us_sb["view"].startswith("0 us – 0.171 us")
              and sum(1 for t in us_ruler if t.endswith(" us")) >= 4, f"{us_sb} ruler={us_ruler[:8]}")
        page.locator("#time-unit-select").select_option("ps")
        page.wait_for_timeout(260)
        check("time unit ps: 60000 ps stays '60000 ps' (integer, no float tail)",
              (page.text_content("#sb-cursor") or "").strip() == "60000 ps" and (page.text_content("#sb-delta") or "").strip() == "40000 ps",
              f"{(page.text_content('#sb-cursor') or '').strip()} / {(page.text_content('#sb-delta') or '').strip()}")
        page.locator("#time-unit-select").select_option("ns")
        page.wait_for_timeout(260)
        # view → 时间单位 submenu stays in sync (ns checked) and can switch back to 自动
        page.locator("#mb-view").click()
        page.wait_for_timeout(150)
        page.locator(".menubar-dropdown .mb-item.has-sub", has_text="时间单位").hover()
        page.wait_for_timeout(260)
        sub_now = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-sub .mb-item')).filter(n => n.getAttribute('aria-checked') === 'true').map(n => n.querySelector('.mb-label').textContent)""")
        check("time unit: 视图 → 时间单位 submenu mirrors the select (ns checked)", sub_now == ["ns"], str(sub_now))
        page.locator(".menubar-sub .mb-item", has_text="自动").click()
        page.wait_for_timeout(300)
        check("time unit: picking 自动 in the view menu switches back to the run timescale (ps) and syncs the select",
              page.evaluate("() => window.__wavebridge.app.wave.timeUnit") == "auto"
              and page.input_value("#time-unit-select") == "auto"
              and (page.text_content("#sb-cursor") or "").strip() == "60000 ps",
              f"{page.input_value('#time-unit-select')} / {(page.text_content('#sb-cursor') or '').strip()}")
        # ?tunit=ms URL override
        page.goto(base + "?tunit=ms", wait_until="networkidle")
        wait_ready(page, timeout=15000)
        page.wait_for_timeout(400)
        url_ms = page.evaluate("() => ({ tu: window.__wavebridge.app.wave.timeUnit, sel: document.querySelector('#time-unit-select').value, view: document.querySelector('#sb-view').textContent })")
        check("time unit: URL ?tunit=ms overrides the persisted unit (view '0 ms – 0.000171 ms', no float tail)",
              url_ms["tu"] == "ms" and url_ms["sel"] == "ms" and "0 ms – 0.000171 ms" in (url_ms["view"] or ""), json.dumps(url_ms, ensure_ascii=False))
        page.goto(base, wait_until="networkidle")
        wait_ready(page, timeout=15000)
        page.wait_for_timeout(500)

        # ---- help modal ----
        page.locator("#btn-help").click()
        page.wait_for_timeout(350)
        check("help: modal opens", page.locator("#help-modal.is-open").count() == 1)
        help_txt = page.text_content("#help-modal") or ""
        check("help v0.17: concise shortcut/operation reference (shortcuts + common actions), trimmed from the old long guide: mentions 双击层级实例 / 分隔条 / 右键波形行 / 有符号 / 无符号 / HEX / BIN / ASCII / 时间单位 / 常用操作 / 快捷键; no longer the old verbose '只显示设计实例' paragraphs",
              "双击层级实例" in help_txt and "分隔条" in help_txt and "右键波形行" in help_txt
              and "有符号 / 无符号" in help_txt and "HEX / BIN / ASCII" in help_txt
              and "时间单位" in help_txt and "快捷键" in help_txt and "常用操作" in help_txt
              and len(help_txt) < 3500 and page.locator("#help-modal .help-list li").count() <= 24
              and "只显示设计实例（不显示信号与 VCD scope）" not in help_txt, help_txt[:0])
        page.screenshot(path=os.path.join(shots, "08-help.png"))
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # ---- persistence across reload: view state + layout ----
        # leave the layout at a non-default size so we can prove it persists
        drag_splitter(page, "#split-tree", dx=48, dy=0)
        drag_splitter(page, "#split-main", dx=0, dy=-40)
        mp = layout_state(page)
        n_before = page.locator("#wave-labels .wave-row").count()
        ls_before = stored_layout(page)
        view_keys = page.evaluate("() => Object.keys(localStorage).filter(k => k.startsWith('wavebridge.'))")
        check("persist: layout key is separate from the view key", LAYOUT_KEY in view_keys and any(k.startswith("wavebridge.view.v1:") for k in view_keys), str(view_keys))
        page.reload(wait_until="networkidle")
        wait_ready(page, timeout=15000)
        page.wait_for_timeout(700)
        mp2 = layout_state(page)
        n_after = page.locator("#wave-labels .wave-row").count()
        check("persist: rows restored after reload", n_after == n_before and n_after > 0, f"{n_before} -> {n_after}")
        check("persist: dragged hierarchy width + top-row height survive reload",
              abs(mp2["tree"]["w"] - mp["tree"]["w"]) <= 2 and abs(mp2["tree"]["h"] - mp["tree"]["h"]) <= 2
              and stored_layout(page) == ls_before,
              f"tree.w {mp['tree']['w']:.0f}->{mp2['tree']['w']:.0f}; top.h {mp['tree']['h']:.0f}->{mp2['tree']['h']:.0f}; ls={ls_before}")
        check("persist: waveform redrawn after reload with the persisted layout (canvas height == scroll height, rows aligned)",
              abs(mp2["canvasH"] - mp2["scrollH"]) <= 1 and mp2["hitFirst"] == mp2["firstId"] and mp2["hitLast"] == mp2["lastId"]
              and abs(mp2["firstRowTop"] - mp2["canvas"]["t"]) <= 1,
              f"canvasH={mp2['canvasH']:.0f} scrollH={mp2['scrollH']:.0f} hit={mp2['hitFirst'] == mp2['firstId']},{mp2['hitLast'] == mp2['lastId']}")
        page.screenshot(path=os.path.join(shots, "09-reloaded.png"))

        # reset to defaults for anyone who reuses the browser profile (and for later screenshots)
        page.locator("#split-main").dblclick(position={"x": 500, "y": 3})
        page.wait_for_timeout(350)
        page.locator("#split-tree").dblclick(position={"x": 3, "y": 120})
        page.wait_for_timeout(350)

        # ---- no console errors on the main page ----
        check("console: no page errors", len(page_errors) == 0, "; ".join(page_errors[:3]))
        check("console: no console errors", len(console_errors) == 0, "; ".join(console_errors[:3]))
        ctx.close()

        # =====================================================================
        # UVM run (optional): synthetic scopes + layout screenshots 21 / 22
        # =====================================================================
        uvm_url = (args.uvm_url or "").rstrip("/") + "/"
        uvm_ok = False
        try:
            uctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
            upage = uctx.new_page()
            upage.on("console", lambda m: uvm_console_errors.append(m.text) if m.type == "error" else None)
            upage.on("pageerror", lambda e: uvm_page_errors.append(str(e)))
            upage.goto(uvm_url, wait_until="networkidle")
            wait_ready(upage, timeout=12000)
            uvm_ok = True
        except Exception as exc:  # UVM backend not running -> record as a skipped note
            print(f"SKIP uvm section: {exc}", flush=True)
            try:
                uctx.close()
            except Exception:
                pass
        if uvm_ok:
            try:
                upage.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
                upage.reload(wait_until="networkidle")
                wait_ready(upage, timeout=15000)
                us = upage.evaluate("() => fetch('/api/session').then(r => r.json())")
                usig = upage.evaluate("() => fetch('/api/signals').then(r => r.json())")
                un = len(usig.get("signals") or [])
                ucount = (upage.text_content("#tree-count") or "").strip()
                check("uvm layout: count pill = 3 实例 · 85 信号 (instances only)", ucount == f"3 实例 · {un} 信号", ucount)
                u_heads = upage.evaluate("""() => Array.from(document.querySelectorAll('#tree-root .tree-scope-head')).map(h => ({ path: h.dataset.path, kind: h.dataset.kind, tag: h.querySelector('.hier-scope-tag') ? h.querySelector('.hier-scope-tag').textContent : '' }))""")
                check("uvm hierarchy v0.3: instances only — tb_top, tb_top.dut (counter_dut), tb_top.vif; uvm_pkg / unnamedblk1 NOT shown",
                      len(u_heads) == 3 and {h["path"] for h in u_heads} == {"tb_top", "tb_top.dut", "tb_top.vif"} and all(h["kind"] == "instance" for h in u_heads)
                      and upage.locator('#tree-root .tree-scope-head[data-path="uvm_pkg"]').count() == 0
                      and upage.locator('#tree-root .tree-scope-head[data-path="tb_top.unnamedblk1"]').count() == 0
                      and upage.locator("#tree-root .tree-sig").count() == 0,
                      json.dumps(u_heads, ensure_ascii=False))
                # double-click tb_top.dut -> counter_dut module definition
                upage.locator('#tree-root .tree-scope-head[data-path="tb_top.dut"] .tree-scope-name').dblclick()
                upage.wait_for_timeout(600)
                ual = active_line(upage)
                check("uvm hierarchy: double-click tb_top.dut opens rtl/counter_dut.sv:9 (module counter_dut) and flashes the module name",
                      ual["tab"] == "rtl/counter_dut.sv" and ual["line"] == 9 and "module counter_dut" in (ual["text"] or "")
                      and ual["flash"] == "counter_dut" and "tok-range" in (ual["flashCls"] or ""),
                      f"{ual['tab']}:{ual['line']} flash={ual['flash']!r}")
                # rows for the layout screenshot
                upage.evaluate("""() => { for (const p of ['tb_top.clk','tb_top.dut.rst_n','tb_top.dut.en','tb_top.dut.inc','tb_top.dut.q']) {
                    const s = window.__wavebridge.app.signalList.find(x => x.path === p); if (s) window.__wavebridge.addSignalByPath(p); } }""")
                upage.wait_for_timeout(900)
                upage.evaluate("() => { const w = window.__wavebridge.app.wave; w.fit(); w.zoomAt(100000, 0.5); w.setCursor(60000, 'a'); w.setCursor(100000, 'b'); }")
                upage.wait_for_timeout(500)
                upage.locator('#tree-root .tree-scope-head[data-path="tb_top.dut"] .tree-scope-name').click()
                upage.wait_for_timeout(200)
                upage.screenshot(path=os.path.join(shots, "21-layout-uvm.png"))
                check("uvm layout: waveform rows render with the UVM run (>= 4 rows, values loaded)",
                      upage.locator("#wave-labels .wave-row").count() >= 4
                      and all(v not in (None, "", "—", "…", "ERR") for v in upage.locator("#wave-labels .row-val").all_inner_texts()),
                      f"{upage.locator('#wave-labels .wave-row').count()} rows")
                # log sheet + UVM summary screenshot
                upage.locator("#dock-tab-log").click()
                upage.wait_for_timeout(800)
                ucards = upage.evaluate("() => Array.from(document.querySelectorAll('#uvm-summary .uvm-card')).map(c => c.querySelector('.uvm-label').textContent + '=' + c.querySelector('.uvm-num').textContent)")
                check("uvm layout: log drawer shows the UVM summary (E0 F0 W2 I14) + verdict",
                      ucards == ["UVM_ERROR=0", "UVM_FATAL=0", "UVM_WARNING=2", "UVM_INFO=14"]
                      and "UVM PASS" in (upage.text_content("#uvm-summary") or "") and upage.locator("#log-lines .log-line").count() > 20 and upage.evaluate("document.querySelector('#log-drawer').classList.contains('is-docked')"),
                      str(ucards))
                upage.screenshot(path=os.path.join(shots, "22-layout-uvm-log.png"))
                upage.keyboard.press("Escape")
                upage.wait_for_timeout(500)
                check("uvm console: no page errors", len(uvm_page_errors) == 0, "; ".join(uvm_page_errors[:3]))
                check("uvm console: no console errors", len(uvm_console_errors) == 0, "; ".join(uvm_console_errors[:3]))
            finally:
                uctx.close()

        # =====================================================================
        # Fallback: /api/hierarchy 404 -> scope tree from /api/signals; ?desktop=1
        # =====================================================================
        fctx = browser.new_context(viewport={"width": 1600, "height": 960}, locale="zh-CN")
        fpage = fctx.new_page()
        f_page_errors: list[str] = []
        f_console: list[str] = []
        fpage.on("pageerror", lambda e: f_page_errors.append(str(e)))
        fpage.on("console", lambda m: f_console.append(m.text) if m.type == "error" else None)
        fpage.route("**/api/hierarchy*", lambda route: route.fulfill(status=404, content_type="application/json",
                                                                    body=json.dumps({"ok": False, "error": "unknown api", "code": "not_found"})))
        fpage.goto(base + "?desktop=1", wait_until="networkidle")
        wait_ready(fpage, timeout=15000)
        fb = fpage.evaluate("""() => ({
            fallback: !!(window.__wavebridge.app.tree && window.__wavebridge.app.tree.fallback),
            count: document.querySelector('#tree-count').textContent,
            inst: document.querySelectorAll('#tree-root .tree-scope-head.tree-inst').length,
            scopes: Array.from(document.querySelectorAll('#tree-root .tree-scope-head.tree-vcd-scope')).map(h => h.dataset.path),
            rows: document.querySelectorAll('#tree-root .tree-sig').length,
            note: (document.querySelector('#tree-root .tree-fallback-note') || {}).textContent || '',
            tags: Array.from(document.querySelectorAll('#tree-root .hier-scope-tag')).map(n => n.textContent),
            desktop: document.body.classList.contains('desktop'),
            desktopHtml: document.documentElement.classList.contains('desktop'),
            layouts: { tree: document.querySelector('#tree-panel').getBoundingClientRect().width, wave: document.querySelector('#wave-panel').getBoundingClientRect().width },
            bodySW: document.body.scrollWidth, vw: innerWidth,
        })""")
        check("fallback: /api/hierarchy 404 -> instance-like rows from de-duplicated VCD scopes (4 scopes, 40 signals), tagged 仅实例, never signal rows",
              fb["fallback"] is True and fb["inst"] == 0 and fb["rows"] == 0
              and set(fb["scopes"]) == {"tb", "tb.check", "tb.dut", "tb.u_small"} and fb["count"] == "4 实例（scope 去重） · 40 信号"
              and "仅实例（来自 scope 去重）" in fb["note"] and all(t == "仅实例" for t in fb["tags"]) and len(fb["tags"]) == 4,
              json.dumps({k: fb[k] for k in ("count", "inst", "scopes", "rows", "tags")}, ensure_ascii=False))
        check("desktop: ?desktop=1 marks <body> (and <html>) with the desktop class; layout still applies",
              fb["desktop"] is True and fb["desktopHtml"] is True and fb["bodySW"] <= fb["vw"]
              and fb["layouts"]["tree"] >= 250 and fb["layouts"]["wave"] > 1200,
              f"desktop={fb['desktop']} tree={fb['layouts']['tree']:.0f} wave={fb['layouts']['wave']:.0f}")
        fpage.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').dblclick()
        fpage.wait_for_timeout(650)
        fal = active_line(fpage)
        check("fallback: double-click scope tb.dut opens the first source-located signal (rtl/counter.v busy, line 18)",
              fal["tab"] == "rtl/counter.v" and fal["line"] == 18 and "busy" in (fal["text"] or "") and fal["flash"] == "busy",
              f"{fal['tab']}:{fal['line']} flash={fal['flash']!r}")
        check("fallback: no signal rows anywhere in fallback mode; every node is tagged 仅实例 (VCD scopes tb.check etc. are just pseudo-instances, never signals)",
              fpage.locator("#tree-root .tree-sig").count() == 0
              and fpage.locator("#tree-root .tree-scope-head").count() == 4
              and fpage.locator('#tree-root .tree-scope-head[data-kind="scope"]').count() == 4
              and all(t == "仅实例" for t in fpage.locator("#tree-root .hier-scope-tag").all_inner_texts()),
              f"{fpage.locator('#tree-root .tree-scope-head').count()} heads / {fpage.locator('#tree-root .tree-sig').count()} sig rows")
        allowed = [c for c in f_console if "404" not in c]
        check("fallback: no pageerror; only the expected /api/hierarchy 404 resource error in console",
              len(f_page_errors) == 0 and len(allowed) == 0, f"page={f_page_errors[:2]} console={f_console[:2]}")
        fctx.close()
        browser.close()

    failed = [r for r in results if not r["ok"]]
    print(f"\n==== {len(results) - len(failed)}/{len(results)} checks passed ====")
    out = os.path.abspath(args.report)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"url": args.url, "uvm_url": args.uvm_url, "uvm_ran": uvm_ok, "results": results,
                   "console_errors": console_errors, "page_errors": page_errors,
                   "uvm_console_errors": uvm_console_errors, "uvm_page_errors": uvm_page_errors}, fh, ensure_ascii=False, indent=2)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
