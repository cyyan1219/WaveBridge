"""QA: WaveData query semantics (changes_in / value_at / sample / edges / stats / resolve / search)."""
from __future__ import annotations

import pytest

from qa_helpers import FIVE_CHANGE_VCD, make_run_dir
from wavebridge.wave import WaveData

# A slightly richer 4-state fixture:
#   a  : 1-bit, 0@0,1@10,0@20,1@30,0@40   (ends 0)
#   b  : 4-bit, 0000@0,0001@10,0010@20,0011@30,0100@40
#   cnt: 8-bit, xxxxxxxx@0, 00000001@5, 00000010@15, xxxxxxxx@25, 00000011@35, 00000011@45
#   zz : 4-bit, zzzz@0, 0000@5, zzzz@15, 1111@25
RICH_VCD = """\
$timescale 1ns $end
$scope module tb $end
$var wire 1 ! a $end
$var wire 4 " b [3:0] $end
$var wire 8 # cnt [7:0] $end
$var wire 4 $ zz [3:0] $end
$scope module dut $end
$var wire 8 % q [7:0] $end
$upscope $end
$scope module u_small $end
$var wire 8 & q [7:0] $end
$upscope $end
$scope module other $end
$var wire 1 ' a $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
b0000 "
bxxxxxxxx #
bzzzz $
b0 %
b0 &
1'
#5
b1 #
b0000 $
#10
1!
b0001 "
#15
b10 #
bzzzz $
#20
0!
b0010 "
#25
bxxxxxxxx #
b1111 $
#30
1!
b0011 "
#35
b11 #
b10000000 %
#40
0!
b0100 "
#45
b11 #
b11111111 &
"""


@pytest.fixture(scope="module")
def rich(qa_tmp):
    rd = make_run_dir(qa_tmp, RICH_VCD, run_id="qa-rich")
    wd = WaveData.from_vcd(str(rd / "wave.vcd"))
    assert wd is not None
    return wd


@pytest.fixture(scope="module")
def five(qa_tmp):
    rd = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-five-wave")
    return WaveData.from_vcd(str(rd / "wave.vcd"))


# ---------------------------------------------------------------------------
# changes_in: carried-in semantics at exact boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "start,end,expected_times",
    [
        (10, 20, [10, 20]),           # start exactly on a change point -> that change is the carried-in entry
        (11, 20, [10, 20]),
        (9, 20, [0, 10, 20]),
        (0, 0, [0]),
        (0, 9, [0]),
        (26, 39, [20, 30]),
        (40, 40, [40]),
        (40, 100, [40]),
        (41, 100, [40]),
        (100, 200, [40]),             # window entirely after the end -> last value carried in
        (-10, 0, [0]),
    ],
)
def test_changes_in_five_change_boundaries(five, start, end, expected_times):
    ev = five.changes_in("!", start, end)
    assert [t for t, _ in ev] == expected_times
    # a is high exactly during [10,20) and [30,40)
    assert all(v == ("1" if t in (10, 30) else "0") for t, v in ev)
    assert ev[0][1] == five.value_at("!", max(start, 0))


def test_changes_in_exact_change_point_carries_that_changes_value(five):
    # start == 10 is itself a change point: the carried-in entry is the *new* value (1@10),
    # and it must appear exactly once.
    ev = five.changes_in("!", 10, 30)
    assert ev == [[10, "1"], [20, "0"], [30, "1"]]
    assert ev[0][1] == five.value_at("!", 10)
    # start just before a change point: previous value is carried in, change is appended
    ev = five.changes_in("!", 9, 10)
    assert ev == [[0, "0"], [10, "1"]]
    # start just after: same two entries, no duplicate of the t=10 point
    ev = five.changes_in("!", 11, 30)
    assert ev == [[10, "1"], [20, "0"], [30, "1"]]


def test_changes_in_no_duplicate_at_start_and_values_consistent_with_value_at(five):
    for start in range(0, 55):
        for end in (start, start + 1, start + 7, start + 20, 40):
            ev = five.changes_in("!", start, end)
            assert ev, (start, end)
            assert ev[0][0] <= start, (start, end, ev)
            assert ev[0][1] == five.value_at("!", start), (start, end, ev)
            # strictly increasing times, all <= end
            times = [t for t, _ in ev]
            assert times == sorted(times) and len(times) == len(set(times)), ev
            assert times[-1] <= end, (start, end, ev)
            # last entry equals the value at end (for end >= start)
            assert ev[-1][1] == five.value_at("!", end), (start, end, ev)


def test_changes_in_multi_bit_and_4state(rich):
    ev = rich.changes_in(rich.resolve("tb.cnt"), 0, 45)
    # t=45 repeats the value held since t=35, so it is not stored as a change
    assert ev == [
        [0, "xxxxxxxx"], [5, "00000001"], [15, "00000010"], [25, "xxxxxxxx"],
        [35, "00000011"],
    ]
    # at t=1 the value is 1 (carried into [1, 6]) and it must not be repeated
    assert rich.changes_in(rich.resolve("tb.cnt"), 1, 6) == [[0, "xxxxxxxx"], [5, "00000001"]]
    # 4-state value at start exactly on unknown
    assert rich.changes_in(rich.resolve("tb.zz"), 25, 30) == [[25, "1111"]]
    assert rich.changes_in(rich.resolve("tb.zz"), 5, 15) == [[5, "0000"], [15, "zzzz"]]


def test_changes_in_max_total_truncates_to_prefix(five):
    ev = five.changes_in("!", 0, 40, max_total=3)
    assert ev == [[0, "0"], [10, "1"], [20, "0"]]
    # helper never returns empty for a valid signal
    assert five.changes_in("!", 0, 40, max_total=1) == [[0, "0"]]


def test_changes_in_unknown_signal_is_empty(five):
    assert five.changes_in("does-not-exist", 0, 100) == []
    assert five.changes_in("tb.ghost", 0, 100) == []


# ---------------------------------------------------------------------------
# value_at boundaries
# ---------------------------------------------------------------------------

def test_value_at_boundaries(five):
    assert five.value_at("!", 0) == "0"
    for t in (-1, -100, -(10**18)):
        # QA-14 fixed: simulation time starts at 0, so before 0 the value is unknown.
        assert five.value_at("!", t) == "x"
    assert five.value_at('"', -1) == "xxxx"      # wider signal -> one x per bit
    assert five.value_at("!", 9) == "0"
    assert five.value_at("!", 10) == "1"
    assert five.value_at("!", 19) == "1"
    assert five.value_at("!", 20) == "0"
    assert five.value_at("!", 40) == "0"
    assert five.value_at("!", 41) == "0"             # t == end
    assert five.value_at("!", 41) == five.value_at("!", 10**15)  # t > end -> last value
    assert five.value_at("!", 10**15) == "0"
    # by id and full path resolve to the same value; a bare name/suffix must go through resolve()
    assert five.value_at("tb.a", 10) == "1"
    assert five.value_at(five.resolve("a"), 10) == "1"
    with pytest.raises(KeyError):
        five.value_at("a", 10)      # value_at only accepts id or path, not a bare suffix
    with pytest.raises(KeyError):
        five.value_at("nope", 0)


def test_value_at_nonzero_start_unknown_before_first_sample(qa_tmp):
    rd = make_run_dir(qa_tmp, "$timescale 1ns $end\n$scope module tb $end\n$var wire 4 ! a [3:0] $end\n$upscope $end\n$enddefinitions $end\n#100\nb1010 !\n", run_id="qa-nz-wave")
    wd = WaveData.from_vcd(str(rd / "wave.vcd"))
    assert wd.value_at("!", 0) == "xxxx"
    assert wd.value_at("!", 99) == "xxxx"
    assert wd.value_at("!", 100) == "1010"
    assert wd.value_at("!", 101) == "1010"
    assert wd.start_time == 0 and wd.end_time == 100


# ---------------------------------------------------------------------------
# sample
# ---------------------------------------------------------------------------

def test_sample_empty_times_and_empty_ids(five):
    assert five.sample(["!"], []) == {"!": []}
    assert five.sample([], [0, 10]) == {}
    # duplicates and unsorted times are preserved 1:1 in the output order
    out = five.sample(["!"], [30, 10, 10, 0, 30, -1])
    # duplicates/unsorted times are preserved 1:1; negative time -> unknown ('x', QA-14 fix)
    assert out["!"] == ["1", "1", "1", "0", "1", "x"]
    assert five.sample(['"'], [-5, 0])['"'] == ["xxxx", "0000"]


def test_sample_unknown_ids_skipped_and_aliases(five):
    out = five.sample(["!", "nope", "tb.a", "tb.b"], [0, 10, 25, 1000])
    assert set(out) == {"!", '"', "tb.a", "tb.b"} or set(out) == {"!", '"'}
    # resolved duplicates are keyed by the canonical id
    assert out["!"] == ["0", "1", "0", "0"]
    vals = five.sample(["tb.a"], [0, 10, 25, 1000])
    assert list(vals) == [five.resolve("tb.a")]
    assert vals[five.resolve("tb.a")] == ["0", "1", "0", "0"]


def test_sample_rich_4state(rich):
    ids = [rich.resolve("tb.a"), rich.resolve("tb.b"), rich.resolve("tb.cnt"), rich.resolve("tb.zz"), rich.resolve("tb.dut.q")]
    times = [-5, 0, 5, 10, 25, 35, 45, 999]
    vals = rich.sample(ids, times)
    a = rich.resolve("tb.a")
    b = rich.resolve("tb.b")
    cnt = rich.resolve("tb.cnt")
    zz = rich.resolve("tb.zz")
    q = rich.resolve("tb.dut.q")
    # t=-5 is before simulation time 0 -> unknown, with one x/z per bit of the signal's width
    assert vals[a] == ["x", "0", "0", "1", "0", "1", "0", "0"]
    assert vals[b] == ["xxxx", "0000", "0000", "0001", "0010", "0011", "0100", "0100"]
    assert vals[cnt] == ["xxxxxxxx", "xxxxxxxx", "00000001", "00000001", "xxxxxxxx", "00000011", "00000011", "00000011"]
    # t<0 is "before simulation time 0" -> unknown (x), not the t=0 value (0/1/z as applicable)
    assert vals[zz] == ["xxxx", "zzzz", "0000", "0000", "1111", "1111", "1111", "1111"]
    assert vals[q] == ["xxxxxxxx"] + ["00000000"] * 4 + ["10000000", "10000000", "10000000"]


# ---------------------------------------------------------------------------
# edges: rise / fall / any on multi-bit and x/z
# ---------------------------------------------------------------------------

def test_edges_1bit_rise_fall_any(five):
    rises = five.edges("!", 0, 40, kind="rise")
    falls = five.edges("!", 0, 40, kind="fall")
    anys = five.edges("!", 0, 40, kind="any")
    assert [e["t"] for e in rises] == [10, 30]
    assert [e["t"] for e in falls] == [20, 40]
    assert [e["t"] for e in anys] == [10, 20, 30, 40]
    assert rises[0] == {"t": 10, "from": "0", "to": "1"}
    assert falls[0] == {"t": 20, "from": "1", "to": "0"}
    # window excludes the event exactly at start and includes the event at end
    assert [e["t"] for e in five.edges("!", 10, 30, kind="any")] == [20, 30]
    assert [e["t"] for e in five.edges("!", 11, 29, kind="any")] == [20]
    assert five.edges("!", 40, 40, kind="any") == []
    assert five.edges("!", 41, 100, kind="any") == []
    assert five.edges("!", 0, 40, kind="any", max_events=2) == [
        {"t": 10, "from": "0", "to": "1"}, {"t": 20, "from": "1", "to": "0"},
    ]


def test_edges_multibit_rise_fall_only_all_ones_all_zeros(rich):
    b = rich.resolve("tb.b")           # 0000 -> 0001 -> 0010 -> 0011 -> 0100 (never all ones)
    assert rich.edges(b, 0, 40, kind="rise") == []
    assert rich.edges(b, 0, 40, kind="fall") == []
    assert [e["t"] for e in rich.edges(b, 0, 40, kind="any")] == [10, 20, 30, 40]
    assert rich.edges(b, 0, 40, kind="any")[0] == {"t": 10, "from": "0000", "to": "0001"}

    zz = rich.resolve("tb.zz")         # zzzz -> 0000 (t5) -> zzzz (t15) -> 1111 (t25)
    assert [e["t"] for e in rich.edges(zz, 0, 30, kind="fall")] == []   # zzzz->0000 is NOT a 1->0 fall
    assert rich.edges(zz, 0, 30, kind="rise") == []                      # zzzz->1111 is NOT a 0->1 rise
    anyz = rich.edges(zz, 0, 30, kind="any")
    assert [(e["t"], e["from"], e["to"]) for e in anyz] == [
        (5, "zzzz", "0000"), (15, "0000", "zzzz"), (25, "zzzz", "1111"),
    ]

    cnt = rich.resolve("tb.cnt")       # xxxxxxxx@0 -> 1@5 -> 2@15 -> x@25 -> 3@35
    assert [e["t"] for e in rich.edges(cnt, 0, 35, kind="rise")] == []
    assert [e["t"] for e in rich.edges(cnt, 0, 35, kind="fall")] == []
    assert [e["t"] for e in rich.edges(cnt, 0, 35, kind="any")] == [5, 15, 25, 35]


def test_edges_multibit_true_all_ones_rise_from_zero(qa_tmp):
    # 0000 -> 1111 -> 0111 -> 1111 -> 0000:
    # rise = 0..0 -> 1..1 only, fall = 1..1 -> 0..0 only (0111 is neither all-ones nor all-zeros)
    vcd = "$timescale 1ns $end\n$scope module tb $end\n$var wire 4 ! a [3:0] $end\n$upscope $end\n$enddefinitions $end\n#0\nb0000 !\n#5\nb1111 !\n#10\nb0111 !\n#15\nb1111 !\n#20\nb0000 !\n"
    wd = WaveData.from_vcd(str(make_run_dir(qa_tmp, vcd, run_id="qa-edge4").joinpath("wave.vcd")))
    # 0111 -> 1111 is not 0..0 -> 1..1, so t=15 is NOT a rise; only 0000 -> 1111 at t=5 is.
    assert [e["t"] for e in wd.edges("!", 0, 20, kind="rise")] == [5]
    assert [e["t"] for e in wd.edges("!", 0, 20, kind="fall")] == [20]
    assert [e["t"] for e in wd.edges("!", 0, 20, kind="any")] == [5, 10, 15, 20]


def test_edges_unknown_kind_and_unknown_signal(five):
    # unknown kind currently behaves like "any" (QA-17: input not validated)
    assert [e["t"] for e in five.edges("!", 0, 40, kind="bogus")] == [10, 20, 30, 40]
    assert five.edges("nope", 0, 40) == []
    with pytest.raises(KeyError):
        five.value_at("nope", 0)


# ---------------------------------------------------------------------------
# stats: transitions definition at window boundaries
# ---------------------------------------------------------------------------

def test_stats_transitions_window_boundaries(five):
    cases = [
        # start, end, expected transitions (changes strictly after start and <= end)
        (0, 40, 4),
        (0, 10, 1),
        (9, 10, 1),
        (10, 10, 0),     # the event at start is the carried-in value, not a transition
        (10, 20, 1),
        (10, 19, 0),
        (11, 20, 1),
        (11, 19, 0),
        (20, 30, 1),
        (40, 40, 0),
        (41, 100, 0),
        (0, 9, 0),
    ]
    for start, end, n in cases:
        st = five.stats("!", start, end)
        assert st["transitions"] == n, (start, end, st)
        assert st["touched"] == (n > 0), (start, end, st)


def test_stats_values_and_x_handling(rich):
    st = rich.stats(rich.resolve("tb.cnt"), 0, 45)
    assert st["transitions"] == 4
    assert st["has_x"] is True and st["min"] is None and st["max"] is None
    assert st["first"] == "xxxxxxxx" and st["last"] == "00000011"
    # window [15,20]: the value 2 is carried in at t=15 and never changes inside -> no X, numeric
    st = rich.stats(rich.resolve("tb.cnt"), 15, 20)
    assert st["transitions"] == 0 and st["touched"] is False and st["has_x"] is False
    assert (st["min"], st["max"]) == (2, 2) and st["first"] == "00000010" and st["last"] == "00000010"
    # [15,35] spans 2 -> x -> 3: transitions counted, has_x true, numeric min/max withheld
    st = rich.stats(rich.resolve("tb.cnt"), 15, 35)
    assert st["transitions"] == 2 and st["has_x"] is True and st["min"] is None and st["max"] is None
    assert st["first"] == "00000010" and st["last"] == "00000011"
    st = rich.stats(rich.resolve("tb.b"), 0, 40)
    assert (st["min"], st["max"], st["transitions"], st["has_x"]) == (0, 4, 4, False)
    # window that starts after X ends and has no X
    st = rich.stats(rich.resolve("tb.zz"), 26, 40)
    assert st["has_x"] is False and st["min"] == 15 and st["max"] == 15 and st["transitions"] == 0
    # X only in carried-in value at start
    st = rich.stats(rich.resolve("tb.cnt"), 1, 5)
    assert st["has_x"] is True and st["min"] is None and st["transitions"] == 1
    # Z counts as non-numeric too
    st = rich.stats(rich.resolve("tb.zz"), 0, 5)
    assert st["has_x"] is True and st["min"] is None and st["max"] is None


def test_stats_inverted_window_returns_zero(qa_tmp):
    rd = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-inv")
    wd = WaveData.from_vcd(str(rd / "wave.vcd"))
    st = wd.stats("!", 30, 10)   # start > end: no events in [30,10]
    assert st["touched"] is False and st["transitions"] == 0
    assert st["min"] is None and st["max"] is None and st["first"] is None


def test_stats_unknown_signal_returns_empty_dict(five):
    assert five.stats("nope", 0, 40) == {}


# ---------------------------------------------------------------------------
# resolve / search / scope
# ---------------------------------------------------------------------------

def test_resolve_ambiguity_short_name_returns_none(rich):
    # two signals named "q" in different scopes -> short name is ambiguous
    assert rich.resolve("q") is None
    assert rich.resolve("tb.dut.q") is not None
    assert rich.resolve("tb.u_small.q") is not None
    assert rich.resolve("dut.q") is not None
    assert rich.resolve("u_small.q") is not None
    # suffix that matches both tb.a and tb.other.a
    assert rich.resolve("a") is None
    assert rich.resolve("other.a") is not None
    assert rich.resolve("tb.other.a") is not None
    # unique suffix is accepted
    assert rich.resolve("cnt") == rich.resolve("tb.cnt")
    # nonexistent / empty
    assert rich.resolve("nope") is None
    assert rich.resolve("") is None
    assert rich.resolve("tb.dut.q.extra") is None


def test_resolve_many_dedupes_and_ignores_unknown(rich):
    q = rich.resolve("tb.dut.q")
    a = rich.resolve("tb.a")
    out = rich.resolve_many(["tb.dut.q", q, "q", " tb.a ", "nope", "", a])
    assert out == [q, a]
    assert rich.resolve_many([]) == []


def test_resolve_alias_signal_and_value_at(five):
    assert five.resolve("a") == five.resolve("tb.a") == "!"
    assert five.value_at("tb.a", 10) == five.value_at("!", 10) == "1"


def test_search_empty_query_scope_filter_and_case(rich):
    all_sigs = rich.search("")
    assert len(all_sigs) == len(rich.signals) == 7
    assert [s.path for s in all_sigs] == sorted(
        [s.path for s in rich.signals], key=lambda p: __import__("wavebridge.wave", fromlist=["_natural_key"])._natural_key(p)
    )
    # case-insensitive match on path or name
    assert {s.path for s in rich.search("CNT")} == {"tb.cnt"}
    assert {s.path for s in rich.search("Q")} == {"tb.dut.q", "tb.u_small.q"}
    assert rich.search("zzz-nope") == []
    # whitespace-only q behaves like empty
    assert len(rich.search("   ")) == 7
    # scope filter: exact scope + descendants, not siblings
    assert {s.path for s in rich.search("", scope="tb.dut")} == {"tb.dut.q"}
    assert {s.path for s in rich.search("", scope="tb")} >= {"tb.a", "tb.dut.q", "tb.u_small.q"}
    assert {s.path for s in rich.search("q", scope="tb.dut")} == {"tb.dut.q"}
    assert rich.search("a", scope="tb.dut") == []
    assert {s.path for s in rich.search("", scope="tb.other")} == {"tb.other.a"}
    # scope that is a name prefix but not a hierarchy boundary must not match
    assert rich.search("", scope="tb.du") == []
    # limit
    assert len(rich.search("", limit=3)) == 3
    assert rich.search("", limit=0) == []


def test_scopes_and_natural_sort(rich):
    sc = rich.scopes()
    assert sc[:2] == ["tb", "tb.dut"]
    assert set(sc) == {"tb", "tb.dut", "tb.u_small", "tb.other"}
    # natural ordering: q in dut before q in u_small
    names = [s.path for s in rich.search("q")]
    assert names == ["tb.dut.q", "tb.u_small.q"]


def test_summary_and_end_time(five):
    sm = five.summary()
    assert sm["format"] == "vcd" and sm["file"] == "wave.vcd"
    assert sm["start"] == 0 and sm["end"] == 40 and sm["duration"] == 40
    assert sm["signal_count"] == 2
    assert sm["timescale"] == {"value": 1, "unit": "ns", "text": "1ns", "fs": 1_000_000}


def test_changed_signals_activity_ranking(five):
    ch = five.changed_signals(0, 40)
    assert [c["path"] for c in ch] == ["tb.a", "tb.b"]
    assert all(c["transitions"] == 4 for c in ch)
    assert five.changed_signals(0, 9) == []
    assert five.changed_signals(10, 10) == []
    assert [c["path"] for c in five.changed_signals(10, 20)] == ["tb.a", "tb.b"]


def test_wave_data_with_no_signals_is_safe(qa_tmp):
    rd = make_run_dir(qa_tmp, "$timescale 1ns $end\n$enddefinitions $end\n", run_id="qa-empty-wave")
    wd = WaveData.from_vcd(str(rd / "wave.vcd"))
    assert len(wd) == 0 and wd.search("") == [] and wd.scopes() == []
    assert wd.changes_in("x", 0, 1) == [] and wd.stats("x", 0, 1) == {}
    assert wd.edges("x", 0, 1) == [] and wd.sample(["x"], [0]) == {}
    assert wd.changed_signals(0, 1) == []
    with pytest.raises(KeyError):
        wd.value_at("x", 0)
