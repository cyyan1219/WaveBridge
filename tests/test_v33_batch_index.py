"""v0.33.0 unit tests — GPT-6.3-Astra follow-up round.

Covers:
  A. batch extraction: `_scan_many` == per-id `_scan_signal` (bit-identical series,
     across tiny chunk boundaries), `extract_many` caches several ids in ONE pass,
     `request_signals_async` extracts the trace target + its condition/RHS deps
     together (one `_scan_many` call, not one scan per signal).
  B. static trace semantics: several writes in ONE always/initial block → best is
     the block header + every write listed (`writes`); a single write (assign /
     one-statement always) → the assignment line; independent driver blocks stay
     separate (not collapsed into one block header).
  C. pyslang index persistence: 2nd SourceIndex on unchanged inputs is a cache hit
     (~0.1 s vs ~9 s), yields identical tokens / src_map / hierarchy; editing a
     source (or changing defines / incdirs) invalidates the key (full rebuild);
     `WAVEBRIDGE_NO_INDEX_CACHE=1` bypasses the cache.
  D. `BootTracker` keeps a stage history so a fast cached open still reports
     index/payload stages.

Run: python -m pytest tests/test_v33_batch_index.py -q
"""
from __future__ import annotations

import array
import os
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
from wavebridge.indexer import SourceIndex  # noqa: E402
from wavebridge.session import RunSession  # noqa: E402

import test_v29_sigtrace as T29  # noqa: E402


@pytest.fixture()
def lazy_counter(tmp_path, monkeypatch):
    """counter run opened through the on-demand (lazy) store."""
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache"))
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / "idxcache"))
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
    sigtrace.clear_caches()
    run_dir = T29._make_counter_run(tmp_path)
    s = RunSession(str(run_dir))
    assert getattr(s.wave.store, "lazy", False) is True
    yield s
    sigtrace.clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()


# ---------------------------------------------------------------------------
# A. batch extraction
# ---------------------------------------------------------------------------

def test_scan_many_matches_per_id_scan_on_tiny_chunks(lazy_counter, monkeypatch):
    s = lazy_counter
    w = s.wave
    st = w.store
    refs = []
    for nm in ("tb.dut.q", "tb.dut.en", "tb.dut.rst_n", "tb.dut.q_next", "tb.clk", "tb.dut.load"):
        sg = w._by_path.get(nm)
        if sg is not None:
            refs.append(w._store_ref(sg.id))
    assert len(refs) >= 4
    for chunk in (64, 1000, 1 << 20):
        monkeypatch.setattr(lazystore, "_SCAN_CHUNK", chunk)
        per = {r: st._scan_signal(r, st._width[r]) for r in refs}
        many = st._scan_many(refs)
        for r in refs:
            (ta, va), (tb, vb) = per[r], many[r]
            assert list(ta) == list(tb), (chunk, r, "ticks")
            assert [va.get(i) for i in range(len(va))] == [vb.get(i) for i in range(len(vb))], (chunk, r, "values")
    # single id is forwarded to the classic single scan
    one = st._scan_many([refs[0]])
    assert list(one[refs[0]][0]) == list(per[refs[0]][0])


def test_extract_many_caches_all_in_one_pass(lazy_counter):
    s = lazy_counter
    w = s.wave
    st = w.store
    refs = []
    for nm in ("tb.dut.q", "tb.dut.en", "tb.dut.rst_n", "tb.dut.q_next", "tb.clk"):
        sg = w._by_path.get(nm)
        if sg is not None:
            refs.append(w._store_ref(sg.id))
    assert len(refs) >= 4
    calls = {"many": 0, "one": 0}
    orig_many, orig_one = st._scan_many, st._scan_signal
    orig_scan = st._scan_signal

    def many_spy(ids):
        calls["many"] += 1
        return orig_many(ids)

    def one_spy(*a, **k):
        calls["one"] += 1
        return orig_scan(*a, **k)

    import types
    st._scan_many = many_spy  # type: ignore[assignment]
    st._scan_signal = one_spy  # type: ignore[assignment]
    try:
        recs = st.extract_many(refs)
    finally:
        try:
            del st._scan_many
            del st._scan_signal
        except Exception:
            pass
    assert set(recs) == set(refs)
    assert all(st.has_cached(r) for r in refs)
    # ONE batch pass for all 4+ ids — not one full-file scan per signal
    assert calls["many"] + calls["one"] == 1
    assert calls["many"] == 1 and calls["one"] == 0
    # series are usable through the normal API
    q = w._by_path["tb.dut.q"]
    assert w.value_at(q.id, 60000) == "00000100"
    assert w.last_change(q.id, 55000)["prev"] == "00000011"
    # a second call is served from memory/disk (no scan at all)
    calls["many"] = calls["one"] = 0
    st._scan_many = many_spy  # type: ignore[assignment]
    st._scan_signal = one_spy  # type: ignore[assignment]
    try:
        st.extract_many(refs)
    finally:
        try:
            del st._scan_many
            del st._scan_signal
        except Exception:
            pass
    assert calls["many"] == 0 and calls["one"] == 0


def test_trace_pending_extracts_target_and_deps_together(lazy_counter, monkeypatch):
    """The lazy trace asks for the target + q_next / rst_n / load / … in ONE pass,
    so the dynamic replay can evaluate the guards & RHS (→ inferred / high)."""
    s = lazy_counter
    st = s.wave.store
    seen = []
    orig = st._scan_many

    def spy(ids):
        seen.append(list(ids))
        return orig(ids)

    st._scan_many = spy  # type: ignore[assignment]
    try:
        d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
        assert d["pending"] is True
        assert d["static"] is True
        assert d["best"]["kind"] == "block" and d["best"]["line"] == 40
        refs = d.get("pending_refs") or []
        assert len(refs) >= 3, refs          # target + deps in the same batch
        q_ref = s.wave._store_ref(s.wave._by_path["tb.dut.q"].id)
        assert q_ref in refs
        # the deps really are the condition / RHS identifiers: q_next, rst_n, load, clk
        dep_refs = {s.wave._store_ref(s.wave._by_path[("tb.dut." + nm)].id)
                    for nm in ("q_next", "rst_n", "load", "clk") if ("tb.dut." + nm) in s.wave._by_path}
        assert dep_refs & set(refs), refs
        # wait for the one background pass
        t0 = time.time()
        while time.time() - t0 < 20:
            d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q")
            if not d.get("pending"):
                break
            time.sleep(0.03)
    finally:
        try:
            del st._scan_many
        except Exception:
            pass
    assert not d.get("pending")
    assert d["static"] is False and d["status"] == "inferred" and d["confidence"] == "high"
    assert d["best"]["line"] == 45 and d["best"]["match"] is True
    assert any(o["rhs_known"] and o["rhs_value"] == 4 for o in d["origins"])
    # exactly ONE batch scan (the whole batch was extracted together)
    assert len(seen) == 1, seen
    assert len(set(seen[0])) == len(seen[0]) >= 3
    # every signal in the batch was cached → later traces never scan again
    assert all(st.has_cached(r) for r in seen[0])


def test_dep_collection_covers_conds_and_rhs(lazy_counter):
    s = lazy_counter
    w = s.wave
    d = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next")
    refs = set(d.get("pending_refs") or [])
    want = set()
    for nm in ("q_next", "q", "load", "load_value", "en"):
        sg = w._by_path.get("tb.dut." + nm)
        if sg is not None:
            want.add(w._store_ref(sg.id))
    # q_next is the target; q / load / load_value / en are the RHS / guard deps
    assert w._store_ref(w._by_path["tb.dut.q_next"].id) in refs
    assert len(want & refs) >= 3, (want, refs)


# ---------------------------------------------------------------------------
# B. static trace semantics (always-block header + writes)
# ---------------------------------------------------------------------------

def test_static_multi_write_always_jumps_to_block_header(lazy_counter):
    s = lazy_counter
    sigtrace.clear_caches()
    d = sigtrace.trace_data(s, "q", "rtl/counter.v", 11, 4, tick=None, mode="static")
    b = d["best"]
    assert d["static"] is True and b["kind"] == "block"
    assert b["file"] == "rtl/counter.v" and b["line"] == 40 and b["col"] == 4
    assert b["block"] == "always @(posedge clk or negedge rst_n)"
    assert [w["line"] for w in b["writes"]] == [42, 45]
    assert b["writes"][0]["stmt_text"].strip().startswith("q")
    # every write is still a candidate; none claims to be executed (no waveform replay)
    assert [o["line"] for o in d["origins"]] == [42, 45]
    # unknown ≠ not executed: static candidates carry executed=None (GPT review)
    assert all(o["executed"] is None for o in d["origins"])
    assert all(o["kind"] == "nonblocking" for o in d["origins"])
    assert d["status"] == "candidate" and d["confidence"] == "low"
    assert "同一 always 块" in d["reason"] and "块头" in d["reason"]
    assert any("block" in (o or "") for o in [b["kind"]])


def test_static_q_next_comb_block_header_and_writes(lazy_counter):
    s = lazy_counter
    sigtrace.clear_caches()
    d = sigtrace.trace_data(s, "q_next", "rtl/counter.v", 20, 20, tick=35000, mode="static")
    b = d["best"]
    assert b["kind"] == "block" and b["line"] == 25
    assert b["block"] == "always @(*)"
    assert [w["line"] for w in b["writes"]] == [26, 29, 31]
    assert [o["line"] for o in d["origins"]] == [26, 29, 31]
    assert all(o["executed"] is None for o in d["origins"])


def test_static_single_write_jumps_to_assignment(tmp_path, monkeypatch):
    """A signal written exactly once (continuous assign) still jumps straight to
    that assignment line — only multi-write blocks go to the header."""
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / "idxcache"))
    run_dir = tmp_path / "run_single"
    run_dir.mkdir()
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "m.v").write_text(
        "module m(input wire a, input wire b, output wire y);\n"
        "    assign y = a & b;\n"
        "endmodule\n", encoding="utf-8")
    (tmp_path / "tb.v").write_text(
        "module tb; reg a, b; wire y;\n"
        "    m dut(.a(a), .b(b), .y(y));\n"
        "    initial begin\n        a = 1'b1; b = 1'b1;\n        #5 a = 1'b0; #5 $finish;\n    end\n"
        "endmodule\n", encoding="utf-8")
    (run_dir / "wave.vcd").write_text(
        "$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! a $end\n$var wire 1 \" b $end\n"
        "$var wire 1 # y $end\n$upscope $end\n$enddefinitions $end\n#0\n$dumpvars\n1!\n1\"\n1#\n$end\n"
        "#5\n0!\n0#\n#10\n$end\n", encoding="utf-8")
    run = {"run_id": "single", "project_dir": str(tmp_path), "run_dir": str(run_dir),
           "wave_file": "wave.vcd", "waveform": "wave.vcd",
           "sources": [{"path": "rtl/m.v"}, {"path": "tb.v"}], "backend": "iverilog"}
    (run_dir / "run.json").write_text(__import__("json").dumps(run), encoding="utf-8")
    sigtrace.clear_caches()
    s = RunSession(str(run_dir))
    assert s.wave is not None
    d = sigtrace.trace_data(s, "y", "rtl/m.v", 2, 4, tick=7, signal_path="tb.dut.y", mode="static")
    b = d["best"]
    assert b["kind"] != "block" and b["line"] == 2 and b["file"] == "rtl/m.v"
    assert b.get("writes") is None
    assert len(d["origins"]) == 1 and d["origins"][0]["kind"] == "continuous"
    sigtrace.clear_caches()


# ---------------------------------------------------------------------------
# C. pyslang index persistence
# ---------------------------------------------------------------------------

def _mini_index(tmp_path, monkeypatch, name="idxproj"):
    """Tiny project for deterministic SourceIndex cache tests."""
    proj = tmp_path / name
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "top.sv").write_text(
        "module top(input logic clk, output logic q);\n"
        "  logic d;\n"
        "  always_ff @(posedge clk) q <= d;\n"
        "  sub u_sub(.a(clk), .z(d));\n"
        "endmodule\n", encoding="utf-8")
    (proj / "rtl" / "sub.sv").write_text(
        "module sub(input logic a, output logic z);\n"
        "  assign z = ~a;\n"
        "endmodule\n", encoding="utf-8")
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / ("cache_" + name)))
    files = ["rtl/top.sv", "rtl/sub.sv"]
    return proj, files


def _make_index(proj, files, incdirs=(), defines=()):
    return SourceIndex(str(proj), files, [], incdirs=list(incdirs), defines=list(defines))


def test_index_cache_hit_is_identical_and_fast(tmp_path, monkeypatch):
    proj, files = _mini_index(tmp_path, monkeypatch, "hitproj")
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    t0 = time.time()
    a = _make_index(proj, files)
    cold = time.time() - t0
    assert a.engine == "pyslang"
    assert a.cache_status in ("built+saved", "miss"), a.cache_status
    t0 = time.time()
    b = _make_index(proj, files)
    warm = time.time() - t0
    assert b.engine == "pyslang" and b.cache_status == "hit"
    # identical lightweight IR
    assert b.tokens_by_file == a.tokens_by_file
    assert b.src_map == a.src_map
    assert b.hierarchy == a.hierarchy
    assert b.module_refs_by_file == a.module_refs_by_file
    assert b.diag == a.diag and b.notes == a.notes
    # a cache hit skips pyslang entirely → much faster than the cold build
    assert warm < max(0.5, cold * 0.6), (cold, warm)
    # the cache file really exists on disk
    cdir = Path(os.environ["WAVEBRIDGE_SOURCE_INDEX_CACHE"])
    assert list(cdir.glob("srcidx-*.pkl")), "no cache file written"


def test_index_cache_invalidated_by_source_edit(tmp_path, monkeypatch):
    proj, files = _mini_index(tmp_path, monkeypatch, "editproj")
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    a = _make_index(proj, files)
    assert (proj / "rtl" / "top.sv").is_file()
    txt = (proj / "rtl" / "top.sv").read_text(encoding="utf-8")
    (proj / "rtl" / "top.sv").write_text(txt.replace("sub u_sub", "// edited\n  sub u_sub").replace("logic d;", "logic d, e;"),
                                      encoding="utf-8")
    b = _make_index(proj, files)
    assert b.cache_status != "hit"            # content changed → rebuild
    assert len(b.hierarchy.get("instances", [])) == len(a.hierarchy.get("instances", []))
    # the edited line numbers shifted by one in the cached index
    line_a = max((t.get("line") or 0) for t in a.tokens_by_file.get("rtl/top.sv", []))
    line_b = max((t.get("line") or 0) for t in b.tokens_by_file.get("rtl/top.sv", []))
    assert line_b == line_a + 1, (line_a, line_b)


def test_index_cache_key_includes_defines_and_incdirs(tmp_path, monkeypatch):
    proj, files = _mini_index(tmp_path, monkeypatch, "keyproj")
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    (proj / "inc").mkdir()
    (proj / "inc" / "defs.svh").write_text("`define WIDTH 8\n", encoding="utf-8")
    # v0.34.0: actually `include the file so it is a recorded include dependency
    top = proj / "rtl" / "top.sv"
    top.write_text('`include "defs.svh"\n' + top.read_text(encoding="utf-8"), encoding="utf-8")
    a = _make_index(proj, files, incdirs=["inc"], defines=["FOO=1"])
    assert any(str(fp).replace("\\", "/").endswith("inc/defs.svh") for fp in (a.include_files or [])), a.include_files
    b = _make_index(proj, files, incdirs=["inc"], defines=["FOO=1"])
    assert b.cache_status == "hit"
    # different define list → different key → not a hit
    c = _make_index(proj, files, incdirs=["inc"], defines=["FOO=2"])
    assert c.cache_status != "hit"
    # different incdirs → different key
    d = _make_index(proj, files, incdirs=[], defines=["FOO=1"])
    assert d.cache_status != "hit"
    # editing an include file invalidates the key too
    (proj / "inc" / "defs.svh").write_text("`define WIDTH 16\n", encoding="utf-8")
    e = _make_index(proj, files, incdirs=["inc"], defines=["FOO=1"])
    assert e.cache_status != "hit"


def test_index_cache_key_includes_signal_table(tmp_path, monkeypatch):
    """The cached index resolves token targets against the waveform signal table —
    a no-wave run (signals=[]) must not serve its cached index to the same
    project opened WITH a waveform (tokens would have no targets)."""
    from wavebridge.wave import SignalInfo
    proj, files = _mini_index(tmp_path, monkeypatch, "sigproj")
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    a = SourceIndex(str(proj), files, [])
    assert a.cache_status in ("built+saved", "miss")
    sig = SignalInfo(id="!", path="top.clk", name="clk", scope="top", width=1)
    b = SourceIndex(str(proj), files, [sig])
    assert b.cache_status != "hit"          # different signal table → different key
    b2 = SourceIndex(str(proj), files, [sig])
    assert b2.cache_status == "hit"
    # tokens for the waveform signal carry a target
    toks = [t for t in b.tokens_by_file.get("rtl/top.sv", []) if t.get("text") == "clk"]
    assert any(t.get("targets") for t in toks), toks
    # the no-wave index has no targets
    atoks = [t for t in a.tokens_by_file.get("rtl/top.sv", []) if t.get("text") == "clk"]
    assert all(not t.get("targets") for t in atoks), atoks


def test_index_cache_can_be_disabled(tmp_path, monkeypatch):
    proj, files = _mini_index(tmp_path, monkeypatch, "offproj")
    monkeypatch.delenv("WAVEBRIDGE_NO_PYSLANG", raising=False)
    a = _make_index(proj, files)
    assert a.cache_status in ("built+saved", "miss")
    monkeypatch.setenv("WAVEBRIDGE_NO_INDEX_CACHE", "1")
    b = _make_index(proj, files)
    assert b.cache_status == "off" and b.engine == "pyslang"
    assert b.tokens_by_file.keys() == a.tokens_by_file.keys()


# ---------------------------------------------------------------------------
# D. BootTracker stage history (fast cached opens)
# ---------------------------------------------------------------------------

def test_boot_tracker_keeps_stage_history(tmp_path, monkeypatch):
    from wavebridge.server import BootTracker
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache"))
    monkeypatch.setenv("WAVEBRIDGE_SOURCE_INDEX_CACHE", str(tmp_path / "idxcache"))
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
    run_dir = T29._make_counter_run(tmp_path)

    class _Srv:
        pass

    srv = _Srv()
    srv.session = RunSession(str(run_dir))
    bt = BootTracker(srv)
    bt.start()
    ok, st = bt.wait(120)
    assert ok and st.get("done") is True
    hist = st.get("stages") or []
    assert hist and hist[-1] == "done"
    # the history records the real pipeline even if a poll would only see "done"
    for stage in ("project", "wave", "index", "payload", "done"):
        assert stage in hist, (stage, hist)
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
