"""v0.9 data-aware source trace ("信号追踪").

Given a source identifier (the token the user double-clicked), a cursor time
``tick`` and (optionally) a waveform signal, work out *where the value at the
cursor came from*:

1. For every waveform signal the token maps to, find the value at ``tick`` and
   the transition that produced it (``prev -> next`` at time ``t``).
2. Statically scan the run's source files for procedural assignments
   (``=`` / ``<=``) and continuous assigns (``assign``) whose left-hand side is
   that signal.  For each candidate remember the enclosing ``always`` header
   and the ``if``/``else`` conditions that guard it.
3. Evaluate the guard conditions and the right-hand side expression with the
   waveform values around the transition (Verilog subset evaluator, no eval()):
     * non-blocking assignments in a clocked always block are evaluated one
       tick *before* the edge (pre-edge values), matching simulation
       semantics;
     * blocking / combinational assignments are evaluated at the transition
       tick itself.
   A candidate whose RHS value equals the observed new value and whose guards
   hold is a *match* and is ranked first.

The result also carries every candidate ("多个源头") so the UI can show the
full list in the 信号追踪 sheet while auto-jumping to the best one.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

# --------------------------------------------------------------------------
# Verilog expression subset: tokenizer + recursive-descent evaluator
# --------------------------------------------------------------------------

class EvalError(Exception):
    pass


_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<based>\d[\d_]*\s*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+)
  | (?P<based2>'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+)
  | (?P<unsized>'[01xXzZ])
  | (?P<num>\d[\d_]*(?:\.\d+)?)
  | (?P<ident>\$?[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><<<|>>>|<<|>>|===|!==|==|!=|<=|>=|&&|\|\||~\^|\^~|[-+*/%&|^~!?:(),{}\[\]<>])
""", re.X)


def _tokenize(text: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise EvalError(f"无法识别的字符 {text[pos:pos + 8]!r}")
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "ws":
            continue
        if kind == "based":
            out.append(("lit", val))
        elif kind == "based2":
            out.append(("lit", val))
        elif kind == "unsized":
            out.append(("lit", val))
        elif kind == "num":
            out.append(("num", val))
        elif kind == "ident":
            out.append(("ident", val))
        else:
            out.append(("op", val))
    return out


def _parse_literal(tok: str) -> Tuple[Optional[int], int]:
    """Return (value or None when x/z, width)."""
    t = tok.replace("_", "").replace(" ", "")
    if t in ("'0", "'1"):
        return (0 if t == "'0" else 1, 1)
    if t in ("'x", "'X", "'z", "'Z"):
        return (None, 1)
    m = re.match(r"^(\d+)?'([sS]?)([bBoOdDhH])([0-9a-fA-FxXzZ?]+)$", t)
    if m:
        width = int(m.group(1)) if m.group(1) else None
        base = m.group(3).lower()
        digits = m.group(4).replace("?", "x")
        if width is None:
            width = 32
        if any(c in digits.lower() for c in "xz"):
            return (None, width)
        try:
            v = int(digits, {"b": 2, "o": 8, "d": 10, "h": 16}[base])
        except ValueError:
            return (None, width)
        return (v & ((1 << width) - 1), width)
    if re.match(r"^\d+$", t):
        return (int(t), None)
    return (None, None)


def _bits_to_int(bits: str) -> Optional[int]:
    """Convert a raw waveform bit string to an int; None when x/z present."""
    s = str(bits or "").strip().lower()
    if not s:
        return None
    if any(c not in "01" for c in s):
        return None
    return int(s, 2)


def _mask(width: Optional[int]) -> Optional[int]:
    return None if width is None else (1 << width) - 1


def _fit(v: int, width: Optional[int]) -> int:
    if width is None:
        return v
    return v & ((1 << width) - 1)


class _Parser:
    """Recursive-descent evaluator over the token list.

    ``resolve(name)`` returns ``(value:int|None, width:int|None)`` for an
    identifier (signal value at the evaluation tick, or a parameter).  Raises
    ``EvalError`` when unresolved / unsupported.
    """

    def __init__(self, tokens: List[Tuple[str, str]], resolve: Callable[[str], Tuple[Optional[int], Optional[int]]]):
        self.toks = tokens
        self.i = 0
        self.resolve = resolve

    # -- token helpers -----------------------------------------------------
    def peek(self) -> Optional[Tuple[str, str]]:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def peek_op(self, *ops: str) -> bool:
        t = self.peek()
        return bool(t and t[0] == "op" and t[1] in ops)

    def take(self) -> Tuple[str, str]:
        if self.i >= len(self.toks):
            raise EvalError("表达式不完整")
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect_op(self, op: str) -> None:
        t = self.take()
        if t[0] != "op" or t[1] != op:
            raise EvalError(f"期望 {op!r}，得到 {t[1]!r}")

    # -- grammar -----------------------------------------------------------
    def parse(self) -> Tuple[Optional[int], Optional[int]]:
        v = self.ternary()
        if self.i < len(self.toks):
            raise EvalError(f"多余的符号 {self.toks[self.i][1]!r}")
        return v

    def ternary(self):
        cond = self.logical_or()
        if self.peek_op("?"):
            self.take()
            a = self.ternary()
            self.expect_op(":")
            b = self.ternary()
            if cond[0] is None:
                return (None, a[1] if a[1] is not None else b[1])
            return _fit(a[0], a[1] if a[1] is not None else b[1]) if cond[0] else _fit(b[0], a[1] if a[1] is not None else b[1])
        return cond

    def _binary(self, sub, ops, fn):
        left = sub()
        while True:
            t = self.peek()
            if not (t and t[0] == "op" and t[1] in ops):
                break
            op = self.take()[1]
            right = sub()
            left = fn(op, left, right)
        return left

    def logical_or(self):
        return self._binary(self.logical_and, ("||",), _ev_logical)

    def logical_and(self):
        return self._binary(self.bit_or, ("&&",), _ev_logical)

    def bit_or(self):
        return self._binary(self.bit_xor, ("|",), _ev_bit)

    def bit_xor(self):
        return self._binary(self.bit_and, ("^",), _ev_bit)

    def bit_and(self):
        return self._binary(self.equality, ("&",), _ev_bit)

    def equality(self):
        return self._binary(self.relational, ("==", "!=", "===", "!=="), _ev_cmp)

    def relational(self):
        return self._binary(self.shift, ("<", "<=", ">", ">="), _ev_cmp)

    def shift(self):
        return self._binary(self.additive, ("<<", ">>", "<<<", ">>>"), _ev_shift)

    def additive(self):
        return self._binary(self.multiplicative, ("+", "-"), _ev_arith)

    def multiplicative(self):
        return self._binary(self.unary, ("*", "/", "%"), _ev_arith)

    def unary(self):
        t = self.peek()
        if t and t[0] == "op" and t[1] in ("!", "~", "-", "+", "&", "|", "^", "~&", "~|", "~^", "^~"):
            op = self.take()[1]
            v, w = self.unary()
            if v is None:
                if op in ("!", "&", "|", "^", "~&", "~|", "~^", "^~"):
                    return (None, 1)
                return (None, w)
            if op == "!":
                return (0 if v else 1, 1)
            if op == "~":
                return (_fit(~v, w), w)
            if op == "-":
                return (_fit(-v, w), w)
            if op == "+":
                return (v, w)
            # reductions
            if op in ("&", "~&"):
                res = 1 if (w is None or (v & ((1 << w) - 1)) == ((1 << w) - 1)) else 0
                return (res if op == "&" else 1 - res, 1)
            if op in ("|", "~|"):
                res = 1 if v else 0
                return (res if op == "|" else 1 - res, 1)
            # ^ / ~^ / ^~ : parity of low bits (assume 1 bit when width unknown)
            bits = bin(v).count("1")
            res = bits & 1
            return (res if op == "^" else 1 - res, 1)
        return self.postfix()

    def postfix(self):
        v, w = self.primary()
        while self.peek_op("["):
            self.take()
            hi = self.ternary()
            if self.peek_op(":"):
                self.take()
                lo = self.ternary()
                if hi[0] is None or lo[0] is None:
                    raise EvalError("位选下标无法求值")
                bw = int(hi[0]) - int(lo[0]) + 1
                if bw <= 0 or bw > 4096:
                    raise EvalError("位选范围无效")
                if v is None:
                    v, w = None, bw
                else:
                    v = (v >> int(lo[0])) & ((1 << bw) - 1)
                    w = bw
            else:
                if hi[0] is None:
                    raise EvalError("位选下标无法求值")
                if v is None:
                    v, w = None, 1
                else:
                    v = (v >> int(hi[0])) & 1
                    w = 1
            self.expect_op("]")
        return v, w

    def primary(self):
        t = self.take()
        kind, val = t
        if kind in ("lit",):
            return _parse_literal(val)
        if kind == "num":
            return (int(val.replace("_", "")), None)
        if kind == "ident":
            if self.peek_op("("):
                raise EvalError(f"不支持函数调用 {val}()")
            if self.peek_op("."):
                raise EvalError("不支持成员访问")
            return self.resolve(val)
        if kind == "op" and val == "(":
            v = self.ternary()
            self.expect_op(")")
            return v
        if kind == "op" and val == "{":
            # concatenation {a, b} or replication {N{expr}}
            first = self.ternary()
            if self.peek_op("{"):
                # replication
                if first[0] is None:
                    raise EvalError("复制次数无法求值")
                self.take()
                items = [self.ternary()]
                while self.peek_op(","):
                    self.take()
                    items.append(self.ternary())
                self.expect_op("}")
                self.expect_op("}")
                n = int(first[0])
                if n < 0 or n > 4096:
                    raise EvalError("复制次数过大")
                vals = [it[0] for it in items]
                widths = [it[1] for it in items]
                if any(x is None for x in widths):
                    wsum = None
                else:
                    wsum = sum(widths)  # type: ignore[arg-type]
                if any(x is None for x in vals):
                    return (None, (wsum * n) if wsum is not None else None)
                chunk = 0
                for it in items:
                    iw = it[1]
                    if iw is None:
                        raise EvalError("拼接元素位宽未知")
                    chunk = (chunk << iw) | _fit(it[0], iw)  # type: ignore[operator]
                full = 0
                for _ in range(n):
                    full = (full << (wsum or 0)) | chunk
                return (full, (wsum * n) if wsum is not None else None)
            # plain concat
            items = [first]
            while self.peek_op(","):
                self.take()
                items.append(self.ternary())
            self.expect_op("}")
            widths = [it[1] for it in items]
            wsum = None if any(x is None for x in widths) else sum(widths)  # type: ignore[arg-type]
            if any(it[0] is None for it in items) or wsum is None:
                return (None, wsum)
            out = 0
            for it in items:
                out = (out << it[1]) | _fit(it[0], it[1])  # type: ignore[operator]
            return (out, wsum)
        raise EvalError(f"无法解析的符号 {val!r}")


def _wmax(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _ev_bit(op, left, right):
    (lv, lw), (rv, rw) = left, right
    w = _wmax(lw, rw)
    if lv is None or rv is None:
        return (None, w)
    if op == "&":
        v = lv & rv
    elif op == "|":
        v = lv | rv
    else:
        v = lv ^ rv
    return (_fit(v, w), w)


def _ev_arith(op, left, right):
    (lv, lw), (rv, rw) = left, right
    w = _wmax(lw, rw)
    if lv is None or rv is None:
        return (None, w)
    if op == "+":
        r = lv + rv
    elif op == "-":
        r = lv - rv
    elif op == "*":
        r = lv * rv
    elif op == "/":
        if rv == 0:
            return (None, w)
        r = lv // rv
    else:
        if rv == 0:
            return (None, w)
        r = lv % rv
    return (_fit(r, w), w)


def _ev_shift(op, left, right):
    (lv, lw), (rv, _rw) = left, right
    if lv is None or rv is None:
        return (None, lw)
    if op in ("<<", "<<<"):
        r = lv << int(rv)
    else:
        r = lv >> int(rv)
    return (_fit(r, lw), lw)


def _ev_cmp(op, left, right):
    (lv, lw), (rv, rw) = left, right
    w = _wmax(lw, rw)
    if lv is None or rv is None:
        return (None, 1)
    a = _fit(lv, w)
    b = _fit(rv, w)
    if op in ("==", "==="):
        r = a == b
    elif op in ("!=", "!=="):
        r = a != b
    elif op == "<":
        r = a < b
    elif op == "<=":
        r = a <= b
    elif op == ">":
        r = a > b
    else:
        r = a >= b
    return (1 if r else 0, 1)


def _ev_logical(op, left, right):
    (lv, _lw), (rv, _rw) = left, right
    if lv is None or rv is None:
        # short-circuit: 0 && unknown == 0, 1 || unknown == 1
        if op == "&&" and (lv == 0 or rv == 0):
            return (0, 1)
        if op == "||" and ((lv is not None and lv != 0) or (rv is not None and rv != 0)):
            return (1, 1)
        return (None, 1)
    r = (lv != 0 and rv != 0) if op == "&&" else (lv != 0 or rv != 0)
    return (1 if r else 0, 1)


def eval_expr(text: str, resolve: Callable[[str], Tuple[Optional[int], Optional[int]]]) -> Tuple[Optional[int], Optional[int]]:
    """Evaluate a Verilog expression subset.  Raises EvalError on failure."""
    src = (text or "").strip()
    # strip trailing ';' / 'begin' artifacts & comments
    src = re.sub(r"//.*$", "", src, flags=re.M)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = src.strip().rstrip(";").strip()
    if not src:
        raise EvalError("空表达式")
    toks = _tokenize(src)
    if not toks:
        raise EvalError("空表达式")
    return _Parser(toks, resolve).parse()


# --------------------------------------------------------------------------
# Static assignment collection (pyslang)
# --------------------------------------------------------------------------

_CACHE: Dict[Tuple[str, int, int], List[dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 64


def _node_text(node) -> str:
    try:
        return str(node)
    except Exception:
        return ""


def _collect_file_assignments(path: str, text: str) -> List[dict]:
    """Return all procedural/continuous assignment sites in one source file."""
    try:
        key = (os.path.abspath(path), os.stat(path).st_mtime_ns, os.stat(path).st_size)
    except OSError:
        key = (os.path.abspath(path), 0, len(text))
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit
    try:
        import pyslang as ps
    except Exception:
        return []
    try:
        tree = ps.syntax.SyntaxTree.fromText(text, path)
    except Exception:
        return []
    sm = tree.sourceManager
    lines = text.split("\n")
    out: List[dict] = []
    try:
        is_node = lambda c: isinstance(c, ps.syntax.SyntaxNode)
    except Exception:
        return []

    state = {"block": None, "conds": [], "in_cont": 0}

    def line_of(node) -> int:
        try:
            return int(sm.getLineNumber(node.sourceRange.start))
        except Exception:
            return 0

    def add_assign(node, kind: str) -> None:
        try:
            left = _node_text(node.left).strip()
            right = _node_text(node.right).strip()
            op = _node_text(node.operatorToken).strip() if getattr(node, "operatorToken", None) is not None else "="
        except Exception:
            return
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)\s*$", left)
        if not m or not right:
            return  # bit/part-select or complex LHS not handled
        name = m.group(1)
        ln = line_of(node)
        # column of the identifier on the line (0-based char index)
        try:
            line_text = lines[ln - 1] if 0 < ln <= len(lines) else ""
            offset = sm.getColumnNumber(node.sourceRange.start) - 1
            if not line_text.isascii():
                raw = line_text.encode("utf-8")
                offset = len(raw[:max(0, offset)].decode("utf-8", errors="replace"))
            col = line_text.find(name, max(0, offset - 2))
            if col < 0:
                col = line_text.find(name)
            if col < 0:
                col = max(0, offset)
        except Exception:
            line_text = ""
            col = 0
        block = state["block"]
        out.append({
            "name": name,
            "lhs": left,
            "rhs": right,
            "op": op,
            "kind": kind,
            "file": path,
            "line": ln,
            "col": int(col),
            "end_col": int(col) + len(name),
            "line_text": line_text.strip(),
            "stmt_text": re.sub(r"\s+", " ", _node_text(node)).strip().rstrip(";").strip(),
            "block": block,
            "conds": [dict(c) for c in state["conds"]],
            "continuous": bool(state["in_cont"]),
        })

    def walk(node) -> None:
        nm = str(node.kind).split(".")[-1]
        if nm == "AlwaysBlock":
            ln = line_of(node)
            header = lines[ln - 1].strip() if 0 < ln <= len(lines) else "always"
            header = re.sub(r"\s*begin\s*$", "", header).strip()
            clocked = bool(re.search(r"\b(posedge|negedge)\b", header))
            old = state["block"]
            state["block"] = {"header": header, "line": ln, "clocked": clocked}
            saved_conds = state["conds"]
            state["conds"] = []
            for c in node:
                if is_node(c):
                    walk(c)
            state["conds"] = saved_conds
            state["block"] = old
            return
        if nm == "ContinuousAssign":
            state["in_cont"] += 1
            for c in node:
                if is_node(c):
                    walk(c)
            state["in_cont"] -= 1
            return
        if nm == "ConditionalStatement":
            kids = [c for c in node if is_node(c)]
            pred = None
            try:
                pred = _node_text(node.predicate).strip()
            except Exception:
                pred = None
            then_node = kids[1] if len(kids) > 1 else None
            else_node = kids[2] if len(kids) > 2 else None
            if then_node is not None:
                if pred:
                    state["conds"].append({"text": pred, "negate": False, "line": line_of(node)})
                walk(then_node)
                if pred:
                    state["conds"].pop()
            if else_node is not None:
                if pred:
                    state["conds"].append({"text": pred, "negate": True, "line": line_of(node)})
                for c in else_node:
                    if is_node(c):
                        walk(c)
                if pred:
                    state["conds"].pop()
            return
        if nm == "NonblockingAssignmentExpression":
            add_assign(node, "nonblocking")
            return
        if nm == "AssignmentExpression":
            add_assign(node, "continuous" if state["in_cont"] else "blocking")
            return
        for c in node:
            if is_node(c):
                walk(c)

    try:
        walk(tree.root)
    except Exception:
        pass
    with _CACHE_LOCK:
        if len(_CACHE) > _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = out
    return out


# --------------------------------------------------------------------------
# Signal / parameter resolution for evaluation
# --------------------------------------------------------------------------

_PARAM_RE = re.compile(
    r"\bparameter\b(?:\s+(?:integer|int|logic|bit|signed|unsigned|type|\[[^\]]+\]))*"
    r"\s*(?:\[[^\]]+\]\s*)?([A-Za-z_][A-Za-z0-9_$]*)\s*=\s*([^,;\)]+)"
)


class _Env:
    """Evaluates identifiers for one assignment site at one tick."""

    def __init__(self, session, target_path: str, tick: int, assign: dict, file_text: str):
        self.session = session
        self.wave = session.wave
        self.tick = tick
        self.target_path = target_path
        prefix = target_path.rsplit(".", 1)[0] if "." in target_path else ""
        self.prefixes: List[str] = []
        p = prefix
        while p:
            self.prefixes.append(p)
            p = p.rsplit(".", 1)[0] if "." in p else ""
        self.assign = assign
        self._sig_cache: Dict[str, Any] = {}
        self._param_cache: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
        self._params: Dict[str, str] = {}
        for m in _PARAM_RE.finditer(file_text or ""):
            self._params.setdefault(m.group(1), m.group(2).strip())
        self._resolving = set()

    def _signal(self, path: str):
        if path in self._sig_cache:
            return self._sig_cache[path]
        sig = None
        for s in (self.wave.signals if self.wave is not None else []):
            if getattr(s, "path", None) == path:
                sig = s
                break
        self._sig_cache[path] = sig
        return sig

    def _sig_value(self, name: str) -> Optional[Tuple[Optional[int], Optional[int]]]:
        for pre in self.prefixes:
            cand = f"{pre}.{name}" if pre else name
            s = self._signal(cand)
            if s is not None:
                raw = self.wave.value_at(s.id, self.tick)
                return (_bits_to_int(raw), getattr(s, "width", None))
        # top-level / bare name
        s = self._signal(name)
        if s is not None:
            raw = self.wave.value_at(s.id, self.tick)
            return (_bits_to_int(raw), getattr(s, "width", None))
        return None

    def _param(self, name: str) -> Optional[Tuple[Optional[int], Optional[int]]]:
        if name in self._param_cache:
            return self._param_cache[name]
        expr = self._params.get(name)
        if expr is None:
            return None
        if name in self._resolving:
            raise EvalError(f"参数循环引用 {name}")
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
        # only parameters (used while evaluating a parameter expression)
        p = self._param(name)
        if p is None:
            raise EvalError(f"未知标识符 {name}")
        return p

    def resolve(self, name: str):
        p = self._param(name)
        if p is not None:
            return p
        s = self._sig_value(name)
        if s is not None:
            return s
        raise EvalError(f"未知标识符 {name}")

    def eval(self, text: str) -> Tuple[Optional[int], Optional[int]]:
        return eval_expr(text, self.resolve)



# --------------------------------------------------------------------------
# Main entry
# --------------------------------------------------------------------------

def _fmt_bits(raw: str, width: Optional[int]) -> Optional[int]:
    v = _bits_to_int(raw)
    return v


def _find_transition(wave, sid: str, tick: int) -> Optional[dict]:
    try:
        start = int(wave.start_time)
        ch = wave.changes_in(sid, start, int(tick))
    except Exception:
        return None
    if not ch:
        return None
    cur = ch[-1]
    prev = ch[-2] if len(ch) > 1 else None
    return {
        "t": int(cur[0]),
        "prev": prev[1] if prev is not None else None,
        "prev_t": int(prev[0]) if prev is not None else None,
        "next": cur[1],
        "at": int(tick) == int(cur[0]),
        "dt": int(tick) - int(cur[0]),
    }


def _norm_cond_text(t: str) -> str:
    return (t or "").strip()


def _is_const_rhs(rhs: str) -> bool:
    s = rhs.strip()
    return bool(re.match(r"^(?:\d+\s*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+|'[01xXzZ]|\d[\d_]*)$", s))


def trace_data(session, text: str, file: str = "", line: int = 0, col: int = 0,
               tick: Optional[int] = None, signal_path: str = "") -> dict:
    """Data-aware trace.  See module docstring."""
    trace = session.trace_token(text, file, line, col)
    base = {"ok": True, "text": trace["text"], "file": trace["file"], "tick": tick,
            "signals": [], "origins": [], "best": None, "cursor": None}
    wave = getattr(session, "wave", None)
    if tick is None or wave is None:
        return base
    try:
        tick = int(tick)
    except Exception:
        return base
    try:
        start = int(wave.start_time)
        end = int(wave.end_time)
    except Exception:
        start, end = 0, tick
    tick = max(start, min(end, tick))
    base["tick"] = tick

    idx = session.index
    sig_by_id = {}
    for s in (idx.signals or []):
        sid = getattr(s, "id", None)
        if sid is not None:
            sig_by_id[str(sid)] = s
    wave_sigs = {str(getattr(s, "path", "")): s for s in (wave.signals or [])}

    # ---- target signals --------------------------------------------------
    targets: List[dict] = []
    if signal_path:
        sp = signal_path
        m = re.match(r"^(.*)\[(\d+)\]$", sp)
        parent_path = m.group(1) if m else None
        if sp in wave_sigs:
            w = wave_sigs[sp]
            targets.append({"id": w.id, "path": w.path, "name": getattr(w, "name", ""), "width": getattr(w, "width", None),
                            "base_name": m.group(1).rsplit(".", 1)[-1] if m else getattr(w, "name", ""),
                            "bit": int(m.group(2)) if m else None, "from": "row"})
        elif parent_path and parent_path in wave_sigs:
            w = wave_sigs[parent_path]
            targets.append({"id": w.id, "path": w.path, "name": getattr(w, "name", ""), "width": getattr(w, "width", None),
                            "base_name": getattr(w, "name", ""), "bit": int(m.group(2)), "from": "row-bit"})
    if not targets:
        for sg in trace.get("signals") or []:
            w = wave_sigs.get(sg["path"])
            if w is None:
                continue
            targets.append({"id": w.id, "path": w.path, "name": getattr(w, "name", ""), "width": getattr(w, "width", None),
                            "base_name": getattr(w, "name", ""), "bit": None, "from": "token"})
    # order: rows / explicit signal first, then declaration order
    if signal_path:
        targets.sort(key=lambda t: 0 if t["path"] == signal_path or t["path"] == re.sub(r"\[\d+\]$", "", signal_path) else 1)

    # ---- collect assignments for all relevant names ----------------------
    names = sorted({t["base_name"] for t in targets if t.get("base_name")})
    files = list(idx.source_files or list(idx.tokens_by_file.keys()))
    if file:
        f0 = file.replace("\\", "/")
        if f0 in files:
            files.remove(f0)
            files.insert(0, f0)
    all_assigns: List[dict] = []
    texts: Dict[str, str] = {}
    for f in files:
        try:
            txt = session.source_text(f) or ""
        except Exception:
            txt = ""
        texts[f] = txt
        if not txt:
            continue
        try:
            ap = session.source_path(f) or f
        except Exception:
            ap = f
        for a in _collect_file_assignments(ap, txt):
            if a["name"] in names:
                a2 = dict(a)
                a2["file"] = f          # relative path (as used by /api/code etc.)
                all_assigns.append(a2)

    # ---- which source file "owns" each target instance? -------------------
    # An assignment to `q` in counter.v only belongs to instances of module
    # counter (tb.dut.q / tb.u_small.q) — not to the top-level wire tb.q.
    hier = getattr(idx, "hierarchy", None) or {}
    insts = [x for x in (hier.get("instances") or []) if x.get("path")]
    mod_defs = hier.get("module_defs") or {}

    def _owner_file(target_path: str) -> Optional[str]:
        best = None
        for it in insts:
            pth = it.get("path") or ""
            if target_path == pth or target_path.startswith(pth + "."):
                if best is None or len(pth) > len(best.get("path") or ""):
                    best = it
        if best is not None:
            df = (best.get("def") or {}).get("file")
            if df:
                return df.replace("\\", "/")
            md = mod_defs.get(best.get("module") or "")
            if md and md.get("file"):
                return md["file"].replace("\\", "/")
        return None

    # ---- analyse each target signal -------------------------------------
    all_origins: List[dict] = []
    sig_out: List[dict] = []
    for t in targets:
        owner = _owner_file(t["path"])
        sid = t["id"]
        tr = _find_transition(wave, sid, tick)
        raw_now = wave.value_at(sid, tick)
        width = t.get("width") or (len(raw_now) if raw_now is not None else None)
        if tr is None:
            tr = {"t": start, "prev": None, "prev_t": None, "next": raw_now, "at": False, "dt": tick - start}
        # observed new value as int (bit extraction for bit rows)
        if t["bit"] is not None:
            nxt_raw = str(tr["next"])
            bitval = nxt_raw[len(nxt_raw) - 1 - t["bit"]] if len(nxt_raw) > t["bit"] else "x"
            new_int = _bits_to_int(bitval)
            prev_bit = None
            if tr.get("prev") is not None:
                pv = str(tr["prev"])
                prev_bit = pv[len(pv) - 1 - t["bit"]] if len(pv) > t["bit"] else "x"
            trans_out = {"t": tr["t"], "at": tr["at"], "dt": tr["dt"], "prev": prev_bit, "next": bitval,
                         "prev_raw": tr.get("prev"), "next_raw": tr["next"]}
        else:
            new_int = _bits_to_int(str(tr["next"]))
            trans_out = {"t": tr["t"], "at": tr["at"], "dt": tr["dt"], "prev": tr.get("prev"), "next": tr["next"],
                         "prev_raw": tr.get("prev"), "next_raw": tr["next"]}

        origins: List[dict] = []
        for a in all_assigns:
            if a["name"] != t["base_name"]:
                continue
            if owner is not None and a["file"] != owner:
                continue
            is_nba = a["op"] == "<="
            block = a.get("block") or {}
            clocked = bool(block.get("clocked"))
            # evaluation tick candidates: pre-edge first for clocked NBA,
            # transition tick first for combinational / blocking logic
            t0 = int(tr["t"])
            cand_ticks = [t0 - 1, t0] if (is_nba and clocked) else [t0, t0 - 1]
            cand_ticks = [x for x in cand_ticks if x >= start]
            if not cand_ticks:
                cand_ticks = [t0]
            evaluated = []
            chosen = None
            cond_state_chosen: Optional[bool] = None
            for et in cand_ticks:
                env = _Env(session, t["path"], et, a, texts.get(a["file"], ""))
                # conditions
                conds = a.get("conds") or []
                cond_ok: Optional[bool] = True
                cond_detail = []
                for c in conds:
                    try:
                        cv, _cw = env.eval(_norm_cond_text(c["text"]))
                    except EvalError:
                        cv = None
                    want = not c["negate"]
                    if cv is None:
                        ok = None
                    else:
                        ok = bool(cv != 0) == want
                        if c["negate"]:
                            ok = (cv == 0)
                        else:
                            ok = (cv != 0)
                    cond_detail.append({"text": _norm_cond_text(c["text"]), "negate": bool(c["negate"]), "value": cv, "ok": ok})
                    if ok is False:
                        cond_ok = False
                    elif ok is None and cond_ok is not False:
                        cond_ok = None
                # rhs
                rhs_val = None
                rhs_width = None
                rhs_known = False
                try:
                    rv, rw = env.eval(a["rhs"])
                    rhs_known = rv is not None
                    rhs_val = rv
                    rhs_width = rw
                except EvalError:
                    rhs_known = False
                match = False
                if rhs_known and new_int is not None:
                    if t["bit"] is not None:
                        match = ((int(rhs_val) >> t["bit"]) & 1) == int(new_int)
                    else:
                        match = _fit(int(rhs_val), width) == _fit(int(new_int), width) if width else int(rhs_val) == int(new_int)
                evaluated.append({"tick": et, "cond_ok": cond_ok, "conds": cond_detail,
                                  "rhs_value": rhs_val, "rhs_width": rhs_width, "rhs_known": rhs_known,
                                  "match": match})
                if match and chosen is None:
                    chosen = evaluated[-1]
                    break
            if chosen is None:
                chosen = evaluated[0] if evaluated else {"tick": t0, "cond_ok": None, "conds": [], "rhs_value": None,
                                                         "rhs_width": None, "rhs_known": False, "match": False}
            score = 0
            reasons: List[str] = []
            if chosen["match"]:
                score += 100
                if t["bit"] is not None:
                    reasons.append(f"RHS 求值 = {chosen['rhs_value']}，第 {t['bit']} 位 = {(int(chosen['rhs_value']) >> t['bit']) & 1}，与游标处新值一致")
                else:
                    reasons.append(f"RHS 求值 = {chosen['rhs_value']}，与游标处新值一致")
            elif chosen["rhs_known"]:
                score -= 10
                reasons.append(f"RHS 求值 = {chosen['rhs_value']}，与游标处新值 {new_int if new_int is not None else tr['next']} 不一致")
            else:
                reasons.append("RHS 无法用波形静态求值")
            if chosen["cond_ok"] is True:
                score += 30
                if chosen["conds"]:
                    reasons.append("分支条件成立")
            elif chosen["cond_ok"] is False:
                score -= 40
                reasons.append("分支条件不成立（该赋值此刻不会执行）")
            elif chosen["conds"]:
                reasons.append("分支条件无法求值")
            if _is_const_rhs(a["rhs"]):
                score += 20
            if a["file"] == (file or "").replace("\\", "/"):
                score += 5
            origins.append({
                "id": f"{t['path']}@{a['file']}:{a['line']}:{a['col']}",
                "signal_path": t["path"],
                "signal_name": t["name"],
                "signal_bit": t["bit"],
                "name": a["name"],
                "file": a["file"],
                "line": a["line"],
                "col": a["col"],
                "end_col": a["end_col"],
                "line_text": a["line_text"],
                "stmt_text": a["stmt_text"],
                "rhs": a["rhs"],
                "op": a["op"],
                "kind": a["kind"],
                "block": block.get("header") if block else None,
                "block_line": block.get("line") if block else None,
                "conds": chosen["conds"],
                "eval_tick": chosen["tick"],
                "rhs_value": chosen["rhs_value"],
                "rhs_width": chosen["rhs_width"],
                "rhs_known": chosen["rhs_known"],
                "match": bool(chosen["match"]),
                "active": chosen["cond_ok"],
                "score": score,
                "reasons": reasons,
            })
        origins.sort(key=lambda o: (-o["score"], 0 if o["file"] == (file or "").replace("\\", "/") else 1, o["line"], o["col"]))
        # signal priority: explicit signal, then ones whose transition is right at the cursor
        prio = 0
        if signal_path and (t["path"] == signal_path or t["path"] == re.sub(r"\[\d+\]$", "", signal_path)):
            prio += 1000
        if tr["at"]:
            prio += 100
        if origins and origins[0]["match"] and origins[0]["active"] is True:
            prio += 60
        elif origins:
            prio += 10
        sig_out.append({
            "id": sid, "path": t["path"], "name": t["name"], "width": width, "bit": t["bit"],
            "value": raw_now, "value_int": new_int,
            "transition": trans_out,
            "origin_count": len(origins),
            "match_count": sum(1 for o in origins if o["match"]),
            "priority": prio,
            "origins": origins,
        })
        for o in origins:
            all_origins.append(o)

    sig_out.sort(key=lambda s: -s["priority"])
    # best origin: highest priority signal with origins, then best origin score
    best = None
    for s in sig_out:
        if s["origins"]:
            o = s["origins"][0]
            best = {"signal_path": s["path"], "file": o["file"], "line": o["line"], "col": o["col"],
                    "end_col": o["end_col"], "origin_id": o["id"], "match": o["match"],
                    "score": o["score"], "reason": (o["reasons"][0] if o["reasons"] else "")}
            break
    base["signals"] = sig_out
    base["origins"] = all_origins
    base["best"] = best
    return base
