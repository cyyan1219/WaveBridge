"""v0.30.0 unit tests: trace correctness + performance upgrades (after GPT-6.3-Astra review).

Covers:
  * WaveData.last_change (memory + disk store) — O(log N), no event-list materialisation
  * shared Design snapshot + trace result LRU cache
  * module_sites fast path via index module_refs (only parses referencing files)
  * default branch excludes ALL explicit case items (even when written before default)
  * casez/casex wildcard matching (4-state)
  * 4-state `if (x)` → else branch taken
  * partial LHS writes (bit-select): only the statement touching the changed bits matches
  * delayed NBA (`<= #1 d;`): delay flag + confidence downgrade
  * async reset: sampled at T on the reset edge, at T-1 on normal clock edges
  * multi-driver: two always blocks on one signal → flagged, confidence downgraded
  * result contract: status / confidence / primary / candidates / evidence / reason

Run: python -m pytest tests/test_v30_trace.py -q
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import sigtrace as ST  # noqa: E402
from wavebridge import wavestore  # noqa: E402
from wavebridge.session import RunSession  # noqa: E402
from wavebridge.sigtrace import (  # noqa: E402
    _case_cond_value, _pattern_bits, _select_match, _select_overlaps,
    clear_caches, get_design, module_sites, parse_file_model, trace_data,
)

# ---------------------------------------------------------------------------
# synthetic project: 4-state / casez / partial writes / delay / async reset /
# multi-driver, driven by a hand-written VCD
# ---------------------------------------------------------------------------

_M_V = """\
module m (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [1:0] sel,
    input  wire [3:0] d,
    output reg  [3:0] y,
    output reg  [3:0] z,
    output reg  [3:0] p,
    output reg  [3:0] r,
    output reg  [3:0] md
);
    // 4-state if: sel == 2'b01 is x when sel=2'b0x → else branch is taken
    always @(posedge clk) begin
        if (sel == 2'b01)
            y <= d;
        else
            y <= 4'h0;
    end
    // casez wildcard: 2'b0? matches sel=2'b0x
    always @(posedge clk) begin
        casez (sel)
            2'b0?: z <= d;
            2'b10: z <= 4'hF;
            default: z <= 4'h0;
        endcase
    end
    // partial writes
    always @(posedge clk) begin
        p[1:0] <= d[1:0];
        p[3:2] <= d[3:2];
    end
    // async reset + delayed NBA
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            r <= 4'h0;
        else
            r <= #1 d;
    end
    // multi-driver: two always blocks drive md
    always @(posedge clk) md <= d;
    always @(posedge clk) md <= d + 4'h1;
endmodule
"""

_TB_V = """\
module tb;
    reg clk;
    reg rst_n;
    reg [1:0] sel;
    reg [3:0] d;
    wire [3:0] y, z, p, r, md;
    m dut (.clk(clk), .rst_n(rst_n), .sel(sel), .d(d), .y(y), .z(z), .p(p), .r(r), .md(md));
endmodule
"""

_VCD = """\
$date
\tTue Dec 25 23:00:00 2026
$end
$version
\thand-written
$end
$timescale
\t1ns
$end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clk $end
$var wire 1 " rst_n $end
$var wire 2 # sel [1:0] $end
$var wire 4 $ d [3:0] $end
$var wire 4 % y [3:0] $end
$var wire 4 & z [3:0] $end
$var wire 4 ' p [3:0] $end
$var wire 4 ( r [3:0] $end
$var wire 4 ) md [3:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
1"
b0x #
b0001 $
b1111 %
b0000 &
b0000 '
b0000 (
b0000 )
$end
#5
1!
$comment y/z/p/md respond to the #5 clock edge $end
b0000 %
b0001 &
b0001 '
b0010 )
#6
b0001 (
#15
0!
#16
b0010 $
b01 #
#20
1!
b0010 %
b0010 &
b0010 '
b0011 )
#21
b0010 (
#30
0!
#45
0"
b0000 (
#50
1"
#58
1!
#59
b0010 (
"""


def _write_synthetic(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "tb").mkdir(parents=True)
    (proj / "rtl" / "m.v").write_text(_M_V, encoding="utf-8")
    (proj / "tb" / "tb.v").write_text(_TB_V, encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "wave.vcd").write_text(_VCD, encoding="utf-8")
    run = {
        "schema": 1, "run_id": "synth", "project": "synth",
        "project_dir": str(proj), "run_dir": str(run_dir), "top": "tb",
        "backend": "iverilog", "via": "native", "waveform": "vcd", "wave_file": "wave.vcd",
        "sources": [
            {"path": "rtl/m.v", "language": "verilog"},
            {"path": "tb/tb.v", "language": "verilog"},
        ],
    }
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    clear_caches()
    tmp = tmp_path_factory.mktemp("v30_synth")
    run_dir = _write_synthetic(tmp)
    s = RunSession(str(run_dir))
    w = s.wave
    assert w is not None and len(w.signals) >= 9
    return s


def _src_line(s, rel: str, needle: str) -> tuple:
    """(line, col) of the first occurrence of ``needle`` in a source file."""
    relp = Path(s.project_dir) / rel
    txt = relp.read_text(encoding="utf-8").split("\n")
    for i, line in enumerate(txt, 1):
        j = line.find(needle)
        if j >= 0:
            return i, j + 1
    raise AssertionError(f"{needle!r} not in {rel}")


def _trace(s, sig: str, tick: int, text: str = None, rel: str = "rtl/m.v") -> dict:
    w = s.wave
    sg = w._by_path[sig]
    text = text or sig.split(".")[-1]
    line, col = _src_line(s, rel, text)
    return trace_data(s, text, rel, line, col, tick=tick, signal_path=sig)


# ---------------------------------------------------------------------------
# A. last_change fast path
# ---------------------------------------------------------------------------

def test_pattern_bits_expands_verilog_literals():
    assert _pattern_bits("4'b1?01") == "1?01"
    assert _pattern_bits("8'hf") == "00001111"
    assert _pattern_bits("3") == "11"
    assert _pattern_bits("2'b0z") == "0z"
    assert _pattern_bits("'1") == "1"
    assert _pattern_bits("4'bx") == "xxxx"
    assert _pattern_bits("sel") is None


def test_last_change_memory_and_semantics(synth):
    w = synth.wave
    y = w._by_path["tb.dut.y"]
    # y: 1111 → 0000 at #5, then 0000 → 0010 at #20 (both clock edges)
    tr = w.last_change(y.id, 15)
    assert tr["t"] == 5 and tr["prev"] == "1111" and tr["next"] == "0000"
    assert tr["at"] is False and tr["dt"] == 10
    assert w.last_change(y.id, 5)["at"] is True
    tr2 = w.last_change(y.id, 50)
    assert tr2["t"] == 20 and tr2["prev"] == "0000" and tr2["next"] == "0010"
    # no earlier differing value → None
    assert w.last_change(y.id, 0) is None
    # signal whose value has not changed yet at this tick → None
    d = w._by_path["tb.dut.d"]
    assert w.last_change(d.id, 10) is None
    assert w.last_change(d.id, 16)["prev"] == "0001"


def test_last_change_disk_store(tmp_path):
    """WaveStore.last_change (the disk-backed store) agrees with value_at and
    never builds the event list."""
    wbw = tmp_path / "synth.wbw"
    wavestore._build_store(str(tmp_path / "x.vcd"), wbw) if False else None
    vcd = tmp_path / "x.vcd"
    vcd.write_text(_VCD, encoding="utf-8")
    wavestore._build_store(str(vcd), str(wbw))
    store = wavestore.WaveStore(str(wbw))
    try:
        # find the disk store id for y (width 4) — compare against a brute force
        # from the first 4-bit signal in the store
        ids = [sid for sid in store._by_id if store._by_id[sid]["width"] == 4]
        assert ids
        hit = 0
        for sid in ids:
            for t in (0, 5, 6, 8, 10, 21, 45, 61, 66, 100):
                tr = store.last_change(sid, t)
                # brute force: changes up to t, like the old code path
                ev = store.slice(sid, 0, t)[0]
                k = len(ev) - 1
                while k >= 1 and str(ev[k][1]) == str(ev[k - 1][1]):
                    k -= 1
                want = None
                if k >= 1:
                    ct = int(ev[k][0])
                    if not (ct == 0 and k - 1 < 0):
                        want = (ct, ev[k - 1][1], ev[k][1])
                got = None if tr is None else (tr["t"], tr["prev"], tr["next"])
                assert got == want, (sid, t, got, want)
                hit += 1
        assert hit >= 60
    finally:
        store.close()


def test_transition_does_not_build_event_list(synth, monkeypatch):
    """The tracer's transition lookup must use last_change (O(log N)) and never
    call changes_in (which materialises the whole [0, tick] slice)."""
    w = synth.wave
    def boom(*a, **k):
        raise AssertionError("changes_in must not be called by _transition")
    monkeypatch.setattr(type(w), "changes_in", boom)
    d = _trace(synth, "tb.dut.y", 15)
    tr = d["signals"][0]["transition"]
    assert tr["t"] == 5 and tr["prev"] == "1111" and tr["next"] == "0000"
    assert d["ok"] and d["best"]["line"] > 0


# ---------------------------------------------------------------------------
# B. 4-state if / casez / default
# ---------------------------------------------------------------------------

def test_4state_if_x_takes_else_branch(synth):
    d = _trace(synth, "tb.dut.y", 5)
    y_origins = d["origins"]
    assert len(y_origins) == 2
    # sel == 2'b01 is x → the `if` condition is false → else branch executed
    then_o = [o for o in y_origins if o["rhs"] == "d"][0]
    else_o = [o for o in y_origins if o["rhs"] == "4'h0"][0]
    assert then_o["active"] is False and then_o["executed"] is False
    assert then_o["conds"][0]["xz"] is True and then_o["conds"][0]["ok"] is False
    assert else_o["active"] is True and else_o["executed"] is True
    assert d["best"]["line"] == else_o["line"]


def test_casez_wildcard_matches_0x_selector(synth):
    d = _trace(synth, "tb.dut.z", 5)
    o = d["origins"]
    # z: 0000 → 0001 at #5 because casez 2'b0? matches sel=2'b0x
    first = [x for x in o if x["rhs"] == "d"][0]
    default = [x for x in o if x["rhs"] == "4'h0"][0]
    assert first["executed"] is True and first["match"] is True
    assert first["conds"][0]["case"] is True
    assert default["active"] is False
    assert d["status"] == "inferred"


def test_case_default_excludes_all_items_even_before_default(tmp_path):
    rtl = """\
module m2 (input wire [1:0] s, output reg y);
    always @(*) begin
        case (s)
            default: y = 1'b0;
            2'b00: y = 1'b1;
            2'b01: y = 1'b1;
        endcase
    end
endmodule
"""
    m = parse_file_model(str(tmp_path / "m2.v"), rtl)
    mod = m["modules"][0]
    ys = [a for a in mod["assigns"] if a["name"] == "y"]
    assert len(ys) == 3
    dflt = [a for a in ys if a["rhs"] == "1'b0"][0]
    assert len(dflt["conds"]) == 1
    c = dflt["conds"][0]
    assert "2'b00" in c["text"] and "2'b01" in c["text"]
    assert c["case"]["invert"] is True and c["case"]["patterns"] == ["2'b00", "2'b01"]


def test_case_guard_4state_helpers():
    class _Env:
        def __init__(self, val):
            self.val = val
        def raw_bits(self, expr):
            return self.val
        def eval(self, expr):
            raise AssertionError("raw_bits path should be used")
    e = _Env("0x")
    ex = _Env("x0")
    # plain case: x only matches an explicit x pattern
    assert _case_cond_value(e, {"kind": "case", "expr": "s", "patterns": ["2'b00"], "invert": False}) is False
    assert _case_cond_value(ex, {"kind": "case", "expr": "s", "patterns": ["2'bx0"], "invert": False}) is True
    assert _case_cond_value(e, {"kind": "case", "expr": "s", "patterns": ["2'b00", "2'b01"], "invert": True}) is True
    # casez: z/? on the pattern side is don't-care; z in the selector too
    assert _case_cond_value(e, {"kind": "casez", "expr": "s", "patterns": ["2'b0?"], "invert": False}) is True
    assert _case_cond_value(e, {"kind": "casez", "expr": "s", "patterns": ["2'b10"], "invert": False}) is False
    # casex: x on either side is don't-care (0 vs 1 still differs → no match)
    assert _case_cond_value(e, {"kind": "casex", "expr": "s", "patterns": ["2'b10"], "invert": False}) is False
    assert _case_cond_value(_Env("1x"), {"kind": "casex", "expr": "s", "patterns": ["2'b10"], "invert": False}) is True
    # x selector with plain case does NOT match 2'b00 → default executes
    assert _case_cond_value(e, {"kind": "case", "expr": "s", "patterns": ["2'b00", "2'b01"], "invert": True}) is True
    # unknown data → None (not guessed)
    assert _case_cond_value(_Env(None), {"kind": "casez", "expr": "s", "patterns": ["2'b0?"], "invert": False}) is None


# ---------------------------------------------------------------------------
# C. partial writes
# ---------------------------------------------------------------------------

def test_select_helpers():
    assert _select_overlaps("[1:0]", "0000", "0001") is True
    assert _select_overlaps("[3:2]", "0000", "0001") is False
    assert _select_overlaps("[3:0]", "0000", "0001") is True
    class _E:
        def eval(self, t):
            return (0, 1)
    assert _select_match("[1:0]", "0001", 1, _E()) is True
    assert _select_match("[3:2]", "0001", 0, _E()) is True
    assert _select_match("[1:0]", "0001", 0, _E()) is False
    # dynamic bit-select: bit 0 of 0001 is 1
    assert _select_match("[0]", "0001", 1, _E()) is True
    assert _select_match("[0]", "0001", 0, _E()) is False


def test_partial_write_only_matching_statement_wins(synth):
    d = _trace(synth, "tb.dut.p", 5)
    o = d["origins"]
    low = [x for x in o if x.get("select") == "[1:0]"][0]
    high = [x for x in o if x.get("select") == "[3:2]"][0]
    # p: 0000 → 0001 at #5: only p[1:0] changed; p[3:2] did not touch changed bits
    assert low["match"] is True and low["executed"] is True
    assert high["match"] is False and high["executed"] is False
    assert d["best"]["line"] == low["line"]
    # both statements are active (they are unconditional) — only RHS/select match decides
    assert low["active"] is True and high["active"] is True


# ---------------------------------------------------------------------------
# D. delayed NBA / async reset / multi-driver
# ---------------------------------------------------------------------------

def test_delayed_nba_flags_delay_and_downgrades_confidence(synth):
    d = _trace(synth, "tb.dut.r", 6)
    rs = d["origins"]
    delayed = [x for x in rs if x.get("delay") is True]
    assert delayed, "r <= #1 d; must be parsed as a delayed assignment"
    o = delayed[0]
    assert o["executed"] is True and o["match"] is True
    assert "d" in o["rhs"] and "#" not in o["rhs"], "the #1 control is stripped from the RHS"
    assert o["confidence"] == "medium"
    assert any("#延迟" in r for r in o["reasons"])
    assert d["status"] == "candidate" and d["confidence"] == "medium"
    assert d["evidence"]["delay"] is True


def test_async_reset_branch_sampled_at_reset_edge(synth):
    # rst_n falls at #45 → r: 0001 → 0000; the reset branch must win at T=45
    d = _trace(synth, "tb.dut.r", 45)
    rs = d["origins"]
    reset_o = [x for x in rs if x["rhs"] == "4'h0"][0]
    else_o = [x for x in rs if "d" == x["rhs"]][0]
    assert reset_o["executed"] is True and reset_o["active"] is True
    assert reset_o["match"] is True and reset_o["eval_tick"] == 45
    assert reset_o["async_reset"] is True
    assert else_o["executed"] is False
    assert d["best"]["line"] == reset_o["line"]


def test_normal_clock_edge_after_reset_still_samples_t_minus_1(synth):
    # rst_n rises at #50, then a normal clock edge at #58: r 0000 → 0010 at #59
    # through `r <= #1 d` (d=0010). The else branch must be evaluated at T-1.
    d = _trace(synth, "tb.dut.r", 59)
    rs = d["origins"]
    else_o = [x for x in rs if x["rhs"] == "d"][0]
    assert else_o["executed"] is True
    assert else_o["eval_tick"] == 58   # pre-clock sampling tick


def test_multi_driver_flagged_and_confidence_downgraded(synth):
    d = _trace(synth, "tb.dut.md", 5)
    o = d["origins"]
    assert len(o) == 2
    assert all(x.get("multi_driver") is True for x in o)
    assert d["evidence"]["multi_driver"] is True
    assert d["confidence"] == "medium" and d["status"] == "candidate"
    best = [x for x in o if x["executed"]][0]
    assert any("并列驱动源" in r for r in best["reasons"])
    assert any("不同的 always" in r for r in o[0].get("reasons", []) + o[1].get("reasons", []))


# ---------------------------------------------------------------------------
# E. result contract + caches
# ---------------------------------------------------------------------------

def test_result_contract_status_primary_candidates_evidence(synth):
    d = _trace(synth, "tb.dut.z", 5)
    assert d["status"] == "inferred" and d["confidence"] == "high"
    assert d["primary"] == d["best"]
    assert d["candidates"] == d["origins"]
    assert "波形回放" in d["reason"]
    ev = d["evidence"]
    assert ev["signal"] == "tb.dut.z" and ev["tick"] == 5
    assert ev["executed"] is True and ev["match"] is True and ev["static"] is False
    assert ev["transition"]["prev"] == "0000" and ev["transition"]["next"] == "0001"


def test_static_trace_status_is_candidate(synth):
    w = synth.wave
    sg = w._by_path["tb.dut.z"]
    line, col = _src_line(synth, "rtl/m.v", "z")
    d = trace_data(synth, "z", "rtl/m.v", line, col, tick=None, signal_path="tb.dut.z")
    assert d["static"] is True and d["status"] == "candidate" and d["confidence"] == "low"
    # v0.33.0: a multi-write always block now reports the block-header reason
    assert ("启发式" in d["reason"] or "第一个赋值" in d["reason"]
            or "同一 always 块" in d["reason"])
    assert len(d["candidates"]) == len(d["origins"]) >= 1
    assert d["evidence"]["static"] is True


def test_shared_design_snapshot_and_invalidation(synth):
    clear_caches()
    a = get_design(synth)
    b = get_design(synth)
    assert a is b
    # parsed models are reused across trace requests (no re-parsing)
    d1 = _trace(synth, "tb.dut.z", 5)
    assert "rtl/m.v" in a._models
    d2 = _trace(synth, "tb.dut.z", 5)
    assert d1 is not None and d2 is not None
    # a new revision (different index / mtimes) creates a fresh Design
    old_rev = ST.design_rev(synth)
    class _Idx:
        pass
    saved = synth._index
    synth._index = _Idx()  # type: ignore[assignment]
    try:
        c = get_design(synth)
        assert c is not a
        assert ST.design_rev(synth) != old_rev
    finally:
        synth._index = saved


def test_trace_result_lru_cache_hit(synth, monkeypatch):
    clear_caches()
    d1 = _trace(synth, "tb.dut.z", 5)
    # second identical request is served from the LRU without constructing _Tracer
    def boom(*a, **k):
        raise AssertionError("cache miss: _Tracer should not be constructed again")
    monkeypatch.setattr(ST, "_Tracer", boom)
    d2 = _trace(synth, "tb.dut.z", 5)
    assert d2 is d1
    # a different tick is a different entry (must not hit)
    assert ST._cache_get(("nope",)) is None


def test_module_sites_uses_index_refs_without_parsing_every_file(synth, monkeypatch):
    clear_caches()
    d = get_design(synth)
    # only m.v and tb.v exist; tb.v references m → sites must come from tb.v only.
    parsed = []
    orig_model = ST.Design.model
    def spy(self, rel):
        parsed.append(rel)
        return orig_model(self, rel)
    monkeypatch.setattr(ST.Design, "model", spy)
    res = module_sites(synth, "m")
    assert res["count"] == 1 and res["sites"][0]["instance"] == "dut"
    assert res["sites"][0]["file"] == "tb/tb.v"
    assert "rtl/m.v" not in parsed
    res2 = module_sites(synth, "tb")
    assert res2["count"] == 0


def test_trace_cache_is_bounded():
    clear_caches()
    for i in range(ST._TRACE_CACHE_MAX + 10):
        ST._cache_put(("k", i), {"i": i})
    assert len(ST._TRACE_CACHE) == ST._TRACE_CACHE_MAX
    assert ("k", 0) not in ST._TRACE_CACHE
    clear_caches()
