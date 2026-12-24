#!/usr/bin/env python3
"""Generate web/mock/fixtures.json for the WaveBridge viewer mock backend.

The fixture is a small self-checking counter testbench with two DUT instances
(tb.dut / tb.dut_b), an incrementer submodule, x/z telemetry buses, UVM-ish log
output and a hand-checked source index.  It follows docs/CONTRACT.md exactly so
the front-end can be exercised against the same /api/* surface as the real
`wavebridge view` server.

Run:  python web/mock/make_fixtures.py [--out web/mock/fixtures.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "fixtures.json"

# ---------------------------------------------------------------------------
# Source files (line numbers matter: tokens point into these exact strings)
# ---------------------------------------------------------------------------
COUNTER_SV = """\
// counter.sv — 8-bit synchronous counter with load and overflow
// WaveBridge demo fixture: the mock waveforms mirror this RTL.
module counter #(
    parameter int WIDTH = 8
) (
    input  logic             clk,
    input  logic             rst_n,
    input  logic             en,
    input  logic             load,
    input  logic [WIDTH-1:0] load_data,
    output logic [WIDTH-1:0] q,
    output logic             overflow,
    output logic [1:0]       state
);
    logic [WIDTH-1:0] next_q;

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            q     <= '0;
            state <= 2'd0;
        end else if (en) begin
            q     <= load ? load_data : next_q;
            state <= load ? 2'd2 : (next_q == '1 ? 2'd3 : 2'd1);
        end
    end

    assign overflow = en && (q == '1);

    incrementer #(.WIDTH(WIDTH)) u_inc (
        .a   (q),
        .b   (load_data),
        .sum (next_q)
    );
endmodule

module incrementer #(
    parameter int WIDTH = 8
) (
    input  logic [WIDTH-1:0] a,
    input  logic [WIDTH-1:0] b,
    output logic [WIDTH-1:0] sum
);
    assign sum = a + 1'b1;
endmodule
"""

TB_SV = """\
`timescale 1ns/1ps
// tb_counter.sv — self-checking testbench for the WaveBridge counter demo
module tb;
    logic        clk;
    logic        rst_n;
    logic        en;
    logic        load;
    logic [7:0]  load_data;
    logic [7:0]  dut_q;
    logic [7:0]  dut_b_q;
    logic        done;
    logic [7:0]  expected;
    logic [7:0]  debug_bus;
    logic [7:0]  tag;
    logic [15:0] sample_data;
    logic        valid;
    logic [1:0]  sel;
    logic [7:0]  ghost_data;   // optimized away: never dumped to VCD

    // 100 MHz clock: 10 ns period
    initial clk = 1'b0;
    always #5 clk = ~clk;

    counter #(.WIDTH(8)) dut (
        .clk       (clk),
        .rst_n     (rst_n),
        .en        (en),
        .load      (load),
        .load_data (load_data),
        .q         (dut_q),
        .overflow  (),
        .state     (sel)
    );

    counter #(.WIDTH(8)) dut_b (
        .clk       (clk),
        .rst_n     (rst_n),
        .en        (en),
        .load      (load),
        .load_data (~load_data),
        .q         (dut_b_q),
        .overflow  (),
        .state     ()
    );

    // Telemetry buses: exercise x/z, ASCII, and 16-bit values in the viewer.
    initial begin
        debug_bus   = 8'hxx;
        tag         = "W";
        sample_data = 16'hxxxx;
        #12 debug_bus = 8'hzz;
        #18 debug_bus = 8'hA5;
        #25 debug_bus = 8'h1x;
        #25 debug_bus = 8'hzz;
        #12 debug_bus = 8'h41;
        #18 debug_bus = 8'h42;
        #20 debug_bus = 8'h43;
        #20 debug_bus = 8'h44;
        #20 debug_bus = 8'h45;
        #20 debug_bus = 8'h46;
        #20 debug_bus = 8'h47;
    end

    // ASCII banner "WaveBridge" on an 8-bit bus, plus sample data + valid.
    initial begin
        #25 tag = "a";
        #25 tag = "v";
        #25 tag = "e";
        #25 tag = "B";
        #25 tag = "r";
        #25 tag = "i";
        #25 tag = "d";
        #25 tag = "g";
        #25 tag = "e";
        #20 sample_data = 16'h0000;
        #30 sample_data = 16'h0001;
        #30 sample_data = 16'h00ff;
        #30 sample_data = 16'h1234;
        #30 sample_data = 16'hbeef;
        #30 sample_data = 16'hdead;
        #30 sample_data = 16'hcafe;
        #30 sample_data = 16'h0000;
        #22 valid = 1'b1;
        #165 valid = 1'b0;
    end

    initial begin
        rst_n       = 1'b0;
        en          = 1'b0;
        load        = 1'b0;
        load_data   = 8'h2a;
        expected    = 8'h03;
        done        = 1'b0;
        #12  rst_n  = 1'b1;
        #8   en     = 1'b1;
        #38  load   = 1'b1;
        #10  load   = 1'b0;
        #62  load   = 1'b1;
        load_data   = 8'hfc;
        #10  load   = 1'b0;
        #60  en     = 1'b0;
        #22  en     = 1'b1;
        #13  done   = 1'b1;
        #5   finish_check();
    end

    task automatic finish_check();
        if (dut_q === expected) begin
            $display("PASS: dut_q = %0h after %0t", dut_q, $time);
        end else begin
            $display("FAIL: dut_q = %0h, expected = %0h", dut_q, expected);
        end
        if (dut_b_q === 8'h0a) $display("PASS: dut_b_q = %0h", dut_b_q);
        $finish;
    endtask
endmodule
"""

SOURCES = [
    {"path": "rtl/counter.sv", "language": "systemverilog", "title": "counter.sv"},
    {"path": "tb/tb_counter.sv", "language": "systemverilog", "title": "tb_counter.sv"},
]
SOURCE_TEXT = {"rtl/counter.sv": COUNTER_SV, "tb/tb_counter.sv": TB_SV}

# ---------------------------------------------------------------------------
# Identifier scanning (skip comments, strings, numeric-literal suffixes)
# ---------------------------------------------------------------------------
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def scan_identifiers(text: str):
    """Yield (line_no, col, end_col, word) for real identifiers in source text."""
    in_block = False
    for ln, line in enumerate(text.split("\n"), start=1):
        i = 0
        n = len(line)
        while i < n:
            if in_block:
                end = line.find("*/", i)
                if end < 0:
                    i = n
                    break
                in_block = False
                i = end + 2
                continue
            ch = line[i]
            if ch == "/" and i + 1 < n and line[i + 1] == "/":
                break
            if ch == "/" and i + 1 < n and line[i + 1] == "*":
                in_block = True
                i += 2
                continue
            if ch == '"':
                i += 1
                while i < n:
                    if line[i] == "\\":
                        i += 2
                        continue
                    if line[i] == '"':
                        i += 1
                        break
                    i += 1
                continue
            m = IDENT_RE.match(line, i)
            if m:
                start, end = m.start(), m.end()
                prev = line[start - 1] if start > 0 else ""
                if prev not in ("$", "'"):
                    yield ln, start, end, m.group(0)
                i = end
            else:
                i += 1


def line_of(text: str, needle: str, occurrence: int = 0) -> int:
    hits = [i + 1 for i, line in enumerate(text.split("\n")) if needle in line]
    return hits[occurrence]


# ---------------------------------------------------------------------------
# Source index
# ---------------------------------------------------------------------------
def build_index():
    counter_mod = {"start": line_of(COUNTER_SV, "module counter"), "end": line_of(COUNTER_SV, "endmodule", 0)}
    inc_mod = {"start": line_of(COUNTER_SV, "module incrementer"), "end": line_of(COUNTER_SV, "endmodule", 1)}
    tb_mod = {"start": line_of(TB_SV, "module tb"), "end": line_of(TB_SV, "endmodule")}

    def mod_for(lines, ln, mods):
        for name, rng in mods:
            if rng["start"] <= ln <= rng["end"]:
                return name
        return None

    counter_map = {
        "clk": ("port", ["tb.dut.clk", "tb.dut_b.clk"]),
        "rst_n": ("port", ["tb.dut.rst_n", "tb.dut_b.rst_n"]),
        "en": ("port", ["tb.dut.en", "tb.dut_b.en"]),
        "load": ("port", ["tb.dut.load", "tb.dut_b.load"]),
        "load_data": ("port", ["tb.dut.load_data", "tb.dut_b.load_data"]),
        "q": ("port", ["tb.dut.q", "tb.dut_b.q"]),
        "overflow": ("port", ["tb.dut.overflow", "tb.dut_b.overflow"]),
        "state": ("port", ["tb.dut.state", "tb.dut_b.state"]),
        "next_q": ("signal", ["tb.dut.next_q", "tb.dut_b.next_q"]),
        "WIDTH": ("param", []),
        "a": ("port", ["tb.dut.u_inc.a", "tb.dut_b.u_inc.a"]),
        "b": ("port", ["tb.dut.u_inc.b", "tb.dut_b.u_inc.b"]),
        "sum": ("port", ["tb.dut.u_inc.sum", "tb.dut_b.u_inc.sum"]),
        "u_inc": ("instance", []),
    }
    counter_instances = {
        "counter": ["tb.dut", "tb.dut_b"],
        "incrementer": ["tb.dut.u_inc", "tb.dut_b.u_inc"],
    }
    tb_map = {
        "clk": ("signal", ["tb.clk"]),
        "rst_n": ("signal", ["tb.rst_n"]),
        "en": ("signal", ["tb.en"]),
        "load": ("signal", ["tb.load"]),
        "load_data": ("signal", ["tb.load_data"]),
        "dut_q": ("signal", ["tb.dut_q"]),
        "dut_b_q": ("signal", ["tb.dut_b_q"]),
        "done": ("signal", ["tb.done"]),
        "expected": ("signal", ["tb.expected"]),
        "debug_bus": ("signal", ["tb.debug_bus"]),
        "tag": ("signal", ["tb.tag"]),
        "sample_data": ("signal", ["tb.sample_data"]),
        "valid": ("signal", ["tb.valid"]),
        "sel": ("signal", ["tb.sel"]),
        "ghost_data": ("signal", []),
        "WIDTH": ("param", []),
        "dut": ("instance", []),
        "dut_b": ("instance", []),
    }

    tokens = {"rtl/counter.sv": [], "tb/tb_counter.sv": []}

    for ln, col, end, word in scan_identifiers(COUNTER_SV):
        mod = mod_for(None, ln, [("counter", counter_mod), ("incrementer", inc_mod)])
        if mod is None or word not in counter_map:
            continue
        kind, targets = counter_map[word]
        inst = ["tb.dut.u_inc", "tb.dut_b.u_inc"] if (kind == "instance" or word in ("a", "b", "sum") or (word == "WIDTH" and mod == "incrementer")) else counter_instances[mod]
        if word == "WIDTH":
            inst = counter_instances[mod]
        tokens["rtl/counter.sv"].append({
            "line": ln, "col": col, "end_col": end, "text": word, "kind": kind,
            "targets": list(targets), "module": mod, "instances": list(inst),
        })

    for ln, col, end, word in scan_identifiers(TB_SV):
        if not (tb_mod["start"] <= ln <= tb_mod["end"]):
            continue
        if word not in tb_map:
            continue
        kind, targets = tb_map[word]
        tokens["tb/tb_counter.sv"].append({
            "line": ln, "col": col, "end_col": end, "text": word, "kind": kind,
            "targets": list(targets), "module": "tb", "instances": ["tb"],
        })

    index = {}
    for src in SOURCES:
        f = src["path"]
        index[f] = {
            "ok": True, "file": f, "language": src["language"],
            "tokens": tokens[f],
        }
    return index


# ---------------------------------------------------------------------------
# Waveform model: simulate the counter at every rising clock edge
# ---------------------------------------------------------------------------
END = 240
TS = {"value": 1, "unit": "ns", "text": "1ns", "fs": 1000}


def hexbin(v: int, width: int) -> str:
    return format(v & ((1 << width) - 1), "0%db" % width)


def coalesce(pairs):
    """Drop consecutive duplicates: pairs = [(t, value), ...] sorted by t."""
    out = []
    for t, v in pairs:
        if not out or out[-1][1] != v:
            out.append([t, v])
    if out and out[0][0] != 0:
        out.insert(0, [0, out[0][1]])
    return out


def sorted_events(pairs):
    return sorted(pairs, key=lambda p: p[0])


def simulate_instance(load_data_inverted: bool):
    """Return dict of raw value series for one counter instance (all ticks)."""
    # input values at time t (combinational)
    def rst_n(t):
        return 1 if t >= 12 else 0

    def en(t):
        return 1 if (20 <= t < 200) or (t >= 222) else 0

    def load(t):
        return 1 if (58 <= t < 68) or (138 <= t < 148) else 0

    def load_data(t):
        base = 0xFC if t >= 130 else 0x2A
        return (~base & 0xFF) if load_data_inverted else base

    q = 0
    state = 0
    q_series, state_series, nq_series = [], [], []
    q_series.append([0, hexbin(q, 8)])
    state_series.append([0, hexbin(state, 2)])
    nq_series.append([0, hexbin((q + 1) & 0xFF, 8)])
    for t in range(5, END + 1, 10):  # posedges at 5, 15, ..., 235 (clk period 10)
        old_q, old_state = q, state
        if not rst_n(t):
            q, state = 0, 0
        elif en(t):
            nxt = (q + 1) & 0xFF
            if load(t):
                q, state = load_data(t), 2
            else:
                q = nxt
                state = 3 if nxt == 0xFF else 1
        # record only when something changed
        if q != old_q:
            q_series.append([t, hexbin(q, 8)])
        if state != old_state:
            state_series.append([t, hexbin(state, 2)])
        nq_series.append([t, hexbin((q + 1) & 0xFF, 8)])
    nq_series = coalesce(nq_series)
    # overflow = en && q == 0xff : recompute on all event times
    evtimes = sorted(set([p[0] for p in q_series] + [0, 20, 200, 222]))
    ov = []
    for t in evtimes:
        # state right after posedge t: q_series already at t
        qv = 0
        for tt, vv in q_series:
            if tt <= t:
                qv = int(vv, 2)
        ov.append([t, "1" if (en(t) and qv == 0xFF) else "0"])
    return {
        "q": q_series,
        "state": state_series,
        "next_q": nq_series,
        "overflow": coalesce(ov),
        "load_data": coalesce([[0, hexbin(load_data(0), 8)], [130, hexbin(load_data(130), 8)]]),
    }


def clk_series():
    return [[t, "1" if (t // 5) % 2 == 1 else "0"] for t in range(0, END + 1, 5)]


def build_series():
    clk = clk_series()
    S = {}

    def put(name, data):
        S[name] = data

    dut = simulate_instance(False)
    dut_b = simulate_instance(True)

    # ---- testbench-level signals -----------------------------------------
    put("tb.clk", clk)
    put("tb.rst_n", [[0, "0"], [12, "1"]])
    put("tb.en", [[0, "0"], [20, "1"], [200, "0"], [222, "1"]])
    put("tb.load", [[0, "0"], [58, "1"], [68, "0"], [138, "1"], [148, "0"]])
    put("tb.load_data", [[0, hexbin(0x2A, 8)], [130, hexbin(0xFC, 8)]])
    put("tb.dut_q", dut["q"])
    put("tb.dut_b_q", dut_b["q"])
    put("tb.done", [[0, "0"], [235, "1"]])
    put("tb.expected", [[0, hexbin(0x03, 8)]])
    put("tb.debug_bus", [
        [0, "xxxxxxxx"], [12, "zzzzzzzz"], [30, "10100101"], [55, "1x0x0101"],
        [80, "00000000"], [92, "zzzzzzzz"], [104, "01000001"], [124, "01000010"],
        [144, "01000011"], [164, "01000100"], [184, "01000101"], [204, "01000110"],
        [224, "01000111"],
    ])
    tag_text = "WaveBridge"
    put("tb.tag", [[i * 25, hexbin(ord(ch), 8)] for i, ch in enumerate(tag_text)][:9] + [[225, hexbin(ord("e"), 8)]])
    put("tb.sample_data", [
        [0, "x" * 16], [20, hexbin(0x0000, 16)], [50, hexbin(0x0001, 16)],
        [80, hexbin(0x00FF, 16)], [110, hexbin(0x1234, 16)], [140, hexbin(0xBEEF, 16)],
        [170, hexbin(0xDEAD, 16)], [200, hexbin(0xCAFE, 16)], [230, hexbin(0x0000, 16)],
    ])
    put("tb.valid", [[0, "0"], [22, "1"], [187, "0"]])
    put("tb.sel", dut["state"])

    # ---- tb.dut ----------------------------------------------------------
    put("tb.dut.clk", clk)
    put("tb.dut.rst_n", [[0, "0"], [12, "1"]])
    put("tb.dut.en", [[0, "0"], [20, "1"], [200, "0"], [222, "1"]])
    put("tb.dut.load", [[0, "0"], [58, "1"], [68, "0"], [138, "1"], [148, "0"]])
    put("tb.dut.load_data", [[0, hexbin(0x2A, 8)], [130, hexbin(0xFC, 8)]])
    put("tb.dut.q", dut["q"])
    put("tb.dut.overflow", dut["overflow"])
    put("tb.dut.state", dut["state"])
    put("tb.dut.next_q", dut["next_q"])
    put("tb.dut.u_inc.a", dut["q"])
    put("tb.dut.u_inc.b", [[0, hexbin(0x2A, 8)], [130, hexbin(0xFC, 8)]])
    put("tb.dut.u_inc.sum", dut["next_q"])

    # ---- tb.dut_b --------------------------------------------------------
    put("tb.dut_b.clk", clk)
    put("tb.dut_b.rst_n", [[0, "0"], [12, "1"]])
    put("tb.dut_b.en", [[0, "0"], [20, "1"], [200, "0"], [222, "1"]])
    put("tb.dut_b.load", [[0, "0"], [58, "1"], [68, "0"], [138, "1"], [148, "0"]])
    put("tb.dut_b.load_data", dut_b["load_data"])
    put("tb.dut_b.q", dut_b["q"])
    put("tb.dut_b.overflow", dut_b["overflow"])
    put("tb.dut_b.state", dut_b["state"])
    put("tb.dut_b.next_q", dut_b["next_q"])
    put("tb.dut_b.u_inc.a", dut_b["q"])
    put("tb.dut_b.u_inc.b", dut_b["load_data"])
    put("tb.dut_b.u_inc.sum", dut_b["next_q"])
    return S


# ---------------------------------------------------------------------------
# Signals in display order
# ---------------------------------------------------------------------------
SIGNAL_DEFS = [
    # path, width, type, direction, has_src
    ("tb.clk", 1, "logic", "internal", True),
    ("tb.rst_n", 1, "logic", "internal", True),
    ("tb.en", 1, "logic", "internal", True),
    ("tb.load", 1, "logic", "internal", True),
    ("tb.load_data", 8, "logic", "internal", True),
    ("tb.dut_q", 8, "logic", "internal", True),
    ("tb.dut_b_q", 8, "logic", "internal", True),
    ("tb.done", 1, "logic", "internal", True),
    ("tb.expected", 8, "logic", "internal", True),
    ("tb.debug_bus", 8, "logic", "internal", True),
    ("tb.tag", 8, "logic", "internal", True),
    ("tb.sample_data", 16, "logic", "internal", True),
    ("tb.valid", 1, "logic", "internal", False),
    ("tb.sel", 2, "logic", "internal", True),
    ("tb.dut.clk", 1, "logic", "input", True),
    ("tb.dut.rst_n", 1, "logic", "input", True),
    ("tb.dut.en", 1, "logic", "input", True),
    ("tb.dut.load", 1, "logic", "input", True),
    ("tb.dut.load_data", 8, "logic", "input", True),
    ("tb.dut.q", 8, "logic", "output", True),
    ("tb.dut.overflow", 1, "logic", "output", True),
    ("tb.dut.state", 2, "logic", "output", True),
    ("tb.dut.next_q", 8, "logic", "internal", True),
    ("tb.dut.u_inc.a", 8, "logic", "input", True),
    ("tb.dut.u_inc.b", 8, "logic", "input", True),
    ("tb.dut.u_inc.sum", 8, "logic", "output", True),
    ("tb.dut_b.clk", 1, "logic", "input", True),
    ("tb.dut_b.rst_n", 1, "logic", "input", True),
    ("tb.dut_b.en", 1, "logic", "input", True),
    ("tb.dut_b.load", 1, "logic", "input", True),
    ("tb.dut_b.load_data", 8, "logic", "input", True),
    ("tb.dut_b.q", 8, "logic", "output", True),
    ("tb.dut_b.overflow", 1, "logic", "output", True),
    ("tb.dut_b.state", 2, "logic", "output", True),
    ("tb.dut_b.next_q", 8, "logic", "internal", True),
    ("tb.dut_b.u_inc.a", 8, "logic", "input", True),
    ("tb.dut_b.u_inc.b", 8, "logic", "input", True),
    ("tb.dut_b.u_inc.sum", 8, "logic", "output", True),
]

# Single printable VCD-style ids, avoiding query-string hazard characters
ID_POOL = list("!\"$%'()*,-./:;<>@[]^_`{|}~") + list("0123456789") + list("abcdefghijklmnopqrstuvwxyz")


def build_signals(index):
    tokens = {f: idx["tokens"] for f, idx in index.items()}

    def token_pos(file, name, module=None, nth=0):
        hits = [t for t in tokens[file] if t["text"] == name and (module is None or t["module"] == module)]
        return hits[nth] if len(hits) > nth else None

    signals = []
    for i, (path, width, typ, direction, has_src) in enumerate(SIGNAL_DEFS):
        parts = path.split(".")
        scope = ".".join(parts[:-1])
        name = parts[-1]
        sig = {
            "id": ID_POOL[i],
            "path": path,
            "name": name,
            "scope": scope,
            "width": width,
            "msb": width - 1,
            "lsb": 0,
            "type": typ,
            "direction": direction,
            "src": None,
        }
        if has_src:
            tok = None
            file_for_sig = "tb/tb_counter.sv"
            if scope == "tb":
                tok = token_pos("tb/tb_counter.sv", name, "tb")
            elif scope in ("tb.dut", "tb.dut_b"):
                file_for_sig = "rtl/counter.sv"
                tok = token_pos("rtl/counter.sv", name, "counter")
            elif scope in ("tb.dut.u_inc", "tb.dut_b.u_inc"):
                file_for_sig = "rtl/counter.sv"
                tok = token_pos("rtl/counter.sv", name, "incrementer")
            if tok is not None:
                sig["src"] = {"file": file_for_sig,
                              "line": tok["line"], "col": tok["col"], "end_col": tok["end_col"]}
        signals.append(sig)
    return signals


# ---------------------------------------------------------------------------
# sim.log + UVM summary
# ---------------------------------------------------------------------------
LOG_LINES = [
    "WaveBridge simulation log — counter_smoke_test (mock fixture)",
    "Command: iverilog -g2012 -o sim.vvp rtl/counter.sv tb/tb_counter.sv && vvp sim.vvp",
    "Runtime: 0.42 s (240 ns simulated, 100 MHz clock)",
    "UVM_INFO @ 0: uvm_test_top [TEST] counter_smoke_test starting",
    "UVM_INFO @ 0: uvm_test_top.env [ENV] Building environment: agent + scoreboard + coverage",
    "UVM_INFO @ 0: uvm_test_top.env.agent.driver [DRV] Driver started, waiting for reset release",
    "UVM_INFO @ 12: uvm_test_top.env.agent.monitor [MON] rst_n released, monitoring enabled",
    "UVM_INFO @ 20: uvm_test_top.env.agent.driver [DRV] en=1, driving 8 increment cycles",
    "UVM_INFO @ 65: uvm_test_top.env.agent.monitor [MON] observed load: q -> 0x2a (state=2)",
    "UVM_INFO @ 75: uvm_test_top.env.scoreboard [SCB] predicted q=0x2b, actual q=0x2b — match",
    "UVM_WARNING @ 92: uvm_test_top.env.scoreboard [SCB] telemetry bus switched to high-Z; ignored by scoreboard",
    "UVM_INFO @ 105: uvm_test_top.env.agent.monitor [MON] q=0x2e, state=1, overflow=0",
    "UVM_INFO @ 135: uvm_test_top.env.agent.monitor [MON] q=0x31 (7 increments after 0x2a)",
    "UVM_INFO @ 138: uvm_test_top.env.agent.driver [DRV] second load pulse: load_data=0xfc",
    "UVM_INFO @ 145: uvm_test_top.env.agent.monitor [MON] observed load: q -> 0xfc (state=2)",
    "UVM_INFO @ 175: uvm_test_top.env.scoreboard [SCB] next_q==0xff -> state=3 (saturation)",
    "UVM_INFO @ 175: uvm_test_top.env.agent.monitor [MON] overflow asserted with q=0xff",
    "UVM_INFO @ 185: uvm_test_top.env.agent.monitor [MON] q wrapped 0xff -> 0x00, overflow cleared",
    "UVM_INFO @ 200: uvm_test_top.env.agent.driver [DRV] en=0 for 22 ns (pause window)",
    "UVM_INFO @ 222: uvm_test_top.env.agent.driver [DRV] en=1, resuming count",
    "UVM_INFO @ 240: uvm_test_top.env.agent.monitor [MON] final q=0x03, q_b=0x0a — expected 0x03",
    "UVM_INFO @ 240: uvm_test_top.env.scoreboard [SCB] 12 transactions compared, 0 mismatches",
    "UVM_INFO @ 240: uvm_test_top.env [ENV] Phase objection dropped, run phase ending",
    "UVM_INFO @ 240: uvm_test_top [TEST] counter_smoke_test finished",
    "UVM_WARNING @ 240: uvm_test_top.env.coverage [COV] cross(q, state) coverage 87.5% — goal 100% not reached",
    "PASS: dut_q = 3 after 240 ns",
    "PASS: dut_b_q = 0xa",
    "--- UVM Report Summary ---",
    "** Report counts by severity",
    "UVM_INFO    :   16",
    "UVM_WARNING :    2",
    "UVM_ERROR   :    0",
    "UVM_FATAL   :    0",
    "** Report counts by id",
    "[TEST]        2",
    "[ENV]         2",
    "[DRV]         4",
    "[MON]         7",
    "[SCB]         4",
    "[COV]         1",
    "** Simulation time: 240 ns",
    "** Simulation memory: 2.4 MB",
    "** CPU time: 0.42 s",
    "** $finish called from tb/tb_counter.sv line 122",
    "** Waveform written: wave.vcd (38 signals, 240 ns)",
    "",
]

UVM_SUMMARY = "\n".join([
    "--- UVM Report Summary ---",
    "** Report counts by severity",
    "UVM_INFO    :   16",
    "UVM_WARNING :    2",
    "UVM_ERROR   :    0",
    "UVM_FATAL   :    0",
    "** Report counts by id",
    "[TEST] 2  [ENV] 2  [DRV] 4  [MON] 7  [SCB] 4  [COV] 1",
])

ERROR_RE = re.compile(r"error|fatal|fail|warning|warn", re.IGNORECASE)


def build_log():
    uvm = {
        "is_uvm": True,
        "tests": ["counter_smoke_test"],
        "errors": 0,
        "fatals": 0,
        "warnings": 2,
        "infos": 16,
        "summary": UVM_SUMMARY,
    }
    errors = []
    for i, text in enumerate(LOG_LINES, start=1):
        if ERROR_RE.search(text):
            errors.append({"n": i, "text": text})
    return {
        "path": "sim.log",
        "total_lines": len(LOG_LINES),
        "lines": [{"n": i, "text": t} for i, t in enumerate(LOG_LINES, start=1)],
        "uvm": uvm,
        "errors": errors,
    }


def build_fixtures():
    index = build_index()
    signals = build_signals(index)
    series = build_series()
    log = build_log()
    # every signal in SIGNAL_DEFS must have a series and vice versa
    missing = [s["path"] for s in signals if s["path"] not in series]
    extra = [p for p in series if p not in {s["path"] for s in signals}]
    assert not missing, f"signals without series: {missing}"
    assert not extra, f"series without signal: {extra}"
    # validate token slices against the source text
    for f, idx in index.items():
        lines = SOURCE_TEXT[f].split("\n")
        for t in idx["tokens"]:
            text = lines[t["line"] - 1][t["col"]:t["end_col"]]
            assert text == t["text"], f"token mismatch {f}:{t['line']} {text!r} != {t['text']!r}"
        # tokens must not overlap on a line
        byline = {}
        for t in idx["tokens"]:
            byline.setdefault(t["line"], []).append(t)
        for ln, toks in byline.items():
            toks.sort(key=lambda x: x["col"])
            for a, b in zip(toks, toks[1:]):
                assert a["end_col"] <= b["col"], f"overlap at {f}:{ln} {a['text']} / {b['text']}"
    assert 0 in [p[0] for p in series["tb.clk"]] and len(series["tb.clk"]) > 20

    run = {
        "schema": 1,
        "run_id": "20261222-110000-counter",
        "project": "counter",
        "project_dir": "D:/dsh/verilog仿真器/examples/counter",
        "run_dir": "D:/dsh/verilog仿真器/examples/counter/runs/20261222-110000-counter",
        "top": "tb",
        "backend": "iverilog",
        "backend_version": "Icarus Verilog version 12.0 (devel) (s20220605-1330-g9c1b2e0f)",
        "command": ["iverilog", "-g2012", "-o", "sim.vvp", "rtl/counter.sv", "tb/tb_counter.sv"],
        "waveform": "vcd",
        "wave_file": "wave.vcd",
        "log_file": "sim.log",
        "sources": [{"path": s["path"], "language": s["language"]} for s in SOURCES],
        "exit_code": 0,
        "status": "passed",
        "started_at": "2026-12-22T11:00:00+08:00",
        "finished_at": "2026-12-22T11:00:02+08:00",
        "duration_s": 2.13,
        "uvm": {"is_uvm": True, "tests": ["counter_smoke_test"], "errors": 0, "fatals": 0, "warnings": 2, "infos": 16},
        "summary": "PASS: UVM_ERROR=0, UVM_FATAL=0",
        "mock": True,
    }
    wave = {
        "format": "vcd", "file": "wave.vcd", "timescale": TS,
        "start": 0, "end": END, "duration": END, "signal_count": len(signals),
    }
    return {
        "mock": True,
        "run": run,
        "wave": wave,
        "sources": [{**s, "text": SOURCE_TEXT[s["path"]]} for s in SOURCES],
        "signals": signals,
        "index": index,
        "series": series,
        "log": log,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    data = build_fixtures()
    out = Path(args.out)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size} bytes): {len(data['signals'])} signals, "
          f"{sum(len(v) for v in data['series'].values())} changes, "
          f"{sum(len(v['tokens']) for v in data['index'].values())} source tokens")


if __name__ == "__main__":
    main()
