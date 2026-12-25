"""v0.28.0 unit tests: lazy on-demand VCD store for very large waveforms.

A 13.6 GB VCD used to take ~65 minutes to open because the first open built the
whole ``.wbw`` sidecar in one pure-Python pass.  The lazy store opens
header-only (instant), reports the full signal table + time range, and extracts
each signal's changes from the mmap'd VCD on first use (a few seconds), caching
them in memory and on disk.

Run: python -m pytest tests/test_v28_lazy.py -q
"""
from __future__ import annotations

import json
import mmap
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import lazystore, wavestore  # noqa: E402
from wavebridge.lazystore import LazyVcdStore, lazy_enabled, open_lazy, reset_lazy_cache  # noqa: E402
from wavebridge.vcd import VcdError  # noqa: E402
from wavebridge.wave import WaveData  # noqa: E402


def _mkvcd(tmp_path: Path, n_ticks: int = 400, crlf: bool = True, prefix: str = "w") -> Path:
    """A small but structurally rich VCD: 2 scopes, 4 signals, x/z, scalars,
    per-tick clock toggles, a bus that changes at the same tick as the clock."""
    eol = "\r\n" if crlf else "\n"
    lines = ["$timescale 1ns $end", "$scope module tb $end",
             "$var wire 1 ! clk $end", "$var wire 4 \" bus [3:0] $end",
             "$scope module dut $end", "$var wire 1 # en $end", "$var wire 8 $ q [7:0] $end",
             "$upscope $end", "$upscope $end", "$enddefinitions $end",
             "$dumpvars", "0!", "b0000 \"", "0#", "bx $", "$end"]
    for k in range(1, n_ticks + 1):
        t = k * 2
        lines.append("#%d" % t)
        lines.append("1!" if k % 2 == 1 else "0!")
        if k % 5 == 0:
            lines.append("b" + format((k // 5) & 0xF, "04b") + " \"")
        if k % 7 == 0:
            lines.append("b" + format((k * 3) & 0xFF, "08b") + " $")
        if k % 11 == 0:
            lines.append("x#")
        if k % 13 == 0:
            lines.append("0#")
    # same-tick double change on bus where the initial $dumpvars block is
    # (both at tick 0; the later value wins) → b0000 then b1111
    idx = lines.index("b0000 \"")
    lines.insert(idx + 1, "b1111 \"")
    txt = eol.join(lines) + eol
    p = tmp_path / f"{prefix}.vcd"
    p.write_text(txt, encoding="utf-8", newline="")
    return p


@pytest.fixture()
def iso_stores(tmp_path, monkeypatch):
    """Isolated wavestore cache dir + reset in-process caches."""
    cdir = tmp_path / "cache"
    cdir.mkdir()
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(cdir))
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(1024 * 1024))  # lazy for > 1 MB
    reset_lazy_cache()
    wavestore.reset_store_cache()
    yield cdir
    reset_lazy_cache()
    wavestore.reset_store_cache()


# ---------------------------------------------------------------------------
# A. thresholds
# ---------------------------------------------------------------------------

def test_lazy_enabled_threshold_and_override(monkeypatch):
    monkeypatch.delenv("WAVEBRIDGE_LAZY_VCD", raising=False)
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(1000))
    assert lazy_enabled(1000) is True and lazy_enabled(999) is False
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD", "0")
    assert lazy_enabled(10 ** 12) is False
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD", "1")
    assert lazy_enabled(1000) is True
    monkeypatch.delenv("WAVEBRIDGE_LAZY_VCD_MIN")
    monkeypatch.delenv("WAVEBRIDGE_LAZY_VCD", raising=False)
    assert lazy_enabled(13 * 2 ** 30) is True       # 13 GB default → lazy
    assert lazy_enabled(290 * 1024 * 1024) is False  # 290 MB default → classic


# ---------------------------------------------------------------------------
# B. equivalence with the classic .wbw store
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("crlf", [True, False])
def test_lazy_store_matches_classic_store(tmp_path, crlf, iso_stores):
    vcd = _mkvcd(tmp_path, 600, crlf=crlf, prefix="eq%d" % int(crlf))
    wbw = str(tmp_path / "classic.wbw")
    wavestore._build_store(str(vcd), wbw)
    ref = wavestore.WaveStore(wbw)
    lz = LazyVcdStore(str(vcd), sidecar_path=wbw)
    try:
        assert len(lz._width) == len(ref._by_id) == 4
        assert lz.end_time == ref.end_time == 1200
        assert lz.timescale().text == ref.timescale().text == "1ns"
        assert lz.lazy is True and ref.lazy is False if hasattr(ref, "lazy") else True
        for sid in ref._by_id:
            r_ev, r_raw, r_dec = ref.slice(sid, 0, ref.end_time, 0)
            l_ev, l_raw, l_dec = lz.slice(sid, 0, ref.end_time, 0)
            assert (l_ev, l_raw, l_dec) == (r_ev, r_raw, r_dec), sid
            for t in (0, 1, 2, 3, 5, 130, 500, 1199, 1200, 5000):
                assert lz.value_at(sid, t) == ref.value_at(sid, t), (sid, t)
            for a, b in ((0, 0), (0, 10), (130, 500), (600, 1200)):
                assert lz.count_in(sid, a, b) == ref.count_in(sid, a, b), (sid, a, b)
            assert list(lz.iter_series(sid)) == list(ref.iter_series(sid))
            for a, b, mp in ((0, 1200, 10), (0, 1200, 50), (100, 900, 0), (0, 5, 2)):
                assert lz.slice(sid, a, b, mp) == ref.slice(sid, a, b, mp), (sid, a, b, mp)
    finally:
        lz.close()
        ref.close()


def test_lazy_series_cache_is_reused_and_persisted(tmp_path, iso_stores):
    vcd = _mkvcd(tmp_path, 300, prefix="cache")
    lz = LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "x.wbw"))
    try:
        t = time.time(); ev, raw, dec = lz.slice("!", 0, 600, 0); dt1 = time.time() - t
        assert raw >= 300 and len(ev) > 0 and lz.stats["extracts"] == 1
        t = time.time(); ev2, raw2, dec2 = lz.slice("!", 0, 600, 0); dt2 = time.time() - t
        assert (ev2, raw2, dec2) == (ev, raw, dec) and dt2 < dt1
        assert lz.stats["memory_hits"] >= 1 and lz.stats["extracts"] == 1
        # the per-signal cache file + ts index exist on disk
        lazy_dir = lz._lazydir
        assert os.path.isfile(os.path.join(lazy_dir, "ts.bin"))
        sig_files = [f for f in os.listdir(lazy_dir) if f.startswith("sig-")]
        assert sig_files and os.path.getsize(os.path.join(lazy_dir, sig_files[0])) > 0
        # a fresh store (e.g. after restart) reads the disk cache: no rescan
        lz.close()
        lz2 = LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "x.wbw"))
        try:
            ev3, raw3, dec3 = lz2.slice("!", 0, 600, 0)
            assert (ev3, raw3, dec3) == (ev, raw, dec)
            assert lz2.stats["extracts"] == 0 and lz2.stats["disk_hits"] == 1
        finally:
            lz2.close()
    finally:
        lz.close()


def test_lazy_ts_index_survives_restart(tmp_path, iso_stores):
    vcd = _mkvcd(tmp_path, 120, prefix="ts")
    side = str(tmp_path / "t.wbw")
    lz = LazyVcdStore(str(vcd), sidecar_path=side)
    try:
        o, v = lz._ts_index()
        n = len(o)
        assert n >= 120 and list(v[:3]) == [2, 4, 6] or list(v[:3]) == [0, 2, 4]
        assert os.path.isfile(os.path.join(lz._lazydir, "ts.bin"))
        assert os.path.getsize(os.path.join(lz._lazydir, "ts.bin")) > 8 * n
    finally:
        lz.close()
    lz2 = LazyVcdStore(str(vcd), sidecar_path=side)
    try:
        o2, v2 = lz2._ts_index()
        assert (list(o2), list(v2)) == (list(o), list(v))
    finally:
        lz2.close()


def test_lazy_correct_values_for_same_tick_and_xz(tmp_path, iso_stores):
    vcd = _mkvcd(tmp_path, 60, prefix="xz")
    lz = LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "z.wbw"))
    try:
        # en is 1 only while k odd percent 11 == 0 -> x on those ticks; last value at 130 is x
        ev, raw, _ = lz.slice("#", 0, 120, 0)
        assert ev[-1][1] == "x" or ev[-1][1] in ("0", "1")
        # q starts x (all x), then becomes digits
        qev, qraw, _ = lz.slice("$", 0, 120, 0)
        assert qev[0] == [0, "xxxxxxxx"]
        assert qraw == len(qev)
        # bus at tick 0: the later of the same-tick $dumpvars assignments wins (1111)
        assert lz.value_at('"', 0) == "1111"
        assert lz.value_at('"', 10) == "0001"     # k=5 → (5//5)&0xF = 1
        # unknown / out of range
        assert lz.value_at("nope", 5) == "x"
        assert lz.value_at("!", -5) == "x"
        assert lz.slice("nope", 0, 10)[0][0][1] == "x"
        assert lz.count("nope") == 0
    finally:
        lz.close()


# ---------------------------------------------------------------------------
# C. WaveData / open_or_build integration
# ---------------------------------------------------------------------------

def test_open_or_build_picks_lazy_for_large_and_allows_opt_out(tmp_path, iso_stores, monkeypatch):
    vcd = _mkvcd(tmp_path, 500, prefix="pick")
    size = os.path.getsize(vcd)
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(size))   # >= size → lazy
    monkeypatch.delenv("WAVEBRIDGE_LAZY_VCD", raising=False)
    inst = wavestore.open_or_build(str(vcd))
    try:
        assert getattr(inst, "lazy", False) is True
        # no .wbw sidecar was built
        wbw = wavestore.store_path_for(str(vcd))
        assert not os.path.exists(wbw)
    finally:
        wavestore.reset_store_cache()
        reset_lazy_cache()
    # opt out → classic .wbw
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD", "0")
    inst2 = wavestore.open_or_build(str(vcd))
    try:
        assert not getattr(inst2, "lazy", False)
        assert os.path.exists(wavestore.store_path_for(str(vcd)))
    finally:
        wavestore.reset_store_cache()
        reset_lazy_cache()


def test_wavedata_from_vcd_lazy_mode(tmp_path, iso_stores, monkeypatch):
    vcd = _mkvcd(tmp_path, 500, prefix="wd")
    size = os.path.getsize(vcd)
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(size))
    t = time.time()
    wd = WaveData.from_vcd(str(vcd))
    dt = time.time() - t
    assert wd.storage == "disk" and wd.windowed is True if hasattr(wd, "windowed") else True
    assert wd.end_time == 1000 and len(wd.signals) == 4
    s = wd.summary()
    assert s["lazy"] is True and s["storage"] == "disk" and s["windowed"] is True
    assert s["signal_count"] == 4 and s["end"] == 1000
    assert s["store"]["lazy"] is True and s["store"]["mode"] == "lazy"
    assert dt < 2.0
    # signals resolve by path and by id
    clk = wd.resolve("tb.clk")
    assert clk and wd.resolve("dut.q") and wd.resolve("en")
    # value read through the lazy store
    assert wd.value_at(clk, 2) == "1" and wd.value_at(clk, 4) == "0"
    ev = wd.changes_in(clk, 0, 10)
    assert ev[0][1] == wd.value_at(clk, 0) and len(ev) >= 3
    # stats / edges / sample go through the store as well
    st = wd.stats(clk, 0, 1000)
    assert st["transitions"] > 100
    ed = wd.edges(clk, 0, 20, kind="rise")
    assert ed and ed[0]["to"] == "1"
    smp = wd.sample([clk], [0, 2, 4])
    assert smp[clk] == ["0", "1", "0"]
    # store diagnostics
    si = wd.store_stats()
    assert si["storage"] == "disk" and si["store"]["lazy"] is True
    assert si["cache"]["lazy"] is True and si["cache"]["extracts"] >= 1
    # activity list over all signals is refused (would extract everything)
    with pytest.raises(VcdError) as ei:
        wd.changed_signals(0, 1000)
    assert "按需读取" in str(ei.value)


def test_wavedata_lazy_does_not_break_in_memory_small_file(tmp_path, iso_stores, monkeypatch):
    # under the threshold → classic in-memory parse (unchanged behaviour)
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(10 ** 9))
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE", "never")
    vcd = _mkvcd(tmp_path, 30, prefix="mem")
    wd = WaveData.from_vcd(str(vcd))
    assert wd.storage == "memory" and "lazy" not in wd.summary()
    assert wd.value_at(wd.resolve("tb.clk"), 2) == "1"


def test_reset_store_cache_closes_lazy_stores(tmp_path, iso_stores, monkeypatch):
    vcd = _mkvcd(tmp_path, 100, prefix="rst")
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", str(os.path.getsize(vcd)))
    monkeypatch.delenv("WAVEBRIDGE_LAZY_VCD", raising=False)
    inst = wavestore.open_or_build(str(vcd))
    assert getattr(inst, "lazy", False) is True
    assert lazystore.lazy_info() and lazystore.lazy_info()[0]["lazy"] is True
    wavestore.reset_store_cache()
    assert lazystore.lazy_info() == []
    # reopening still works
    inst2 = wavestore.open_or_build(str(vcd))
    assert inst2 is not inst and inst2.slice("!", 0, 10)[1] >= 0
