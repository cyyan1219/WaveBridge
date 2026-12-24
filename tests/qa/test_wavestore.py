# -*- coding: utf-8 -*-
"""v0.12 — disk-backed waveform store (wavestore.py) + server-side search parity."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import wavestore  # noqa: E402
from wavebridge.vcd import parse_vcd  # noqa: E402
from wavebridge.wave import WaveData  # noqa: E402
from wavebridge.wavesearch import parse_search_value, search_series  # noqa: E402

COUNTER_VCD = ROOT / "examples" / "counter" / "runs" / "demo" / "wave.vcd"
SV_VCD = ROOT / "examples" / "sv_features" / "runs" / "demo" / "wave.vcd"
XZ_VCD = ROOT / "examples" / "xz_demo" / "runs" / "demo" / "wave.vcd"


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """Every test gets its own sidecar cache directory and a clean instance map."""
    cache = tmp_path / "wavestore"
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(cache))
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE", "never")
    wavestore.reset_store_cache()
    yield cache
    wavestore.reset_store_cache()


def _memory(vcd: Path) -> WaveData:
    return WaveData.from_vcd(str(vcd))


def _disk(vcd: Path, tmp_path: Path) -> WaveData:
    dest = tmp_path / "wavestore"
    os.makedirs(dest, exist_ok=True)
    store = wavestore.open_or_build(str(vcd), cache_dir=str(dest))
    return WaveData.from_store(store)


def test_sidecar_layout_and_metadata(tmp_path):
    wd = _disk(COUNTER_VCD, tmp_path)
    assert wd.storage == "disk" and wd.store is not None
    assert wd.changes == {}, "disk mode must not materialise any change list"
    info = wd.store.info()
    assert info["vcd_bytes"] == COUNTER_VCD.stat().st_size
    assert info["signals"] == len({wd._store_ids[s.id] for s in wd.signals})
    assert info["total_changes"] == wd.changes_total > 100
    sidecar = Path(info["path"])
    assert sidecar.exists() and sidecar.stat().st_size > 0
    # the sidecar name is derived from path+size+mtime — a different VCD maps elsewhere
    other = wavestore.store_path_for(str(SV_VCD))
    assert other != info["path"]
    # header JSON is small: opening the store does not read the data region
    assert wd.store._size >= info["vcd_bytes"] // 2


def test_values_and_windows_match_memory_parse(tmp_path):
    mem = _memory(COUNTER_VCD)
    disk = _disk(COUNTER_VCD, tmp_path)
    assert len(mem.signals) == len(disk.signals)
    assert [s.path for s in mem.signals] == [s.path for s in disk.signals]
    ticks = [0, 1, 4999, 5000, 25000, 25001, 123456, 170000, 171000, mem.end_time]
    for sm, sd in zip(mem.signals, disk.signals):
        assert sm.id == sd.id and sm.width == sd.width and sm.scope == sd.scope
        for t in ticks:
            assert disk.value_at(sd.id, t) == mem.value_at(sm.id, t), (sm.path, t)
        for (a, b) in [(0, mem.end_time), (0, 25000), (25000, 60000), (100000, 130000), (170000, 171000)]:
            em = mem.values_in_window(sm.id, a, b)
            ed = disk.values_in_window(sd.id, a, b)
            assert ed == [list(p) for p in em], (sm.path, a, b)
        # changes in a window: same final value per tick; disk has no same-tick duplicates
        cm = mem.changes_in(sm.id, 10000, 90000)
        cd = disk.changes_in(sd.id, 10000, 90000)
        dm = {int(t): v for t, v in cm}
        dd = {int(t): v for t, v in cd}
        assert dd == dm, (sm.path, len(cm), len(cd))
        assert [int(p[0]) for p in cd] == sorted(int(p[0]) for p in cd)
        assert len({int(p[0]) for p in cd}) == len(cd), "disk records are unique per tick"
        # stats + edges agree
        assert disk.stats(sd.id, 0, mem.end_time) == mem.stats(sm.id, 0, mem.end_time)
        assert disk.edges(sd.id, 0, mem.end_time, "any", 50) == mem.edges(sm.id, 0, mem.end_time, "any", 50)
        # sample parity
        assert disk.sample([sd.id], ticks) == mem.sample([sm.id], ticks)
        assert disk.changes_in(sd.id, 0, 50000) == [list(p) for p in mem.changes_in(sm.id, 0, 50000)]


def test_iter_series_and_count_in(tmp_path):
    disk = _disk(COUNTER_VCD, tmp_path)
    st = disk.store
    total = 0
    for tick, val in st.iter_series(disk._store_ref(disk.signals[1].id)):
        total += 1
        assert isinstance(tick, int) and isinstance(val, str)
    assert total == st.count(disk._store_ref(disk.signals[1].id))
    big = max(disk.signals, key=lambda s: st.count(disk._store_ref(s.id)))
    sid = disk._store_ref(big.id)
    n = st.count_in(sid, 0, 50000)
    assert n == len(disk.changes_in(big.id, 0, 50000))
    assert n == st.count_in(sid, 0, 50000)


def test_decimated_slice_is_bounded_and_keeps_endpoints(tmp_path):
    disk = _disk(COUNTER_VCD, tmp_path)
    st = disk.store
    big = max(disk.signals, key=lambda s: st.count(disk._store_ref(s.id)))
    sid = big.id
    ref = disk._store_ref(sid)
    full = st.slice(ref, 0, disk.end_time, 0)[0]
    assert len(full) > 20
    ev, raw, dec = st.slice(ref, 0, disk.end_time, 5)
    assert dec is True and raw == len(full)
    assert len(ev) <= 12
    assert ev[0][0] == full[0][0] and ev[0][1] == full[0][1]
    # the overview always ends with the true final value (its tick may be earlier
    # in the last bucket when the bucket ends on a constant value)
    assert ev[-1][1] == full[-1][1] and ev[-1][0] <= full[-1][0]
    # every event in the overview is a real change tick of the exact series
    ticks = {p[0] for p in full}
    assert all(p[0] in ticks for p in ev)
    # a window small enough to fit the budget is exact (no decimation)
    ev2, raw2, dec2 = st.slice(ref, 0, 30000, 100)
    assert dec2 is False
    assert ev2 == [list(p) for p in disk.changes_in(sid, 0, 30000)]
    ev3, raw3, dec3 = st.slice(ref, 0, 25000, 5)
    assert dec3 is True and raw3 == 6 and len(ev3) <= 12


def test_lru_cache_budget_and_counters(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_STORE_CACHE_MB", "0.05")
    disk = _disk(COUNTER_VCD, tmp_path)
    disk.store.clear_cache()
    disk.store._cache_budget = int(float(os.environ["WAVEBRIDGE_STORE_CACHE_MB"]) * 1024 * 1024)
    sid = disk.signals[0].id
    ref = disk._store_ref(sid)
    st = disk.store
    a1 = st.slice(ref, 0, 50000, 0)[0]
    n1 = st.cache_info()["misses"]
    a2 = st.slice(ref, 0, 50000, 0)[0]
    info = st.cache_info()
    assert info["hits"] >= 1 and info["misses"] == n1
    assert a2 == a1
    # many distinct windows → the LRU stays within its byte budget
    for i in range(30):
        st.slice(ref, i * 5000, i * 5000 + 40000, 0)
    info = st.cache_info()
    assert info["bytes"] <= info["budget_bytes"] + 1000
    assert info["entries"] <= 30 + 2


def test_from_vcd_auto_and_forced_modes(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE", "auto")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_MIN", "1")
    wd = WaveData.from_vcd(str(COUNTER_VCD))
    assert wd.storage == "disk" and wd.store is not None
    wavestore.reset_store_cache()
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE", "always")
    wd2 = WaveData.from_vcd(str(SV_VCD))
    assert wd2.storage == "disk" and wd2.changes_total > 0
    wavestore.reset_store_cache()
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE", "never")
    wd3 = WaveData.from_vcd(str(SV_VCD))
    assert wd3.storage == "memory" and wd3.changes and wd3.changes_total > 0
    # auto + huge threshold → memory parse (default behaviour for small VCDs)
    monkeypatch.delenv("WAVEBRIDGE_WAVE_STORE_MIN", raising=False)
    wd4 = WaveData.from_vcd(str(COUNTER_VCD))
    assert wd4.storage == "memory"


def test_sidecar_rebuild_when_vcd_changes(tmp_path):
    src = tmp_path / "mini.vcd"
    text = (COUNTER_VCD).read_text(encoding="utf-8", errors="replace")
    src.write_text(text, encoding="utf-8")
    wavestore.reset_store_cache()
    s1 = wavestore.open_or_build(str(src), cache_dir=str(tmp_path / "ws"))
    first = s1.info()["path"]
    wavestore.reset_store_cache()
    # touch: same path, new mtime → different sidecar key, rebuilt
    os.utime(src, (os.path.getatime(src) + 100, os.path.getmtime(src) + 100))
    s2 = wavestore.open_or_build(str(src), cache_dir=str(tmp_path / "ws"))
    second = s2.info()["path"]
    assert first != second


def test_store_stats_and_summary_shape(tmp_path):
    disk = _disk(COUNTER_VCD, tmp_path)
    sm = disk.summary()
    assert sm["storage"] == "disk" and sm["windowed"] is True
    assert sm["changes_total"] == disk.changes_total
    assert sm["store"]["bytes"] > 0 and sm["store"]["vcd_bytes"] == COUNTER_VCD.stat().st_size
    st = disk.store_stats()
    assert st["storage"] == "disk" and "cache" in st and st["cache"]["budget_bytes"] > 0


# --------------------------------------------------------------------------- #
# server-side numeric search (port of the viewer's parseSearchValue/searchSeries)
# --------------------------------------------------------------------------- #

def test_parse_search_value_parity_cases():
    # width 8, hex radix
    assert parse_search_value("0x1F", 8, "hex")["pattern"] == "00011111"
    assert parse_search_value("31", 8, "hex")["pattern"] == "00011111"
    assert parse_search_value("8'h1F", 8, "hex")["pattern"] == "00011111"
    assert parse_search_value("8'b0001_1111", 8, "hex")["pattern"] == "00011111"
    assert parse_search_value("0b1010", 8, "hex")["pattern"] == "00001010"
    assert parse_search_value("0o17", 8, "hex")["pattern"] == "00001111"
    assert parse_search_value("'A'", 8, "hex")["pattern"] == "01000001"
    assert parse_search_value("8'd31", 8, "hex")["pattern"] == "00011111"
    assert parse_search_value("x", 8, "hex") == {"ok": True, "unknown": "x", "pattern": None, "width": 8}
    assert parse_search_value("z", 8, "hex")["unknown"] == "z"
    assert parse_search_value("8'hx", 8, "hex")["pattern"] == "xxxxxxxx"
    # signed negatives only in signed radix
    neg = parse_search_value("-1", 8, "signed")
    assert neg["ok"] and neg["pattern"] == "11111111"
    assert parse_search_value("-1", 8, "hex")["ok"] is False
    # range errors
    assert parse_search_value("0x1FF", 8, "hex")["ok"] is False
    assert parse_search_value("256", 8, "hex")["ok"] is False
    assert parse_search_value("", 8, "hex")["ok"] is False
    assert parse_search_value("zz", 8, "hex")["ok"] is False
    # an explicit literal wider than the signal is truncated to width (same as the viewer's parser)
    assert parse_search_value("8'h1FF", 8, "hex")["pattern"] == "11111111"
    # 32-bit
    assert parse_search_value("0xDEADBEEF", 32, "hex")["pattern"] == "11011110101011011011111011101111"
    assert parse_search_value("0x0000006f", 32, "hex")["pattern"] == "00000000000000000000000001101111"


def test_search_series_matches_viewer_semantics(tmp_path):
    mem = _memory(COUNTER_VCD)
    q = next(s for s in mem.signals if s.path == "tb.dut.q")
    series = mem.changes_in(q.id, 0, mem.end_time)
    for text, radix, expect_total in [("8'h00", "hex", 2), ("0x08", "hex", 1), ("8'hfe", "hex", 1), ("0", "hex", 2), ("x", "hex", 0)]:
        spec = parse_search_value(text, q.width, radix)
        res = search_series(series, spec, q.width, 0, 0)
        assert res["total"] == expect_total, (text, res["total"])
        # every reported match really has the searched value on its segment
        for m in res["matches"]:
            assert parse_search_value(text, q.width, radix)["pattern"] == m["raw"]
    # limit truncates the stored matches but stops early
    res = search_series(series, parse_search_value("8'h00", 8, "hex"), 8, 0, 1)
    assert len(res["matches"]) == 1 and res["truncated"] is True
    # offset shifts the reported tick by the row offset
    res = search_series(series, parse_search_value("8'h08", 8, "hex"), 8, 1000, 0)
    assert res["matches"][0]["tick"] == series[[p[1] for p in series].index("00001000")][0] + 1000
    # x/z matching on an x/z demo signal
    xz = _memory(XZ_VCD)
    s = next((x for x in xz.signals if "data_x" in x.path), None)
    if s is not None:
        ev = xz.changes_in(s.id, 0, xz.end_time)
        res = search_series(ev, parse_search_value("x", s.width, "hex"), s.width, 0, 0)
        assert res["total"] > 0 and all("x" in m["raw"] for m in res["matches"])


def test_decimate_helper_bounds():
    from wavebridge.server import _decimate_events

    ev = [[i * 10, "1" if i % 2 else "0"] for i in range(1000)]
    out = _decimate_events(ev, 50)
    assert len(out) <= 100
    assert out[0][0] == ev[0][0] and out[-1][0] == ev[-1][0]
    assert _decimate_events(ev, 5000) is ev
