"""Lazy on-demand VCD store for very large files (v0.28.0).

A 13.6 GB VCD used to take ~65 minutes to open: the first open had to stream
the whole file through the pure-Python sidecar builder (``wavestore._build_store``)
before ``/api/session`` could answer.  This module flips that around:

* **open is O(header)** — only ``$scope`` / ``$var`` / ``$timescale`` are read
  (a few hundred ms even for 23k signals); the waveform samples are NOT read
  and no ``.wbw`` is built.  The signal list, hierarchy, and the time range are
  available immediately.  ``end_time`` comes from a tiny tail scan for the last
  ``#<tick>`` marker.
* **signal data is extracted on demand** — the first time a signal is needed
  (``slice`` / ``value_at`` / ``count_in`` / ``iter_series``), the VCD is scanned in
  32 MB chunks (``bytes.find``) for the lines ending in that signal's VCD id
  (a few seconds for a 13.6 GB file; working set stays bounded — v0.32.0).  The timestamps are
  looked up through a lazily built, persisted timestamp index (``*.ts``).
* **extracted series are cached** — in memory (LRU, ``WAVEBRIDGE_LAZY_CACHE_MB``)
  and on disk next to the wavestore cache (``<wbw>.lazy/gen-<fp>/sig-*.bin``),
  so the second access is instant and survives restarts.  A signal that is never
  looked at costs nothing.  v0.36.0: the generation dir is keyed by the source
  fingerprint (size + mtime_ns + sha256 of head/tail 64 KiB) + parser version;
  each record is a CRC32-protected WBSIG3; a bad record is rebuilt on read.

The interface mirrors :class:`wavebridge.wavestore.WaveStore` so
:meth:`wavebridge.wave.WaveData.from_store` and the HTTP/MCP layers work
unchanged (``storage="disk"`` → the viewer runs in windowed mode).

Environment:

* ``WAVEBRIDGE_LAZY_VCD=0`` — disable lazy mode (always build the ``.wbw``).
* ``WAVEBRIDGE_LAZY_VCD_MIN`` — size threshold in bytes (default 512 MB).
* ``WAVEBRIDGE_LAZY_CACHE_MB`` — in-memory decoded-series budget (default 192).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import mmap
import os
import re
import shutil
import struct
import threading
import time
import zlib
from array import array
from collections import OrderedDict
from typing import Dict, Iterator, List, Optional, Tuple

from .vcd import Timescale, VcdError, _normalize_vector, _parse_timescale

LAZY_ENV = "WAVEBRIDGE_LAZY_VCD"
LAZY_MIN_ENV = "WAVEBRIDGE_LAZY_VCD_MIN"
LAZY_CACHE_MB_ENV = "WAVEBRIDGE_LAZY_CACHE_MB"
LAZY_MIN_DEFAULT = 512 * 1024 * 1024
DEFAULT_LAZY_CACHE_MB = 192.0

# v0.36.0 cache hardening (GPT-6.3-Astra review: harden, do not rebuild):
#   * every lazy cache dir gets a manifest holding the SOURCE FINGERPRINT
#     (size + mtime_ns + SHA-256 of the first/last 64 KiB) and the parser
#     semantic version; a mismatch invalidates the whole dir (sig + ts);
#   * WBSIG3 records carry a CRC32 over the complete record (CRC field itself
#     excluded) → a truncated/bit-flipped file is detected and re-extracted;
#   * WBTS2 (timestamp index) carries a CRC32 as well;
#   * temp files are PID+random named so two processes cannot clobber each
#     other's half-written file; they are fsync'd then atomically replaced.
_TS_MAGIC = b"WBTS2\n"            # v0.36: CRC32'd timestamp index (WBTS1 is obsolete)
_TS_MAGIC_LEGACY = b"WBTS1\n"
_SIG_MAGIC = b"WBSIG2\n"          # legacy v0.32–v0.35 per-signal cache (no CRC)
_SIG_MAGIC_V3 = b"WBSIG3\n"       # v0.36: CRC32 over the complete record
_SIG_HDR = struct.Struct("<HHIQ")  # version, flags, width, count
_SIG_VERSION = 3
_TS_VERSION = 2
CACHE_FORMAT = 3
PARSER_VERSION = "v36.0"          # bump when extraction/normalisation semantics change
_MANIFEST_NAME = "manifest.json"
_FINGERPRINT_TAIL = 64 * 1024
_FINGERPRINT_HEAD = 64 * 1024
# generation dirs of other fingerprints are garbage-collected only after this
# grace period, so a process still reading the previous generation is safe.
_GEN_GRACE_S = 900


def _tmp_name(path: str) -> str:
    """PID+random sibling temp name (v0.36: concurrent writers never collide)."""
    return "%s.tmp-%d-%s" % (path, os.getpid(), os.urandom(5).hex())


def source_fingerprint(path: str) -> dict:
    """Cheap source identity: size + mtime_ns + SHA-256(first/last 64 KiB).

    Read ONCE per store open (128 KiB total, ~1 ms warm) — never per signal.
    Sampling cannot detect a middle-of-file edit that also restores mtime; the
    full size + mtime_ns pair makes that practically impossible for a real
    re-simulation (which always changes size or mtime).
    """
    st = os.stat(path)
    size = int(st.st_size)
    try:
        mtime_ns = int(st.st_mtime_ns)
    except (AttributeError, ValueError):        # pragma: no cover - old Python/FS
        mtime_ns = int(st.st_mtime) * 1_000_000_000
    with open(path, "rb") as fh:
        head = fh.read(_FINGERPRINT_HEAD)
        if size > _FINGERPRINT_HEAD:
            fh.seek(max(0, size - _FINGERPRINT_TAIL))
            tail = fh.read(_FINGERPRINT_TAIL)
        else:
            tail = head
    return {
        "size": size,
        "mtime_ns": mtime_ns,
        "head_sha256": hashlib.sha256(head).hexdigest(),
        "tail_sha256": hashlib.sha256(tail).hexdigest(),
    }


class LazyStoreError(VcdError):
    """Raised when the lazy VCD reader cannot read the file."""


# --------------------------------------------------------------------------- #
# thresholds / small helpers
# --------------------------------------------------------------------------- #

def lazy_enabled(size: int) -> bool:
    """True when a VCD of ``size`` bytes should be opened lazily."""
    val = (os.environ.get(LAZY_ENV) or "1").strip().lower()
    if val in ("0", "false", "no", "off", "never"):
        return False
    try:
        thr = int(os.environ.get(LAZY_MIN_ENV) or LAZY_MIN_DEFAULT)
    except ValueError:
        thr = LAZY_MIN_DEFAULT
    return size >= max(1, thr)


def _cache_budget_bytes() -> int:
    try:
        mb = float(os.environ.get(LAZY_CACHE_MB_ENV, DEFAULT_LAZY_CACHE_MB))
    except ValueError:
        mb = DEFAULT_LAZY_CACHE_MB
    return int(max(8.0, mb) * 1024 * 1024)


def _sig_cache_name(vcd_id: str) -> str:
    h = hashlib.sha1(vcd_id.encode("utf-8", "replace")).hexdigest()[:20]
    return "sig-%s.bin" % h


_VALID_BITS = frozenset(b"01xzXZ_")


def _norm_value(raw: bytes, width: int) -> str:
    """Fast path of :func:`wavebridge.vcd._normalize_vector` for extracted tokens."""
    if width == 1 and len(raw) == 1:
        c = raw[0]
        if c == 48:      # '0'
            return "0"
        if c == 49:      # '1'
            return "1"
        if c in (120, 88):   # x / X
            return "x"
        if c in (122, 90):   # z / Z
            return "z"
        return "x"
    if len(raw) == width:
        # common case: already the exact width and only bit chars
        if not (set(raw) - _VALID_BITS):
            s = raw.decode("ascii").lower()
            return s.replace("_", "")
    return _normalize_vector(raw.decode("ascii", "replace"), width)


# v0.32.0: one reusable 32 MB read buffer bounds the scan working set.  Before
# this the extractor ran ``mm.find`` over the whole memory-mapped VCD, which made
# Windows count every touched mmap page in the process working set: scanning
# the 13.64 GB coremark VCD pushed RSS from 88 MB to ~14 GB.
_SCAN_CHUNK = 32 << 20

# v0.34.0: a single VCD value / timestamp line is tiny; a "line" that never
# ends means the file is not a VCD → fail loudly instead of growing `carry`
# without bound (GPT-6.3-Astra review: overlong residual-line guard).
_MAX_LINE_BYTES = 64 << 20

_SCALAR_BYTES = frozenset((48, 49, 120, 122, 88, 90))     # 0 1 x z X Z
_SPACE_BYTES = frozenset((32, 9))                          # space, tab


def _iter_raw_blocks(fh, chunk: Optional[int] = None, eof: bytes = b"\n"):
    """Yield ``(base_offset, data, end)`` from a binary VCD file (v0.35.0).

    ``data`` is the concatenation ``carry + read()`` and ``end`` the length of
    its complete-line prefix (``data[end:]`` is the incomplete tail kept as
    carry).  The scanners search the RAW ``data`` and validate with ``end`` —
    no 32 MB copy of the block body per chunk (the v0.34 ``data[:end]`` slice
    cost ~2-4 s over a 13.6 GB file).  EOF without a trailing newline:
    ``data = carry + b"\n"`` with ``end = len(data)`` (virtual LF for matching
    only — offsets stay those of the real file).
    """
    if chunk is None:
        chunk = _SCAN_CHUNK
    carry = b""
    base = 0
    while True:
        buf = fh.read(chunk)
        if not buf:
            break
        data = carry + buf
        end = data.rfind(b"\n") + 1
        if end:
            yield base, data, end
            base += end
        carry = data[end:]
        if len(carry) > _MAX_LINE_BYTES:
            raise ValueError(
                "VCD line longer than %d bytes (not a VCD file, or a corrupt line)"
                % _MAX_LINE_BYTES)
    if carry:
        # EOF without a trailing newline: match the final line with a virtual
        # terminator (the caller's EOL hint, default LF)
        vdata = carry + (eof or b"\n")
        yield base, vdata, len(vdata)


def _iter_line_blocks(fh, chunk: Optional[int] = None):
    """Yield ``(base_offset, complete_lines_bytes)`` (v0.34 API, kept for tests/callers)."""
    for base, data, end in _iter_raw_blocks(fh, chunk):
        yield base, data[:end]


def _parse_value_line(data: bytes, i: int, j: int, end: Optional[int] = None):
    """Validate that ``data[i:j]`` is a whole VCD id ending a *value* line.

    v0.34.0 (GPT-6.3-Astra): validate the WHOLE line, not only the byte before
    the id.  v0.35.0: ``end`` limits the search to the complete-line prefix of
    the raw chunk (``data`` may still carry an incomplete tail).  Returns
    ``(line_start_offset, raw_value_bytes)`` or ``None``.

      * scalar line ``<0|1|x|z><id>``                     (one value char at line start)
      * vector line ``<value-token><spaces|tabs><id>``    (e.g. ``b1010 v29``)
    """
    n = len(data) if end is None else min(int(end), len(data))
    k = j
    while k < n and data[k] in _SPACE_BYTES:
        k += 1
    if k < n and data[k] == 13:                       # CRLF
        k += 1
    if k >= n or data[k] != 10:                       # must be at end of line
        return None
    ls = data.rfind(b"\n", 0, i) + 1
    prefix = data[ls:i]
    if not prefix:
        return None
    if len(prefix) == 1:
        if prefix[0] in _SCALAR_BYTES:
            return ls, prefix
        return None
    if prefix[-1] not in _SPACE_BYTES:
        return None
    raw = prefix.rstrip(b" \t")
    if not raw or any(ch in _SPACE_BYTES for ch in raw):
        return None
    if raw[0] == 36:                                  # '$' → a command line, not a value
        return None
    # VCD vector/real tokens carry a leading type char (b1010 / r1.5): drop it,
    # exactly like the v0.32 scanner (``data[ls+1:j]``) → _normalize_vector's input
    return ls, (raw[1:] if len(raw) > 1 else raw)


class _SeriesValues:
    """Compact value storage for one extracted lazy signal (v0.32.0).

    Before: ``List[str]`` — a 315k-change 32-bit signal took ~28 MB of Python
    strings (≈60–80 B/value) and filled the 192 MB memory LRU after ~6 signals.
    Now the common all-0/1 case is stored as integers (``array('Q')`` for
    width ≤ 64 → 8 B/value, Python ints for wider) and only values containing
    x/z keep their original string in a sparse ``special`` dict; strings are
    formatted on demand (value_at / last_change / slice windows).
    """

    __slots__ = ("width", "n", "vals", "special", "_q")

    def __init__(self, width: int):
        self.width = int(width)
        self.n = 0
        self._q = self.width <= 64
        self.vals = array("Q") if self._q else []
        self.special: Dict[int, str] = {}

    def append(self, s: str) -> None:
        i = self.n
        self.n = i + 1
        if "x" in s or "z" in s:
            self.special[i] = s
            self.vals.append(0)
        else:
            self.vals.append(int(s, 2) if s else 0)

    def key(self, i: int):
        """Cheap comparable key for 'did the value change' checks."""
        sp = self.special.get(i)
        if sp is not None:
            return sp
        return int(self.vals[i])

    def get(self, i: int) -> str:
        sp = self.special.get(i)
        if sp is not None:
            return sp
        return format(int(self.vals[i]), "0%db" % self.width)

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        return self.get(i)

    def __iter__(self):
        for i in range(self.n):
            yield self.get(i)

    def memory_bytes(self) -> int:
        if self._q:
            base = self.n * 8
        else:
            base = self.n * (8 + 28 + 4 * ((self.width // 8) + 1))
        return base + sum(len(v) + 49 for v in self.special.values())

    def to_ascii(self) -> bytes:
        w = self.width
        out = bytearray(self.n * w)
        for i in range(self.n):
            out[i * w:(i + 1) * w] = self.get(i).encode("ascii", "replace")
        return bytes(out)

    @classmethod
    def from_ascii(cls, blob: bytes, width: int, count: int) -> "_SeriesValues":
        vals = cls(width)
        if b"x" not in blob and b"z" not in blob and b"X" not in blob and b"Z" not in blob:
            v = vals.vals
            w = width
            for i in range(count):
                v.append(int(blob[i * w:(i + 1) * w], 2))
            vals.n = count
            return vals
        for i in range(count):
            vals.append(blob[i * width:(i + 1) * width].decode("ascii", "replace"))
        return vals


# --------------------------------------------------------------------------- #
# header parsing (shared token walker from wavestore)
# --------------------------------------------------------------------------- #

def _parse_header(path: str):
    """Read only the VCD header (declarations + timescale).  ~0.1 s for 23k vars."""
    from .wavestore import _read_header

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        vars_raw, timescale, date, version, header_done = _read_header(fh)
    return vars_raw, timescale, date, version, header_done


def _tail_end_time(mm, size: int) -> int:
    """Last ``#<tick>`` in the file — a few ms from the tail (no full scan)."""
    tail = 8 * 1024 * 1024
    start = max(0, size - tail)
    chunk = mm[start:size]
    k = chunk.rfind(b"\n#")
    while k >= 0:
        e = chunk.find(b"\n", k + 2)
        raw = chunk[k + 2:e if e >= 0 else len(chunk)].strip()
        try:
            return int(raw)
        except ValueError:
            k = chunk.rfind(b"\n#", 0, k)
    # unusual: no newline before '#' in the tail → walk the whole file
    pos = size
    while pos > 0:
        pos = max(0, pos - tail)
        chunk = mm[pos:pos + tail]
        k = chunk.rfind(b"\n#")
        if k >= 0:
            e = chunk.find(b"\n", k + 2)
            try:
                return int(chunk[k + 2:e if e >= 0 else len(chunk)].strip())
            except ValueError:
                return 0
        if pos == 0:
            break
    return 0


# --------------------------------------------------------------------------- #
# LazyVcdStore
# --------------------------------------------------------------------------- #

class LazyVcdStore:
    """Header-only open + on-demand per-signal extraction from a big VCD."""

    lazy = True
    version = 0

    def __init__(self, vcd_path: str, sidecar_path: Optional[str] = None, cache_dir: Optional[str] = None):
        self.path = os.path.abspath(vcd_path)
        self._sidecar = sidecar_path  # store_path_for(vcd) — hash of abs path + size + mtime
        try:
            st = os.stat(self.path)
        except OSError as exc:  # pragma: no cover - guarded by caller
            raise LazyStoreError(f"VCD 文件不存在: {self.path}") from exc
        self._size = st.st_size
        self._mtime = int(st.st_mtime)
        self._fh = open(self.path, "rb")
        self._mm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
        self._lock = threading.RLock()
        self._eol = self._detect_eol()      # v0.35.0: robust 8 MB probe (LF / CRLF)
        t0 = time.time()
        vars_raw, timescale, date, version, header_done = _parse_header(self.path)
        if not header_done:
            self.close()
            raise LazyStoreError("VCD 缺少 $enddefinitions；文件可能损坏或不是 VCD。")
        self._vars = vars_raw
        self._width: Dict[str, int] = {}
        for v in vars_raw:
            self._width.setdefault(v["vcd_id"], v["width"])
        end_time = _tail_end_time(self._mm, self._size)
        self.header = {
            "version": 0,
            "lazy": True,
            "vcd_path": self.path,
            "vcd_size": self._size,
            "vcd_mtime": self._mtime,
            "timescale": timescale.to_dict(),
            "end_time": end_time,
            "date": date,
            "version_text": version,
            "build_seconds": None,
            "total_changes": 0,
            "vars": vars_raw,
            "signals": [],
        }
        # timestamp index (offsets + ticks), built lazily and persisted
        self._ts_offs: Optional[array] = None
        self._ts_vals: Optional[array] = None
        self._ts_lock = threading.Lock()
        # decoded series cache: vcd_id -> (array('q') ticks, list[str] values)
        self._series: "OrderedDict[str, tuple]" = OrderedDict()
        self._series_bytes = 0
        self._id_locks: Dict[str, threading.Lock] = {}
        self._budget = _cache_budget_bytes()
        self._lazy_root = self._lazy_dir(sidecar_path, cache_dir)
        self._disk_known: Dict[str, str] = {}
        self._loaded = 0
        self.stats = {"extracts": 0, "extract_seconds": 0.0, "disk_hits": 0, "memory_hits": 0, "slices": 0,
                      "disk_corrupt": 0, "batch_scans": 0, "batch_ids": 0}
        # v0.33.0: refs whose extraction failed → never schedule them again (the
        # trace treats them as unknown instead of polling "pending" forever).
        self._failed: set = set()
        self.last_window: Optional[dict] = None
        self.hits = 0
        self.misses = 0
        self.decoded_events = 0
        # v0.36.0: source fingerprint + manifest gate for the disk cache.
        # GPT-6.3-Astra review round 3: the cache lives in a GENERATION dir keyed
        # by the fingerprint + parser/format version:
        #     <sidecar>.lazy/gen-<12 hex>/{manifest.json, ts.bin, sig-*.bin}
        # Two processes that opened the same VCD before/after a source change
        # therefore write into DIFFERENT directories — an old-format file can
        # never be paired with a new manifest.  Old generation dirs are removed
        # lazily (after a grace period) so a reader still using one is not
        # pulled from under its feet.
        try:
            self._fingerprint = source_fingerprint(self.path)
        except OSError:
            self._fingerprint = {"size": self._size, "mtime_ns": self._mtime * 1_000_000_000,
                                 "head_sha256": "", "tail_sha256": ""}
        self._lazydir = os.path.join(self._lazy_root, self._gen_name())
        self.cache_status = self._prepare_cache()
        self.open_seconds = round(time.time() - t0, 3)

    # ---- v0.36.0: cache manifest (source fingerprint + parser version) ----
    def _gen_name(self) -> str:
        """Generation directory name: fingerprint + parser/format version → 12 hex."""
        blob = json.dumps({"fp": self._fingerprint, "parser": PARSER_VERSION,
                           "format": CACHE_FORMAT}, sort_keys=True, ensure_ascii=False)
        return "gen-" + hashlib.sha1(blob.encode("utf-8", "replace")).hexdigest()[:12]

    def _manifest_path(self) -> str:
        return os.path.join(self._lazydir, _MANIFEST_NAME)

    def _read_manifest(self) -> Optional[dict]:
        try:
            with open(self._manifest_path(), "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def _manifest_valid(self, m: Optional[dict]) -> bool:
        if not isinstance(m, dict):
            return False
        if m.get("format") != CACHE_FORMAT or m.get("parser") != PARSER_VERSION:
            return False
        return m.get("source") == self._fingerprint

    def _write_manifest(self) -> None:
        try:
            os.makedirs(self._lazydir, exist_ok=True)
            tmp = _tmp_name(self._manifest_path())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"format": CACHE_FORMAT, "parser": PARSER_VERSION,
                           "source": self._fingerprint, "vcd_path": self.path,
                           "created": time.time()}, fh, ensure_ascii=False)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, self._manifest_path())
        except OSError:
            pass

    @staticmethod
    def _is_cache_file(name: str) -> bool:
        low = name.lower()
        return ((name.startswith("sig-") and (low.endswith(".bin") or ".tmp" in low))
                or low.startswith("ts.bin") or name == _MANIFEST_NAME
                or name.startswith(_MANIFEST_NAME + ".tmp"))

    def _gc_other_gens(self) -> int:
        """Delayed GC of generation dirs that belong to other fingerprints.

        Only dirs whose mtime is older than ``_GEN_GRACE_S`` are removed, so a
        process still reading an old generation is not disturbed.  Legacy
        top-level v0.35 files (no fingerprint → cannot be verified) are removed
        immediately.  Returns the number of removed stale entries.
        """
        removed = 0
        other = 0
        try:
            if not os.path.isdir(self._lazy_root):
                return {"removed": 0, "other": 0}
            now = time.time()
            for name in os.listdir(self._lazy_root):
                full = os.path.join(self._lazy_root, name)
                if os.path.isdir(full) and name.startswith("gen-"):
                    if full == self._lazydir:
                        continue
                    other += 1
                    try:
                        age = now - os.path.getmtime(full)
                    except OSError:
                        age = 0
                    if age > _GEN_GRACE_S:
                        shutil.rmtree(full, ignore_errors=True)
                        removed += 1
                elif os.path.isfile(full) and self._is_cache_file(name):
                    # v0.32–v0.35 flat cache: no source fingerprint → drop it
                    other += 1
                    try:
                        os.remove(full)
                        removed += 1
                    except OSError:
                        pass
        except OSError:
            pass
        return {"removed": removed, "other": other}

    def _prepare_cache(self) -> dict:
        """Open the generation dir for this fingerprint; create a fresh manifest.

        Returns a small status dict for diagnostics / tests:
        ``{"valid": bool, "reason": str, "invalidated": bool}``.

        ``invalidated`` is True when the new generation had to start from
        scratch although some cache existed before (other generation dirs or
        legacy flat files) — i.e. the source changed / the parser version
        changed / the cache was written by v0.35.
        """
        status = {"valid": False, "reason": "", "invalidated": False}
        m = self._read_manifest()
        if self._manifest_valid(m):
            status["valid"] = True
            status["reason"] = "manifest ok"
            self._gc_other_gens()
            return status
        had_files = False
        try:
            if os.path.isdir(self._lazydir):
                for name in os.listdir(self._lazydir):
                    if self._is_cache_file(name):
                        had_files = True
                        try:
                            os.remove(os.path.join(self._lazydir, name))
                        except OSError:
                            pass
        except OSError:
            pass
        gc = self._gc_other_gens()
        had_other = bool(gc["other"])
        status["reason"] = ("manifest missing/incompatible → cache invalidated"
                            if (had_files or had_other) else "no cache yet")
        status["invalidated"] = bool(had_files or had_other)
        self._write_manifest()
        return status

    # ---- setup helpers ----------------------------------------------------
    def _detect_eol(self) -> bytes:
        """Dominant line ending of the value section (v0.35.0).

        The v0.32/0.34 sniff read only the first 64 KB (the header) and could
        mis-detect a file whose value lines start later.  Here we probe the first
        8 MB: any ``\r\n`` → CRLF, otherwise LF.  The scanners still validate
        whole lines with ``_parse_value_line`` (LF or CRLF accepted there); this
        hint only selects the fast ``bytes.find(id + eol)`` path, with a regex
        fallback when that pass finds nothing.
        """
        try:
            with open(self.path, "rb") as fh:
                head = fh.read(8 << 20)
            if b"\r\n" in head:
                return b"\r\n"
            if b"\n" in head:
                return b"\n"
        except OSError:
            pass
        return b"\n"

    def _lazy_dir(self, sidecar_path: Optional[str], cache_dir: Optional[str]) -> str:
        base = sidecar_path
        if not base:
            from .wavestore import store_path_for

            base = store_path_for(self.path)
        if cache_dir:
            base = os.path.join(cache_dir, os.path.basename(base))
        return os.path.splitext(base)[0] + ".lazy"

    def _ts_path(self) -> str:
        return os.path.join(self._lazydir, "ts.bin")

    # ---- metadata (WaveStore-compatible surface) --------------------------
    @property
    def total_changes(self) -> int:
        return 0          # unknown until every signal is extracted

    @property
    def end_time(self) -> int:
        return int(self.header.get("end_time") or 0)

    @property
    def build_seconds(self) -> Optional[float]:
        return None

    def timescale(self) -> Timescale:
        ts = self.header.get("timescale") or {}
        return Timescale(int(ts.get("value") or 1), str(ts.get("unit") or "ns"))

    def info(self) -> dict:
        return {
            "path": self.path,
            "bytes": self._size,
            "vcd_bytes": self._size,
            "total_changes": 0,
            "build_seconds": None,
            "signals": len(self._width),
            "lazy": True,
            "mode": "lazy",
            "open_seconds": self.open_seconds,
            "extracted_signals": self.stats["extracts"],
            "extract_seconds": round(self.stats["extract_seconds"], 2),
        }

    def cache_info(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._series), "bytes": self._series_bytes, "budget_bytes": self._budget,
                "hits": self.hits, "misses": self.misses, "slices": self.stats["slices"],
                "decoded_events": self.decoded_events, "last_window": self.last_window,
                "lazy": True, "extracts": self.stats["extracts"],
                "extract_seconds": round(self.stats["extract_seconds"], 2),
                "disk_hits": self.stats["disk_hits"],
                "disk_corrupt": self.stats.get("disk_corrupt", 0),
                "batch_scans": self.stats.get("batch_scans", 0),
                "batch_ids": self.stats.get("batch_ids", 0),
                "cache_format": CACHE_FORMAT, "parser": PARSER_VERSION,
                "cache_valid": bool(self.cache_status.get("valid")),
                "cache_gen": os.path.basename(self._lazydir),
            }

    def clear_cache(self) -> None:
        with self._lock:
            self._series.clear()
            self._series_bytes = 0

    def clear_disk_cache(self) -> bool:
        """v0.36.0: drop the on-disk lazy cache for this VCD (ALL generations).

        Removes every ``gen-*`` dir + legacy flat files under the lazy root,
        clears the in-memory series/timestamp index and writes a fresh manifest;
        the next access re-extracts from the VCD.  Returns True on success.
        """
        with self._lock:
            self._series.clear()
            self._series_bytes = 0
            self._ts_offs = self._ts_vals = None
        try:
            if os.path.isdir(self._lazy_root):
                for name in os.listdir(self._lazy_root):
                    full = os.path.join(self._lazy_root, name)
                    if os.path.isdir(full) and name.startswith("gen-"):
                        shutil.rmtree(full, ignore_errors=True)
                    elif os.path.isfile(full) and self._is_cache_file(name):
                        try:
                            os.remove(full)
                        except OSError:
                            pass
            self.cache_status = {"valid": False, "reason": "cleared by user", "invalidated": True}
            self._write_manifest()
            return True
        except OSError:
            return False

    def has_cached(self, vcd_id: str) -> bool:
        """True when this signal's series is already in memory or on disk.

        Used by the v0.29 signal tracer: auxiliary operands are only read when
        they are already extracted, so a single trace never triggers a fresh
        multi-second scan of the whole VCD for every condition/RHS identifier.

        v0.32.0: LOCK-FREE — it used to take ``self._lock`` while the
        background extraction thread was building the 12 s timestamp index
        UNDER that lock, which blocked every "is it cached yet?" probe for the
        whole scan (the UI's pending poll and the hover-value request both
        stalled ~14 s).  Dict membership is atomic under the GIL; the lock is
        not needed for a hint.
        """
        try:
            if vcd_id in self._series:
                return True
        except Exception:
            pass
        try:
            return os.path.isfile(self._disk_path(vcd_id))
        except Exception:
            return False

    def close(self) -> None:
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            self._fh.close()
        except Exception:
            pass

    # ---- timestamp index ---------------------------------------------------
    def _ts_index(self) -> Tuple[array, array]:
        """(offsets of '#' line starts, tick values) — built once, persisted."""
        if self._ts_offs is not None and self._ts_vals is not None:
            return self._ts_offs, self._ts_vals
        with self._ts_lock:
            if self._ts_offs is not None:
                return self._ts_offs, self._ts_vals
            offs = vals = None
            p = self._ts_path()
            try:
                if os.path.isfile(p):
                    with open(p, "rb") as fh:
                        buf = fh.read()
                    # v0.36.0: WBTS2 = magic + count + offs + vals + CRC32(everything before it)
                    if buf[:len(_TS_MAGIC)] == _TS_MAGIC and len(buf) >= len(_TS_MAGIC) + 8 + 4:
                        body = buf[:-4]
                        want = struct.unpack("<I", buf[-4:])[0]
                        if (zlib.crc32(body) & 0xFFFFFFFF) == want:
                            cnt = struct.unpack("<Q", body[len(_TS_MAGIC):len(_TS_MAGIC) + 8])[0]
                            need = len(_TS_MAGIC) + 8 + cnt * 16
                            if len(body) == need:
                                o = array("Q"); o.frombytes(body[len(_TS_MAGIC) + 8:len(_TS_MAGIC) + 8 + cnt * 8])
                                v = array("q"); v.frombytes(body[len(_TS_MAGIC) + 8 + cnt * 8:need])
                                if len(o) == cnt and len(v) == cnt:
                                    offs, vals = o, v
                                else:
                                    with self._lock:
                                        self.stats["disk_corrupt"] += 1
                            else:
                                with self._lock:
                                    self.stats["disk_corrupt"] += 1
                        else:
                            with self._lock:
                                self.stats["disk_corrupt"] += 1
            except Exception:
                offs = vals = None
            if offs is None:
                offs, vals = self._build_ts_index()
                tmp = _tmp_name(p)
                try:
                    os.makedirs(self._lazydir, exist_ok=True)
                    crc = 0
                    with open(tmp, "wb") as fh:
                        for chunk in (_TS_MAGIC, struct.pack("<Q", len(offs)),
                                      offs.tobytes(), vals.tobytes()):
                            fh.write(chunk)
                            crc = zlib.crc32(chunk, crc)
                        fh.write(struct.pack("<I", crc & 0xFFFFFFFF))
                        fh.flush()
                        try:
                            os.fsync(fh.fileno())
                        except OSError:
                            pass
                    os.replace(tmp, p)
                except OSError:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except OSError:
                        pass
            self._ts_offs, self._ts_vals = offs, vals
            return offs, vals

    def _build_ts_index(self) -> Tuple[array, array]:
        """v0.34.0: stream complete line blocks and match whole timestamp lines.

        ``^#<digits>`` with optional surrounding spaces/tabs and CR — so LF and
        CRLF both work, and a final ``#t`` without a trailing newline is kept
        (the block generator appends a virtual LF at EOF).  Offsets are those
        of the real file (the ``#`` character), identical to v0.32+ ``ts.bin``.
        """
        offs = array("Q")
        vals = array("q")
        with open(self.path, "rb") as fh:
            for base, data, end in _iter_raw_blocks(fh, eof=self._eol):
                pos = 0
                find = data.find
                if data[:1] == b"#":                 # first line of this block (= a line start)
                    e = find(b"\n", 1, end)
                    raw = data[1:e if e >= 0 else end].strip(b" \t\r")
                    if raw and raw.isdigit():
                        offs.append(base)
                        vals.append(int(raw))
                while True:
                    k = find(b"\n#", pos, end)
                    if k < 0:
                        break
                    pos = k + 2
                    e = find(b"\n", pos)
                    if e < 0 or e >= end:              # timestamp line still incomplete
                        break
                    raw = data[pos:e].strip(b" \t\r")
                    if raw and raw.isdigit():
                        offs.append(base + k + 1)
                        vals.append(int(raw))
        return offs, vals

    # ---- extraction --------------------------------------------------------
    def _disk_path(self, vcd_id: str) -> str:
        return os.path.join(self._lazydir, _sig_cache_name(vcd_id))

    def _load_series(self, vcd_id: str):
        """Return (ticks, values) for a raw VCD id — memory → disk → scan."""
        with self._lock:
            rec = self._series.get(vcd_id)
            if rec is not None:
                self._series.move_to_end(vcd_id)
                self.stats["memory_hits"] += 1
                return rec
            ilock = self._id_locks.get(vcd_id)
            if ilock is None:
                ilock = self._id_locks[vcd_id] = threading.Lock()
        with ilock:                                   # single-flight per signal
            with self._lock:
                rec = self._series.get(vcd_id)
                if rec is not None:
                    self._series.move_to_end(vcd_id)
                    self.stats["memory_hits"] += 1
                    return rec
            width = self._width.get(vcd_id)
            if width is None:
                return array("q"), []
            p = self._disk_path(vcd_id)
            rec = None
            try:
                if os.path.isfile(p):
                    rec = self._read_sig_cache(p, width)
                    if rec is not None:
                        with self._lock:
                            self.stats["disk_hits"] += 1
                    else:
                        # v0.36.0: corrupted/truncated/foreign → auto rebuild below
                        with self._lock:
                            self.stats["disk_corrupt"] += 1
            except Exception:
                rec = None
                with self._lock:
                    self.stats["disk_corrupt"] += 1
            if rec is None:
                t = time.time()
                rec = self._scan_signal(vcd_id, width)
                dt = time.time() - t
                with self._lock:
                    self.stats["extracts"] += 1
                    self.stats["extract_seconds"] += dt
                self._write_sig_cache(p, rec[0], rec[1], width)
            with self._lock:
                cur = self._series.get(vcd_id)
                if cur is not None:
                    return cur
                self._series[vcd_id] = rec
                self._series_bytes += self._rec_bytes(rec)
                while self._series_bytes > self._budget and len(self._series) > 1:
                    _k, old = self._series.popitem(last=False)
                    self._series_bytes -= self._rec_bytes(old)
                return rec

    @staticmethod
    def _rec_bytes(rec) -> int:
        ticks, vals = rec
        if hasattr(vals, "memory_bytes"):
            return len(ticks) * 8 + vals.memory_bytes()
        return len(ticks) * 8 + sum(8 + len(v) + 8 for v in vals)

    # ---- v0.33.0: batch extraction (one VCD pass for several signals) -----
    def _store_series(self, vcd_id: str, rec) -> tuple:
        """Insert one extracted series into the memory LRU (budgeted)."""
        with self._lock:
            cur = self._series.get(vcd_id)
            if cur is not None:
                return cur
            self._series[vcd_id] = rec
            self._series_bytes += self._rec_bytes(rec)
            while self._series_bytes > self._budget and len(self._series) > 1:
                _k, old = self._series.popitem(last=False)
                self._series_bytes -= self._rec_bytes(old)
            return rec

    def _scan_signal(self, vcd_id: str, width: int) -> Tuple[array, "_SeriesValues"]:
        """Extract ONE signal (compatibility wrapper around the unified scanner)."""
        rec = self._scan_ids([vcd_id]).get(vcd_id)
        if rec is None:
            return array("q"), _SeriesValues(width)
        return rec

    def _scan_many(self, vcd_ids) -> Dict[str, tuple]:
        """Extract a batch of VCD ids in ONE streaming pass (v0.34.0 unified).

        Shared by the single-signal path, the batch prefetch worker and the
        tests: the timestamp index, the value lines and the EOF handling all
        come from ``_iter_line_blocks`` + ``_parse_value_line`` — so the three
        scans cannot disagree about chunk boundaries, LF vs CRLF, or a final
        line without a newline.

        Returns ``{vcd_id: (ticks_array, _SeriesValues)}``.
        """
        return self._scan_ids(vcd_ids)

    def _scan_ids(self, vcd_ids) -> Dict[str, tuple]:
        ids = [i for i in dict.fromkeys(vcd_ids) if i and i in self._width]
        if not ids:
            return {}
        offs, vals = self._ts_index()
        nts = len(offs)
        ticks = {i: array("q") for i in ids}
        values = {i: _SeriesValues(self._width[i]) for i in ids}
        last = {i: None for i in ids}
        id_b = {i: i.encode("utf-8", "replace") for i in ids}
        norm = _norm_value
        kk = -1

        if len(ids) == 1:
            # v0.35.0: single id → bytes.find(id + eol) on the raw chunk (fast,
            # ~old v0.32 speed), then the SAME whole-line validation as the batch
            # path.  If that pass finds nothing (EOL hint wrong / unusual
            # spacing) fall back to the EOL-agnostic regex lookahead.
            only = ids[0]
            key_b = id_b[only]
            kb = len(key_b)
            tks, vls = ticks[only], values[only]
            width = self._width[only]
            wpat = re.compile(re.escape(key_b) + rb"(?=[ \t]*\r?\n)")
            pat_fast = key_b + self._eol
            hits = 0
            with open(self.path, "rb") as fh:
                for base, data, end in _iter_raw_blocks(fh, eof=self._eol):
                    if end <= 0:
                        continue
                    pos = 0
                    while True:
                        i = data.find(pat_fast, pos, end)
                        if i < 0:
                            break
                        pos = i + 1
                        j = i + kb
                        parsed = _parse_value_line(data, i, j, end)
                        if parsed is None:
                            continue
                        ls, raw = parsed
                        ls_abs = base + ls
                        while kk + 1 < nts and offs[kk + 1] <= ls_abs:
                            kk += 1
                        v = norm(raw, width)
                        if v == last[only]:
                            continue          # only real value changes (WaveStore.emit)
                        last[only] = v
                        tks.append(vals[kk] if kk >= 0 else 0)
                        vls.append(v)
                        hits += 1
            if hits == 0:
                with open(self.path, "rb") as fh:
                    for base, data, end in _iter_raw_blocks(fh, eof=self._eol):
                        for m in wpat.finditer(data):
                            i = m.start()
                            if m.end() > end:
                                continue
                            parsed = _parse_value_line(data, i, i + kb, end)
                            if parsed is None:
                                continue
                            ls, raw = parsed
                            ls_abs = base + ls
                            while kk + 1 < nts and offs[kk + 1] <= ls_abs:
                                kk += 1
                            v = norm(raw, width)
                            if v == last[only]:
                                continue
                            last[only] = v
                            tks.append(vals[kk] if kk >= 0 else 0)
                            vls.append(v)
            return {only: (tks, vls)}

        # several ids: one C-level regex alternation per raw chunk (matches in
        # the incomplete tail skipped; whole-line validated with `end`)
        id_from_b = {b: i for i, b in id_b.items()}
        pat = re.compile(b"|".join(re.escape(id_b[i])
                                   for i in sorted(ids, key=lambda x: -len(id_b[x]))))
        with open(self.path, "rb") as fh:
            for base, data, end in _iter_raw_blocks(fh, eof=self._eol):
                for m in pat.finditer(data):
                    key = id_from_b.get(m.group(0))
                    if key is None or m.end() > end:
                        continue
                    parsed = _parse_value_line(data, m.start(), m.end(), end)
                    if parsed is None:
                        continue
                    ls, raw = parsed
                    ls_abs = base + ls
                    while kk + 1 < nts and offs[kk + 1] <= ls_abs:
                        kk += 1
                    v = norm(raw, self._width[key])
                    if v == last[key]:
                        continue          # only real value changes (WaveStore.emit)
                    last[key] = v
                    ticks[key].append(vals[kk] if kk >= 0 else 0)
                    values[key].append(v)
        return {i: (ticks[i], values[i]) for i in ids}

    def extract_many(self, vcd_ids) -> Dict[str, tuple]:
        """Extract + cache a batch of VCD ids in one pass (v0.33.0; v0.36.0 fix).

        v0.36.0 (GPT-6.3-Astra review): the returned dict now covers ALL
        requested ids — memory hits, disk hits AND freshly scanned ones.  Before
        it returned only memory + new scans, so a signal found on disk after a
        restart was silently missing from the result.

        Used by the background prefetch worker and by the wave HTTP layer
        (``ensure_many``): one VCD pass for every missing id.
        """
        return self.ensure_many(vcd_ids)

    def ensure_many(self, vcd_ids) -> Dict[str, tuple]:
        """Make sure every requested id is in memory; scan all misses in ONE pass.

        v0.36.0 "visible signals merged request" (GPT-6.3-Astra review):
        ``/api/wave/changes`` used to call ``slice()`` per id → for a lazy store
        each uncached id triggered its own full-file scan (N ids = N × ~20 s).
        The handler now calls this once for the whole visible set:

          1. memory LRU hits are returned immediately;
          2. ids already on disk (but not in memory) are loaded from disk
             (a few hundred ms for six large series, no VCD scan);
          3. ALL still-missing ids are scanned together in ONE VCD pass
             (``_scan_many``), written to the per-signal cache and stored;
          4. the returned dict holds every requested id.  The caller must use
             these records directly (``slice_many`` does) instead of relying on
             the LRU: a big batch can exceed the memory budget and evict the
             earliest records — re-loading them via ``_load_series`` would hit
             the disk cache (not rescan), but using the returned objects avoids
             even that I/O.
        """
        refs = [r for r in dict.fromkeys(vcd_ids) if r and r in self._width]
        if not refs:
            return {}
        recs: Dict[str, tuple] = {}
        with self._lock:
            for r in refs:
                rec = self._series.get(r)
                if rec is not None:
                    self._series.move_to_end(r)
                    recs[r] = rec
        # disk hits that are not in memory (restart case)
        disk = [r for r in refs if r not in recs and r not in self._failed]
        for r in disk:
            try:
                if os.path.isfile(self._disk_path(r)):
                    rec = self._load_series(r)
                    if rec is not None:
                        recs[r] = rec
            except Exception:
                pass
        need = [r for r in refs if r not in recs and r not in self._failed]
        if need:
            t = time.time()
            try:
                scanned = self._scan_many(need)
            except Exception:
                scanned = {}
                for r in need:
                    self._failed.add(r)
            fresh: Dict[str, tuple] = {}
            for r, rec in scanned.items():
                try:
                    self._write_sig_cache(self._disk_path(r), rec[0], rec[1], self._width[r])
                except Exception:
                    pass
                self._store_series(r, rec)
                fresh[r] = rec          # strong ref: survives LRU eviction
                recs[r] = rec
            with self._lock:
                self.stats["extracts"] += len(fresh)
                self.stats["extract_seconds"] += time.time() - t
                self.stats["batch_scans"] += 1
                self.stats["batch_ids"] += len(fresh)
        return recs

    def slice_many(self, vcd_ids, start: int, end: int, max_points: int = 0) -> Dict[str, tuple]:
        """v0.36.0: merged extraction + slice for a whole visible set (ONE scan).

        Returns ``{vcd_id: (events, raw, decimated)}``.  Uses the records from
        ``ensure_many`` directly so an LRU eviction mid-batch never costs a
        second load; unknown ids get the same empty answer as ``slice``.
        """
        refs = [r for r in dict.fromkeys(vcd_ids) if r]
        recs = self.ensure_many(refs)
        out: Dict[str, tuple] = {}
        for r in refs:
            w = self._width.get(r)
            if w is None:
                out[r] = ([[max(0, start), "x"]], 0, False)
                continue
            rec = recs.get(r)
            if rec is None:
                rec = self._load_series(r)      # failed/unknown → normal path
            out[r] = self._slice_rec(rec, w, start, end, max_points, sid=r)
        return out

    # ---- per-signal disk cache --------------------------------------------
    def _write_sig_cache(self, path: str, ticks: array, values, width: int) -> None:
        """Write a WBSIG3 record atomically (v0.36: CRC32 + PID/random temp name).

        Layout (little-endian):
            magic b"WBSIG3\\n" | version u16 | flags u16 | width u32 | count u64
            | ticks (count × int64) | ascii values (count × width bytes) | crc32 u32
        The CRC covers every byte before it.  A reader that finds a bad CRC
        discards the record and re-extracts the signal (self-healing).
        """
        cnt = len(ticks)
        tmp = _tmp_name(path)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if hasattr(values, "to_ascii"):
                vblob = values.to_ascii()
            else:
                buf = bytearray(cnt * width)
                for i, v in enumerate(values):
                    b = v.encode("ascii", "replace")
                    if len(b) < width:
                        b = b + b"0" * (width - len(b))
                    elif len(b) > width:
                        b = b[-width:]
                    buf[i * width:(i + 1) * width] = b
                vblob = bytes(buf)
            tb = ticks.tobytes()
            crc = 0
            with open(tmp, "wb") as fh:
                for chunk in (_SIG_MAGIC_V3, _SIG_HDR.pack(_SIG_VERSION, 0, width, cnt), tb, vblob):
                    fh.write(chunk)
                    crc = zlib.crc32(chunk, crc)
                fh.write(struct.pack("<I", crc & 0xFFFFFFFF))
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp, path)
        except OSError:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    def _read_sig_cache(self, path: str, width: int):
        """Read one per-signal record; None when absent/corrupt/foreign.

        WBSIG3 is verified with its CRC32.  The legacy WBSIG2 layout is still
        accepted (only reachable when the dir manifest proved the source
        fingerprint matches) so an older file is not needlessly re-scanned.
        """
        with open(path, "rb") as fh:
            buf = fh.read()
        if buf[:len(_SIG_MAGIC_V3)] == _SIG_MAGIC_V3:
            head_len = len(_SIG_MAGIC_V3) + _SIG_HDR.size
            if len(buf) < head_len + 4:
                return None
            body = buf[:-4]
            want = struct.unpack("<I", buf[-4:])[0]
            if (zlib.crc32(body) & 0xFFFFFFFF) != want:
                return None
            ver, _flags, w, cnt = _SIG_HDR.unpack_from(body, len(_SIG_MAGIC_V3))
            if ver != _SIG_VERSION or w != width:
                return None
            need = head_len + cnt * 8 + cnt * w
            if len(body) != need:
                return None
            ticks = array("q")
            ticks.frombytes(body[head_len:head_len + cnt * 8])
            if len(ticks) != cnt:
                return None
            blob = body[head_len + cnt * 8:need]
            values = _SeriesValues.from_ascii(blob, width, cnt)
            return ticks, values
        if buf[:len(_SIG_MAGIC)] == _SIG_MAGIC:
            # legacy v0.32–v0.35 layout: magic + width u32 + count u64 + ticks + ascii
            if len(buf) < len(_SIG_MAGIC) + 12:
                return None
            w, cnt = struct.unpack_from("<IQ", buf, len(_SIG_MAGIC))
            if w != width:
                return None
            off = len(_SIG_MAGIC) + 12
            if len(buf) < off + cnt * 8 + cnt * w:
                return None
            ticks = array("q")
            ticks.frombytes(buf[off:off + cnt * 8])
            if len(ticks) != cnt:
                return None
            blob = buf[off + cnt * 8:off + cnt * 8 + cnt * w]
            values = _SeriesValues.from_ascii(blob, width, cnt)
            return ticks, values
        return None

    # ---- record access (WaveStore-compatible) -----------------------------
    def count(self, sid: str) -> int:
        if sid not in self._width:
            return 0
        ticks, _ = self._load_series(sid)
        return len(ticks)

    def value_at(self, sid: str, t: int) -> str:
        if sid not in self._width:
            return "x"
        width = self._width[sid]
        if t < 0:
            return "x" * width
        ticks, vals = self._load_series(sid)
        if not ticks:
            return "x" * width
        i = bisect.bisect_right(ticks, t) - 1
        if i < 0:
            i = 0
        return vals[i]

    def last_change(self, sid: str, t: int) -> Optional[dict]:
        """v0.30.0: last real value change at/before ``t`` (bisect + short scan)."""
        if sid not in self._width:
            return None
        t = int(t)
        if t < 0:
            return None
        ticks, vals = self._load_series(sid)
        if len(ticks) < 2:
            return None
        i = bisect.bisect_right(ticks, t) - 1
        if i < 1:
            return None
        if hasattr(vals, "key"):
            cur_k = vals.key(i)
            j = i - 1
            while j >= 0 and vals.key(j) == cur_k:
                j -= 1
            if j < 0:
                return None
            prev_v = vals.get(j)
            cur_v = vals.get(i)
        else:
            cur_v = vals[i]
            j = i - 1
            while j >= 0 and vals[j] == cur_v:
                j -= 1
            if j < 0:
                return None
            prev_v = vals[j]
        cur_t = int(ticks[i])
        return {"t": cur_t, "prev": prev_v, "prev_t": int(ticks[j]),
                "next": cur_v, "at": cur_t == t, "dt": t - cur_t}

    def slice(self, sid: str, start: int, end: int, max_points: int = 0) -> Tuple[List[list], int, bool]:
        """Changes in ``[start, end]`` with the carried-in value first (see WaveStore.slice)."""
        width = self._width.get(sid)
        if width is None:
            return [[max(0, start), "x"]], 0, False
        if start < 0:
            start = 0
        return self._slice_rec(self._load_series(sid), width, start, end, max_points, sid=sid)

    def _slice_rec(self, rec, width: int, start: int, end: int, max_points: int = 0,
                   sid: str = "") -> Tuple[List[list], int, bool]:
        """Slice one already-loaded ``(ticks, values)`` record (v0.36 shared helper)."""
        if start < 0:
            start = 0
        ticks, vals = rec
        n = len(ticks)
        if n == 0:
            return [[start, "x" * width]], 0, False
        with self._lock:
            self.stats["slices"] += 1
        i1 = bisect.bisect_right(ticks, end)
        if i1 <= 0:
            self.last_window = {"id": sid, "start": start, "end": end, "events": 1, "raw": 0, "decimated": False, "cached": False}
            return [[start, "x" * width]], 0, False
        i0 = bisect.bisect_right(ticks, start) - 1
        if i0 < 0:
            i0 = 0
        raw = i1 - i0
        if max_points and raw > max_points:
            bucket = (raw + max_points - 1) // max_points
            ev = []
            a = i0
            while a < i1:
                b = min(a + bucket, i1)
                v_first = vals[a]
                ev.append([ticks[a], v_first])
                if b - 1 > a:
                    v_last = vals[b - 1]
                    if v_last != v_first:
                        ev.append([ticks[b - 1], v_last])
                a = b
            dec = True
        else:
            ev = [[ticks[i], vals[i]] for i in range(i0, i1)]
            dec = False
        self.decoded_events += len(ev)
        self.last_window = {"id": sid, "start": start, "end": end, "events": len(ev), "raw": raw,
                            "decimated": dec, "cached": False}
        return ev, raw, dec

    def iter_series(self, sid: str) -> Iterator[Tuple[int, str]]:
        if sid not in self._width:
            return
        ticks, vals = self._load_series(sid)
        for i in range(len(ticks)):
            yield ticks[i], vals[i]

    def count_in(self, sid: str, start: int, end: int) -> int:
        if sid not in self._width:
            return 0
        ticks, _ = self._load_series(sid)
        if not ticks:
            return 0
        i0 = bisect.bisect_left(ticks, start)
        i1 = bisect.bisect_right(ticks, end)
        return max(0, i1 - i0)

    def series_counts(self, start: int, end: int) -> Dict[str, int]:
        """Only the already-extracted signals (a full scan of 23k signals is never worth it)."""
        out = {}
        for sid in list(self._series.keys()):
            out[sid] = self.count_in(sid, start, end)
        return out


# --------------------------------------------------------------------------- #
# instance cache (mirrors wavestore._instances / open_or_build)
# --------------------------------------------------------------------------- #

_lazy_lock = threading.Lock()
_lazy_instances: Dict[str, LazyVcdStore] = {}


def open_lazy(vcd_path: str, sidecar_path: Optional[str] = None, cache_dir: Optional[str] = None) -> LazyVcdStore:
    """Return the shared :class:`LazyVcdStore` for a VCD (created on first use)."""
    from .wavestore import store_path_for

    ap = os.path.abspath(vcd_path)
    key = sidecar_path or store_path_for(ap)
    if cache_dir:
        key = os.path.join(cache_dir, os.path.basename(key))
    with _lazy_lock:
        inst = _lazy_instances.get(key)
        if inst is not None:
            try:
                st = os.stat(ap)
                if inst._size == st.st_size and inst._mtime == int(st.st_mtime):
                    return inst
            except OSError:
                pass
            try:
                inst.close()
            except Exception:
                pass
            _lazy_instances.pop(key, None)
        inst = LazyVcdStore(ap, sidecar_path=key)
        _cleanup_stale_build(key)
        _lazy_instances[key] = inst
        return inst


def _cleanup_stale_build(sidecar_path: str) -> None:
    """Remove a leftover ``<sidecar>.build`` dir from an interrupted classic build.

    Lazy mode never builds the ``.wbw`` sidecar, so a stale build directory (the
    13.6 GB CoreMark build once left a 6.4 GB ``spool.bin`` behind) is garbage.
    Only removed when nothing touched it for 5 minutes (an active build keeps
    writing its spool file).
    """
    d = sidecar_path + ".build"
    try:
        if not os.path.isdir(d):
            return
        newest = os.path.getmtime(d)
        for root, _dirs, files in os.walk(d):
            for f in files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(root, f)))
                except OSError:
                    pass
        if time.time() - newest > 300:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def reset_lazy_cache() -> None:
    """Close + forget all lazy stores (tests / reload)."""
    with _lazy_lock:
        for s in _lazy_instances.values():
            try:
                s.close()
            except Exception:
                pass
        _lazy_instances.clear()


def lazy_info() -> List[dict]:
    """Diagnostics for currently open lazy stores."""
    with _lazy_lock:
        return [dict(s.info(), cache=s.cache_info()) for s in _lazy_instances.values()]
