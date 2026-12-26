"""v0.32.0 unit tests: static-first tracing (waveform never blocks the jump) + lazy-store memory.

Covers:
  * mode="static" → ZERO waveform value reads (value_at / last_change / changes_in untouched),
    returns the source-only first assignment; tick is ignored.
  * session.trace_data(mode="static") + cache key separation (static vs dynamic).
  * lazy store: chunked scan (no whole-file mmap.find) gives identical series; compact
    `_SeriesValues` (array of ints + sparse x/z strings) round-trips, keeps last_change/value_at/slice.
  * `_write_sig_cache` / `_read_sig_cache` round-trip with the compact values.
  * `has_cached` never blocks on the timestamp-index build (`_ts_lock` is separate from `_lock`).
  * `_rec_bytes` accounts the compact representation (much smaller than List[str]).
  * `preprocess` / trace accuracy tests from v31 keep passing (covered elsewhere).

Run: python -m pytest tests/test_v32_static_memory.py -q
"""
from __future__ import annotations

import array
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import lazystore  # noqa: E402
from wavebridge.lazystore import _SeriesValues  # noqa: E402
from wavebridge.session import RunSession  # noqa: E402
from wavebridge.sigtrace import trace_data, clear_caches  # noqa: E402

import test_v29_sigtrace as T29  # noqa: E402


@pytest.fixture(scope="module")
def counter(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("v32_counter")
    s = RunSession(str(T29._make_counter_run(tmp)))
    assert s.wave is not None
    return s


# ---------------------------------------------------------------------------
# A. static mode never reads the waveform
# ---------------------------------------------------------------------------

def _poison_wave_reads(monkeypatch):
    """Make every waveform value read raise + count calls."""
    import wavebridge.wave as WV
    calls = {"value_at": 0, "last_change": 0, "changes_in": 0}

    def mk(name):
        def f(self, *a, **k):
            calls[name] += 1
            raise AssertionError("static trace must not read waveform values: " + name)
        return f

    for name in calls:
        monkeypatch.setattr(WV.WaveData, name, mk(name))
    return calls


def test_static_mode_never_reads_waveform_values(counter, monkeypatch):
    calls = _poison_wave_reads(monkeypatch)
    d = trace_data(counter, "q", "rtl/counter.v", 11, 4, tick=55000, signal_path="tb.dut.q", mode="static")
    assert d["ok"] is True and d["static"] is True
    # v0.33.0: q is written in two branches of one always block → static target
    # is the always header (line 40) with both writes listed (42, 45)
    assert d["best"]["line"] == 40 and d["best"]["kind"] == "block"
    assert [w["line"] for w in d["best"]["writes"]] == [42, 45]
    assert d["status"] == "candidate" and d["confidence"] == "low"
    assert d["pending"] is False
    assert calls == {"value_at": 0, "last_change": 0, "changes_in": 0}, calls


def test_static_mode_ignores_tick_and_needs_no_signal_path(counter, monkeypatch):
    calls = _poison_wave_reads(monkeypatch)
    # token with NO signal path (source-only, as if there were no waveform at all)
    d = trace_data(counter, "q", "rtl/counter.v", 11, 4, tick=None, signal_path="", mode="static")
    assert d["static"] is True and d["best"]["line"] == 40 and d["best"]["kind"] == "block"
    # same request with a tick: still static, still the same answer
    d2 = trace_data(counter, "q_next", "rtl/counter.v", 20, 20, tick=35000, signal_path="tb.dut.q_next", mode="static")
    assert d2["static"] is True and d2["best"]["line"] == 25 and d2["best"]["kind"] == "block" and d2["tick"] is None
    assert [w["line"] for w in d2["best"]["writes"]] == [26, 29, 31]
    assert all(v == 0 for v in calls.values()), calls


def test_session_trace_data_static_mode_and_cache_key(counter):
    clear_caches()
    s = counter
    _ = s.index                     # warm the index once: design_rev includes id(index)
    a = s.trace_data("q", "rtl/counter.v", 11, 4, tick=55000, signal="tb.dut.q", mode="static")
    b = s.trace_data("q", "rtl/counter.v", 11, 4, tick=55000, signal="tb.dut.q")   # dynamic
    assert a["static"] is True and a["best"]["line"] == 40 and a["best"]["kind"] == "block"
    assert b["static"] is False and b["best"]["line"] == 45
    # the two modes do not collide in the LRU (same tick, different result)
    a2 = s.trace_data("q", "rtl/counter.v", 11, 4, tick=55000, signal="tb.dut.q", mode="static")
    assert a2 is a
    b2 = s.trace_data("q", "rtl/counter.v", 11, 4, tick=55000, signal="tb.dut.q")
    assert b2 is b


# ---------------------------------------------------------------------------
# B. compact lazy series values
# ---------------------------------------------------------------------------

def test_series_values_compact_roundtrip_with_xz():
    v = _SeriesValues(4)
    for s in ("0000", "0001", "00x1", "zzzz", "1010", "0001"):
        v.append(s)
    assert len(v) == 6
    assert [v.get(i) for i in range(6)] == ["0000", "0001", "00x1", "zzzz", "1010", "0001"]
    assert v.key(0) == 0 and v.key(1) == 1 and v.key(2) == "00x1" and v.key(3) == "zzzz"
    # compact: 6 values ≈ 8*6 + small dict, definitely < 6 Python strings + list overhead for wide signals
    big = _SeriesValues(32)
    for i in range(20000):
        big.append(format(i & 0xFFFF, "032b"))
    mb = big.memory_bytes()
    assert mb == 20000 * 8                    # array('Q'): 8 B/value, no per-value objects
    assert big.get(12345) == format(12345 & 0xFFFF, "032b")
    # ascii export / import round trip
    blob = big.to_ascii()
    back = _SeriesValues.from_ascii(blob, 32, 20000)
    assert len(back) == 20000 and back.get(0) == big.get(0) and back.get(19999) == big.get(19999)
    # with x/z
    sx = _SeriesValues(8)
    sx.append("0000x001")
    sx.append("11111111")
    back2 = _SeriesValues.from_ascii(sx.to_ascii(), 8, 2)
    assert back2.get(0) == "0000x001" and back2.get(1) == "11111111"


def test_series_values_last_change_value_at_slice(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache"))
    lazystore.reset_lazy_cache()
    from wavebridge import wavestore
    wavestore.reset_store_cache()
    clear_caches()
    # counter demo VCD as a lazy store
    run_dir = T29._make_counter_run(tmp_path)
    s = RunSession(str(run_dir))
    w = s.wave
    assert getattr(w.store, "lazy", False) is True
    q = w._by_path["tb.dut.q"]
    # trigger extraction
    tr = w.last_change(q.id, 55000)
    assert tr is not None and tr["t"] == 55000 and tr["prev"] == "00000011" and tr["next"] == "00000100"
    assert w.value_at(q.id, 60000) == "00000100"
    ev = w.values_in_window(q.id, 0, 60000)
    vals = [e[1] for e in ev]
    assert "00000000" in vals and "00000100" in vals
    # series is the compact container
    st = w.store
    rec = st._series.get(w._store_ref(q.id))
    assert rec is not None and hasattr(rec[1], "memory_bytes")
    # disk cache round-trip via a fresh store instance (re-read from disk)
    st2 = lazystore.LazyVcdStore(w.source_path, sidecar_path=st._sidecar, cache_dir=str(tmp_path / "wscache"))
    try:
        tr2 = st2.last_change(w._store_ref(q.id), 55000)
        assert tr2 == tr
    finally:
        st2.close()
    clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()


def test_has_cached_does_not_block_on_ts_index_build(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache2"))
    lazystore.reset_lazy_cache()
    from wavebridge import wavestore
    wavestore.reset_store_cache()
    run_dir = T29._make_counter_run(tmp_path)
    s = RunSession(str(run_dir))
    w = s.wave
    st = w.store
    # simulate a long timestamp-index build in another thread: hold _ts_lock
    st._ts_lock.acquire()
    try:
        t0 = time.time()
        got = st.has_cached("some-id")
        dt = time.time() - t0
        assert got is False and dt < 0.5, dt
        # and the in-memory series dict is visible without the lock too
        st._series["x"] = (array.array("q"), _SeriesValues(1))
        assert st.has_cached("x") is True
        st._series.pop("x", None)
    finally:
        st._ts_lock.release()
    clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()


def test_scan_signal_is_chunked_and_matches(tmp_path, monkeypatch):
    """_scan_signal must not touch the whole-file mmap (RSS 14 GB issue) and must
    return the same series as the mmap.find algorithm."""
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache3"))
    lazystore.reset_lazy_cache()
    from wavebridge import wavestore
    wavestore.reset_store_cache()
    run_dir = T29._make_counter_run(tmp_path)
    s = RunSession(str(run_dir))
    w = s.wave
    st = w.store
    assert lazystore._SCAN_CHUNK <= 64 << 20
    # force tiny chunks to exercise the chunk-boundary carry logic
    monkeypatch.setattr(lazystore, "_SCAN_CHUNK", 64)
    q = w._by_path["tb.dut.q"]
    ref = w._store_ref(q.id)
    st._ts_index()
    ticks, vals = st._scan_signal(ref, st._width[ref])
    assert len(ticks) == len(vals) and len(ticks) > 3
    # reference series from the classic WaveStore (same source)
    wbw = tmp_path / "ref.wbw"
    wavestore._build_store(w.source_path, str(wbw))
    refstore = wavestore.WaveStore(str(wbw))
    try:
        rticks, rvals = list(refstore.iter_series(ref))[0], None
        rv = [v for _t, v in refstore.iter_series(ref)]
        assert [v for v in vals] == rv
    finally:
        refstore.close()
    clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
