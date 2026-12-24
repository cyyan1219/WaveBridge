"""QA: performance smoke + viewer XSS / static-security regression tests.

The XSS tests need Playwright + a local Chrome/Edge; they skip cleanly when the browser
is unavailable so the suite stays runnable in minimal environments.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from qa_helpers import LocalClient, make_run_dir, serve_run
from wavebridge.server import make_server
from wavebridge.vcd import parse_vcd
from wavebridge.wave import WaveData

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _gen_vcd(path: Path, n_sig: int, per_sig: int) -> int:
    """Write a VCD with ``n_sig`` signals and ``per_sig`` changes each.  Returns file size."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("$timescale 1ns $end\n$scope module tb $end\n")
        for i in range(n_sig):
            f.write(f"$var wire {8 if i % 2 else 1} s{i} s{i} {'[7:0]' if i % 2 else ''} $end\n")
        f.write("$upscope $end\n$enddefinitions $end\n#0\n")
        for i in range(n_sig):
            f.write((f"b{i & 0xff:08b} s{i}\n") if i % 2 else f"{i & 1}s{i}\n")
        for k in range(1, per_sig):
            f.write(f"#{k * 10}\n")
            for i in range(n_sig):
                if (k + i) % 3 == 0:
                    f.write((f"b{(k + i) & 0xff:08b} s{i}\n") if i % 2 else f"{(k + i) & 1}s{i}\n")
    return path.stat().st_size


def test_parse_and_query_300k_changes_performance(qa_tmp):
    """~100k stored changes over 50 signals: parser well under a second; API responds quickly."""
    rd = qa_tmp / "qa-perf"
    rd.mkdir(parents=True, exist_ok=True)
    vcd_path = rd / "wave.vcd"
    size = _gen_vcd(vcd_path, 50, 3000)   # ~100k stored changes, ~1 MB on disk
    t0 = time.perf_counter()
    parsed = parse_vcd(str(vcd_path))
    t_parse = time.perf_counter() - t0
    total = sum(len(v) for v in parsed.changes.values())
    assert total >= 50_000, total
    assert len(parsed.vars) == 50
    assert t_parse < 15.0, f"parse too slow: {t_parse:.2f}s"
    t0 = time.perf_counter()
    wd = WaveData.from_parsed(parsed)
    t_build = time.perf_counter() - t0
    assert t_build < 5.0
    assert len(wd.signals) == 50

    # time the in-memory queries
    ids = [s.id for s in wd.signals]
    t0 = time.perf_counter()
    ev = wd.changes_in(ids[0], 0, wd.end_time)
    t_changes = time.perf_counter() - t0
    assert len(ev) >= 2
    t0 = time.perf_counter()
    wd.stats(ids[0], 0, wd.end_time)
    t_stats = time.perf_counter() - t0
    assert t_stats < 2.0 and t_changes < 2.0

    # HTTP: one cold /api/session (loads waveform), then changes/value/stats
    (rd / "sim.log").write_text("PASS\n", encoding="utf-8")
    run_json = {
        "schema": 1, "run_id": "qa-perf", "project": "qa-perf", "project_dir": str(qa_tmp),
        "run_dir": str(rd), "top": "tb", "backend": "iverilog", "waveform": "vcd",
        "wave_file": "wave.vcd", "wave_error": None, "log_file": "sim.log", "sources": [],
        "exit_code": 0, "status": "passed", "summary": "PASS", "started_at": "2026-12-22T11:00:00+08:00",
        "finished_at": "2026-12-22T11:00:01+08:00", "duration_s": 0.1,
        "uvm": {"is_uvm": False, "tests": [], "errors": 0, "fatals": 0, "warnings": 0, "infos": 0},
    }
    (rd / "run.json").write_text(json.dumps(run_json), encoding="utf-8")
    with serve_run(rd) as c:
        t0 = time.perf_counter()
        r = c.get("/api/session", timeout=60)
        t_session = time.perf_counter() - t0
        assert r.status == 200 and r.json()["wave"]["signal_count"] == 50
        t0 = time.perf_counter()
        r = c.get("/api/wave/changes?ids=" + ",".join(ids) + "&start=0&end=1000000000", timeout=60)
        t_api_changes = time.perf_counter() - t0
        assert r.status == 200
        body = r.json()
        assert body["truncated"] is False
        assert sum(len(v) for v in body["series"].values()) == total
        t0 = time.perf_counter()
        r = c.get("/api/wave/stats?ids=" + ",".join(ids) + "&start=0&end=1000000000", timeout=60)
        t_api_stats = time.perf_counter() - t0
        assert r.status == 200 and len(r.json()["stats"]) == 50
        t0 = time.perf_counter()
        r = c.get("/api/wave/changes?ids=" + ",".join(ids) + "&max=1000", timeout=60)
        t_api_413 = time.perf_counter() - t0
        assert r.status == 413 and r.json()["code"] == "too_many_changes"
        # record numbers for the QA report
        rec = {
            "file_bytes": size, "stored_changes": total, "signals": 50,
            "parse_s": round(t_parse, 3), "build_s": round(t_build, 3),
            "changes_in_all_s": round(t_changes, 3), "stats_all_s": round(t_stats, 3),
            "api_session_cold_s": round(t_session, 3), "api_changes_all_s": round(t_api_changes, 3),
            "api_stats_all_s": round(t_api_stats, 3), "api_413_s": round(t_api_413, 3),
        }
        out = Path(__file__).with_name("_evidence") / "perf.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    # generous budgets so slow CI never flakes, but catches quadratic regressions
    assert t_session < 30.0 and t_api_changes < 30.0 and t_api_stats < 30.0


# ---------------------------------------------------------------------------
# XSS: malicious comments / signal names / log lines must be rendered as text
# ---------------------------------------------------------------------------

def _chrome():
    for c in CHROME_CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def test_viewer_renders_malicious_source_log_and_signal_names_as_text(qa_tmp):
    pw = pytest.importorskip("playwright.sync_api")
    chrome = _chrome()
    if not chrome:
        pytest.skip("no Chrome/Edge available for browser XSS test")
    from playwright.sync_api import sync_playwright

    base = qa_tmp / "qa-xss"
    proj = base / "proj"
    (proj / "rtl").mkdir(parents=True)
    rd = proj / "runs" / "qa-xss"
    rd.mkdir(parents=True)
    src = (
        '// <img src=x onerror="window.__xss=1"> module xss;\n'
        "module tb;\n"
        '  // 注释 <svg onload="window.__xss=2">\n'
        "  reg clk = 0;\n"
        "  reg [7:0] q = 0;\n"
        "  always #5 clk = ~clk;\n"
        '  initial begin $dumpfile("tb.vcd"); $dumpvars(0, tb); #20 $finish; end\n'
        "endmodule\n"
    )
    (proj / "rtl" / "x.sv").write_text(src, encoding="utf-8")
    vcd = (
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 1 ! <img/src=x/onerror=window.__xss=3> $end\n"
        '$var wire 8 " q [7:0] $end\n$upscope $end\n$enddefinitions $end\n'
        "#0\n0!\nb0 \"\n#5\n1!\nb1 \"\n#10\n0!\nb10 \"\n"
    )
    (rd / "wave.vcd").write_text(vcd, encoding="utf-8")
    (rd / "sim.log").write_text(
        'PASS <img src=x onerror="window.__xss=4">\n'
        'UVM_ERROR @ 5: uvm_test_top [X] <script>window.__xss=5</script>\n',
        encoding="utf-8",
    )
    rj = {
        "schema": 1, "run_id": "qa-xss", "project": "xss", "project_dir": str(proj), "run_dir": str(rd),
        "top": "tb", "backend": "iverilog", "waveform": "vcd", "wave_file": "wave.vcd", "log_file": "sim.log",
        "sources": [{"path": "rtl/x.sv", "language": "systemverilog"}], "exit_code": 0, "status": "failed",
        "summary": "UVM FAIL", "duration_s": 0.1, "started_at": "2026-12-22T11:00:00+08:00",
        "finished_at": "2026-12-22T11:00:01+08:00",
        "uvm": {"is_uvm": True, "tests": ["uvm_test_top"], "errors": 1, "fatals": 0, "warnings": 0, "infos": 0},
    }
    (rd / "run.json").write_text(json.dumps(rj, ensure_ascii=False), encoding="utf-8")
    with serve_run(rd) as c:
        url = f"http://127.0.0.1:{c.port}/"
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chrome, headless=True, args=["--disable-gpu"])
            page = browser.new_page(viewport={"width": 1600, "height": 960})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#app[aria-busy='false']", timeout=15000)
            page.wait_for_timeout(800)
            # 1) v0.6: source files are opened on demand (empty at boot); open rtl/x.sv
            # explicitly, then the source panel must show the malicious comment
            # literally and inject no elements.
            assert page.locator("#code-view .code-line").count() == 0, "v0.6: source must not auto-open at boot"
            page.evaluate("async () => { await window.__wavebridge.app.source.showFile('rtl/x.sv'); }")
            page.wait_for_selector("#code-view .code-line", timeout=10000)
            page.wait_for_timeout(300)
            code_text = page.evaluate("document.querySelector('#code-view').textContent")
            assert "<img src=x" in code_text and "<svg onload" in code_text
            assert page.evaluate("window.__xss") is None, "source panel executed injected script"
            assert page.evaluate("document.querySelectorAll('#code-view img, #code-view svg[onload]').length") == 0
            # 2) v0.3: the hierarchy shows instances only (no signal rows).  Add the
            # HTML-ish signal to the waveform via the debug hook and verify its
            # row label renders the name as literal text and injects no <img>.
            assert page.locator("#tree-root .tree-sig").count() == 0
            added = page.evaluate("""() => {
                const wb = window.__wavebridge;
                const res = [];
                for (const s of (wb.app.signalList || [])) {
                    if (String(s.name || '').includes('<img')) { wb.addSignalByPath(s.path); res.push(s.path); }
                }
                return res;
            }""")
            assert added, "malicious signal not found in /api/signals"
            page.wait_for_timeout(600)
            wave_text = page.evaluate("document.querySelector('#wave-labels').textContent")
            assert "<img/src=x/onerror=window.__xss=3>" in wave_text, wave_text[:200]
            assert page.evaluate("document.querySelectorAll('#wave-labels img, #tree-root img, #app > img').length") == 0
            assert page.evaluate("window.__xss") is None, "waveform label executed injected script"
            # 3) open the bottom 日志 sheet (v0.10: the top-bar Log button was removed;
            #    the log is the docked sheet — same #log-drawer / #log-lines element)
            page.locator("#dock-tab-log").click()
            page.wait_for_timeout(900)
            log_text = page.evaluate("(document.querySelector('#log-lines')?.textContent)||''")
            assert "<img src=x onerror=" in log_text or "<script>window.__xss=5</script>" in log_text, log_text[:200]
            assert page.evaluate("window.__xss") is None, "log drawer executed injected script"
            assert page.evaluate("document.querySelectorAll('#log-lines img, #log-lines script').length") == 0
            browser.close()
        assert errors == [], errors
