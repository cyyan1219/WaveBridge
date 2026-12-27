"""v0.29.0 — real signal tracing ("信号追踪"): where was this signal last assigned?

The old v0.9/v0.10 trace matched *every occurrence of the same identifier* in
all files and scored each assignment by evaluating its RHS/guards at the cursor
tick.  That reads like "search same-named signals", and it breaks for the most
common RTL patterns:

* ``wire x = expr;`` declaration initialisers were not assignments at all;
* assignments in another module that happens to use the same identifier were
  mixed together (no module scope);
* a signal that is an **output port** of a sub-instance had no assignment in
  its own module (``owner_file`` filtering dropped the driver);
* a signal that is an **input port** is driven by the parent's instantiation
  connection — tracing must walk up the hierarchy;
* an internal wire driven by a child instance's output port was not followed
  down into the child.

This module implements a Verdi-style *backward driver trace*:

1. Locate the waveform signal at the clicked source location (or the token's
   own module when it is not in the dump).
2. Find the **most recent value change at or before cursor A** (or, without a
   waveform / no change yet, fall back to the first assignment in source).
3. Find the **driver module**: input port → walk to the parent's connection
   (repeat across hierarchy); output port / internal signal → assignments in
   that module; if none, look for a child instance output connected to it and
   descend.
4. Collect the module-scoped assignment sites (procedural blocking/non-blocking,
   continuous ``assign``, declaration initialisers, if/else-if/case guards).
5. Replay the guards and RHS with the waveform values at the change tick and
   pick the statement that actually executed: for an if/else-if chain only the
   taken branch; for sequential blocking assignments the last active one wins.
6. Return the best origin (file:line:col) plus every candidate with its
   evaluation detail, and the port / instance hops of the trace chain.

The result dict keeps the v0.9 ``/api/trace-data`` shape (``signals``,
``origins``, ``best``, ``tick`` …) so the existing sheet rendering keeps
working, and adds ``chain``, ``static``, ``notes`` and per-origin
``executed``/``active``/``match`` flags.
"""
from __future__ import annotations

import os
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .datatrace import EvalError, _bits_to_int, _fit, eval_expr

# ---------------------------------------------------------------------------
# pyslang syntax helpers
# ---------------------------------------------------------------------------

_FILE_CACHE: Dict[Tuple[str, int, int], dict] = {}
_FILE_CACHE_LOCK = threading.Lock()
_FILE_CACHE_MAX = 600

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_SIMPLE_LHS_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_$]*)\s*(?:(\[[^\]]+\])\s*)?$")
_SIMPLE_REF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)*$")

_PARAM_RE = re.compile(
    r"\b(?:parameter|localparam)\b(?:\s+(?:integer|int|logic|bit|signed|unsigned|type|\[[^\]]+\]))*"
    r"\s*(?:\[[^\]]+\]\s*)?([A-Za-z_][A-Za-z0-9_$]*)\s*=\s*([^,;\)]+)"
)


def _kind(n) -> str:
    try:
        return str(n.kind).split(".")[-1]
    except Exception:
        return ""


def _is_node(n) -> bool:
    try:
        import pyslang as ps

        return isinstance(n, ps.syntax.SyntaxNode)
    except Exception:
        return False


def _strip_comments(s: str) -> str:
    s = re.sub(r"/\*.*?\*/", " ", s or "", flags=re.S)
    s = re.sub(r"//[^\n]*", " ", s)
    return s


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", _strip_comments(s)).strip()


def _raw(node) -> str:
    try:
        return str(node)
    except Exception:
        return ""


def _tok_text(tok) -> str:
    if tok is None:
        return ""
    for attr in ("valueText", "value"):
        try:
            v = getattr(tok, attr)
            if isinstance(v, str) and v.strip():
                return v.strip()
            if not isinstance(v, str) and v is not None:
                return str(v).strip()
        except Exception:
            pass
    try:
        return _clean(str(tok))
    except Exception:
        return ""


class _FileCtx:
    """Per-file position helpers (1-based line, 0-based UTF-8 char column)."""

    def __init__(self, path: str, text: str, sm):
        self.path = path
        self.text = text
        self.lines = text.split("\n")
        self.sm = sm

    def _char_col(self, line: int, byte_col: int) -> int:
        ln = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        c = max(0, byte_col)
        if c and not ln.isascii():
            try:
                c = len(ln.encode("utf-8")[:c].decode("utf-8", errors="replace"))
            except Exception:
                pass
        return c

    def loc(self, pos) -> Tuple[int, int]:
        """(line1, col0) from a SourceLocation, byte offset int, or SyntaxNode."""
        try:
            if hasattr(pos, "sourceRange"):
                pos = pos.sourceRange.start
            if hasattr(pos, "offset"):
                pos = pos.offset
            if isinstance(pos, int):
                for attr in ("getLineNumber", "getColumnNumber"):
                    pass
                # offset → line/col through the SourceManager
                off = pos
                lo, hi = 1, len(self.lines)
                # binary search on line start offsets is overkill; SourceManager
                # can map a SourceLocation but an int offset needs offset→loc.
                # pyslang SourceLocation has no public fromOffset; fall back to
                # cumulative counting (files here are ≤ several thousand lines).
                acc = 0
                for i, ln in enumerate(self.lines, 1):
                    nxt = acc + len(ln) + 1
                    if off < nxt:
                        return i, off - acc
                    acc = nxt
                return len(self.lines), 0
            line = int(self.sm.getLineNumber(pos))
            bcol = int(self.sm.getColumnNumber(pos)) - 1
            return line, self._char_col(line, bcol)
        except Exception:
            return 0, 0

    def name_col(self, line: int, col: int, name: str) -> int:
        """Adjust a start column to the identifier name on that line."""
        if not name or line < 1 or line > len(self.lines):
            return col
        ln = self.lines[line - 1]
        if ln[col:col + len(name)] == name:
            return col
        m = re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", ln[col:])
        if m:
            return col + m.start()
        m = re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", ln)
        if m:
            return m.start()
        return col


def _direction(s) -> str:
    t = str(s or "").lower()
    if "inout" in t:
        return "inout"
    if "output" in t or t.endswith("out"):
        return "output"
    if "input" in t or t.endswith("in"):
        return "input"
    return "unknown"


def _params_in(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for m in _PARAM_RE.finditer(text or ""):
        nm = m.group(1)
        val = m.group(2).strip()
        if nm and val and nm not in out:
            out[nm] = val
    return out


def _find_declarators(node, out: List[Any], depth: int = 0) -> None:
    """Collect Declarator descendants of a declaration node (bounded depth)."""
    if depth > 6:
        return
    for c in node:
        if not _is_node(c):
            continue
        k = _kind(c)
        if k in ("Declarator", "VariableDeclarator", "PortDeclarator"):
            out.append(c)
        elif k.endswith("Declarator"):
            out.append(c)
        else:
            _find_declarators(c, out, depth + 1)


# ---------------------------------------------------------------------------
# syntax → design model
# ---------------------------------------------------------------------------

_PP_DEF_RE = re.compile(r"^\s*`define\s+([A-Za-z_][A-Za-z0-9_$]*)")
_PP_UNDEF_RE = re.compile(r"^\s*`undef\s+([A-Za-z_][A-Za-z0-9_$]*)")
_PP_INC_RE = re.compile(r'^\s*`include\s+"([^"]+)"')
_PP_IF_RE = re.compile(r"^\s*`(ifdef|ifndef|elsif|else|endif)\b\s*([A-Za-z_][A-Za-z0-9_$]*)?")


def _norm_define_names(defines) -> set:
    out = set()
    for d in (defines or []):
        t = str(d).strip()
        for pre in ("-D", "+define+", "+define"):
            if t.startswith(pre):
                t = t[len(pre):]
        t = t.split("=", 1)[0].strip()
        if re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", t):
            out.add(t)
    return out


def _collect_include_defines(text: str, base_dir: str, incdirs, defined: set, depth: int = 0) -> None:
    """Collect `define names from `include'd headers (recursive, depth ≤ 4)."""
    if depth > 4:
        return
    for l in text.split("\n"):
        m = _PP_INC_RE.match(l)
        if not m:
            continue
        inc = m.group(1).replace("\\", "/")
        cands = [os.path.join(base_dir, inc)] + [os.path.join(d, inc) for d in (incdirs or [])]
        for cand in cands:
            try:
                if not os.path.isfile(cand):
                    continue
                with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                    sub = fh.read()
            except OSError:
                continue
            for sl in sub.split("\n"):
                dm = _PP_DEF_RE.match(sl)
                if dm:
                    defined.add(dm.group(1))
            _collect_include_defines(sub, os.path.dirname(cand), incdirs, defined, depth + 1)
            break


def preprocess_text(path: str, text: str, defines=None, incdirs=None) -> str:
    """Line-preserving `` `ifdef / `ifndef / `elsif / `else / `endif `` filter.

    v0.31.0: the standalone file parser used to hand raw text to pyslang, so
    every `` `ifdef `` whose macro came from an included ``defines.v`` was
    treated as undefined — instances / assignments inside those branches were
    silently missing (E203: 62 ifdefs in e203_biu.v alone, e.g. the
    ``sirv_gnrl_dffr dtcm_active_dffr`` instance in e203_clk_ctrl.v).  We now
    collect macros from run defines + `include'd headers and blank the
    inactive lines — line numbers and columns of active lines stay identical,
    so source jumps remain exact.
    """
    if "`" not in text:
        return text
    defined = _norm_define_names(defines)
    try:
        _collect_include_defines(text, os.path.dirname(path) or ".", incdirs, defined)
    except Exception:
        pass
    lines = text.split("\n")
    out: List[str] = []
    # each frame: [parent_active, any_branch_taken, this_branch_active]
    stack: List[list] = []
    active = True
    for l in lines:
        m = _PP_IF_RE.match(l)
        if m:
            kw, name = m.group(1), (m.group(2) or "")
            if kw == "ifdef":
                cond = name in defined
                stack.append([active, cond, active and cond])
                active = active and cond
            elif kw == "ifndef":
                cond = name not in defined
                stack.append([active, cond, active and cond])
                active = active and cond
            elif kw == "elsif":
                if stack:
                    fr = stack[-1]
                    cond = (name in defined) if name else False
                    newact = fr[0] and (not fr[1]) and cond
                    fr[1] = fr[1] or cond
                    fr[2] = newact
                    active = newact
            elif kw == "else":
                if stack:
                    fr = stack[-1]
                    newact = fr[0] and not fr[1]
                    fr[1] = True
                    fr[2] = newact
                    active = newact
            elif kw == "endif":
                if stack:
                    active = stack.pop()[0]
            out.append("")
            continue
        if not active:
            out.append("")
            continue
        dm = _PP_DEF_RE.match(l)
        if dm:
            defined.add(dm.group(1))
        um = _PP_UNDEF_RE.match(l)
        if um:
            defined.discard(um.group(1))
        out.append(l)
    return "\n".join(out)


def parse_file_model(path: str, text: str, defines=None, incdirs=None) -> dict:
    """Parse one source file into modules / ports / instances / assignments."""
    # v0.31.0: apply the compile context (ifdef/ifndef/include) first — line
    # numbers of the active code are preserved.
    try:
        text = preprocess_text(path, text, defines, incdirs)
    except Exception:
        pass
    try:
        import pyslang as ps
    except Exception:
        return {"file": path, "modules": [], "error": "pyslang unavailable"}
    try:
        tree = ps.syntax.SyntaxTree.fromText(text, path)
    except Exception as e:  # noqa: BLE001
        return {"file": path, "modules": [], "error": f"{type(e).__name__}: {e}"}
    sm = tree.sourceManager
    ctx = _FileCtx(path, text, sm)
    lines = ctx.lines
    modules: List[dict] = []

    def walk_modules(node):
        if _is_node(node) and _kind(node) == "ModuleDeclaration":
            m = _parse_module(node, ctx)
            if m is not None:
                modules.append(m)
            return
        for c in node:
            if not _is_node(c):
                continue
            k = _kind(c)
            if k == "ModuleDeclaration":
                m = _parse_module(c, ctx)
                if m is not None:
                    modules.append(m)
                # nested modules are rare; don't recurse into the body again
            else:
                walk_modules(c)

    def _parse_module(mod_node, ctx: _FileCtx) -> Optional[dict]:
        hdr = getattr(mod_node, "header", None)
        name_tok = getattr(hdr, "name", None)
        name = _tok_text(name_tok)
        if not name:
            m = re.search(r"\bmodule\s+(?:automatic\s+|static\s+)?([A-Za-z_][\w$]*)", _raw(hdr)[:400])
            if not m:
                return None
            name = m.group(1)
        try:
            nloc = name_tok.location if name_tok is not None and hasattr(name_tok, "location") else None
        except Exception:
            nloc = None
        if nloc is not None:
            try:
                nline = int(sm.getLineNumber(nloc))
                ncol = ctx.name_col(nline, ctx._char_col(nline, int(sm.getColumnNumber(nloc)) - 1), name)
            except Exception:
                nline, ncol = ctx.loc(mod_node)
                ncol = ctx.name_col(nline, ncol, name)
        else:
            nline, ncol0 = ctx.loc(mod_node)
            ncol = ctx.name_col(nline, ncol0, name)
        try:
            sline, _ = ctx.loc(mod_node.sourceRange.start)
            eline, _ = ctx.loc(mod_node.sourceRange.end)
        except Exception:
            sline, eline = nline, nline
        mod = {
            "name": name, "file": path, "line": nline, "col": ncol, "end_col": ncol + len(name),
            "start_line": sline, "end_line": max(sline, eline),
            "ports": {}, "port_order": [], "assigns": [], "assigns_by_name": {},
            "decls": {}, "instances": [], "params": {},
        }
        try:
            mod_text = "\n".join(lines[max(0, sline - 1): max(sline, eline)])
            mod["params"] = _params_in(mod_text)
        except Exception:
            pass

        # ---- ports from the module header (ANSI style) -------------------
        ports_node = None
        try:
            ports_node = getattr(hdr, "ports", None)
        except Exception:
            ports_node = None
        pnodes: List[Any] = []
        if ports_node is not None:
            if _is_node(ports_node):
                pnodes = [c for c in ports_node if _is_node(c)]
            elif isinstance(ports_node, (list, tuple)):
                for x in ports_node:
                    if _is_node(x):
                        pnodes.extend([c for c in x if _is_node(c)])
        for p in pnodes:
            pk = _kind(p)
            decl = getattr(p, "declarator", None)
            ptok = getattr(decl, "name", None) if decl is not None else None
            pname = _tok_text(ptok)
            if not pname:
                # e.g. non-ANSI PortList: plain identifier
                pname = _clean(_raw(p))
                if not _IDENT_RE.match(pname):
                    continue
            ph = getattr(p, "header", None)
            d = _direction(getattr(ph, "direction", None)) if ph is not None else "unknown"
            try:
                ploc = ptok.location if ptok is not None else p.sourceRange.start
                pline = int(sm.getLineNumber(ploc))
                pcol = ctx.name_col(pline, ctx._char_col(pline, int(sm.getColumnNumber(ploc)) - 1), pname)
            except Exception:
                pline, pcol = nline, 0
            if pname not in mod["ports"]:
                mod["ports"][pname] = {"name": pname, "dir": d, "line": pline, "col": pcol,
                                       "end_col": pcol + len(pname)}
                mod["port_order"].append(pname)

        # ---- walk the body ------------------------------------------------
        st = {"proc": 0, "block": None, "conds": [], "cont": 0}

        def add_origin_assign(lhs_name: str, select: Optional[str], op: str, kind: str,
                              rhs: str, node, loc_node, delay: bool = False) -> None:
            try:
                line, col0 = ctx.loc(loc_node)
            except Exception:
                line, col0 = 0, 0
            col = ctx.name_col(line, col0, lhs_name)
            line_text = lines[line - 1].strip() if 0 < line <= len(lines) else ""
            try:
                stmt = _clean(_raw(node))
            except Exception:
                stmt = rhs
            stmt = stmt.rstrip(";").strip()
            blk = st.get("block")
            async_reset = False
            if blk and blk.get("async_resets"):
                ctexts = " ".join(str(c.get("text") or "") for c in st.get("conds", []))
                for _rn in blk["async_resets"]:
                    if re.search(r"(?<![\w$])" + re.escape(_rn) + r"(?![\w$])", ctexts):
                        async_reset = True
                        break
            a = {
                "name": lhs_name, "lhs": lhs_name + (select or ""), "rhs": rhs or "", "op": op,
                "kind": kind, "file": path, "module": name, "line": line, "col": col,
                "end_col": col + len(lhs_name), "line_text": line_text, "stmt_text": stmt,
                "select": select, "concat": select == "concat",
                "block": dict(blk) if blk else None,
                "conds": [dict(c) for c in st.get("conds", [])],
                "continuous": bool(st.get("cont")),
                "order": len(mod["assigns"]),
                "delay": bool(delay),
                "async_reset": bool(async_reset),
            }
            mod["assigns"].append(a)
            mod["assigns_by_name"].setdefault(lhs_name, []).append(a)

        def add_assign(node, kind: str) -> None:
            left = getattr(node, "left", None)
            right = getattr(node, "right", None)
            lhs = _clean(_raw(left)) if left is not None else ""
            rhs = _clean(_raw(right)) if right is not None else ""
            if not rhs:
                return
            # v0.30.0: strip intra-assignment timing controls (#1 dnxt / @(...))
            # so the RHS can still be evaluated; a delay is recorded and lowers
            # the confidence (the change may land at a later tick).
            delay = False
            m_dly = re.match(r"^#\s*(?:\([^)]*\)|[^\s]+)\s+(.+)$", rhs, flags=re.S)
            if m_dly and m_dly.group(1).strip():
                rhs = m_dly.group(1).strip()
                delay = True
            else:
                m_ev = re.match(r"^@\s*(?:\([^)]*\)|\*)\s*(.+)$", rhs, flags=re.S)
                if m_ev and m_ev.group(1).strip():
                    rhs = m_ev.group(1).strip()
                    delay = True
            op = "<=" if kind == "nonblocking" else "="
            try:
                ot = getattr(node, "operatorToken", None)
                if ot is not None:
                    op = _token_text_clean(ot) or op
            except Exception:
                pass
            m = _SIMPLE_LHS_RE.match(lhs)
            if m:
                add_origin_assign(m.group(1), (m.group(2) or None), op, kind, rhs, node, left, delay)
                return
            if lhs.startswith("{") and lhs.endswith("}"):
                # concatenation LHS: {a, b} <= expr — every plain identifier is driven
                inner = lhs[1:-1]
                names = []
                for part in inner.split(","):
                    part = part.strip()
                    if _IDENT_RE.match(part):
                        names.append(part)
                for nm in names:
                    add_origin_assign(nm, "concat", op, kind, rhs, node, left, delay)
                return
            # bit/part select with a simple base: q[3:0] <= ...  → name q, select [3:0]
            m2 = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)\s*(\[[^\]]+\])$", lhs)
            if m2:
                add_origin_assign(m2.group(1), m2.group(2), op, kind, rhs, node, left, delay)

        def add_declaration(node) -> None:
            ds: List[Any] = []
            _find_declarators(node, ds)
            for d in ds:
                tok = getattr(d, "name", None)
                dname = _tok_text(tok)
                if not dname or not _IDENT_RE.match(dname):
                    continue
                init = getattr(d, "initializer", None)
                try:
                    iline, icol0 = ctx.loc(tok.location) if tok is not None and hasattr(tok, "location") else ctx.loc(d)
                except Exception:
                    iline, icol0 = ctx.loc(d)
                icol = ctx.name_col(iline, icol0, dname)
                if dname not in mod["decls"]:
                    mod["decls"][dname] = {"name": dname, "line": iline, "col": icol,
                                           "end_col": icol + len(dname), "file": path,
                                           "line_text": lines[iline - 1].strip() if 0 < iline <= len(lines) else ""}
                if init is not None:
                    rhs = _clean(_raw(init))
                    rhs = re.sub(r"^\s*=\s*", "", rhs)
                    if rhs:
                        _loc_arg = getattr(tok, "location", None) if tok is not None else None
                        if _loc_arg is None:
                            _loc_arg = d
                        add_origin_assign(dname, None, "=", "decl", rhs, d, _loc_arg)

        def walk(node) -> None:
            if not _is_node(node):
                return
            k = _kind(node)
            if k in ("ModuleDeclaration", "FunctionDeclaration", "TaskDeclaration", "ClassDeclaration"):
                return
            if k in ("AlwaysBlock", "AlwaysCombBlock", "AlwaysLatchBlock", "AlwaysFFBlock"):
                try:
                    hline, _ = ctx.loc(node)
                except Exception:
                    hline = 0
                header = lines[hline - 1].strip() if 0 < hline <= len(lines) else "always"
                header = re.sub(r"\s*begin\s*$", "", header).strip()
                clocked = bool(re.search(r"\b(posedge|negedge)\b", header)) or ("FF" in k)
                edges = re.findall(r"\b(posedge|negedge)\s+([A-Za-z_][A-Za-z0-9_$]*)", header)
                async_resets = [nm for _edge, nm in edges[1:]] if len(edges) > 1 else []
                old = (st["block"], st["conds"], st["proc"])
                st["block"] = {"header": header, "line": hline, "clocked": clocked,
                               "async_resets": async_resets}
                st["conds"] = []
                st["proc"] += 1
                for c in node:
                    if _is_node(c):
                        walk(c)
                st["block"], st["conds"], st["proc"] = old
                return
            if k in ("InitialBlock", "FinalBlock"):
                try:
                    hline, _ = ctx.loc(node)
                except Exception:
                    hline = 0
                old = (st["block"], st["conds"], st["proc"])
                st["block"] = {"header": "initial" if k == "InitialBlock" else "final", "line": hline, "clocked": False}
                st["conds"] = []
                st["proc"] += 1
                for c in node:
                    if _is_node(c):
                        walk(c)
                st["block"], st["conds"], st["proc"] = old
                return
            if k == "ContinuousAssign":
                st["cont"] += 1
                for c in node:
                    if _is_node(c):
                        walk(c)
                st["cont"] -= 1
                return
            if k == "ConditionalStatement":
                if st["proc"]:
                    kids = [c for c in node if _is_node(c)]
                    pred = None
                    try:
                        pred = _clean(_raw(node.predicate))
                    except Exception:
                        pred = None
                    then_node = kids[1] if len(kids) > 1 else None
                    else_node = kids[2] if len(kids) > 2 else None
                    prev_len = len(st["conds"])
                    if then_node is not None:
                        if pred:
                            st["conds"].append({"text": pred, "negate": False, "line": _safe_line(ctx, node)})
                        walk(then_node)
                        del st["conds"][prev_len:]
                    if else_node is not None:
                        if pred:
                            st["conds"].append({"text": pred, "negate": True, "line": _safe_line(ctx, node)})
                        walk(else_node)
                        del st["conds"][prev_len:]
                    return
                for c in node:
                    if _is_node(c):
                        walk(c)
                return
            if k == "CaseStatement":
                if st["proc"]:
                    try:
                        case_expr = _clean(_raw(node.expr))
                    except Exception:
                        case_expr = ""
                    try:
                        kw = _token_text_clean(getattr(node, "caseKeyword", None))
                    except Exception:
                        kw = "case"
                    wildcard = kw in ("casez", "casex")
                    items = list(getattr(node, "items", []) or [])
                    # v0.30.0: collect every explicit item first so a `default`
                    # excludes ALL explicit values (not only those written before
                    # it); casez/casex record structured wildcard guards
                    # {case: {expr, pattern, kind}} evaluated 4-state aware.
                    all_exprs: List[str] = []
                    item_exprs: List[List[str]] = []
                    for it in items:
                        ik0 = _kind(it)
                        if "Default" in ik0:
                            item_exprs.append([])
                            continue
                        ex0: List[str] = []
                        try:
                            for e in (getattr(it, "expressions", None) or []):
                                if _is_node(e):
                                    ex0.append(_clean(_raw(e)))
                        except Exception:
                            ex0 = []
                        item_exprs.append(ex0)
                        all_exprs.extend(ex0)
                    prior: List[str] = []
                    handled_any = False
                    for _ii, it in enumerate(items):
                        ik = _kind(it)
                        clause = getattr(it, "clause", None)
                        if "Default" in ik:
                            prev_len = len(st["conds"])
                            if all_exprs and case_expr:
                                # default = NONE of the explicit patterns/values
                                # matched (all items, regardless of textual order)
                                if wildcard:
                                    cond_text = " && ".join("!(%s matches %s)" % (case_expr, e) for e in all_exprs)
                                else:
                                    cond_text = " && ".join("!(%s == %s)" % (case_expr, e) for e in all_exprs)
                                st["conds"].append({
                                    "text": cond_text, "negate": False,
                                    "line": _safe_line(ctx, it),
                                    "case": {"expr": case_expr, "patterns": all_exprs,
                                             "kind": ("casez" if kw == "casez" else "casex" if kw == "casex" else "case"),
                                             "invert": True},
                                })
                            if _is_node(clause):
                                walk(clause)
                            elif isinstance(clause, (list, tuple)):
                                for cc in clause:
                                    if _is_node(cc):
                                        walk(cc)
                            del st["conds"][prev_len:]
                            handled_any = True
                            continue
                        exprs = item_exprs[_ii] if _ii < len(item_exprs) else []
                        prev_len = len(st["conds"])
                        if exprs and case_expr:
                            if wildcard:
                                cond_text = " || ".join("%s matches %s" % (case_expr, e) for e in exprs)
                            else:
                                cond_text = " || ".join("(%s == %s)" % (case_expr, e) for e in exprs)
                            st["conds"].append({
                                "text": cond_text, "negate": False,
                                "line": _safe_line(ctx, it),
                                "case": {"expr": case_expr, "patterns": exprs,
                                         "kind": ("casez" if kw == "casez" else "casex" if kw == "casex" else "case"),
                                         "invert": False},
                            })
                        if _is_node(clause):
                            walk(clause)
                        elif isinstance(clause, (list, tuple)):
                            for cc in clause:
                                if _is_node(cc):
                                    walk(cc)
                        del st["conds"][prev_len:]
                        prior.extend(exprs)
                        handled_any = True
                    return
                for c in node:
                    if _is_node(c):
                        walk(c)
                return
            if k == "AssignmentExpression":
                add_assign(node, "continuous" if st["cont"] else "blocking")
                return
            if k == "NonblockingAssignmentExpression":
                add_assign(node, "nonblocking")
                return
            if k == "HierarchyInstantiation":
                _add_instance(node)
                return
            if k in ("NetDeclaration", "VariableDeclaration", "DataDeclaration", "PortDeclaration",
                     "TypedefDeclaration", "ParameterDeclaration", "LocalparamDeclaration"):
                if k not in ("TypedefDeclaration", "ParameterDeclaration", "LocalparamDeclaration"):
                    try:
                        add_declaration(node)
                        if k == "PortDeclaration" and st["proc"] == 0:
                            # non-ANSI ports: direction + names
                            d = _direction(getattr(node, "direction", None))
                            ds: List[Any] = []
                            _find_declarators(node, ds)
                            for dd in ds:
                                pnm = _tok_text(getattr(dd, "name", None))
                                if pnm and pnm in mod["ports"] and mod["ports"][pnm]["dir"] == "unknown":
                                    mod["ports"][pnm]["dir"] = d
                    except Exception:
                        pass
                return
            # generate blocks / regions / other wrappers: descend
            for c in node:
                if _is_node(c):
                    walk(c)

        def _add_instance(node) -> None:
            try:
                typ = _clean(_raw(getattr(node, "type", "")))
                try:
                    tloc = node.type.sourceRange.start
                    iline, icol0 = ctx.loc(tloc)
                except Exception:
                    iline, icol0 = ctx.loc(node)
                icol = ctx.name_col(iline, icol0, typ)
                ltext = lines[iline - 1].strip() if 0 < iline <= len(lines) else ""
                for hi in (getattr(node, "instances", None) or []):
                    decl = getattr(hi, "decl", None)
                    nm_tok = getattr(decl, "name", None) if decl is not None else None
                    iname = _tok_text(nm_tok)
                    if not iname:
                        continue
                    conns: Dict[str, str] = {}
                    pos: List[str] = []
                    conn_lines: Dict[str, dict] = {}
                    pos_lines: List[dict] = []
                    try:
                        rawconns = list(getattr(hi, "connections", None) or [])
                    except Exception:
                        rawconns = []
                    last_named = None
                    for c in rawconns:
                        if not _is_node(c):
                            continue
                        ck = _kind(c)
                        ex_node = getattr(c, "expr", None)
                        etxt = _clean(_raw(ex_node)) if ex_node is not None else ""
                        # v0.31.0: record WHERE this connection is written
                        # (`.port(expr)` line), so a port-connection origin can
                        # jump to the exact connection line instead of the
                        # instance header line (which looked like a wrong jump).
                        try:
                            cline, ccol0 = ctx.loc(c)
                        except Exception:
                            cline, ccol0 = iline, 0
                        cline_text = lines[cline - 1].strip() if 0 < cline <= len(lines) else ""
                        if "Named" in ck:
                            pn = _tok_text(getattr(c, "name", None))
                            if not pn:
                                mm = re.match(r"\.\s*([A-Za-z_][\w$]*)", _clean(_raw(c)))
                                pn = mm.group(1) if mm else ""
                            if pn:
                                conns[pn] = etxt
                                ccol = ctx.name_col(cline, ccol0, pn)
                                conn_lines[pn] = {"line": cline, "col": ccol,
                                                  "end_col": ccol + len(pn), "line_text": cline_text}
                                last_named = pn
                        elif "Ordered" in ck or "Positional" in ck:
                            # empty positional connection: text may hold only ',' tokens
                            ct = _clean(_raw(c))
                            if etxt or (ct and ct not in (",", ".", "")):
                                pos.append(etxt)
                            else:
                                pos.append("")
                            pos_lines.append({"line": cline, "col": ccol0, "end_col": ccol0 + max(1, len(etxt)),
                                              "line_text": cline_text})
                            last_named = None
                        elif "Wildcard" in ck:
                            conns["*"] = "*"
                    mod["instances"].append({
                        "parent_module": name, "instance": iname, "module": typ,
                        "file": path, "line": iline, "col": icol, "end_col": icol + len(typ),
                        "connections": conns, "positional": pos,
                        "conn_lines": conn_lines, "pos_lines": pos_lines,
                        "line_text": ltext,
                        "parent_line": iline,
                    })
            except Exception:
                pass

        for c in mod_node:
            if _is_node(c):
                walk(c)
        # sort declarations
        return mod

    try:
        walk_modules(tree.root)
    except Exception as e:  # noqa: BLE001
        return {"file": path, "modules": modules, "error": f"{type(e).__name__}: {e}"}
    return {"file": path, "modules": modules}


def _token_text_clean(tok) -> str:
    s = _tok_text(tok)
    return _clean(s)


def _safe_line(ctx: _FileCtx, node) -> int:
    try:
        return int(ctx.loc(node)[0])
    except Exception:
        return 0


def file_model(path: str, text: str, defines=None, incdirs=None) -> dict:
    dkey = tuple(_norm_define_names(defines))
    ikey = tuple(str(x) for x in (incdirs or []))
    try:
        st = os.stat(path)
        key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size, dkey, ikey)
    except OSError:
        key = (os.path.normcase(os.path.abspath(path)), 0, len(text), dkey, ikey)
    with _FILE_CACHE_LOCK:
        hit = _FILE_CACHE.get(key)
    if hit is not None:
        return hit
    model = parse_file_model(path, text, defines=defines, incdirs=incdirs)
    with _FILE_CACHE_LOCK:
        if len(_FILE_CACHE) > _FILE_CACHE_MAX:
            try:
                _FILE_CACHE.pop(next(iter(_FILE_CACHE)))
            except Exception:
                _FILE_CACHE.clear()
        _FILE_CACHE[key] = model
    return model


# ---------------------------------------------------------------------------
# Design: lazily parsed project view
# ---------------------------------------------------------------------------

class Design:
    def __init__(self, session):
        self.session = session
        self.files = [str(s.get("path", "")).replace("\\", "/") for s in (session.run.get("sources") or []) if s.get("path")]
        self._models: Dict[str, dict] = {}
        self._texts: Dict[str, str] = {}
        self._all_loaded = False
        self._module_defs: Dict[str, List[Tuple[str, dict]]] = {}
        self._sites_cache: Dict[str, List[dict]] = {}
        self._instances: Optional[List[dict]] = None
        self._inst_by_path: Dict[str, dict] = {}
        self._inst_sorted: List[dict] = []
        # v0.30.0: module name → declaring files, built ONCE from the source
        # index's module_decls (or hierarchy.module_defs) instead of reading +
        # regex-scanning all 137 files on every trace (P0: 0.1–0.3 s → ~0).
        self._module_files: Optional[Dict[str, List[str]]] = None
        self._modules_cache: Dict[str, List[dict]] = {}
        self._ref_files: Optional[Dict[str, set]] = None
        self._rev: object = None
        # v0.31.0: compile context for the standalone ifdef/include filter
        self.defines = list(session.run.get("defines") or [])
        self.incdirs = list(session.run.get("incdirs") or [])

    # ---- texts / models ---------------------------------------------------
    def text(self, rel: str) -> str:
        rel = (rel or "").replace("\\", "/")
        if rel in self._texts:
            return self._texts[rel]
        txt = ""
        try:
            txt = self.session.source_text(rel) or ""
        except Exception:
            txt = ""
        self._texts[rel] = txt
        return txt

    def abs_path(self, rel: str) -> str:
        rel = (rel or "").replace("\\", "/")
        if os.path.isabs(rel) or re.match(r"^[A-Za-z]:/", rel):
            return rel
        try:
            p = self.session.source_path(rel)
            if p:
                return p
        except Exception:
            pass
        return os.path.join(getattr(self.session, "project_dir", "") or "", rel)

    def _display_file(self, rel: str) -> str:
        # pyslang reports the path we pass in; keep the list's own spelling
        return rel

    def model(self, rel: str) -> dict:
        rel = (rel or "").replace("\\", "/")
        if rel in self._models:
            return self._models[rel]
        txt = self.text(rel)
        m = file_model(self.abs_path(rel), txt, defines=self.defines, incdirs=self.incdirs)
        # normalise file/module.file to the project-relative spelling
        m = dict(m)
        m["file"] = rel
        mods = []
        for mod in m.get("modules", []):
            mm = dict(mod)
            mm["file"] = rel
            # the parser was given the absolute path; rewrite every origin
            # location to the project-relative spelling the source panel uses
            for coll in ("assigns",):
                for a in mm.get(coll, []) or []:
                    a["file"] = rel
            for d in (mm.get("decls") or {}).values():
                if isinstance(d, dict):
                    d["file"] = rel
            for ins in mm.get("instances", []) or []:
                ins["file"] = rel
            mods.append(mm)
        m["modules"] = mods
        self._models[rel] = m
        return m

    def all_models(self) -> Iterable[dict]:
        if self._all_loaded:
            for rel in self.files:
                yield self._models.get(rel) or self.model(rel)
            return
        for rel in self.files:
            yield self.model(rel)
        self._all_loaded = True

    # ---- modules -----------------------------------------------------------
    def module_at(self, file: str, line: int) -> Optional[dict]:
        if not file:
            return None
        try:
            m = self.model(file.replace("\\", "/"))
        except Exception:
            return None
        best = None
        for mod in m.get("modules", []):
            if mod["start_line"] <= line <= mod["end_line"]:
                if best is None or (mod["end_line"] - mod["start_line"]) < (best["end_line"] - best["start_line"]):
                    best = mod
        return best

    def _build_module_files(self) -> Dict[str, List[str]]:
        """module name → files that declare it (from the already-built index)."""
        out: Dict[str, List[str]] = {}
        try:
            idx = self.session.index
        except Exception:
            idx = None
        if idx is not None:
            try:
                for rel in (getattr(idx, "source_files", None) or self.files):
                    fi = idx.file_index(rel) or {}
                    for d in fi.get("module_decls") or []:
                        nm = d.get("module") or d.get("text")
                        f = (d.get("file") or rel or "").replace("\\", "/")
                        if nm and f:
                            lst = out.setdefault(nm, [])
                            if f not in lst:
                                lst.append(f)
            except Exception:
                out = {}
        if not out:
            try:
                defs = ((getattr(idx, "hierarchy", None) or {}).get("module_defs") or {})
                for nm, d in defs.items():
                    f = (d.get("file") or "").replace("\\", "/")
                    if nm and f:
                        lst = out.setdefault(nm, [])
                        if f not in lst:
                            lst.append(f)
            except Exception:
                out = {}
        return out

    def modules_named(self, name: str) -> List[dict]:
        name = (name or "").strip()
        if not name:
            return []
        hit = self._modules_cache.get(name)
        if hit is not None:
            return hit
        if self._module_files is None:
            self._module_files = self._build_module_files()
        files = list(self._module_files.get(name) or [])
        out: List[dict] = []
        if files:
            # the index already told us where the module is declared: parse only
            # those files (normally one), never the whole project.
            for rel in files:
                if rel not in self.files:
                    continue
                for mod in self.model(rel).get("modules", []):
                    if mod["name"] == name:
                        out.append(mod)
        else:
            # not in the index (e.g. fresh/unindexed file): regex pre-scan fallback
            pat = re.compile(r"\bmodule\s+(?:automatic\s+|static\s+)?(?:[\w$]+\s+)*?" + re.escape(name) + r"\b")
            for rel in self.files:
                txt = self.text(rel)
                if not txt or name not in txt:
                    continue
                if not pat.search(_strip_comments(txt)):
                    continue
                for mod in self.model(rel).get("modules", []):
                    if mod["name"] == name:
                        out.append(mod)
        self._modules_cache[name] = out
        return out

    def module(self, name: str, prefer_file: str = "") -> Optional[dict]:
        cands = self.modules_named(name)
        if not cands:
            return None
        if prefer_file:
            pf = prefer_file.replace("\\", "/")
            for m in cands:
                if m["file"] == pf:
                    return m
        return cands[0]

    # ---- hierarchy ---------------------------------------------------------
    def instances(self) -> List[dict]:
        if self._instances is not None:
            return self._instances
        try:
            idx = self.session.index
            hier = getattr(idx, "hierarchy", None) or {}
            insts = [x for x in (hier.get("instances") or []) if x.get("path")]
        except Exception:
            insts = []
        self._instances = insts
        self._inst_by_path = {x["path"]: x for x in insts}
        self._inst_sorted = sorted(insts, key=lambda x: -len(x.get("path", "")))
        return insts

    def deepest_instance(self, path: str) -> Tuple[Optional[dict], str]:
        self.instances()
        for it in self._inst_sorted:
            p = it["path"]
            if path == p:
                return it, ""
            if path.startswith(p + "."):
                return it, path[len(p) + 1:]
        return None, path

    # ---- instantiation sites of a module ---------------------------------
    def sites(self, module_name: str) -> List[dict]:
        module_name = (module_name or "").strip()
        if not module_name:
            return []
        if module_name in self._sites_cache:
            return self._sites_cache[module_name]
        out: List[dict] = []
        insts = self.instances()
        # v0.30.0: only parse files whose source index says they instantiate
        # this module (E203: 137 files → 1–19 files; first module_sites 2.9 s → ~0.1 s)
        try:
            if self._ref_files is None:
                rf: Dict[str, set] = {}
                idx = self.session.index
                for rel in self.files:
                    fi = idx.file_index(rel) or {}
                    for r in (fi.get("module_refs") or []):
                        nm = r.get("module") or r.get("text")
                        if nm:
                            rf.setdefault(nm, set()).add(rel)
                self._ref_files = rf
            cand_files = self._ref_files.get(module_name)
        except Exception:
            self._ref_files = None
            cand_files = None
        if cand_files:
            models = [self.model(f) for f in self.files if f in cand_files]
        else:
            models = list(self.all_models())
        for m in models:
            for mod in m.get("modules", []):
                for ins in mod.get("instances", []):
                    if ins["module"] != module_name:
                        continue
                    site = {k: ins[k] for k in ("file", "line", "col", "end_col", "instance",
                                                "parent_module", "line_text", "module")}
                    # full instance path (when the elaborated hierarchy knows it)
                    cands = []
                    for it in insts:
                        if it.get("module") != ins["parent_module"]:
                            continue
                        ip = it.get("path", "")
                        if ip == ins["parent_module"] or ip.endswith("." + ins["instance"]):
                            cands.append(ip + "." + ins["instance"])
                    site["instance_path"] = cands[0] if len(cands) == 1 else (cands[0] if cands else "")
                    out.append(site)
        out.sort(key=lambda s: (self.files.index(s["file"]) if s["file"] in self.files else 9999, s["line"], s["col"]))
        self._sites_cache[module_name] = out
        return out

    def module_def(self, module_name: str) -> Optional[dict]:
        mods = self.modules_named(module_name)
        if not mods:
            return None
        m = mods[0]
        return {"file": m["file"], "line": m["line"], "col": m["col"], "end_col": m["end_col"]}


# ---------------------------------------------------------------------------
# Server-level shared Design snapshot + trace result cache (v0.30.0)
# ---------------------------------------------------------------------------

def design_rev(session) -> tuple:
    """Cheap revision token: index / wave identity + source file mtimes."""
    parts: List[Any] = []
    try:
        parts.append(id(getattr(session, "_index", None)))
    except Exception:
        parts.append(0)
    try:
        parts.append(id(getattr(session, "_wave", None)))
    except Exception:
        parts.append(0)
    try:
        for s in (session.run.get("sources") or []):
            p = s.get("path") or ""
            if not p:
                continue
            try:
                st = os.stat(p)
                parts.append((p, st.st_mtime_ns, st.st_size))
            except OSError:
                parts.append((p, 0, 0))
    except Exception:
        pass
    return tuple(parts)


def get_design(session) -> "Design":
    """One Design (parsed module models, module→file map, sites cache) per
    session revision — shared across trace requests instead of re-created for
    every double-click.  Invalidated when the index or any source file changes
    (save_source rebuilds the index → new revision → new Design)."""
    rev = design_rev(session)
    d = getattr(session, "_sigtrace_design", None)
    if d is not None and getattr(d, "_rev", None) == rev:
        return d
    d = Design(session)
    d._rev = rev
    try:
        session._sigtrace_design = d
    except Exception:
        pass
    return d


_TRACE_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_TRACE_CACHE_MAX = 48


def _cache_get(key):
    v = _TRACE_CACHE.get(key)
    if v is not None:
        _TRACE_CACHE.move_to_end(key)
    return v


def _cache_put(key, value) -> None:
    _TRACE_CACHE[key] = value
    _TRACE_CACHE.move_to_end(key)
    while len(_TRACE_CACHE) > _TRACE_CACHE_MAX:
        _TRACE_CACHE.popitem(last=False)


def clear_caches() -> None:
    _TRACE_CACHE.clear()
    try:
        _FILE_CACHE.clear()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Scope-aware expression environment
# ---------------------------------------------------------------------------

_RADIX_BITS = {"b": 1, "o": 3, "h": 4}

_VERILOG_KW = {
    "wire", "reg", "logic", "bit", "input", "output", "inout", "assign", "always", "always_comb",
    "always_ff", "always_latch", "initial", "begin", "end", "if", "else", "case", "casez", "casex",
    "endcase", "default", "posedge", "negedge", "or", "and", "not", "signed", "unsigned", "localparam",
    "parameter", "module", "endmodule", "generate", "endgenerate", "for", "genvar",
}


def _expr_identifiers(expr: str) -> List[str]:
    """Identifiers referenced by a connection/guard expression (literals stripped)."""
    s = re.sub(r"\d*\s*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+", " ", expr or "")
    s = re.sub(r"'[01xXzZ]", " ", s)
    out: List[str] = []
    for m in re.finditer(r"[A-Za-z_][A-Za-z0-9_$]*", s):
        nm = m.group(0)
        if nm in _VERILOG_KW:
            continue
        if nm not in out:
            out.append(nm)
    return out


def _is_constant_expr(expr: str) -> bool:
    """True when the expression only references literals/operators (no identifiers)."""
    return not _expr_identifiers(expr)


def _pattern_bits(text: str) -> Optional[str]:
    """Expand a Verilog literal/pattern to its MSB-first bit string.

    ``4'b1?01`` → ``1?01``; ``8'hf`` → ``11111111``; ``3`` → ``11``.  Returns
    None when the text is not a literal (e.g. an identifier or expression).
    """
    t = (text or "").strip().replace("_", "").replace(" ", "")
    if not t:
        return None
    if re.match(r"^\d+$", t):
        try:
            return format(int(t), "b")
        except Exception:
            return None
    if t in ("'0", "'1"):
        return t[1]
    if t.lower() in ("'x", "'z"):
        return t[1].lower()
    m = re.match(r"^(\d+)?'([sS]?)([bBoOdDhH])([0-9a-fA-FxXzZ?]+)$", t)
    if not m:
        return None
    width = int(m.group(1)) if m.group(1) else None
    base = m.group(3).lower()
    digits = m.group(4)
    if base == "d":
        if any(c in "xXzZ?" for c in digits):
            return None
        try:
            bits = format(int(digits, 10), "b")
        except Exception:
            return None
    else:
        bpd = _RADIX_BITS[base]
        out = []
        for ch in digits:
            c = ch.lower()
            if c in ("x", "z"):
                out.append(c * bpd)
            elif c == "?":
                out.append("?" * bpd)
            else:
                try:
                    v = int(c, 16 if base == "h" else (8 if base == "o" else 2))
                except ValueError:
                    return None
                out.append(format(v, "0%db" % bpd))
        bits = "".join(out)
    if width is not None:
        if len(bits) > width:
            bits = bits[-width:]
        elif len(bits) < width:
            # Verilog: a leading x/z digit sign-extends ('bx → xxxx, 'bz → zzzz)
            pad = bits[0] if (bits and bits[0] in "xz") else "0"
            bits = pad * (width - len(bits)) + bits
    return bits


def _case_cond_value(env: "ScopeEnv", case: dict) -> Optional[bool]:
    """4-state aware match for a structured case/casez/casex guard.

    ``case``   : exact per-bit match (x matches x, z matches z)
    ``casez``  : z / ? in the pattern, and z in the selector, are don't-care
    ``casex``  : x, z and ? are don't-care on both sides
    Returns True / False, or None when the value cannot be determined (e.g. an
    auxiliary signal has not been extracted in lazy mode).
    """
    try:
        kind = (case.get("kind") or "case").lower()
        expr = case.get("expr") or ""
        pats = case.get("patterns")
        if not pats:
            pats = [case.get("pattern") or ""]
        invert = bool(case.get("invert"))
        raw = None
        try:
            raw = env.raw_bits(expr)
        except Exception:
            raw = None
        matched = False
        any_known = False
        for pattern in pats:
            pb = _pattern_bits(pattern)
            if raw is not None and pb is not None and raw:
                any_known = True
                w = max(len(raw), len(pb))
                raw2 = raw.rjust(w, raw[0] if raw else "0")
                pb2 = pb.rjust(w, "0")
                ok = True
                for a, b in zip(raw2, pb2):
                    a = a.lower()
                    b = b.lower()
                    if kind == "casex":
                        if a in ("x", "z") or b in ("x", "z", "?"):
                            continue
                    elif kind == "casez":
                        if b in ("z", "?") or a == "z":
                            continue
                    if a != b:
                        ok = False
                        break
                if ok:
                    matched = True
                    break
            else:
                # fall back to integer equality for fully-known 0/1 values
                try:
                    cv, _cw = env.eval(expr)
                    pv, _pw = env.eval(pattern)
                    if cv is not None and pv is not None:
                        any_known = True
                        if cv == pv:
                            matched = True
                            break
                except Exception:
                    pass
        res: Optional[bool] = matched if any_known else None
        if res is None:
            return None
        return (not res) if invert else res
    except Exception:
        return None


def _select_overlaps(select: Optional[str], prev_bits: Optional[str], next_bits: Optional[str]) -> Optional[bool]:
    """Does the changed-bit mask overlap the LHS select (``[hi:lo]`` / ``[i]``)?"""
    if not select or not prev_bits or not next_bits or len(prev_bits) != len(next_bits):
        return None
    w = len(next_bits)
    changed = [i for i in range(w) if prev_bits[i] != next_bits[i]]  # MSB-first index
    if not changed:
        return False
    m = re.match(r"^\[\s*(\d+)\s*:\s*(\d+)\s*\]$", select)
    if m:
        hi, lo = int(m.group(1)), int(m.group(2))
        if hi < lo:
            hi, lo = lo, hi
        for ci in changed:
            bit = w - 1 - ci
            if lo <= bit <= hi:
                return True
        return False
    if re.match(r"^\[[^\]]+\]$", select):
        return None  # dynamic index: cannot tell from the LHS text alone
    return None


def _select_match(select: Optional[str], next_bits: Optional[str], rv: int, env: "ScopeEnv") -> bool:
    """Compare the RHS value against the bits selected by a partial LHS write."""
    if not select or not next_bits:
        return False
    w = len(next_bits)
    m = re.match(r"^\[\s*(\d+)\s*:\s*(\d+)\s*\]$", select)
    if m:
        hi, lo = int(m.group(1)), int(m.group(2))
        if hi < lo:
            hi, lo = lo, hi
        if hi >= w:
            return False
        n = hi - lo + 1
        part = next_bits[w - 1 - hi: w - lo]
        try:
            want = format(int(rv) & ((1 << n) - 1), "0%db" % n)
        except Exception:
            return False
        return part == want
    m2 = re.match(r"^\[\s*([^\]]+)\s*\]$", select)
    if m2:
        try:
            iv, _iw = env.eval(m2.group(1))
            if iv is None:
                return False
            iv = int(iv)
        except Exception:
            return False
        if iv < 0 or iv >= w:
            return False
        return next_bits[w - 1 - iv] == str(int(rv) & 1)
    return False


class ScopeEnv:
    def __init__(self, tracer: "_Tracer", wave, inst_path: str, tick: int, params: Dict[str, str], text: str = ""):
        self.tracer = tracer
        self.wave = wave
        self.inst_path = inst_path or ""
        self.tick = tick
        self.params = params or {}
        self.text = text or ""
        self.prefixes: List[str] = []
        p = self.inst_path
        while p:
            self.prefixes.append(p)
            p = p.rsplit(".", 1)[0] if "." in p else ""
        self._param_cache: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
        self._resolving: set = set()

    def _signal(self, name: str):
        w = self.wave
        by = getattr(w, "_by_path", None) or {}
        for pre in self.prefixes:
            cand = pre + "." + name if pre else name
            s = by.get(cand)
            if s is not None:
                return s
        s = by.get(name)
        if s is not None:
            return s
        # unqualified suffix unique match (last resort, e.g. top-level wire referenced bare)
        cands = [x for x in w.signals if x.name == name]
        if len(cands) == 1:
            return cands[0]
        return None

    def _sig_value(self, name: str):
        s = self._signal(name)
        if s is None:
            return None
        sid = getattr(s, "id", None)
        if sid is None:
            return None
        # v0.28 lazy stores: don't force a 13 GB scan for an auxiliary operand
        # that has never been extracted; treat it as unknown (unknown values
        # only weaken the ranking, the structural trace still picks a driver).
        try:
            if not self.tracer.can_read_value(s):
                return None
            raw = self.wave.value_at(sid, self.tick)
        except Exception:
            return None
        return (_bits_to_int(raw), getattr(s, "width", None))

    def _param(self, name: str):
        if name in self._param_cache:
            return self._param_cache[name]
        expr = self.params.get(name)
        if expr is None:
            return None
        if name in self._resolving:
            raise EvalError("参数循环引用 %s" % name)
        self._resolving.add(name)
        try:
            try:
                v = eval_expr(expr, self.resolve_local)
            except EvalError:
                v = None
        finally:
            self._resolving.discard(name)
        if v is not None:
            self._param_cache[name] = v
            return v
        return None

    def resolve_local(self, name: str):
        p = self._param(name)
        if p is None:
            raise EvalError("未知参数 %s" % name)
        return p

    def resolve(self, name: str):
        p = self._param(name)
        if p is not None:
            return p
        v = self._sig_value(name)
        if v is not None:
            return v
        raise EvalError("未知标识符 %s" % name)

    def eval(self, text: str):
        return eval_expr(text, self.resolve)

    def raw_bits(self, text: str) -> Optional[str]:
        """Raw MSB-first bit string (may contain x/z) for a simple identifier or
        literal — used by the 4-state case/casez/casex matcher."""
        t = (text or "").strip()
        if not t:
            return None
        if _IDENT_RE.match(t):
            s = self._signal(t)
            if s is None:
                return None
            try:
                if not self.tracer.can_read_value(s):
                    return None
                return self.wave.value_at(s.id, self.tick)
            except Exception:
                return None
        pb = _pattern_bits(t)
        return pb


# ---------------------------------------------------------------------------
# Tracer
# ---------------------------------------------------------------------------

class _Tracer:
    MAX_HOPS = 10

    def __init__(self, session, text: str, file: str = "", line: int = 0, col: int = 0,
                 tick: Optional[int] = None, signal_path: str = "", instance: str = "",
                 mode: str = "auto"):
        self.session = session
        self.design = get_design(session)
        self.mode = (mode or "auto").strip().lower()
        # v0.32.0: static-first navigation.  `mode="static"` NEVER reads waveform
        # values (no value_at / last_change / lazy extraction): the answer comes
        # from the source model + index alone, so a double-click can jump
        # immediately even on a 13.64 GB lazy VCD.  The dynamic replay is a
        # separate request that only refines which statement actually ran.
        if self.mode == "static":
            tick = None
        self.text = (text or "").strip()
        self.file = (file or "").replace("\\", "/")
        self.line = int(line or 0)
        self.col = int(col or 0)
        self.tick = tick
        self.signal_path = (signal_path or "").strip()
        self.instance = (instance or "").strip()
        self.wave = None
        self.notes: List[str] = []
        try:
            self.wave = session.wave
        except Exception:
            self.wave = None
        self._aux_cache: Dict[str, bool] = {}
        # v0.33.0: waveform ids needed by the static candidates (branch guards,
        # RHS, case selectors) → extracted together with the target in ONE pass.
        self._dep_sids: List[str] = []

    # ---- lazy-store policy -------------------------------------------------
    def can_read_value(self, sig) -> bool:
        """Whether reading this signal's value is cheap enough for tracing."""
        store = getattr(self.wave, "store", None)
        if store is None or not getattr(store, "lazy", False):
            return True
        try:
            sids = getattr(self.wave, "_store_ids", {}) or {}
            vcd_id = sids.get(getattr(sig, "id", None)) or sids.get(str(getattr(sig, "id", "")))
            if not vcd_id:
                return True
            fn = getattr(store, "has_cached", None)
            if fn is not None:
                return bool(fn(vcd_id))
        except Exception:
            pass
        return True

    # ---- target resolution ------------------------------------------------
    def _token(self, file: str, line: int, col: int, text: str) -> Optional[dict]:
        try:
            idx = self.session.index
        except Exception:
            return None
        toks = (getattr(idx, "tokens_by_file", {}) or {}).get(file) or []
        best = None
        for t in toks:
            if t.get("text") != text:
                continue
            if int(t.get("line") or 0) == line:
                if t.get("col") is not None and int(t.get("col") or 0) == col:
                    return t
                if best is None:
                    best = t
        return best

    def _token_targets(self, tok: Optional[dict]) -> List[Any]:
        out = []
        for tid in (tok or {}).get("targets") or []:
            try:
                s = self.wave.get(tid)
            except Exception:
                s = None
            if s is not None and s not in out:
                out.append(s)
        return out

    def _pick_target(self, sigs: List[Any]) -> Optional[Any]:
        if not sigs:
            return None
        if len(sigs) == 1:
            return sigs[0]
        # 1) instance context from the source panel
        inst = self.instance
        if inst:
            for s in sigs:
                if s.path == inst or s.path.startswith(inst + "."):
                    return s
        # 2) module context of the clicked file/line
        mod = self.design.module_at(self.file, self.line) if self.file else None
        if mod is not None:
            for s in sigs:
                it, _rem = self.design.deepest_instance(s.path)
                if it is not None and it.get("module") == mod["name"]:
                    return s
        return sigs[0]

    def _base_spec(self, sig) -> dict:
        s = sig
        return {"id": s.id, "path": s.path, "name": getattr(s, "name", "") or s.path.split(".")[-1],
                "width": getattr(s, "width", None), "bit": None, "from": "wave"}

    # ---- v0.33.0: batch prefetch dependencies ------------------------------
    def _collect_deps(self, assigns: List[dict], inst_path: str, module: dict) -> None:
        """Remember the waveform ids the static candidates would need.

        v0.33.0: the lazy (huge VCD) trace used to treat every RHS / condition
        identifier that was not extracted yet as "unknown" → the dynamic trace
        could not tell which branch actually ran.  These ids are now extracted
        together with the target signal in a single VCD pass (see
        ``LazyVcdStore._scan_many``)."""
        if self.wave is None or self.mode == "static":
            return
        env = None
        try:
            env = ScopeEnv(self, self.wave, inst_path or "", int(self.tick or 0),
                           (module or {}).get("params") or {})
        except Exception:
            env = None
        exprs: List[str] = []
        for a in assigns:
            if a.get("rhs"):
                exprs.append(str(a["rhs"]))
            for c in (a.get("conds") or []):
                if isinstance(c.get("text"), str) and c.get("text"):
                    exprs.append(c["text"])
                case = c.get("case")
                if isinstance(case, dict):
                    if case.get("expr"):
                        exprs.append(str(case["expr"]))
                    for pat in (case.get("patterns") or []):
                        if isinstance(pat, str) and pat:
                            exprs.append(pat)
        for e in exprs:
            for nm in _expr_identifiers(e):
                if nm in ("posedge", "negedge"):
                    continue
                s = env._signal(nm) if env is not None else None
                if s is None:
                    continue
                sid = getattr(s, "id", None)
                if sid is not None and sid not in self._dep_sids:
                    self._dep_sids.append(sid)
                    if len(self._dep_sids) >= 16:
                        return

    def _extract_failed(self, store) -> set:
        """Refs that will never complete (terminal-failed in the state machine)."""
        failed = set(getattr(store, "_failed", ()) or ())
        try:
            fn = getattr(self.session, "extract_failed_refs", None)
            if fn is not None:
                failed |= set(fn() or ())
        except Exception:
            pass
        return failed

    def _missing_dep_refs(self) -> List[str]:
        """Lazy guard/RHS dep refs that are not cached and can still be fetched.

        v0.34.0 (GPT-6.3-Astra review): a terminal-failed ref no longer counts
        as "missing" — otherwise the UI would poll pending forever."""
        if self.mode == "static" or self.tick is None or self.wave is None or not self._dep_sids:
            return []
        store = getattr(self.wave, "store", None)
        if store is None or not getattr(store, "lazy", False):
            return []
        failed = self._extract_failed(store)
        out: List[str] = []
        try:
            width = getattr(store, "_width", {}) or {}
            for sid in self._dep_sids:
                try:
                    r = self.wave._store_ref(sid)
                except Exception:
                    continue
                if r and r in width and r not in out and not store.has_cached(r) and r not in failed:
                    out.append(r)
        except Exception:
            return []
        return out

    def _prefetch_lazy(self, specs: List[dict]) -> List[str]:
        """Kick off ONE background VCD pass for the target + its dependencies.

        Returns the lazy-store refs that are being (or were just) extracted, []
        when everything needed is already cached (or the store is not lazy)."""
        if self.mode == "static" or self.tick is None or self.wave is None:
            return []
        store = getattr(self.wave, "store", None)
        if store is None or not getattr(store, "lazy", False):
            return []
        sids: List[str] = []
        for sp in specs:
            if sp.get("id") is not None:
                sids.append(sp["id"])
        sids.extend(self._dep_sids)
        try:
            width = getattr(store, "_width", {}) or {}
            failed = self._extract_failed(store)
            refs: List[str] = []
            for sid in dict.fromkeys(sids):
                try:
                    r = self.wave._store_ref(sid)
                except Exception:
                    continue
                if (r and r in width and not store.has_cached(r) and r not in refs
                        and r not in failed):
                    refs.append(r)
            if not refs:
                return []
            try:
                self.session.request_signals_async(refs)
            except Exception:
                return []
            # only refs that are ACTUALLY queued/running belong in pending_refs
            try:
                active_fn = getattr(self.session, "extract_active_refs", None)
                active = list(active_fn(refs) or []) if active_fn is not None else list(refs)
            except Exception:
                active = list(refs)
            return active
        except Exception:
            return []

    def _block_col(self, file: str, block_line: int, header: str) -> int:
        """Column of the always/initial keyword on a block-header line."""
        try:
            lines = (self.design.text(file or "") or "").splitlines()
            if 0 < int(block_line) <= len(lines):
                lt = lines[int(block_line) - 1]
                for kw in ("always_ff", "always_comb", "always_latch", "always", "initial"):
                    k = lt.find(kw)
                    if k >= 0:
                        return k
        except Exception:
            pass
        return 0

    # ---- transition --------------------------------------------------------
    def _transition(self, sid: str) -> Optional[dict]:
        if self.wave is None or self.tick is None:
            return None
        # v0.31.0: lazy (huge VCD) signal not extracted yet → do NOT scan 13 GB
        # synchronously inside this request.  Signal "pending" so the caller can
        # return static candidates immediately, kick a background extraction and
        # let the UI poll again.
        try:
            store = getattr(self.wave, "store", None)
            if store is not None and getattr(store, "lazy", False):
                ref = self.wave._store_ref(sid)
                if not store.has_cached(ref):
                    return {"pending": True}
        except Exception:
            pass
        try:
            start = int(self.wave.start_time)
            end = int(self.wave.end_time)
        except Exception:
            start, end = 0, int(self.tick or 0)
        t = max(start, min(end, int(self.tick)))
        # v0.30.0: ask the store for the last change directly (binary search —
        # no [start, t] event list; a 0.3M-event signal used to cost 100–300 ms
        # before the trace even started).
        try:
            tr = self.wave.last_change(sid, t)
            if tr is not None:
                tr = dict(tr)
                tr["at"] = int(tr.get("t")) == t
                tr["dt"] = t - int(tr.get("t"))
                return tr
            return None
        except Exception:
            pass
        try:
            ch = self.wave.changes_in(sid, start, t)
        except Exception:
            return None
        if not ch:
            return None
        # last real value change (consecutive duplicates may exist at t=0)
        k = len(ch) - 1
        while k >= 1 and str(ch[k][1]) == str(ch[k - 1][1]):
            k -= 1
        if k < 1:
            return None
        cur = ch[k]
        prev = ch[k - 1]
        cur_t = int(cur[0])
        # if the last real change happened at t==start and its prev is an
        # earlier event at the same tick, treat it as an initial value (no
        # "previous value" to explain) — fall back to the first assignment.
        if cur_t == 0 and prev is None:
            return None
        if cur_t <= start and str(prev[1]) == str(cur[1]):
            return None
        return {"t": cur_t, "prev": prev[1], "prev_t": int(prev[0]), "next": cur[1],
                "at": cur_t == t, "dt": t - cur_t}

    # ---- candidate evaluation ---------------------------------------------
    def _conds_ok(self, env: "ScopeEnv", conds: List[dict]):
        """Evaluate a candidate's guard list → (True/False/None, detail list).

        4-state rules (v0.30.0): a structured case/casez/casex guard uses the
        real wildcard semantics; a plain expression that evaluates to x/z makes
        an `if` condition FALSE (the else branch is taken); data that is missing
        altogether (e.g. a lazy-store signal that was never extracted) stays
        UNKNOWN instead of being guessed.
        """
        cond_ok: Optional[bool] = True
        cdetail: List[dict] = []
        for c in conds:
            ok: Optional[bool] = None
            cv = None
            if isinstance(c.get("case"), dict):
                ok = _case_cond_value(env, c["case"])
                cdetail.append({"text": c["text"], "negate": bool(c.get("negate")), "value": None,
                                "ok": ok, "case": True})
            else:
                evaluated_ok = False
                try:
                    cv, _cw = env.eval(c["text"])
                    evaluated_ok = True
                except EvalError:
                    evaluated_ok = False
                except Exception:
                    evaluated_ok = False
                if evaluated_ok:
                    if cv is not None:
                        ok = (cv == 0) if c.get("negate") else (cv != 0)
                    else:
                        ok = bool(c.get("negate"))
                cdetail.append({"text": c["text"], "negate": bool(c.get("negate")),
                                "value": cv, "ok": ok, "xz": bool(evaluated_ok and cv is None)})
            if ok is False:
                cond_ok = False
            elif ok is None and cond_ok is not False:
                cond_ok = None
        return cond_ok, cdetail

    def _eval_assigns(self, assigns: List[dict], transition: Optional[dict], inst_path: str,
                      module: dict, sig_path: str, width: Optional[int]) -> List[dict]:
        """Evaluate every candidate statement at the change tick."""
        static = transition is None
        out: List[dict] = []
        for a in assigns:
            origin = {
                "kind": a["kind"], "op": a["op"], "file": a["file"], "line": a["line"],
                "col": a["col"], "end_col": a["end_col"], "line_text": a["line_text"],
                "stmt_text": a["stmt_text"], "rhs": a["rhs"], "lhs": a["lhs"],
                "name": a["name"], "module": module.get("name") if module else a.get("module"),
                "block": (a.get("block") or {}).get("header") if a.get("block") else None,
                "block_line": (a.get("block") or {}).get("line") if a.get("block") else None,
                "block_clocked": bool((a.get("block") or {}).get("clocked")) if a.get("block") else False,
                "conds": [], "eval_tick": None, "rhs_value": None, "rhs_width": None,
                "rhs_known": False, "match": False, "active": None, "executed": False,
                "constant": bool(re.match(r"^(?:\d+\s*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+|'[01xXzZ]|\d[\d_]*)$", (a["rhs"] or "").strip())),
                "select": a.get("select"), "order": a.get("order", 0),
                "delay": bool(a.get("delay")), "async_reset": bool(a.get("async_reset")),
                "multi_driver": False, "confidence": "low",
                "score": 0, "reasons": [],
            }
            origin["id"] = "%s@%s:%s:%s" % (sig_path, a["file"], a["line"], a["col"])
            origin["signal_path"] = sig_path
            origin["signal_name"] = sig_path.split(".")[-1]
            origin["signal_bit"] = None
            if static:
                origin["reasons"] = ["没有波形跳变 → 按源码顺序选择第一个赋值"]
                out.append(origin)
                continue
            T = int(transition["t"])
            kind = a["kind"]
            clocked = bool((a.get("block") or {}).get("clocked"))
            # v0.30.0 tick precedence (GPT-6.3):
            #  * async reset branch (cond mentions the reset edge signal) samples T;
            #  * clocked non-blocking assigns sample pre-edge values T-1 first;
            #  * blocking / combinational / continuous / decl initialisers sample T.
            if a.get("async_reset"):
                ticks = [T, T - 1]
            elif kind == "nonblocking" and clocked:
                ticks = [T - 1, T]
            elif kind == "decl":
                ticks = [T, T - 1]
            else:
                ticks = [T, T - 1]
            ticks = [x for x in ticks if x >= int(self.wave.start_time)]
            if not ticks:
                ticks = [T]
            # A clocked always block with an async reset in its sensitivity list:
            # the reset branch must be sampled AT T (the negedge rst_n event),
            # while a normal clock edge evaluates it at T-1.  Decide from the
            # guard: if the branch already holds at T-1 it is a regular clock
            # edge (keep [T-1, T]); if it only becomes true at T (the reset just
            # asserted) sample T ([T, T-1]).
            if (a.get("async_reset") and kind == "nonblocking" and clocked
                    and ticks and ticks[0] == T and T - 1 >= int(self.wave.start_time)):
                envP = ScopeEnv(self, self.wave, inst_path, T - 1, module.get("params") if module else {})
                if self._conds_ok(envP, a.get("conds") or [])[0] is not True:
                    envT = ScopeEnv(self, self.wave, inst_path, T, module.get("params") if module else {})
                    if self._conds_ok(envT, a.get("conds") or [])[0] is True:
                        ticks = [T, T - 1]
                    else:
                        ticks = [T - 1, T]
                else:
                    ticks = [T - 1, T]
            chosen = None
            evaluated = []
            for _ti, et in enumerate(ticks):
                env = ScopeEnv(self, self.wave, inst_path, et, module.get("params") if module else {})
                cond_ok, cdetail = self._conds_ok(env, a.get("conds") or [])
                rhs_val = None
                rhs_w = None
                rhs_known = False
                try:
                    rv, rw = env.eval(a["rhs"])
                    if rv is not None:
                        rhs_known = True
                        rhs_val, rhs_w = rv, rw
                except Exception:
                    rhs_known = False
                match = False
                new_bits = str(transition.get("next") or "")
                old_bits = str(transition.get("prev") or "")
                sel = a.get("select")
                if rhs_known:
                    if sel and sel != "concat":
                        # partial write: compare only the selected bits, and only
                        # when the changed-bit mask actually touches the select
                        ov = _select_overlaps(sel, old_bits, new_bits)
                        if ov is not False and _select_match(sel, new_bits, int(rv), env):
                            match = True
                        elif ov is False:
                            # this statement executed but did not change the selected bits
                            match = False
                    elif not a.get("concat"):
                        try:
                            new_i = _bits_to_int(new_bits)
                        except Exception:
                            new_i = None
                        if new_i is not None:
                            w = width or rw
                            match = (_fit(int(rv), w) == _fit(int(new_i), w)) if w else (int(rv) == int(new_i))
                evaluated.append({"tick": et, "cond_ok": cond_ok, "conds": cdetail,
                                  "rhs_value": rhs_val, "rhs_width": rhs_w,
                                  "rhs_known": rhs_known, "match": match})
                if match and cond_ok is not False and chosen is None:
                    chosen = evaluated[-1]
                    break
                # The primary evaluation tick is decisive when its guard values
                # are known: do NOT fall back to T-1 just because the guard was
                # false at T (that is how a combinational else-if would wrongly
                # look "taken" one tick earlier).
                if _ti == 0 and cond_ok is not None:
                    break
            if chosen is None:
                chosen = evaluated[0]
                # primary tick had unknown (x/z) guard → use the fallback tick
                if chosen["cond_ok"] is None:
                    for e in evaluated[1:]:
                        if e["cond_ok"] is not None:
                            chosen = e
                            break
            origin["conds"] = chosen["conds"]
            origin["eval_tick"] = chosen["tick"]
            origin["rhs_value"] = chosen["rhs_value"]
            origin["rhs_width"] = chosen["rhs_width"]
            origin["rhs_known"] = chosen["rhs_known"]
            origin["match"] = bool(chosen["match"])
            origin["active"] = chosen["cond_ok"]
            # per-origin confidence: high = executed with matching RHS & known
            # guards; medium = executed but RHS cannot be confirmed; low = unknown.
            if origin["active"] is True and origin["match"]:
                # a #delay means the value may land at a later tick than the RHS
                # sampling tick → downgrade.  An async-reset branch sampled at T
                # is a legitimate event-driven assignment (kept high).
                origin["confidence"] = "medium" if origin["delay"] else "high"
            elif origin["active"] is True:
                origin["confidence"] = "medium"
            else:
                origin["confidence"] = "low"
            out.append(origin)

        if static:
            return out
        self._rank(assigns, out, transition)
        return out

    def _rank(self, assigns: List[dict], origins: List[dict], transition: dict) -> None:
        """Score candidates and mark the executed statement."""
        for o in origins:
            score = 0
            rs: List[str] = []
            if o["match"]:
                score += 100
                rs.append("RHS 求值 = %s，与变化后的新值一致" % o["rhs_value"])
            elif o["rhs_known"]:
                score -= 10
                rs.append("RHS 求值 = %s，与变化后的新值不一致" % o["rhs_value"])
            elif o["constant"]:
                score += 5
            else:
                rs.append("RHS 无法用已加载的波形求值")
            if o["active"] is True:
                score += 40
                rs.append("条件成立（该语句此刻会执行）" if o["conds"] else "无分支条件（无条件赋值）")
            elif o["active"] is False:
                score -= 200
                rs.append("分支条件不成立（该语句此刻不会执行）")
            elif o["conds"]:
                rs.append("分支条件无法求值")
            o["score"] = score
            o["reasons"] = rs

        def _order(o):
            return (int(o.get("order") or 0), int(o.get("line") or 0), int(o.get("col") or 0))

        active = [o for o in origins if o["active"] is True]
        pool = active if active else [o for o in origins if o["active"] is not False]
        if not pool:
            pool = origins
        matched = [o for o in pool if o["match"]]
        # v0.30.0: a "driver group" is one always/initial process, or one
        # continuous assign / declaration initialiser (each is its own driver).
        # The "last active wins" rule is only valid INSIDE one sequential block;
        # candidates that are active in DIFFERENT groups are parallel, possibly
        # multi-driver sources — never silently treat them as one process.
        def _group(o):
            if o.get("block_line") is not None:
                return ("proc", int(o["block_line"]))
            return ("cont", int(o.get("order") or 0))
        active_groups = {_group(o) for o in active}
        multi_driver = len(active_groups) > 1
        if matched:
            pick = max(matched, key=_order)
        else:
            # only executed statements can have produced the change; among a
            # sequential block the LAST active assignment wins (blocking
            # overrides, non-blocking last assignment), which is the largest
            # source order.
            pick = max(pool, key=_order)
        pick["executed"] = True
        pick["score"] += 1000
        pick["reasons"] = ["已执行" if not pick["conds"] else "已执行（该分支条件成立）"] + pick["reasons"]
        if multi_driver:
            for o in active:
                o["multi_driver"] = True
                if o is not pick:
                    o["reasons"] = (o.get("reasons") or []) + [
                        "⚠ 与其他候选属于不同的 always/assign 驱动源（并列驱动，无法仅凭波形区分）"]
            pick["reasons"] = pick["reasons"] + [
                "⚠ 存在 %d 个并列驱动源（不同 always/assign 均可能产生该变化），已按顺序/取值择优" % len(active_groups)]
            if pick.get("confidence") == "high":
                pick["confidence"] = "medium"
        if pick.get("delay"):
            pick["reasons"] = pick["reasons"] + ["赋值带 #延迟，变化时刻可能与求值时刻不同 → 置信度降级"]
            if pick.get("confidence") == "high":
                pick["confidence"] = "medium"
        if pick.get("async_reset") and pick.get("eval_tick") == int(transition.get("t", -1)):
            pick["reasons"] = pick["reasons"] + ["异步复位分支：在复位沿按 T（事件时刻）采样条件与 RHS"]
        # sort: executed first, then score, then source order
        origins.sort(key=lambda o: (0 if o.get("executed") else 1, -int(o.get("score") or 0), _order(o)))

    # ---- driver trace ------------------------------------------------------
    def _first_static(self, assigns: List[dict]) -> Optional[dict]:
        if not assigns:
            return None
        return min(assigns, key=lambda a: (int(a.get("line") or 0), int(a.get("col") or 0)))

    def _find_site(self, parent_module: dict, inst_name: str, child_module: str) -> Optional[dict]:
        for ins in parent_module.get("instances", []):
            if ins["instance"] == inst_name and (not child_module or ins["module"] == child_module):
                return ins
        for ins in parent_module.get("instances", []):
            if ins["instance"] == inst_name or ins["instance"].endswith("." + inst_name):
                return ins
        return None

    def _site_connection(self, site: dict, port: str, child_module: Optional[dict]) -> Optional[str]:
        if port in site.get("connections", {}):
            return site["connections"][port]
        pos = site.get("positional") or []
        if pos and child_module is not None:
            try:
                idx = child_module.get("port_order", []).index(port)
                if idx < len(pos):
                    return pos[idx]
            except Exception:
                pass
        return None

    def _site_conn_loc(self, site: dict, port: str, child_module: Optional[dict]) -> dict:
        """Location of the ``.port (expr)`` connection text (v0.31.0).

        Falls back to the instance-header location for old/cached models that
        have no ``conn_lines`` (or for wildcard connections ``.*``)."""
        cl = (site.get("conn_lines") or {}).get(port)
        if cl:
            return cl
        lines = site.get("pos_lines") or []
        pos = site.get("positional") or []
        if pos and lines and child_module is not None:
            try:
                idx = child_module.get("port_order", []).index(port)
                if idx < len(lines):
                    return lines[idx]
            except Exception:
                pass
        return {"line": site.get("line"), "col": site.get("col"),
                "end_col": site.get("end_col"), "line_text": site.get("line_text", "")}

    def _trace_driver(self, spec: dict, transition: Optional[dict], module_override: Optional[dict] = None) -> dict:
        """Return {'origins': [...], 'chain': [...], 'transition':..., 'notes':...}."""
        wave = self.wave
        chain: List[dict] = []
        notes: List[str] = []
        full_path = spec["path"]
        width = spec.get("width")
        origins: List[dict] = []
        decl_info = None
        static = transition is None
        seen_paths = set()
        for hop in range(self.MAX_HOPS):
            if full_path in seen_paths:
                break
            seen_paths.add(full_path)
            inst, rem = self.design.deepest_instance(full_path)
            inst_path = inst["path"] if inst else ""
            module_name = inst.get("module") if inst else ""
            sig_name = rem.split(".")[-1] if rem else full_path.split(".")[-1]
            prefer_file = ""
            try:
                prefer_file = (inst.get("def") or {}).get("file", "") if inst else ""
            except Exception:
                prefer_file = ""
            module = self.design.module(module_name, prefer_file=prefer_file) if module_name else None
            if module_override is not None:
                module = module_override
                module_name = module.get("name", "")
                inst_path = spec.get("_inst_path", "") or inst_path
                sig_name = spec["name"]

            # ---- input port → parent's instantiation connection ----------
            pinfo = (module or {}).get("ports", {}).get(sig_name) if module else None
            if module is not None and pinfo is not None and pinfo.get("dir") == "input" and inst_path:
                parent_path = inst_path.rsplit(".", 1)[0] if "." in inst_path else ""
                inst_name = inst_path.rsplit(".", 1)[-1]
                parent_inst = self.design.instances() and next((x for x in self.design.instances() if x["path"] == parent_path), None)
                if parent_inst is not None:
                    parent_module = self.design.module(parent_inst.get("module", ""), prefer_file=(parent_inst.get("def") or {}).get("file", ""))
                    site = self._find_site(parent_module, inst_name, module_name) if parent_module else None
                    if site is not None:
                        expr = self._site_connection(site, sig_name, module)
                        if expr is not None:
                            expr_c = expr.strip()
                            expr_c = re.sub(r"^\((.*)\)$", r"\1", expr_c).strip()
                            # v0.31.0: jump to the CONNECTION line (`.port(expr)`)
                            # not the instance header line.  The header line made
                            # the jump look like "it landed on a module
                            # instantiation" (wrong place in the user's eyes).
                            cloc = self._site_conn_loc(site, sig_name, module)
                            cfile = site["file"]
                            cline = cloc.get("line") or site["line"]
                            ccol = cloc.get("col") if cloc.get("col") is not None else site["col"]
                            cend = cloc.get("end_col") if cloc.get("end_col") is not None else site["end_col"]
                            cltext = cloc.get("line_text") or site.get("line_text") or ""
                            if _SIMPLE_REF_RE.match(expr_c):
                                new_path = (parent_path + "." + expr_c) if parent_path and not expr_c.startswith(parent_path + ".") else expr_c
                                if expr_c == parent_path.split(".")[-1] + "." + sig_name:
                                    new_path = parent_path + "." + sig_name
                                chain.append({"kind": "port-input", "port": sig_name, "from": full_path,
                                              "to": new_path, "expr": expr_c, "file": cfile,
                                              "line": cline, "col": ccol,
                                              "end_col": cend, "parent_module": parent_module.get("name"),
                                              "line_text": cltext})
                                full_path = new_path
                                continue
                            # ---- expression or constant connection ------------
                            # v0.31.0 (after GPT-6.3 review):
                            #  * constant binding (`.port(1'b0)`, `2'b0`) → origin at
                            #    the connection line, labelled "父实例常量驱动";
                            #  * expression (`.reset(~rst_n)`, `{a,b}`, `x[3:0]`):
                            #    keep the connection as an intermediate hop and
                            #    FOLLOW the identifier whose value changed at the
                            #    same tick (value matching only ranks candidates,
                            #    it never proves causality).
                            idents = _expr_identifiers(expr_c)
                            if idents and wave is not None:
                                cand_paths = []
                                for ident in idents:
                                    p = (parent_path + "." + ident) if parent_path else ident
                                    try:
                                        sg = wave._by_path.get(p)
                                    except Exception:
                                        sg = None
                                    if sg is None:
                                        continue
                                    # lazy store: never force a scan for an auxiliary
                                    # operand just to rank/choose a candidate (static mode
                                    # is pure source analysis — no cache filter at all)
                                    if self.mode != "static":
                                        try:
                                            if not self.can_read_value(sg):
                                                continue
                                        except Exception:
                                            pass
                                    cand_paths.append((ident, p, sg))
                                follow = None
                                if len(cand_paths) == 1:
                                    follow = cand_paths[0]
                                elif len(cand_paths) > 1:
                                    tt = transition.get("t") if transition else None
                                    if tt is not None:
                                        for cand in cand_paths:
                                            try:
                                                ctr = wave.last_change(cand[2].id, tt)
                                            except Exception:
                                                ctr = None
                                            if ctr is not None and int(ctr.get("t", -1)) == int(tt):
                                                follow = cand
                                                break
                                    if follow is None:
                                        follow = cand_paths[0]
                                if follow is not None:
                                    _ident, new_path, _sg = follow
                                    chain.append({"kind": "expression", "port": sig_name, "expr": expr_c,
                                                  "from": full_path, "to": new_path, "ident": _ident,
                                                  "file": cfile, "line": cline, "col": ccol,
                                                  "end_col": cend, "parent_module": parent_module.get("name"),
                                                  "line_text": cltext})
                                    full_path = new_path
                                    # v0.31.0: the followed identifier has its OWN value
                                    # transition (e.g. ~a: n 1→0 @T but a 0→1 @T).  Re-base the
                                    # transition on it, otherwise the driver assignment of a
                                    # would be compared with n's new value and never match.
                                    try:
                                        w2 = getattr(_sg, "width", None)
                                        if w2:
                                            width = w2
                                        new_tr = self._transition(_sg.id)
                                        if new_tr and not new_tr.get("pending"):
                                            transition = new_tr
                                    except Exception:
                                        pass
                                    continue
                            is_const = _is_constant_expr(expr_c)
                            reason = (
                                "输入端口 %s 由父实例在实例化处接常量 `%s` 驱动（本模块内无赋值语句）" % (sig_name, expr_c)
                                if is_const else
                                "输入端口 %s 由父模块实例化连接表达式 `%s` 驱动（位于实例化处；依赖：%s）"
                                % (sig_name, expr_c, ", ".join(idents) or "—")
                            )
                            origin = {
                                "id": "%s@%s:%s:%s" % (full_path, cfile, cline, ccol),
                                "signal_path": full_path, "signal_name": sig_name, "signal_bit": None,
                                "name": sig_name, "kind": "port-connection", "op": "connection",
                                "file": cfile, "line": cline, "col": ccol,
                                "end_col": cend, "line_text": cltext,
                                "stmt_text": ".%s (%s)" % (sig_name, expr_c), "rhs": expr_c,
                                "lhs": sig_name, "module": parent_module.get("name") if parent_module else "",
                                "block": (parent_module.get("name") if parent_module else "") + " 实例化",
                                "block_line": None, "conds": [], "eval_tick": transition["t"] if transition else None,
                                "rhs_value": None, "rhs_width": None, "rhs_known": False,
                                "match": False, "active": True, "executed": True, "constant": bool(is_const),
                                "via": "constant" if is_const else "expression",
                                "deps": idents,
                                "score": 1000, "order": 0,
                                "reasons": [reason],
                                "confidence": "high",
                            }
                            origins = [origin]
                            decl_info = None
                            return {"origins": origins, "chain": chain, "decl": None, "notes": notes, "signal_name": sig_name}
            # ---- assignments in this module ------------------------------
            assigns = list((module or {}).get("assigns_by_name", {}).get(sig_name, []))
            if assigns:
                if static:
                    # v0.33.0 static primary semantics (GPT-6.3-Astra review):
                    #  * one write               → jump to that assignment;
                    #  * several writes in the SAME always/initial block
                    #                            → jump to the block header and
                    #                              highlight every write (jumping to
                    #                              `if (!rst_n) q <= 0;` alone was
                    #                              misleading before the waveform
                    #                              replay had refined the result);
                    #  * independent drivers     → first write + grouped list.
                    self._collect_deps(assigns, inst_path, module)
                    evaluated = self._eval_assigns(assigns, None, inst_path, module, full_path, width)
                    first = self._first_static(assigns)
                    for o in evaluated:
                        # unknown ≠ not executed: without the waveform replay we
                        # simply do not know which write ran (GPT review, v0.33.0)
                        o["executed"] = None
                        o["score"] = 0
                        o["static"] = True
                    by_line = {int((a.get("block") or {}).get("line") or 0) for a in assigns}
                    all_blocked = all(bool((a.get("block") or {}).get("line")) for a in assigns)
                    same_block = all_blocked and len(by_line) == 1 and len(assigns) > 1
                    if same_block:
                        blk_line = int(next(iter(by_line)))
                        header = ""
                        for a in assigns:
                            if (a.get("block") or {}).get("line"):
                                header = (a.get("block") or {}).get("header") or ""
                                break
                        col = self._block_col(assigns[0].get("file"), blk_line, header)
                        writes = [{"line": int(a.get("line") or 0), "col": int(a.get("col") or 0),
                                   "end_col": int(a.get("end_col") or 0),
                                   "stmt_text": a.get("stmt_text") or a.get("line_text") or ""}
                                  for a in assigns]
                        writes.sort(key=lambda w: (w["line"], w["col"]))
                        for o, a in zip(evaluated, assigns):
                            o["score"] = 900
                            o["static_primary"] = False
                            o["reasons"] = [
                                "没有可用波形跳变 → 同一 always 块（第 %d 行）内有 %d 处写入：已跳到块头并高亮全部写入；波形回放会再细化到实际执行的那条" % (blk_line, len(assigns))]
                        # the block header is the primary jump target
                        evaluated[0]["block_jump"] = {
                            "file": assigns[0].get("file") or self.file,
                            "line": blk_line, "col": col, "header": header,
                            "block": header, "writes": writes,
                            "reason": "同一 always 块（%s，第 %d 行）内有 %d 处写入 → 跳到块头并高亮全部写入；有波形时再细化到实际执行的那条" % (header or "always", blk_line, len(assigns)),
                        }
                    else:
                        for i, (o, a) in enumerate(zip(evaluated, assigns)):
                            is_first = (int(a.get("line") or 0), int(a.get("col") or 0)) == (int(first.get("line") or 0), int(first.get("col") or 0))
                            o["executed"] = None
                            o["score"] = 1000 if is_first else 0
                            if is_first:
                                o["static_primary"] = True
                                o["reasons"] = ["没有可用波形跳变 → 跳到第一个赋值位置（%s）" % first["kind"]]
                            else:
                                o["reasons"] = ["静态候选（源码顺序第 %d 个赋值位置）" % (i + 1)]
                    origins = evaluated
                else:
                    # v0.33.0: also remember the guard/RHS ids on the dynamic
                    # path — if the target is cached but a dependency is not yet,
                    # the caller stays "pending" until the batch extraction lands.
                    self._collect_deps(assigns, inst_path, module)
                    origins = self._eval_assigns(assigns, transition, inst_path, module, full_path, width)
                decl_info = (module or {}).get("decls", {}).get(sig_name)
                return {"origins": origins, "chain": chain, "decl": decl_info, "notes": notes, "signal_name": sig_name}

            # ---- internal wire driven by a child instance's output port ---
            descended = False
            if module is not None:
                for ins in module.get("instances", []):
                    child_name = next((p for p, e in (ins.get("connections") or {}).items()
                                       if _clean(e).strip("() ") == sig_name or e.strip() == sig_name), None)
                    if child_name is None:
                        continue
                    child_mod = self.design.module(ins["module"])
                    cinfo = (child_mod or {}).get("ports", {}).get(child_name) if child_mod else None
                    if cinfo is not None and cinfo.get("dir") in ("output", "inout"):
                        new_path = (inst_path + "." + ins["instance"] + "." + child_name) if inst_path else (ins["instance"] + "." + child_name)
                        chain.append({"kind": "output-port", "port": child_name, "from": full_path,
                                      "to": new_path, "instance": ins["instance"], "module": ins["module"],
                                      "file": ins["file"], "line": ins["line"], "col": ins["col"],
                                      "end_col": ins["end_col"], "line_text": ins["line_text"]})
                        full_path = new_path
                        descended = True
                        break
            if descended:
                continue
            # ---- no assignment / no driver --------------------------------
            decl_info = (module or {}).get("decls", {}).get(sig_name)
            if decl_info is None and (module or {}).get("ports", {}).get(sig_name) is not None:
                pinfo2 = module["ports"][sig_name]
                decl_info = {"name": sig_name, "line": pinfo2.get("line"), "col": pinfo2.get("col"),
                             "end_col": pinfo2.get("end_col"), "file": module.get("file"),
                             "line_text": ""}
            break
        return {"origins": origins, "chain": chain, "decl": decl_info, "notes": notes,
                "signal_name": sig_name}

    # ---- public entry ------------------------------------------------------
    def run(self) -> dict:
        text = self.text
        base = {"ok": True, "text": text, "file": self.file or None, "tick": self.tick,
                "signals": [], "origins": [], "best": None, "mode": "sigtrace",
                "chain": [], "static": False, "notes": [], "cursor": None}
        if not text or len(text) > 200:
            return base
        wave = self.wave
        specs: List[dict] = []
        try:
            idx = self.session.index
        except Exception:
            idx = None
        if wave is not None and self.tick is not None:
            try:
                self.tick = max(int(wave.start_time), min(int(wave.end_time), int(self.tick)))
            except Exception:
                pass
        base["tick"] = self.tick
        # ---- candidate signals from the token / explicit path -----------
        cand_sigs: List[Any] = []
        if self.signal_path and wave is not None:
            sp = self.signal_path
            sig = None
            try:
                sig = wave._by_path.get(sp)
            except Exception:
                sig = None
            if sig is None:
                m = re.match(r"^(.*)\[(\d+)\]$", sp)
                if m:
                    sig = wave._by_path.get(m.group(1))
            if sig is not None:
                cand_sigs = [sig]
        if not cand_sigs and wave is not None:
            tok = self._token(self.file, self.line, self.col, text) if (self.file and self.line) else None
            if tok is None and self.file:
                # token columns may be stale after edits: match by line/text only
                try:
                    for t in (getattr(idx, "tokens_by_file", {}) or {}).get(self.file) or []:
                        if t.get("text") == text and (self.line in (0, int(t.get("line") or 0))):
                            tok = t
                            break
                except Exception:
                    pass
            cand_sigs = self._token_targets(tok)
            if not cand_sigs and self.instance:
                try:
                    s = wave._by_path.get(self.instance + "." + text)
                    if s is not None:
                        cand_sigs = [s]
                except Exception:
                    pass
            chosen = self._pick_target(cand_sigs)
            cand_sigs = [chosen] if chosen is not None else []
        for sig in cand_sigs:
            spec = self._base_spec(sig)
            specs.append(spec)

        # ---- static target (token not in the waveform / no waveform) ----
        static_module: Optional[dict] = None
        if not specs:
            mod = self.design.module_at(self.file, self.line) if self.file else None
            if mod is None and self.file:
                mods = (self.design.model(self.file).get("modules") or [])
                if len(mods) == 1:
                    mod = mods[0]
            static_module = mod
            if mod is not None:
                inst_path = self.instance or ""
                if inst_path:
                    # use the module of the given instance when it matches
                    it = next((x for x in self.design.instances() if x["path"] == inst_path), None)
                    prefer = (it.get("def") or {}).get("file", "") if it else ""
                    m2 = self.design.module(inst_path.rsplit(".", 1)[-1] if inst_path else "", prefer)
                specs.append({"id": None, "path": (inst_path + "." + text) if inst_path else text,
                              "name": text, "width": None, "bit": None, "from": "static",
                              "_inst_path": inst_path})

        if not specs:
            base["notes"] = ["没有找到信号 %s 的波形信号或所在模块（未打开源码 / 索引不可用）" % text]
            return base

        all_origins: List[dict] = []
        all_chain: List[dict] = []
        sig_out: List[dict] = []
        best = None
        any_static = False
        pending_any = False
        pending_signal = None
        for spec in specs:
            transition = None
            pending_here = False
            if spec["id"] is not None and self.tick is not None:
                transition = self._transition(spec["id"])
                if transition is not None and transition.get("pending"):
                    # v0.31.0: lazy-store signal not extracted yet — return the
                    # static candidates NOW (no 13 GB scan in-request), start the
                    # background extraction, and mark pending so the UI can poll.
                    pending_here = True
                    pending_any = True
                    pending_signal = spec["path"]
                    transition = None
            static_mode = transition is None
            any_static = any_static or static_mode
            res = self._trace_driver(spec, transition, static_module if spec.get("from") == "static" else None)
            origins = res["origins"]
            chain = res["chain"]
            decl = res.get("decl")
            if not origins and decl is not None:
                # last resort: declaration location
                o = {
                    "id": "%s@decl:%s:%s" % (spec["path"], decl.get("file"), decl.get("line")),
                    "signal_path": spec["path"], "signal_name": spec["name"], "signal_bit": None,
                    "name": spec["name"], "kind": "declaration", "op": "",
                    # v0.31.0: the declaration knows its own file — never emit an
                    # empty best.file (it made the jump a no-op).
                    "file": decl.get("file") or self.file or (static_module or {}).get("file", ""),
                    "line": decl.get("line"),
                    "col": decl.get("col"), "end_col": decl.get("end_col"), "line_text": decl.get("line_text", ""),
                    "stmt_text": decl.get("line_text", ""), "rhs": "", "lhs": spec["name"],
                    "module": (static_module or {}).get("name"), "block": None, "block_line": None,
                    "conds": [], "eval_tick": None, "rhs_value": None, "rhs_width": None,
                    "rhs_known": False, "match": False, "active": None, "executed": False,
                    "score": 0, "order": 0,
                    "reasons": ["没有找到对 %s 的赋值语句，已定位到声明处" % spec["name"]],
                }
                origins = [o]
            # signal entry (v0.9-compatible shape)
            try:
                raw_now = wave.value_at(spec["id"], self.tick) if (wave is not None and spec["id"] is not None and self.tick is not None and not pending_here) else None
            except Exception:
                raw_now = None
            if transition is not None:
                t_out = {"t": transition["t"], "at": transition["at"], "dt": transition["dt"],
                         "prev": transition["prev"], "next": transition["next"],
                         "prev_raw": transition["prev"], "next_raw": transition["next"]}
            else:
                t_out = {"t": None, "at": False, "dt": None, "prev": None,
                         "next": raw_now, "prev_raw": None, "next_raw": raw_now}
            sig_out.append({
                "id": spec["id"], "path": spec["path"], "name": spec["name"], "width": spec.get("width"),
                "bit": None, "value": raw_now, "value_int": _bits_to_int(str(raw_now)) if raw_now is not None else None,
                "transition": t_out, "origin_count": len(origins),
                "match_count": sum(1 for o in origins if o.get("match") or o.get("executed")),
                "origins": origins, "priority": 0,
                "module": res.get("module") or (static_module or {}).get("name"),
                "chain": chain, "static": static_mode,
            })
            for o in origins:
                all_origins.append(o)
            all_chain.extend(chain)
            if best is None and origins:
                o = origins[0]
                bj = o.get("block_jump")
                if bj:
                    # v0.33.0: same-always-block static target → block header
                    best = {"signal_path": spec["path"], "file": bj.get("file") or o["file"],
                            "line": bj["line"], "col": bj.get("col", 0),
                            "end_col": bj.get("col", 0) + len("always"),
                            "origin_id": None, "match": False, "executed": False,
                            "score": 900, "kind": "block", "block": bj.get("block"),
                            "writes": bj.get("writes") or [], "reason": bj.get("reason", "")}
                else:
                    best = {"signal_path": spec["path"], "file": o["file"], "line": o["line"], "col": o["col"],
                            "end_col": o["end_col"], "origin_id": o["id"],
                            "match": bool(o.get("match")), "executed": bool(o.get("executed")),
                            "score": o.get("score", 0), "kind": o.get("kind"),
                            "reason": (o["reasons"][0] if o.get("reasons") else "")}
            if static_mode:
                if best and best.get("kind") == "block":
                    self.notes.append("游标 A 处之前没有发生数值跳变 → 同一 always 块内有多处写入，已定位到 always 块头并高亮全部写入"
                                      if spec["id"] is not None else
                                      "未载入波形 → 同一 always 块内有多处写入，已定位到 always 块头并高亮全部写入")
                else:
                    self.notes.append("游标 A 处之前没有发生数值跳变 → 已定位到第一个赋值位置" if spec["id"] is not None
                                      else "未载入波形 → 已定位到第一个赋值位置")
                if pending_here:
                    self.notes[-1] = "该信号尚未按需提取（大 VCD）→ 已先在后台提取，这里先显示第一个赋值；提取完成后会自动重试"
        # ---- v0.33.0: one-pass batch prefetch (target + cond/RHS deps) -----
        # v0.33.0: the target may already be cached (e.g. from an earlier trace)
        # while a guard/RHS dependency is not → keep polling (pending) until the
        # batch extraction has landed, instead of returning a half-evaluated
        # dynamic answer ("candidate") that would never be refined again.
        deps_missing = self._missing_dep_refs()
        pending_deps = bool(pending_any) and not bool(deps_missing)
        prefetched = self._prefetch_lazy(specs)
        pending_deps = bool(prefetched) and not pending_deps
        if prefetched or deps_missing:
            pending_any = True
            if not pending_signal:
                pending_signal = (best or {}).get("signal_path") or text
        elif pending_any:
            # v0.34.0 (GPT-6.3-Astra P0): nothing is queued/running and no dep is
            # schedulable → the target or its deps are terminal-failed (bounded
            # retries / deadline).  Stop polling and answer with what we have.
            pending_any = False
            pending_signal = None
            self.notes.append(
                "目标信号或条件/RHS 依赖提取失败或已超时 → 以当前可用信息给出结果（相关条件/RHS 按未知处理），不再等待；可再次双击重试")
            try:
                base["extract_failed"] = sorted(self._extract_failed(getattr(self.wave, "store", None)))
            except Exception:
                pass
        base["signals"] = sig_out
        base["origins"] = all_origins
        base["best"] = best
        base["chain"] = all_chain
        base["static"] = any_static
        base["notes"] = self.notes
        base["pending_refs"] = list(prefetched)
        base["pending_count"] = len(prefetched)
        base["pending_deps_only"] = bool(pending_deps)
        # ---- v0.30.0 result contract (after GPT-6.3-Astra's review) ----------
        # status: inferred  = waveform replay points to one executed statement
        #                     whose RHS matches the new value (high confidence);
        #         candidate = several statements / static first-assignment guess;
        #         unknown   = guards or RHS could not be evaluated at all.
        # NOTE: a VCD/FSDB only records values, never *which* statement ran — so
        # even a unique RHS match is "inferred", never "confirmed".
        best_o = all_origins[0] if all_origins else None
        conf = (best_o or {}).get("confidence") or "low"
        if not all_origins:
            status = "unknown"
            reason = "没有找到可用的赋值语句"
        elif any_static:
            status = "candidate"
            if best and best.get("kind") == "block":
                reason = best.get("reason") or "同一 always 块内有多处写入 → 已跳到块头并高亮全部写入（启发式，全部候选已列出）"
            else:
                reason = "没有可用波形跳变 → 按源码顺序给出第一个赋值（启发式，全部候选已列出）"
        elif best_o and best_o.get("executed") and conf == "high":
            status = "inferred"
            _tr = ((sig_out[0].get("transition") or {}) if sig_out else {})
            _prev, _next = _tr.get("prev"), _tr.get("next")
            reason = ("波形回放：分支条件成立且 RHS 求值 = %s，等于变化后的新值（%s → %s）"
                      % (best_o.get("rhs_value"), _prev, _next))
        elif best_o and best_o.get("executed"):
            status = "candidate"
            reason = "已定位到实际执行的分支，但 RHS / 驱动源存在不确定性（见 reasons）"
        else:
            status = "unknown"
            reason = "无法在游标前最近一次变化处判定实际执行的赋值语句"
        base["status"] = status
        base["confidence"] = conf
        base["pending"] = bool(pending_any)
        base["pending_signal"] = pending_signal
        base["primary"] = best
        base["candidates"] = all_origins
        base["reason"] = reason
        base["evidence"] = {
            "signal": (best or {}).get("signal_path") if best else None,
            "tick": self.tick,
            "transition": (sig_out[0].get("transition") if sig_out else None),
            "executed": bool(best and best.get("executed")),
            "match": bool(best and best.get("match")),
            "confidence": conf,
            "multi_driver": bool(best_o and best_o.get("multi_driver")),
            "delay": bool(best_o and best_o.get("delay")),
            "static": any_static,
        }
        if pending_any:
            # the static answer is only provisional — the real (dynamic) trace
            # runs once the background extraction finishes.
            base["status"] = "pending"
            if best and best.get("kind") == "block":
                base["status"] = "pending"
            base["reason"] = ("信号尚未按需提取（大 VCD）→ 正在后台一次扫描提取目标信号与条件/RHS 依赖，完成后自动重新追踪"
                              if base.get("pending_deps_only") else
                              "信号及其条件/RHS 依赖尚未按需提取（大 VCD）→ 正在后台一次扫描提取，完成后自动重新追踪")
        if not all_origins:
            base["notes"].append("没有找到可用的赋值语句")
        # v0.34.0: terminal-failed dependency → evaluated as "unknown"; tell the user
        try:
            if (not pending_any and not any_static and self._dep_sids and self.wave is not None):
                store = getattr(self.wave, "store", None)
                if store is not None and getattr(store, "lazy", False):
                    failed = self._extract_failed(store)
                    width = getattr(store, "_width", {}) or {}
                    miss: List[str] = []
                    for sid in self._dep_sids:
                        try:
                            r = self.wave._store_ref(sid)
                        except Exception:
                            continue
                        if r and r in width and r in failed and not store.has_cached(r):
                            miss.append(r)
                    if miss:
                        base["notes"].append(
                            "有 %d 个条件/RHS 依赖信号提取失败（%s）→ 相关条件/RHS 按未知处理，置信度可能降低"
                            % (len(miss), "、".join(miss[:6])))
                        base["deps_failed"] = miss
        except Exception:
            pass
        return base


def trace_data(session, text: str, file: str = "", line: int = 0, col: int = 0,
               tick: Optional[int] = None, signal_path: str = "", instance: str = "",
               mode: str = "auto") -> dict:
    """v0.29.0 signal trace entry point (see module docstring).

    v0.30.0: results are cached per (design revision, wave, request) so that
    re-clicking the same signal at the same tick is free."""
    key = None
    try:
        w = session.wave
        wtick = int(tick) if tick is not None else None
        key = (id(session), design_rev(session), id(w) if w is not None else 0,
               text, (file or "").replace("\\", "/"), int(line or 0), int(col or 0),
               wtick, (signal_path or "").strip(), (instance or "").strip(),
               (mode or "auto").strip().lower())
        hit = _cache_get(key)
        if hit is not None:
            return hit
    except Exception:
        key = None
    try:
        t = _Tracer(session, text, file=file, line=line, col=col, tick=tick,
                    signal_path=signal_path, instance=instance, mode=(mode or "auto"))
        res = t.run()
        # v0.31.0: a "pending" result is only a provisional static answer (the
        # lazy signal is being extracted in the background) → never cache it,
        # otherwise the client's retry poll would keep seeing "pending".
        if key is not None and not res.get("pending"):
            _cache_put(key, res)
        return res
    except Exception as e:  # noqa: BLE001 — never break the UI on a trace
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "text": text,
                "file": file or None, "tick": tick, "signals": [], "origins": [], "best": None,
                "mode": "sigtrace", "chain": [], "notes": ["追踪失败：%s" % e]}


def module_sites(session, module_name: str) -> dict:
    """All instantiation sites of ``module_name`` (v0.29.0 requirement 5)."""
    d = get_design(session)
    name = (module_name or "").strip()
    sites = d.sites(name)
    defn = d.module_def(name)
    return {"ok": True, "module": name, "def": defn, "sites": sites, "count": len(sites)}
