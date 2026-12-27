# -*- coding: utf-8 -*-
"""v0.13 E2E: menubar merge / single-flight window load / 1-bit thickness / PTY terminal.

Covers the four v0.13 changes on the real backends:

  A. menubar merge — no .topbar / .brand row; run meta + timescale chip +
     #btn-side / #btn-help live at the far right INSIDE the 26px #menubar;
     menus still open/keyboard-navigate/close on right-cluster click; fits
     at 1600 and 1100 wide without horizontal overflow.
  B. first-paint / stuck "正在加载波形…" — on the forced-window viewer (8791)
     several signals added back-to-back (no gap) must ALL get their window
     without any pointer interaction; canvas has drawn pixels with zero clicks;
     a row forced into a stuck state is recovered by the watchdog.
  C. single-bit thickness — 1-bit rows are 36px tall (same as multi-bit), the
     high/low levels span the same 22px band as the multi-bit bus box, and the
     strokes are thick (>= 3 px).
  D. interactive terminal (ConPTY + xterm.js) — 交互终端 toggle, xterm buffer
     gets the PowerShell prompt, keystrokes run commands, `opencode --version`
     and the full-screen `opencode` TUI both work inside the sidebar, and
     typing an interactive command in the line-mode terminal auto-hands off.
  E. /api/term/* pty contract (start mode=pty, raw input, resize, stop).

Usage:
    python tests/e2e_v13.py [--url http://127.0.0.1:8765/]
                            [--win-url http://127.0.0.1:8791/]
                            [--shots docs/screenshots] [--report FILE] [--headed]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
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
DEFAULT_REPORT = os.path.join(HERE, "e2e_v13_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(HERE, "..", "docs", "screenshots"))
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    raise SystemExit("no chrome/edge found")


def wait_until(page, expr, arg=None, timeout=8000, polling=60):
    try:
        page.wait_for_function(expr, arg=arg, timeout=timeout, polling=polling)
        return True
    except PWTimeout:
        return False


def wait_ready(page, timeout=30000):
    page.wait_for_selector("#app[aria-busy='false']", timeout=timeout)
    page.wait_for_timeout(450)


def post_json(url, payload, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get_json(url, timeout=20):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


NONBG_JS = """() => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d');
  const d = ctx.getImageData(0, 0, c.width, c.height).data; let n = 0;
  for (let i = 0; i < d.length; i += 4) { if (Math.abs(d[i] - 12) > 12 || Math.abs(d[i+1] - 17) > 12 || Math.abs(d[i+2] - 24) > 12) n++; }
  return { nonbg: n, cw: c.width, ch: c.height, rows: w.rows.length }; }"""

STUCK_JS = """() => { const w = window.__wavebridge.app.wave; return { rows: w.rows.map(r => ({ p: r.sig.path, n: r.series ? r.series.length : null, loading: !!r.loading, wl: !!r.winLoading, err: r.error || null, hasWin: !!r.win })), busy: !!w._winBusy, again: !!w._winAgain, raf: w._raf, windowed: !!w.windowed, storage: w.storage }; }"""

BUF_JS = """() => { const t = window.__wavebridgeShell.state.term; if (!t.xterm) return ''; const b = t.xterm.buffer.active; let s = ''; for (let i = 0; i < b.length; i++) { const l = b.getLine(i); if (l) s += l.translateToString(true) + '\\n'; } return s; }"""

BAND_JS = """(args) => { const w = window.__wavebridge.app.wave; const c = w.canvas; const ctx = c.getContext('2d'); const yTop = args.yTop, h = args.h;
  const img = ctx.getImageData(0, 0, c.width, c.height).data;
  const bg = [img[0], img[1], img[2]];   // top-left corner is plot background
  const isBg = (i) => Math.abs(img[i] - bg[0]) <= 14 && Math.abs(img[i+1] - bg[1]) <= 14 && Math.abs(img[i+2] - bg[2]) <= 14;
  const cols = [];
  for (let x = 30; x < c.width - 20; x += 5) {
    const ys = [];
    for (let y = yTop; y < yTop + h; y++) { const i = (y * c.width + x) * 4; if (!isBg(i)) ys.push(y - yTop); }
    if (ys.length) cols.push({ x, ys });
  }
  if (!cols.length) return { cols: 0, err: 'no non-bg pixels in band' };
  const means = cols.map(o => o.ys.reduce((a, b) => a + b, 0) / o.ys.length);
  const all = cols.flatMap(o => o.ys);
  const th = cols.map(o => o.ys.length).sort((a, b) => a - b);
  // per-row coverage: the bus box body is the run of rows present in >= 25% of columns
  const rowsCov = new Array(h).fill(0); for (const o of cols) for (const y of o.ys) rowsCov[y]++;
  const bodyRows = []; for (let y = 0; y < h; y++) if (rowsCov[y] >= 0.25 * cols.length) bodyRows.push(y);
  return { cols: cols.length, meanMin: Math.min(...means), meanMax: Math.max(...means), sep: Math.max(...means) - Math.min(...means),
           spanMin: Math.min(...all), spanMax: Math.max(...all), extent: Math.max(...all) - Math.min(...all) + 1,
           bodyTop: bodyRows.length ? Math.min(...bodyRows) : null, bodyBottom: bodyRows.length ? Math.max(...bodyRows) : null,
           bodyExtent: bodyRows.length ? Math.max(...bodyRows) - Math.min(...bodyRows) + 1 : 0,
           medThick: th[Math.floor(th.length / 2)], bg }; }"""


def main() -> int:
    ap = argparse.ArgumentParser(description="WaveBridge v0.13 e2e (menubar / first paint / 1-bit / PTY terminal)")
    ap.add_argument("--url", default="http://127.0.0.1:8765/")
    ap.add_argument("--win-url", default="http://127.0.0.1:8791/")
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    base = args.url
    win_base = args.win_url
    shots_dir = args.shots if args.shots != "" else None
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
    started = datetime.now()
    results = []
    shot_files = []
    shot_info = []
    console_errors = []
    page_errors = []
    known_console = []
    info = {"url": base, "win_url": win_base}

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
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
            return None
        p = os.path.join(shots_dir, name)
        page.screenshot(path=p)
        shot_files.append(name)
        shot_info.append((name, os.path.exists(p), os.path.getsize(p) if os.path.exists(p) else 0))
        return p

    def new_page(browser):
        ctx = browser.new_context(viewport={"width": 1600, "height": 960})
        page = ctx.new_page()
        page.on("console", note_console)
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        return ctx, page

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed, executable_path=find_chrome())
        try:
            # =================================================================
            # A. menubar merge
            # =================================================================
            print("\n--- A. menubar merge (no brand row; run meta + actions at far right) ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            m = page.evaluate("""() => { const q = s => document.querySelector(s); const R = s => { const e = q(s); if (!e) return null; const b = e.getBoundingClientRect(); return { l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) }; };
                const tops = Array.from(document.querySelectorAll('.menubar-top')).map(n => ({ id: n.id, r: Math.round(n.getBoundingClientRect().right) }));
                return { topbar: q('.topbar') ? 1 : 0, brand: document.querySelectorAll('.brand, .brand-name, .brand-sub, .brand-mark').length,
                  tagline: !!(document.body.innerText || '').includes('RTL simulation · waveform · source workbench'),
                  bar: R('#menubar'), right: R('.menubar-right'), runMeta: R('.menubar-right .run-meta'), tops, proj: (q('#run-project') || {}).textContent,
                  run: (q('#run-id') || {}).textContent, badge: (q('#status-badge') || {}).textContent, ts: (q('#wave-timescale') || {}).textContent,
                  chip: R('#timescale-chip'), side: R('#btn-side'), help: R('#btn-help'), wb: R('#workbench'), bb: R('.bottombar'),
                  sw: document.documentElement.scrollWidth, vw: innerWidth }; }""")
            check("A01 v0.13: the old 36px brand row is gone — no .topbar, no .brand* elements, no 'RTL simulation · waveform · source workbench' tagline",
                  m["topbar"] == 0 and m["brand"] == 0 and m["tagline"] is False, {k: m[k] for k in ("topbar", "brand", "tagline")})
            check("A02 v0.13: #menubar stays 26px and the workbench starts right below it (gained the 36px row): #workbench top == 26, .bottombar bottom == 960",
                  m["bar"]["h"] == 26 and m["bar"]["t"] == 0 and m["wb"]["t"] == 26 and m["bb"]["b"] == 960 and m["sw"] == 1600, (m["bar"], m["wb"]["t"], m["bb"]))
            check("A03 v0.13: run meta (project › run · PASS badge) sits INSIDE #menubar at the right, after the 4 menus, vertically inside the 26px bar",
                  m["right"] and m["right"]["l"] > max(x["r"] for x in m["tops"]) and m["right"]["r"] <= 1599 and m["right"]["t"] == 0 and m["right"]["b"] <= 26
                  and m["runMeta"]["l"] >= m["right"]["l"] and m["runMeta"]["w"] > 60 and m["proj"] == "counter" and m["badge"] == "PASS"
                  and m["tops"] == [{"id": "mb-file", "r": m["tops"][0]["r"]}, {"id": "mb-sim", "r": m["tops"][1]["r"]}, {"id": "mb-settings", "r": m["tops"][2]["r"]}, {"id": "mb-view", "r": m["tops"][3]["r"]}, {"id": "mb-help", "r": m["tops"][4]["r"]}],
                  {"right": m["right"], "tops": m["tops"], "runMeta": m["runMeta"], "proj": m["proj"], "badge": m["badge"]})
            # v0.35.0: the top-right timescale chip was removed — #btn-side + #btn-help
            # are the only actions left in the right cluster (wave toolbar 时间单位 select).
            check("A04 v0.35: #btn-side + #btn-help are merged into the same right cluster, inside the menubar height and viewport; the timescale chip is gone",
                  m["chip"] is None and m["ts"] is None
                  and m["side"] and m["side"]["l"] >= m["runMeta"]["r"] and m["side"]["b"] <= 26
                  and m["help"] and m["help"]["l"] >= m["side"]["r"] and m["help"]["r"] <= 1599 and m["help"]["b"] <= 26,
                  {"chip": m["chip"], "side": m["side"], "help": m["help"]})
            # menus still work, and clicking the right cluster closes an open dropdown
            page.locator("#mb-view").click()
            page.wait_for_timeout(260)
            dd = page.evaluate("""() => { const d = document.querySelector('.menubar-dropdown'); if (!d) return null; const r = d.getBoundingClientRect(); const mr = document.querySelector('.menubar-right').getBoundingClientRect(); return { n: document.querySelectorAll('.menubar-dropdown').length, l: Math.round(r.left), t: Math.round(r.top), w: Math.round(r.width), mrL: Math.round(mr.left) }; }""")
            check("A05 menu dropdown still opens under 视图 at the left of the bar, and does not overlap the right-hand run cluster",
                  dd is not None and dd["n"] == 1 and dd["l"] < 180 and dd["t"] >= 24 and dd["l"] + dd["w"] < dd["mrL"], dd)
            page.locator("#run-project").click()
            page.wait_for_timeout(250)
            check("A06 clicking the run meta (inside #menubar but outside the menus) closes the open dropdown",
                  page.locator(".menubar-dropdown").count() == 0)
            # keyboard: menubar still keyboard accessible
            page.locator("#mb-file").focus()
            page.keyboard.press("ArrowRight")
            page.wait_for_timeout(120)
            kbf = page.evaluate("() => document.activeElement && document.activeElement.id")
            check("A07 keyboard ←/→ still moves between the 5 top-level menus", kbf == "mb-sim", kbf)
            # #btn-side still opens the terminal
            page.locator("#btn-side").click()
            page.wait_for_timeout(1800)
            side_open = page.evaluate("() => ({ open: !document.getElementById('side-panel').hidden, termAlive: window.__wavebridgeShell.state.term.alive === true || !!window.__wavebridgeShell.state.term.ptyAlive })")
            check("A08 #btn-side (now in the menubar) still opens the sidebar and auto-starts the terminal", side_open["open"] and side_open["termAlive"], side_open)
            page.evaluate("() => { try { window.__wavebridgeShell.term.stop(); } catch (e) {} }")
            page.wait_for_timeout(600)
            page.locator("#side-close").click()
            page.wait_for_timeout(600)
            # narrow window: 1100 wide still fits (run-id shrinks, ts chip hidden)
            page.set_viewport_size({"width": 1100, "height": 800})
            page.wait_for_timeout(400)
            nw = page.evaluate("""() => { const q = s => document.querySelector(s); const mr = q('.menubar-right').getBoundingClientRect(); const hp = q('#btn-help').getBoundingClientRect(); const bar = q('#menubar'); const tc = q('#timescale-chip'); return { sw: document.documentElement.scrollWidth, vw: innerWidth, barSW: bar.scrollWidth, barCW: bar.clientWidth, rightR: Math.round(mr.right), helpR: Math.round(hp.right), chip: tc ? getComputedStyle(tc).display : 'removed', runId: getComputedStyle(q('#run-id')).display }; }""")
            # v0.35.0: the timescale chip is removed entirely (was hidden by the media query before)
            check("A09 narrow window 1100px: no horizontal overflow, right cluster still inside the viewport (#btn-help visible), timescale chip removed",
                  nw["sw"] <= 1100 and nw["barSW"] <= nw["barCW"] + 1 and nw["helpR"] <= 1100 and nw["rightR"] <= 1100 and nw["chip"] == "removed", nw)
            page.set_viewport_size({"width": 1600, "height": 960})
            page.wait_for_timeout(300)
            snap(page, "91-v13-menubar-merged.png")
            ctx.close()

            # =================================================================
            # B. first-paint / single-flight window load (8791 forced window)
            # =================================================================
            print("\n--- B. first paint without clicks / single-flight window load (8791) ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(win_base, wait_until="domcontentloaded")
            wait_ready(page)
            b0 = page.evaluate(STUCK_JS)
            check("B01 8791 is the forced-window viewer (windowed=true, storage=disk, 0 rows at start)",
                  b0["windowed"] is True and b0["storage"] == "disk" and len(b0["rows"]) == 0 and b0["raf"] in (0, None), {k: b0[k] for k in ("windowed", "storage", "raf")})
            # THE regression: two signals added back-to-back with no delay / no pointer events
            page.evaluate("() => { window.__wavebridge.addSignalByPath('tb.clk'); window.__wavebridge.addSignalByPath('tb.check.expected'); }")
            page.wait_for_timeout(2800)
            b1 = page.evaluate(STUCK_JS)
            px1 = page.evaluate(NONBG_JS)
            check("B02 REGRESSION (v0.12 stuck '正在加载波形…'): two signals added back-to-back with zero gap — BOTH rows get their window series, none left loading/winLoading, request no longer in flight",
                  len(b1["rows"]) == 2 and all(r["n"] and r["n"] > 0 and not r["loading"] and not r["wl"] and r["err"] is None and r["hasWin"] for r in b1["rows"])
                  and b1["busy"] is False and b1["again"] is False,
                  [(r["p"], r["n"], r["loading"], r["wl"], r["err"]) for r in b1["rows"]] + [("busy", b1["busy"]), ("again", b1["again"])])
            check("B03 the canvas has drawn waveform pixels WITHOUT any click/pointer/keyboard interaction (first paint after add)",
                  px1["nonbg"] > 300 and px1["rows"] == 2, px1)
            snap(page, "93-v13-first-paint.png")
            # zoom with wheel-less API (still no pointer events): both rows reload and stay painted
            page.evaluate("() => window.__wavebridge.app.wave.zoomAt(85500, 0.4)")
            page.wait_for_timeout(1600)
            b2 = page.evaluate(STUCK_JS)
            px2 = page.evaluate(NONBG_JS)
            check("B04 after a programmatic zoom the window reloads for both rows and pixels remain (no click needed)",
                  all(r["n"] and not r["loading"] and not r["wl"] and r["err"] is None for r in b2["rows"]) and px2["nonbg"] > 200, (px2, [(r["p"], r["n"]) for r in b2["rows"]]))
            page.evaluate("() => window.__wavebridge.app.wave.fit()")
            page.wait_for_timeout(1200)
            # add three more back-to-back
            page.evaluate("() => { for (const p of ['tb.dut.q', 'tb.en', 'tb.rst_n']) window.__wavebridge.addSignalByPath(p); }")
            page.wait_for_timeout(3200)
            b3 = page.evaluate(STUCK_JS)
            check("B05 adding three more signals in one synchronous loop: all 5 rows end up loaded (none stuck in winLoading)",
                  len(b3["rows"]) == 5 and all(r["n"] and not r["loading"] and not r["wl"] and r["err"] is None for r in b3["rows"]) and b3["busy"] is False,
                  [(r["p"], r["n"], r["loading"], r["wl"]) for r in b3["rows"]])
            # watchdog: force a row into a 'lost response' state (no request in flight) → recovers by itself
            page.evaluate("""() => { const w = window.__wavebridge.app.wave; const r = w.rows[0]; r.series = null; r.win = null; r.winLoading = true; r.loading = true; r._winSince = Date.now() - 5000; r._winForce = false; }""")
            ws = page.evaluate("() => { const w = window.__wavebridge.app.wave; return { busy: !!w._winBusy, wl: !!w.rows[0].winLoading, n: w.rows[0].series ? w.rows[0].series.length : null }; }")
            wait_until(page, "() => { const r = window.__wavebridge.app.wave.rows[0]; return !!r.series && !r.winLoading; }", timeout=7000)
            b4 = page.evaluate(STUCK_JS)
            page.wait_for_timeout(1200)
            px4 = page.evaluate(NONBG_JS)
            check("B06 watchdog self-heal: a row left waiting with no request in flight is retried within ~2.5s and reloads without any pointer interaction",
                  ws["wl"] is True and b4["rows"][0]["n"] and b4["rows"][0]["n"] > 0 and not b4["rows"][0]["wl"] and px4["nonbg"] > 200,
                  {"injected": ws, "after": b4["rows"][0], "px": px4})
            ctx.close()

            # =================================================================
            # C. single-bit row thickness
            # =================================================================
            print("\n--- C. single-bit row height + thickness ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.evaluate("() => { const w = window.__wavebridge.app.wave; w.clearRows(); w.scrollEl.scrollTop = 0; }")
            page.wait_for_timeout(300)
            page.evaluate("() => { window.__wavebridge.addSignalByPath('tb.clk'); window.__wavebridge.addSignalByPath('tb.dut.q'); }")
            wait_until(page, """() => { const w = window.__wavebridge.app.wave; return w.rows.length === 2 && w.rows.every(r => r.series && !r.loading); }""", timeout=6000)
            page.wait_for_timeout(600)
            c = page.evaluate("""async () => { const m = await import('/src/wave.js'); const w = window.__wavebridge.app.wave; const cr = w.canvas.getBoundingClientRect();
                const out = {}; for (const r of w.rows) { const el = document.querySelector(`#wave-labels .wave-row[data-id="${CSS.escape(r.id)}"]`); const b = el.getBoundingClientRect(); out[r.sig.path] = { h: Math.round(b.height), rh: w.rowHeight(r), rhSig: m.rowHeight(r.sig), isBit: !!r.isBit, top: Math.round(b.top - cr.top) }; }
                return { out, clk: w.rows[0].sig.path, q: w.rows[1].sig.path, scrollTop: w.scrollEl.scrollTop }; }""")
            clk = c["out"].get("tb.clk")
            q = c["out"].get("tb.dut.q")
            check("C01 1-bit tb.clk row is 36px tall in the DOM and rowHeight(row)/rowHeight(sig) both return 36 (v0.12: 26px)",
                  clk and clk["h"] == 36 and clk["rh"] == 36 and clk["rhSig"] == 36, c["out"])
            check("C02 the 8-bit tb.dut.q row next to it is still 36px (both kinds share one height now), 1-bit row sits at y=0 and q at y=36",
                  q and q["h"] == 36 and q["top"] == 36 and clk["top"] == 0, {"clk": clk, "q": q})
            clk_band = page.evaluate(BAND_JS, {"yTop": 0, "h": 36})
            q_band = page.evaluate(BAND_JS, {"yTop": 36, "h": 36})
            info["clk_band"] = clk_band
            info["q_band"] = q_band
            # 1-bit: high level at yTop+7, low at yTop+29 → the two level centres are ~22px apart
            check("C03 1-bit waveform levels: high and low lines are ~22px apart (y = 7 and y = 29 in the 36px row) — same vertical extent as the 22px bus box",
                  20.0 <= clk_band["sep"] <= 23.5 and 6 <= clk_band["meanMin"] <= 9 and 27 <= clk_band["meanMax"] <= 30.5, clk_band)
            check("C04 multi-bit bus box body spans the same ~22px band (rows 6..29 = 24px incl. 2px border lines; the centres of its top/bottom edges are ~22px apart) as the 1-bit high/low lines",
                  20 <= q_band["bodyExtent"] <= 26 and 5 <= q_band["bodyTop"] <= 9 and 26 <= q_band["bodyBottom"] <= 31
                  and abs(clk_band["sep"] - (q_band["bodyExtent"] - 2)) <= 2.5,
                  {"clk_sep": clk_band["sep"], "q_body": [q_band["bodyTop"], q_band["bodyBottom"], q_band["bodyExtent"]]})
            check("C05 1-bit strokes are thicker: median non-background thickness per column ≥ 3px (v0.12 lineWidth 1.9 → 2px)",
                  clk_band["medThick"] >= 3 and q_band["medThick"] >= 20, {"clk_median_px": clk_band["medThick"], "q_median_px": q_band["medThick"]})
            snap(page, "92-v13-single-bit-thick.png")
            ctx.close()

            # =================================================================
            # D. interactive terminal (ConPTY + xterm.js)
            # =================================================================
            print("\n--- D. interactive terminal: ConPTY + xterm.js, opencode in the sidebar ---", flush=True)
            ctx, page = new_page(browser)
            page.goto(base, wait_until="domcontentloaded")
            wait_ready(page)
            page.locator("#btn-side").click()
            wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; return !!(t.id && t.alive); }", timeout=6000)
            d0 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return { mode: t.mode, id: t.id, alive: t.alive, toggle: (document.getElementById('term-pty-toggle') || {}).textContent, ptyHost: document.getElementById('term-pty').hidden }; }")
            check("D01 opening the sidebar still auto-starts the ordinary line-mode PowerShell; header now has the 交互终端 toggle and #term-pty is hidden",
                  d0["mode"] == "line" and d0["id"] and d0["alive"] is True and d0["toggle"] == "交互终端" and d0["ptyHost"] is True, d0)
            page.locator("#term-pty-toggle").click()
            ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; return t.mode === 'pty' && !!t.ptyId && t.ptyAlive === true && !!t.xterm; }", timeout=8000)
            page.wait_for_timeout(1600)
            d1 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; const host = document.getElementById('term-pty'); return { mode: t.mode, ptyId: t.ptyId, alive: t.ptyAlive, cols: t.xterm && t.xterm.cols, rows: t.xterm && t.xterm.rows, hostHidden: host.hidden, hostW: Math.round(host.getBoundingClientRect().width), hostH: Math.round(host.getBoundingClientRect().height), outHidden: document.getElementById('term-out').hidden, inputHidden: document.getElementById('term-input-row').hidden, toggle: document.getElementById('term-pty-toggle').textContent, sideW: Math.round(document.getElementById('side-panel').getBoundingClientRect().width) }; }")
            check("D02 clicking 交互终端 switches to ConPTY mode: mode=pty, ptyId set + alive, xterm mounted and visible (#term-pty shown, #term-out/#term-input-row hidden), toggle now says 普通终端",
                  ok and d1["mode"] == "pty" and d1["ptyId"] and d1["hostHidden"] is False and d1["hostW"] > 300 and d1["hostH"] > 400 and d1["outHidden"] is True and d1["inputHidden"] is True and d1["toggle"] == "普通终端", d1)
            check("D03 the interactive terminal is a real TTY with room: sidebar widened (~660-700px) and xterm sized to ≥ 70 cols × ≥ 18 rows (pseudoconsole has the same size)",
                  d1["cols"] >= 70 and d1["rows"] >= 18 and 650 <= d1["sideW"] <= 720, {"cols": d1["cols"], "rows": d1["rows"], "sideW": d1["sideW"]})
            # ---- v0.14.8: PTY fills the sidebar + starts with xterm's own grid ----
            fill0 = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term;
                const r = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect(); return { w: Math.round(b.width), h: Math.round(b.height) }; };
                return { pty: r('#term-pty'), body: r('.side-body'), xterm: r('#term-pty .xterm'), cols: t.xterm.cols, rows: t.xterm.rows, ptyCols: t.ptyCols, ptyRows: t.ptyRows,
                         inputHidden: document.getElementById('term-input-row').hidden, inputH: r('#term-input-row') }; }""")
            check("D03b v0.14.8: #term-pty FILLS the sidebar (its height == .side-body height, 49 rows at 960px viewport — before it was 24 rows / 432px because .term-pty had no flex and xterm sized the box itself), the line-mode input row is really hidden, and the PTY's cols/rows equal xterm's (started with the real grid, no 100x28 mismatch → opencode no longer 错行)",
                  fill0["pty"]["h"] == fill0["body"]["h"] and fill0["pty"]["h"] >= 800 and fill0["rows"] >= 40 and fill0["cols"] == fill0["ptyCols"] and fill0["rows"] == fill0["ptyRows"]
                  and fill0["xterm"]["h"] >= fill0["pty"]["h"] - 12 and fill0["inputHidden"] is True, fill0)

            rz = page.evaluate("""() => { const r = document.getElementById('side-resizer'); if (!r) return null; const b = r.getBoundingClientRect(); return { on: r.classList.contains('is-on'), x: Math.round(b.x + b.width / 2), y: Math.round(b.y + 200), w: Math.round(b.width) }; }""")
            # drag the resizer 80px to the LEFT → sidebar 80px wider, xterm refits (cols shrink), PTY resized too
            before_rz = page.evaluate("() => ({ w: window.__wavebridgeShell.state.sideW, cols: window.__wavebridgeShell.state.term.xterm.cols })")
            page.mouse.move(rz["x"], rz["y"]); page.mouse.down(); page.mouse.move(rz["x"] - 80, rz["y"], steps=8); page.mouse.up()
            page.wait_for_timeout(700)
            after_rz = page.evaluate("""() => { const t = window.__wavebridgeShell.state.term; return { w: window.__wavebridgeShell.state.sideW, cols: t.xterm.cols, ptyCols: t.ptyCols,
                side: Math.round(document.getElementById('side-panel').getBoundingClientRect().width), ptyH: Math.round(document.getElementById('term-pty').getBoundingClientRect().height),
                bodyH: Math.round(document.querySelector('.side-body').getBoundingClientRect().height), ls: (JSON.parse(localStorage.getItem('wavebridge.shell.v1') || '{}').sideW) }; }""")
            check("D03c v0.14.8: the sidebar has a drag handle (#side-resizer) on its left edge: dragging it 80px left widens the sidebar by 80 (state.sideW + DOM + localStorage), the sidebar still spans the same width, and xterm refits (cols change → PTY resized to the same cols) while the PTY still fills the body",
                  rz and rz["on"] and after_rz["w"] == before_rz["w"] + 80 and after_rz["side"] == after_rz["w"] and after_rz["ls"] == after_rz["w"]
                  and after_rz["cols"] != before_rz["cols"] and after_rz["cols"] == after_rz["ptyCols"] and after_rz["ptyH"] == after_rz["bodyH"], {"rz": rz, "before": before_rz, "after": after_rz})
            # drag back to the original width so the rest of the suite sees the same layout
            rz2 = page.evaluate("""() => { const r = document.getElementById('side-resizer'); const b = r.getBoundingClientRect(); return { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + 200) }; }""")
            page.mouse.move(rz2["x"], rz2["y"]); page.mouse.down(); page.mouse.move(rz2["x"] + 80, rz2["y"], steps=8); page.mouse.up()
            page.wait_for_timeout(400)
            buf0 = page.evaluate(BUF_JS)
            prompt_ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; const b = t.xterm.buffer.active; let s = ''; for (let i = 0; i < b.length; i++) { const l = b.getLine(i); if (l) s += l.translateToString(true); } return s.includes('PS ') && s.includes('counter'); }", timeout=8000)
            buf0 = page.evaluate(BUF_JS)
            check("D04 PowerShell's own prompt (PS …\\examples\\counter>) is rendered by xterm.js (ANSI cursor/colour escapes are interpreted, not shown raw)",
                  prompt_ok and "PS " in buf0 and "counter" in buf0 and "\x1b[" not in buf0, buf0[:200])
            # type a normal command through xterm's keyboard
            page.locator("#term-pty").click(position={"x": 200, "y": 160})
            page.wait_for_timeout(250)
            page.keyboard.type("Write-Output pty-e2e-123", delay=25)
            page.keyboard.press("Enter")
            ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; const b = t.xterm.buffer.active; let s = ''; for (let i = 0; i < b.length; i++) { const l = b.getLine(i); if (l) s += l.translateToString(true); } return s.includes('pty-e2e-123') && (s.match(/pty-e2e-123/g) || []).length >= 2; }", timeout=8000)
            buf1 = page.evaluate(BUF_JS)
            check("D05 keystrokes typed into xterm run in PowerShell: 'Write-Output pty-e2e-123' is echoed and its output appears in the terminal buffer",
                  ok and buf1.count("pty-e2e-123") >= 2 and "PS " in buf1[-400:], buf1[-300:])
            # non-interactive agent CLI command
            page.keyboard.type("opencode --version", delay=25)
            page.keyboard.press("Enter")
            # wait until the version output appeared AND PowerShell printed a fresh prompt after it
            ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; const b = t.xterm.buffer.active; const l = b.length; let lines = []; for (let i = 0; i < l; i++) { const x = b.getLine(i); lines.push(x ? x.translateToString(true) : ''); } const vi = lines.findIndex(s => s.trim() === '1.17.18'); if (vi < 0) return false; return lines.slice(vi + 1).some(s => /PS [^\\n]*>/.test(s)); }", timeout=15000)
            page.wait_for_timeout(600)
            buf2 = page.evaluate(BUF_JS)
            check("D06 'opencode --version' typed into the interactive terminal prints 1.17.18 (the npm shim resolves inside the ConPTY PowerShell) and returns to the PS prompt",
                  ok and "1.17.18" in buf2, buf2[-260:])
            # the full-screen TUI
            page.keyboard.type("opencode", delay=30)
            page.keyboard.press("Enter")
            ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; const b = t.xterm.buffer.active; let s = ''; for (let i = 0; i < b.length; i++) { const l = b.getLine(i); if (l) s += l.translateToString(true); } return b.type === 'alternate' && /Ask anything|Big Pickle|ctrl\\+p commands|tab agents/i.test(s); }", timeout=60000)
            page.wait_for_timeout(2500)
            buf3 = page.evaluate(BUF_JS)
            tui_markers = [k for k in ("Ask anything", "Big Pickle", "OpenCode", "ctrl+p commands", "tab agents", "Build") if k.lower() in buf3.lower()]
            check("D07 REGRESSION (PowerShell cannot start opencode): the full-screen opencode TUI now renders inside the sidebar (alternate-screen box-drawing UI, 'Ask anything…' input, model/build bars, footer)",
                  ok and len(tui_markers) >= 2 and ("Ask anything" in buf3 or "Big Pickle" in buf3), {"markers": tui_markers, "tail": buf3[-260:]})
            snap(page, "94-v13-pty-opencode.png")
            # leave the TUI (Esc, Ctrl+C) and get the prompt back
            page.keyboard.press("Escape")
            page.wait_for_timeout(700)
            page.keyboard.press("Control+c")
            page.wait_for_timeout(900)
            # clean path: the TUI exits and the same pty is back at the PS prompt & runs a command.
            # known Windows quirk: opencode can tear the pseudoconsole down when it exits via Ctrl+C
            # (pipe breaks, exit 259); then the UI must show 会话已结束 + 重新启动 which gives a fresh working pty.
            CMD_OK = "() => { const t = window.__wavebridgeShell.state.term; const b = t.xterm.buffer.active; if (b.type !== 'normal') return false; const l = b.length; let s = ''; for (let i = 0; i < l; i++) { const x = b.getLine(i); if (x) s += x.translateToString(true) + '\\n'; } return s.includes('after-tui-ok') && /PS [^\\n]*>/.test(s.slice(s.lastIndexOf('after-tui-ok'))) && t.ptyAlive === true; }"
            back = False
            for attempt in range(2):
                page.keyboard.type("Write-Output after-tui-ok", delay=20)
                page.keyboard.press("Enter")
                back = wait_until(page, CMD_OK, timeout=4000)
                if back:
                    break
                page.keyboard.press("Control+c")
                page.wait_for_timeout(600)
            recovered = False
            if not back:
                ended = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; return t.mode === 'pty' && t.ptyAlive === false && !document.getElementById('term-pty-bar').hidden && !document.getElementById('term-pty-retry').hidden; }", timeout=10000)
                if ended:
                    page.locator("#term-pty-retry").click()
                    pty_restarted = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; return t.mode === 'pty' && t.ptyAlive === true && !!t.ptyId; }", timeout=10000)
                    page.wait_for_timeout(1500)
                    page.locator("#term-pty").click(position={"x": 200, "y": 160})
                    page.wait_for_timeout(250)
                    page.keyboard.type("Write-Output after-tui-ok", delay=20)
                    page.keyboard.press("Enter")
                    recovered = pty_restarted and wait_until(page, CMD_OK, timeout=9000)
            page.wait_for_timeout(400)
            buf4 = page.evaluate(BUF_JS)
            d8 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return { mode: t.mode, ptyAlive: t.ptyAlive, ptyId: t.ptyId }; }")
            check("D08 Esc then Ctrl+C leaves the TUI: either the same session is back at the PS prompt and runs 'Write-Output after-tui-ok', or (opencode tearing down the ConPTY on exit) the 会话已结束 bar + 重新启动 gives a fresh working pty that runs the command",
                  (back or recovered) and d8["mode"] == "pty" and d8["ptyAlive"] is True and (buf4.count("after-tui-ok") >= 2 or buf4.count("after-tui-ok") >= 1 and back),
                  {"back": back, "recovered": recovered, "state": d8, "tail": buf4[-200:]})
            # toggle back to the plain line-mode terminal
            page.locator("#term-pty-toggle").click()
            page.wait_for_timeout(900)
            d2 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return { mode: t.mode, ptyId: t.ptyId, id: t.id, alive: t.alive, outHidden: document.getElementById('term-out').hidden, inputHidden: document.getElementById('term-input-row').hidden, hostHidden: document.getElementById('term-pty').hidden, toggle: document.getElementById('term-pty-toggle').textContent, sideW: Math.round(document.getElementById('side-panel').getBoundingClientRect().width) }; }")
            check("D09 普通终端 switches back to line mode: pty closed, #term-out/#term-input-row shown again, the original line session survives, sidebar width restored",
                  d2["mode"] == "line" and d2["ptyId"] is None and d2["id"] and d2["alive"] is True and d2["outHidden"] is False and d2["inputHidden"] is False and d2["hostHidden"] is True and d2["toggle"] == "交互终端" and d2["sideW"] <= 470, d2)
            # type an interactive command in the line-mode input → auto hand-off to the PTY terminal
            page.locator("#term-input").fill("opencode --version")
            page.locator("#term-input").press("Enter")
            ok = wait_until(page, "() => { const t = window.__wavebridgeShell.state.term; if (t.mode !== 'pty' || !t.xterm) return false; if (!t.ptyAlive) return false; const b = t.xterm.buffer.active; let s = ''; for (let i = 0; i < b.length; i++) { const l = b.getLine(i); if (l) s += l.translateToString(true); } return s.includes('1.17.18'); }", timeout=16000)
            buf5 = page.evaluate(BUF_JS)
            d3 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return { mode: t.mode, ptyId: t.ptyId, alive: t.ptyAlive, cols: t.xterm && t.xterm.cols }; }")
            check("D10 typing 'opencode --version' in the plain line-mode input auto-hands off to the interactive terminal, runs it there, and prints 1.17.18",
                  ok and d3["mode"] == "pty" and d3["alive"] is True and "1.17.18" in buf5 and d3["cols"] >= 70, {"d3": d3, "tail": buf5[-200:]})
            page.evaluate("() => window.__wavebridgeShell.term.stop()")
            page.wait_for_timeout(900)
            d4 = page.evaluate("() => { const t = window.__wavebridgeShell.state.term; return { ptyId: t.ptyId, ptyAlive: t.ptyAlive, id: t.id, alive: t.alive }; }")
            check("D11 停止 ends both the pty session and the line session (ptyId/id cleared, alive=false)",
                  d4["ptyId"] is None and d4["ptyAlive"] is False and d4["id"] is None and d4["alive"] is False, d4)
            ctx.close()

            # =================================================================
            # E. /api/term/* pty contract (no browser)
            # =================================================================
            print("\n--- E. /api/term/* PTY contract ---", flush=True)
            root = base.rstrip("/")
            try:
                r1 = post_json(root + "/api/term/start", {"mode": "pty"})
            except Exception as exc:
                r1 = {"ok": False, "error": repr(exc)}
            check("E01 POST /api/term/start {mode:'pty'} → ok, mode='pty', id, cwd, shell",
                  r1.get("ok") is True and r1.get("mode") == "pty" and r1.get("id") and r1.get("cwd"), {k: r1.get(k) for k in ("ok", "mode", "id", "cwd", "error")})
            tid = r1.get("id")
            acc = ""
            t0 = time.time()
            while time.time() - t0 < 8 and "PS " not in acc:
                try:
                    o = get_json(root + "/api/term/output?id=" + tid + "&since=0")
                    acc += o.get("text", "")
                    since = o.get("next", 1)
                except Exception:
                    pass
                time.sleep(0.3)
            check("E02 the pty session starts a real PowerShell and returns its prompt through /api/term/output (text + base64 chunks, alive=true, mode=pty)",
                  "PS " in acc and o.get("alive") is True and o.get("mode") == "pty" and len(o.get("b64") or "") > 0, {"text": acc[:120], "b64len": len(o.get("b64") or "")})
            post_json(root + "/api/term/input", {"id": tid, "data": "Write-Output api-pty-ok\r", "raw": True})
            acc2 = ""
            t0 = time.time()
            while time.time() - t0 < 8 and "api-pty-ok" not in acc2:
                o2 = get_json(root + "/api/term/output?id=" + tid + "&since=" + str(o.get("next", 1)))
                acc2 += o2.get("text", "")
                since2 = o2.get("next", 1)
                time.sleep(0.25)
            check("E03 raw input (raw=true, '\\r' Enter) is written to the pty as-is and the command output streams back",
                  "api-pty-ok" in acc2, acc2[-160:])
            rs = post_json(root + "/api/term/resize", {"id": tid, "cols": 80, "rows": 20})
            check("E04 POST /api/term/resize resizes the pseudoconsole (ok=true, cols=80, rows=20)",
                  rs.get("ok") is True and rs.get("cols") == 80 and rs.get("rows") == 20, rs)
            # line-mode default still works (backward compat)
            r2 = post_json(root + "/api/term/start", {})
            check("E05 POST /api/term/start without mode stays line-mode (backward compatible: mode='line', shell=powershell)",
                  r2.get("ok") is True and r2.get("mode") == "line" and (r2.get("shell") or "").lower().startswith("powershell"), {k: r2.get(k) for k in ("ok", "mode", "shell", "id")})
            if r2.get("id"):
                post_json(root + "/api/term/input", {"id": r2["id"], "data": "Write-Output line-still-ok"})
                time.sleep(1.2)
                ol = get_json(root + "/api/term/output?id=" + r2["id"] + "&since=0")
                check("E06 line-mode session still executes commands (line-still-ok in output)",
                      "line-still-ok" in (ol.get("text") or ""), (ol.get("text") or "")[-120:])
                post_json(root + "/api/term/stop", {"id": r2["id"]})
            stop_r = post_json(root + "/api/term/stop", {"id": tid})
            time.sleep(0.8)
            try:
                o3 = get_json(root + "/api/term/output?id=" + tid + "&since=" + str(since2))
                oe = {"alive": o3.get("alive"), "exit": o3.get("exit_code")}
            except Exception as exc:
                o3 = {}
                oe = {"error": repr(exc)}
            check("E07 POST /api/term/stop ends the pty session: stop returns alive=false and the session is dropped from the manager (a later /api/term/output reports 未知终端会话)",
                  stop_r.get("ok") is True and stop_r.get("alive") is False
                  and ((o3.get("ok") is False and "未知终端" in (o3.get("error") or "")) or oe.get("alive") is False or oe.get("exit") is not None),
                  {"stop": stop_r, "out": o3, "oe": oe})

        finally:
            browser.close()

    passed = sum(1 for r in results if r["ok"])
    total = len(results)
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": elapsed,
        "url": base,
        "win_url": win_base,
        "viewport": {"width": 1600, "height": 960},
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "checks": results,
        "info": info,
        "console_errors": console_errors,
        "known_pending_console": known_console,
        "page_errors": page_errors,
        "screenshots": shot_files,
        "shot_info": shot_info,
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
