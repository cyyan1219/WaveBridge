"""Waveform data model and query operations.

Wraps ``ParsedVcd`` (or any adapter producing the same structures) and offers
the operations the HTTP API, CLI and MCP tools need:
  * signal table with unique ids + optional source locations
  * windowed change lists (with carried-in value at window start)
  * point values, sampling, per-signal statistics, transitions
  * search helpers for AI agents (find edges, value at time, ...)
"""

from __future__ import annotations

import bisect
import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .vcd import ParsedVcd, Timescale, VcdError, VarDecl, _normalize_vector, parse_vcd

# Words that show up as net/var names but are never real, searchable signals.
_NOISE_NAMES = {"", "0", "1"}

# v0.12: VCDs at least this large use the disk-backed store (see wavestore.py).
_DISK_THRESHOLD = 24 * 1024 * 1024


def _disk_threshold() -> int:
    try:
        return int(os.environ.get("WAVEBRIDGE_WAVE_STORE_MIN", _DISK_THRESHOLD))
    except ValueError:
        return _DISK_THRESHOLD


@dataclass
class SignalInfo:
    id: str
    path: str
    name: str
    scope: str
    width: int
    msb: int = 0
    lsb: int = 0
    var_type: str = "wire"
    src: Optional[dict] = None

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "scope": self.scope,
            "width": self.width,
            "msb": self.msb,
            "lsb": self.lsb,
            "type": self.var_type,
        }
        if self.src:
            d["src"] = self.src
        return d


@dataclass
class WaveData:
    """In-memory waveform: signal table + change lists + timescale."""

    source_path: str = ""
    format: str = "vcd"
    timescale: Timescale = field(default_factory=Timescale)
    signals: List[SignalInfo] = field(default_factory=list)
    changes: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)
    end_time: int = 0
    start_time: int = 0
    warnings: List[str] = field(default_factory=list)
    # v0.12: disk-backed store (large VCDs).  When set, ``changes`` stays empty
    # and every data accessor goes through the mmap'd sidecar; ``_store_ids``
    # maps the public signal id to the raw VCD id used by the store's records.
    store: object = field(default=None, repr=False)
    storage: str = "memory"
    changes_total: int = 0
    _by_path: Dict[str, SignalInfo] = field(default_factory=dict, repr=False)
    _by_id: Dict[str, SignalInfo] = field(default_factory=dict, repr=False)
    _store_ids: Dict[str, str] = field(default_factory=dict, repr=False)

    # ------------------------------------------------------------------ build
    @classmethod
    def from_vcd(
        cls,
        path: str,
        max_changes: Optional[int] = None,
        src_map: Optional[Dict[str, dict]] = None,
    ) -> "WaveData":
        prefer = (os.environ.get("WAVEBRIDGE_WAVE_STORE") or "auto").strip().lower()
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        want_disk = prefer in ("1", "always", "disk", "on", "true", "yes") or (
            prefer in ("auto", "", "default") and size >= _disk_threshold()
        )
        # v0.28.0: a very large VCD opens lazily (header only) even though it is
        # below the classic 24 MB store threshold — hmm, that only happens when
        # WAVEBRIDGE_LAZY_VCD_MIN was lowered (tests) or the file is ≥512 MB.
        if not want_disk and size > 0:
            try:
                from .lazystore import lazy_enabled

                if lazy_enabled(size):
                    want_disk = True
            except Exception:
                pass
        if want_disk and size > 0:
            try:
                from .wavestore import open_or_build

                store = open_or_build(path)
                return cls.from_store(store, src_map=src_map)
            except Exception:
                if prefer not in ("auto", "", "default"):
                    raise
                # v0.28.0: never fall back to the in-memory parser for a huge file —
                # loading 13 GB into Python lists would exhaust memory instead of
                # reporting the real error.
                if size >= 64 * 1024 * 1024:
                    raise
                # fall back to the in-memory parser (e.g. real/string values)
        parsed: ParsedVcd = parse_vcd(path, max_changes=max_changes)
        wd = cls.from_parsed(parsed, src_map=src_map)
        return wd

    @classmethod
    def from_store(cls, store, src_map: Optional[Dict[str, dict]] = None) -> "WaveData":
        """Build the signal table from a disk store; no change lists are loaded."""
        ts = store.timescale()
        wd = cls(
            source_path=str(getattr(store, "header", {}).get("vcd_path") or ""),
            format="vcd", timescale=ts, changes={}, end_time=store.end_time,
            warnings=[], store=store, storage="disk", changes_total=store.total_changes,
        )
        src_map = src_map or {}
        hdr = store.header
        used_ids: Dict[str, int] = {}
        canonical: Dict[str, SignalInfo] = {}
        for raw in hdr.get("vars", []):
            v = VarDecl(
                vcd_id=raw.get("vcd_id", ""), name=raw.get("name", ""),
                base_name=raw.get("base_name", raw.get("name", "")),
                scope=raw.get("scope", ""), width=int(raw.get("width", 1) or 1),
                msb=int(raw.get("msb", 0) or 0), lsb=int(raw.get("lsb", 0) or 0),
                var_type=raw.get("var_type", "wire"),
            )
            name = v.name
            if name in _NOISE_NAMES and len(hdr.get("vars", [])) > 1:
                continue
            base = v.vcd_id
            if base in used_ids and canonical.get(base) is not None:
                if canonical[base].path == v.path:
                    continue
                sid = f"{v.path}::{base}"
            else:
                sid = base
            while sid in wd._by_id:
                sid = sid + "~"
            used_ids[base] = used_ids.get(base, 0) + 1
            info = SignalInfo(
                id=sid, path=v.path, name=v.name, scope=v.scope, width=v.width,
                msb=v.msb, lsb=v.lsb, var_type=v.var_type,
                src=src_map.get(v.path) or src_map.get(v.name),
            )
            wd.signals.append(info)
            wd._by_id[sid] = info
            wd._by_path.setdefault(v.path, info)
            wd._store_ids[sid] = base
            canonical.setdefault(base, info)
        if wd.signals:
            wd._by_path = {s.path: s for s in wd.signals}
        return wd

    # ------------------------------------------------------- v0.12 store mode
    def _store_ref(self, sid: str):
        """Raw store key for a public signal id (None in memory mode)."""
        if self.store is None:
            return None
        return self._store_ids.get(sid, sid)

    def ensure_store_refs(self, sids) -> None:
        """v0.36.0: extract ALL missing lazy-store signals for ``sids`` in ONE VCD pass.

        Used by the batch HTTP endpoints (wave/value, wave/stats, wave/edges,
        wave/sample).  Before, those handlers looped over ids and each uncached
        lazy signal triggered its own full-file scan; now one ``ensure_many``
        call extracts the whole visible set together (GPT-6.3-Astra review:
        "visible signals merged request").  No-op for in-memory / disk stores.
        """
        if self.store is None or not getattr(self.store, "lazy", False):
            return
        try:
            refs = [self._store_ref(sid) for sid in sids]
            self.store.ensure_many(refs)
        except Exception:
            pass

    @classmethod
    def from_parsed(
        cls, parsed: ParsedVcd, src_map: Optional[Dict[str, dict]] = None
    ) -> "WaveData":
        wd = cls(
            source_path=parsed.path,
            format="vcd",
            timescale=parsed.timescale,
            changes=parsed.changes,
            end_time=parsed.end_time,
            warnings=list(parsed.warnings),
        )
        src_map = src_map or {}
        used_ids: Dict[str, int] = {}
        # VCD ids are shared by aliased vars (e.g. `wire a; assign b = a;`).
        # Prefer the first non-noise declaration as the "canonical" signal for
        # that id, but keep every path as a searchable alias.
        canonical: Dict[str, SignalInfo] = {}
        for idx, v in enumerate(parsed.vars):
            name = v.name
            if name in _NOISE_NAMES and len(parsed.vars) > 1:
                continue
            base = v.vcd_id
            # If this id is already used by a *different* path, make the id
            # unique for this declaration so lookups are unambiguous.  All
            # aliases still resolve through path search.
            if base in used_ids and canonical.get(base) is not None:
                if canonical[base].path == v.path:
                    continue
                sid = f"{v.path}::{base}"
            else:
                sid = base
            # Ensure global uniqueness even for odd duplicate paths.
            while sid in wd._by_id:
                sid = sid + "~"
            used_ids[base] = used_ids.get(base, 0) + 1
            info = SignalInfo(
                id=sid,
                path=v.path,
                name=v.name,
                scope=v.scope,
                width=v.width,
                msb=v.msb,
                lsb=v.lsb,
                var_type=v.var_type,
                src=src_map.get(v.path) or src_map.get(v.name),
            )
            wd.signals.append(info)
            wd._by_id[sid] = info
            wd._by_path.setdefault(v.path, info)
            canonical.setdefault(base, info)
        # Guarantee every signal has an initial value record: some VCDs only
        # write a value when it first changes.
        for s in wd.signals:
            lst = wd.changes.get(s.id)
            if lst is None:
                base = s.id.split("::")[-1]
                lst = wd.changes.get(base)
                if lst is None:
                    lst = []
                # Aliased declaration (same VCD id, different path): share the
                # change list so value lookups by the unique id work.
                wd.changes[s.id] = lst
            if not lst:
                lst.insert(0, (0, _normalize_vector("x", s.width)))
            elif lst[0][0] > 0:
                lst.insert(0, (0, _normalize_vector("x", s.width)))
        if wd.signals:
            wd._by_path = {s.path: s for s in wd.signals}
        # aliased VCD ids share one list — count each stored list once
        wd.changes_total = sum(len(v) for v in {id(v): v for v in wd.changes.values()}.values())
        wd.storage = "memory"
        return wd

    # ---------------------------------------------------------------- lookups
    def __len__(self) -> int:
        return len(self.signals)

    def get(self, sid: str) -> Optional[SignalInfo]:
        s = self._by_id.get(sid)
        if s is not None:
            return s
        return self._by_path.get(sid)

    def resolve(self, id_or_path: str) -> Optional[str]:
        """Resolve a signal id or path (or unique suffix) to a canonical id."""
        s = self.get(id_or_path)
        if s is not None:
            return s.id
        # suffix match on path (e.g. "dut.q" or "q" if unique)
        cands = [x for x in self.signals if x.path == id_or_path]
        if not cands:
            cands = [
                x
                for x in self.signals
                if x.path.endswith("." + id_or_path) or x.name == id_or_path
            ]
        if len(cands) == 1:
            return cands[0].id
        return None

    def resolve_many(self, ids: Iterable[str]) -> List[str]:
        out: List[str] = []
        seen = set()
        for raw in ids:
            sid = self.resolve(str(raw).strip())
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
        return out

    def search(self, q: str = "", scope: str = "", limit: int = 2000) -> List[SignalInfo]:
        ql = (q or "").strip().lower()
        scope_l = (scope or "").strip().lower()
        res: List[SignalInfo] = []
        for s in self.signals:
            if scope_l and not (s.scope.lower() == scope_l or s.scope.lower().startswith(scope_l + ".")):
                continue
            if ql and ql not in s.path.lower() and ql not in s.name.lower():
                continue
            res.append(s)
        res.sort(key=lambda s: _natural_key(s.path))
        return res[:limit]

    def scopes(self) -> List[str]:
        seen = set()
        out = []
        for s in self.signals:
            parts = s.scope.split(".") if s.scope else []
            for i in range(1, len(parts) + 1):
                p = ".".join(parts[:i])
                if p not in seen:
                    seen.add(p)
                    out.append(p)
        return out

    # ------------------------------------------------------------ value access
    def value_at(self, sid: str, t: int) -> str:
        s = self.get(sid)
        if s is None:
            raise KeyError(f"unknown signal: {sid}")
        if t < 0:
            # Simulation time starts at 0; before that the value is unknown.
            return "x" * s.width
        if self.store is not None:
            return self.store.value_at(self._store_ref(s.id), t)
        ts, vs = self._series(s.id)
        times = self._times(s.id)
        i = bisect.bisect_right(times, t) - 1
        if i < 0:
            return vs[0] if vs else "x" * s.width
        return vs[i]

    def _series(self, sid: str):
        lst = self.changes.get(sid, [])
        if not lst:
            s = self.get(sid)
            return [0], ["x" * (s.width if s else 1)]
        return [p[0] for p in lst], [p[1] for p in lst]

    def _times(self, sid: str):
        return [p[0] for p in self.changes.get(sid, [])]

    def last_change(self, sid: str, t: int) -> Optional[dict]:
        """v0.30.0: last real value change of a signal at or before ``t``.

        Returned as ``{t, prev, prev_t, next, at, dt}`` or ``None`` when there
        is no earlier differing value.  Disk/lazy stores answer in O(log N)
        (no event list materialisation); memory mode bisects the change list.
        """
        s = self.get(sid)
        if s is None or t < 0:
            return None
        if self.store is not None:
            try:
                return self.store.last_change(self._store_ref(s.id), int(t))
            except Exception:
                return None
        lst = self.changes.get(s.id) or []
        if len(lst) < 2:
            return None
        times = self._times(s.id)
        i = bisect.bisect_right(times, int(t)) - 1
        if i < 1:
            return None
        cur_v = lst[i][1]
        j = i - 1
        while j >= 0 and lst[j][1] == cur_v:
            j -= 1
        if j < 0:
            return None
        cur_t = int(lst[i][0])
        return {"t": cur_t, "prev": lst[j][1], "prev_t": int(lst[j][0]),
                "next": cur_v, "at": cur_t == int(t), "dt": int(t) - cur_t}

    def changes_in(
        self, sid: str, start: int, end: int, max_total: Optional[int] = None
    ) -> List[List]:
        """Changes relevant to ``[start, end]``.

        The first entry is always the value carried into ``start`` (or the
        value at the first event <= start); events strictly after ``end`` are
        dropped.
        """
        s = self.get(sid)
        if s is None:
            return []
        if self.store is not None:
            ev, _raw, _dec = self.store.slice(self._store_ref(s.id), start, end)
            if max_total is not None and len(ev) > max_total:
                ev = ev[:max_total]
            return ev
        if start < 0:
            start = 0
        lst = self.changes.get(sid)
        if not lst:
            return [[start, "x" * s.width]]
        times = [p[0] for p in lst]
        i = bisect.bisect_right(times, start) - 1
        if i < 0:
            i = 0  # first record (normally t=0) is the initial value
        j = bisect.bisect_right(times, end)
        # Always include the carried-in entry; then events in (start, end].
        first = lst[i]
        out: List[List] = [[first[0], first[1]]]
        k = i + 1
        while k < j:
            out.append([lst[k][0], lst[k][1]])
            k += 1
        if max_total is not None and len(out) > max_total:
            return out[:max_total]
        return out

    def values_in_window(self, sid: str, start: int, end: int) -> List[Tuple[int, str]]:
        s = self.get(sid)
        if s is None:
            return []
        if self.store is not None:
            ev, _raw, _dec = self.store.slice(self._store_ref(s.id), start, end)
            return ev
        lst = self.changes.get(sid, [])
        if not lst:
            return [(start, "x" * s.width)]
        times = [p[0] for p in lst]
        i = max(0, bisect.bisect_right(times, start) - 1)
        j = bisect.bisect_right(times, end)
        return lst[i:j]

    def sample(self, ids: Sequence[str], times: Sequence[int]) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = {}
        for sid in ids:
            s = self.get(sid)
            if s is None:
                continue
            if self.store is not None:
                out[s.id] = [("x" * s.width) if t < 0 else self.store.value_at(self._store_ref(s.id), t) for t in times]
                continue
            ts, vs = self._series(s.id)
            out[s.id] = [
                ("x" * s.width) if t < 0 else vs[max(0, bisect.bisect_right(ts, t) - 1)]
                for t in times
            ]
        return out

    def stats(self, sid: str, start: int, end: int) -> dict:
        s = self.get(sid)
        if s is None:
            return {}
        ev = self.values_in_window(sid, start, end)
        if not ev:
            return {
                "id": sid, "width": s.width, "transitions": 0,
                "min": None, "max": None, "has_x": False, "first": None, "last": None,
                "touched": False,
            }
        transitions = 0
        prev = None
        has_x = False
        for t, v in ev:
            if prev is not None and v != prev and t > start:
                transitions += 1
            if prev is None and t == start:
                pass
            prev = v
            if any(ch not in "01" for ch in v):
                has_x = True
        # also detect X in carry-in value
        first_val = ev[0][1]
        last_val = ev[-1][1]
        if any(ch not in "01" for ch in first_val) or any(ch not in "01" for ch in last_val):
            has_x = True
        numeric = not has_x and all(all(ch in "01" for ch in v) for _, v in ev)
        mn = mx = None
        if numeric:
            vals = [int(v, 2) for _, v in ev]
            # account for events that happen after end: ignore
            mn, mx = min(vals), max(vals)
        return {
            "id": sid,
            "width": s.width,
            "transitions": transitions,
            "min": mn,
            "max": mx,
            "has_x": has_x,
            "first": first_val,
            "last": last_val,
            "touched": bool(ev) and (ev[0][0] <= start and len(ev) > 1),
        }

    def edges(self, sid: str, start: int, end: int, kind: str = "any", max_events: int = 500) -> List[dict]:
        """Return value-transition events for a signal in a window.

        kind: ``any`` | ``rise`` (0->1) | ``fall`` (1->0) | ``change``.
        For multi-bit buses ``rise``/``fall`` are matched on the value changing
        to/from all-ones / all-zeros.  Each event: ``{"t", "from", "to"}``.
        """
        s = self.get(sid)
        if s is None:
            return []
        ev = self.values_in_window(sid, start, end)
        out: List[dict] = []
        for i in range(1, len(ev)):
            t, v = ev[i]
            if t <= start or t > end:
                continue
            pv = ev[i - 1][1]
            if v == pv:
                continue
            if kind == "rise" and not (pv == "0" * s.width and v == "1" * s.width):
                continue
            if kind == "fall" and not (pv == "1" * s.width and v == "0" * s.width):
                continue
            out.append({"t": t, "from": pv, "to": v})
            if len(out) >= max_events:
                break
        return out

    def changed_signals(self, start: int, end: int, limit: int = 300) -> List[dict]:
        """Signals that transitioned inside the window (compact activity list)."""
        if self.store is not None and getattr(self.store, "lazy", False):
            # v0.28.0: lazy store — samples are extracted per signal on demand, so
            # scanning all 20k+ signals here would extract the whole file.
            raise VcdError(
                "按需读取模式（大 VCD）不支持全信号活动统计：请先用 `wavebridge signals` 或 "
                "/api/signals 选择信号，再单独查询 value/stats/edges。"
            )
        res = []
        for s in self.signals:
            ev = self.values_in_window(s.id, start, end)
            n = sum(1 for k in range(1, len(ev)) if ev[k][0] > start and ev[k][1] != ev[k - 1][1])
            if n:
                res.append({"id": s.id, "path": s.path, "width": s.width, "transitions": n})
        res.sort(key=lambda d: (-d["transitions"], d["path"]))
        return res[:limit]

    def summary(self) -> dict:
        info = {
            "format": self.format,
            "file": self.source_path.replace("\\", "/").rsplit("/", 1)[-1] if self.source_path else "",
            "timescale": self.timescale.to_dict(),
            "start": self.start_time,
            "end": self.end_time,
            "duration": self.end_time - self.start_time,
            "signal_count": len(self.signals),
            # v0.12: where the samples live (memory | disk) and how many there are
            "storage": self.storage,
            "windowed": self.storage == "disk",
            "changes_total": self.changes_total,
        }
        if self.store is not None:
            info["store"] = self.store.info()
            if getattr(self.store, "lazy", False):
                # v0.28.0: header-only open — samples are extracted per signal on demand
                info["lazy"] = True
        return info

    def store_stats(self) -> dict:
        """Diagnostics for /api/wave/store (mode, sidecar size, cache counters)."""
        out = {"storage": self.storage, "changes_total": self.changes_total, "signals": len(self.signals)}
        if self.store is not None:
            out["store"] = self.store.info()
            out["cache"] = self.store.cache_info()
        return out


def _natural_key(s: str):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]
