# -*- coding: utf-8 -*-
"""v0.16 E2E: UI language selection (设置 → 语言), Chinese/English, user-added
language files in language/ folder, and label layout (no clipped text).

Requires a live viewer on --url (default http://127.0.0.1:8765/).
The test restores 简体中文 at the end.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime

from playwright.sync_api import sync_playwright

try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_REPORT = os.path.join(HERE, "e2e_v16_i18n_report.json")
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


def api(base, path, body=None):
    req = urllib.request.Request(base.rstrip("/") + path,
                                 data=(json.dumps(body).encode() if body is not None else None),
                                 headers={"Content-Type": "application/json"},
                                 method=("POST" if body is not None else "GET"))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description="WaveBridge v0.16 e2e (i18n)")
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
        if shots_dir:
            p = os.path.join(shots_dir, name)
            page.screenshot(path=p)
            shot_files.append(p)

    # make sure we start from Chinese
    try:
        api(base, "/api/language/select", {"code": "zh-CN"})
    except Exception:
        pass

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(base, wait_until="domcontentloaded")
        wait_ready(page)

        # ---- A. language files listed ------------------------------------
        print("\n--- A. /api/languages + language folder ---", flush=True)
        d = page.evaluate("async () => await window.__wavebridge.api.languages()")
        codes = [l["code"] for l in d["languages"]]
        check("A01 language API lists the built-in zh-CN and en-US files (language/ folder) and the current language zh-CN",
              d["current"] == "zh-CN" and "zh-CN" in codes and "en-US" in codes, d["languages"])
        check("A02 the language directories include the repo/exe language/ folder and the user ~/.wavebridge/languages folder",
              any(x.replace("\\", "/").endswith("verilog仿真器/language") for x in d["dirs"])
              and any(x.replace("\\", "/").endswith(".wavebridge/languages") for x in d["dirs"]), d["dirs"])

        # ---- B. custom language file added by the user --------------------
        print("\n--- B. user-added language file ---", flush=True)
        userdir = os.path.join(os.path.expanduser("~"), ".wavebridge", "languages")
        os.makedirs(userdir, exist_ok=True)
        custom = os.path.join(userdir, "_wb_e2e_test-language.json")
        try:
            with open(custom, "w", encoding="utf-8") as fh:
                json.dump({"code": "_wb_e2e_test-language", "name": "Testish", "nativeName": "Testish",
                           "strings": {"文件": "File*", "仿真": "Sim*", "设置": "Set*", "视图": "View*", "帮助": "Help*"}}, fh, ensure_ascii=False)
            d2 = page.evaluate("async () => await window.__wavebridge.api.languages()")
            c2 = {l["code"]: l for l in d2["languages"]}
            check("B01 dropping a new JSON into ~/.wavebridge/languages makes it appear in the language list without a restart",
                  "_wb_e2e_test-language" in c2 and c2["_wb_e2e_test-language"]["nativeName"] == "Testish", d2["languages"])
        finally:
            try:
                os.remove(custom)
            except OSError:
                pass

        # ---- C. switch to English through 设置 → 语言 ---------------------
        print("\n--- C. 设置 → 语言 → English ---", flush=True)
        page.locator("#mb-settings").click()
        page.wait_for_timeout(350)
        items = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => (n.querySelector('.mb-label') || {}).textContent || '')")
        check("C01 v0.18: 设置 menu has 语言 (仿真器… moved to 仿真)", items == ["语言"], items)
        page.locator(".menubar-dropdown .mb-item").filter(has_text="语言").hover()
        page.wait_for_timeout(500)
        subs = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-sub .mb-item')).map(n => (n.querySelector('.mb-label') || {}).textContent || '')")
        check("C02 语言 submenu lists the language files (English / 简体中文)",
              "English" in subs and "简体中文" in subs, subs)
        page.screenshot(path=os.path.join(os.environ.get("TEMP", "."), "wb_v16_zh_lang_menu.png"))
        page.locator(".menubar-sub .mb-item").filter(has_text="English").click()
        page.wait_for_timeout(1400)
        wait_ready(page)

        menus = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-top')).map(n => n.textContent.trim())")
        check("C03 after picking English the page reloads with translated top-level menus: File / Simulate / Settings / View / Help",
              menus == ["File", "Simulate", "Settings", "View", "Help"], menus)
        tabs = page.evaluate("() => Array.from(document.querySelectorAll('#dock-tabs .dock-tab-label')).map(n => n.textContent)")
        check("C04 dock tab labels are translated: Waveform / Log / Compile / Signal trace",
              tabs == ["Waveform", "Log", "Compile", "Signal trace"], tabs)
        btns = page.evaluate("() => ['btn-source-files', 'btn-source-edit', 'btn-clear-waves'].map(id => (document.getElementById(id) || {}).textContent || '')")
        fit_aria = page.evaluate("() => { const b = document.getElementById('btn-fit'); return b ? (b.getAttribute('aria-label') || '') : null; }")
        check("C05 v0.20: toolbar text buttons translated (Files ▾ / Edit / Clear); Fit is a [100] icon with a translated aria-label; no copy-path button",
              btns == ["Files ▾", "Edit", "Clear"] and page.locator('#btn-source-copy').count() == 0
              and page.locator('#btn-tree-expand').count() == 0
              and fit_aria == "Fit all (F)" and page.locator('#btn-fit').text_content().strip() == "100", {"btns": btns, "aria": fit_aria})

        # menu items in English and not clipped
        page.locator("#mb-file").click()
        page.wait_for_timeout(400)
        mi = page.evaluate("""() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item')).map(n => {
            const r = n.getBoundingClientRect(); const lab = n.querySelector('.mb-label');
            return { t: (lab || {}).textContent || '', clipW: n.scrollWidth > n.clientWidth + 1, clipH: n.scrollHeight > n.clientHeight + 1,
                     w: Math.round(r.width), h: Math.round(r.height) }; })""")
        labels = [x["t"] for x in mi]
        check("C06 File menu is in English: Open project folder… / Open project and run… / Project settings… / Open waveform file… / Exit",
              "Open project folder…" in labels and "Open project and run…" in labels and "Project settings…" in labels
              and "Open waveform file…" in labels and "Exit" in labels, labels)
        check("C07 none of the translated menu items is clipped horizontally or vertically (longer English labels wrap / widen the menu instead)",
              all(not x["clipW"] and not x["clipH"] for x in mi), mi)
        dd = page.evaluate("() => { const d = document.querySelector('.menubar-dropdown'); const r = d.getBoundingClientRect(); return { w: Math.round(r.width), r: Math.round(r.right), vw: innerWidth }; }")
        check("C08 the dropdown menu widens to fit the English text (width > the old 244px min) and still fits in the viewport",
              dd["w"] >= 244 and dd["r"] <= dd["vw"], dd)
        shot(page, "111-v16-english-menu.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)

        # ---- C2. v0.17.0: English is complete; hierarchy counters & verbose help trimmed -----
        print("\n--- C2. English completeness + declutter ---", flush=True)
        leftover = page.evaluate("""() => {
            const bad = [];
            const it = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
            let n;
            while ((n = it.nextNode())) {
                const t = (n.nodeValue || '').trim();
                if (!t || !/[\\u4e00-\\u9fff]/.test(t)) continue;
                const p = n.parentElement; if (!p) continue;
                const cs = getComputedStyle(p);
                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                if (p.closest('pre, code, .log-text, .code-line, .xterm, .sheet-pane')) continue;
                // command lines / paths may contain CJK folder names
                if (/^[A-Za-z]:\\\\|^\\$ /.test(t)) continue;
                bad.push(t.slice(0, 60));
            }
            for (const el of document.querySelectorAll('[title], [placeholder], [aria-label], [data-tip]')) {
                for (const a of ['title', 'placeholder', 'aria-label', 'data-tip']) {
                    const v = el.getAttribute(a);
                    if (v && /[\\u4e00-\\u9fff]/.test(v) && !/^[A-Za-z]:\\\\/.test(v)) bad.push(a + ':' + v.slice(0, 50));
                }
            }
            return bad;
        }""")
        check("C09 v0.17: in English mode the visible UI has no leftover Chinese (text nodes, titles, placeholders, aria-labels, data-tips; code/log/path content excluded) — was ~400 strings before",
              leftover == [], leftover[:12])
        cc = page.evaluate("""() => { const tc = document.getElementById('tree-count'); const sc = document.querySelector('.tree-scope-count');
            return { tc: tc ? getComputedStyle(tc).display : 'missing', sc: sc ? getComputedStyle(sc).display : 'missing',
                     shown: Array.from(document.querySelectorAll('.tree-scope-count, #tree-count')).filter(e => getComputedStyle(e).display !== 'none').length }; }""")
        check("C10 v0.17 declutter: the hierarchy instance/signal counters are hidden in the header (#tree-count) and on every row (.tree-scope-count)",
              cc["tc"] == "none" and cc["sc"] == "none" and cc["shown"] == 0, cc)
        # help dialog: concise
        page.locator("#btn-help").click()
        page.wait_for_timeout(500)
        hd = page.evaluate("""() => { const m = document.getElementById('help-modal'); const t = (m.innerText || ''); const lc = t.toLowerCase(); return { len: t.length, items: m.querySelectorAll('.help-list li').length,
            has: { keys: lc.includes('shortcuts'), ops: lc.includes('common actions'), logic: lc.includes('logic'), save: lc.includes('ctrl+s') } }; }""")
        check("C11 v0.17 concise help (English): Shortcuts + Common actions sections, ≤ 24 list items, < 2600 chars (the old verbose guide was 60+ lines / > 6000 chars)",
              hd["has"]["keys"] and hd["has"]["ops"] and hd["has"]["logic"] and hd["has"]["save"] and hd["items"] <= 24 and hd["len"] < 2600, hd)
        shot(page, "114-v17-help-concise-en.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        # ---- D. switch back to Chinese via 设置 → 语言 -------------------
        print("\n--- D. back to 简体中文 ---", flush=True)
        page.locator("#mb-settings").click(); page.wait_for_timeout(350)
        page.locator(".menubar-dropdown .mb-item").filter(has_text="Language").hover(); page.wait_for_timeout(500)
        page.locator(".menubar-sub .mb-item").filter(has_text="简体中文").click()
        page.wait_for_timeout(1400)
        wait_ready(page)
        menus2 = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-top')).map(n => n.textContent.trim())")
        check("D01 picking 简体中文 switches back: 文件 / 仿真 / 设置 / 视图 / 帮助", menus2 == ["文件", "仿真", "设置", "视图", "帮助"], menus2)
        tabs2 = page.evaluate("() => Array.from(document.querySelectorAll('#dock-tabs .dock-tab-label')).map(n => n.textContent)")
        check("D02 dock tabs back to 波形 / 日志 / 编译 / 信号追踪", tabs2 == ["波形", "日志", "编译", "信号追踪"], tabs2)
        sel = page.evaluate("async () => (await window.__wavebridge.api.languages()).current")
        check("D03 the choice persists server-side (~/.wavebridge/preferences.json): /api/languages current == zh-CN", sel == "zh-CN", sel)

        # 仿真 single button still there after i18n
        page.locator("#mb-sim").click(); page.wait_for_timeout(300)
        sims = page.evaluate("() => Array.from(document.querySelectorAll('.menubar-dropdown .mb-item .mb-label')).map(n => n.textContent)")
        check("D04 v0.18: 仿真 menu has 运行仿真 + 仿真器… (separated)", sims == ["运行仿真", "仿真器…"], sims)
        page.keyboard.press("Escape")
        check("D05 no page-level JS error occurred during language switching", page_errors == [], page_errors[:3])

        # v0.17.0: concise Chinese help + header counter hidden + ＋ still right aligned
        page.locator("#btn-help").click(); page.wait_for_timeout(500)
        hdz = page.evaluate("""() => { const m = document.getElementById('help-modal'); const t = m.innerText || ''; return { len: t.length, items: m.querySelectorAll('.help-list li').length,
            has: { keys: t.includes('快捷键'), ops: t.includes('常用操作'), logic: t.includes('逻辑运算'), save: t.includes('Ctrl+S'),
                   old: t.includes('最完整的') || t.includes('只显示设计实例（不显示信号与 VCD scope）') } }; }""")
        check("D06 中文帮助也精简：快捷键 + 常用操作 两栏，≤ 24 条，< 2600 字（旧的冗长 help 已移除：大波形/URL 参数/拖拽细节/长段落）",
              hdz["has"]["keys"] and hdz["has"]["ops"] and hdz["has"]["logic"] and hdz["has"]["save"]
              and not hdz["has"]["old"] and hdz["items"] <= 24 and hdz["len"] < 2600, hdz)
        shot(page, "115-v17-help-concise-zh.png")
        page.keyboard.press("Escape"); page.wait_for_timeout(300)
        geo = page.evaluate("""() => { const h = document.querySelector('#tree-root .tree-scope-head'); const r = h.getBoundingClientRect();
            const plus = h.querySelector('.tree-mini'); const pb = plus ? plus.getBoundingClientRect() : null;
            const c = getComputedStyle(document.getElementById('tree-count'));
            return { countHidden: c.display === 'none', hw: Math.round(r.width), plusR: pb ? Math.round(pb.right) : null,
                     plusL: pb ? Math.round(pb.left) : null, center: Math.round(r.left + r.width / 2) }; }""")
        check("D07 v0.17: with the counters hidden the ＋ button stays at the right edge (margin-left:auto) so clicking the middle of a row selects it — it does not add all 40 signals",
              geo["countHidden"] and geo["plusR"] is not None and geo["plusR"] >= geo["hw"] - 24 and geo["plusL"] > geo["center"],
              geo)

        ctx.close()
        browser.close()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": elapsed, "url": base,
              "total": total, "passed": passed, "failed": total - passed, "checks": results,
              "page_errors": page_errors, "screenshots": shot_files}
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs)  report: %s" % (passed, total, elapsed, os.path.abspath(args.report)), flush=True)
    if passed != total:
        print("FAILED:", [r["name"] for r in results if not r["ok"]], flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
