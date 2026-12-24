"""Server-side numeric value search for large (disk-backed) waveforms (v0.12).

A faithful Python port of the viewer's ``parseSearchValue`` / ``searchSeries``
(``web/src/wave.js``) so that searching a windowed row gives exactly the same
matches as searching the full series in memory.  The caller streams the
records of one signal from the disk store; only the match list is returned.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from .vcd import _normalize_vector

_ASCII_RE = re.compile(r"^'([\x20-\x7e]*)'$")
_VERILOG_RE = re.compile(r"^(\d+)?'([sS]?)([bBoOdDhH])([0-9a-fA-FxXzZ_]+)$")
_HEX_RE = re.compile(r"^[+-]?0[xX][0-9a-fA-F_]+$")
_BIN_RE = re.compile(r"^[+-]?0[bB][01_]+$")
_OCT_RE = re.compile(r"^[+-]?0[oO][0-7_]+$")
_DEC_RE = re.compile(r"^[+-]?\d+$")


def _digits_to_bits(digits: str, base: str) -> str:
    if base == "b":
        out = []
        for ch in digits:
            c = ch.lower()
            if c in "01xz":
                out.append(c)
            else:
                raise ValueError(f'无法解析二进制数字 "{ch}"')
        return "".join(out)
    if base in ("h", "o"):
        w = 4 if base == "h" else 3
        out = []
        for ch in digits:
            c = ch.lower()
            if c == "x":
                out.append("x" * w)
                continue
            if c == "z":
                out.append("z" * w)
                continue
            try:
                v = int(c, 16 if base == "h" else 8)
            except ValueError:
                raise ValueError(f'无法解析{"十六进制" if base == "h" else "八进制"}数字 "{ch}"')
            out.append(format(v, "0%db" % w))
        return "".join(out)
    c = digits.lower()
    if "x" in c or "z" in c:
        if c and set(c) == {"x"}:
            return "x"
        if c and set(c) == {"z"}:
            return "z"
        raise ValueError(f'十进制字面量不支持混合 x/z："{digits}"')
    try:
        v = int(c)
    except ValueError:
        raise ValueError(f'无法解析十进制数字 "{digits}"')
    return "0" if v == 0 else bin(v)[2:]


def parse_search_value(text, width, radix: str = "hex") -> Dict:
    """Port of ``parseSearchValue(text, width, radix)`` → dict spec."""
    w = max(1, int(width or 1))
    raw0 = str("" if text is None else text).strip()
    if not raw0:
        return {"ok": False, "error": "请输入要搜索的数值"}
    rad = radix or "hex"
    low = raw0.lower()
    if low in ("x", "z"):
        return {"ok": True, "unknown": low, "pattern": None, "width": w}
    big_max = (1 << w) - 1

    def range_err():
        return {"ok": False, "error": f"数值超出 {w} bit 范围"}

    def mk(bits: str):
        p = bits[-w:] if len(bits) >= w else bits.rjust(w, "0")
        return {"ok": True, "unknown": None, "pattern": p, "width": w}

    def from_big(n: int):
        if n < 0:
            if rad != "signed":
                return {"ok": False, "error": f"数值超出 {w} bit 范围（负数仅在 SIGNED 有符号进制下按补码匹配）"}
            mn = -(1 << (w - 1))
            if n < mn:
                return {"ok": False, "error": f"数值超出 {w} bit 有符号范围（{mn} .. {big_max}）"}
            return mk(bin((n + (1 << w)) & big_max)[2:])
        if n > big_max:
            return range_err()
        return mk(bin(n)[2:])

    # ASCII literal: 'A' or 'AB'
    m = _ASCII_RE.match(raw0)
    if m and m.group(1):
        chars = m.group(1)
        if len(chars) > (w + 7) // 8:
            return range_err()
        bits = "".join(format(ord(ch), "08b") for ch in chars)
        if len(bits.lstrip("0")) > w:
            return range_err()
        return mk(bits)
    # Verilog literal: 8'h1F / 8'b1010 / 8'd31 / 8'hx / 8'bxx01
    m = _VERILOG_RE.match(raw0)
    if m:
        explicit = int(m.group(1), 10) if m.group(1) else None
        base = m.group(3).lower()
        digits = m.group(4).replace("_", "")
        try:
            bits = _digits_to_bits(digits, "d" if base == "d" else base)
        except ValueError as e:
            return {"ok": False, "error": str(e) or f'无法解析数值 "{raw0}"'}
        if base == "d" and bits in ("x", "z"):
            n = explicit if explicit is not None else w
            if n > w:
                return range_err()
            return {"ok": True, "unknown": None, "pattern": (bits * n).rjust(w, "0"), "width": w}
        if explicit is not None:
            if explicit > w:
                return {"ok": False, "error": f"数值超出 {w} bit 范围（字面量声明 {explicit} bit）"}
            pc = bits[0] if bits and bits[0] in "xz" else "0"
            bits = bits.rjust(explicit, pc)
            return mk(bits)
        stripped = re.sub(r"^0+(?=[01])", "", bits)
        if len(stripped) > w:
            return range_err()
        return mk(stripped)
    # 0x / 0b / 0o
    if _HEX_RE.match(raw0):
        neg = raw0[0] == "-"
        n = int("0x" + raw0.lstrip("+-")[2:].replace("_", ""), 16)
        return from_big(-n if neg else n)
    if _BIN_RE.match(raw0):
        neg = raw0[0] == "-"
        n = int("0b" + raw0.lstrip("+-")[2:].replace("_", ""), 2)
        return from_big(-n if neg else n)
    if _OCT_RE.match(raw0):
        neg = raw0[0] == "-"
        n = int("0o" + raw0.lstrip("+-")[2:].replace("_", ""), 8)
        return from_big(-n if neg else n)
    # plain integer → decimal
    if _DEC_RE.match(raw0):
        return from_big(int(raw0))
    return {"ok": False, "error": f'无法解析数值 "{raw0}"（支持 0x1F、0b1010、8\'h1F、31、-1、x、z）'}


def match_bits(bits: str, pat: Optional[str], unk: Optional[str], width: int) -> bool:
    w = max(1, int(width or 1))
    b = str(bits if bits is not None else "").rjust(w, "0")[-w:].lower()
    if unk:
        return unk in b
    p = (pat or "").rjust(w, "0")[-w:].lower()
    for i in range(w):
        q = p[i]
        if q in "01":
            if b[i] != q:
                return False
        elif q in "xz":
            if b[i] != q:
                return False
    return True


def search_series(series, spec: Dict, width: int, offset: int = 0, limit: int = 0) -> Dict:
    """Port of ``searchSeries`` over a list of ``[tick, value]`` / ``(tick, value)``."""
    out: List[dict] = []
    total = 0
    if not spec or not spec.get("ok") or (not spec.get("pattern") and not spec.get("unknown")):
        return {"total": 0, "matches": out}
    w = max(1, int(width or 1))
    off = int(offset or 0)
    lim = int(limit or 0)
    pat = spec.get("pattern")
    unk = spec.get("unknown")
    for p in series or []:
        if not p:
            continue
        if not match_bits(str(p[1] if p[1] is not None else ""), pat, unk, w):
            continue
        total += 1
        out.append({"tick": int(p[0]) + off, "raw": str(p[1] if p[1] is not None else "").rjust(w, "0")[-w:].lower()})
        if lim > 0 and len(out) >= lim:
            # hard stop: report the matches found so far as the (truncated) total
            break
    return {"total": total, "matches": out, "truncated": lim > 0 and len(out) >= lim}
