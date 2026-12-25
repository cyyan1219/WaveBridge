# -*- coding: utf-8 -*-
"""v0.26.0 E2E: more readable waveform formats through the real viewer/UI.

Starts its own viewer on port 8799 over a TEMP manual project:
  * opens a .vcd.gz project: /api/session wave=2 signals, no wave_error, page boots
  * adds signals from the compressed VCD and draws rows
  * project settings → 波形文件 hint lists VPD / WLF / SHM / VWDB + compressed VCD
  * switching the project wave to a .vcd.bz2 via /api/project/update reloads the
    session with the new wave (2 signals)
  * setting a .wdb is rejected with an actionable message (no vendor VCD export)

Run: python tests/e2e_v26_formats.py
"""
from __future__ import annotations

import argparse
import bz2
import gzip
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

DEFAULT_REPORT = str(ROOT / "tests" / "e2e_v26_formats_report.json")
DEFAULT_SHOTS = os.path.normpath(os.path.join(ROOT, "..", "docs", "screenshots"))
PORT = 8799
BASE = f"http://127.0.0.1:{PORT}/"

VCD_A = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 1 " y $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
$end
#5
1!
1"
#10
0!
0"
"""
VCD_B = VCD_A.replace("$var wire 1 \" y $end", "$var wire 1 \" y $end\n$var wire 1 # en $end").replace(
    "$dumpvars\n0!\n0\"\n$end", "$dumpvars\n0!\n0\"\n1#\n$end")


def find_chrome():
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(c):
            return c
    return None


def http(method, url, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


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
        print(("PASS " if ok else "FAIL ") + name + (("  — " + str(detail)[:360]) if not ok else ""), flush=True)
        return bool(ok)

    tmp = Path(tempfile.mkdtemp(prefix="wb_v26_fmt_"))
    proj = tmp / "design"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "a.v").write_text("module a(input clk, output y); assign y = clk; endmodule\n", encoding="utf-8")
    (proj / "wave.vcd.gz").write_bytes(gzip.compress(VCD_A.encode("utf-8")))
    (proj / "wave2.vcd.bz2").write_bytes(bz2.compress(VCD_B.encode("utf-8")))

    from wavebridge import projects

    pname = "v26_formats_" + os.urandom(3).hex()
    pj = projects.new_project(pname, str(proj))
    pj = projects.update_project(pj, set_rtl=["rtl/a.v"], top="a", wave_file=str(proj / "wave.vcd.gz"))
    run_dir = pj["_dir"]

    prefs = tmp / "preferences.json"
    prefs.write_text(json.dumps({"language": "zh-CN", "onboarding_done": True, "onboarding_version": 1,
                                 "onboarding_at": "2026-12-25T00:00:00", "onboarding_sim": "auto",
                                 "onboarding_language": "zh-CN"}), encoding="utf-8")
    env = dict(os.environ)
    env["WAVEBRIDGE_PREFERENCES_FILE"] = str(prefs)
    env["WAVEBRIDGE_ONBOARDING"] = "0"
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen([sys.executable, "-m", "wavebridge", "view", run_dir, "--port", str(PORT), "--no-browser"],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        up = False
        for _ in range(100):
            try:
                st, h = http("GET", BASE + "api/health")
                if h.get("ok"):
                    up = True
                    break
            except Exception:
                time.sleep(0.25)
        if not up:
            print("server did not start", flush=True)
            return 2

        st, h = http("GET", BASE + "api/health")
        check("F01 viewer runs at least v0.26.0", tuple(int(x) for x in str(h.get("version", "0")).split(".")[:2] or [0, 0]) >= (0, 26), h)
        st, s = http("GET", BASE + "api/session")
        w = s.get("wave") or {}
        check("F02 .vcd.gz project loads: /api/session wave has 2 signals, no wave_error, timescale 1ns",
              st == 200 and w.get("signal_count") == 2 and s.get("wave_error") in (None, "") and (w.get("timescale") or {}).get("unit") == "ns", {"wave": {k: w.get(k) for k in ("signal_count", "timescale")}, "err": s.get("wave_error")})
        check("F03 the decompressed VCD cache sits next to the source (wave.vcd) and the source .gz is untouched",
              (proj / "wave.vcd").is_file() and (proj / "wave.vcd.gz").is_file()
              and (proj / "wave.vcd.gz").read_bytes()[:2] == b"\x1f\x8b", sorted(p.name for p in proj.iterdir()))
        st, sig = http("GET", BASE + "api/signals?q=clk")
        check("F04 /api/signals finds tb.clk from the compressed VCD", sig.get("total", 0) >= 1 and any(x.get("path") == "tb.clk" for x in sig.get("signals") or []), sig.get("total"))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed, executable_path=find_chrome())
            page = browser.new_context(viewport={"width": 1600, "height": 960}).new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_selector("#app[aria-busy='false']", timeout=30000)
            page.wait_for_timeout(900)
            ver = page.evaluate("() => (document.getElementById('app-version') || {}).textContent")
            check("F05 page boots on the .vcd.gz project and shows a v0.26+ version", bool(ver) and tuple(int(x) for x in ver.lstrip("v").split(".")[:2]) >= (0, 26), ver)
            page.evaluate("() => { for (const p of ['tb.clk', 'tb.y']) window.__wavebridge.addSignalByPath(p); }")
            page.wait_for_timeout(1200)
            rows = page.locator("#wave-labels .wave-row").count()
            check("F06 adding signals from the compressed VCD draws 2 waveform rows", rows == 2, rows)
            page.screenshot(path=os.path.join(shots, "154-v26-compressed-vcd.png")) if shots else None
            if shots:
                shot_files.append("154-v26-compressed-vcd.png")

            page.evaluate("() => window.__wbOpenProject()")
            page.wait_for_selector("#project-modal.is-open", timeout=8000)
            page.wait_for_timeout(400)
            hint = page.evaluate("""() => ({ sec: Array.from(document.querySelectorAll('#project-modal .pm-sec')).map(x => x.textContent).join(' | '),
                val: (document.getElementById('pm-wave') || {}).value, ph: (document.getElementById('pm-wave') || {}).placeholder })""")
            check("F07 项目设置 shows the new readable formats (VCD gz/bz2/xz, FST, GHW, FSDB, VPD, WLF, SHM, VWDB) and the current .vcd.gz path",
                  "VPD" in hint["sec"] and "WLF" in hint["sec"] and "SHM" in hint["sec"] and "VWDB" in hint["sec"]
                  and "gz/bz2/xz" in hint["sec"] and hint["val"].endswith("wave.vcd.gz"), hint)

            # switch the project wave to the .bz2 file through the API the UI uses
            st, r = http("POST", BASE + "api/project/update", {"wave_file": str(proj / "wave2.vcd.bz2")})
            check("F08 /api/project/update accepts a .vcd.bz2 wave (ok, session reloaded with 3 signals)",
                  st == 200 and r.get("ok") and ((r.get("session") or {}).get("wave") or {}).get("signal_count") == 3,
                  {"st": st, "ok": r.get("ok"), "n": ((r.get("session") or {}).get("wave") or {}).get("signal_count"), "err": r.get("error")})
            check("F09 the bz2 cache wave2.vcd exists and decodes the extra 'en' signal",
                  (proj / "wave2.vcd").is_file() and "en" in (proj / "wave2.vcd").read_text(encoding="utf-8"))
            st, r2 = http("POST", BASE + "api/project/update", {"wave_file": str(proj / "sim.wdb")})
            msg = str(r2.get("error") or "")
            check("F10 setting a .wdb wave is rejected with a clear message (Vivado XSim has no VCD export; dump VCD instead)",
                  st in (400, 422, 500) and r2.get("ok") is False and (".wdb" in msg or "不支持的波形" in msg), {"st": st, "msg": msg[:200]})
            st, s2 = http("GET", BASE + "api/session")
            check("F11 after the rejected .wdb update the session still has the previous .vcd.bz2 wave (3 signals)",
                  ((s2.get("wave") or {}).get("signal_count") == 3) and str(s2.get("run", {}).get("wave_file", "")).endswith("wave2.vcd.bz2"),
                  (s2.get("run") or {}).get("wave_file"))

            check("F12 zero page-level JS errors during the v26 formats run", errors == [], errors[:3])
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
        print("FAILED:", [c["name"][:80] for c in results if not c["ok"]], flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
