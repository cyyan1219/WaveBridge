"""Missing-module detection for loaded RTL sources.

Public API
----------
``analyze_sources(files, top=None, hierarchy=None) -> dict``

The analysis is intentionally self-contained and heuristic (stdlib only):

* Comments, string literals and compiler-directive lines are blanked out in a
  length-preserving copy of each source so that all offsets / line numbers
  still refer to the original text.
* ``module`` / ``macromodule`` declarations are collected as the set of
  *defined* modules (first definition per name wins, in ``files`` order).
* A module-like instantiation is a statement of the form
  ``TYPE [#(...)] INST [range] (...);`` where ``TYPE`` is a plain identifier
  that is neither a Verilog/SV keyword, a built-in primitive, nor a known
  non-module type (``interface`` / ``class`` / ``package`` / ``program`` /
  ``primitive`` / ``checker`` / ``config`` declared in the loaded sources).
  Candidates are also rejected unless they start a statement (start of
  file/module body, or after ``;``, ``:``, ``)``, ``begin``, ``end``,
  ``else``, ``generate``, ...).  This keeps function declarations such as
  ``function my_type foo(...)`` and UVM class code from being mistaken for
  instantiations.
* Every module that is instantiated (textually, or as an instance node in
  ``hierarchy``) but has no known definition is reported in ``missing``.
  ``hierarchy`` definitions (``module_defs`` and instance ``def`` entries) are
  accepted as evidence of a definition; hierarchy instances with ``def=None``
  are treated as missing even when they have no textual site.

``instance_count`` is the number of textual instantiation sites, plus
hierarchy instance nodes that have no matching textual site (a missing module
that only exists in the hierarchy is still one instantiation, and a
hierarchy-known instance whose source was not loaded is counted from the
hierarchy).  Hierarchy root nodes are not counted unless they are a missing
root.

v0.24.0 conditional compilation
--------------------------------
* ``ifdef / ``ifndef / ``elsif / ``else / ``endif are evaluated with a stack
  using the run's defines (``defines=``) plus ``define``s seen in active
  source regions; inactive code is blanked before scanning.
* Constant ``generate if (COND)`` branches are evaluated with the module's
  parameters / localparams (and instantiation overrides when all sites agree)
  and inactive branches are blanked.  Conditions that cannot be reduced to a
  constant keep every branch active (conservative: same as before).

Known heuristic limits (documented, not bugs against the contract):

* Only ``module`` / ``macromodule`` declarations count as definitions; a
  ``module`` brought in by an unresolved macro or ``include`` is not known.
* A module type written through a macro (`` `MY_REGS u (...)``) is on a
  directive line and therefore dropped with it.
* Multiple instance names sharing one statement (``foo u1(...), u2(...);``)
  yield only the first site (u1).
* An interface instance whose interface declaration is not part of the loaded
  sources is indistinguishable from a module instantiation and is reported as
  missing.
* Escaped identifiers (``\\foo.bar ``) and ``extern``/``bind`` declarations are
  not interpreted.
"""

from __future__ import annotations

import bisect
import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = ["analyze_sources"]


# --------------------------------------------------------------------------- #
# Lexical vocabulary
# --------------------------------------------------------------------------- #

_ID = r"[A-Za-z_][A-Za-z0-9_$]*"
_IDENT_RE = re.compile(_ID)
_IDENT_FULL_RE = re.compile(_ID + r"\Z")
_WS = " \t\r\n\f\v"
_IDENT_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$"
)
_IDENT_START = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
)

# All Verilog-2001 / SystemVerilog keywords plus the built-in gate primitives.
# Any of these can never be the TYPE of a module instantiation.
_EXCLUDED = frozenset(
    """
    accept_on alias always always_comb always_ff always_latch and assert assign
    assume automatic before begin bind bins binsof bit break buf bufif0 bufif1
    byte case casex casez cell chandle checker class clocking cmos config const constraint
    context continue cover covergroup coverpoint cross deassign default
    defparam design disable dist do edge else end endcase endchecker endclass
    endclocking endconfig endfunction endgenerate endgroup endinterface
    endmodule endpackage endprimitive endprogram endproperty endspecify
    endsequence endtable endtask enum event eventually expect export extends
    extern final first_match for force foreach forever fork forkjoin function
    generate genvar global highz0 highz1 if iff ifnone ignore_bins illegal_bins
    implements implies import incdir include initial inout input inside
    instance int integer interconnect interface intersect join join_any
    join_none large let liblist library local localparam logic longint
    macromodule matches medium modport module nand negedge nettype new
    nexttime nmos nor noshowcancelled not notif0 notif1 null or output package
    packed parameter pmos posedge primitive priority program property
    protected pull0 pull1 pulldown pullup pulsestyle_ondetect
    pulsestyle_onevent pure rand randc randcase randsequence rcmos real
    realtime ref reg reject_on release repeat restrict return rnmos rpmos
    rtran rtranif0 rtranif1 s_always s_eventually s_nexttime s_until
    s_until_with scalared sequence shortint shortreal showcancelled signed
    small soft solve specify specparam static string strong strong0 strong1
    struct super supply0 supply1 sync_accept_on sync_reject_on table tagged
    task this throughout time timeprecision timeunit tran tranif0 tranif1 tri
    tri0 tri1 triand trior trireg type typedef union unique unique0 unsigned
    until until_with untyped use uwire var vectored virtual void wait
    wait_order wand weak weak0 weak1 while wildcard wire with within wor xnor
    xor
    """.split()
)

# Built-in primitives (already keywords, listed explicitly for readability).
_PRIMITIVES = frozenset(
    """
    and nand or nor xor xnor buf bufif0 bufif1 not notif0 notif1 pullup
    pulldown tran tranif0 tranif1 rtran rtranif0 rtranif1 nmos pmos cmos rnmos
    rpmos rcmos
    """.split()
)

# Keywords / tokens that may legitimately appear immediately before an
# instantiation statement.
_STMT_PREFIX_WORDS = frozenset(
    """
    begin end else generate endgenerate endfunction endtask endcase
    endclocking endproperty endsequence endgroup endchecker join join_any
    join_none fork endmodule endprogram endinterface endpackage endclass
    endprimitive endconfig endspecify endtable
    """.split()
)

_MODULE_DEF_RE = re.compile(
    r"(?<![A-Za-z0-9_$])(?:macromodule|module)\s+"
    r"(?:(?:automatic|static)\s+)?(" + _ID + r")"
)
_ENDMODULE_RE = re.compile(r"(?<![A-Za-z0-9_$])endmodule(?![A-Za-z0-9_$])")

# Declarations of things that are instanced with `TYPE name (...)` syntax but
# are NOT modules.  Their names are excluded from instantiation candidates.
_NONMODULE_DEF_RE = re.compile(
    r"(?<![A-Za-z0-9_$])(interface\s+class|interface|class|package|program|"
    r"primitive|checker|config)\s+(?:(?:automatic|static)\s+)?(" + _ID + r")"
)




# --------------------------------------------------------------------------- #
# v0.24.0 — conditional compilation (`ifdef … `endif) & constant generate-if
# --------------------------------------------------------------------------- #

import ast as _ast

_COND_DIRECTIVES = frozenset(("ifdef", "ifndef", "elsif", "else", "endif"))


def _first_word(text: str) -> str:
    m = _IDENT_RE.match((text or "").lstrip())
    return m.group(0) if m is not None else ""


def _normalize_defines(defines) -> set:
    """Accept run.json ``defines``: ["NAME", "NAME=VALUE", "-DNAME", "+define+NAME"].

    Also tolerant of a dict {NAME: value} or a raw "A B C" string.
    """
    out = set()
    if defines is None:
        return out
    if isinstance(defines, dict):
        items = list(defines.keys())
    elif isinstance(defines, str):
        items = defines.replace(",", " ").split()
    else:
        try:
            items = list(defines)
        except Exception:
            return out
    for d in items:
        if not isinstance(d, str):
            continue
        t = d.strip()
        if not t:
            continue
        for pre in ("-D", "+define+", "+define"):
            if t.startswith(pre):
                t = t[len(pre):]
        t = t.split("=", 1)[0].strip()
        if t and _IDENT_FULL_RE.match(t):
            out.add(t)
    return out


def _parse_verilog_int(tok: str):
    """Decimal or sized/based literal (8'hFF, 'd10, 4'b0101) -> int | None."""
    t = tok.replace("_", "")
    m = re.match(r"^(\d+)?'([sS])?([bBoOdDhH])([0-9a-fA-F]+)$", t)
    if m:
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[m.group(3).lower()]
        try:
            return int(m.group(4), base)
        except ValueError:
            return None
    if re.match(r"^\d+$", t):
        return int(t)
    return None


def _const_from_ast(node, env):
    """Evaluate a whitelisted Python AST with Verilog-ish integer semantics."""
    if isinstance(node, _ast.Constant):
        if isinstance(node.value, bool):
            return int(node.value)
        if isinstance(node.value, int):
            return node.value
        return None
    if isinstance(node, _ast.Name):
        return env.get(node.id) if node.id in env else None
    if isinstance(node, _ast.UnaryOp):
        v = _const_from_ast(node.operand, env)
        if v is None:
            return None
        if isinstance(node.op, _ast.USub):
            return -v
        if isinstance(node.op, _ast.UAdd):
            return v
        if isinstance(node.op, _ast.Not):
            return int(not v)
        if isinstance(node.op, _ast.Invert):
            return ~v
        return None
    if isinstance(node, _ast.BinOp):
        a = _const_from_ast(node.left, env)
        b = _const_from_ast(node.right, env)
        if a is None or b is None:
            return None
        try:
            if isinstance(node.op, _ast.Add):
                return a + b
            if isinstance(node.op, _ast.Sub):
                return a - b
            if isinstance(node.op, _ast.Mult):
                return a * b
            if isinstance(node.op, _ast.Div):
                if b == 0:
                    return None
                q = abs(a) // abs(b)
                return q if (a >= 0) == (b >= 0) else -q
            if isinstance(node.op, _ast.Mod):
                if b == 0:
                    return None
                r = abs(a) % abs(b)
                return r if a >= 0 else -r
            if isinstance(node.op, _ast.Pow):
                if b < 0 or b > 64 or abs(a) > 10 ** 6:
                    return None
                return a ** b
            if isinstance(node.op, _ast.LShift):
                if b < 0 or b > 64:
                    return None
                return a << b
            if isinstance(node.op, _ast.RShift):
                if b < 0 or b > 64:
                    return None
                return a >> b
            if isinstance(node.op, _ast.BitAnd):
                return a & b
            if isinstance(node.op, _ast.BitOr):
                return a | b
            if isinstance(node.op, _ast.BitXor):
                return a ^ b
        except Exception:
            return None
        return None
    if isinstance(node, _ast.BoolOp):
        vals = [_const_from_ast(v, env) for v in node.values]
        if any(v is None for v in vals):
            return None
        if isinstance(node.op, _ast.And):
            return int(all(vals))
        if isinstance(node.op, _ast.Or):
            return int(any(vals))
        return None
    if isinstance(node, _ast.Compare):
        left = _const_from_ast(node.left, env)
        if left is None:
            return None
        for op, comp in zip(node.ops, node.comparators):
            right = _const_from_ast(comp, env)
            if right is None:
                return None
            if isinstance(op, _ast.Eq):
                ok = left == right
            elif isinstance(op, _ast.NotEq):
                ok = left != right
            elif isinstance(op, _ast.Lt):
                ok = left < right
            elif isinstance(op, _ast.LtE):
                ok = left <= right
            elif isinstance(op, _ast.Gt):
                ok = left > right
            elif isinstance(op, _ast.GtE):
                ok = left >= right
            else:
                return None
            if not ok:
                return 0
            left = right
        return 1
    if isinstance(node, _ast.IfExp):
        c = _const_from_ast(node.test, env)
        if c is None:
            return None
        return _const_from_ast(node.body if c else node.orelse, env)
    return None


_PY_BIN_OPS = frozenset(("+", "-", "*", "/", "%", "**", "&", "|", "^", "<<", ">>",
                         "==", "!=", "<", "<=", ">", ">="))
_PY_UNARY_OPS = frozenset(("+", "-", "~"))


def _eval_const_tokens(toks, env) -> Optional[int]:
    """Evaluate a token list as a constant integer expression; None if unknown."""
    if not toks:
        return None
    parts = []
    for t in toks:
        kind, v = t[0], t[1]
        if kind == "num":
            iv = _parse_verilog_int(v)
            if iv is None:
                return None
            parts.append("(" + str(iv) + ")")
        elif kind == "id":
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", v):
                return None
            parts.append(v)
        else:
            if v == "&&":
                parts.append(" and ")
            elif v == "||":
                parts.append(" or ")
            elif v == "!":
                parts.append(" not ")
            elif v in _PY_BIN_OPS or v in _PY_UNARY_OPS or v in ("(", ")"):
                parts.append(v)
            else:
                return None
    src = " ".join(parts)
    try:
        tree = _ast.parse(src, mode="eval")
    except Exception:
        return None
    try:
        return _const_from_ast(tree.body, env)
    except Exception:
        return None


_TOK_RE = re.compile(
    r"(?P<num>(?:\d[\d_]*)?'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+|\d[\d_]*)"
    r"|(?P<id>[A-Za-z_][A-Za-z0-9_$]*|\$[A-Za-z_][A-Za-z0-9_$]*)"
    r"|(?P<op>===|!==|==|!=|<=|>=|&&|\|\||<<<|>>>|<<|>>|\*\*|~&|~\||~\^|\^~|.)"
)


def _tokenize(text: str):
    """Light tokenizer: (kind, value, start, end) — kind in num / id / op."""
    out = []
    for m in _TOK_RE.finditer(text):
        kind = m.lastgroup
        v = m.group(0)
        if not v or v.isspace():
            continue
        out.append((kind, v, m.start(), m.end()))
    return out


def _match_tok(toks, i: int, open_v: str, close_v: str) -> Optional[int]:
    depth = 0
    n = len(toks)
    while i < n:
        v = toks[i][1]
        if v == open_v:
            depth += 1
        elif v == close_v:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


_PROC_KW = frozenset(("always", "always_ff", "always_comb", "always_latch", "initial", "final"))
_BLOCK_END_KW = {
    "function": "endfunction", "task": "endtask", "covergroup": "endgroup",
    "property": "endproperty", "sequence": "endsequence", "class": "endclass",
    "clocking": "endclocking", "checker": "endchecker",
}


def _skip_stmt(toks, i: int) -> int:
    """Return the index just after the procedural statement starting at *i*."""
    n = len(toks)
    guard = 0
    while i < n and guard < 2000:
        guard += 1
        v = toks[i][1]
        if v == "begin":
            depth = 1
            i += 1
            while i < n and depth > 0:
                w = toks[i][1]
                if w == "begin":
                    depth += 1
                elif w == "end":
                    depth -= 1
                i += 1
            return i
        if v in ("case", "casex", "casez", "randcase"):
            depth = 1
            i += 1
            while i < n and depth > 0:
                w = toks[i][1]
                if w in ("case", "casex", "casez", "randcase"):
                    depth += 1
                elif w == "endcase":
                    depth -= 1
                i += 1
            return i
        if v in ("unique", "unique0", "priority"):
            i += 1
            continue
        if v == "if":
            j = i + 1
            if j < n and toks[j][1] == "(":
                close = _match_tok(toks, j, "(", ")")
                if close is None:
                    return n
                j = close + 1
            j = _skip_stmt(toks, j)
            if j < n and toks[j][1] == "else":
                j = _skip_stmt(toks, j + 1)
            return j
        if v in ("for", "while", "repeat", "foreach"):
            j = i + 1
            if j < n and toks[j][1] == "(":
                close = _match_tok(toks, j, "(", ")")
                if close is None:
                    return n
                j = close + 1
            return _skip_stmt(toks, j)
        if v == "forever":
            return _skip_stmt(toks, i + 1)
        if v == "do":
            j = _skip_stmt(toks, i + 1)
            if j < n and toks[j][1] == "while":
                j += 1
                if j < n and toks[j][1] == "(":
                    close = _match_tok(toks, j, "(", ")")
                    if close is not None:
                        j = close + 1
            return j
        if v == "fork":
            depth = 1
            i += 1
            while i < n and depth > 0:
                w = toks[i][1]
                if w == "fork":
                    depth += 1
                elif w in ("join", "join_any", "join_none"):
                    depth -= 1
                i += 1
            return i
        if v == "@":
            j = i + 1
            if j < n and toks[j][1] == "(":
                close = _match_tok(toks, j, "(", ")")
                if close is None:
                    return n
                j = close + 1
            elif j < n:
                j += 1
            return _skip_stmt(toks, j)
        if v == "#":
            j = i + 1
            if j < n and toks[j][1] == "(":
                close = _match_tok(toks, j, "(", ")")
                if close is None:
                    return n
                j = close + 1
            elif j < n:
                j += 1
            return _skip_stmt(toks, j)
        if v == ";":
            return i + 1
        # simple statement: advance to the next ';' at paren/bracket depth 0
        depth = 0
        while i < n:
            w = toks[i][1]
            if w in ("(", "[", "{"):
                depth += 1
            elif w in (")", "]", "}"):
                depth = max(0, depth - 1)
            elif w == ";" and depth == 0:
                return i + 1
            i += 1
        return n
    return i


_PARAM_TYPE_WORDS = frozenset((
    "parameter", "localparam", "integer", "int", "logic", "bit", "reg", "wire", "signed",
    "unsigned", "real", "realtime", "time", "shortint", "longint", "byte", "shortreal",
    "string", "type", "untyped", "var", "genvar", "const",
))


def _parse_param_decls(toks, env: dict) -> None:
    """Parse a comma-separated parameter declaration list into *env* (in place)."""
    items = []
    cur = []
    depth = 0
    for t in toks:
        v = t[1]
        if v in ("(", "[", "{"):
            depth += 1
        elif v in (")", "]", "}"):
            depth = max(0, depth - 1)
        if v == "," and depth == 0:
            items.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        items.append(cur)
    for it in items:
        eq = None
        depth = 0
        for k, t in enumerate(it):
            v = t[1]
            if v in ("(", "[", "{"):
                depth += 1
            elif v in (")", "]", "}"):
                depth = max(0, depth - 1)
            elif v == "=" and depth == 0:
                eq = k
                break
        if eq is None or eq == 0:
            continue
        name = None
        depth = 0
        for t in it[:eq]:
            v = t[1]
            if v in ("(", "[", "{"):
                depth += 1
                continue
            if v in (")", "]", "}"):
                depth = max(0, depth - 1)
                continue
            if depth > 0:
                continue
            if t[0] == "id" and v not in _PARAM_TYPE_WORDS:
                name = v
        if not name:
            continue
        val = _eval_const_tokens(it[eq + 1:], env)
        if val is not None:
            env[name] = val


def _module_params(masked: str, def_start: int, body_start: int, body_end: int, modname: str,
                   overrides: Optional[dict]) -> dict:
    """Collect constant parameter/localparam values for one module."""
    env: dict = {}
    try:
        header_toks = _tokenize(masked[def_start:body_start])
    except Exception:
        header_toks = []
    # --- parameter port list:  module NAME #( ... ) ( ... );
    for k, t in enumerate(header_toks):
        if t[1] == "#" and k + 1 < len(header_toks) and header_toks[k + 1][1] == "(":
            close = _match_tok(header_toks, k + 1, "(", ")")
            if close is not None:
                _parse_param_decls(header_toks[k + 2:close], env)
            break
    # --- parameter / localparam declarations in the body
    body_toks = _tokenize(masked[body_start:body_end])
    i = 0
    n = len(body_toks)
    while i < n:
        if body_toks[i][1] in ("parameter", "localparam"):
            depth = 0
            j = i
            while j < n:
                v = body_toks[j][1]
                if v in ("(", "[", "{"):
                    depth += 1
                elif v in (")", "]", "}"):
                    depth = max(0, depth - 1)
                elif v == ";" and depth == 0:
                    break
                j += 1
            _parse_param_decls(body_toks[i:j], env)
            i = j + 1
            continue
        i += 1
    # --- instantiation overrides: when every site agrees on a value, use it;
    #     otherwise treat the parameter as unknown (conservative: no blanking).
    if overrides and modname in overrides:
        for pname, vals in overrides[modname].items():
            if pname not in env:
                continue
            if not vals or any(v is None for v in vals) or len(set(vals)) != 1:
                env.pop(pname, None)
            else:
                env[pname] = next(iter(vals))
    return env


def _process_generate_items(toks, i: int, end: int, params: dict, ranges: list) -> None:
    """Walk module/generate-scope items; collect source ranges of inactive branches."""
    while i < end:
        v = toks[i][1]
        if v in _PROC_KW:
            i = min(_skip_stmt(toks, i + 1), end)
            continue
        if v in _BLOCK_END_KW:
            stop = _BLOCK_END_KW[v]
            j = i + 1
            while j < end and toks[j][1] != stop:
                j += 1
            i = j + 1
            continue
        if v == "if":
            j = i + 1
            if j >= end or toks[j][1] != "(":
                i += 1
                continue
            close = _match_tok(toks, j, "(", ")")
            if close is None or close >= end:
                i += 1
                continue
            cond = _eval_const_tokens(toks[j + 1:close], params)
            then_start = close + 1
            then_end = min(_skip_stmt(toks, then_start), end)
            else_start = else_end = None
            if then_end < end and toks[then_end][1] == "else":
                else_start = then_end + 1
                else_end = min(_skip_stmt(toks, else_start), end)
            if cond is None:
                # unknown condition → keep both branches active, still scan inside
                _process_generate_items(toks, then_start, then_end, params, ranges)
                if else_start is not None:
                    _process_generate_items(toks, else_start, else_end, params, ranges)
            elif cond != 0:
                if else_start is not None and else_end > else_start:
                    ranges.append((toks[then_end][2], toks[else_end - 1][3]))
                _process_generate_items(toks, then_start, then_end, params, ranges)
            else:
                if then_end > i:
                    ranges.append((toks[i][2], toks[then_end - 1][3]))
                if else_start is not None:
                    _process_generate_items(toks, else_start, else_end, params, ranges)
            i = else_end if else_end is not None else then_end
            continue
        i += 1


def _blank_inactive_generate(chars: List[str], masked: str, def_list, overrides: Optional[dict]) -> int:
    """Blank provably-inactive generate-if branches in-place. Returns #ranges."""
    total = 0
    for name, def_start in def_list:
        m = _MODULE_DEF_RE.match(masked, def_start)
        if m is None:
            continue
        bstart = _body_start(masked, m.end())
        em = _ENDMODULE_RE.search(masked, bstart)
        bend = em.start() if em is not None else len(masked)
        if bend <= bstart:
            continue
        try:
            params = _module_params(masked, def_start, bstart, bend, name, overrides)
            body_toks = _tokenize(masked[bstart:bend])
            ranges: List[Tuple[int, int]] = []
            _process_generate_items(body_toks, 0, len(body_toks), params, ranges)
            for a, b in ranges:
                if b > a:
                    _blank(chars, bstart + a, bstart + b)
                    total += 1
        except Exception:
            continue
    return total


_OVERRIDE_INST_RE = re.compile(
    r"(?<![\w$])([A-Za-z_][\w$]*)\s*#\s*\(((?:[^()]|\([^()]*\))*)\)\s*([A-Za-z_][\w$]*)\s*(?:\[[^\]]*\]\s*)?\("
)
_OVERRIDE_ITEM_RE = re.compile(r"\.\s*([A-Za-z_][\w$]*)\s*\(((?:[^()]|\([^()]*\))*)\)")


def _collect_param_overrides(masked: str, overrides: dict) -> None:
    """Record instantiation parameter overrides: overrides[module][param] = set(values|None)."""
    try:
        for m in _OVERRIDE_INST_RE.finditer(masked):
            typ = m.group(1)
            plist = m.group(2)
            if "." not in plist:
                continue
            for om in _OVERRIDE_ITEM_RE.finditer(plist):
                pname = om.group(1)
                expr = om.group(2).strip()
                toks = _tokenize(expr)
                val = _eval_const_tokens(toks, {})
                overrides.setdefault(typ, {}).setdefault(pname, set()).add(val)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Masking
# --------------------------------------------------------------------------- #


def _blank(chars: List[str], start: int, end: int) -> None:
    """Replace ``chars[start:end]`` by spaces, keeping CR/LF intact."""
    for k in range(max(0, start), min(end, len(chars))):
        c = chars[k]
        if c != "\n" and c != "\r":
            chars[k] = " "


def _mask_source(text: str, defines: Optional[set] = None,
                 include_cb=None, _depth: int = 0) -> str:
    """Return a same-length copy of *text* with non-code regions blanked.

    Handles ``//`` line comments, ``/* ... */`` block comments, ``"..."``
    string literals (including escaped quotes and backslash continuation), and
    compiler-directive lines (a line whose first non-blank character is a
    backtick).  A directive line ending in a backslash consumes its
    continuation lines as well (``define`` bodies, multi-line macro calls).
    Newlines and carriage returns are always preserved so offsets and line
    numbers stay valid.

    v0.24.0: ``ifdef`` / ``ifndef`` / ``elsif`` / ``else`` / ``endif`` are
    evaluated with a small stack: *defines* is a mutable set of macro names
    (seeded from the run config, extended by ``define NAME`` seen in active
    regions — so macros defined by an earlier source file are visible in later
    ones, like one compilation unit).  Regions of inactive branches, and the
    directive lines themselves, are blanked.  ``elsif`` after a taken branch is
    inactive (standard semantics).
    """
    if defines is None:
        defines = set()
    n = len(text)
    out = list(text)
    i = 0
    state = 0  # 0 = normal, 1 = block comment, 2 = string literal
    active = True
    cond_stack: List[dict] = []   # frames {parent, taken, active}

    def _first_ident(rest: str) -> str:
        m = _IDENT_RE.match((rest or "").lstrip())
        return m.group(0) if m is not None else ""

    while i < n:
        if state == 0 and (i == 0 or text[i - 1] == "\n"):
            # Compiler directive?  (optional leading blanks, then backtick)
            j = i
            while j < n and text[j] in " \t\r\f\v":
                j += 1
            if j < n and text[j] == "`":
                k = j
                while k < n:
                    e = text.find("\n", k)
                    line_end = n if e < 0 else e
                    _blank(out, k, line_end)
                    # A trailing backslash continues the directive onto
                    # the following physical line(s).
                    t = line_end - 1
                    while t >= k and text[t] in "\r \t":
                        t -= 1
                    continued = t >= k and text[t] == "\\"
                    if e < 0:
                        k = n
                        break
                    k = e + 1
                    if not continued:
                        break
                # v0.24.0: evaluate conditional directives & collect defines
                first_end = text.find("\n", j)
                if first_end < 0:
                    first_end = n
                directive = text[j + 1:first_end].strip()
                dname = _first_ident(directive)
                rest = directive[len(dname):].strip() if dname else ""
                if dname in ("ifdef", "ifndef"):
                    nm = _first_ident(rest)
                    cond = bool(nm and nm in defines)
                    if dname == "ifndef":
                        cond = not cond
                    parent = active
                    cond_stack.append({"parent": parent, "taken": bool(parent and cond),
                                       "active": bool(parent and cond)})
                    active = cond_stack[-1]["active"]
                elif dname == "elsif":
                    if cond_stack:
                        fr = cond_stack[-1]
                        nm = _first_ident(rest)
                        cond = bool(nm and nm in defines)
                        if fr["parent"] and cond and not fr["taken"]:
                            fr["active"] = True
                            fr["taken"] = True
                        else:
                            fr["active"] = False
                        active = fr["active"]
                elif dname == "else":
                    if cond_stack:
                        fr = cond_stack[-1]
                        if fr["parent"] and not fr["taken"]:
                            fr["active"] = True
                            fr["taken"] = True
                        else:
                            fr["active"] = False
                        active = fr["active"]
                elif dname == "endif":
                    if cond_stack:
                        cond_stack.pop()
                    active = cond_stack[-1]["active"] if cond_stack else True
                elif active:
                    if dname == "define":
                        nm = _first_ident(rest)
                        if nm:
                            defines.add(nm)
                    elif dname == "undef":
                        nm = _first_ident(rest)
                        if nm:
                            defines.discard(nm)
                    elif dname == "include" and include_cb is not None and _depth < 8:
                        # v0.24.0: follow `include of a loaded source file so its
                        # macros enter the conditional-compilation state, e.g.
                        # E203 files start with `include "e203_defines.v" which
                        # itself includes config.v.
                        _im = re.match(r'["<]([^">]+)[">]', rest)
                        if _im is not None:
                            try:
                                _inc_text = include_cb(_im.group(1))
                                if _inc_text is not None:
                                    _mask_source(_inc_text, defines, include_cb, _depth + 1)
                            except Exception:
                                pass
                i = k
                continue
        if state == 0:
            c = text[i]
            if c == "/" and i + 1 < n:
                d = text[i + 1]
                if d == "/":
                    e = text.find("\n", i)
                    line_end = n if e < 0 else e
                    _blank(out, i, line_end)
                    i = line_end
                    continue
                if d == "*":
                    out[i] = " "
                    out[i + 1] = " "
                    i += 2
                    state = 1
                    continue
            if c == '"':
                out[i] = " "
                i += 1
                state = 2
                continue
            if not active and c != "\n" and c != "\r":
                out[i] = " "
            i += 1
        elif state == 1:
            c = text[i]
            if c == "*" and i + 1 < n and text[i + 1] == "/":
                out[i] = " "
                out[i + 1] = " "
                i += 2
                state = 0
            else:
                if c != "\n" and c != "\r":
                    out[i] = " "
                i += 1
        else:  # string literal
            c = text[i]
            if c == "\\":
                out[i] = " "
                if i + 1 < n:
                    d = text[i + 1]
                    if d == "\n":
                        i += 2  # escaped newline: string continues
                    elif d == "\r" and i + 2 < n and text[i + 2] == "\n":
                        i += 3
                    else:
                        out[i + 1] = " "
                        i += 2
                else:
                    i += 1
            elif c == '"':
                out[i] = " "
                i += 1
                state = 0
            elif c == "\n":
                # A raw newline terminates an unterminated string literal so
                # one stray quote cannot swallow the rest of the file.
                i += 1
                state = 0
            elif c == "\r":
                out[i] = " "
                i += 1
            else:
                out[i] = " "
                i += 1
    return "".join(out)


# --------------------------------------------------------------------------- #
# Small parsing helpers
# --------------------------------------------------------------------------- #


def _line_starts(text: str) -> List[int]:
    starts = [0]
    idx = text.find("\n")
    while idx != -1:
        starts.append(idx + 1)
        idx = text.find("\n", idx + 1)
    return starts


def _line_of(starts: List[int], pos: int) -> int:
    return bisect.bisect_right(starts, pos)


def _match_pair(text: str, open_idx: int, open_ch: str, close_ch: str) -> Optional[int]:
    """Return the index of the ``close_ch`` matching ``text[open_idx]``."""
    depth = 0
    n = len(text)
    i = open_idx
    while i < n:
        c = text[i]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _body_start(masked: str, pos: int) -> int:
    """Given the offset just after a module name, find the body start.

    Parses the optional ``import ...;`` clauses, ``#( parameters )`` and
    ``( ports )`` of a module header and returns the offset just after the
    terminating semicolon (or ``len(masked)`` when the header is malformed).
    """
    n = len(masked)
    i = pos
    while True:
        while i < n and masked[i] in _WS:
            i += 1
        if i >= n:
            return n
        c = masked[i]
        if c == ";":
            return i + 1
        if c == "#":
            j = i + 1
            while j < n and masked[j] in _WS:
                j += 1
            if j < n and masked[j] == "(":
                close = _match_pair(masked, j, "(", ")")
                if close is None:
                    return n
                i = close + 1
                continue
            return n
        if c == "(":
            close = _match_pair(masked, i, "(", ")")
            if close is None:
                return n
            i = close + 1
            continue
        wm = _IDENT_RE.match(masked, i)
        if wm is not None and wm.group(0) == "import":
            semi = masked.find(";", wm.end())
            if semi < 0:
                return n
            i = semi + 1
            continue
        # Unknown header token: skip to the next semicolon as a best effort.
        semi = masked.find(";", i)
        if semi < 0:
            return n
        return semi + 1


def _module_spans(
    masked: str, defs: List[Tuple[str, int]]
) -> Tuple[List[int], List[Tuple[int, int, str]]]:
    """Compute body spans for each module definition.

    Returns ``(starts, spans)`` where ``spans`` is a list of
    ``(body_start, body_end, module_name)`` sorted by ``body_start``.
    """
    spans: List[Tuple[int, int, str]] = []
    for name, def_start in defs:
        body_start = _body_start(masked, _MODULE_DEF_RE.match(masked, def_start).end())
        em = _ENDMODULE_RE.search(masked, body_start)
        body_end = em.start() if em is not None else len(masked)
        spans.append((body_start, body_end, name))
    spans.sort(key=lambda s: s[0])
    starts = [s[0] for s in spans]
    return starts, spans


def _parent_module(spans: List[Tuple[int, int, str]], starts: List[int], pos: int) -> Optional[str]:
    idx = bisect.bisect_right(starts, pos) - 1
    while idx >= 0:
        body_start, body_end, name = spans[idx]
        if pos < body_end:
            return name
        idx -= 1
    return None


def _stmt_context_ok(masked: str, start: int) -> bool:
    """True when ``start`` looks like the beginning of a statement."""
    i = start - 1
    while i >= 0 and masked[i] in _WS:
        i -= 1
    if i < 0:
        return True
    c = masked[i]
    if c in ";:)":
        if c == ":":
            # v0.24.0: the name right after ``begin :`` / ``end :`` is a block
            # LABEL, not the start of a statement.  Without this check
            # `always @(*) begin : proc_s_int_evnt` + `case (r_mode)` was read
            # as the instantiation "proc_s_int_evnt case (…)".
            q = i - 1
            while q >= 0 and masked[q] in _WS:
                q -= 1
            w = q
            while w >= 0 and masked[w] in _IDENT_CHARS:
                w -= 1
            if w < q and masked[w + 1 : q + 1] in ("begin", "end"):
                return False
        return True
    if c not in _IDENT_CHARS:
        return False
    j = i
    while j >= 0 and masked[j] in _IDENT_CHARS:
        j -= 1
    word = masked[j + 1 : i + 1]
    if word in _STMT_PREFIX_WORDS:
        return True
    # Label form: statement after ``begin : label`` / ``end : label`` /
    # ``case_item:`` — the previous token is the label word, the token before
    # that is ':'.
    k = j
    while k >= 0 and masked[k] in _WS:
        k -= 1
    if k >= 0 and masked[k] == ":":
        return True
    return False


def _parse_instance(
    masked: str, type_end: int
) -> Optional[Tuple[str, int]]:
    """Try to parse ``[#(...)] INST [range] (`` after a TYPE identifier.

    Returns ``(instance_name, open_paren_index)`` or ``None``.
    """
    n = len(masked)
    i = type_end
    while i < n and masked[i] in _WS:
        i += 1
    if i < n and masked[i] == "#":
        j = i + 1
        while j < n and masked[j] in _WS:
            j += 1
        if j >= n or masked[j] != "(":
            return None
        close = _match_pair(masked, j, "(", ")")
        if close is None:
            return None
        i = close + 1
        while i < n and masked[i] in _WS:
            i += 1
    m = _IDENT_RE.match(masked, i)
    if m is None:
        return None
    inst = m.group(0)
    if inst in _EXCLUDED:
        return None
    i = m.end()
    while i < n and masked[i] in _WS:
        i += 1
    # Optional instance array range(s): ``[3:0]`` / ``[3:0][1:0]``.
    while i < n and masked[i] == "[":
        close = _match_pair(masked, i, "[", "]")
        if close is None:
            return None
        i = close + 1
        while i < n and masked[i] in _WS:
            i += 1
    if i < n and masked[i] == "(":
        return inst, i
    return None


def _collect_nonmodule_types(masked: str) -> set:
    """Names declared as interface/class/package/program/... in one file."""
    out = set()
    for m in _NONMODULE_DEF_RE.finditer(masked):
        name = m.group(2)
        if name and name not in _EXCLUDED:
            out.add(name)
    return out


def _scan_file(
    path: str, text: str, defines: Optional[set] = None, overrides: Optional[dict] = None,
    include_cb=None
) -> Tuple[Dict[str, dict], List[str], List[Tuple[str, dict]], List[str]]:
    """Parse one source file.

    Returns ``(defs, nonmodule_names, sites, module_order)`` where ``defs``
    maps name -> {"file", "line"}, ``sites`` is a list of
    ``(module_type, site_dict)``, and ``module_order`` lists defined module
    names in first-definition order.

    v0.24.0: *defines* is the (shared, mutable) macro set used to evaluate
    `ifdef blocks; *overrides* are the parameter overrides collected from all
    instantiation sites (used for constant generate-if evaluation).
    """
    if defines is None:
        defines = set()
    masked = _mask_source(text, defines, include_cb)
    starts = _line_starts(masked)

    defs: Dict[str, dict] = {}
    module_order: List[str] = []
    def_list: List[Tuple[str, int]] = []
    for dm in _MODULE_DEF_RE.finditer(masked):
        name = dm.group(1)
        def_list.append((name, dm.start()))
        if name not in defs:
            defs[name] = {"file": path, "line": _line_of(starts, dm.start())}
            module_order.append(name)
    nonmodules = _collect_nonmodule_types(masked)
    nonmodules -= set(defs)  # a real module definition wins

    body_starts, spans = _module_spans(masked, def_list)

    # v0.24.0: evaluate constant generate-if conditions (module parameters) and
    # blank inactive branches before scanning for instantiations.
    if def_list:
        _chars = list(masked)
        try:
            _blank_inactive_generate(_chars, masked, def_list, overrides)
        except Exception:
            pass
        masked = "".join(_chars)

    sites: List[Tuple[str, dict]] = []
    n = len(masked)
    pos = 0
    while True:
        m = _IDENT_RE.search(masked, pos)
        if m is None:
            break
        s = m.start()
        typ = m.group(0)
        pos = m.end()
        if s > 0:
            prev = masked[s - 1]
            if prev in _IDENT_CHARS or prev == "'":
                continue
        if typ in _EXCLUDED or typ in nonmodules:
            continue
        # Cheap pre-filter: TYPE must be followed by optional blanks and then
        # either ``#`` (parameter override) or an identifier (instance name).
        j = m.end()
        while j < n and masked[j] in _WS:
            j += 1
        if j >= n or (masked[j] != "#" and masked[j] not in _IDENT_START):
            continue
        parsed = _parse_instance(masked, m.end())
        if parsed is None:
            continue
        inst, open_paren = parsed
        if not _stmt_context_ok(masked, s):
            continue
        site = {
            "file": path,
            "line": _line_of(starts, s),
            "parent_module": _parent_module(spans, body_starts, s),
            "instance": inst,
        }
        sites.append((typ, site))
        pos = open_paren + 1

    return defs, sorted(nonmodules), sites, module_order


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def _empty_result(top: Optional[str] = None, note: Optional[str] = None) -> dict:
    notes = [note] if note else []
    return {
        "ok": True,
        "top": {"name": top, "defined": False, "file": None, "line": None},
        "missing_top": bool(top),
        "missing": [],
        "defined_modules": {},
        "instance_count": 0,
        "notes": notes,
    }


def analyze_sources(files, top=None, hierarchy=None, defines=None):
    """Detect instantiated modules that have no definition in loaded sources.

    Parameters
    ----------
    files:
        ``dict`` mapping display path -> source text (``str``; bytes are
        decoded with UTF-8 replacement).  Paths are only used as labels.
    top:
        Optional top module name (project config / run.json).
    hierarchy:
        Optional ``indexer.SourceIndex.hierarchy_payload()``-like dict with
        ``"instances"`` (each ``{"path", "module", "parent", "def": {file,
        line, col}|None}``) and ``"module_defs"`` (name -> {file, line, col}).
    defines:
        v0.24.0: optional list of macros known to be defined by the run
        (run.json ``defines``: "NAME", "NAME=VALUE", "-DNAME", …).  Used to
        evaluate `ifdef / `ifndef / `elsif / `else blocks; macros ``define``d in
        the active regions of the loaded sources are added automatically in
        file order.  Unused/undefined conditionals (`ifdef FAKE_FLASH_MODEL)
        are skipped like the compiler would.

    Returns
    -------
    dict
        ``{"ok", "top": {"name", "defined", "file", "line"}, "missing_top",
        "missing": [{"module", "instances", "sites", "from_hierarchy",
        "in_sources"}], "defined_modules": {name: {"file", "line"}},
        "instance_count", "notes"}``.  ``missing`` is sorted by module name;
        ``sites`` holds textual sites and ``instances`` holds hierarchy paths
        (empty when no hierarchy was supplied).  Never raises on malformed
        input.
    """
    top_name: Optional[str] = None
    if isinstance(top, str):
        top_name = top.strip() or None
    elif top is not None:
        try:
            top_name = str(top).strip() or None
        except Exception:
            top_name = None

    try:
        return _analyze(files, top_name, hierarchy, defines)
    except Exception as exc:  # pragma: no cover - defensive last resort
        return {
            "ok": False,
            "top": {"name": top_name, "defined": False, "file": None, "line": None},
            "missing_top": bool(top_name),
            "missing": [],
            "defined_modules": {},
            "instance_count": 0,
            "notes": ["internal error: %s" % (exc,)],
        }


def _analyze(files, top_name: Optional[str], hierarchy, defines=None) -> dict:
    # ---- normalize sources -------------------------------------------------
    if isinstance(files, dict):
        items = list(files.items())
    else:
        try:
            items = list(dict(files or {}).items())
        except Exception:
            items = []
    texts: Dict[str, str] = {}
    for path, value in items:
        key = path if isinstance(path, str) else _as_text(path)
        texts[key] = _as_text(value)

    # ---- v0.24.0 conditional-compilation context ---------------------------
    # Macros: run config defines + `define seen in active source regions (in
    # file order).  Parameter overrides are collected from all instantiation
    # sites up front so a module's generate-if can use them even when the
    # overriding file is scanned later.
    base_defines = _normalize_defines(defines)

    def _inc_resolver(name: str):
        """Resolve an `include "x.v" to the loaded source text (basename / suffix match)."""
        n = (name or "").replace("\\", "/").strip()
        if not n:
            return None
        if n in texts:
            return texts[n]
        tail = "/" + n
        for k, v in texts.items():
            if k.replace("\\", "/").endswith(tail):
                return v
        base = n.rsplit("/", 1)[-1]
        for k, v in texts.items():
            if k.replace("\\", "/").rsplit("/", 1)[-1] == base:
                return v
        return None

    _pre_defines = set(base_defines)
    _overrides: Dict[str, Dict[str, set]] = {}
    for _p, _t in texts.items():
        try:
            _m = _mask_source(_t, _pre_defines, _inc_resolver)
            _collect_param_overrides(_m, _overrides)
        except Exception:
            pass
    scan_defines = set(base_defines)

    # ---- textual pass ------------------------------------------------------
    defined: Dict[str, dict] = {}
    sites_by_module: Dict[str, List[dict]] = {}
    all_sites: List[Tuple[str, dict]] = []
    nonmodule_types: set = set()
    for path, text in texts.items():
        defs, nonmods, sites, module_order = _scan_file(path, text, scan_defines, _overrides, _inc_resolver)
        for name in module_order:
            if name not in defined:
                defined[name] = defs[name]
        nonmodule_types.update(nonmods)
        for mod, site in sites:
            all_sites.append((mod, site))
            sites_by_module.setdefault(mod, []).append(site)
    nonmodule_types -= set(defined)
    # Interface/class/... names may be declared in a *different* file from
    # the one that instances them, so drop those candidates after the global
    # set of non-module type names is known.
    if nonmodule_types:
        filtered_sites: List[Tuple[str, dict]] = []
        filtered_by_module: Dict[str, List[dict]] = {}
        for mod, site in all_sites:
            if mod in nonmodule_types:
                continue
            filtered_sites.append((mod, site))
            filtered_by_module.setdefault(mod, []).append(site)
        all_sites = filtered_sites
        sites_by_module = filtered_by_module

    # ---- hierarchy normalization ------------------------------------------
    hier = hierarchy if isinstance(hierarchy, dict) else {}
    raw_insts = hier.get("instances")
    if not isinstance(raw_insts, list):
        raw_insts = []
    raw_defs = hier.get("module_defs")
    if not isinstance(raw_defs, dict):
        raw_defs = {}

    h_entries: List[dict] = []
    h_by_path: Dict[str, dict] = {}
    for it in raw_insts:
        if not isinstance(it, dict):
            continue
        mod = it.get("module")
        if not isinstance(mod, str) or not mod or not _IDENT_FULL_RE.match(mod):
            continue
        if mod in nonmodule_types:
            continue
        path = it.get("path")
        if not isinstance(path, str) or not path:
            continue
        if path in h_by_path:
            continue
        parent = it.get("parent")
        if not isinstance(parent, str) or not parent:
            parent = None
        d = it.get("def")
        def_file: Optional[str] = None
        def_line: Optional[int] = None
        if isinstance(d, dict):
            f, ln = d.get("file"), d.get("line")
            if f is not None and isinstance(ln, int) and not isinstance(ln, bool):
                def_file, def_line = _as_text(f), int(ln)
        hfile = it.get("file")
        hline = it.get("line")
        if not (isinstance(hfile, str) and isinstance(hline, int) and not isinstance(hline, bool)):
            hfile, hline = None, None
        ent = {
            "module": mod,
            "path": path,
            "parent": parent,
            "leaf": path.rsplit(".", 1)[-1],
            "def_file": def_file,
            "def_line": def_line,
            "hfile": hfile,
            "hline": hline,
        }
        h_entries.append(ent)
        h_by_path[path] = ent

    # Definitions reported by the hierarchy (module_defs + instance `def`)
    # count as definition evidence when the loaded text did not define them.
    for name, d in raw_defs.items():
        if not isinstance(name, str) or not name or name in defined:
            continue
        if name in nonmodule_types or not _IDENT_FULL_RE.match(name):
            continue
        if isinstance(d, dict):
            f, ln = d.get("file"), d.get("line")
            if f is not None and isinstance(ln, int) and not isinstance(ln, bool):
                defined[name] = {"file": _as_text(f), "line": int(ln)}
    for ent in h_entries:
        if ent["def_file"] is not None and ent["module"] not in defined:
            defined[ent["module"]] = {
                "file": ent["def_file"],
                "line": ent["def_line"],
            }

    # ---- hierarchy instances with def=None -> missing ----------------------
    hier_missing: Dict[str, List[dict]] = {}
    seen_hier_paths: set = set()

    def _find_text_site(mod: str, leaf: str, parent_mod: Optional[str]) -> Optional[dict]:
        candidates = sites_by_module.get(mod) or []
        for st in candidates:
            if st["instance"] == leaf and (parent_mod is None or st["parent_module"] == parent_mod):
                return st
        for st in candidates:
            if st["instance"] == leaf:
                return st
        return None

    unmatched_hierarchy: List[dict] = []
    for ent in h_entries:
        mod = ent["module"]
        if (mod, ent["path"]) in seen_hier_paths:
            continue
        seen_hier_paths.add((mod, ent["path"]))
        parent_mod: Optional[str] = None
        if ent["parent"] is not None:
            pe = h_by_path.get(ent["parent"])
            if pe is not None:
                parent_mod = pe["module"]
        match_site = _find_text_site(mod, ent["leaf"], parent_mod)
        if parent_mod is None and match_site is not None:
            parent_mod = match_site["parent_module"]
        if match_site is None:
            unmatched_hierarchy.append(ent)
        if ent["def_file"] is not None:
            continue
        file = ent["hfile"]
        line = ent["hline"]
        if file is None and match_site is not None:
            file = match_site["file"]
            line = match_site["line"]
        inst_entry = {
            "path": ent["path"],
            "parent_module": parent_mod,
            "file": file,
            "line": line,
        }
        hier_missing.setdefault(mod, []).append(inst_entry)

    # Hierarchy nodes that are real instantiations (have a parent) but have no
    # textual site were still "found" and count towards instance_count.  A
    # hierarchy root only counts when it is itself a missing module.
    extra_hierarchy_instances = sum(
        1
        for ent in unmatched_hierarchy
        if ent["parent"] is not None or ent["module"] in hier_missing
    )

    # ---- assemble missing --------------------------------------------------
    instantiated = set(sites_by_module) | set(hier_missing)
    missing_modules = sorted(instantiated - set(defined))
    missing: List[dict] = []
    notes: List[str] = []

    has_sources = bool(texts) and any(t for t in texts.values())
    if not has_sources:
        notes.append("no source files")
    if top_name is None:
        notes.append("top 未指定")

    for mod in missing_modules:
        sites = list(sites_by_module.get(mod, []))
        instances = list(hier_missing.get(mod, []))
        missing.append(
            {
                "module": mod,
                "instances": instances,
                "sites": sites,
                "from_hierarchy": bool(instances),
                "in_sources": False,
            }
        )
        if not sites and instances:
            notes.append("实例 %s 在层级中存在但未找到源码" % (mod,))

    if top_name is None:
        top_obj = {"name": None, "defined": False, "file": None, "line": None}
        missing_top = False
    else:
        td = defined.get(top_name)
        top_obj = {
            "name": top_name,
            "defined": td is not None,
            "file": td["file"] if td is not None else None,
            "line": td["line"] if td is not None else None,
        }
        missing_top = td is None
        if missing_top:
            notes.append("top %s 未找到源码定义" % (top_name,))

    return {
        "ok": True,
        "top": top_obj,
        "missing_top": missing_top,
        "missing": missing,
        "defined_modules": defined,
        "instance_count": len(all_sites) + extra_hierarchy_instances,
        "notes": notes,
    }
