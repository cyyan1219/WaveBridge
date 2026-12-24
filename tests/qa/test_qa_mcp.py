"""QA: MCP server error paths, bounds and schema via the official stdio client."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from conftest import COUNTER_SRC, ROOT
from qa_helpers import make_run_dir

mcp_client = pytest.importorskip("mcp.client.stdio")
ClientSession = pytest.importorskip("mcp.client.session").ClientSession

SRC = ROOT / "src"


def _texts(result):
    return " | ".join(getattr(it, "text", "") for it in (result.content or []))


def _json_or_none(result):
    try:
        return json.loads(_texts(result))
    except Exception:
        return None


async def _run_scenario(tmp_path, state):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.pop("WAVEBRIDGE_RUN_DIR", None)
    # isolated MCP state file so the test never depends on the user's current run
    env["HOME"] = str(tmp_path / "home")
    env["USERPROFILE"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir(exist_ok=True)

    params = mcp_client.StdioServerParameters(
        command=sys.executable, args=["-m", "wavebridge", "mcp", "--run-dir", str(COUNTER_SRC / "runs" / "demo")]
        if (COUNTER_SRC / "runs" / "demo" / "run.json").exists()
        else ["-m", "wavebridge", "mcp"],
        env=env, cwd=str(ROOT),
    )
    async with mcp_client.stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            state["server"] = init.server_info.name if getattr(init, "server_info", None) else None
            tools = (await session.list_tools()).tools
            state["tool_count"] = len(tools)
            state["tools"] = sorted(t.name for t in tools)

            async def call(name, args=None):
                res = await session.call_tool(name, args or {})
                raw = _texts(res)
                parsed = _json_or_none(res)
                return res, parsed, raw

            # ---- tools/list: every inputSchema is a JSON-serialisable object schema ----
            bad = []
            for t in tools:
                sch = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
                try:
                    json.dumps(sch, ensure_ascii=False)
                except Exception as e:  # noqa: BLE001
                    bad.append((t.name, "not-serialisable", repr(e)))
                    continue
                if not isinstance(sch, dict) or sch.get("type") != "object":
                    bad.append((t.name, "not-object", str(sch)[:80]))
            state["bad_schemas"] = bad

            # ---- unknown run: clear error, no hang / traceback text ----
            for tool, args in (("get_run_info", {"run": "no-such-run-qa"}), ("open_run", {"run": "no-such-run-qa"})):
                res, parsed, raw = await call(tool, args)
                state[f"{tool}_unknown"] = raw[:300]

            # ---- synthetic no-wave and corrupt-wave runs ----
            nw = make_run_dir(tmp_path, None, run_id="qa-mcp-nowave", wave_file=None, waveform=None)
            bw = make_run_dir(tmp_path, "$timescale 1ns $end\n$scope module tb $end\n", run_id="qa-mcp-badwave")
            state["nw"] = str(nw)
            state["bw"] = str(bw)

            res, parsed, raw = await call("get_run_info", {"run": str(nw)})
            state["info_nowave"] = parsed or raw[:300]
            res, parsed, raw = await call("get_run_info", {"run": str(bw)})
            state["info_badwave"] = parsed or raw[:300]
            for tool, args in (
                ("search_signals", {"run": str(nw)}),
                ("get_hierarchy", {"run": str(nw)}),
                ("get_value_at", {"run": str(nw), "signals": ["!"], "time": 0}),
                ("sample_wave", {"run": str(nw), "signals": ["!"], "times": [0]}),
                ("get_edges", {"run": str(bw), "signal": "!"}),
                ("get_wave_stats", {"run": str(nw)}),
            ):
                res, parsed, raw = await call(tool, args)
                state[f"nowave_{tool}"] = (parsed if parsed is not None else raw[:260])

            # ---- missing / unknown signal ----
            res, parsed, raw = await call("get_signal_source", {"signal": "no.such.signal"})
            state["sigsrc_missing"] = parsed if parsed is not None else raw[:260]
            res, parsed, raw = await call("get_edges", {"signal": "no.such.signal"})
            state["edges_missing"] = parsed if parsed is not None else raw[:260]
            res, parsed, raw = await call("get_wave_changes", {"signals": ["nope", "also-nope"]})
            state["changes_missing"] = parsed if parsed is not None else raw[:260]
            res, parsed, raw = await call("get_value_at", {"signals": ["nope"], "time": 0})
            state["value_missing"] = parsed if parsed is not None else raw[:260]

            # ---- get_log tail semantics ----
            for tail in (0, 1, -1, -100, 5):
                res, parsed, raw = await call("get_log", {"tail": tail})
                state[f"log_tail_{tail}"] = (parsed if parsed is not None else raw[:260])

            # ---- find_first validation ----
            for val in ("", "-1", "-128", "255", "256", "-129", "999999999999999999999999", "0x", "0x100", "0b10", "zzzzzzzzz", "1xz"):
                res, parsed, raw = await call("find_first", {"signal": "tb.dut.q", "value": val})
                state[f"ff_{val}"] = parsed if parsed is not None else raw[:200]

            # ---- dump_wave_table bounds ----
            for extra in (
                {"step": 25000, "max_rows": 5},
                {"max_rows": 3},
                {"max_rows": 4},
                {"step": 0, "max_rows": 3},
                {"step": -10, "max_rows": 3},
                {"max_rows": 0},
                {"max_rows": 1},
                {"max_rows": -5},
                {"max_rows": 3, "step": 60000},
                {"max_rows": 6, "step": 60000},
                {"max_rows": 3, "step": 10000},
                {"format": "weird", "max_rows": 2},
                {"format": "bin", "max_rows": 2, "step": 100000},
                {"format": "dec", "max_rows": 2, "step": 100000},
            ):
                res, parsed, raw = await call("dump_wave_table", {"signals": ["tb.dut.q"], "start": 0, "end": 100000, **extra})
                state["dwt_" + json.dumps(extra)] = parsed if parsed is not None else raw[:220]

            # ---- get_edges / search_log bounds ----
            res, parsed, raw = await call("get_edges", {"signal": "tb.clk", "kind": "bogus"})
            state["edges_badkind"] = parsed if parsed is not None else raw[:220]
            res, parsed, raw = await call("get_edges", {"signal": "tb.clk", "max_events": 0})
            state["edges_max0"] = parsed if parsed is not None else raw[:220]
            res, parsed, raw = await call("search_log", {"pattern": "/[/"})
            state["search_badregex"] = parsed if parsed is not None else raw[:220]
            res, parsed, raw = await call("search_log", {"pattern": "PASS", "context": -5, "max_matches": 0})
            state["search_badctx"] = parsed if parsed is not None else raw[:220]
            res, parsed, raw = await call("search_log", {"pattern": "x", "context": 999, "max_matches": 99999})
            state["search_bigctx"] = parsed if parsed is not None else raw[:220]

            # ---- compare_runs ----
            demo = str(COUNTER_SRC / "runs" / "demo")
            if not Path(demo, "run.json").exists():
                demo = None
            if demo:
                res, parsed, raw = await call("compare_runs", {"run_a": demo, "run_b": demo})
                state["compare_same"] = parsed if parsed is not None else raw[:220]
                res, parsed, raw = await call("compare_runs", {"run_a": demo, "run_b": "nope-xyz"})
                state["compare_missing"] = parsed if parsed is not None else raw[:260]

            # ---- run_project errors ----
            missing = tmp_path / "no-such-project"
            res, parsed, raw = await call("run_project", {"project_dir": str(missing)})
            state["run_missing"] = parsed if parsed is not None else raw[:260]
            state["run_missing_created_dir"] = missing.exists()
            badproj = tmp_path / "badbackend_proj"
            badproj.mkdir(exist_ok=True)
            (badproj / "tb.v").write_text("module tb; initial $finish; endmodule\n", encoding="utf-8")
            res, parsed, raw = await call("run_project", {"project_dir": str(badproj), "backend": "nope"})
            state["run_badbackend"] = parsed if parsed is not None else raw[:260]
            state["run_badbackend_runs"] = list(badproj.glob("runs/*"))

            # ---- source tools ----
            res, parsed, raw = await call("get_source", {"file": "../README.md"})
            state["source_traversal"] = parsed if parsed is not None else raw[:220]
            res, parsed, raw = await call("get_source_index", {"file": "nope.sv"})
            state["srcidx_missing"] = parsed if parsed is not None else raw[:220]

            # ---- launch_viewer twice -> reuse ----
            res, parsed, raw = await call("launch_viewer", {})
            state["viewer1"] = parsed if parsed is not None else raw[:260]
            res, parsed, raw = await call("launch_viewer", {})
            state["viewer2"] = parsed if parsed is not None else raw[:260]
            res, parsed, raw = await call("launch_viewer", {"port": 0})
            state["viewer3"] = parsed if parsed is not None else raw[:260]
            state["ok"] = True


@pytest.fixture(scope="module")
def mcp_state(qa_tmp):
    state = {}
    asyncio.run(_run_scenario(qa_tmp, state))
    return state


def test_mcp_tools_list_and_schemas(mcp_state):
    assert mcp_state.get("ok") is True
    assert mcp_state["server"] == "wavebridge"
    assert mcp_state["tool_count"] == 22
    expected = {
        "list_runs", "run_project", "open_run", "get_run_info", "get_log", "search_log",
        "search_signals", "get_hierarchy", "get_signal_source", "get_source", "get_source_index",
        "get_wave_changes", "sample_wave", "get_value_at", "get_wave_stats", "get_edges",
        "find_first", "find_transitions", "dump_wave_table", "compare_runs", "launch_viewer", "doctor",
    }
    assert expected <= set(mcp_state["tools"])
    assert mcp_state["bad_schemas"] == [], mcp_state["bad_schemas"]


def test_mcp_unknown_run_returns_clear_error(mcp_state):
    for key in ("get_run_info_unknown", "open_run_unknown"):
        raw = mcp_state[key]
        assert "找不到 run" in raw and "no-such-run-qa" in raw and "Traceback" not in raw, raw
        assert "可用 run 列表见 list_runs" in raw


def test_mcp_nowave_and_corrupt_wave_behaviour(mcp_state):
    info = mcp_state["info_nowave"]
    assert info["ok"] is True and info["wave"] is None if "wave" in info else info["ok"] is True
    assert info.get("wave_error")
    bad = mcp_state["info_badwave"]
    assert bad["ok"] is True and bad.get("wave") is None and "enddefinitions" in (bad.get("wave_error") or "")
    for tool in ("search_signals", "get_hierarchy", "get_value_at", "sample_wave", "get_edges", "get_wave_stats"):
        v = mcp_state[f"nowave_{tool}"]
        if isinstance(v, dict):
            assert v.get("ok") is False and v.get("error"), (tool, v)
            assert "没有可用波形" in v["error"] or "波形" in v["error"]
        else:
            assert "没有可用波形" in v or "波形" in v, (tool, v)


def test_mcp_missing_signal_responses_are_clear(mcp_state):
    v = mcp_state["sigsrc_missing"]
    assert v["ok"] is False and "signal not found" in v["error"] and isinstance(v.get("suggestions"), list)
    v = mcp_state["edges_missing"]
    assert v["ok"] is False and "signal not found" in v["error"]
    v = mcp_state["changes_missing"]
    assert v["ok"] is False and v["error"] == "no valid signals" and v["missing"] == ["nope", "also-nope"]
    assert "suggestions" in v and set(v["suggestions"]) == {"nope", "also-nope"}
    v = mcp_state["value_missing"]
    assert v["ok"] is True and v["values"] == {} and v["missing"] == ["nope"]


def test_mcp_get_log_tail_semantics(mcp_state):
    assert mcp_state["log_tail_0"]["ok"] is True and mcp_state["log_tail_0"]["lines"] == []
    assert mcp_state["log_tail_0"]["total_lines"] >= 10
    assert mcp_state["log_tail_1"]["ok"] is True and len(mcp_state["log_tail_1"]["lines"]) == 1
    assert len(mcp_state["log_tail_5"]["lines"]) == 5
    # negative tail: structured error, not all lines (QA-10)
    for k in ("log_tail_-1", "log_tail_-100"):
        v = mcp_state[k]
        assert isinstance(v, dict) and v.get("ok") is False and "tail" in v.get("error", ""), v
        assert "lines" not in v or not v.get("lines")


def test_mcp_find_first_validation(mcp_state):
    ok = mcp_state["ff_255"]
    assert ok["ok"] is True and ok["found"] is True and ok["target_bits"] == "11111111"
    # signed two's complement is accepted for 8-bit q: -1 -> 11111111, -128 -> 10000000
    assert mcp_state["ff_-1"]["ok"] is True and mcp_state["ff_-1"].get("target_bits") == "11111111"
    assert mcp_state["ff_-128"]["ok"] is True and mcp_state["ff_-128"].get("target_bits") == "10000000"
    for k in ("ff_256", "ff_-129", "ff_999999999999999999999999", "ff_0x", "ff_0x100", "ff_0b10", "ff_zzzzzzzzz"):
        v = mcp_state[k]
        assert isinstance(v, dict) and v.get("ok") is False and v.get("error"), (k, v)
    # empty value must not silently match the zero value
    v = mcp_state["ff_"]
    assert v.get("ok") is False or v.get("found") is False, v
    # binary with x/z is allowed (4-state pattern, right-aligned)
    v = mcp_state["ff_1xz"]
    assert v["ok"] is True and v["target_bits"] == "000001xz" and v["found"] is False


def test_mcp_dump_wave_table_bounds(mcp_state):
    good = mcp_state["dwt_" + json.dumps({"step": 25000, "max_rows": 5})]
    assert good["ok"] is True and [r[0] for r in good["rows"]] == [0, 25000, 50000, 75000, 100000]
    # step <= 0 -> structured error
    for extra in ({"step": 0, "max_rows": 3}, {"step": -10, "max_rows": 3}):
        v = mcp_state["dwt_" + json.dumps(extra)]
        assert v.get("ok") is False and "step" in (v.get("error") or ""), v
    # max_rows < 2 -> error (no silent 1-row table)
    for mr in (0, 1, -5):
        v = mcp_state["dwt_" + json.dumps({"max_rows": mr})]
        assert v.get("ok") is False and "max_rows" in (v.get("error") or ""), (mr, v)
    # auto step uses ceil: 100000/2 -> 50000 -> [0, 50000, 100000]; 100000/3 -> 33334 -> 4 grid pts
    # truncated to max_rows=4, with the last sample aligned to `end`
    v = mcp_state["dwt_" + json.dumps({"max_rows": 3})]
    assert v["ok"] is True and v["step"] == 50000 and [r[0] for r in v["rows"]] == [0, 50000, 100000], v
    # QA-24 fixed: auto step ceil(100000/3)=33334 -> grid 0,33334,66668 and `end` is appended
    v = mcp_state["dwt_" + json.dumps({"max_rows": 4})]
    assert v["ok"] is True and [r[0] for r in v["rows"]] == [0, 33334, 66668, 100000], v["rows"]
    # explicit step smaller than span: grid points only (end not forced in when max_rows isn't reached)
    v = mcp_state["dwt_" + json.dumps({"max_rows": 6, "step": 60000})]
    assert v["ok"] is True and [r[0] for r in v["rows"]] == [0, 60000], v["rows"]
    # explicit step that would exceed max_rows: plain truncation to max_rows, end alignment is
    # only applied for auto step (documented; use sample_wave / smaller step to reach the end)
    v = mcp_state["dwt_" + json.dumps({"max_rows": 3, "step": 10000})]
    assert v["ok"] is True and [r[0] for r in v["rows"]] == [0, 10000, 20000], v["rows"]
    # fewer rows than max_rows -> exactly the grid points
    v = mcp_state["dwt_" + json.dumps({"format": "bin", "max_rows": 2, "step": 100000})]
    assert v["ok"] is True and [r[0] for r in v["rows"]] == [0, 100000]
    # counter q at t=0 is 0x00; at t=100000 it is 0x08 (100000/5000 == 20 posedges -> wraps at 16)
    assert v["rows"][0][1] == "00000000" and v["rows"][1][1] == "00001000"
    # unknown format -> structured error (no silent hex fallback)
    v = mcp_state["dwt_" + json.dumps({"format": "weird", "max_rows": 2})]
    assert v.get("ok") is False and "format" in (v.get("error") or ""), v


def test_mcp_edges_and_search_log_bounds(mcp_state):
    v = mcp_state["edges_badkind"]
    assert v.get("ok") is False and "kind" in (v.get("error") or ""), v
    v = mcp_state["edges_max0"]
    assert v["ok"] is True and v["count"] == 1 and len(v["edges"]) == 1   # clamped to >= 1
    v = mcp_state["search_badregex"]
    assert v["ok"] is False and "invalid regex" in v["error"]
    v = mcp_state["search_badctx"]
    assert v["ok"] is True and v["total_matches"] >= 1 and isinstance(v["lines"], list)
    assert len(v["lines"]) <= 600   # max_matches/context are clamped, no unbounded dump
    v2 = mcp_state["search_bigctx"]
    assert v2["ok"] is True and len(v2["lines"]) <= 600


def test_mcp_compare_runs_same_run(mcp_state):
    if "compare_same" not in mcp_state:
        pytest.skip("examples/counter/runs/demo not present")
    v = mcp_state["compare_same"]
    assert v["ok"] is True and v["same_status"] is True and v["differences"] == []
    assert v["a"]["run_id"] == v["b"]["run_id"] and v["a"]["status"] == v["b"]["status"]
    m = mcp_state["compare_missing"]
    # missing run is surfaced by the SDK as a tool error message (not a JSON payload)
    assert isinstance(m, str) and "找不到 run" in m and "nope-xyz" in m and "Traceback" not in m


def test_mcp_run_project_errors_are_clean(mcp_state):
    v = mcp_state["run_missing"]
    assert v["ok"] is False and "不存在" in v["error"], v
    assert mcp_state["run_missing_created_dir"] is False
    v = mcp_state["run_badbackend"]
    assert v["ok"] is False and "backend" in v["error"] and "Traceback" not in v["error"], v
    assert mcp_state["run_badbackend_runs"] == [], "config error must not create a run dir"


def test_mcp_source_traversal_and_missing_index(mcp_state):
    v = mcp_state["source_traversal"]
    assert v["ok"] is False and "not allowed" in v["error"] and "available" in v
    v = mcp_state["srcidx_missing"]
    assert v["ok"] is False and "nope.sv" in v["error"]


def test_mcp_launch_viewer_reuses_existing_server(mcp_state):
    v1, v2, v3 = mcp_state["viewer1"], mcp_state["viewer2"], mcp_state["viewer3"]
    assert v1["ok"] is True and v1["url"].startswith("http://127.0.0.1:") and v1["reused"] is False
    assert v2["ok"] is True and v2["reused"] is True and v2["url"] == v1["url"]
    # explicit port=0 request while a viewer is already running for the same run -> still reused
    assert v3["ok"] is True and v3["reused"] is True and v3["url"] == v1["url"]


def test_dump_wave_table_auto_step_always_reaches_end(mcp_state):
    v = mcp_state["dwt_" + json.dumps({"max_rows": 4})]
    assert v["ok"] is True
    assert v["rows"][-1][0] == 100000, v["rows"]
    assert len(v["rows"]) <= 4
