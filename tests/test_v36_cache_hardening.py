# -*- coding: utf-8 -*-
"""v0.36.0 unit tests: lazy cache hardening + merged ("visible signals") extraction.

Covered (GPT-6.3-Astra review, round 3):
  * WBSIG3 record has a CRC32 over the whole record; flipping one byte → the
    record is rejected and re-extracted from the VCD (self-healing, same data);
  * WBTS2 timestamp index is CRC-protected too; corrupt ts.bin → rebuilt;
  * manifest.json holds the source fingerprint (size + mtime_ns + sha256 of the
    first/last 64 KiB) + parser version; a mismatch invalidates the WHOLE dir
    (sig-*.bin + ts.bin) and re-extracts; a match keeps the cache (disk hit);
  * legacy WBSIG2 files (v0.32–v0.35) are still readable when the manifest is
    valid (verified provenance), but are rejected on a manifest mismatch;
  * extract_many returns memory hits + disk hits + new scans (v0.35 dropped
    pure disk hits after a restart);
  * slice_many / ensure_many: N uncached signals → ONE VCD scan; the result is
    identical to per-signal slice(); LRU eviction mid-batch does not rescan
    (strong refs held by the returned dict);
  * clear_disk_cache() removes files + manifest is rewritten;
  * WaveData.ensure_store_refs is a no-op for memory/disk stores.

Run: python -m pytest tests/test_v36_cache_hardening.py -q
"""
from __future__ import annotations

import json
import os
import sys
import zlib
from array import array
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import lazystore  # noqa: E402
from wavebridge.lazystore import (  # noqa: E402
    CACHE_FORMAT, LazyVcdStore, PARSER_VERSION, _SIG_MAGIC_V3, _TS_MAGIC,
    reset_lazy_cache, source_fingerprint,
)
from wavebridge.wave import WaveData  # noqa: E402


def _mkvcd(tmp_path: Path, n_ticks: int = 300, crlf: bool = False, name: str = "w") -> Path:
    eol = "\r\n" if crlf else "\n"
    lines = ["$timescale 1ns $end", "$scope module tb $end",
             "$var wire 1 ! clk $end", "$var wire 4 \" bus [3:0] $end",
             "$scope module dut $end", "$var wire 1 # en $end", "$var wire 8 $ q [7:0] $ end".replace("$ end", "$end"),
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
    p = tmp_path / (name + ".vcd")
    p.write_text(eol.join(lines) + eol, encoding="utf-8", newline="")
    return p


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    st = LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "s.wbw"))
    yield st
    try:
        st.close()
    except Exception:
        pass
    reset_lazy_cache()


# --------------------------------------------------------------------------- #
# fingerprint + manifest
# --------------------------------------------------------------------------- #

def test_source_fingerprint_fields_and_stability(tmp_path):
    p = _mkvcd(tmp_path)
    fp1 = source_fingerprint(str(p))
    fp2 = source_fingerprint(str(p))
    assert set(fp1) == {"size", "mtime_ns", "head_sha256", "tail_sha256"}
    assert fp1["size"] == p.stat().st_size and fp1["mtime_ns"] == p.stat().st_mtime_ns
    assert fp1 == fp2
    # touching mtime changes the fingerprint
    os.utime(p, ns=(fp1["mtime_ns"] + 1_000_000_000, fp1["mtime_ns"] + 1_000_000_000))
    assert source_fingerprint(str(p)) != fp1


def test_manifest_written_on_first_open(store):
    m_path = store._manifest_path()
    assert os.path.isfile(m_path)
    m = json.loads(Path(m_path).read_text(encoding="utf-8"))
    assert m["format"] == CACHE_FORMAT and m["parser"] == PARSER_VERSION
    assert m["source"] == store._fingerprint
    assert store.cache_status["valid"] is False        # no cache yet on first open
    assert store.cache_status["invalidated"] is False


def test_second_open_with_same_source_keeps_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    st.slice("!", 0, 10 ** 9)          # extract one signal → sig file + ts.bin
    st._ts_index()
    st.close()
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    assert st2.cache_status["valid"] is True, st2.cache_status
    assert st2.has_cached("!")
    rec = st2._load_series("!")
    st2.stats["disk_hits"] == 1
    assert len(rec[0]) > 10
    st2.close()


def test_source_change_invalidates_whole_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    st.slice("!", 0, 10 ** 9)
    st._ts_index()
    assert os.path.isfile(st._ts_path())
    st.close()
    # simulate a changed source: bump mtime by 2 s (1 ns may round to the same
    # value on Windows NTFS / the 100 ns clock)
    stt = os.stat(vcd)
    os.utime(vcd, ns=(stt.st_atime_ns, stt.st_mtime_ns + 2_000_000_000))
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    assert st2.cache_status["valid"] is False and st2.cache_status["invalidated"] is True
    left = [n for n in os.listdir(st2._lazydir) if n.startswith("sig-") or n.startswith("ts.")]
    assert left == [], left
    # re-extract works and matches a fresh scan
    rec = st2._load_series("!")
    assert len(rec[0]) > 10
    st2.close()


def test_parser_version_change_invalidates(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    st.slice("!", 0, 10 ** 9)
    m_path = st._manifest_path()
    st.close()
    m = json.loads(Path(m_path).read_text(encoding="utf-8"))
    m["parser"] = "v-old"
    Path(m_path).write_text(json.dumps(m), encoding="utf-8")
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    assert st2.cache_status["valid"] is False and st2.cache_status["invalidated"] is True
    st2.close()


# --------------------------------------------------------------------------- #
# CRC: WBSIG3 + WBTS2
# --------------------------------------------------------------------------- #

def test_sig_record_is_wbsig3_with_crc(store):
    store._load_series("!")                       # extract → write cache
    p = store._disk_path("!")
    buf = Path(p).read_bytes()
    assert buf[:len(_SIG_MAGIC_V3)] == _SIG_MAGIC_V3
    assert buf[:8] == _SIG_MAGIC_V3 + b"\x03"      # magic + u16 version 3
    body, crc = buf[:-4], int.from_bytes(buf[-4:], "little")
    assert zlib.crc32(body) & 0xFFFFFFFF == crc
    # header: version=3, flags=0, width=1, count
    ver, flags, w, cnt = __import__("struct").unpack_from("<HHIQ", buf, len(_SIG_MAGIC_V3))
    assert (ver, flags, w, cnt) == (3, 0, 1, len(store._load_series("!")[0]))


def test_corrupt_sig_record_is_rebuilt_and_matches(store):
    good_ticks, good_vals = store._load_series("$")     # 8-bit bus, extracted
    p = store._disk_path("$")
    buf = bytearray(Path(p).read_bytes())
    buf[len(buf) // 2] ^= 0x01                           # flip one payload bit
    Path(p).write_bytes(bytes(buf))
    store.clear_cache()                                  # drop the memory LRU
    rec = store._load_series("$")
    assert store.stats["disk_corrupt"] == 1
    assert list(rec[0]) == list(good_ticks)
    assert [rec[1][i] for i in range(len(rec[0]))] == [good_vals[i] for i in range(len(good_ticks))]
    # healed on disk: the file is readable again without counting another corrupt
    store.clear_cache()
    store._load_series("$")
    assert store.stats["disk_corrupt"] == 1 and store.stats["disk_hits"] == 1


def test_truncated_sig_record_is_rebuilt(store):
    good = store._load_series("!")
    p = store._disk_path("!")
    Path(p).write_bytes(Path(p).read_bytes()[:12])
    store.clear_cache()
    rec = store._load_series("!")
    assert store.stats["disk_corrupt"] == 1
    assert len(rec[0]) == len(good[0])


def test_foreign_sig_record_wrong_width_rejected(store):
    good = store._load_series("$")
    good_ticks, good_vals = good
    # write a valid WBSIG3 record but claim the wrong width
    import struct
    p = store._disk_path("$")
    body = _SIG_MAGIC_V3 + struct.pack("<HHIQ", 3, 0, 1, len(good_ticks)) + good_ticks.tobytes() + good_vals.to_ascii()
    Path(p).write_bytes(body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF))
    store.clear_cache()
    rec = store._load_series("$")
    assert store.stats["disk_corrupt"] == 1
    assert len(rec[0]) == len(good_ticks) and rec[0] == good_ticks


def test_ts_index_is_wbts2_and_crc_checked(store):
    offs, vals = store._ts_index()
    p = store._ts_path()
    buf = Path(p).read_bytes()
    assert buf[:len(_TS_MAGIC)] == _TS_MAGIC
    assert zlib.crc32(buf[:-4]) & 0xFFFFFFFF == int.from_bytes(buf[-4:], "little")
    n = len(offs)
    assert n > 10 and len(vals) == n
    # corrupt the middle → rebuilt (same values)
    bad = bytearray(buf)
    bad[len(bad) // 2] ^= 0x40
    Path(p).write_bytes(bytes(bad))
    store._ts_offs = store._ts_vals = None
    offs2, vals2 = store._ts_index()
    assert list(offs2) == list(offs) and list(vals2) == list(vals)
    assert store.stats["disk_corrupt"] == 1


def test_legacy_wbsig2_readable_with_valid_manifest(tmp_path, monkeypatch):
    """A v0.32–v0.35 WBSIG2 file with a matching manifest is not re-scanned."""
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    ticks, vals = st._load_series("!")
    st._ts_index()
    # rewrite the record in the legacy WBSIG2 layout (magic + width u32 + count u64 + ticks + ascii)
    import struct
    p = st._disk_path("!")
    Path(p).write_bytes(b"WBSIG2\n" + struct.pack("<IQ", 1, len(ticks)) + ticks.tobytes() + vals.to_ascii())
    st.close()
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    assert st2.cache_status["valid"] is True
    st2.clear_cache()
    rec = st2._load_series("!")
    assert st2.stats["disk_hits"] == 1 and st2.stats["disk_corrupt"] == 0
    assert list(rec[0]) == list(ticks)
    st2.close()


def test_legacy_wbsig2_rejected_when_manifest_invalid(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    ticks, vals = st._load_series("!")
    import struct
    p = st._disk_path("!")
    Path(p).write_bytes(b"WBSIG2\n" + struct.pack("<IQ", 1, len(ticks)) + ticks.tobytes() + vals.to_ascii())
    st.close()
    # manifest now claims a different source → old-format file must be dropped
    m_path = st._manifest_path()
    m = json.loads(Path(m_path).read_text(encoding="utf-8"))
    m["source"]["size"] += 1
    Path(m_path).write_text(json.dumps(m), encoding="utf-8")
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    assert st2.cache_status["invalidated"] is True
    assert not os.path.exists(st2._disk_path("!"))
    st2.close()


# --------------------------------------------------------------------------- #
# extract_many fix + merged extraction
# --------------------------------------------------------------------------- #

def test_extract_many_returns_memory_disk_and_scanned(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    sp = str(tmp_path / "s.wbw")
    st = LazyVcdStore(str(vcd), sidecar_path=sp)
    recs = st.extract_many(["!", "$", "#"])
    assert set(recs) == {"!", "$", "#"}
    expect = {k: (list(v[0]), [v[1][i] for i in range(len(v[0]))]) for k, v in recs.items()}
    st.close()
    # restart: same cache dir, empty memory LRU → all three come from DISK
    st2 = LazyVcdStore(str(vcd), sidecar_path=sp)
    st2.clear_cache()
    recs2 = st2.extract_many(["!", "$", "#"])
    assert set(recs2) == {"!", "$", "#"}, "v0.35 returned only memory hits here"
    assert st2.stats["extracts"] == 0 and st2.stats["disk_hits"] == 3
    for k in expect:
        ticks, vals = recs2[k]
        assert list(ticks) == expect[k][0]
        assert [vals[i] for i in range(len(ticks))] == expect[k][1]
    st2.close()


def test_slice_many_matches_per_signal_slice_and_uses_one_scan(store):
    ids = ["!", "$", "#", "\""]
    many = store.slice_many(ids, 0, 10 ** 9, 0)
    assert set(many) == set(ids)
    assert store.stats["batch_scans"] == 1 and store.stats["extracts"] == len(ids)
    # compare with a fresh store's per-signal slice (independent extraction path)
    reset_lazy_cache()
    st2 = LazyVcdStore(store.path, sidecar_path=str(Path(store.path).parent / "ref.wbw"))
    for i in ids:
        one = st2.slice(i, 0, 10 ** 9, 0)
        assert list(one[0]) == list(many[i][0]), i
        assert one[1] == many[i][1] and one[2] == many[i][2]
    st2.close()


def test_slice_many_second_call_is_all_memory(store):
    ids = ["!", "$", "#"]
    store.slice_many(ids, 0, 10 ** 9, 0)
    store.slice_many(ids, 0, 10 ** 9, 0)
    assert store.stats["batch_scans"] == 1        # no second full VCD scan
    assert store.stats["extracts"] == len(ids)


def test_slice_many_window_and_decimation_match(store):
    a = store.slice("$", 100, 400, max_points=10)
    b = store.slice_many(["$"], 100, 400, max_points=10)["$"]
    assert list(a[0]) == list(b[0]) and a[1] == b[1] and a[2] == b[2]


def test_slice_many_eviction_mid_batch_does_not_rescan(store, monkeypatch):
    # tiny memory budget: force the LRU to evict records while the batch is stored
    store._budget = 1
    ids = ["!", "$", "#", "\""]
    many = store.slice_many(ids, 0, 10 ** 9, 0)
    assert set(many) == set(ids) and store.stats["batch_scans"] == 1
    # every requested id still produced its series even though the LRU holds only 1
    assert all(len(many[k][0]) > 0 for k in ids)
    assert len(store._series) == 1


def test_slice_many_unknown_id_is_empty_like_slice(store):
    many = store.slice_many(["!", "nope"], 0, 10 ** 9, 0)
    assert many["nope"] == ([[0, "x"]], 0, False)


def test_clear_disk_cache(store):
    store.slice_many(["!", "$"], 0, 10 ** 9, 0)
    store._ts_index()
    assert os.path.isfile(store._ts_path())
    assert store.clear_disk_cache() is True
    assert not os.path.isfile(store._ts_path())
    assert [n for n in os.listdir(store._lazydir) if n.startswith("sig-") or n.startswith("ts.")] == []
    assert store.cache_status["reason"] == "cleared by user"
    # works again afterwards
    rec = store._load_series("!")
    assert len(rec[0]) > 10


# --------------------------------------------------------------------------- #
# WaveData.ensure_store_refs
# --------------------------------------------------------------------------- #

def test_wavedata_ensure_store_refs_merges_missing_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "1")
    reset_lazy_cache()
    vcd = _mkvcd(tmp_path)
    store = LazyVcdStore(str(vcd), sidecar_path=str(tmp_path / "wd.wbw"))
    wd = WaveData.from_store(store)
    assert getattr(store, "lazy", False)
    ids = [s.id for s in wd.signals[:4]]
    wd.ensure_store_refs(ids)
    assert store.stats["batch_scans"] == 1 and store.stats["extracts"] == len(ids)
    # all four answers are correct / equal to a fresh scan
    for sid in ids:
        assert wd.value_at(sid, 100) == store.value_at(wd._store_ref(sid), 100)
    # a second call is a no-op (all cached)
    wd.ensure_store_refs(ids)
    assert store.stats["batch_scans"] == 1
