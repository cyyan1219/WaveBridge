"""MCP server end-to-end test: launch `wavebridge mcp` over stdio with the
official MCP Python client and exercise every tool against a real run.

Skipped automatically when the optional `mcp` package is not installed.
Run:  python -m pytest tests/test_mcp.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

mcp_client = pytest.importorskip("mcp.client.stdio")
ClientSession = pytest.importorskip("mcp.client.session").ClientSession


def _payload(result):
    """Extract the JSON object from a CallToolResult."""
    assert getattr(result, "isError", None) not in (True, "true"), str(result.content)[:500]
    for item in result.content or []:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except Exception:
                return {"_text": text}
    sc = getattr(result, "structuredContent", None)
    return sc or {}


async def _scenario(tmp_path, results):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    # v0.19.0: the stdio MCP process would otherwise prefer the desktop GUI window
    # (open_project's default); force the browser-viewer path so URL assertions hold.
    env["WAVEBRIDGE_MCP_NO_GUI"] = "1"
    params = mcp_client.StdioServerParameters(
        command=sys.executable, args=["-m", "wavebridge", "mcp"], env=env, cwd=str(ROOT),
    )
    async with mcp_client.stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            results["server"] = init.server_info.name if getattr(init, "server_info", None) else "unknown"

            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            results["tools"] = names
            assert len(names) >= 20

            async def call(name, args=None):
                res = await session.call_tool(name, args or {})
                return _payload(res)

            # ---- doctor / list_runs ----
            d = await call("doctor")
            assert d["ok"] and "iverilog" in d["tools"] and "backends" in d
            lr = await call("list_runs", {"project_root": str(tmp_path)})
            assert lr["ok"] and isinstance(lr["runs"], list)

            # ---- run_project on a fresh copy ----
            proj = tmp_path / "counter_mcp"
            shutil.copytree(ROOT / "examples" / "counter", proj, ignore=shutil.ignore_patterns("runs"))
            rp = await call("run_project", {"project_dir": str(proj), "run_id": "mcp-e2e"})
            assert rp["ok"] is True and rp["run"]["status"] == "passed", rp
            assert rp["run"]["wave_file"] == "wave.vcd"
            rd = rp["run"]["run_dir"]

            rp2 = await call("run_project", {"project_dir": str(proj), "run_id": "mcp-e2e-2"})
            assert rp2["ok"] and rp2["run"]["run_dir"] != rd
            rd2 = rp2["run"]["run_dir"]

            # ---- open / info ----
            op = await call("open_run", {"run": rd})
            assert op["ok"] and op["current_run"] == rd
            info = await call("get_run_info")
            assert info["ok"] and info["run_id"] == "mcp-e2e" and info["status"] == "passed"
            assert info["wave"]["end"] == 171000 and info["wave"]["timescale"]["unit"] == "ps"
            assert info["wave"]["signal_count"] == 40
            assert info["exit_code"] == 0 and info["sources"] == ["rtl/counter.v", "tb/tb.v"]
            assert "tb.dut" in info["wave"]["scopes"]

            # ---- log ----
            log = await call("get_log", {"tail": 5})
            assert log["ok"] and len(log["lines"]) == 5 and log["total_lines"] >= 10
            assert log["uvm"]["is_uvm"] is False and log["errors"] == []
            sl = await call("search_log", {"pattern": "TEST PASSED", "context": 1})
            assert sl["ok"] and sl["total_matches"] == 1 and any("TEST PASSED" in l["text"] for l in sl["lines"])
            sl2 = await call("search_log", {"pattern": "/PASS/", "context": 0})
            assert sl2["ok"] and sl2["total_matches"] >= 3

            # ---- signals / hierarchy / source ----
            ss = await call("search_signals", {"query": "q_next", "limit": 10})
            assert ss["ok"] and {s["path"] for s in ss["signals"]} >= {"tb.dut.q_next"}
            hi = await call("get_hierarchy")
            assert hi["ok"] and any(s["path"] == "tb.dut" for s in hi["scopes"])
            src = await call("get_signal_source", {"signal": "tb.dut.q"})
            assert src["ok"] and src["src"]["file"] == "rtl/counter.v" and src["src"]["line"] == 16
            assert len(src["occurrences_in_file"]) >= 1
            src2 = await call("get_signal_source", {"signal": "q_small"})
            assert src2["ok"] and src2["src"]["file"] == "tb/tb.v"
            gs = await call("get_source", {"file": "rtl/counter.v", "start_line": 10, "end_line": 20})
            assert gs["ok"] and "output reg" in gs["text"] and "16:" in gs["text"]
            gsi = await call("get_source_index", {"file": "rtl/counter.v"})
            assert gsi["ok"] and gsi["engine"] in ("pyslang", "regex")
            qdecl = [t for t in gsi["tokens"] if t["text"] == "q" and t["line"] == 16]
            assert qdecl and len(qdecl[0]["targets"]) == 2

            # ---- waveform queries ----
            ch = await call("get_wave_changes", {"signals": ["tb.dut.q"], "start": 100000, "end": 120000})
            assert ch["ok"] and "tb.dut.q" in ch["series"] and ch["series"]["tb.dut.q"][0][1] == "00001000"
            sw = await call("sample_wave", {"signals": ["tb.dut.q", "tb.clk"], "times": [0, 100000, 171000]})
            assert sw["ok"] and sw["values"]["tb.dut.q"]["hex"] == ["0x00", "0x08", "0x02"]
            assert sw["values"]["tb.dut.q"]["dec"] == [0, 8, 2]
            va = await call("get_value_at", {"signals": ["tb.wrap"], "time": 115000})
            assert va["ok"] and va["values"]["tb.wrap"]["bits"] in ("0", "1")
            st = await call("get_wave_stats", {"signals": ["tb.dut.q"], "start": 0, "end": 171000})
            assert st["ok"] and st["stats"]["tb.dut.q"]["transitions"] == 13 and st["stats"]["tb.dut.q"]["max"] == 255
            ed = await call("get_edges", {"signal": "tb.clk", "kind": "rise"})
            assert ed["ok"] and len(ed["edges"]) == 17 and ed["edges"][0]["t"] == 5000
            ff = await call("find_first", {"signal": "tb.dut.q", "value": "8"})
            assert ff["ok"] and ff["found"] and ff["t"] == 95000 and ff["until"] == 105000
            ff2 = await call("find_first", {"signal": "tb.dut.q", "value": "0xfe"})
            assert ff2["ok"] and ff2["found"] and ff2["t"] == 105000
            ff3 = await call("find_first", {"signal": "tb.dut.q", "value": "255"})
            assert ff3["ok"] and ff3["found"]
            ff4 = await call("find_first", {"signal": "tb.dut.q", "value": "123", "start": 0, "end": 50000})
            assert ff4["ok"] and ff4["found"] is False
            ft = await call("find_transitions", {"start": 0, "end": 171000, "limit": 8})
            assert ft["ok"] and ft["signals"][0]["path"] == "tb.clk" and ft["signals"][0]["transitions"] == 34
            dt = await call("dump_wave_table", {"signals": ["tb.clk", "tb.dut.q"], "start": 0, "end": 100000, "step": 25000})
            assert dt["ok"] and dt["columns"] == ["t", "tb.clk", "tb.dut.q"] and len(dt["rows"]) == 5
            assert dt["rows"][0][0] == 0 and dt["rows"][-1][0] == 100000

            # error paths
            bad = await call("get_value_at", {"signals": ["no.such.signal"], "time": 0})
            assert bad["ok"] is True and bad["values"] == {} and bad["missing"] == ["no.such.signal"]
            bad2 = await call("search_signals", {"query": "zzz_does_not_exist"})
            assert bad2["ok"] and bad2["signals"] == []

            # ---- compare runs ----
            cmp_ = await call("compare_runs", {"run_a": rd, "run_b": rd2})
            assert cmp_["ok"] and cmp_["same_status"] is True and cmp_["differences"] == []

            # ---- viewer launch ----
            lv = await call("launch_viewer", {})
            assert lv["ok"] and lv["url"].startswith("http://127.0.0.1:")
            url = lv["url"].rstrip("/") + "/"

            def _fetch(u):
                with urllib.request.urlopen(u, timeout=10) as r:
                    return r.status, r.read()

            status, body = await asyncio.to_thread(_fetch, url + "api/session")
            assert status == 200 and json.loads(body)["run"]["run_id"] in ("mcp-e2e", "mcp-e2e-2")
            status, body = await asyncio.to_thread(_fetch, url + "api/signals?q=q_next")
            assert status == 200 and len(json.loads(body)["signals"]) >= 1

            # reuse same viewer
            lv2 = await call("launch_viewer", {})
            assert lv2["ok"] and lv2["reused"] is True and lv2["url"].rstrip("/") + "/" == url

            # ---- v0.18.0: open_project — one-call open (run + viewer) ----
            oj = await call("open_project", {"project_dir": str(proj), "run": True, "run_id": "mcp-open", "viewer": False})
            assert oj["ok"] and oj["status"] == "passed", oj
            assert oj["info"]["run_id"] == "mcp-open" and oj["info"]["wave"]["signal_count"] == 40
            assert "rtl/counter.v" in oj["sources"] and "tb/tb.v" in oj["sources"]
            opv = await call("open_project", {"project_dir": rd2, "run": False, "viewer": True})
            assert opv["ok"] and opv["info"]["run_id"] == "mcp-e2e-2", opv
            assert opv["viewer"]["url"].startswith("http://127.0.0.1:")
            vurl = opv["viewer"]["url"].rstrip("/") + "/"
            status, body = await asyncio.to_thread(_fetch, vurl + "api/session")
            assert status == 200 and json.loads(body)["run"]["run_id"] == "mcp-e2e-2"
            opbad = await call("open_project", {"project_dir": str(tmp_path / "no_such_project"), "viewer": False})
            assert opbad["ok"] is False and "error" in opbad

            # back to the first run
            await call("open_run", {"run": rd})
            info2 = await call("get_run_info")
            assert info2["run_id"] == "mcp-e2e"

            results["ok"] = True


def test_mcp_stdio_end_to_end(tmp_path):
    results = {}
    asyncio.run(_scenario(tmp_path, results))
    assert results.get("ok") is True
    assert results["server"] == "wavebridge"
    expected = {
        "list_runs", "run_project", "open_run", "get_run_info", "get_log", "search_log",
        "search_signals", "get_hierarchy", "get_signal_source", "get_source", "get_source_index",
        "get_wave_changes", "sample_wave", "get_value_at", "get_wave_stats", "get_edges",
        "find_first", "find_transitions", "dump_wave_table", "compare_runs", "launch_viewer", "doctor",
        "open_project",
    }
    assert expected.issubset(set(results["tools"]))
