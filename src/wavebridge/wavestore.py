"""Disk-backed waveform store (v0.12).

A large VCD is never materialised in memory as Python objects.  The first time
it is opened, the file is streamed once into a compact binary sidecar
(``*.wbw``): for every signal a sorted array of ``(tick, packed value)``
records.  After that:

* only the header (signal table) is loaded — a few kilobytes;
* the sidecar is memory-mapped, so the OS page cache keeps the hot pages and
  the Python heap stays flat;
* point lookups (``value_at``), window slices (``slice``) and ranges are
  binary searches over the mapped records;
* decoded windows pass through a small byte-budgeted LRU cache (default
  ``WAVEBRIDGE_STORE_CACHE_MB`` = 48 MB), so only what is being looked at —
  the visible signals in the visible time window — lives in memory.

Record layout per signal (``nb = ceil(width / 8)``)::

    <Q tick | nb bytes bit-mask | nb bytes x-mask | nb bytes z-mask

Values are bit strings exactly like ``parse_vcd`` produces (MSB first, only
``0 1 x z``).  Small VCDs keep the classic in-memory path (``WaveData.from_vcd``
decides by file size; ``WAVEBRIDGE_WAVE_STORE=always|never|auto`` overrides).
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import struct
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Dict, Iterable, List, Optional, Tuple

from .vcd import TIME_UNIT_FS, Timescale, VcdError, _normalize_vector, _parse_timescale

MAGIC = b"WBWS2\n"
CACHE_DIR_ENV = "WAVEBRIDGE_WAVE_STORE_DIR"
CACHE_MB_ENV = "WAVEBRIDGE_STORE_CACHE_MB"
DISK_THRESHOLD = 24 * 1024 * 1024  # VCDs >= 24 MB go to the disk-backed store
DEFAULT_CACHE_MB = 48.0

_DUMP_KEYWORDS = {"$dumpvars", "$dumpall", "$dumpon", "$dumpoff", "$end", "$enddefinitions"}


class StoreError(VcdError):
    """Raised when a VCD cannot be converted to the disk store."""


# v0.29.0: observable build progress — the server's /api/boot polls this while
# the classic sidecar build runs in a background thread, so the UI can show a
# real progress bar instead of looking frozen.
_BUILD_PROGRESS: Optional[dict] = None
_BUILD_PROGRESS_LOCK = threading.Lock()


def _set_build_progress(**kw) -> None:
    global _BUILD_PROGRESS
    with _BUILD_PROGRESS_LOCK:
        if _BUILD_PROGRESS is None:
            _BUILD_PROGRESS = {}
        _BUILD_PROGRESS.update(kw)


def clear_build_progress() -> None:
    global _BUILD_PROGRESS
    with _BUILD_PROGRESS_LOCK:
        _BUILD_PROGRESS = None


def build_progress() -> Optional[dict]:
    """Snapshot of the in-flight .wbw build, or None when nothing is building."""
    with _BUILD_PROGRESS_LOCK:
        return dict(_BUILD_PROGRESS) if _BUILD_PROGRESS is not None else None


# --------------------------------------------------------------------------- #
# cache location
# --------------------------------------------------------------------------- #

def default_cache_dir() -> str:
    override = os.environ.get(CACHE_DIR_ENV)
    if override:
        return os.path.abspath(override)
    home = os.path.expanduser("~")
    return os.path.join(home, ".wavebridge", "cache", "wavestore")


def store_path_for(vcd_path: str) -> str:
    """Stable sidecar path for a VCD (path + size + mtime hashed)."""
    ap = os.path.abspath(vcd_path)
    try:
        st = os.stat(ap)
        key = f"{ap}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        key = ap
    h = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:24]
    base = os.path.splitext(os.path.basename(ap))[0]
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in base)[:32]
    return os.path.join(default_cache_dir(), f"{safe}-{h}.wbw")


# --------------------------------------------------------------------------- #
# value packing
# --------------------------------------------------------------------------- #

def _pack_value(v: str, width: int, nb: int) -> bytes:
    """Pack a width-char bit string into nb*3 bytes (bits | x | z)."""
    if "x" not in v and "z" not in v:
        return int(v, 2).to_bytes(nb, "little") + b"\x00" * (2 * nb)
    bits = xm = zm = 0
    for i, ch in enumerate(reversed(v)):
        if ch == "1":
            bits |= 1 << i
        elif ch == "x":
            xm |= 1 << i
        elif ch == "z":
            zm |= 1 << i
    return bits.to_bytes(nb, "little") + xm.to_bytes(nb, "little") + zm.to_bytes(nb, "little")


def _unpack_value(mv, pos: int, width: int, nb: int) -> str:
    """Decode nb*3 bytes at ``pos`` of ``mv`` into a width-char bit string."""
    bits = int.from_bytes(mv[pos:pos + nb], "little")
    xm = int.from_bytes(mv[pos + nb:pos + 2 * nb], "little")
    zm = int.from_bytes(mv[pos + 2 * nb:pos + 3 * nb], "little")
    if not xm and not zm:
        return format(bits, "0%db" % width) if width else "0"
    out = ["0"] * width
    for i in range(width):
        if (xm >> i) & 1:
            out[width - 1 - i] = "x"
        elif (zm >> i) & 1:
            out[width - 1 - i] = "z"
        elif (bits >> i) & 1:
            out[width - 1 - i] = "1"
    return "".join(out)


# --------------------------------------------------------------------------- #
# sidecar builder (streaming: one read of the VCD, bounded memory)
# --------------------------------------------------------------------------- #

def _read_header(fh):
    """Token-stream parse of the VCD header (mirrors ``vcd.parse_vcd``).

    Returns ``(vars_list, timescale, date, version, header_done)`` where each
    var is a dict.
    """
    scope_stack: List[str] = []
    vars_raw: List[dict] = []
    timescale = Timescale(1, "ns")
    date = ""
    version = ""
    buf = ""
    pending: List[str] = []
    header_done = False

    def read_token():
        nonlocal buf
        while True:
            if not buf.strip():
                line = fh.readline()
                if not line:
                    return None
                buf = line
            parts = buf.split(None, 1)
            if not parts:
                buf = ""
                continue
            if len(parts) == 1:
                buf = ""
                return parts[0]
            buf = parts[1]
            return parts[0]

    while True:
        tok = read_token()
        if tok is None:
            break
        if tok == "$enddefinitions":
            rest = buf.lstrip()
            if rest.startswith("$end"):
                _ = read_token()
            header_done = True
            break
        if tok == "$end":
            if not pending:
                continue
            kw = pending[0]
            args = pending[1:]
            if kw == "$timescale":
                timescale = _parse_timescale(" ".join(args))
            elif kw == "$date":
                date = " ".join(args)
            elif kw == "$version":
                version = " ".join(args)
            elif kw == "$scope":
                if args:
                    if len(args) >= 2:
                        name = args[1] + "".join(args[2:])
                    else:
                        name = args[-1]
                    scope_stack.append(name.lstrip("\\"))
            elif kw == "$upscope":
                if scope_stack:
                    scope_stack.pop()
            elif kw == "$var":
                if len(args) >= 4:
                    vtype = args[0]
                    try:
                        width = int(args[1])
                    except ValueError:
                        width = 1
                    vid = args[2]
                    ref = args[3].lstrip("\\")
                    range_tok = " ".join(args[4:]).strip()
                    msb, lsb = (width - 1 if width >= 1 else 0), 0
                    if range_tok:
                        import re as _re
                        rm = _re.search(r"\[\s*(-?\d+)\s*(?::\s*(-?\d+)\s*)?\]", range_tok)
                        if rm:
                            if rm.group(2) is not None:
                                msb, lsb = int(rm.group(1)), int(rm.group(2))
                            else:
                                msb = lsb = int(rm.group(1))
                    vars_raw.append({
                        "vcd_id": vid,
                        "name": ref,
                        "base_name": ref,
                        "scope": ".".join(scope_stack),
                        "width": max(1, width),
                        "msb": msb,
                        "lsb": lsb,
                        "var_type": vtype,
                    })
            pending = []
            continue
        if not pending and tok.startswith("$"):
            pending = [tok]
        elif pending:
            pending.append(tok)
    return vars_raw, timescale, date, version, header_done


def _build_store(vcd_path: str, dest: str) -> dict:
    """Stream ``vcd_path`` into the binary sidecar at ``dest`` (atomic)."""
    t0 = time.time()
    if not os.path.exists(vcd_path):
        raise StoreError(f"VCD 文件不存在: {vcd_path}")
    if os.path.splitext(vcd_path)[1].lower() in (".gz", ".bz2", ".xz"):
        raise StoreError("暂不支持压缩的 VCD，请先解压 (gzip -d)。")

    tmpdir = dest + ".build"
    os.makedirs(tmpdir, exist_ok=True)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    total_bytes = os.path.getsize(vcd_path)
    _set_build_progress(path=os.path.abspath(vcd_path), phase="scan", done=0,
                        total=total_bytes, started=t0, signals=0)

    try:
        with open(vcd_path, "r", encoding="utf-8", errors="replace") as fh:
            vars_raw, timescale, date, version, header_done = _read_header(fh)
            if not header_done:
                raise StoreError("VCD 缺少 $enddefinitions；文件可能损坏或不是 VCD。")

            width_by_id: Dict[str, int] = {}
            for v in vars_raw:
                width_by_id.setdefault(v["vcd_id"], v["width"])

            # Per-id streaming state.  buf = pending records (< FLUSH bytes),
            # chunks = list of (spool_offset, length) already spooled.
            FLUSH = 512 * 1024
            state: Dict[str, dict] = {}
            spool_path = os.path.join(tmpdir, "spool.bin")
            spool = open(spool_path, "wb")
            spool_pos = 0

            def new_state(width: int) -> dict:
                nb = (width + 7) // 8
                return {"width": width, "nb": nb, "rec": 8 + 3 * nb, "buf": bytearray(),
                        "chunks": [], "count": 0, "last_t": -1, "last_p": None,
                        "first_t": None}

            def flush_buf(st: dict) -> None:
                nonlocal spool_pos
                if not st["buf"]:
                    return
                spool.write(st["buf"])
                st["chunks"].append((spool_pos, len(st["buf"])))
                spool_pos += len(st["buf"])
                st["buf"] = bytearray()

            pack = struct.Struct("<Q").pack
            cur_time = 0

            def emit(vid: str, val: str) -> None:
                width = width_by_id.get(vid)
                if width is None:
                    # value change for an undeclared id: treat as 1-bit
                    width = 1
                    width_by_id[vid] = 1
                st = state.get(vid)
                if st is None:
                    st = state[vid] = new_state(width)
                nb = st["nb"]
                p = _pack_value(val, width, nb)
                if st["count"]:
                    if st["last_p"] == p:
                        if st["last_t"] == cur_time:
                            return
                        return  # no-op change
                    # same-tick later value wins: appended after the earlier one;
                    # lookups take the last record at a tick (bisect_right).
                rec = pack(cur_time) + p
                st["buf"].extend(rec)
                st["count"] += 1
                st["last_t"] = cur_time
                st["last_p"] = p
                if st["first_t"] is None:
                    st["first_t"] = cur_time
                if len(st["buf"]) >= FLUSH:
                    flush_buf(st)

            import re as _re
            in_comment = False
            read_chars = 0
            _nlines = 0
            for raw_line in fh:
                read_chars += len(raw_line)
                _nlines += 1
                if (_nlines & 0x3FFF) == 0:
                    _set_build_progress(phase="scan", done=min(total_bytes, read_chars), total=total_bytes)
                line = raw_line.strip()
                if not line:
                    continue
                if in_comment:
                    if "$end" in line:
                        in_comment = False
                    continue
                c0 = line[0]
                # ---- fast path: exactly one change on the line ---------------
                if c0 in "01xXzZ" and " " not in line:
                    vid = line[1:]
                    if vid:
                        emit(vid, _normalize_vector(c0.lower(), width_by_id.get(vid, 1)))
                    continue
                if c0 in "bB" and " " in line:
                    parts = line.split(None, 1)
                    if len(parts) == 2 and " " not in parts[1]:
                        vid = parts[1]
                        emit(vid, _normalize_vector(parts[0][1:], width_by_id.get(vid, 1)))
                        continue
                if c0 in "rR" and " " in line:
                    parts = line.split(None, 1)
                    if len(parts) == 2 and " " not in parts[1]:
                        vid = parts[1]
                        emit(vid, parts[0][1:])
                        continue
                if c0 in "sS" and " " in line and line.count(" ") == 1:
                    parts = line.split(" ", 1)
                    if parts[1]:
                        emit(parts[1].strip(), parts[0][1:])
                        continue
                # ---- general token walk -------------------------------------
                toks = line.split()
                i = 0
                n = len(toks)
                while i < n:
                    t = toks[i]
                    if not t:
                        i += 1
                        continue
                    tc = t[0]
                    if tc == "#":
                        m = _re.match(r"#(\d+)", t)
                        if m:
                            tval = int(m.group(1))
                            if tval < cur_time:
                                raise StoreError(
                                    f"VCD 时间戳回退: #{tval} 出现在 #{cur_time} 之后；文件可能已损坏。")
                            cur_time = tval
                        i += 1
                    elif t == "$comment":
                        j = i + 1
                        while j < n and toks[j] != "$end":
                            j += 1
                        if j >= n:
                            in_comment = True
                        i = j + 1
                    elif t in _DUMP_KEYWORDS:
                        i += 1
                    elif tc in "01xXzZ" and len(t) > 1:
                        emit(t[1:], _normalize_vector(tc.lower(), width_by_id.get(t[1:], 1)))
                        i += 1
                    elif tc in "bB":
                        if i + 1 < n:
                            vid = toks[i + 1]
                            emit(vid, _normalize_vector(t[1:], width_by_id.get(vid, 1)))
                            i += 2
                        else:
                            i += 1
                    elif tc in "rR":
                        if i + 1 < n:
                            emit(toks[i + 1], t[1:])
                            i += 2
                        else:
                            i += 1
                    elif tc in "sS":
                        j = i + 1
                        while j < n and toks[j] not in _DUMP_KEYWORDS and toks[j] != "$comment":
                            j += 1
                        if j - 1 > i:
                            emit(toks[j - 1], " ".join([t[1:]] + toks[i + 1:j - 1]).strip())
                        i = j
                    elif tc == "$" and t not in _DUMP_KEYWORDS:
                        j = i + 1
                        while j < n and toks[j] != "$end":
                            j += 1
                        i = j + 1
                    else:
                        i += 1

            end_time = cur_time
            for st in state.values():
                flush_buf(st)
            spool.close()
            _set_build_progress(phase="assemble", done=0, total=max(1, len(state)))

            # ---- assemble the final file: MAGIC + header + signal blocks ----
            # ids in header declaration order first, then any extras seen only
            # in value changes (sorted for determinism).
            ids: List[str] = []
            seen = set()
            for v in vars_raw:
                vid = v["vcd_id"]
                if vid not in seen:
                    seen.add(vid)
                    ids.append(vid)
            for vid in sorted(state):
                if vid not in seen:
                    seen.add(vid)
                    ids.append(vid)

            total_changes = 0
            sigs = []
            data_rel = 0
            with open(dest + ".tmp", "wb") as out:
                out.write(b"\x00" * (len(MAGIC) + 4))  # placeholder for magic + header len
                # Blocks follow the header — compute the header size in a first
                # pass by laying out blocks after a fixed placeholder header.
                blocks = []
                # Build per-id metadata; records are emitted after the header.
                meta = []
                for vid in ids:
                    st = state.get(vid)
                    if st is None:
                        st = state[vid] = new_state(width_by_id.get(vid, 1))
                    meta.append((vid, st))
                # first write data blocks into a temporary region after a
                # generous header placeholder: easier to compute header first
                # by using record counts only (offsets = header_end + prefix).
                header_guess = None
                data_start = 0
                for _attempt in range(4):
                    sigs = []
                    pos = data_start
                    for vid, st in meta:
                        sigs.append({
                            "id": vid, "width": st["width"], "nb": st["nb"], "rec": st["rec"],
                            "count": st["count"], "offset": pos,
                            "first_t": st["first_t"],
                        })
                        pos += st["count"] * st["rec"]
                    header = {
                        "version": 2,
                        "vcd_path": os.path.abspath(vcd_path),
                        "vcd_size": os.path.getsize(vcd_path),
                        "vcd_mtime": int(os.path.getmtime(vcd_path)),
                        "timescale": timescale.to_dict(),
                        "end_time": end_time,
                        "date": date,
                        "version_text": version,
                        "build_seconds": None,
                        "total_changes": sum(s["count"] for s in sigs),
                        "vars": vars_raw,
                        "signals": sigs,
                    }
                    hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    new_start = len(MAGIC) + 4 + len(hb)
                    new_start = (new_start + 7) & ~7
                    if new_start == data_start:
                        break
                    data_start = new_start
                # (loop converges because len(hb) only depends on offsets, which
                #  depend on the header length; 4 rounds is plenty)
                header["build_seconds"] = round(time.time() - t0, 2)
                hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                # re-encode once more if the build_seconds text changed the size
                if len(MAGIC) + 4 + len(hb) > data_start:
                    header["build_seconds"] = None
                    hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                pad = data_start - (len(MAGIC) + 4 + len(hb))
                out.seek(0)
                out.write(MAGIC)
                out.write(struct.pack("<I", len(hb)))
                out.write(hb)
                out.write(b"\x00" * pad)
                assert out.tell() == data_start, (out.tell(), data_start)

                # stream the spooled chunks + in-memory buffers per signal
                spool_r = open(spool_path, "rb")
                for _mi, (vid, st) in enumerate(meta):
                    if (_mi & 0x3F) == 0:
                        _set_build_progress(phase="assemble", done=_mi, total=max(1, len(meta)))
                    for (off, ln) in st["chunks"]:
                        spool_r.seek(off)
                        remain = ln
                        while remain > 0:
                            chunk = spool_r.read(min(4 * 1024 * 1024, remain))
                            if not chunk:
                                break
                            out.write(chunk)
                            remain -= len(chunk)
                    if st["buf"]:
                        out.write(bytes(st["buf"]))
                spool_r.close()
            os.replace(dest + ".tmp", dest)
            _set_build_progress(phase="done", done=total_bytes, total=total_bytes)
    finally:
        # clean temp build dir
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass
        clear_build_progress()
    return header


# --------------------------------------------------------------------------- #
# sidecar reader
# --------------------------------------------------------------------------- #

class WaveStore:
    """Read-only memory-mapped view of a ``.wbw`` sidecar."""

    def __init__(self, path: str):
        self.path = path
        self._fh = open(path, "rb")
        self._size = os.path.getsize(path)
        magic = self._fh.read(len(MAGIC))
        if magic != MAGIC:
            self._fh.close()
            raise StoreError(f"不是 WaveBridge 波形索引文件: {path}")
        hlen = struct.unpack("<I", self._fh.read(4))[0]
        self.header = json.loads(self._fh.read(hlen).decode("utf-8"))
        self._data_start = (len(MAGIC) + 4 + hlen + 7) & ~7
        self._mm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
        self._mv = memoryview(self._mm)
        self._by_id: Dict[str, dict] = {s["id"]: s for s in self.header["signals"]}
        self._lock = threading.RLock()
        # decoded-window LRU (key -> (events, decimated, est_bytes))
        self._cache: "OrderedDict[tuple, tuple]" = OrderedDict()
        self._cache_bytes = 0
        self._cache_budget = int(float(os.environ.get(CACHE_MB_ENV, DEFAULT_CACHE_MB)) * 1024 * 1024)
        self.hits = 0
        self.misses = 0
        self.decoded_events = 0
        self.slices = 0
        self.last_window: Optional[dict] = None

    # ---- metadata ---------------------------------------------------------
    @property
    def total_changes(self) -> int:
        return int(self.header.get("total_changes") or 0)

    @property
    def end_time(self) -> int:
        return int(self.header.get("end_time") or 0)

    @property
    def build_seconds(self) -> Optional[float]:
        return self.header.get("build_seconds")

    def timescale(self) -> Timescale:
        ts = self.header.get("timescale") or {}
        return Timescale(int(ts.get("value") or 1), str(ts.get("unit") or "ns"))

    def info(self) -> dict:
        return {
            "path": self.path,
            "bytes": self._size,
            "vcd_bytes": self.header.get("vcd_size"),
            "total_changes": self.total_changes,
            "build_seconds": self.build_seconds,
            "signals": len(self._by_id),
        }

    def cache_info(self) -> dict:
        return {
            "entries": len(self._cache), "bytes": self._cache_bytes, "budget_bytes": self._cache_budget,
            "hits": self.hits, "misses": self.misses, "slices": self.slices,
            "decoded_events": self.decoded_events, "last_window": self.last_window,
        }

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._cache_bytes = 0

    def close(self) -> None:
        try:
            self._mv.release()
        except Exception:
            pass
        try:
            self._mm.close()
        except Exception:
            pass
        try:
            self._fh.close()
        except Exception:
            pass

    # ---- record access ----------------------------------------------------
    def _tick(self, st: dict, i: int) -> int:
        return struct.unpack_from("<Q", self._mm, st["offset"] + i * st["rec"])[0]

    def count(self, sid: str) -> int:
        st = self._by_id.get(sid)
        return st["count"] if st else 0

    def _upper(self, st: dict, t: int) -> int:
        """First index whose tick > t (or count)."""
        lo, hi, off, rec = 0, st["count"], st["offset"], st["rec"]
        mm = self._mm
        while lo < hi:
            mid = (lo + hi) // 2
            if struct.unpack_from("<Q", mm, off + mid * rec)[0] <= t:
                lo = mid + 1
            else:
                hi = mid
        return lo

    def _value(self, st: dict, i: int) -> str:
        pos = st["offset"] + i * st["rec"] + 8
        return _unpack_value(self._mv, pos, st["width"], st["nb"])

    def value_at(self, sid: str, t: int) -> str:
        st = self._by_id.get(sid)
        if st is None:
            return "x"
        if t < 0:
            return "x" * st["width"]
        i = self._upper(st, t) - 1
        if i < 0:
            i = 0
        if st["count"] == 0:
            return "x" * st["width"]
        return self._value(st, i)

    def last_change(self, sid: str, t: int) -> Optional[dict]:
        """v0.30.0: the last real value change of ``sid`` at or before ``t``.

        O(log N) binary search + a short backward scan over equal-value records
        — it never materialises the [0, t] event list (a 0.3M-event window used
        to cost 100–300 ms before the signal tracer could even start).  Returns
        ``{t, prev, prev_t, next, at, dt}`` or ``None`` when there is no earlier
        differing value (unknown / never changed / only one value so far).
        """
        st = self._by_id.get(sid)
        if st is None or st["count"] == 0 or t < 0:
            return None
        t = int(t)
        i = self._upper(st, t) - 1
        if i < 1:
            return None
        cur_v = self._value(st, i)
        j = i - 1
        while j >= 0 and self._value(st, j) == cur_v:
            j -= 1
        if j < 0:
            return None
        cur_t = self._tick(st, i)
        return {"t": cur_t, "prev": self._value(st, j), "prev_t": self._tick(st, j),
                "next": cur_v, "at": cur_t == t, "dt": t - cur_t}

    def slice(self, sid: str, start: int, end: int, max_points: int = 0) -> Tuple[List[list], int, bool]:
        """Changes in ``[start, end]`` with the carried-in value first.

        Returns ``(events, raw_count, decimated)`` where ``events`` is a list
        of ``[tick, bitstring]``.  When ``max_points > 0`` and the window holds
        more records, a bucket-wise overview (first + last value per bucket) of
        at most ``2 * max_points`` events is returned and ``decimated`` is True.
        """
        st = self._by_id.get(sid)
        if st is None:
            return [[max(0, start), "x"]], 0, False
        if start < 0:
            start = 0
        n = st["count"]
        if n == 0:
            return [[start, "x" * st["width"]]], 0, False
        key = (sid, int(start), int(end), int(max_points or 0))
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                self.hits += 1
                self.last_window = {"id": sid, "start": start, "end": end, "events": len(hit[0]), "raw": hit[3], "decimated": hit[1], "cached": True}
                return hit[0], hit[3], hit[1]
            self.misses += 1
            self.slices += 1
            i1 = self._upper(st, end)  # exclusive
            if i1 <= 0:
                ev = [[start, "x" * st["width"]]]
                dec = False
                raw = 0
            else:
                i0 = self._upper(st, start) - 1
                if i0 < 0:
                    i0 = 0
                raw = i1 - i0
                widths = st["width"]
                if max_points and raw > max_points:
                    bucket = (raw + max_points - 1) // max_points
                    ev = []
                    a = i0
                    while a < i1:
                        b = min(a + bucket, i1)
                        v_first = self._value(st, a)
                        ev.append([self._tick(st, a), v_first])
                        if b - 1 > a:
                            v_last = self._value(st, b - 1)
                            if v_last != v_first:
                                ev.append([self._tick(st, b - 1), v_last])
                        a = b
                    dec = True
                else:
                    ev = [[self._tick(st, i), self._value(st, i)] for i in range(i0, i1)]
                    dec = False
            self.decoded_events += len(ev)
            est = len(ev) * (96 + st["nb"] * 3) + 200
            if est <= self._cache_budget:
                self._cache[key] = (ev, dec, est, raw)
                self._cache_bytes += est
                while self._cache_bytes > self._cache_budget and len(self._cache) > 1:
                    _k, old = self._cache.popitem(last=False)
                    self._cache_bytes -= old[2]
            self.last_window = {"id": sid, "start": start, "end": end, "events": len(ev), "raw": raw, "decimated": dec, "cached": False}
            return ev, raw, dec

    def iter_series(self, sid: str):
        """Yield ``(tick, value)`` for every record of a signal (streaming)."""
        st = self._by_id.get(sid)
        if st is None:
            return
        n = st["count"]
        off = st["offset"]
        rec = st["rec"]
        width = st["width"]
        nb = st["nb"]
        mm = self._mm
        mv = self._mv
        for i in range(n):
            p = off + i * rec
            yield struct.unpack_from("<Q", mm, p)[0], _unpack_value(mv, p + 8, width, nb)

    def count_in(self, sid: str, start: int, end: int) -> int:
        """Number of stored records in ``[start, end]`` (cheap binary search)."""
        st = self._by_id.get(sid)
        if st is None or st["count"] == 0:
            return 0
        i0 = self._upper(st, start - 1)
        i1 = self._upper(st, end)
        return max(0, i1 - i0)

    def series_counts(self, start: int, end: int) -> Dict[str, int]:
        return {sid: self.count_in(sid, start, end) for sid in self._by_id}


# --------------------------------------------------------------------------- #
# open-or-build (thread-safe, cross-process safe enough via atomic rename)
# --------------------------------------------------------------------------- #

_lock = threading.Lock()
_instances: Dict[str, WaveStore] = {}


def _valid(path: str) -> bool:
    try:
        if os.path.getsize(path) < len(MAGIC) + 4:
            return False
        with open(path, "rb") as fh:
            if fh.read(len(MAGIC)) != MAGIC:
                return False
            hlen = struct.unpack("<I", fh.read(4))[0]
            h = json.loads(fh.read(hlen).decode("utf-8"))
        return int(h.get("version") or 0) == 2
    except Exception:
        return False


def open_or_build(vcd_path: str, cache_dir: Optional[str] = None, *, allow_lazy: bool = True):
    """Return a store for ``vcd_path``.

    * a valid ``.wbw`` sidecar exists → the mmap'd :class:`WaveStore`;
    * v0.28.0: the VCD is very large (``WAVEBRIDGE_LAZY_VCD_MIN``, default 512 MB)
      and has no sidecar yet → a :class:`wavebridge.lazystore.LazyVcdStore`:
      header-only open (instant), samples extracted per signal on demand.  The
      13.6 GB CoreMark VCD used to block ~65 minutes in ``_build_store`` before
      the first answer; now open is a header parse.
    * otherwise → build the ``.wbw`` sidecar once (the classic path).
    """
    ap = os.path.abspath(vcd_path)
    dest = store_path_for(ap)
    if cache_dir:
        dest = os.path.join(cache_dir, os.path.basename(dest))
    st_file = os.stat(ap)
    with _lock:
        inst = _instances.get(dest)
        if inst is not None:
            return inst
        if _valid(dest):
            try:
                store = WaveStore(dest)
                h = store.header
                if (int(h.get("vcd_size") or -1) == st_file.st_size
                        and int(h.get("vcd_mtime") or -1) == int(st_file.st_mtime)):
                    _instances[dest] = store
                    return store
                store.close()
            except Exception:
                pass
        if allow_lazy:
            from .lazystore import lazy_enabled, open_lazy

            if lazy_enabled(st_file.st_size):
                inst = open_lazy(ap, sidecar_path=dest)
                _instances[dest] = inst
                return inst
        _build_store(ap, dest)
        store = WaveStore(dest)
        _instances[dest] = store
        return store


def reset_store_cache() -> None:
    """Drop the in-process store instances (used by tests / reload)."""
    with _lock:
        for s in _instances.values():
            try:
                s.close()
            except Exception:
                pass
        _instances.clear()
    try:
        from .lazystore import reset_lazy_cache

        reset_lazy_cache()
    except Exception:
        pass
