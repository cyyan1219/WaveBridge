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

def parse_file_model(path: str, text: str) -> dict:
    """Parse one source file into modules / ports / instances / assignments."""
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
                              rhs: str, node, loc_node) -> None:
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
            a = {
                "name": lhs_name, "lhs": lhs_name + (select or ""), "rhs": rhs or "", "op": op,
                "kind": kind, "file": path, "module": name, "line": line, "col": col,
                "end_col": col + len(lhs_name), "line_text": line_text, "stmt_text": stmt,
                "select": select, "concat": select == "concat",
                "block": dict(blk) if blk else None,
                "conds": [dict(c) for c in st.get("conds", [])],
                "continuous": bool(st.get("cont")),
                "order": len(mod["assigns"]),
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
            op = "<=" if kind == "nonblocking" else "="
            try:
                ot = getattr(node, "operatorToken", None)
                if ot is not None:
                    op = _token_text_clean(ot) or op
            except Exception:
                pass
            m = _SIMPLE_LHS_RE.match(lhs)
            if m:
                add_origin_assign(m.group(1), (m.group(2) or None), op, kind, rhs, node, left)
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
                    add_origin_assign(nm, "concat", op, kind, rhs, node, left)
                return
            # bit/part select with a simple base: q[3:0] <= ...  → name q, select [3:0]
            m2 = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)\s*(\[[^\]]+\])$", lhs)
            if m2:
                add_origin_assign(m2.group(1), m2.group(2), op, kind, rhs, node, left)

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
                old = (st["block"], st["conds"], st["proc"])
                st["block"] = {"header": header, "line": hline, "clocked": clocked}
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
                    prior: List[str] = []
                    handled_any = False
                    for it in items:
                        ik = _kind(it)
                        clause = getattr(it, "clause", None)
                        if "Default" in ik:
                            cond_text = ""
                            if prior and case_expr and not wildcard:
                                cond_text = " && ".join("!(%s == %s)" % (case_expr, e) for e in prior)
                            prev_len = len(st["conds"])
                            if cond_text:
                                st["conds"].append({"text": cond_text, "negate": False, "line": _safe_line(ctx, it)})
                            if _is_node(clause):
                                walk(clause)
                            elif isinstance(clause, (list, tuple)):
                                for cc in clause:
                                    if _is_node(cc):
                                        walk(cc)
                            del st["conds"][prev_len:]
                            handled_any = True
                            continue
                        exprs = []
                        try:
                            for e in (getattr(it, "expressions", None) or []):
                                if _is_node(e):
                                    exprs.append(_clean(_raw(e)))
                        except Exception:
                            exprs = []
                        prev_len = len(st["conds"])
                        if exprs and case_expr and not wildcard:
                            cond_text = " || ".join("(%s == %s)" % (case_expr, e) for e in exprs)
                            st["conds"].append({"text": cond_text, "negate": False, "line": _safe_line(ctx, it)})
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
                        if "Named" in ck:
                            pn = _tok_text(getattr(c, "name", None))
                            if not pn:
                                mm = re.match(r"\.\s*([A-Za-z_][\w$]*)", _clean(_raw(c)))
                                pn = mm.group(1) if mm else ""
                            if pn:
                                conns[pn] = etxt
                                last_named = pn
                        elif "Ordered" in ck or "Positional" in ck:
                            # empty positional connection: text may hold only ',' tokens
                            ct = _clean(_raw(c))
                            if etxt or (ct and ct not in (",", ".", "")):
                                pos.append(etxt)
                            else:
                                pos.append("")
                            last_named = None
                        elif "Wildcard" in ck:
                            conns["*"] = "*"
                    mod["instances"].append({
                        "parent_module": name, "instance": iname, "module": typ,
                        "file": path, "line": iline, "col": icol, "end_col": icol + len(typ),
                        "connections": conns, "positional": pos, "line_text": ltext,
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


def file_model(path: str, text: str) -> dict:
    try:
        st = os.stat(path)
        key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (os.path.normcase(os.path.abspath(path)), 0, len(text))
    with _FILE_CACHE_LOCK:
        hit = _FILE_CACHE.get(key)
    if hit is not None:
        return hit
    model = parse_file_model(path, text)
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
        m = file_model(self.abs_path(rel), txt)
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

    def modules_named(self, name: str) -> List[dict]:
        name = (name or "").strip()
        if not name:
            return []
        out = []
        # fast path: locate files that declare this module by regex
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
        for m in self.all_models():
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
# Scope-aware expression environment
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Tracer
# ---------------------------------------------------------------------------

class _Tracer:
    MAX_HOPS = 10

    def __init__(self, session, text: str, file: str = "", line: int = 0, col: int = 0,
                 tick: Optional[int] = None, signal_path: str = "", instance: str = ""):
        self.session = session
        self.design = Design(session)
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

    # ---- transition --------------------------------------------------------
    def _transition(self, sid: str) -> Optional[dict]:
        if self.wave is None or self.tick is None:
            return None
        try:
            start = int(self.wave.start_time)
            end = int(self.wave.end_time)
        except Exception:
            start, end = 0, int(self.tick or 0)
        t = max(start, min(end, int(self.tick)))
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
            if kind == "nonblocking" and clocked:
                ticks = [T - 1, T]
            elif kind == "decl":
                ticks = [T, T - 1]
            else:
                ticks = [T, T - 1]
            ticks = [x for x in ticks if x >= int(self.wave.start_time)]
            if not ticks:
                ticks = [T]
            chosen = None
            evaluated = []
            for _ti, et in enumerate(ticks):
                env = ScopeEnv(self, self.wave, inst_path, et, module.get("params") if module else {})
                cond_ok: Optional[bool] = True
                cdetail = []
                for c in a.get("conds") or []:
                    ok: Optional[bool] = None
                    try:
                        cv, _cw = env.eval(c["text"])
                    except EvalError:
                        cv = None
                    except Exception:
                        cv = None
                    if cv is not None:
                        ok = (cv == 0) if c.get("negate") else (cv != 0)
                    cdetail.append({"text": c["text"], "negate": bool(c.get("negate")), "value": cv, "ok": ok})
                    if ok is False:
                        cond_ok = False
                    elif ok is None and cond_ok is not False:
                        cond_ok = None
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
                if rhs_known and not a.get("concat") and not a.get("select"):
                    try:
                        new_i = _bits_to_int(str(transition["next"]))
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
                            if _SIMPLE_REF_RE.match(expr_c):
                                new_path = (parent_path + "." + expr_c) if parent_path and not expr_c.startswith(parent_path + ".") else expr_c
                                if expr_c == parent_path.split(".")[-1] + "." + sig_name:
                                    new_path = parent_path + "." + sig_name
                                chain.append({"kind": "port-input", "port": sig_name, "from": full_path,
                                              "to": new_path, "expr": expr_c, "file": site["file"],
                                              "line": site["line"], "col": site["col"],
                                              "end_col": site["end_col"], "parent_module": parent_module.get("name"),
                                              "line_text": site["line_text"]})
                                full_path = new_path
                                continue
                            # driven by a constant / expression at the instantiation site
                            origin = {
                                "id": "%s@%s:%s:%s" % (full_path, site["file"], site["line"], site["col"]),
                                "signal_path": full_path, "signal_name": sig_name, "signal_bit": None,
                                "name": sig_name, "kind": "port-connection", "op": "connection",
                                "file": site["file"], "line": site["line"], "col": site["col"],
                                "end_col": site["end_col"], "line_text": site["line_text"],
                                "stmt_text": ".%s (%s)" % (sig_name, expr_c), "rhs": expr_c,
                                "lhs": sig_name, "module": parent_module.get("name") if parent_module else "",
                                "block": (parent_module.get("name") if parent_module else "") + " 实例化",
                                "block_line": None, "conds": [], "eval_tick": transition["t"] if transition else None,
                                "rhs_value": None, "rhs_width": None, "rhs_known": False,
                                "match": False, "active": True, "executed": True, "constant": False,
                                "score": 1000, "order": 0,
                                "reasons": ["输入端口 %s 由父模块实例化连接表达式 `%s` 驱动（不是本模块内赋值）" % (sig_name, expr_c)],
                            }
                            origins = [origin]
                            decl_info = None
                            return {"origins": origins, "chain": chain, "decl": None, "notes": notes, "signal_name": sig_name}
            # ---- assignments in this module ------------------------------
            assigns = list((module or {}).get("assigns_by_name", {}).get(sig_name, []))
            if assigns:
                if static:
                    first = self._first_static(assigns)
                    evaluated = self._eval_assigns([first], None, inst_path, module, full_path, width)
                    for o in evaluated:
                        o["executed"] = True
                        o["score"] = 1000
                        o["reasons"] = ["没有可用波形跳变 → 跳到第一个赋值位置（%s）" % first["kind"]]
                    origins = evaluated
                else:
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
        for spec in specs:
            transition = None
            if spec["id"] is not None and self.tick is not None:
                transition = self._transition(spec["id"])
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
                    "file": self.file or (static_module or {}).get("file", ""), "line": decl.get("line"),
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
                raw_now = wave.value_at(spec["id"], self.tick) if (wave is not None and spec["id"] is not None and self.tick is not None) else None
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
                best = {"signal_path": spec["path"], "file": o["file"], "line": o["line"], "col": o["col"],
                        "end_col": o["end_col"], "origin_id": o["id"],
                        "match": bool(o.get("match")), "executed": bool(o.get("executed")),
                        "score": o.get("score", 0), "kind": o.get("kind"),
                        "reason": (o["reasons"][0] if o.get("reasons") else "")}
            if static_mode:
                self.notes.append("游标 A 处之前没有发生数值跳变 → 已定位到第一个赋值位置" if spec["id"] is not None
                                  else "未载入波形 → 已定位到第一个赋值位置")
        base["signals"] = sig_out
        base["origins"] = all_origins
        base["best"] = best
        base["chain"] = all_chain
        base["static"] = any_static
        base["notes"] = self.notes
        if not all_origins:
            base["notes"].append("没有找到可用的赋值语句")
        return base


def trace_data(session, text: str, file: str = "", line: int = 0, col: int = 0,
               tick: Optional[int] = None, signal_path: str = "", instance: str = "") -> dict:
    """v0.29.0 signal trace entry point (see module docstring)."""
    try:
        t = _Tracer(session, text, file=file, line=line, col=col, tick=tick,
                    signal_path=signal_path, instance=instance)
        return t.run()
    except Exception as e:  # noqa: BLE001 — never break the UI on a trace
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "text": text,
                "file": file or None, "tick": tick, "signals": [], "origins": [], "best": None,
                "mode": "sigtrace", "chain": [], "notes": ["追踪失败：%s" % e]}


def module_sites(session, module_name: str) -> dict:
    """All instantiation sites of ``module_name`` (v0.29.0 requirement 5)."""
    d = Design(session)
    name = (module_name or "").strip()
    sites = d.sites(name)
    defn = d.module_def(name)
    return {"ok": True, "module": name, "def": defn, "sites": sites, "count": len(sites)}
