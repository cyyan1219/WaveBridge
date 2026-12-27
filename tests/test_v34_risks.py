"""v0.34.0 unit tests — GPT-6.3-Astra review follow-ups (correctness convergence).

A. Unified scanner / differential fuzz (independent reference parser):
   * LF and CRLF, files without a trailing newline (EOF virtual LF), tiny chunk
     sizes (cross-chunk ids / lines / tick carry), same-tick multiple writes,
     scalar + vector lines, 2-space separators, ids with regex metacharacters,
     one id being a prefix of another.
   * the timestamp index keeps a final `#t` without a trailing newline.
B. Lazy extraction state machine (terminal states, bounded retries):
   * a worker that never produces the series → after 2 attempts -> failed;
     traces stop being `pending` and report `deps_failed` + note.
   * an exception in extract_many → the refs become failed immediately.
   * deadline (monkeypatched) → failed.
   * LRU eviction of an extracted series is NOT "missing" (disk cache hit).
C. Index cache key hardening: order sensitivity (defines / sources), recorded
   include dependencies (`include_files` from pyslang buffers) invalidate on
   content change, a new file in an include dir invalidates (shadowing guard).
D. `BootTracker` stages history (already in v33) + `_iter_line_blocks` guards.

Run: python -m pytest tests/test_v34_risks.py -q
"""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
TESTS = ROOT / "tests"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from wavebridge import indexer, lazystore, sigtrace, wavestore  # noqa: E402
from wavebridge.lazystore import _iter_line_blocks, _parse_value_line  # noqa: E402
from wavebridge.vcd import _normalize_vector  # noqa: E402

import test_v29_sigtrace as T29  # noqa: E402

# ids that stress the scanner: prefix pairs (v1 / v10 / v100), regex chars, one-char ids
IDS = ["v1", "v10", "v2", "!", '"', "*", "$", "(", ")", "-", ".", "/", "0", "1", "9",
       ":", ";", "<", "=", ">", "?", "@", "A", "[", "]", "^", "_", "`", "a", "b",
       "c", "{", "|", "}", "~", "v100"]


def _ref_parse(text: bytes):
    """Independent reference: plain line iteration (no chunking, no regex)."""
    out: dict = {}
    tick = 0
    in_defs = False
    for raw in text.split(b"\n"):
        line = raw.rstrip(b"\r")
        if not line:
            continue
        if line.startswith(b"#"):
            try:
                tick = int(line[1:].strip())
            except ValueError:
                pass
            continue
        if line.startswith(b"$"):
            if line.startswith(b"$enddefinitions"):
                in_defs = True
            continue
        if not in_defs:
            continue
        if line[:1] in (b"b", b"B", b"r", b"R"):
            parts = line.split()
            if len(parts) != 2:
                continue
            val, vid = parts[0][1:], parts[1].decode()
        elif line[:1] in b"01xzXZ":
            val, vid = line[:1], line[1:].decode()
        else:
            continue
        out.setdefault(vid, []).append((tick, val))
    res = {}
    for vid, seq in out.items():
        dedup = []
        for t, v in seq:
            s = _normalize_vector(v.decode() if isinstance(v, bytes) else v, 8)
            if dedup and dedup[-1][1] == s:
                continue
            dedup.append((t, s))
        res[vid] = dedup
    return res


def _make_vcd(rng, eol=b"\n", n=160, eof_nl=True):
    header = "$timescale 1ns $end\n$scope module top $end\n"
    for i, vid in enumerate(IDS[:12]):
        header += "$var wire 8 %s sig%d $end\n" % (vid, i)
    header += "$upscope $end\n$enddefinitions $end\n"
    body = []
    tick = 0
    for _ in range(n):
        tick += rng.randint(1, 5)
        body.append("#%d" % tick)
        for _ in range(rng.randint(1, 8)):
            vid = rng.choice(IDS[:12])
            r = rng.random()
            if r < 0.4:
                bits = "".join(rng.choice("01") for _ in range(rng.randint(1, 8)))
                body.append("b%s %s" % (bits, vid))
            elif r < 0.6:
                body.append("%s%s" % (rng.choice("01xz"), vid))
            else:
                bits = "".join(rng.choice("01xz") for _ in range(rng.randint(1, 8)))
                body.append("b%s  %s" % (bits, vid))     # two spaces
    text = (header + "\n".join(body) + ("\n" if eof_nl else "")).encode()
    return text.replace(b"\n", eol)


def _run_fuzz_case(seed, eol, eof_nl, chunk, tmp_path):
    rng = random.Random(seed)
    text = _make_vcd(rng, eol=eol, eof_nl=eof_nl)
    d = tmp_path / ("f_%d_%d_%s_%d" % (seed, len(eol), int(eof_nl), chunk))
    d.mkdir(parents=True, exist_ok=True)
    vcd = d / "t.vcd"
    vcd.write_bytes(text)
    st = lazystore.LazyVcdStore(str(vcd), sidecar_path=str(d / "t.wbw"), cache_dir=str(d / "cache"))
    old = lazystore._SCAN_CHUNK
    lazystore._SCAN_CHUNK = chunk
    try:
        ref = _ref_parse(text)
        ids = [v["vcd_id"] for v in st._vars]
        # timestamp index == reference (independent line loop)
        offs, vals = st._ts_index()
        ref_ts = []
        for raw in text.split(b"\n"):
            l = raw.rstrip(b"\r")
            if l.startswith(b"#"):
                try:
                    ref_ts.append(int(l[1:].strip()))
                except ValueError:
                    pass
        assert [int(x) for x in vals] == ref_ts
        many = st._scan_many(ids)
        for vid in ids:
            tks, vs = many[vid]
            got = [(int(t), vs.get(i)) for i, t in enumerate(tks)]
            assert got == ref.get(vid, []), (seed, eol, eof_nl, chunk, vid)
        # single-id path must equal the batch path
        for vid in ids[:4]:
            tks, vs = st._scan_signal(vid, st._width[vid])
            assert list(tks) == list(many[vid][0])
            assert [vs.get(i) for i in range(len(vs))] == [many[vid][1].get(i) for i in range(len(many[vid][1]))]
    finally:
        lazystore._SCAN_CHUNK = old
        st.close()


@pytest.mark.parametrize("eof_nl", [True, False])
@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_fuzz_differential_lf_crlf_eof(tmp_path, eol, eof_nl):
    """Random VCDs, tiny chunks → scanner == independent line parser, bit for bit."""
    for seed in range(4):
        for chunk in (5, 37, 512, 1 << 20):
            _run_fuzz_case(seed * 100 + chunk, eol, eof_nl, chunk, tmp_path)


def test_eof_without_newline_keeps_last_tick_and_value(tmp_path, monkeypatch):
    vcd = tmp_path / "eof.vcd"
    vcd.write_bytes(
        b"$timescale 1ns $end\n$scope module top $end\n$var wire 8 ! q $end\n$upscope $end\n$enddefinitions $end\n"
        b"#0\nb0 !\n#5\nb1 !\n#9\nb11111111 !")
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "10")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "cache"))
    st = lazystore.LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "eof.wbw"), cache_dir=str(tmp_path / "cache"))
    try:
        offs, vals = st._ts_index()
        assert [int(x) for x in vals] == [0, 5, 9]
        tks, vs = st._scan_signal("!", 8)
        assert list(tks) == [0, 5, 9]
        assert [vs.get(i) for i in range(len(tks))] == ["00000000", "00000001", "11111111"]
    finally:
        st.close()


def test_parse_value_line_whole_line_validation():
    # scalar at line start
    body = b"0!\n1v10\nb1010 v1\nb10  v1\nb1 v100\n12! \nb1010 v1 extra\ngarbage!x\n$comment v1\n"
    p = _parse_value_line(body, 1, 2)
    assert p is not None and p[0] == 0 and p[1] == b"0"
    assert _parse_value_line(body, 4, 7) == (3, b"1")           # 1v10 (i=id start, j=id end)
    p = _parse_value_line(body, 14, 16)                          # b1010 v1
    assert p is not None and p[1] == b"1010"
    p = _parse_value_line(body, 22, 24)                          # b10  v1 (two spaces)
    assert p is not None and p[1] == b"10"
    p = _parse_value_line(body, 28, 32)                          # b1 v100 (longer id, not v1+v100 split)
    assert p is not None and p[1] == b"1"
    # trailing spaces after the id are tolerated; garbage lines are not values
    assert _parse_value_line(b"b1 v1 \n", 3, 5) is not None
    ex = body.index(b"b1010 v1 extra")               # 3 tokens → not a value line
    assert _parse_value_line(body, ex + 6, ex + 8) is None
    ga = body.index(b"garbage!x")                  # no separator before the id
    assert _parse_value_line(body, ga + 7, ga + 8) is None
    cm = body.index(b"$comment")                   # a command line
    assert _parse_value_line(body, cm + 9, cm + 11) is None


def test_iter_line_blocks_eof_virtual_lf_and_overlong_guard(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"a\nb\nc")          # last line has no newline
    blocks = []
    with open(f, "rb") as fh:
        for base, body in _iter_line_blocks(fh, chunk=2):
            blocks.append((base, body))
    assert b"".join(b for _, b in blocks) == b"a\nb\nc\n"     # virtual LF only for matching
    assert blocks[0][0] == 0
    # overlong residual line → explicit error, not unbounded memory
    big = tmp_path / "big.bin"
    with open(big, "wb") as fh:
        fh.write(b"x" * 4096)
    old = lazystore._MAX_LINE_BYTES
    lazystore._MAX_LINE_BYTES = 128
    try:
        with pytest.raises(ValueError):
            with open(big, "rb") as fh:
                list(_iter_line_blocks(fh, chunk=64))
    finally:
        lazystore._MAX_LINE_BYTES = old


# ---------------------------------------------------------------------------
# B. extraction state machine
# ---------------------------------------------------------------------------

@pytest.fixture()
def lazy_counter(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "10")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache"))
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / "idxcache"))
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
    sigtrace.clear_caches()
    run_dir = T29._make_counter_run(tmp_path)
    s = T29.RunSession(str(run_dir))
    assert getattr(s.wave.store, "lazy", False) is True
    yield s
    sigtrace.clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()


def _wait_trace(s, **kw):
    d = None
    t0 = time.time()
    while time.time() - t0 < 15:
        d = sigtrace.trace_data(s, **kw)
        if not d.get("pending"):
            return d
        time.sleep(0.03)
    return d


def test_worker_that_never_produces_series_becomes_failed(lazy_counter, monkeypatch):
    s = lazy_counter
    st = s.wave.store
    calls = {"n": 0}
    orig = st.extract_many

    def broken(refs):
        calls["n"] += 1
        return {}          # silently extracts nothing

    st.extract_many = broken  # type: ignore[assignment]
    try:
        d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
        assert d["pending"] is True
        t0 = time.time()
        while time.time() - t0 < 15:
            d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
            if not d.get("pending"):
                break
            time.sleep(0.05)
        assert d["pending"] is False, "must converge (no infinite pending)"
        assert any("提取失败" in n for n in (d.get("notes") or [])), d.get("notes")
        # bounded: at most _EXTRACT_MAX_ATTEMPTS attempts (1..2)
        assert 1 <= calls["n"] <= 2, calls["n"]
        snap = s.extract_state_snapshot()
        assert any(v["state"] == "failed" for v in snap.values()), snap
        # the target itself could not be extracted → the trace falls back to the
        # static candidate answer (with the failure note) instead of pending forever
        assert d["static"] is True and d["best"] is not None
        assert isinstance(d.get("notes"), list)
        # a further trace for a DIFFERENT signal (with its own, not-yet-failed
        # deps) may schedule a new batch once — but it converges too and never
        # re-schedules the already-failed refs
        t1 = time.time()
        while time.time() - t1 < 15:
            d2 = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next")
            if not d2.get("pending"):
                break
            time.sleep(0.05)
        assert d2.get("pending") is False
        snap2 = s.extract_state_snapshot()
        assert all(v["state"] in ("failed", "done") for v in snap2.values()), snap2
    finally:
        try:
            del st.extract_many
        except Exception:
            pass
        st._failed.clear()


def test_extract_exception_marks_failed_immediately(lazy_counter):
    s = lazy_counter
    st = s.wave.store
    orig = st.extract_many

    def boom(refs):
        raise RuntimeError("disk read failed")

    st.extract_many = boom  # type: ignore[assignment]
    try:
        shown = None
        t0 = time.time()
        while time.time() - t0 < 15:
            d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
            if not d.get("pending"):
                shown = d
                break
            time.sleep(0.04)
        assert shown is not None and shown["pending"] is False
        assert any("提取失败" in n for n in (shown.get("notes") or [])), shown.get("notes")
        snap = s.extract_state_snapshot()
        failed = [r for r, v in snap.items() if v["state"] == "failed"]
        assert failed and any("RuntimeError" in (v.get("reason") or "") for v in snap.values()), snap
        # terminal: never retried again
        before = len(snap)
        d3 = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
        assert d3.get("pending") is False
        assert len(s.extract_state_snapshot()) == before
    finally:
        try:
            del st.extract_many
        except Exception:
            pass
        st._failed.clear()


def test_extract_deadline_marks_timeout(lazy_counter, monkeypatch):
    s = lazy_counter
    import wavebridge.session as S
    st = s.wave.store
    orig = st.extract_many
    # first call blocks long enough for the second trace to see an expired deadline
    gate = {"go": False}

    def slow(refs):
        t0 = time.time()
        while not gate["go"] and time.time() - t0 < 3:
            time.sleep(0.02)
        return orig(refs)

    st.extract_many = slow  # type: ignore[assignment]
    monkeypatch.setattr(S, "_EXTRACT_DEADLINE_S", 0.3)
    try:
        d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
        assert d["pending"] is True
        time.sleep(0.45)
        # deadline expired even though the worker is still running → not pending anymore
        d3 = None
        t0 = time.time()
        while time.time() - t0 < 3:
            d3 = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
            if not d3.get("pending"):
                break
            time.sleep(0.05)
        assert d3 is not None and d3.get("pending") is False, d3
        snap = s.extract_state_snapshot()
        assert any(v["state"] == "failed" for v in snap.values()), snap
    finally:
        gate["go"] = True
        time.sleep(0.05)
        try:
            del st.extract_many
        except Exception:
            pass


def test_lru_eviction_is_not_missing(lazy_counter, monkeypatch):
    s = lazy_counter
    st = s.wave.store
    # tiny memory budget → inserting many series evicts earlier ones from RAM
    monkeypatch.setattr(st, "_budget", 1)
    sig = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next",
                              mode="static")
    assert sig["static"] is True
    refs = sig.get("pending_refs") or []
    # wait until extracted
    t0 = time.time()
    while time.time() - t0 < 15:
        d = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next")
        if not d.get("pending"):
            break
        time.sleep(0.03)
    assert d.get("pending") is False
    # extract another signal → the first series is evicted from the LRU
    st.extract_many(["0"]) if "0" in st._width else None
    # has_cached must still be True (disk cache) → no pending again
    for r in refs:
        assert st.has_cached(r) is True
    d2 = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next")
    assert d2.get("pending") is False and d2["static"] is False


# ---------------------------------------------------------------------------
# C. index cache key hardening
# ---------------------------------------------------------------------------

def _mini(tmp_path, monkeypatch, name):
    proj = tmp_path / name
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "top.sv").write_text(
        "module top(input logic clk, output logic q);\n  logic d;\n"
        "  always_ff @(posedge clk) q <= d;\n  sub u_sub(.a(clk), .z(d));\nendmodule\n", encoding="utf-8")
    (proj / "rtl" / "sub.sv").write_text(
        "module sub(input logic a, output logic z);\n  assign z = ~a;\nendmodule\n", encoding="utf-8")
    (proj / "inc").mkdir()
    (proj / "inc" / "defs.svh").write_text("`define WIDTH 8\n", encoding="utf-8")
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / ("c_" + name)))
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    monkeypatch.delenv("WAVEBRIDGE_NO_INDEX_CACHE", raising=False)
    return proj, ["rtl/top.sv", "rtl/sub.sv"]


def _idx(proj, files, **kw):
    return indexer.SourceIndex(str(proj), files, [], **kw)


def test_cache_key_order_sensitive_for_defines(tmp_path, monkeypatch):
    proj, files = _mini(tmp_path, monkeypatch, "ord")
    a = _idx(proj, files, defines=["A=1", "B=2"])
    b = _idx(proj, files, defines=["A=1", "B=2"])
    assert b.cache_status == "hit"
    c = _idx(proj, files, defines=["B=2", "A=1"])       # same set, different order → different key
    assert c.cache_status != "hit"
    # source order is part of the key too (compile order)
    d = _idx(proj, list(reversed(files)), defines=["A=1", "B=2"])
    e = _idx(proj, files, defines=["A=1", "B=2"])
    assert d.cache_status != "hit" and e.cache_status == "hit"


def test_include_deps_recorded_and_invalidate_content(tmp_path, monkeypatch):
    proj, files = _mini(tmp_path, monkeypatch, "incdeps")
    top = proj / "rtl" / "top.sv"
    top.write_text('`include "defs.svh"\n`ifdef WIDTH\n' + top.read_text(encoding="utf-8"), encoding="utf-8")
    a = _idx(proj, files, incdirs=["inc"])
    assert a.cache_status in ("built+saved", "miss")
    assert any(str(fp).replace("\\", "/").endswith("inc/defs.svh") for fp in a.include_files), a.include_files
    assert a._deps_now() and all("sha1" in d for d in a._deps_now())
    b = _idx(proj, files, incdirs=["inc"])
    assert b.cache_status == "hit"
    # edit the included header → recorded dep no longer matches → rebuild
    (proj / "inc" / "defs.svh").write_text("`define WIDTH 16\n", encoding="utf-8")
    c = _idx(proj, files, incdirs=["inc"])
    assert c.cache_status != "hit"


def test_new_file_in_incdir_shadows_include(tmp_path, monkeypatch):
    proj, files = _mini(tmp_path, monkeypatch, "shadow")
    a = _idx(proj, files, incdirs=["inc"])
    assert a.cache_status in ("built+saved", "miss")
    b = _idx(proj, files, incdirs=["inc"])
    assert b.cache_status == "hit"
    # a new header appears in the include dir → the listing changes → cache miss
    (proj / "inc" / "new_header.svh").write_text("`define NEW 1\n", encoding="utf-8")
    c = _idx(proj, files, incdirs=["inc"])
    assert c.cache_status != "hit"


def test_missing_include_file_invalidates(tmp_path, monkeypatch):
    proj, files = _mini(tmp_path, monkeypatch, "missinginc")
    top = proj / "rtl" / "top.sv"
    top.write_text('`include "defs.svh"\n' + top.read_text(encoding="utf-8"), encoding="utf-8")
    a = _idx(proj, files, incdirs=["inc"])
    b = _idx(proj, files, incdirs=["inc"])
    assert b.cache_status == "hit"
    # delete the included header → recorded dep missing → rebuild (not stale hit)
    (proj / "inc" / "defs.svh").unlink()
    c = _idx(proj, files, incdirs=["inc"])
    assert c.cache_status != "hit"
