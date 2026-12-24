"""VCD (Value Change Dump, IEEE 1364) parser.

Pure standard library, streaming-friendly for large files.  The result is a
``ParsedVcd`` with hierarchical signal declarations and per-variable change
lists (binary strings, MSB first, lowercase ``0 1 x z``).

Supports:
  * multi-scope hierarchy, ``$var`` vectors with ``[msb:lsb]`` ranges
  * ``$dumpvars`` / ``$dumpall`` / ``$dumpon`` / ``$dumpoff`` blocks
  * scalar, vector, real and string value changes
  * ``$timescale`` values such as ``1ns``, ``10 ps``, ``100fs``
  * duplicate/aliased VCD ids

Not supported (by design): EVCD, compressed files (``.gz`` is rejected with a
clear message).  FST/GHW/FSDB are handled by adapter modules.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

TIME_UNIT_FS = {
    "s": 10**15,
    "ms": 10**12,
    "us": 10**9,
    "ns": 10**6,
    "ps": 10**3,
    "fs": 1,
}


class VcdError(ValueError):
    """Raised when a VCD file cannot be parsed."""


@dataclass
class Timescale:
    value: int = 1
    unit: str = "ns"

    @property
    def text(self) -> str:
        return f"{self.value}{self.unit}"

    @property
    def fs(self) -> int:
        return self.value * TIME_UNIT_FS.get(self.unit, 10**6)

    def to_dict(self) -> dict:
        return {"value": self.value, "unit": self.unit, "text": self.text, "fs": self.fs}

    def format_time(self, ticks: int) -> str:
        """Human readable ``<ticks> <unit>`` using the VCD's own unit."""
        return f"{ticks} {self.unit}"


@dataclass
class VarDecl:
    """One ``$var`` declaration from the VCD header."""

    vcd_id: str
    name: str
    base_name: str
    scope: str  # dot separated, "" for root
    width: int = 1
    msb: int = 0
    lsb: int = 0
    var_type: str = "wire"
    range_text: str = ""

    @property
    def path(self) -> str:
        return f"{self.scope}.{self.name}" if self.scope else self.name


@dataclass
class ParsedVcd:
    path: str
    timescale: Timescale
    vars: List[VarDecl]
    changes: Dict[str, List[Tuple[int, str]]]  # keyed by vcd short id
    end_time: int
    date: str = ""
    version: str = ""
    warnings: List[str] = field(default_factory=list)

    def signal_paths(self) -> List[str]:
        return [v.path for v in self.vars]


def _parse_timescale(text: str) -> Timescale:
    m = re.match(r"\s*(\d+)\s*([a-zA-Z]+)\s*$", text)
    if not m:
        return Timescale(1, "ns")
    value = int(m.group(1)) or 1
    unit = m.group(2).lower()
    if unit not in TIME_UNIT_FS:
        unit = "ns"
    return Timescale(value, unit)


def _normalize_vector(raw: str, width: int) -> str:
    """Normalize a VCD vector value to exactly ``width`` chars (MSB first).

    VCD omits leading zero bits; leading x/z is extended with the same char so
    ``bx`` for an 8-bit signal becomes ``xxxxxxxx`` (matches simulator intent).
    """
    s = raw.lower().replace("_", "")
    if not s:
        s = "x"
    s = "".join(ch if ch in "01xz" else "x" for ch in s)
    if len(s) < width:
        pad = s[0] if s[0] in "xz" else "0"
        s = pad * (width - len(s)) + s
    elif len(s) > width:
        s = s[-width:]
    return s


def parse_vcd(path: str, max_changes: Optional[int] = None) -> ParsedVcd:
    """Parse a VCD file into memory.

    ``max_changes`` is an optional safety limit on total value changes.
    """
    if not os.path.exists(path):
        raise VcdError(f"VCD 文件不存在: {path}")
    if os.path.splitext(path)[1].lower() in (".gz", ".bz2", ".xz"):
        raise VcdError("暂不支持压缩的 VCD，请先解压 (gzip -d)。")

    scope_stack: List[str] = []
    vars_raw: List[VarDecl] = []
    timescale = Timescale(1, "ns")
    date = ""
    version = ""
    end_time = 0
    changes: Dict[str, List[Tuple[int, str]]] = {}
    width_by_id: Dict[str, int] = {}
    real_ids: set = set()
    total_changes = 0

    def add_change(vid: str, t: int, val: str) -> None:
        nonlocal total_changes
        lst = changes.get(vid)
        if lst is None:
            lst = []
            changes[vid] = lst
        if lst and lst[-1][0] == t:
            # Several changes at the same timestamp: the last one wins.
            if len(lst) >= 2 and lst[-2][1] == val:
                lst.pop()
            else:
                lst[-1] = (t, val)
            return
        if lst and lst[-1][1] == val:
            return  # no-op change, keep the trace compact
        lst.append((t, val))
        total_changes += 1
        if max_changes is not None and total_changes > max_changes:
            raise VcdError(
                f"VCD 变化数超过上限 {max_changes}；请增大上限或改用 FST。"
            )

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        # ------------------------------------------------------------------
        # Header: token based, may span arbitrary lines.
        # ------------------------------------------------------------------
        buf = ""
        pending: List[str] = []
        header_done = False

        def read_token() -> Optional[str]:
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
                # Consume an optional trailing $end on the same line.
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
                        # args = ["module", name] normally; a generate index may be
                        # a separate token: `$scope module g [0] $end` → "g[0]".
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
                        range_text = ""
                        if range_tok:
                            range_text = range_tok
                            rm = re.search(
                                r"\[\s*(-?\d+)\s*(?::\s*(-?\d+)\s*)?\]", range_tok
                            )
                            if rm:
                                if rm.group(2) is not None:
                                    msb, lsb = int(rm.group(1)), int(rm.group(2))
                                else:
                                    msb = lsb = int(rm.group(1))
                        scope = ".".join(scope_stack)
                        vars_raw.append(
                            VarDecl(
                                vcd_id=vid,
                                name=ref,
                                base_name=ref,
                                scope=scope,
                                width=max(1, width),
                                msb=msb,
                                lsb=lsb,
                                var_type=vtype,
                                range_text=range_text,
                            )
                        )
                pending = []
                continue
            if not pending and tok.startswith("$"):
                # Only a token in keyword position starts a header directive.
                # Inside a directive, "$" is a legal VCD identifier character
                # (e.g. `$var wire 4 $ nib [3:0] $end`), so it must be kept.
                pending = [tok]
            elif pending:
                pending.append(tok)

        if not header_done:
            raise VcdError("VCD 缺少 $enddefinitions；文件可能损坏或不是 VCD。")

        # Widths (and real/string flags) must be known before parsing values.
        for v in vars_raw:
            width_by_id.setdefault(v.vcd_id, v.width)
            if v.var_type in ("real", "realtime"):
                real_ids.add(v.vcd_id)

        # ------------------------------------------------------------------
        # Body: token-stream parser.
        #
        # IEEE 1364 allows several value changes on one line and the
        # `$dumpoff bx ! $end` form, so every line is tokenised and walked as
        # a small state machine (a line-at-a-time fast path is kept for the
        # overwhelmingly common single-change lines).
        # ------------------------------------------------------------------
        in_comment = False
        cur_time = 0
        DUMP_KEYWORDS = {"$dumpvars", "$dumpall", "$dumpon", "$dumpoff", "$end", "$enddefinitions"}

        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if in_comment:
                if "$end" in line:
                    in_comment = False
                continue

            # ---- fast path: exactly one change on the line -----------------
            c0 = line[0]
            if c0 in "01xXzZ" and " " not in line:
                vid = line[1:]
                if vid:
                    add_change(vid, cur_time, _normalize_vector(c0.lower(), width_by_id.get(vid, 1)))
                continue
            if c0 in "bB" and " " in line:
                parts = line.split(None, 1)
                if len(parts) == 2 and " " not in parts[1]:
                    vid = parts[1]
                    add_change(vid, cur_time, _normalize_vector(parts[0][1:], width_by_id.get(vid, 1)))
                    continue
            if c0 in "rR" and " " in line:
                parts = line.split(None, 1)
                if len(parts) == 2 and " " not in parts[1]:
                    add_change(parts[1], cur_time, parts[0][1:])
                    continue

            # ---- fast path: single string value on one line ----------------
            if c0 in "sS" and " " in line and line.count(" ") == 1:
                parts = line.split(" ", 1)
                if parts[1]:
                    add_change(parts[1].strip(), cur_time, parts[0][1:])
                    continue

            # ---- general token walk ---------------------------------------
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
                    m = re.match(r"#(\d+)", t)
                    if m:
                        tval = int(m.group(1))
                        if tval < cur_time:
                            raise VcdError(
                                f"VCD 时间戳回退: #{tval} 出现在 #{cur_time} 之后；文件可能已损坏。"
                            )
                        cur_time = tval
                        if cur_time > end_time:
                            end_time = cur_time
                    i += 1
                elif t == "$comment":
                    # comment may span lines: find $end in the remaining tokens
                    j = i + 1
                    while j < n and toks[j] != "$end":
                        j += 1
                    if j >= n:
                        in_comment = True
                    i = j + 1
                elif t in DUMP_KEYWORDS:
                    i += 1
                elif tc in "01xXzZ" and len(t) > 1:
                    vid = t[1:]
                    add_change(vid, cur_time, _normalize_vector(tc.lower(), width_by_id.get(vid, 1)))
                    i += 1
                elif tc in "bB":
                    if i + 1 < n:
                        vid = toks[i + 1]
                        add_change(vid, cur_time, _normalize_vector(t[1:], width_by_id.get(vid, 1)))
                        i += 2
                    else:
                        i += 1
                elif tc in "rR":
                    if i + 1 < n:
                        add_change(toks[i + 1], cur_time, t[1:])
                        i += 2
                    else:
                        i += 1
                elif tc in "sS":
                    # string values may contain spaces: the id is the last token
                    # before the next keyword ("$end") or end of line.
                    j = i + 1
                    while j < n and toks[j] not in DUMP_KEYWORDS and toks[j] != "$comment":
                        j += 1
                    if j - 1 > i:
                        vid = toks[j - 1]
                        raw = " ".join([t[1:]] + toks[i + 1:j - 1]).strip()
                        add_change(vid, cur_time, raw)
                    i = j
                elif tc == "$" and t not in DUMP_KEYWORDS:
                    # unknown directive: skip to its $end on this line
                    j = i + 1
                    while j < n and toks[j] != "$end":
                        j += 1
                    i = j + 1
                else:
                    i += 1

    return ParsedVcd(
        path=os.path.abspath(path),
        timescale=timescale,
        vars=vars_raw,
        changes=changes,
        end_time=end_time,
        date=date,
        version=version,
    )
