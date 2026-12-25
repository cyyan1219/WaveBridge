# -*- coding: utf-8 -*-
"""v0.27.0 E2E: zooming a clock on a windowed (disk-indexed) trace must NOT change its
duty cycle until you click (the "duty looks wrong after zoom, a mouse click fixes it" bug).

Root cause (fixed): `_winBounds()` unioned cursor A/B into the loaded window.  On a
big trace the cursor usually stays at 0 while you zoom into a distant region, so the
window became [0 .. view.t1] → millions of raw changes → the server decimated the
*visible* view with huge buckets (first+last per bucket) → a 50% clock collapsed into
one-tick spikes or an aliased slow square wave.  Clicking moved the cursor into the
view, shrank the window and the waveform snapped back to normal.

Now the window follows the visible view only, and the cursor value column is fetched
exactly from /api/wave/value(s) when the window does not contain the cursor tick.

Starts its own viewer on port 8794 over a TEMP project with a generated 10 MB VCD
(clock toggles every 2 ticks over 2,000,000 ticks; q[7:0] increments every 5000 ticks),
with WAVEBRIDGE_WAVE_STORE=always so the disk/windowed path is exercised.

Run: python tests/e2e_v27_window_duty.py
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
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v27_window_duty_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8794
BASE = f"http://127.0.0.1:{PORT}/"
T_END = 2_000_000          # ticks
Q_STEP = 5000              # q[7:0] increments every Q_STEP ticks


def make_vcd(path: Path) -> None:
    """Clock toggles every 2 ticks; q[7:0] increments every 5000 ticks."""
    out = ["$timescale 1ps $end", "$scope module tb $end",
           "$var wire 1 ! clk $end", "$var wire 8 \" q [7:0] $end",
           "$upscope $end", "$enddefinitions $end",
           "#0", "$dumpvars", "0!", "b00000000 \"", "$end"]
    q = 0
    for k in range(1, T_END // 2 + 1):          # clock edge k at tick 2k
        t = 2 * k
        bit = "1" if k % 2 == 1 else "0"
        if t % Q_STEP == 0:
            q = (q + 1) & 0xFF
            out.append("#%d" % t)
            out.append(bit + "!")
            out.append("b" + format(q, "08b") + " \"")
        else:
            out.append("#%d" % t)
            out.append(bit + "!")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def http_get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


# Reads the drawn 1-bit trace of the first row from the canvas pixels (row high line at
# yTop+7, low line at yTop+h-7) and returns the fraction of plot pixels at the high level
# plus the run lengths.  Only meaningful when the clock period spans several pixels.
MEASURE = r"""
() => {
  const w = window.__wavebridge.app.wave;
  const canvas = document.getElementById('wave-canvas');
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const rowEl = document.querySelector('#wave-labels .wave-row');
  const cr = canvas.getBoundingClientRect();
  const rr = rowEl.getBoundingClientRect();
  const yTop = Math.round((rr.top - cr.top) * dpr);
  const h = Math.round(rr.height * dpr);
  const yHigh = Math.round(yTop + 7 * dpr);
  const yLow = Math.round(yTop + h - 7 * dpr);
  const W = canvas.width, H = canvas.height;
  const img = ctx.getImageData(0, 0, W, H).data;
  const PAD_L = 14 * dpr, PAD_R = 18 * dpr;
  let hi = 0, lo = 0, other = 0;
  const runs = [];
  let prev = null, runStart = 0;
  for (let x = Math.ceil(PAD_L); x < W - PAD_R; x++) {
    const ph = img[(yHigh * W + x) * 4 + 1];
    const pl = img[(yLow * W + x) * 4 + 1];
    const cur = ph > 120 ? 1 : (pl > 120 ? 0 : -1);
    if (cur === 1) hi++; else if (cur === 0) lo++; else other++;
    if (cur !== prev) { if (prev !== null) runs.push([prev, x - runStart]); prev = cur; runStart = x; }
  }
  runs.push([prev, W - PAD_R - runStart]);
  const r = (w.rows || [])[0] || {};
  return { hi, lo, other, duty: hi / Math.max(1, hi + lo), runs,
           cursor: w.cursor, view: [w.view.t0, w.view.t1], span: w.view.t1 - w.view.t0,
           win: r.win ? { t0: r.win.t0, t1: r.win.t1, raw: r.win.raw, decimated: r.win.decimated } : null,
           n: r.series ? r.series.length : 0,
           decVal: r.decVal != null ? r.decVal : null, decTick: r.decTick != null ? r.decTick : null,
           rowVal: (document.querySelector('#wave-labels .wave-row .row-val') || {}).textContent || '' };
}
"""

# Time-weighted duty of the series inside the view, computed from the data the canvas uses.
SERIES_DUTY = r"""
() => {
  const w = window.__wavebridge.app.wave;
  const r = w.rows[0];
  const s = r.series || [];
  const t0 = w.view.t0, t1 = w.view.t1;
  const at = (t) => { let lo = 0, hi = s.length - 1; if (t < s[0][0]) return s[0][1];
    while (lo < hi) { const m = (lo + hi + 1) >> 1; if (s[m][0] <= t) lo = m; else hi = m - 1; } return s[lo][1]; };
  let hi = 0, lo = 0;
  let cur = s[0][1], ct = t0;
  for (let i = 1; i < s.length; i++) { const tt = s[i][0]; if (tt <= t0) { cur = s[i][1]; continue; } if (tt >= t1) break;
    const d = tt - ct; if (cur === '1') hi += d; else if (cur === '0') lo += d; cur = s[i][1]; ct = tt; }
  const d = t1 - ct; if (cur === '1') hi += d; else if (cur === '0') lo += d;
  return { duty: hi / Math.max(1e-9, hi + lo), hi, lo, n: s.length, first: s.slice(0, 6), last: s.slice(-3) };
}
"""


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

    started = time.time()
    results, errors, shot_files = [], [], []

    def check(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:400]) if not ok else ""), flush=True)
        return bool(ok)

    tmp = Path(tempfile.mkdtemp(prefix="wb_v27_duty_"))
    proj = tmp / "design"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "a.v").write_text("module a; endmodule\n", encoding="utf-8")
    vcd = proj / "bigclk.vcd"
    make_vcd(vcd)

    from wavebridge import projects

    pname = "v27_duty_" + os.urandom(3).hex()
    pj = projects.new_project(pname, str(proj))
    pj = projects.update_project(pj, set_rtl=["rtl/a.v"], top="a", wave_file=str(vcd))
    run_dir = pj["_dir"]

    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["WAVEBRIDGE_WAVE_STORE"] = "always"
    env["WAVEBRIDGE_WAVE_STORE_DIR"] = str(tmp / "store")
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        up = False
        for _ in range(160):
            try:
                st, h = http_get(BASE + "api/health")
                if h.get("ok"):
                    up = True
                    break
            except Exception:
                time.sleep(0.25)
        if not up:
            print("server did not start", flush=True)
            return 2

        st, s = http_get(BASE + "api/session")
        w = s.get("wave") or {}
        check("W01 the generated 2,000,000-tick clock trace opens on the windowed/disk path (storage=disk, windowed=true, 2 signals)",
              st == 200 and w.get("windowed") is True and w.get("storage") == "disk" and w.get("signal_count") == 2,
              {"windowed": w.get("windowed"), "storage": w.get("storage"), "signals": w.get("signal_count")})
        rid = s.get("run", {}).get("run_id")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
            page = browser.new_context(viewport={"width": 1600, "height": 960}).new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_selector("#app[aria-busy='false']", timeout=60000)
            page.wait_for_timeout(1200)

            page.evaluate("() => window.__wavebridge.addSignalByPath('tb.clk')")
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 1 && w.rows[0].series && !w.rows[0].winLoading && !w.rows[0].loading; }", timeout=60000)
            page.wait_for_timeout(600)

            def state():
                return page.evaluate(MEASURE)

            def series_duty():
                return page.evaluate(SERIES_DUTY)

            fit = state()
            check("W02 fit view: cursor A is at 0, the whole trace is a decimated overview (1,000,001 raw changes; win=[0, 2,000,000])",
                  fit["cursor"] == 0 and fit["win"]["raw"] > 900000 and fit["win"]["decimated"] is True
                  and fit["win"]["t0"] == 0 and fit["win"]["t1"] >= T_END, fit["win"])

            # ------------------------------------------------------------- zoom in like a user
            clicks = 0
            while clicks < 40:
                page.locator("#btn-zoom-in").click()
                clicks += 1
                page.wait_for_timeout(110)
                span = page.evaluate("() => window.__wavebridge.app.wave.view.t1 - window.__wavebridge.app.wave.view.t0")
                if span <= 5000:
                    break
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 1 && w.rows[0].series && !w.rows[0].winLoading && w.rows[0].win.decimated === false; }", timeout=20000)
            page.wait_for_timeout(400)
            z1 = state()
            sd1 = series_duty()
            span1 = z1["span"]
            # (the retained exact window may be from an intermediate zoom step, so it can be a
            # few × the final span — what matters: it does NOT reach back to the far cursor 0.)
            check("W03 after zooming in with cursor still at 0 (no click): the loaded window follows the VIEW only — win.t0 is far from 0, covers the view, and is NOT stretched back to the cursor",
                  z1["cursor"] == 0 and z1["win"]["t0"] > 0 and z1["win"]["t0"] > 1
                  and z1["win"]["t0"] <= z1["view"][0] and z1["win"]["t1"] >= z1["view"][1]
                  and (z1["win"]["t1"] - z1["win"]["t0"]) < span1 * 8,
                  {"view": z1["view"], "win": z1["win"], "span": span1, "clicks": clicks})
            check("W04 that window is EXACT (decimated=false, series.length == raw; the clock toggles every 2 ticks so raw is ~0.5×window ticks) — no coarse first+last buckets on the visible clock",
                  z1["win"]["decimated"] is False and z1["n"] == z1["win"]["raw"]
                  and z1["win"]["raw"] >= (z1["win"]["t1"] - z1["win"]["t0"]) * 0.4,
                  {"n": z1["n"], "raw": z1["win"]["raw"], "span": span1})
            check("W05 the exact series of the visible window is a 50%% duty clock (time-weighted duty %.4f), cursor still at 0" % sd1["duty"],
                  abs(sd1["duty"] - 0.5) < 0.02 and z1["cursor"] == 0, sd1)

            # value column at the far cursor (0) must stay exact even though the window is elsewhere
            st, v0 = http_get(BASE + "api/wave/value?ids=tb.clk&t=0")
            val0 = next(iter((v0.get("values") or {}).values()), None)
            check("W06 value column at the far cursor A=0 is exact (row.decVal fetched via /api/wave/value since 0 is outside the window): shown '%s' == API '%s'" % (z1["rowVal"], val0),
                  val0 == "0" and z1["rowVal"] == "0" and z1["decVal"] == "0" and z1["decTick"] == 0,
                  {"rowVal": z1["rowVal"], "decVal": z1["decVal"], "decTick": z1["decTick"], "api": val0})

            # ------------------------------------------------------------- zoom deeper: clock edges visible
            for _ in range(40):
                page.locator("#btn-zoom-in").click()
                page.wait_for_timeout(110)
                span = page.evaluate("() => window.__wavebridge.app.wave.view.t1 - window.__wavebridge.app.wave.view.t0")
                if span <= 64:
                    break
            page.wait_for_function("() => { const w = window.__wavebridge.app.wave; return w.rows.length === 1 && w.rows[0].series && !w.rows[0].winLoading && w.rows[0].win.decimated === false; }", timeout=20000)
            page.wait_for_timeout(500)
            deep = state()
            sd_deep = series_duty()
            check("W07 deep zoom (span≈%.0f ticks, edges visible): exact series, time-weighted duty %.4f ≈ 50%% — before any click" % (deep["span"], sd_deep["duty"]),
                  abs(sd_deep["duty"] - 0.5) < 0.01 and deep["n"] == deep["win"]["raw"] and deep["win"]["decimated"] is False and deep["cursor"] == 0, sd_deep)
            hi_runs = [r for r in deep["runs"] if r[0] == 1 and r[1] > 3]
            lo_runs = [r for r in deep["runs"] if r[0] == 0 and r[1] > 3]
            check("W08 canvas pixels before the click: a real square wave — high runs and low runs of similar length (pixel duty %.3f, high runs %s, low runs %s)" % (deep["duty"], [r[1] for r in hi_runs[:4]], [r[1] for r in lo_runs[:4]]),
                  len(hi_runs) >= 3 and len(lo_runs) >= 3 and 0.46 <= deep["duty"] <= 0.57
                  and abs(sum(r[1] for r in hi_runs) / max(1, len(hi_runs)) - sum(r[1] for r in lo_runs) / max(1, len(lo_runs))) <= 6,
                  {"duty": deep["duty"], "hi": [r[1] for r in hi_runs[:6]], "lo": [r[1] for r in lo_runs[:6]]})
            if shots:
                page.screenshot(path=os.path.join(shots, "155-v27-window-clock-before-click.png"))
                shot_files.append("155-v27-window-clock-before-click.png")

            # ------------------------------------------------------------- click (the user's "mouse click")
            box = page.locator("#wave-canvas").bounding_box()
            # click at the horizontal middle of the canvas (same place as a user would)
            page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + 30)
            page.wait_for_timeout(1500)
            after = state()
            sd_after = series_duty()
            check("W09 a mouse click inside the waveform moves cursor A into the view and does NOT change the rendering: same window (t0/t1), same exact series length, same pixel duty (%.3f → %.3f)" % (deep["duty"], after["duty"]),
                  after["cursor"] != 0 and after["view"] == deep["view"] and after["win"]["t0"] == deep["win"]["t0"] and after["win"]["t1"] == deep["win"]["t1"]
                  and after["win"]["decimated"] is False and after["n"] == deep["n"] and abs(after["duty"] - deep["duty"]) <= 0.01
                  and after["runs"] == deep["runs"],
                  {"cursor": after["cursor"], "win": after["win"], "n": after["n"], "duty_before": deep["duty"], "duty_after": after["duty"]})
            check("W10 after the click the series duty is still 50%% (%.4f) and the cursor value column matches /api/wave/value at the clicked tick" % sd_after["duty"],
                  abs(sd_after["duty"] - 0.5) < 0.01, sd_after)
            ck = after["cursor"]
            st2, vck = http_get(BASE + "api/wave/value?ids=tb.clk&t=%d" % ck)
            exp_val = next(iter((vck.get("values") or {}).values()), None)
            check("W10b the cursor value column after the click equals /api/wave/value at tick %d (shown '%s', api '%s')" % (ck, after["rowVal"], exp_val),
                  exp_val in ("0", "1") and after["rowVal"] == exp_val, {"cursor": ck, "rowVal": after["rowVal"], "api": exp_val})
            if shots:
                page.screenshot(path=os.path.join(shots, "156-v27-window-clock-after-click.png"))
                shot_files.append("156-v27-window-clock-after-click.png")

            # ------------------------------------------------------------- move cursor far away again
            page.evaluate("() => window.__wavebridge.app.wave.setCursor(0, 'a')")
            page.wait_for_timeout(1200)
            back = state()
            check("W11 moving cursor A back to 0 (far outside the view) does NOT refetch or change the window, the exact series, or the drawn square wave (same pixel runs; duty %.3f → %.3f)" % (deep["duty"], back["duty"]),
                  back["win"]["t0"] == deep["win"]["t0"] and back["win"]["t1"] == deep["win"]["t1"] and back["n"] == deep["n"]
                  and back["runs"] == deep["runs"] and back["rowVal"] == "0" and back["decVal"] == "0" and back["decTick"] == 0,
                  {"win": back["win"], "n": back["n"], "runs_equal": back["runs"] == deep["runs"], "rowVal": back["rowVal"], "decVal": back["decVal"]})
            check("W12 zero page-level JS errors during the whole v27 window-duty run", errors == [], errors[:3])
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
        try:
            if run_dir and os.path.basename(run_dir) == pj.get("id"):
                shutil.rmtree(run_dir, ignore_errors=True)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in results if r["ok"])
    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
              "url": BASE, "total": len(results), "passed": passed, "failed": len(results) - passed,
              "checks": results, "page_errors": errors, "screenshots": shot_files}
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print("\n==== %d/%d checks passed ==== (%.1fs) report: %s" % (passed, len(results), time.time() - started, os.path.abspath(args.report)), flush=True)
    if passed != len(results):
        print("FAILED:", [c["name"][:90] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
