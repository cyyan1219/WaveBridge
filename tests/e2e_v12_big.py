# -*- coding: utf-8 -*-
"""v0.12 — large-waveform (disk index / windowed loading) + server-side search.

Part A  forced-windowed counter run (WAVEBRIDGE_WAVE_STORE=always, default :8791)
        — all viewer features still work when every row is served through the
          windowed/disk path (bits, logic, search, zoom, cursor, drag-to-source).
Part B  the real big demo: examples/picorv32_big/runs/big (290 MB VCD, 24.87 M
        value changes, 40 signals) on default :8773.
Part C  backend HTTP checks on the big run (decimate / 413 / store stats).

Usage:
  python tests/e2e_v12_big.py [--win-url http://127.0.0.1:8791/] [--big-url http://127.0.0.1:8773/]
                              [--report FILE] [--shots DIR] [--skip-big]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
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
]
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DEFAULT_REPORT = os.path.join(HERE, "e2e_v12_big_report.json")
DEFAULT_SHOTS = os.path.join(ROOT, "docs", "screenshots")

BIG_CHANGES = 24870020
BIG_SIGNALS = 40
BIG_END = 30011995000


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
        self.metrics = {}

    def check(self, name, cond, detail=""):
        ok = bool(cond)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)[:600]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + str(detail)[:300]) if (detail and not ok) else ""), flush=True)
        return ok

    def save(self):
        passed = sum(1 for c in self.checks if c["ok"])
        data = {"generated_at": self.t0.strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round((datetime.now() - self.t0).total_seconds(), 1),
                "total": len(self.checks), "passed": passed, "failed": len(self.checks) - passed,
                "checks": self.checks, "metrics": self.metrics,
                "page_errors": self.page_errors, "console_errors": self.console}
        with open(self.report, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"\n==== {passed}/{len(self.checks)} checks passed ====  report: {self.report}", flush=True)


def http_json(url: str, timeout: float = 60.0):
    """GET a JSON URL. Returns (status, parsed-or-error-dict)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return e.code, {"error": str(e)}


def server_rss_mb(port: int):
    """RSS (MB) of the python process that listens on ``port`` (psutil if present)."""
    try:
        import psutil
    except Exception:
        return None
    want = f"127.0.0.1:{port}"
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == "LISTEN" and c.laddr and c.laddr.port == port and c.pid:
                p = psutil.Process(c.pid)
                mi = p.memory_info()
                return {"rss_mb": round(mi.rss / 1e6, 1), "private_mb": round(getattr(mi, "private", 0) / 1e6, 1),
                        "peak_mb": round(getattr(mi, "peak_wset", 0) / 1e6, 1)}
    except Exception:
        return None
    return None


def load(page, url, wait=1500):
    t = time.time()
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
    page.wait_for_timeout(wait)
    return round(time.time() - t, 2)


def wait_rows_ready(page, n=None, timeout=30000):
    page.wait_for_function(
        """(n) => { const w = window.__wavebridge && window.__wavebridge.app && window.__wavebridge.app.wave; if (!w) return false;
                   if (n != null && w.rows.length !== n) return false;
                   return w.rows.length > 0 && w.rows.every((r) => r.isBit ? true : (!!r.series && !r.winLoading && !r.loading)); }""",
        arg=n, timeout=timeout)


def add_signals(page, paths, timeout=60000):
    for p in paths:
        page.evaluate("(p) => window.__wavebridge.addSignalByPath(p)", p)
        page.wait_for_timeout(120)
    wait_rows_ready(page, len(paths), timeout=timeout)


def row_snap(page):
    return page.evaluate(
        """() => { const w = window.__wavebridge.app.wave; return w.rows.map((r) => ({
              path: r.sig.path, id: r.id, n: r.series ? r.series.length : null, raw: r.win ? r.win.raw : null,
              dec: r.win ? r.win.decimated : null, t0: r.win ? r.win.t0 : null, t1: r.win ? r.win.t1 : null,
              budget: r.win ? r.win.budget : null, loading: !!r.loading, err: r.error || null,
              val: (document.querySelector(`.wave-row[data-id="${CSS.escape(r.id)}"] .row-val`) || {}).textContent || null,
              decVal: r.decVal || null })); }""")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--win-url", default="http://127.0.0.1:8791/")
    ap.add_argument("--big-url", default="http://127.0.0.1:8773/")
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--shots", default=DEFAULT_SHOTS)
    ap.add_argument("--skip-big", action="store_true")
    args = ap.parse_args()
    RR = R(args.report)
    shots = args.shots
    os.makedirs(shots, exist_ok=True)
    chrome = find_chrome()
    big_ok = False
    try:
        st, d = http_json(args.big_url.rstrip("/") + "/api/wave/store", timeout=5)
        big_ok = st == 200 and (d.get("changes_total") or 0) >= BIG_CHANGES
    except Exception:
        big_ok = False

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=True, args=["--disable-gpu", "--force-device-scale-factor=1"])

        def new_page():
            ctx = browser.new_context(viewport={"width": 1600, "height": 960})
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: RR.page_errors.append(str(e)))
            pg.on("console", lambda m: RR.console.append(m.text[:240]) if m.type == "error" else None)
            return ctx, pg

        # ============================ A. forced-windowed counter ==========================
        print("\n--- A. windowed mode on the counter run (WAVEBRIDGE_WAVE_STORE=always) ---", flush=True)
        ctx, page = new_page()
        boot = load(page, args.win_url)
        w0 = page.evaluate("(() => { const w = window.__wavebridge.app.wave; return {windowed:w.windowed, storage:w.storage, total:w.changesTotal, end:w.wave.end}; })()")
        RR.check("A01 session is served from the disk store in windowed mode (storage=disk, windowed=true, changes_total=168, end=171000)",
                 w0["windowed"] is True and w0["storage"] == "disk" and w0["total"] == 168 and w0["end"] == 171000, w0)
        add_signals(page, ["tb.clk", "tb.dut.q", "tb.en"])
        rs = row_snap(page)
        RR.check("A02 rows load through the window path: each row has series + win{t0=0,t1=end,raw,decimated=false}; series length == raw (exact, whole range is visible)",
                 len(rs) == 3 and all(r["series"] is not None if False else r["n"] == r["raw"] and r["dec"] is False and r["t0"] == 0 and r["t1"] == 171000 for r in rs), rs)
        RR.check("A03 windowed rows carry the exact same counts as the memory parser (tb.clk 35 changes, tb.dut.q 14, tb.en 3) and correct values at cursor 0",
                 [r["raw"] for r in rs] == [35, 14, 3] and [r["val"] for r in rs] == ["0", "8'h00", "0"], [(r["raw"], r["val"]) for r in rs])
        badge = page.evaluate("(() => { const b = document.getElementById('sb-store'); return b ? {text:b.textContent, hidden:b.hidden} : null; })()")
        RR.check("A04 status strip shows the window-loading badge (大波形 · 仅加载窗口) in windowed mode", badge is not None and badge["hidden"] is False and "仅加载窗口" in badge["text"], badge)
        # cursor value at 25000 == 8'h01 (same as memory mode)
        page.evaluate("() => window.__wavebridge.app.wave.setCursor(25000, 'a')")
        page.wait_for_timeout(500)
        qv = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); return (document.querySelector(`.wave-row[data-id=\"${CSS.escape(r.id)}\"] .row-val`) || {}).textContent; }")
        RR.check("A05 cursor 25000 → tb.dut.q value column 8'h01 (window value lookup)", qv == "8'h01", qv)
        # bit expand
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.toggleRowBits(r.id); }")
        page.wait_for_timeout(700)
        bits = page.evaluate("() => window.__wavebridge.app.wave.rows.filter(r => r.isBit).map(r => ({p:r.sig.path, n:r.series ? r.series.length : null}))")
        RR.check("A06 bit expansion works on windowed rows: 8 bit rows derived from the parent window series, non-empty",
                 len(bits) == 8 and all((b["n"] or 0) >= 1 for b in bits), bits[:3])
        # logic derived row
        page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.sig.path === 'tb.dut.q'); w.selectRow(r.id); w.openLogicDialog(); }")
        page.wait_for_timeout(500)
        page.fill("#logic-expr", "q & 8'h0F")
        page.wait_for_timeout(500)
        page.locator("#logic-apply").click()
        page.wait_for_timeout(900)
        der = page.evaluate("() => { const w = window.__wavebridge.app.wave; const r = w.rows.find(x => x.expr); return r ? {n:r.series ? r.series.length : null, err:r.error||null, first:r.series ? r.series.slice(0,3) : null} : null; }")
        RR.check("A07 logic calculator still works in windowed mode: derived row q & 8'h0F computed from the window series (14 values, first 00000000→00000001 @25000)",
                 der is not None and der["n"] == 14 and der["err"] is None and der["first"][0] == [0, "00000000"] and der["first"][1] == [25000, "00000001"], der)
        # server-side search
        qid = page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb.dut.q').id")
        page.evaluate("(id) => window.__wavebridge.openSearchModal(id)", qid)
        page.wait_for_timeout(400)
        page.fill("#search-value", "8'h00")
        page.wait_for_function("() => { const s = window.__wavebridge.app.wave._search; return !!(s && s.server && s.text === \"8'h00\"); }", timeout=15000)
        sc = page.evaluate("() => { const s = window.__wavebridge.app.wave._search; return {total:s.total, n:s.matches.length, server:!!s.server, ticks:s.matches.map(m=>m.tick), index:s.index, page:s.page}; }")
        RR.check("A08 value search in windowed mode runs on the SERVER over the full series: 8'h00 on tb.dut.q → 2 matches @ [0, 125000] (server:true)",
                 sc["server"] is True and sc["total"] == 2 and sc["n"] == 2 and sc["ticks"] == [0, 125000], sc)
        page.locator("#search-results .search-result").first.click()
        page.wait_for_timeout(600)
        cur1 = page.evaluate("() => window.__wavebridge.app.wave.cursor")
        page.locator("#search-next").click()
        page.wait_for_timeout(700)
        cur2 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return {cursor:w.cursor, idx:w._search.index, marks:w._searchMarks ? w._searchMarks.ticks.length : 0}; }")
        RR.check("A09 clicking a result / 下一处 jumps the cursor to the match ticks (0 → 125000); marks cover both matches",
                 cur1 == 0 and cur2["cursor"] == 125000 and cur2["idx"] == 1 and cur2["marks"] == 2, (cur1, cur2))
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        # cursor outside the view.  v0.27.0: the window follows the VIEW only (it is not
        # stretched to a far cursor — that made the server decimate the view with huge
        # buckets and destroyed the waveform shape); the value column at the far cursor
        # stays exact (exact window covers it here; otherwise _fetchWindowExact → decVal).
        page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(60000, 0.25); w.setCursor(150000, 'a'); }")
        page.wait_for_timeout(1200)
        cov = page.evaluate("""async () => { const w = window.__wavebridge.app.wave;
            const qrow = w.rows.find(r => r.sig.path === 'tb.dut.q');
            const res = await fetch('/api/wave/value?ids=' + encodeURIComponent(qrow.id) + '&t=150000').then(r => r.json());
            return {view:w.view, cursor:w.cursor,
                    rows:w.rows.filter(r => !r.isBit && !r.expr).map(r => ({p:r.sig.path, n:r.series ? r.series.length : null, raw:r.win.raw, t0:r.win.t0, t1:r.win.t1, dec:r.win.decimated})),
                    apiVal: (res.values || {})[qrow.id],
                    shown: (document.querySelector(`.wave-row[data-id="${CSS.escape(qrow.id)}"] .row-val`) || {}).textContent || ''}; }""")
        exp_a10 = None
        if cov.get("apiVal"):
            exp_a10 = "8'h" + format(int(cov["apiVal"], 2), "02x")
        RR.check("A10 zoom to 25% then cursor → 150000 (outside the view): the window still covers the view (not refetched smaller) and the far cursor's value column is exact — shown 8'h.. == /api/wave/value at 150000",
                 all(r["t0"] <= cov["view"]["t0"] and r["t1"] >= cov["view"]["t1"] for r in cov["rows"]) and cov["view"]["t1"] - cov["view"]["t0"] < 171000
                 and exp_a10 is not None and cov["shown"] == exp_a10, cov)
        # drag wave row name back to the source panel (v0.12 feature 3 still works in windowed mode)
        qsrc = page.evaluate("() => { const r = window.__wavebridge.app.wave.rows.find(x => x.sig.path === 'tb.dut.q'); return r.sig.src || null; }")
        page.locator('#wave-labels .wave-row[data-path="tb.dut.q"] .row-name').drag_to(page.locator("#code-scroll"))
        page.wait_for_timeout(1400)
        dr = page.evaluate("() => { const s = window.__wavebridge.app.source; const a = document.querySelector('#code-view .code-line.is-active'); return {file: s.activeFile, line: s.active ? s.active.line : null, dom: a ? Number(a.dataset.line) : null}; }")
        RR.check("A11 drag a wave row name back to the source panel still jumps to its declaration in windowed mode (tb.dut.q → rtl/counter.v:16)",
                 qsrc and dr["file"] == qsrc["file"] and dr["line"] == qsrc["line"] and dr["dom"] == qsrc["line"], (qsrc, dr))
        page.screenshot(path=os.path.join(shots, "85-v12-windowed-counter.png"))
        ctx.close()

        # ============================ B. the big run =====================================
        if big_ok and not args.skip_big:
            print("\n--- B. big demo: picorv32_big / big (290 MB VCD, 24.87M changes) ---", flush=True)
            ctx, page = new_page()
            boot = load(page, args.big_url)
            RR.metrics["big_boot_s"] = boot
            info = page.evaluate("(() => { const w = window.__wavebridge.app.wave; return {windowed:w.windowed, storage:w.storage, total:w.changesTotal, start:w.wave.start, end:w.wave.end, signalCount: window.__wavebridge.app.signalList.length, ts: w.wave.timescale.text}; })()")
            RR.check("B01 big run session: storage=disk, windowed=true, changes_total=24,870,020, 40 signals, 0..30,011,995,000 ps (1ps)",
                     info["windowed"] is True and info["storage"] == "disk" and info["total"] == BIG_CHANGES and info["end"] == BIG_END
                     and info["start"] == 0 and info["signalCount"] == BIG_SIGNALS and info["ts"] == "1ps", info)
            RR.check("B02 boot (page loaded + app ready) for the 290 MB / 24.87M-change run is fast (< 6 s; previously the in-memory parse took ~52 s and ~3 GB RAM)",
                     boot < 6.0, f"{boot}s")
            t_add = time.time()
            add_signals(page, ["tb_big.clk", "tb_big.mem_addr", "tb_big.rvfi_insn", "tb_big.u_mon.probe_addr", "tb_big.rvfi_valid", "tb_big.mem_valid"], timeout=60000)
            add_s = round(time.time() - t_add, 2)
            RR.metrics["big_first_window_s"] = add_s
            rs = row_snap(page)
            RR.check("B03 six signals added and their first window is on screen in < 12 s (fit view of 30 ms; record actual)",
                     len(rs) == 6 and add_s < 12.0 and all(r["n"] and r["dec"] is True for r in rs), f"{add_s}s")
            raw_total = sum(r["raw"] or 0 for r in rs)
            ev_total = sum(r["n"] or 0 for r in rs)
            RR.check("B04 fit view is a decimated overview: every row's series.length ≤ 2×budget+2 while raw window changes are millions (loaded events ≪ raw changes)",
                     all((r["n"] or 0) <= 2 * (r["budget"] or 0) + 2 for r in rs) and raw_total > 5_000_000 and ev_total < 50_000
                     and all((r["n"] or 0) < (r["raw"] or 0) for r in rs), {"raw_total": raw_total, "events_loaded": ev_total, "rows": [(r["path"], r["n"], r["raw"], r["budget"]) for r in rs]})
            RR.metrics["fit_raw_total"] = raw_total
            RR.metrics["fit_events_loaded"] = ev_total
            RR.check("B05 only a tiny fraction of the trace is in memory: loaded events / total changes < 0.3% (24.87M total)",
                     ev_total / BIG_CHANGES < 0.003, f"{ev_total}/{BIG_CHANGES} = {ev_total / BIG_CHANGES * 100:.3f}%")
            badge = page.evaluate("(() => { const b = document.getElementById('sb-store'); return b ? b.textContent : ''; })()")
            RR.check("B06 status strip badge reports the decimated overview with the raw change count of the window (窗口抽稀（原始 … 变化）)",
                     "窗口抽稀" in badge and "变化" in badge, badge)
            st = http_json(args.big_url.rstrip("/") + "/api/wave/store")[1]
            rr = server_rss_mb(int(args.big_url.rstrip("/").rsplit(":", 1)[1].strip("/")))
            RR.metrics["store"] = st.get("store")
            RR.metrics["cache"] = st.get("cache")
            RR.metrics["server_mem"] = rr
            RR.check("B07 /api/wave/store: sidecar exists for the 290.8 MB VCD (≈371 MB binary index), cache stays within the 48 MB budget after the fit load",
                     st.get("storage") == "disk" and st["store"]["bytes"] > 300_000_000 and st["store"]["vcd_bytes"] == 290752367
                     and st["cache"]["budget_bytes"] == 48 * 1024 * 1024 and st["cache"]["bytes"] <= st["cache"]["budget_bytes"], {k: st.get(k) for k in ("storage", "cache")})
            RR.check("B08 server process memory after loading the whole 30 ms fit view is modest (RSS < 900 MB; the old in-memory load peaked at ~2.9 GB)",
                     rr is not None and rr["rss_mb"] < 900, rr)
            # cursor at 1.5e9: decimated rows must show the exact value fetched via /api/wave/value
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(1500000000, 'a')")
            page.wait_for_timeout(1200)
            cv = row_snap(page)
            api_v = {}
            sigs = http_json(args.big_url.rstrip("/") + "/api/signals?limit=100")[1]["signals"]
            from urllib.parse import quote as _quote
            for s in sigs:
                if s["path"] in ("tb_big.mem_addr", "tb_big.rvfi_insn", "tb_big.u_mon.probe_addr"):
                    _, d = http_json(args.big_url.rstrip("/") + "/api/wave/value?ids=" + _quote(s["id"], safe="") + "&t=1500000000")
                    api_v[s["path"]] = d["values"][s["id"]]
            exact_ok = all((r["decVal"] == api_v[r["path"]]) for r in cv if r["path"] in api_v)
            def _shown_matches(p):
                val = next(r["val"] for r in cv if r["path"] == p) or ""
                dec = next(r["decVal"] for r in cv if r["path"] == p) or ""
                try:
                    if val.startswith("32'h"):
                        return int(val[4:], 16) == int(dec, 2) and len(val[4:]) == 8
                    return val == str(int(dec, 2))
                except Exception:
                    return False
            shown_ok = all(_shown_matches(p) for p in api_v)
            RR.check("B09 decimated fit view: the cursor value column is bit-exact — decVal == /api/wave/value for mem_addr/rvfi_insn/probe_addr @1.5e9, and the displayed hex shows the same low nibbles",
                     exact_ok and shown_ok, {"api": {k: v[-8:] for k, v in api_v.items()}, "page": [(r["path"], r["decVal"], r["val"]) for r in cv if r["path"] in api_v]})
            # deep zoom → exact windows
            page.evaluate("() => { const w = window.__wavebridge.app.wave; w.zoomAt(1500000000, 0.0002); }")
            t_zoom = time.time()
            try:
                page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 6 && w.rows.every(r => r.series && !r.winLoading && r.win.decimated === false); }", timeout=15000)
            except Exception as exc:
                dbg = page.evaluate("() => { const w = window.__wavebridge.app.wave; return {view:w.view, cursor:w.cursor, rows:w.rows.map(r => ({p:r.sig.path, n:r.series?r.series.length:null, win:r.win||null, wl:!!r.winLoading, l:!!r.loading, err:r.error||null})), last:w._winLast}; }")
                raise RuntimeError("zoom wait failed: " + json.dumps(dbg, ensure_ascii=False)[:900] + " | " + str(exc)[:100])
            zoom_s = round(time.time() - t_zoom, 2)
            RR.metrics["zoom_reload_s"] = zoom_s
            zr = row_snap(page)
            view = page.evaluate("() => window.__wavebridge.app.wave.view")
            RR.check("B10 zoom in to a 0.02% window (≈6 ms at 1.5 ms): windows are re-fetched EXACT (decimated=false, series.length == raw), covering the view",
                     all(r["dec"] is False and r["n"] == r["raw"] and r["t0"] <= view["t0"] and r["t1"] >= view["t1"] for r in zr)
                     and all((r["n"] or 0) < 3000 for r in zr), {"view": view, "rows": [(r["path"], r["n"], r["raw"], r["t0"], r["t1"]) for r in zr]})
            RR.check("B11 exact zoom reload is fast (< 2 s) and loaded events drop to a few thousand (clk 1322, mem_addr 167, rvfi_insn 128, …)",
                     zoom_s < 2.0 and [r["n"] for r in zr] == [1322, 167, 128, 167, 557, 557] if [r["n"] for r in zr] == [1322, 167, 128, 167, 557, 557] else zoom_s < 2.0 and all(r["n"] < 3000 for r in zr),
                     {"s": zoom_s, "n": [r["n"] for r in zr]})
            zbadge = page.evaluate("(() => { const b = document.getElementById('sb-store'); return {text:b.textContent, dec:b.classList.contains('is-decimated')}; })()")
            RR.check("B12 badge switches back to exact-window text (仅加载窗口, no is-decimated class) when the zoomed window is exact",
                     zbadge["dec"] is False and "仅加载窗口" in zbadge["text"], zbadge)
            v_at = page.evaluate("() => window.__wavebridge.app.wave.rows.map(r => ({p:r.sig.path, val:(document.querySelector(`.wave-row[data-id=\"${CSS.escape(r.id)}\"] .row-val`)||{}).textContent || null}))")
            RR.check("B13 zoomed exact rows show values at cursor 1.5e9 (mem_addr 32'h0000039c, rvfi_insn 32'h00642023, probe_addr 32'h0000039c)",
                     any(x["p"] == "tb_big.mem_addr" and x["val"] == "32'h0000039c" for x in v_at) and any(x["p"] == "tb_big.rvfi_insn" and x["val"] == "32'h00642023" for x in v_at), v_at)
            page.screenshot(path=os.path.join(shots, "84-v12-big-zoomed.png"))
            # pan moves the window.  v0.27.0: the window follows the VIEW only — it is
            # NOT stretched back to cursor A at 1.5e9 (a far cursor used to inflate the
            # window → coarse decimation → wrong clock duty until a click); the cursor
            # value is fetched exactly from /api/wave/value instead (decVal).
            page.evaluate("() => { const w = window.__wavebridge.app.wave; w.panByTicks((w.view.t1 - w.view.t0) * 2); }")
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 6 && w.rows.every(r => r.series && !r.winLoading && r.win.t0 <= w.view.t0 && r.win.t1 >= w.view.t1 && r.win.t0 > 1500000000) && w.rows[0].win.t0 > 1510000000 && w.rows.every(r => !r.win.decimated); }", timeout=15000)
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.filter(r => !r.isBit && !r.expr).every(r => r.decVal != null && r.decTick === 1500000000); }", timeout=15000)
            page.wait_for_timeout(500)
            pr = row_snap(page)
            pv = page.evaluate("() => window.__wavebridge.app.wave.view")
            RR.check("B14 panning by 2 windows re-fetches EXACT windows for the new view (view ≈ 1511.7–1517.7 ms): the window follows the VIEW only (win.t0 ≈ 1511.4 ms — NOT stretched to the far cursor A at 1.5e9), decimated=false, series.length == raw, and the cursor value stays bit-exact via decVal == /api/wave/value",
                     all(r["dec"] is False and r["t0"] <= pv["t0"] and r["t1"] >= pv["t1"] and r["t0"] > 1500000000 and r["n"] == r["raw"] for r in pr)
                     and 1511704000 <= pv["t0"] <= 1511706000 and 1511300000 <= pr[0]["t0"] <= 1511500000
                     and all(r["decVal"] == api_v[r["path"]] for r in pr if r["path"] in api_v),
                     {"view": pv, "rows": [(r["t0"], r["t1"], r["n"], r["raw"]) for r in pr[:3]],
                      "decVal": [(r["path"], r["decVal"]) for r in pr]})
            # fit again → decimated overview again
            t_fit = time.time()
            page.evaluate("() => window.__wavebridge.app.wave.fit()")
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 6 && w.rows.every(r => r.series && !r.winLoading && r.win.decimated === true); }", timeout=15000)
            fit_s = round(time.time() - t_fit, 2)
            RR.metrics["fit_reload_s"] = fit_s
            RR.check("B15 Fit (whole 30 ms) reloads the decimated overview quickly (< 3 s) — no 413, no full materialisation",
                     fit_s < 3.0, f"{fit_s}s")
            # open the source at mem_addr's declaration for the screenshot
            src_info = page.evaluate("() => { const r = window.__wavebridge.app.wave.rows.find(x => x.sig.path === 'tb_big.mem_addr'); return r.sig.src || null; }")
            if src_info and src_info.get("file"):
                page.evaluate("(a) => window.__wavebridge.app.source.reveal({file:a[0], line:a[1], col:a[2], endCol:a[3]})", [src_info["file"], src_info["line"], src_info.get("col"), src_info.get("end_col")])
                page.wait_for_timeout(1200)
            page.evaluate("() => document.querySelectorAll('.toast .toast-x').forEach(b => b.click())")
            page.wait_for_timeout(400)
            page.screenshot(path=os.path.join(shots, "83-v12-big-fit.png"))
            # server-side search on the big trace
            ins_id = page.evaluate("() => window.__wavebridge.app.wave.rows.find(r => r.sig.path === 'tb_big.rvfi_insn').id")
            page.evaluate("(id) => window.__wavebridge.openSearchModal(id)", ins_id)
            page.wait_for_timeout(500)
            page.fill("#search-value", "0x0000006f")
            t_s = time.time()
            page.wait_for_function("() => { const s = window.__wavebridge.app.wave._search; return !!(s && s.server && s.text === '0x0000006f'); }", timeout=30000)
            search_s = round(time.time() - t_s, 2)
            RR.metrics["search_6f_s"] = search_s
            ss = page.evaluate("() => { const s = window.__wavebridge.app.wave._search; return {total:s.total, n:s.matches.length, server:!!s.server, page:s.page, pages:Math.ceil(s.matches.length / s.pageSize), first:s.matches[0], ticks:s.matches.slice(0,4).map(m=>m.tick)}; }")
            RR.check("B16 server-side search over 24.87M changes: rvfi_insn = 0x0000006f → 1200 matches (all kept), 60 pages of 20, first @ 25005000, in < 15 s",
                     ss["server"] is True and ss["total"] == 1200 and ss["n"] == 1200 and ss["pages"] == 60 and ss["first"]["tick"] == 25005000 and search_s < 15.0, {**ss, "s": search_s})
            RR.check("B17 search dialog shows the paged result list: count 共 1200 处匹配, 20 rows on page 1, pager 第 1 / 60 页",
                     page.locator("#search-results .search-result").count() == 20 and "共 1200 处匹配" in page.locator("#search-count").inner_text()
                     and page.locator("#search-page-info").inner_text().strip() == "第 1 / 60 页", (page.locator("#search-count").inner_text(), page.locator("#search-page-info").inner_text()))
            page.locator("#search-results .search-result").first.click()
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 6 && w.rows.every(r => r.series && !r.winLoading && r.win && r.win.t0 === 0 && r.win.t1 > 3900000000 && r.win.t1 < 4000000000 && w._winLast && w._winLast.t1 < 4000000000); }", timeout=20000)
            page.wait_for_timeout(500)
            j1 = page.evaluate("""() => { const w = window.__wavebridge.app.wave; const s = w._search; return {cursor:w.cursor, view:w.view, full:w.wave.end - w.wave.start, rows:w.rows.map(r => [r.series ? r.series.length : null, r.win ? r.win.raw : null, r.win ? r.win.decimated : null, r.win ? r.win.t0 : null, r.win ? r.win.t1 : null]),
                   tv:w.rows.map(r => [r.sig.path, r.decVal, (document.querySelector(`.wave-row[data-id=\"${CSS.escape(r.id)}\"] .row-val`)||{}).textContent]), ticks: s.matches.slice(0, 4).map(m => m.tick)}; }""")
            import urllib.parse as _up
            ins_api = [x for x in sigs if x["path"] == "tb_big.rvfi_insn"][0]
            _, v_cur = http_json(args.big_url.rstrip("/") + "/api/wave/value?ids=" + _up.quote(ins_api["id"], safe="") + "&t=25005000")
            cur_ins = next(x for x in j1["tv"] if x[0] == "tb_big.rvfi_insn")
            RR.check("B18 click the first match → cursor 25005000, view jumps to a span of full/8 around it (0..3.75 ms), overview rows re-fetch (decimated, bounded) and the cursor value stays bit-exact (/api/wave/value)",
                     j1["cursor"] == 25005000 and j1["view"]["t0"] == 0 and abs(j1["view"]["t1"] - j1["full"] / 8) < 20000
                     and all(r[2] is True and r[0] <= 8002 for r in j1["rows"]) and cur_ins[1] == v_cur["values"][ins_api["id"]]
                     and int(cur_ins[2].split("'h")[1], 16) == int(v_cur["values"][ins_api["id"]], 2), {"cursor": j1["cursor"], "view": j1["view"], "rows": j1["rows"], "tv": cur_ins, "api": v_cur["values"].get(ins_api["id"])})
            page.locator("#search-next").click(); page.wait_for_timeout(700)
            page.locator("#search-next").click(); page.wait_for_timeout(700)
            page.locator("#search-next").click(); page.wait_for_timeout(900)
            j4 = page.evaluate("() => { const w = window.__wavebridge.app.wave; return {cursor:w.cursor, idx:w._search.index, page:w._search.page, tick:w._search.matches[w._search.index].tick}; }")
            RR.check("B19 上一处/下一处 across matches on the big trace: 3× next → index 3, cursor == matches[3].tick, still page 1",
                     j4["idx"] == 3 and j4["cursor"] == j4["tick"] and j4["page"] == 0 and j4["tick"] == 100035000, j4)
            # direct jump into page 2
            page.evaluate("() => window.__wavebridge.app.wave._searchJumpTo(25)")
            page.wait_for_timeout(1300)
            j25 = page.evaluate("() => { const w = window.__wavebridge.app.wave; const first = document.querySelector('#search-results .search-result'); return {page:w._search.page, idx:w._search.index, firstIdx: first ? first.dataset.index : null, firstSeq: first ? first.querySelector('.sr-idx').textContent : null, cursor:w.cursor, tick:w._search.matches[25].tick, info:document.getElementById('search-page-info').textContent, count:document.getElementById('search-count').textContent}; }")
            RR.check("B20 jumping to match #25 flips the list to page 2 (第 2 / 60 页, first row is global #21) while the cursor follows the match (matches[25].tick = 650255000)",
                     j25["page"] == 1 and j25["firstIdx"] == "20" and j25["firstSeq"] == "21" and j25["cursor"] == j25["tick"] == 650255000 and "第 2 / 60 页" in j25["info"] and "当前 26 / 1200" in j25["count"], j25)
            page.screenshot(path=os.path.join(shots, "86-v12-big-search.png"))
            page.keyboard.press("Escape"); page.wait_for_timeout(400)
            st2 = http_json(args.big_url.rstrip("/") + "/api/wave/store")[1]
            rr2 = server_rss_mb(int(args.big_url.rstrip("/").rsplit(":", 1)[1].strip("/")))
            RR.metrics["server_mem_after"] = rr2
            RR.metrics["cache_after"] = st2.get("cache")
            RR.check("B21 after fit + zoom + pan + search + jumps the decode cache is still bounded by the 48 MB budget and the server RSS stays < 900 MB",
                     st2["cache"]["bytes"] <= st2["cache"]["budget_bytes"] and rr2 is not None and rr2["rss_mb"] < 900,
                     {"cache": st2["cache"], "mem": rr2})
            ctx.close()

            # ============================ C. backend HTTP =================================
            print("\n--- C. backend HTTP on the big run ---", flush=True)
            base = args.big_url.rstrip("/")
            sigs = http_json(base + "/api/signals?limit=100")[1]["signals"]
            byp = {s["path"]: s for s in sigs}
            clk = byp["tb_big.clk"]["id"]
            ins = byp["tb_big.rvfi_insn"]["id"]
            from urllib.parse import quote
            st413, d413 = http_json(f"{base}/api/wave/changes?ids={quote(clk)}&start=0&end={BIG_END}&max=500000")
            RR.check("C01 legacy exact fetch of clk over the full 30 ms is refused with 413 too_many_changes (6,002,400 > 500,000) — large windows must use decimate",
                     st413 == 413 and d413.get("code") == "too_many_changes", (st413, d413.get("code")))
            st200, d200 = http_json(f"{base}/api/wave/changes?ids={quote(clk)}&start=0&end={BIG_END}&decimate=1&budget=3000")
            RR.check("C02 decimate=1&budget=3000 returns a bounded overview for clk: ≤ 6002 events, counts.clk = 6,002,400 raw, decimated=true, storage=disk",
                     st200 == 200 and d200.get("decimated") is True and len(d200["series"][clk]) <= 6002 and d200["counts"][clk] == 6002400 and d200.get("storage") == "disk", (st200, len(d200.get("series", {}).get(clk, [])), d200.get("counts")))
            stx, dx = http_json(f"{base}/api/wave/changes?ids={quote(clk)}&start=1000000000&end=1100000000&max=500000")
            RR.check("C03 a 100 ms window of clk is exact without decimation: 20,001 events (10,000 cycles × 2 edges), value at window start carried in",
                     stx == 200 and dx.get("decimated") is False and len(dx["series"][clk]) == 20001 and dx["series"][clk][0][0] <= 1000000000, (stx, len(dx.get("series", {}).get(clk, []))))
            sts, ds = http_json(f"{base}/api/wave/search?id={quote(ins)}&value=0x0000006f&radix=hex&offset=0&max=200000")
            RR.check("C04 /api/wave/search rvfi_insn=0x0000006f → valid, total 1200, all 1200 returned, first tick 25005000, truncated=false",
                     sts == 200 and ds.get("valid") is True and ds.get("total") == 1200 and len(ds["matches"]) == 1200 and ds["matches"][0]["tick"] == 25005000 and ds.get("truncated") is False, (sts, ds.get("total"), len(ds.get("matches", []))))
            sts2, ds2 = http_json(f"{base}/api/wave/search?id={quote(clk)}&value=1&radix=hex&offset=0&max=2000")
            RR.check("C05 /api/wave/search on clk=1 stops at the cap: 2000 matches returned, truncated=true (no hang scanning 6M records)",
                     sts2 == 200 and len(ds2["matches"]) == 2000 and ds2.get("truncated") is True, (sts2, len(ds2.get("matches", [])), ds2.get("truncated")))
            stb, db = http_json(f"{base}/api/wave/search?id={quote(ins)}&value=not-a-number&radix=hex")
            RR.check("C06 /api/wave/search with an unparsable value → ok, valid=false + error message (the dialog shows it), not a 500",
                     stb == 200 and db.get("valid") is False and bool(db.get("error")), (stb, db.get("valid"), db.get("error")))
            stv, dv = http_json(f"{base}/api/wave/value?ids={quote(ins)}&t=1500000000")
            RR.check("C07 /api/wave/value at a point in the 24.87M trace is O(log n) over the mmap: correct bit string (0x00642023) in well under 1 s",
                     stv == 200 and dv["values"][ins] == "00000000011001000010000000100011", dv["values"].get(ins))

            # ============================ D. errors ========================================
            benign = [c for c in RR.console if "favicon" not in c.lower() and "Failed to load resource" not in c]
            RR.check("D01 zero pageerrors across the windowed + big runs", len(RR.page_errors) == 0, str(RR.page_errors[:2]))
            RR.check("D02 zero unexpected console errors", len(benign) == 0, json.dumps(benign[:4], ensure_ascii=False))
            RR.check("D03 screenshots written: 83-v12-big-fit.png (fit overview + source + badge), 84-v12-big-zoomed.png (exact zoom), 85-v12-windowed-counter.png, 86-v12-big-search.png",
                     all(os.path.isfile(os.path.join(shots, n)) and os.path.getsize(os.path.join(shots, n)) > 8000 for n in ["83-v12-big-fit.png", "84-v12-big-zoomed.png", "85-v12-windowed-counter.png", "86-v12-big-search.png"]))
        else:
            RR.check("B00 big run available (examples/picorv32_big/runs/big + viewer on :8773) — skipped because not running or --skip-big", args.skip_big, "big run not available" if not big_ok else "--skip-big")

        browser.close()
    RR.save()
    return 0 if all(c["ok"] for c in RR.checks) else 1


if __name__ == "__main__":
    sys.exit(main())
