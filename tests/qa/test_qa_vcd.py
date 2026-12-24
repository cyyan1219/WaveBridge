"""QA: VCD parser edge cases (tests/qa — independent of tests/test_core.py)."""
from __future__ import annotations

import pytest

from qa_helpers import make_run_dir  # noqa: F401  (ensures src/ on sys.path)
from wavebridge import vcd
from wavebridge.vcd import VcdError, parse_vcd
from wavebridge.wave import WaveData


def write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_text(text, encoding=encoding, newline="\n")
    return str(p)


HEADER_1BIT_4BIT = (
    "$timescale 1ns $end\n"
    "$scope module tb $end\n"
    "$var wire 1 ! a $end\n"
    '$var wire 4 " b [3:0] $end\n'
    "$upscope $end\n"
    "$enddefinitions $end\n"
)


# ---------------------------------------------------------------------------
# same-timestamp multiple values / dump modifiers
# ---------------------------------------------------------------------------

def test_same_timestamp_last_value_wins_and_compacts(tmp_path):
    p = write(
        tmp_path,
        "same.vcd",
        HEADER_1BIT_4BIT
        + "#0\n0!\nb0000 \"\n#10\n1!\nb0001 \"\n#10\n0!\nb0010 \"\n#10\n1!\nb1111 \"\n"
        + "#20\n0!\nb1111 \"\n",
    )
    parsed = parse_vcd(p)
    # at #10 only the final values survive -> ! is 1, b is 1111
    assert parsed.changes["!"] == [(0, "0"), (10, "1"), (20, "0")]
    assert parsed.changes['"'] == [(0, "0000"), (10, "1111")]
    wd = WaveData.from_vcd(p)
    assert wd.value_at("!", 9) == "0"
    assert wd.value_at("!", 10) == "1"
    assert wd.value_at('"', 10) == "1111"


def test_same_timestamp_revert_to_previous_value_is_dropped(tmp_path):
    p = write(
        tmp_path,
        "revert.vcd",
        HEADER_1BIT_4BIT + "#0\n0!\n#10\n1!\n#10\n0!\n#20\n1!\n",
    )
    parsed = parse_vcd(p)
    # 0 -> 1 -> 0 at the same timestamp is a no-op; only 0@0 and 1@20 remain.
    assert parsed.changes["!"] == [(0, "0"), (20, "1")]


def test_multiple_value_changes_on_one_body_line(tmp_path):
    p = write(
        tmp_path,
        "multi.vcd",
        HEADER_1BIT_4BIT
        + "#0\n$dumpvars\n0! b1010 \" $end\n#5\n1! b0011 \"\n#10\n$dumpall\n0! b0101 \" $end\n",
    )
    parsed = parse_vcd(p)
    assert parsed.changes["!"] == [(0, "0"), (5, "1"), (10, "0")]
    assert parsed.changes['"'] == [(0, "1010"), (5, "0011"), (10, "0101")]


def test_dumpoff_dumpon_on_separate_lines(tmp_path):
    p = write(
        tmp_path,
        "dump.vcd",
        HEADER_1BIT_4BIT + "#0\n0!\nb0001 \"\n#5\n$dumpoff\nbx !\nbz \"\n$end\n#10\n$dumpon\n1!\nb0010 \"\n$end\n",
    )
    wd = WaveData.from_vcd(p)
    assert wd.changes["!"] == [(0, "0"), (5, "x"), (10, "1")]
    assert wd.changes['"'] == [(0, "0001"), (5, "zzzz"), (10, "0010")]
    assert wd.value_at("!", 7) == "x"
    assert wd.value_at('"', 7) == "zzzz"


def test_dumpoff_inline_with_end_token(tmp_path):
    p = write(
        tmp_path,
        "dump_inline.vcd",
        HEADER_1BIT_4BIT + "#0\n0!\n#5\n$dumpoff\nbx ! $end\n#10\n$dumpon\n1! $end\n#20\n0!\n",
    )
    wd = WaveData.from_vcd(p)
    assert wd.value_at("!", 0) == "0"
    assert wd.value_at("!", 5) == "x"
    assert wd.value_at("!", 10) == "1"
    assert wd.value_at("!", 20) == "0"


def test_multiline_comment_and_dumpall(tmp_path):
    p = write(
        tmp_path,
        "c.vcd",
        HEADER_1BIT_4BIT
        + "#0\n0!\nb0000 \"\n#5\n$comment line one\nline two with $ not end\nstill comment\n$end\nb1010 \"\n"
        + "#10\n$dumpall\n1!\nb1111 \"\n$end\n#15\n$comment single line $end\n0!\n",
    )
    parsed = parse_vcd(p)
    assert parsed.changes["!"] == [(0, "0"), (10, "1"), (15, "0")]
    assert parsed.changes['"'] == [(0, "0000"), (5, "1010"), (10, "1111")]


# ---------------------------------------------------------------------------
# header / hierarchy / identifiers
# ---------------------------------------------------------------------------

def test_header_directives_span_multiple_lines(tmp_path):
    p = write(
        tmp_path,
        "ml.vcd",
        "$date\n  today\n$end\n$version\n  qa 1.0\n$end\n$timescale\n  10 ps\n$end\n"
        "$scope module\n  tb\n$end\n$scope module\n  dut\n$end\n"
        "$var wire 8\n  ! bus\n  [7:0]\n$end\n$upscope $end\n$upscope $end\n$enddefinitions $end\n#0\nb1010 !\n",
    )
    parsed = parse_vcd(p)
    assert parsed.timescale.to_dict() == {"value": 10, "unit": "ps", "text": "10ps", "fs": 10_000}
    assert [v.path for v in parsed.vars] == ["tb.dut.bus"]
    v = parsed.vars[0]
    assert (v.width, v.msb, v.lsb) == (8, 7, 0)
    assert parsed.changes["!"] == [(0, "00001010")]
    assert parsed.date.strip() == "today" and "qa" in parsed.version


def test_generate_scopes_are_joined(tmp_path):
    p = write(
        tmp_path,
        "gen.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n$scope module blk $end\n"
        "$scope module g [7] $end\n$var wire 1 ! bit7 $end\n$upscope $end\n"
        "$scope module g [10] $end\n$var wire 1 \" bit10 $end\n$upscope $end\n"
        "$upscope $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\n0\"\n",
    )
    parsed = parse_vcd(p)
    assert [v.path for v in parsed.vars] == ["tb.blk.g[7].bit7", "tb.blk.g[10].bit10"]
    wd = WaveData.from_vcd(p)
    assert wd.resolve("tb.blk.g[7].bit7") == "!"


def test_dollar_id_and_escaped_identifiers(tmp_path):
    p = write(
        tmp_path,
        "kw.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 4 $ clk$ [3:0] $end\n"
        "$var wire 1 % \\foo.bar $end\n"
        "$var wire 1 & $ $end\n"
        "$upscope $end\n$enddefinitions $end\n"
        "#0\nb0000 $\n0%\n0&\n#5\nb1010 $\n1%\n1&\n",
    )
    parsed = parse_vcd(p)
    names = {v.vcd_id: v.name for v in parsed.vars}
    assert names["$"] == "clk$"
    assert names["%"] == "foo.bar"
    assert names["&"] == "$"
    assert [v.path for v in parsed.vars] == ["tb.clk$", "tb.foo.bar", "tb.$"]
    wd = WaveData.from_vcd(p)
    assert wd.value_at("$", 5) == "1010"
    assert wd.value_at("%", 5) == "1"
    assert wd.value_at("&", 5) == "1"
    assert wd.resolve("tb.clk$") == "$" and wd.resolve("tb.$") == "&"


def test_scalar_and_vector_normalisation(tmp_path):
    p = write(
        tmp_path,
        "norm.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 1 ! s $end\n"
        "$var wire 8 \" v [7:0] $end\n"
        "$var wire 4 # n [3:0] $end\n"
        "$var wire 4 $ pad [3:0] $end\n"
        "$var wire 4 % bad [3:0] $end\n"
        "$var wire 1 & upper $end\n"
        "$upscope $end\n$enddefinitions $end\n"
        "#0\n0!\nb1 \"\nb1 #\nb1_0_1 $\nb10?1 %\nZ&\n"
        "#5\n1!\nbX1Z \"\nb111111111 #\nbz $\nb0 %\nX&\n",
    )
    wd = WaveData.from_vcd(p)
    assert wd.value_at("!", 0) == "0" and wd.value_at("!", 5) == "1"
    assert wd.value_at('"', 0) == "00000001"        # leading zeros
    assert wd.value_at('"', 5) == "xxxxxx1z"         # leading X extended as x, lowercase
    assert wd.value_at("#", 0) == "0001"             # right-aligned
    assert wd.value_at("#", 5) == "1111"             # overlong value keeps LSBs
    assert wd.value_at("$", 0) == "0101"             # embedded underscores ignored
    assert wd.value_at("$", 5) == "zzzz"             # z extended
    assert wd.value_at("%", 0) == "10x1"             # invalid char -> x
    assert wd.value_at("&", 5) == "x"                # uppercase X/Z lowercased
    for sid in ("!", '"', "#", "$", "%", "&"):
        sig = wd.get(sid)
        for t in (0, 5):
            assert len(wd.value_at(sid, t)) == sig.width


def test_wide_bus_256_bits(tmp_path):
    ones = "1" * 256
    p = write(
        tmp_path,
        "wide.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n$var wire 256 ! w [255:0] $end\n$upscope $end\n"
        f"$enddefinitions $end\n#0\nb1 !\n#5\nb{ones} !\n#10\nbx !\n",
    )
    wd = WaveData.from_vcd(p)
    sig = wd.get("!")
    assert sig.width == 256 and sig.msb == 255 and sig.lsb == 0
    assert wd.value_at("!", 0) == "0" * 255 + "1"
    assert wd.value_at("!", 5) == ones
    assert wd.value_at("!", 10) == "x" * 256
    assert len(wd.value_at("!", 10)) == sig.width


def test_alias_ids_get_unique_ids_and_shared_changes(tmp_path):
    p = write(
        tmp_path,
        "alias.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 8 ! a [7:0] $end\n$var wire 8 ! b [7:0] $end\n"
        "$scope module sub $end\n$var wire 8 ! c [7:0] $end\n$upscope $end\n"
        "$upscope $end\n$enddefinitions $end\n#0\nb00001010 !\n#5\nb11110000 !\n",
    )
    wd = WaveData.from_vcd(p)
    ids = [s.id for s in wd.signals]
    assert len(ids) == len(set(ids)) == 3
    assert ids[0] == "!"
    assert all(s.id == "!" or "::!" in s.id for s in wd.signals)
    assert {s.path for s in wd.signals} == {"tb.a", "tb.b", "tb.sub.c"}
    # every alias resolves to the same value trace
    for path in ("tb.a", "tb.b", "tb.sub.c"):
        sid = wd.resolve(path)
        assert sid and wd.value_at(sid, 0) == "00001010"
        assert wd.changes_in(sid, 0, 5) == [[0, "00001010"], [5, "11110000"]]
    assert wd.get("tb.b").id == ids[1]
    assert wd.resolve("b") == ids[1] and wd.resolve("sub.c") == ids[2]
    assert {s.path for s in wd.search("c")} == {"tb.sub.c"}


def test_duplicate_declaration_same_path_is_deduplicated(tmp_path):
    p = write(
        tmp_path,
        "dup.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 1 ! a $end\n$var wire 1 ! a $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\n#5\n1!\n",
    )
    wd = WaveData.from_vcd(p)
    assert [s.path for s in wd.signals] == ["tb.a"]
    assert wd.value_at("tb.a", 5) == "1"


def test_noise_names_zero_and_one_are_skipped_when_more_vars_exist(tmp_path):
    p = write(
        tmp_path,
        "noise.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 1 ! 0 $end\n$var wire 1 \" 1 $end\n$var wire 1 # real_sig $end\n"
        "$upscope $end\n$enddefinitions $end\n#0\n0!\n1\"\n0#\n",
    )
    wd = WaveData.from_vcd(p)
    assert [s.path for s in wd.signals] == ["tb.real_sig"]


# ---------------------------------------------------------------------------
# empty / corrupt / limits
# ---------------------------------------------------------------------------

def test_empty_vcd_with_only_header(tmp_path):
    p = write(tmp_path, "empty.vcd", "$timescale 1ns $end\n$enddefinitions $end\n")
    parsed = parse_vcd(p)
    assert parsed.vars == [] and parsed.changes == {} and parsed.end_time == 0
    wd = WaveData.from_vcd(p)
    assert wd.signals == [] and len(wd) == 0
    assert wd.changes_in("!", 0, 100) == []
    with pytest.raises(KeyError):
        wd.value_at("!", 0)
    assert wd.search("", "", 10) == [] and wd.scopes() == []
    s = wd.summary()
    assert s["signal_count"] == 0 and s["end"] == 0 and s["duration"] == 0


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello world\nnot a vcd\n",
        "$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! a $end\n",
        "$enddefinitions $end\n#0\n0!\n",  # no vars at all (bogus body id) -> still parsable
    ],
)
def test_missing_enddefinitions_and_garbage(tmp_path, text):
    p = write(tmp_path, "bad.vcd", text)
    if text.startswith("$enddefinitions"):
        parsed = parse_vcd(p)  # header-only, body references undeclared id
        assert parsed.vars == []
        assert parsed.changes["!"] == [(0, "0")]  # tolerated, unknown width defaults to 1
    else:
        with pytest.raises(VcdError) as ei:
            parse_vcd(p)
        assert "enddefinitions" in str(ei.value) or "VCD" in str(ei.value)


def test_nonexistent_and_compressed_vcd_rejected(tmp_path):
    with pytest.raises(VcdError):
        parse_vcd(str(tmp_path / "nope.vcd"))
    gz = tmp_path / "x.vcd.gz"
    gz.write_bytes(b"\x1f\x8b\x08\x00")
    with pytest.raises(VcdError) as ei:
        parse_vcd(str(gz))
    assert "压缩" in str(ei.value) or "gzip" in str(ei.value)


def test_max_changes_exact_boundary(tmp_path):
    # 3 stored change records: (0,0), (1,1), (2,0); the no-op 0! at 2 is not stored.
    p = write(
        tmp_path,
        "mx.vcd",
        HEADER_1BIT_4BIT + "#0\n0!\n#1\n1!\n#2\n0!\n#3\n0!\n#4\n1!\n",
    )
    ok = parse_vcd(p, max_changes=4)
    assert ok.changes["!"] == [(0, "0"), (1, "1"), (2, "0"), (4, "1")]
    with pytest.raises(VcdError) as ei:
        parse_vcd(p, max_changes=3)
    assert "上限" in str(ei.value)
    # zero limit: even the very first stored change trips it
    with pytest.raises(VcdError):
        parse_vcd(p, max_changes=0)
    # None = unlimited
    assert len(parse_vcd(p, max_changes=None).changes["!"]) == 4


# ---------------------------------------------------------------------------
# time handling
# ---------------------------------------------------------------------------

def test_nonzero_start_time_is_normalised_to_unknown_at_t0(tmp_path):
    p = write(tmp_path, "nz.vcd", HEADER_1BIT_4BIT + "#100\n1!\nb1010 \"\n#110\n0!\n")
    parsed = parse_vcd(p)
    assert parsed.end_time == 110
    wd = WaveData.from_vcd(p)
    # WaveData guarantees a record at t=0; before the first real sample the value is unknown.
    assert wd.changes["!"] == [(0, "x"), (100, "1"), (110, "0")]
    assert wd.value_at("!", 0) == "x" and wd.value_at("!", 99) == "x"
    assert wd.value_at("!", 100) == "1"
    assert wd.start_time == 0 and wd.end_time == 110
    ev = wd.changes_in("!", 50, 150)
    assert ev[0] == [0, "x"] and [100, "1"] in ev and [110, "0"] in ev
    ev2 = wd.changes_in("!", 100, 150)
    assert ev2[0] == [100, "1"]


def test_no_t0_dumpvar_gets_unknown_initial_value(tmp_path):
    p = write(tmp_path, "late.vcd", HEADER_1BIT_4BIT + "#5\n1!\n")
    wd = WaveData.from_vcd(p)
    assert wd.changes["!"] == [(0, "x"), (5, "1")]
    assert wd.value_at("!", 0) == "x" and wd.value_at("!", 5) == "1"


def test_timestamp_rollback_is_rejected_or_sorted(tmp_path):
    p = write(tmp_path, "back.vcd", HEADER_1BIT_4BIT + "#0\n0!\n#10\n1!\n#5\n0!\n#20\n1!\n")
    try:
        parsed = parse_vcd(p)
    except VcdError:
        return  # explicit rejection is acceptable
    for sid, seq in parsed.changes.items():
        ts = [t for t, _ in seq]
        assert ts == sorted(ts), f"{sid}: timestamps not monotonic: {seq}"
        assert len(ts) == len(set(ts)), f"{sid}: duplicate timestamps after sorting: {seq}"
    wd = WaveData.from_vcd(p)
    # 0 at 0, 1 at 10, 0 at 5 is contradictory; a monotonic interpretation keeps the last event per time
    assert wd.value_at("!", 10) == "1"


def test_negative_timestamp_is_not_supported_folded_to_zero(tmp_path):
    # Known limitation (documented): `#-5` does not match the timestamp regex, so
    # the change is attached to the previous timestamp (0).  Must not crash.
    p = write(tmp_path, "neg.vcd", HEADER_1BIT_4BIT + "#-5\n1!\n#10\n0!\n")
    parsed = parse_vcd(p)
    assert parsed.changes["!"] == [(0, "1"), (10, "0")]
    assert parsed.end_time == 10


def test_timestamps_beyond_32bit(tmp_path):
    big1, big2 = 3_000_000_000, 5_000_000_000
    p = write(tmp_path, "big.vcd", HEADER_1BIT_4BIT + f"#0\n0!\n#{big1}\n1!\n#{big2}\n0!\n")
    parsed = parse_vcd(p)
    assert parsed.end_time == big2
    wd = WaveData.from_vcd(p)
    assert wd.value_at("!", big1 - 1) == "0"
    assert wd.value_at("!", big1) == "1"
    assert wd.value_at("!", big2) == "0" and wd.value_at("!", big2 + 10**12) == "0"
    st = wd.stats("!", 0, big2)
    assert st["transitions"] == 2 and st["min"] == 0 and st["max"] == 1
    assert wd.changes_in("!", big1, big2) == [[big1, "1"], [big2, "0"]]
    assert wd.sample(["!"], [0, big1, big2])["!"] == ["0", "1", "0"]


# ---------------------------------------------------------------------------
# real / string / odd declarations / timescale
# ---------------------------------------------------------------------------

def test_real_and_string_variables_kept_raw(tmp_path):
    p = write(
        tmp_path,
        "real.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var real 64 ! r $end\n$var string 0 \" s $end\n$upscope $end\n"
        "$enddefinitions $end\n#0\nr3.14 !\nshello \"\n#5\nr-2.5e3 !\nsbye \"\n",
    )
    parsed = parse_vcd(p)
    assert parsed.changes["!"] == [(0, "3.14"), (5, "-2.5e3")]
    assert parsed.changes['"'] == [(0, "hello"), (5, "bye")]
    wd = WaveData.from_vcd(p)
    assert wd.get("!").var_type == "real"
    assert wd.value_at("!", 0) == "3.14"                # raw text, not binary (documented limitation)
    assert wd.value_at('"', 5) == "bye"
    st = wd.stats("!", 0, 5)
    assert st["transitions"] == 1 and st["has_x"] is True and st["min"] is None and st["max"] is None
    assert wd.sample(["!"], [0, 5])["!"] == ["3.14", "-2.5e3"]


def test_timescale_variants_and_fallbacks(tmp_path):
    cases = [
        ("$timescale 1 ns $end\n", (1, "ns", 1_000_000, "1ns")),
        ("$timescale 100fs $end\n", (100, "fs", 100, "100fs")),
        ("$timescale 10 ps $end\n", (10, "ps", 10_000, "10ps")),
        ("$timescale 1us $end\n", (1, "us", 1_000_000_000, "1us")),
        ("$timescale 2 ms $end\n", (2, "ms", 2_000_000_000_000, "2ms")),
        ("$timescale 1 s $end\n", (1, "s", 10**15, "1s")),
        ("$timescale 1xs $end\n", (1, "ns", 1_000_000, "1ns")),   # unknown unit -> ns
        ("$timescale 0ns $end\n", (1, "ns", 1_000_000, "1ns")),   # zero -> 1
        ("", (1, "ns", 1_000_000, "1ns")),                        # missing -> 1ns
    ]
    for i, (hdr, exp) in enumerate(cases):
        p = write(tmp_path, f"ts{i}.vcd", hdr + "$scope module tb $end\n$var wire 1 ! a $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\n")
        parsed = parse_vcd(p)
        ts = parsed.timescale
        assert (ts.value, ts.unit, ts.fs, ts.text) == exp, (hdr, ts.to_dict())


def test_var_declaration_edge_cases(tmp_path):
    p = write(
        tmp_path,
        "decl.vcd",
        "$timescale 1ns $end\n$scope module tb $end\n"
        "$var wire 0 ! z [0:0] $end\n"
        "$var wire -4 \" neg $end\n"
        "$var reg 8 # bus $end\n"
        "$var wire 4 $ rev [0:3] $end\n"
        "$var wire 1 % no_range_scalar $end\n"
        "$upscope $end\n$enddefinitions $end\n#0\n0!\nb1 \"\nb0 #\nb0001 $\n0%\n",
    )
    parsed = parse_vcd(p)
    by = {v.name: v for v in parsed.vars}
    assert by["z"].width == 1 and by["z"].msb == 0 and by["z"].lsb == 0
    assert by["neg"].width == 1
    assert (by["bus"].width, by["bus"].msb, by["bus"].lsb) == (8, 7, 0)
    assert (by["rev"].msb, by["rev"].lsb, by["rev"].width) == (0, 3, 4)
    assert (by["no_range_scalar"].msb, by["no_range_scalar"].lsb) == (0, 0)
    wd = WaveData.from_vcd(p)
    assert wd.value_at("%", 0) == "0" and wd.value_at("!", 0) == "0" and wd.value_at("#", 0) == "00000000"
    assert wd.get("$").msb == 0 and wd.get("$").lsb == 3
