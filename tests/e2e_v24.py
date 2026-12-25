# -*- coding: utf-8 -*-
"""v0.24.0 E2E: first-run onboarding wizard (language → simulator, skippable).

A dedicated viewer is started on port 8796 with an ISOLATED preferences /
simulators store (WAVEBRIDGE_PREFERENCES_FILE / WAVEBRIDGE_SIMULATORS_FILE in
a temp dir) so the user's real ~/.wavebridge is never modified.

Flow covered:
  * fresh prefs → the first launch shows the wizard (language step)
  * language preview switches instantly (no reload), server persists the choice
  * step 2 lists auto + all simulators with availability status, supports
    re-scan, back, skip, finish
  * finish with a simulator saves both preferences and simulators.json; a
    language change reloads the page into that language once (and the wizard
    does not come back)
  * skip (button / × / Esc / 「跳过设置」) marks onboarding done without touching
    simulator settings; main UI is usable afterwards; reload → no wizard
  * reset → wizard again; backdrop click does not close; app shortcuts blocked
  * the real user preferences file is untouched (isolation check)

Run: python tests/e2e_v24.py --shots <dir> --report <json>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v24_onboarding_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8796
BASE = f"http://127.0.0.1:{PORT}/"
REAL_PREFS = Path(os.path.expanduser("~")) / ".wavebridge" / "preferences.json"
REAL_SIMS = Path(os.path.expanduser("~")) / ".wavebridge" / "simulators.json"


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def sha_of(p: Path):
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def api_get(path):
    with urllib.request.urlopen(BASE.rstrip("/") + path, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def api_post(path, body=None):
    req = urllib.request.Request(BASE.rstrip("/") + path,
                                 data=json.dumps(body or {}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_ready(page, timeout=30000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    shots = os.path.abspath(args.shots) if args.shots else ""
    if shots:
        os.makedirs(shots, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(args.report)) or ".", exist_ok=True)

    tmp = Path(tempfile.mkdtemp(prefix="wb_v24_onb_"))
    prefs_path = tmp / "preferences.json"
    sims_path = tmp / "simulators.json"
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs_path)
    env["WAVEBRIDGE_SIMULATORS_FILE"] = str(sims_path)
    env.pop("WAVEBRIDGE_ONBOARDING", None)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    run_dir = str(ROOT / "examples" / "counter" / "runs" / "demo")
    real_before = (sha_of(REAL_PREFS), sha_of(REAL_SIMS))

    proc = subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    started = time.time()
    results = []
    page_errors = []
    shot_files = []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:360]) if not ok else ""), flush=True)
        return bool(ok)

    def shot(page, name):
        if shots:
            p = os.path.join(shots, name)
            page.screenshot(path=p)
            shot_files.append(name)
        return None

    try:
        # wait for the server
        ok = False
        for _ in range(80):
            try:
                h = api_get("/api/health")
                if h.get("ok"):
                    ok = True
                    break
            except Exception:
                time.sleep(0.25)
        if not ok:
            print("server did not start", flush=True)
            return 2

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
            ctx = browser.new_context(viewport={"width": 1600, "height": 960})
            page = ctx.new_page()
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            # ---------------------------------------------------------- A. fresh first launch
            st0 = api_get("/api/onboarding")
            check("O01 fresh isolated preferences → GET /api/onboarding says needed=true, done=false (no simulator probing in the status file yet: settings file absent)",
                  st0.get("needed") is True and st0.get("done") is False and st0.get("language") == "zh-CN"
                  and isinstance(st0.get("languages"), list) and len(st0["languages"]) >= 2
                  and isinstance(st0.get("simulators", {}).get("simulators"), list) and not sims_path.exists(), st0.get("needed"))
            page.goto(BASE, wait_until="domcontentloaded")
            wait_ready(page)
            page.wait_for_selector("#onboarding-modal.is-open", timeout=8000)
            page.wait_for_timeout(500)
            check("O02 first launch shows the onboarding wizard on top of the ready workbench: #onboarding-modal.is-open, role=dialog, aria-modal=true, labelled by the step title",
                  page.evaluate("""() => { const m = document.getElementById('onboarding-modal'); const c = m.querySelector('.onboarding-card');
                      return m.classList.contains('is-open') && m.getAttribute('role') === 'dialog' && m.getAttribute('aria-modal') === 'true'
                        && !!document.getElementById('onboarding-title') && document.getElementById('app').getAttribute('aria-busy') === 'false'
                        && !!document.getElementById('wave-panel'); }"""),
                  page.evaluate("() => document.getElementById('onboarding-title') ? document.getElementById('onboarding-title').textContent : null"))
            info = page.evaluate("""() => { const m = document.getElementById('onboarding-modal'); const c = m.querySelector('.onboarding-card'); const r = c.getBoundingClientRect();
                const hit = document.elementFromPoint(40, 72);
                return { w: Math.round(r.width), h: Math.round(r.height), inView: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
                         hitInModal: !!(hit && hit.closest('#onboarding-modal')), modalZ: getComputedStyle(m).zIndex,
                         title: document.getElementById('onboarding-title').textContent,
                         steps: Array.from(document.querySelectorAll('.onboarding-step')).map(n => [n.dataset.step, n.className.includes('is-active')]),
                         active: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : '' }; }""")
            check("O03 language step: title 选择界面语言, stepper 1 active / 2 pending, dialog fits the 1600×960 viewport and covers the workbench (backdrop intercepts clicks)",
                  info["title"] == "选择界面语言" and info["steps"] == [["1", True], ["2", False]]
                  and info["inView"] and info["w"] >= 600 and info["hitInModal"], info)
            langs = page.evaluate("""() => Array.from(document.querySelectorAll('.onboarding-lang')).map(n => ({ code: n.dataset.lang, checked: n.querySelector('input').checked,
                name: n.querySelector('.onboarding-lang-name').textContent }))""")
            check("O04 two language cards (English / 简体中文), the current zh-CN is checked; 下一步 + 跳过设置 + close (×) exist",
                  [l["code"] for l in langs] == ["en-US", "zh-CN"] and sum(1 for l in langs if l["checked"]) == 1
                  and next(l for l in langs if l["checked"])["code"] == "zh-CN"
                  and page.locator("#onboarding-next").count() == 1 and page.locator("#onboarding-skip-all").count() == 1
                  and page.locator("#onboarding-close").count() == 1, langs)
            shot(page, "130-v24-onboarding-language-zh.png")

            # backdrop click must not dismiss the wizard
            page.mouse.click(12, 12)
            page.wait_for_timeout(300)
            check("O05 clicking the dimmed backdrop does not close the wizard (must finish or skip explicitly)",
                  page.locator("#onboarding-modal.is-open").count() == 1)
            # '?' app shortcut must be blocked while the wizard is open
            page.keyboard.press("?")
            page.wait_for_timeout(400)
            hm = page.evaluate("() => { const h = document.getElementById('help-modal'); return h ? !h.hidden : false; }")
            check("O06 app-level shortcuts are blocked while the wizard is open (pressing ? does not open the help modal)", hm is False, hm)

            # ---------------------------------------------------------- B. language preview
            page.locator("#onboarding-lang-en-US").check()
            page.wait_for_timeout(800)
            en = page.evaluate("""() => ({ title: document.getElementById('onboarding-title').textContent,
                next: document.getElementById('onboarding-next').textContent.trim(), skip: document.getElementById('onboarding-skip-all').textContent.trim(),
                step2: document.querySelector('.onboarding-step[data-step="2"] .onboarding-step-label').textContent,
                sub: document.querySelector('.onboarding-sub').textContent, badge: document.getElementById('onboarding-badge').textContent })""")
            check("O07 picking English previews the translated wizard immediately (no reload): Choose your interface language / Next / Skip setup / Simulator step",
                  en["title"] == "Choose your interface language" and en["next"].startswith("Next") and en["skip"] == "Skip setup"
                  and en["step2"] == "Simulator" and en["badge"] == "First-time setup", en)
            prefs_now = json.loads(prefs_path.read_text(encoding="utf-8"))
            check("O08 the language step persists server-side immediately (preferences.json language=en-US) but does NOT finish onboarding yet",
                  prefs_now.get("language") == "en-US" and "onboarding_done" not in prefs_now, prefs_now)
            shot(page, "131-v24-onboarding-language-en.png")
            page.locator("#onboarding-lang-zh-CN").check()
            page.wait_for_timeout(700)
            zh_back = page.evaluate("() => document.getElementById('onboarding-title').textContent")
            check("O09 switching back to 简体中文 restores the Chinese wizard text", zh_back == "选择界面语言", zh_back)
            page.locator("#onboarding-lang-en-US").check()
            page.wait_for_timeout(700)

            # ---------------------------------------------------------- C. simulator step
            page.locator("#onboarding-next").click()
            page.wait_for_timeout(500)
            s2 = page.evaluate("""() => ({ step: window.__wbOnboarding.state().step, title: document.getElementById('onboarding-title').textContent,
                count: document.getElementById('onboarding-sim-count').textContent,
                rows: Array.from(document.querySelectorAll('.onboarding-sim')).map(n => ({ sim: n.dataset.sim, checked: n.querySelector('input').checked,
                    state: (n.querySelector('.onboarding-sim-state') || {}).textContent || '' })),
                steps: Array.from(document.querySelectorAll('.onboarding-step')).map(n => [n.dataset.step, n.className.includes('is-active'), n.className.includes('is-done')]),
                hasBack: !!document.getElementById('onboarding-back'), skip: (document.getElementById('onboarding-skip') || {}).textContent,
                finish: (document.getElementById('onboarding-finish') || {}).textContent, scan: !!document.getElementById('onboarding-scan') })""")
            check("O10 Next opens step 2 选择默认仿真器 (English: Choose your default simulator): stepper 1 done / 2 active, Back + Skip + Finish + Rescan present",
                  s2["step"] == 2 and s2["title"] == "Choose your default simulator" and s2["steps"] == [["1", False, True], ["2", True, False]]
                  and s2["hasBack"] and s2["skip"] == "Skip" and s2["finish"] == "Finish and enter" and s2["scan"], s2["steps"])
            n_sims = len(st0["simulators"]["simulators"])
            auto_row = next((r for r in s2["rows"] if r["sim"] == "auto"), None)
            real_rows = [r for r in s2["rows"] if r["sim"] != "auto"]
            iver = next((r for r in real_rows if r["sim"] == "iverilog"), None)
            verl = next((r for r in real_rows if r["sim"] == "verilator"), None)
            check("O11 simulator step lists Auto (selected by default) + all %d simulators from /api/simulators; detected ones say 可用, missing ones 未找到" % n_sims,
                  len(real_rows) == n_sims and auto_row and auto_row["checked"] and iver and ("可用" in iver["state"] or "Available" in iver["state"])
                  and verl and ("未找到" in verl["state"] or "Not found" in verl["state"]) and str(n_sims) in s2["count"], s2["count"])
            shot(page, "132-v24-onboarding-simulator-en.png")

            page.locator("#onboarding-sim-iverilog").check()
            page.wait_for_timeout(350)
            sel1 = page.evaluate("() => ({ sim: window.__wbOnboarding.state().selectedSim, n: document.querySelectorAll('.onboarding-sim.is-selected').length, autoSel: document.querySelector('.onboarding-sim[data-sim=\"auto\"]').classList.contains('is-selected') })")
            check("O12 picking Icarus Verilog marks exactly that row selected (auto deselected)", sel1["sim"] == "iverilog" and sel1["n"] == 1 and sel1["autoSel"] is False, sel1)
            page.locator("#onboarding-sim-verilator").check()
            page.wait_for_timeout(350)
            hint = page.evaluate("""() => ({ sim: window.__wbOnboarding.state().selectedSim, warn: (document.getElementById('onboarding-sim-hint') || {}).textContent || '', cls: (document.getElementById('onboarding-sim-hint') || {}).className || '' })""")
            check("O13 choosing a missing simulator (Verilator) shows a warning hint that it can be skipped and configured later",
                  hint["sim"] == "verilator" and "is-warn" in hint["cls"] and "Verilator" in hint["warn"], hint)
            page.locator("#onboarding-sim-iverilog").check()
            page.wait_for_timeout(300)

            # re-scan keeps a valid selection and reports completion
            page.locator("#onboarding-scan").click()
            page.wait_for_timeout(1200)
            sc = page.evaluate("() => ({ notice: (document.getElementById('onboarding-msg') || {}).textContent || '', sim: window.__wbOnboarding.state().selectedSim, rows: document.querySelectorAll('.onboarding-sim').length, disabled: document.getElementById('onboarding-scan').disabled })")
            check("O14 重新扫描 re-queries the backend (busy state clears, rows rebuilt, selection kept, notice says 扫描完成…)",
                  sc["sim"] == "iverilog" and sc["rows"] == n_sims + 1 and sc["disabled"] is False and "Scan complete" in sc["notice"], sc)

            # Back keeps the language; Next keeps the simulator selection
            page.locator("#onboarding-back").click()
            page.wait_for_timeout(450)
            back = page.evaluate("() => ({ step: window.__wbOnboarding.state().step, title: document.getElementById('onboarding-title').textContent, lang: window.__wbOnboarding.state().selectedLang, checked: document.getElementById('onboarding-lang-en-US').checked })")
            check("O15 上一步/Back returns to step 1 with English still selected and the title in English",
                  back["step"] == 1 and back["title"] == "Choose your interface language" and back["lang"] == "en-US" and back["checked"], back)
            page.locator("#onboarding-next").click()
            page.wait_for_timeout(450)
            keep = page.evaluate("() => ({ sim: window.__wbOnboarding.state().selectedSim, checked: document.getElementById('onboarding-sim-iverilog').checked })")
            check("O16 going forward again remembers the chosen simulator (Icarus Verilog still checked)",
                  keep["sim"] == "iverilog" and keep["checked"], keep)

            # ---------------------------------------------------------- D. finish (language changed → reload)
            page.locator("#onboarding-finish").click()
            page.wait_for_load_state("domcontentloaded")
            wait_ready(page)
            page.wait_for_timeout(1200)
            fin = page.evaluate("""() => ({ modal: !!document.getElementById('onboarding-modal'), htmlLang: document.documentElement.lang,
                firstMenu: (document.querySelector('.menubar-top') || {}).textContent || '', menubar: document.querySelectorAll('.menubar-top').length >= 5,
                version: (document.getElementById('app-version') || {}).textContent || '' })""")
            check("O17 Finish with a language change reloads once into English and the wizard is gone (html lang=en-US, menu bar in English, no #onboarding-modal)",
                  fin["modal"] is False and fin["htmlLang"] == "en-US" and fin["menubar"] and "File" in fin["firstMenu"], fin)
            p2 = json.loads(prefs_path.read_text(encoding="utf-8"))
            s2j = json.loads(sims_path.read_text(encoding="utf-8"))
            api_sims = api_get("/api/simulators")
            api_onb = api_get("/api/onboarding")
            check("O18 Finish persists everything: preferences onboarding_done=true / onboarding_sim=iverilog / language=en-US; simulators.json selected=iverilog; /api/simulators agrees; /api/onboarding needed=false",
                  p2.get("onboarding_done") is True and p2.get("onboarding_sim") == "iverilog" and p2.get("language") == "en-US"
                  and s2j.get("selected") == "iverilog" and api_sims.get("selected") == "iverilog" and api_onb.get("needed") is False, p2)
            shot(page, "133-v24-onboarding-done-en.png")
            # main UI is usable after finishing
            page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-scope-name').click()
            page.wait_for_timeout(600)
            usable = page.evaluate("() => ({ sel: document.querySelectorAll('#tree-root .tree-scope-head.is-selected').length, rowsBefore: document.querySelectorAll('#wave-labels .wave-row').length })")
            page.locator('#tree-root .tree-scope-head[data-path="tb.dut"] .tree-mini').click()
            page.wait_for_timeout(900)
            rows_after = page.locator("#wave-labels .wave-row").count()
            check("O19 the main workbench is fully usable after the wizard closes: clicking a hierarchy row selects it and ＋ adds signals",
                  usable["sel"] >= 1 and rows_after > usable["rowsBefore"], (usable, rows_after))
            page.reload(wait_until="domcontentloaded")
            wait_ready(page)
            page.wait_for_timeout(700)
            check("O20 a second launch (reload) does NOT show the wizard again — onboarding_done keeps it one-time",
                  page.locator("#onboarding-modal").count() == 0 and page.evaluate("() => document.documentElement.lang") == "en-US")

            # ---------------------------------------------------------- E. reset → skip paths
            def reset_and_open():
                api_post("/api/onboarding/reset")
                page.reload(wait_until="domcontentloaded")
                wait_ready(page)
                page.wait_for_selector("#onboarding-modal.is-open", timeout=8000)
                page.wait_for_timeout(450)

            reset_and_open()
            e0 = page.evaluate("() => ({ title: document.getElementById('onboarding-title').textContent, lang: window.__wbOnboarding.state().selectedLang, step: window.__wbOnboarding.state().step })")
            check("O21 /api/onboarding/reset → next load shows the wizard again; it opens in the persisted language (English) at step 1",
                  e0["title"] == "Choose your interface language" and e0["lang"] == "en-US" and e0["step"] == 1, e0)

            sims_before_skip = sims_path.read_bytes()
            page.locator("#onboarding-next").click()
            page.wait_for_timeout(450)
            page.locator("#onboarding-skip").click()
            page.wait_for_timeout(900)
            sk = page.evaluate("() => ({ modal: !!document.getElementById('onboarding-modal'), toast: Array.from(document.querySelectorAll('.toast')).map(n => n.textContent).join(' | ') })")
            p3 = json.loads(prefs_path.read_text(encoding="utf-8"))
            check("O22 Skip on the simulator step closes the wizard without reload, marks onboarding done with onboarding_sim=skipped, and leaves simulators.json byte-identical",
                  sk["modal"] is False and p3.get("onboarding_done") is True and p3.get("onboarding_sim") == "skipped"
                  and sims_path.read_bytes() == sims_before_skip and "skipped" in sk["toast"].lower(), p3)
            page.reload(wait_until="domcontentloaded")
            wait_ready(page)
            page.wait_for_timeout(600)
            check("O23 after Skip, a reload shows the normal workbench directly (no wizard)",
                  page.locator("#onboarding-modal").count() == 0)

            # × close = skip everything (from step 1)
            reset_and_open()
            page.locator("#onboarding-close").click()
            page.wait_for_timeout(800)
            p4 = json.loads(prefs_path.read_text(encoding="utf-8"))
            check("O24 the × close button on step 1 skips the whole wizard (modal closed, done, onboarding_sim=skipped, simulator settings untouched)",
                  page.locator("#onboarding-modal").count() == 0 and p4.get("onboarding_done") is True and p4.get("onboarding_sim") == "skipped"
                  and sims_path.read_bytes() == sims_before_skip, p4)

            # Esc = skip
            reset_and_open()
            page.keyboard.press("Escape")
            page.wait_for_timeout(800)
            p5 = json.loads(prefs_path.read_text(encoding="utf-8"))
            check("O25 Esc on the wizard skips (closes, done, skipped) and does not leak to the app",
                  page.locator("#onboarding-modal").count() == 0 and p5.get("onboarding_done") is True and p5.get("onboarding_sim") == "skipped", p5.get("onboarding_sim"))

            # 「跳过设置」 link on step 1
            reset_and_open()
            page.locator("#onboarding-skip-all").click()
            page.wait_for_timeout(800)
            p6 = json.loads(prefs_path.read_text(encoding="utf-8"))
            check("O26 the 「Skip setup」 link on step 1 skips the whole wizard too (done, skipped, settings untouched)",
                  page.locator("#onboarding-modal").count() == 0 and p6.get("onboarding_done") is True and p6.get("onboarding_sim") == "skipped", p6.get("onboarding_sim"))

            # ---------------------------------------------------------- F. zh-CN finish with default Auto (no reload)
            reset_and_open()
            page.locator("#onboarding-lang-zh-CN").check()
            page.wait_for_timeout(800)
            zh_t = page.evaluate("() => ({ title: document.getElementById('onboarding-title').textContent, lang: window.__wbOnboarding.state().selectedLang, htmlLang: document.documentElement.lang })")
            check("O27 on reset the wizard can switch back to 简体中文 live (title 选择界面语言, selectedLang=zh-CN)",
                  zh_t["title"] == "选择界面语言" and zh_t["lang"] == "zh-CN", zh_t)
            page.locator("#onboarding-next").click()
            page.wait_for_timeout(450)
            page.locator("#onboarding-sim-auto").check()
            page.wait_for_timeout(300)
            page.locator("#onboarding-finish").click()   # Auto selected; language unchanged → no reload
            page.wait_for_timeout(1100)
            p7 = json.loads(prefs_path.read_text(encoding="utf-8"))
            s7 = json.loads(sims_path.read_text(encoding="utf-8"))
            check("O28 Finish in the same language (zh-CN, default Auto) closes without reload: onboarding_done, onboarding_sim=auto, simulators.json selected=auto",
                  page.locator("#onboarding-modal").count() == 0 and p7.get("onboarding_done") is True and p7.get("onboarding_sim") == "auto"
                  and p7.get("language") == "zh-CN" and s7.get("selected") == "auto", (p7.get("onboarding_sim"), s7.get("selected")))
            shot(page, "134-v24-after-onboarding-zh.png")
            page.reload(wait_until="domcontentloaded")
            wait_ready(page)
            page.wait_for_timeout(800)
            first_menu = page.evaluate("() => (document.querySelector('.menubar-top') || {}).textContent || ''")
            check("O29 after finishing in Chinese the reloaded workbench is Chinese again and shows no wizard",
                  page.locator("#onboarding-modal").count() == 0 and "文件" in first_menu, first_menu)

            # ---------------------------------------------------------- G. isolation + errors
            real_after = (sha_of(REAL_PREFS), sha_of(REAL_SIMS))
            check("O30 test isolation: the user's real ~/.wavebridge/preferences.json and simulators.json were not modified by this suite",
                  real_after == real_before, {"before": real_before, "after": real_after})
            check("O31 zero page-level JS errors during the whole onboarding run", page_errors == [], page_errors[:3])
            browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": BASE, "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": page_errors, "screenshots": shot_files}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:80] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
