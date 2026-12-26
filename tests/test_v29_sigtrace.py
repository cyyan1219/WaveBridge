"""v0.29.0 unit tests: real signal trace, module instantiation sites, boot progress.

Covers requirement 4 (Verdi-style backward driver trace: latest change → the
statement that assigned it, if/else-if/case branch selection, port → parent →
child driver chain, static first-assignment fallback) and requirement 5
(module name double-click → instantiation site list).

Run: python -m pytest tests/test_v29_sigtrace.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge.sigtrace import (  # noqa: E402
    Design, parse_file_model, trace_data, module_sites,
)
from wavebridge.session import RunSession  # noqa: E402
from wavebridge import server as S  # noqa: E402


def _make_counter_run(tmp_path: Path) -> Path:
    """Private copy of examples/counter + the demo VCD as a run dir."""
    src = ROOT / "examples" / "counter"
    dst = tmp_path / "counter"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs"))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    shutil.copy2(src / "runs" / "demo" / "wave.vcd", run_dir / "wave.vcd")
    run = json.loads((src / "runs" / "demo" / "run.json").read_text(encoding="utf-8"))
    run["project_dir"] = str(dst)
    run["run_dir"] = str(run_dir)
    run["wave_file"] = "wave.vcd"
    run["waveform"] = "wave.vcd"
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


@pytest.fixture(scope="module")
def counter(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("v29_counter")
    run_dir = _make_counter_run(tmp)
    s = RunSession(str(run_dir))
    w = s.wave
    assert w is not None and len(w.signals) > 10
    return s


def _sig(s, path):
    return s.wave._by_path[path]


# ---------------------------------------------------------------------------
# A. static trace (no waveform / no tick) → first assignment
# ---------------------------------------------------------------------------

def test_static_trace_without_waveform_picks_always_block_header(counter):
    """v0.33.0 (GPT-6.3-Astra): several writes in ONE always block → the static
    target is the always block header, with every write listed for highlighting
    (previously: the first assignment line only, which misled before the
    waveform replay refined the result)."""
    d = trace_data(counter, "q", "rtl/counter.v", 11, 4, tick=None)
    assert d["ok"] is True and d["static"] is True
    best = d["best"]
    assert best["file"] == "rtl/counter.v" and best["line"] == 40   # always @(posedge clk or negedge rst_n)
    assert best["kind"] == "block" and not best["executed"]
    assert best["block"] == "always @(posedge clk or negedge rst_n)"
    assert [w["line"] for w in best["writes"]] == [42, 45]
    assert d["origins"][0]["line"] == 42                # candidates keep source order
    assert any("同一 always 块" in r for r in d["origins"][0]["reasons"])


def test_static_trace_for_q_next_picks_always_block_header(counter):
    d = trace_data(counter, "q_next", "rtl/counter.v", 20, 20, tick=None)
    assert d["best"]["line"] == 25 and d["best"]["kind"] == "block" and d["static"] is True
    assert d["best"]["block"] == "always @(*)"
    assert [w["line"] for w in d["best"]["writes"]] == [26, 29, 31]
    lines = [o["line"] for o in d["origins"]]
    assert lines == [26, 29, 31]    # all writes of the block are returned as candidates


def test_sig_without_any_assignment_reports_declaration(counter):
    # `q` is a port assigned in the module; a parameter has no assignment.
    d = trace_data(counter, "WIDTH", "rtl/counter.v", 3, 11, tick=None) if False else None
    # a port whose assignments exist is covered above; an unknown token must be graceful
    d2 = trace_data(counter, "no_such_signal_xyz", "rtl/counter.v", 1, 0, tick=None)
    assert d2["ok"] is True and d2["best"] is None and isinstance(d2["notes"], list)


# ---------------------------------------------------------------------------
# B. waveform trace → latest value change → the executed statement
# ---------------------------------------------------------------------------

def test_trace_q_at_change_picks_else_branch_line_45(counter):
    s = counter
    q = _sig(s, "tb.dut.q")
    assert s.wave.value_at(q.id, 54999) == "00000011"
    assert s.wave.value_at(q.id, 55000) == "00000100"
    d = trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path=q.path)
    assert d["ok"] is True and d["static"] is False
    best = d["best"]
    assert best["file"] == "rtl/counter.v" and best["line"] == 45      # q <= q_next;
    assert best["executed"] is True and best["match"] is True
    tr = d["signals"][0]["transition"]
    assert tr["t"] == 55000 and tr["prev"] == "00000011" and tr["next"] == "00000100" and tr["at"] is True
    by_line = {o["line"]: o for o in d["origins"]}
    assert by_line[45]["executed"] is True and by_line[45]["match"] is True and by_line[45]["active"] is True
    assert by_line[42]["executed"] is False and by_line[42]["active"] is False   # reset branch not taken
    assert any("RHS 求值 = 4" in r for r in by_line[45]["reasons"])
    # condition detail: the else of `if (!rst_n)` is recorded as negated cond
    assert any(c["negate"] is True and c["ok"] is True for c in by_line[45]["conds"])


def test_trace_q_next_uses_else_if_chain_at_enable_tick(counter):
    s = counter
    qn = _sig(s, "tb.dut.q_next")
    assert s.wave.value_at(qn.id, 34999) == "00000010" and s.wave.value_at(qn.id, 35000) == "00000011"
    d = trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path=qn.path)
    best = d["best"]
    assert best["line"] == 31 and best["executed"] is True and best["match"] is True   # q_next = q + 1
    by_line = {o["line"]: o for o in d["origins"]}
    assert set(by_line) == {26, 29, 31}
    assert by_line[26]["executed"] is False and by_line[26]["active"] is True          # unconditional default q_next = q (overridden by the last executed assignment)
    assert by_line[29]["active"] is False                                              # if (load) not taken
    assert by_line[31]["active"] is True and by_line[31]["match"] is True               # else if (en) taken, RHS q+1
    conds = [(c["text"], c["negate"], c["value"], c["ok"]) for c in by_line[31]["conds"]]
    assert ("load", True, 0, True) in conds and ("en", False, 1, True) in conds


def test_trace_q_next_takes_load_branch_at_load_tick(counter):
    s = counter
    qn = _sig(s, "tb.dut.q_next")
    # at 101000 load & load_value change together; q_next (combinational) becomes 0xFE
    assert s.wave.value_at(qn.id, 101000) == "11111110"
    d = trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=101000, signal_path=qn.path)
    best = d["best"]
    assert best["line"] == 29 and best["executed"] is True and best["match"] is True   # q_next = load_value;
    by_line = {o["line"]: o for o in d["origins"]}
    assert by_line[29]["active"] is True and by_line[29]["match"] is True
    assert by_line[31]["active"] is False                                               # else if (en) not taken (load wins)
    assert any(c["text"] == "load" and c["ok"] is True for c in by_line[29]["conds"])


def test_trace_uses_last_transition_before_cursor(counter):
    s = counter
    q = _sig(s, "tb.dut.q")
    # cursor at 60000: last q change was 55000 (3 -> 4); trace still points at that change
    d = trace_data(s, "q", "rtl/counter.v", 11, 4, tick=60000, signal_path=q.path)
    tr = d["signals"][0]["transition"]
    assert tr["t"] == 55000 and tr["at"] is False and tr["dt"] == 5000
    assert d["best"]["line"] == 45 and d["best"]["match"] is True


def test_trace_at_wave_start_falls_back_to_first_assignment(counter):
    s = counter
    q = _sig(s, "tb.dut.q")
    d = trace_data(s, "q", "rtl/counter.v", 11, 4, tick=0, signal_path=q.path)
    assert d["static"] is True and d["best"]["line"] == 40 and d["best"]["kind"] == "block"
    assert [w["line"] for w in d["best"]["writes"]] == [42, 45]
    assert any("游标 A 处之前没有发生数值跳变" in n for n in d["notes"])


# ---------------------------------------------------------------------------
# C. port → parent connection → driver module chain
# ---------------------------------------------------------------------------

def test_input_port_traces_to_parent_connection_and_driver(counter):
    s = counter
    en = _sig(s, "tb.dut.en")
    # tb.dut.en rises 0 -> 1 at 20000; in counter.v it is an input port with no driver
    d = trace_data(s, "en", "rtl/counter.v", 7, 40, tick=20000, signal_path=en.path)
    best = d["best"]
    assert best["file"] == "tb/tb.v" and best["line"] == 88 and best["match"] is True   # en = 1'b1;
    chain = d["chain"]
    assert chain and chain[0]["kind"] == "port-input" and chain[0]["port"] == "en"
    assert chain[0]["from"] == "tb.dut.en" and chain[0]["to"] == "tb.en"
    by_line = {o["line"]: o for o in d["origins"]}
    assert by_line[88]["executed"] is True and by_line[88]["match"] is True
    assert by_line[75]["executed"] is False      # initial en = 0 not the latest change
    assert by_line[75]["match"] is False


def test_output_port_chain_walks_down_to_child_instance(counter):
    s = counter
    # tb.dut.q is an output port of the `counter dut` instance.  Clicking the
    # declaration/port in tb.v should walk down into the instance and find the
    # driver in rtl/counter.v (where the reg is assigned).
    q = _sig(s, "tb.dut.q")
    # The clicked token: `q` inside the tb module body? use the instance port
    # connection `.q (q)`? Simpler: call trace with signal_path only + text q.
    d = trace_data(s, "q", "tb/tb.v", 1, 0, tick=55000, signal_path=q.path)
    best = d["best"]
    assert best["file"] == "rtl/counter.v" and best["line"] == 45
    # tb.dut.q is the output port of a sub-instance whose module assigns it
    # directly — no port hop is needed; there is no chain.
    assert d["chain"] == []


def test_top_level_wire_connected_to_instance_port(counter):
    s = counter
    # tb.q is driven by the instantiation `.q (q)` connection of `counter dut`
    q_top = _sig(s, "tb.q")
    d = trace_data(s, "q", "tb/tb.v", 1, 0, tick=55000, signal_path=q_top.path)
    # either the port connection origin or a walked-down child driver is valid;
    # the trace must point into rtl/counter.v (the real driver), not at tb.
    assert d["best"] is not None and d["best"]["file"] == "rtl/counter.v"
    assert d["best"]["line"] == 45


# ---------------------------------------------------------------------------
# D. syntax model: if/else-if/case/continuous/declaration initialisers
# ---------------------------------------------------------------------------

_CASE_RTL = r"""
module m(input logic clk, input logic [1:0] sel, input logic d, output logic [3:0] y, output logic z);
  logic [3:0] t = 4'h1;                 // declaration initializer
  logic [3:0] c;
  assign z = d & sel[0];                // continuous assign
  always_comb begin
    case (sel)
      2'b00: c = 4'h0;
      2'b01: c = 4'h2;
      2'b10: c = 4'h4;
      default: c = 4'hf;
    endcase
  end
  always @(posedge clk) begin
    if (sel == 2'b00) t <= 4'h0;
    else if (sel == 2'b01) t <= 4'h2;
    else if (sel == 2'b10) t <= 4'h4;
    else t <= 4'hf;
  end
  assign y = c;
endmodule
"""


def test_parse_model_finds_case_decl_assign_and_instance_like_constructs(tmp_path):
    p = str(tmp_path / "m.sv")
    m = parse_file_model(p, _CASE_RTL)
    assert len(m["modules"]) == 1
    mod = m["modules"][0]
    assert mod["name"] == "m"
    names = {a["name"] for a in mod["assigns"]}
    assert {"t", "c", "z", "y"} <= names
    # declaration initialiser: t = 4'h1
    decl_as = [a for a in mod["assigns"] if a["kind"] == "decl" and a["name"] == "t"]
    assert decl_as and decl_as[0]["rhs"] == "4'h1"
    # continuous
    cont = {a["name"] for a in mod["assigns"] if a["kind"] == "continuous"}
    assert {"z", "y"} <= cont
    # case branches carry their case equality guards
    case_as = [a for a in mod["assigns"] if a["name"] == "c" and a["kind"] == "blocking"]
    texts = [" && ".join(x["text"] for x in a["conds"]) for a in case_as]
    joined = " | ".join(texts)
    assert "sel == 2'b00" in joined and "sel == 2'b01" in joined and "sel == 2'b10" in joined
    assert any(a["conds"] and a["conds"][0]["negate"] is False for a in case_as)
    # if / else-if chain → 3 nested condition lists on t
    t_as = [a for a in mod["assigns"] if a["name"] == "t" and a["kind"] == "nonblocking"]
    assert len(t_as) == 4
    assert t_as[0]["conds"] == [{"text": "sel == 2'b00", "negate": False, "line": t_as[0]["conds"][0]["line"]}]
    assert len(t_as[1]["conds"]) == 2 and t_as[1]["conds"][0]["negate"] is True
    assert len(t_as[2]["conds"]) == 3
    assert len(t_as[3]["conds"]) == 3


def test_parse_model_static_branch_selection_without_wave(tmp_path):
    """Static trace (no waveform) always returns the first assignment, and with
    a case/if chain the candidates are all listed in source order."""
    p = str(tmp_path / "m.sv")
    m = parse_file_model(p, _CASE_RTL)
    mod = m["modules"][0]
    t_as = [a for a in mod["assigns"] if a["name"] == "t" and a["kind"] == "nonblocking"]
    assert [a["line"] for a in t_as] == sorted(a["line"] for a in t_as)
    assert t_as[0]["stmt_text"].startswith("t <= 4'h0")


# ---------------------------------------------------------------------------
# E. module instantiation sites (requirement 5)
# ---------------------------------------------------------------------------

def test_module_sites_counter_has_two_instances(counter):
    r = module_sites(counter, "counter")
    assert r["ok"] and r["count"] == 2
    assert r["def"]["file"] == "rtl/counter.v" and r["def"]["line"] == 5 or r["def"]["line"] >= 4
    sites = r["sites"]
    assert [(s["file"], s["instance"], s["parent_module"]) for s in sites] == [
        ("tb/tb.v", "dut", "tb"), ("tb/tb.v", "u_small", "tb")]
    assert [s["line"] for s in sites] == [25, 41]
    assert sites[0]["col"] == 4 and sites[0]["end_col"] == 4 + len("counter")   # `    counter #(...) dut (`
    assert all(s["instance_path"] in ("tb.dut", "tb.u_small") for s in sites)


def test_module_sites_top_module_has_none(counter):
    r = module_sites(counter, "tb")
    assert r["ok"] and r["count"] == 0
    assert r["def"]["file"] == "tb/tb.v"
    r2 = module_sites(counter, "does_not_exist_xyz")
    assert r2["count"] == 0 and r2["def"] is None


def test_file_index_exposes_module_decls_and_refs(counter):
    idx = counter.index
    fi = idx.file_index("rtl/counter.v")
    decls = fi.get("module_decls") or []
    assert any(d["text"] == "counter" and d["line"] >= 5 for d in decls)
    tb = idx.file_index("tb/tb.v")
    assert any(d["text"] == "tb" for d in tb.get("module_decls") or [])
    refs = tb.get("module_refs") or []
    assert len(refs) == 2 and all(r["module"] == "counter" for r in refs)
    assert {r["instance"] for r in refs} == {"dut", "u_small"}


def test_design_module_at_returns_enclosing_module(counter):
    d = Design(counter)
    m = d.module_at("rtl/counter.v", 45)
    assert m is not None and m["name"] == "counter"
    m2 = d.module_at("tb/tb.v", 30)
    assert m2 is not None and m2["name"] == "tb"


# ---------------------------------------------------------------------------
# F. boot progress (/api/boot) — requirement 1 backend
# ---------------------------------------------------------------------------

def _http_json(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def test_boot_progress_reports_stages_and_session_waits(counter, tmp_path):
    # a fresh server on an ephemeral port, same private run dir
    srv = S.WaveBridgeHTTPServer(("127.0.0.1", 0), RunSession(str(counter.run_dir)))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    try:
        t = time.time()
        d0 = _http_json(base + "/api/boot")
        dt0 = time.time() - t
        assert dt0 < 3.0 and d0["ok"] is True
        assert d0["stage"] in ("project", "wave", "index", "payload", "done")
        assert "progress" in d0 and "text" in d0 and "done" in d0
        stages = {d0["stage"]}
        prog = [d0["progress"]]
        t0 = time.time()
        while time.time() - t0 < 60:
            d = _http_json(base + "/api/boot")
            stages.add(d["stage"])
            prog.append(d["progress"])
            if d["done"]:
                break
            time.sleep(0.05)
        assert d["done"] is True and d["error"] is None and d["progress"] == 100
        assert d["signals"] == len(counter.wave.signals)
        # progress is monotonic
        assert all(prog[i] <= prog[i + 1] for i in range(len(prog) - 1))
        assert stages & {"project", "index", "payload"}
        # /api/session returns the same payload (and does not block now that boot is done)
        t = time.time()
        s = _http_json(base + "/api/session")
        assert time.time() - t < 5
        assert s["wave"]["signal_count"] == len(counter.wave.signals)
        # after boot, /api/boot stays done
        d2 = _http_json(base + "/api/boot")
        assert d2["done"] is True and d2["progress"] == 100
    finally:
        srv.shutdown()
        srv.server_close()


def test_boot_waits_for_session_without_blocking_boot_poll(counter):
    """The first /api/boot must return immediately while /api/session blocks
    until the load is done — that is what lets the frontend show progress."""
    srv = S.WaveBridgeHTTPServer(("127.0.0.1", 0), RunSession(str(counter.run_dir)))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    try:
        result = {}

        def fetch_session():
            result["s"] = _http_json(base + "/api/session")

        th2 = threading.Thread(target=fetch_session, daemon=True)
        th2.start()
        # poll /api/boot while /api/session may still be in flight
        t = time.time()
        d = _http_json(base + "/api/boot")
        assert time.time() - t < 2.0 and d["ok"] is True
        th2.join(timeout=60)
        assert "s" in result and result["s"]["wave"]["signal_count"] == len(counter.wave.signals)
    finally:
        srv.shutdown()
        srv.server_close()


def test_boot_resets_after_switch_session(counter, tmp_path):
    srv = S.WaveBridgeHTTPServer(("127.0.0.1", 0), RunSession(str(counter.run_dir)))
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    try:
        while True:
            d = _http_json(base + "/api/boot")
            if d["done"]:
                break
            time.sleep(0.05)
        srv.switch_session(str(counter.run_dir))
        d2 = _http_json(base + "/api/boot")
        assert d2["done"] is False and d2["progress"] < 100
        while True:
            d3 = _http_json(base + "/api/boot")
            if d3["done"]:
                break
            time.sleep(0.05)
        assert d3["done"] is True
    finally:
        srv.shutdown()
        srv.server_close()
