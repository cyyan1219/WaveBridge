"""Verilog / SystemVerilog filelist (``.f`` / ``.fl`` / ``.f_list`` / ``.files``) parser.

Self-contained, stdlib-only parser used by the project/run configuration layer.
It never raises for malformed file lists: every problem is collected in
:attr:`FilelistResult.errors` / :attr:`FilelistResult.warnings`.

Conventions (see :func:`parse_filelist` for details)
----------------------------------------------------

* Every relative path inside a list (sources, ``-f`` / ``-F``, ``-v``, ``-y``,
  ``-I`` and ``+incdir+``) is resolved against the directory of the *list file
  that contains it*.  That is the usual Vivado / ModelSim / Questa run-dir
  convention and makes nested lists relocatable.
* ``project_dir`` is only used to resolve a relative root ``path`` argument.
* ``files`` contains every existing plain/globbed entry in order; header files
  (``.vh`` / ``.svh``) and even ``.f`` files named without ``-f`` are kept, the
  caller decides what is a compile unit.
* ``-v`` libraries are kept in ``libraries`` (not in ``files``); ``-y``
  directories are kept in ``libdirs`` even when they do not exist (a warning is
  recorded) because they are search directories requested by the list.
* Globs (``* ? [``) are expanded with :func:`glob.glob` relative to the list
  directory and sorted; when nothing matches the pattern is reported in
  ``files_missing`` plus an error.
* Deduplication preserves first occurrence.  Paths are deduplicated by
  ``os.path.normcase(os.path.abspath(path))``; defines by their exact text.
* A nested list that was already visited (cycle or diamond) is skipped with a
  warning, not an error.  Nesting deeper than ``max_depth`` is an error.
* Comments: ``//`` outside quotes runs to end of line; ``#`` starts a comment
  when it is the first character of a token (line start or after whitespace),
  a ``#`` inside a token is kept.  Quotes may be used around paths with spaces
  (and inside option tokens such as ``+define+X="a b"``); ``\\"`` inside a
  quoted token is a literal quote.

Environment expansion
---------------------

``$NAME``, ``${NAME}``, ``$(NAME)`` and ``%NAME%`` are replaced from ``env``
(``os.environ`` by default).  Unknown variables stay literal and add a warning.
A leading ``~`` / ``~/`` / ``~\\`` is replaced with the user home directory
(``HOME`` / ``USERPROFILE`` from ``env``, else ``os.path.expanduser("~")``).
Expansion is single-pass and is applied per token / per ``+``-separated
segment, so a value containing ``+`` does not split an incdir or a define.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

__all__ = ["FilelistResult", "parse_filelist", "is_filelist"]

#: Suffixes recognised by :func:`is_filelist` (case-insensitive).
FILELIST_SUFFIXES: Tuple[str, ...] = (".f", ".fl", ".f_list", ".files")
_FILELIST_SUFFIX_SET = frozenset(FILELIST_SUFFIXES)

#: Flags that take a value.  They are ignored with a warning *and* their value
#: token is skipped so it is not mistaken for a source file.
_IGNORED_VALUE_FLAGS = frozenset(
    {
        "-timescale",
        "-s",
        "-top",
        "-o",
        "-l",
        "-L",
        "-M",
        "-Mdir",
        "-work",
        "-libmap",
        "-suppress",
        "-error",
        "-nowarn",
        "-incdir",
        "-define",
        "-assert",
        "-CFLAGS",
        "-LDFLAGS",
        "-P",
    }
)

#: Value-taking flags whose value may itself start with ``-`` (compiler /
#: linker flags); the next token is always consumed for these.
_IGNORED_VALUE_ALWAYS = frozenset({"-CFLAGS", "-LDFLAGS"})

#: Value-less ignored flags.
_IGNORED_SWITCH_FLAGS = frozenset(
    {
        "-sv",
        "-sverilog",
        "-g2012",
        "-g2005",
        "-g2001",
        "-g1995",
        "-Wall",
        "-fatal",
        "-notice",
        "-debug",
    }
)

_VAR_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_RE_VAR_DOLLAR = re.compile(r"\$(" + _VAR_NAME + r")")
_RE_VAR_BRACE = re.compile(r"\$\{(" + _VAR_NAME + r")\}")
_RE_VAR_PAREN = re.compile(r"\$\((" + _VAR_NAME + r")\)")
_RE_VAR_PERCENT = re.compile(r"%(" + _VAR_NAME + r")%")

#: Extensions that make an attached ``-v<rest>`` / ``-y<rest>`` look like a path.
_ATTACHED_PATH_EXTS = frozenset({".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl"})

#: Internal placeholder for a literal ``+`` inside a quoted token.  It keeps
#: ``"a+b"`` in ``+define+X="a+b"`` / ``+incdir+"a+b"`` from being split on
#: ``+``; handlers restore it with :func:`_restore_quoted`.
_QUOTED_PLUS = "\x00"


def _restore_quoted(text: str) -> str:
    return text.replace(_QUOTED_PLUS, "+") if _QUOTED_PLUS in text else text


@dataclass
class FilelistResult:
    """Everything :func:`parse_filelist` discovered; never ``None`` fields."""

    path: str = ""  # absolute path of the root list file
    files: List[str] = field(default_factory=list)  # existing source files, absolute, ordered, deduped
    incdirs: List[str] = field(default_factory=list)  # absolute include dirs, ordered, deduped
    defines: List[str] = field(default_factory=list)  # "NAME" or "NAME=VALUE", ordered, deduped
    libraries: List[str] = field(default_factory=list)  # absolute existing files from -v (ordered, deduped)
    libdirs: List[str] = field(default_factory=list)  # absolute dirs from -y (ordered, deduped)
    errors: List[str] = field(default_factory=list)  # human-readable problems
    warnings: List[str] = field(default_factory=list)  # human-readable non-fatal notes
    files_missing: List[str] = field(default_factory=list)  # missing source/glob/-v/-f entries (absolute)
    list_files: List[str] = field(default_factory=list)  # every list file actually visited (absolute, incl. root)


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def _norm_key(path: str) -> str:
    """Dedupe key: absolute, normalised, case-folded on case-insensitive OSes."""
    return os.path.normcase(os.path.abspath(os.path.normpath(path)))


def _expand_home(text: str, env: Dict[str, str]) -> str:
    """Expand a leading ``~`` / ``~/`` / ``~\\`` to the home directory."""
    if text == "~" or text.startswith("~/") or text.startswith("~\\"):
        home = env.get("HOME") or env.get("USERPROFILE") or ""
        if not home:
            home = os.path.expanduser("~")
        if home and home != "~":
            return home.rstrip("/\\") + text[1:]
    return text


def _expand_vars(text: str, env: Dict[str, str], warn: Callable[[str], None]) -> str:
    """Expand ``$NAME`` / ``${NAME}`` / ``$(NAME)`` / ``%NAME%`` in one pass.

    Unknown variables stay literal and call ``warn(message)``.
    """
    if "$" not in text and "%" not in text:
        return text
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "$" and i + 1 < n:
            nxt = text[i + 1]
            m = None
            if nxt == "{":
                m = _RE_VAR_BRACE.match(text, i)
            elif nxt == "(":
                m = _RE_VAR_PAREN.match(text, i)
            elif nxt.isalpha() or nxt == "_":
                m = _RE_VAR_DOLLAR.match(text, i)
            if m is not None:
                name = m.group(1)
                if name in env:
                    out.append(env[name])
                else:
                    out.append(m.group(0))
                    warn(f"未定义的环境变量 {name}，保留原文 {m.group(0)}")
                i = m.end()
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "%":
            m = _RE_VAR_PERCENT.match(text, i)
            if m is not None:
                name = m.group(1)
                if name in env:
                    out.append(env[name])
                else:
                    out.append(m.group(0))
                    warn(f"未定义的环境变量 {name}，保留原文 {m.group(0)}")
                i = m.end()
                continue
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_quotes(value: str) -> str:
    """Strip one or more layers of surrounding quote pairs from a define value."""
    s = value.strip()
    while len(s) >= 2:
        if s[0] == s[-1] and s[0] in ("'", '"'):
            s = s[1:-1].strip()
            continue
        # Filelists generated by Makefiles sometimes keep backslash-escaped quotes.
        if len(s) >= 4 and s[:2] == '\\"' and s[-2:] == '\\"':
            s = s[2:-2].strip()
            continue
        if len(s) >= 4 and s[:2] == "\\'" and s[-2:] == "\\'":
            s = s[2:-2].strip()
            continue
        break
    return s


def _tokenize_line(line: str) -> Tuple[List[str], bool]:
    """Split one line into tokens; returns ``(tokens, unterminated_quote)``.

    * whitespace separates tokens;
    * single / double quotes group whitespace into one token and are removed;
      ``\\"`` / ``\\'`` inside (or outside) quotes yields a literal quote;
    * ``//`` outside quotes starts a comment to end of line;
    * ``#`` starts a comment only at the beginning of a token (start of line or
      after whitespace); a ``#`` inside a token is kept.
    """
    tokens: List[str] = []
    buf: List[str] = []
    in_token = False
    quote: Optional[str] = None
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n and line[i + 1] == quote:
                buf.append(quote)
                i += 2
                continue
            if ch == quote:
                quote = None
                i += 1
                continue
            buf.append(_QUOTED_PLUS if ch == "+" else ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n and line[i + 1] in ("'", '"'):
            buf.append(line[i + 1])
            in_token = True
            i += 2
            continue
        # A double quote may open anywhere (``+define+TAG="a b"``); a single
        # quote only opens a token (``'my path.v'``) so that Verilog literals
        # such as ``+define+MASK=8'hFF`` keep their apostrophe.
        if ch == '"' or (ch == "'" and not in_token):
            quote = ch
            in_token = True
            i += 1
            continue
        if ch.isspace():
            if in_token:
                tokens.append("".join(buf))
                buf = []
                in_token = False
            i += 1
            continue
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            break
        if ch == "#" and not in_token:
            break
        buf.append(ch)
        in_token = True
        i += 1
    unterminated = quote is not None
    if in_token:
        tokens.append("".join(buf))
    return tokens, unterminated


def _is_option_token(tok: str) -> bool:
    return tok.startswith("-") or tok.startswith("+")


# ---------------------------------------------------------------------------
# Parser state
# ---------------------------------------------------------------------------


class _FilelistParser:
    def __init__(self, env: Dict[str, str], max_depth: int) -> None:
        self.env = env
        self.max_depth = max_depth
        self.result = FilelistResult()
        self._visited: set = set()
        self._seen_files: set = set()
        self._seen_incdirs: set = set()
        self._seen_defines: set = set()
        self._seen_libraries: set = set()
        self._seen_libdirs: set = set()
        self._seen_missing: set = set()

    # -- diagnostics ---------------------------------------------------

    def _warn(self, loc: str, message: str) -> None:
        self.result.warnings.append(f"{loc}: {message}" if loc else message)

    def _error(self, loc: str, message: str) -> None:
        self.result.errors.append(f"{loc}: {message}" if loc else message)

    def _missing(self, loc: str, abs_path: str, message: str) -> None:
        """Record a missing entry once in ``files_missing`` + ``errors``."""
        key = _norm_key(abs_path)
        if key in self._seen_missing:
            return
        self._seen_missing.add(key)
        self.result.files_missing.append(abs_path)
        self._error(loc, f"{message}: {abs_path}")

    def _warn_unknown_var(self, loc: str) -> Callable[[str], None]:
        return lambda msg: self._warn(loc, msg)

    # -- path helpers --------------------------------------------------

    def _make_abs(self, base_dir: str, raw: str) -> str:
        """Resolve a (already env-expanded) path against ``base_dir``."""
        p = _expand_home(raw, self.env)
        if not os.path.isabs(p):
            p = os.path.join(base_dir, p)
        return os.path.abspath(os.path.normpath(p))

    # -- collectors ----------------------------------------------------

    def _add_file(self, path: str) -> None:
        key = _norm_key(path)
        if key not in self._seen_files:
            self._seen_files.add(key)
            self.result.files.append(path)

    def _add_incdir(self, raw: str, base_dir: str, loc: str, *, expand: bool = True) -> None:
        expanded = _expand_vars(raw, self.env, self._warn_unknown_var(loc)) if expand else raw
        expanded = _restore_quoted(expanded)
        if not expanded:
            return
        path = self._make_abs(base_dir, expanded)
        key = _norm_key(path)
        if key not in self._seen_incdirs:
            self._seen_incdirs.add(key)
            self.result.incdirs.append(path)

    def _add_define(self, segment: str, loc: str, *, expand: bool = True) -> None:
        expanded = _expand_vars(segment, self.env, self._warn_unknown_var(loc)) if expand else segment
        expanded = _restore_quoted(expanded)
        if not expanded:
            return
        name, sep, value = expanded.partition("=")
        name = name.strip()
        if not name:
            self._warn(loc, f"忽略无效的宏定义: {segment}")
            return
        if sep:
            value = _strip_quotes(value.strip())
            entry = f"{name}={value}"
        else:
            entry = name
        if entry not in self._seen_defines:
            self._seen_defines.add(entry)
            self.result.defines.append(entry)

    def _add_library(self, raw: str, base_dir: str, loc: str) -> None:
        expanded = _expand_vars(raw, self.env, self._warn_unknown_var(loc))
        expanded = _restore_quoted(expanded)
        if not expanded:
            self._error(loc, f"-v 缺少库文件路径: {raw!r}")
            return
        path = self._make_abs(base_dir, expanded)
        if not os.path.isfile(path):
            self._missing(loc, path, "库文件不存在")
            return
        key = _norm_key(path)
        if key not in self._seen_libraries:
            self._seen_libraries.add(key)
            self.result.libraries.append(path)

    def _add_libdir(self, raw: str, base_dir: str, loc: str) -> None:
        expanded = _expand_vars(raw, self.env, self._warn_unknown_var(loc))
        expanded = _restore_quoted(expanded)
        if not expanded:
            self._warn(loc, f"-y 缺少目录路径: {raw!r}")
            return
        path = self._make_abs(base_dir, expanded)
        if not os.path.isdir(path):
            self._warn(loc, f"库目录不存在或不是目录: {path}")
        key = _norm_key(path)
        if key not in self._seen_libdirs:
            self._seen_libdirs.add(key)
            self.result.libdirs.append(path)

    # -- sources -------------------------------------------------------

    def _add_source(self, raw: str, base_dir: str, loc: str) -> None:
        expanded = _expand_vars(raw, self.env, self._warn_unknown_var(loc))
        expanded = _restore_quoted(expanded)
        if not expanded:
            return
        expanded = _expand_home(expanded, self.env)
        if glob.has_magic(expanded):
            pattern = expanded if os.path.isabs(expanded) else os.path.join(base_dir, expanded)
            pattern = os.path.abspath(os.path.normpath(pattern))
            try:
                matches = glob.glob(pattern, recursive=True)
            except (OSError, re.error):
                matches = []
            found = sorted(
                {
                    os.path.abspath(os.path.normpath(m))
                    for m in matches
                    if os.path.isfile(m)
                }
            )
            if not found:
                self._missing(loc, pattern, f"通配符未匹配到文件（条目 {raw!r}）")
                return
            for path in found:
                self._add_file(path)
            return
        path = self._make_abs(base_dir, expanded)
        if os.path.isfile(path):
            self._add_file(path)
        else:
            self._missing(loc, path, "源文件不存在")

    # -- nested lists --------------------------------------------------

    def _looks_like_list_path(self, rest: str) -> bool:
        if not rest:
            return False
        if "/" in rest or "\\" in rest:
            return True
        return os.path.splitext(rest)[1].lower() in _FILELIST_SUFFIX_SET

    def _looks_like_attached_path(self, rest: str, base_dir: str, *, want_dir: bool) -> bool:
        if not rest:
            return False
        if "/" in rest or "\\" in rest:
            return True
        ext = os.path.splitext(rest)[1].lower()
        expanded_rest = _restore_quoted(_expand_vars(rest, self.env, lambda _m: None))
        if want_dir:
            if ext in _ATTACHED_PATH_EXTS:
                return False
            candidate = self._make_abs(base_dir, expanded_rest)
            return os.path.isdir(candidate)
        if ext in _ATTACHED_PATH_EXTS:
            return True
        candidate = self._make_abs(base_dir, expanded_rest)
        return os.path.isfile(candidate)

    def _include_list(self, raw: str, base_dir: str, loc: str, depth: int) -> None:
        expanded = _expand_vars(raw, self.env, self._warn_unknown_var(loc))
        expanded = _restore_quoted(expanded)
        if not expanded:
            self._error(loc, "嵌套文件列表路径为空")
            return
        target = self._make_abs(base_dir, expanded)
        key = _norm_key(target)
        if key in self._visited:
            self._warn(loc, f"文件列表重复引用（循环），已跳过: {target}")
            return
        if not os.path.isfile(target):
            self._missing(loc, target, "嵌套文件列表不存在")
            return
        if depth + 1 > self.max_depth:
            self._error(
                loc,
                f"嵌套文件列表层级超过上限 max_depth={self.max_depth}，已跳过: {target}",
            )
            return
        self._parse_file(target, depth + 1)

    def _parse_file(self, list_path: str, depth: int) -> None:
        self._visited.add(_norm_key(list_path))
        self.result.list_files.append(list_path)
        try:
            with open(list_path, "r", encoding="utf-8-sig", errors="replace", newline=None) as fh:
                text = fh.read()
        except OSError as exc:
            self._error("", f"无法读取文件列表 {list_path}: {exc}")
            return
        base_dir = os.path.dirname(list_path) or "."
        for lineno, line in enumerate(text.splitlines(), 1):
            tokens, unterminated = _tokenize_line(line)
            if not tokens and not unterminated:
                continue
            loc = f"{list_path}:{lineno}"
            if unterminated:
                self._warn(loc, "引号未闭合，已按行尾结束处理")
            if tokens:
                self._process_tokens(tokens, base_dir, list_path, lineno, depth)

    # -- flags ---------------------------------------------------------

    def _take_value(
        self,
        tokens: List[str],
        i: int,
        loc: str,
        flag: str,
        *,
        severity: str = "error",
    ) -> Tuple[Optional[str], int]:
        """Return ``(value, new_index)``; record a diagnostic when missing."""
        if i < len(tokens):
            return tokens[i], i + 1
        if severity == "warning":
            self._warn(loc, f"{flag} 缺少参数")
        else:
            self._error(loc, f"{flag} 缺少参数")
        return None, i

    def _process_tokens(
        self,
        tokens: List[str],
        base_dir: str,
        list_path: str,
        lineno: int,
        depth: int,
    ) -> None:
        loc = f"{list_path}:{lineno}"
        i, n = 0, len(tokens)
        while i < n:
            tok = tokens[i]
            i += 1
            if not tok:
                continue

            # ---- +options -------------------------------------------
            if tok.startswith("+"):
                low = tok.lower()
                if low.startswith("+incdir+"):
                    # Expand the whole token first so an env value may hold
                    # several '+' separated directories (shell-like semantics).
                    expanded_tok = _expand_vars(tok, self.env, self._warn_unknown_var(loc))
                    for seg in expanded_tok[len("+incdir+") :].split("+"):
                        if seg:
                            self._add_incdir(seg, base_dir, loc, expand=False)
                    continue
                if low.startswith("+define+"):
                    expanded_tok = _expand_vars(tok, self.env, self._warn_unknown_var(loc))
                    for seg in expanded_tok[len("+define+") :].split("+"):
                        if seg:
                            self._add_define(seg, loc, expand=False)
                    continue
                self._warn(loc, f"忽略未知的 + 选项: {tok}")
                continue

            # ---- -flags ---------------------------------------------
            if tok.startswith("-") and tok != "-":
                i = self._process_flag(tok, tokens, i, base_dir, list_path, loc, depth)
                continue

            # ---- source entry ---------------------------------------
            self._add_source(tok, base_dir, loc)

    def _process_flag(
        self,
        tok: str,
        tokens: List[str],
        i: int,
        base_dir: str,
        list_path: str,
        loc: str,
        depth: int,
    ) -> int:
        n = len(tokens)

        # -- handled flags (separate value) ---------------------------
        if tok in ("-f", "-F"):
            value, i = self._take_value(tokens, i, loc, tok)
            if value is not None:
                self._include_list(value, base_dir, loc, depth)
            return i
        if tok == "-I":
            value, i = self._take_value(tokens, i, loc, tok)
            if value is not None:
                self._add_incdir(value, base_dir, loc)
            return i
        if tok == "-D":
            value, i = self._take_value(tokens, i, loc, tok)
            if value is not None:
                self._add_define(value, loc)
            return i
        if tok == "-v":
            value, i = self._take_value(tokens, i, loc, tok)
            if value is not None:
                self._add_library(value, base_dir, loc)
            return i
        if tok == "-y":
            value, i = self._take_value(tokens, i, loc, tok, severity="warning")
            if value is not None:
                self._add_libdir(value, base_dir, loc)
            return i

        # -- handled flags (attached value) ---------------------------
        if tok.startswith("-I") and len(tok) > 2:
            self._add_incdir(tok[2:], base_dir, loc)
            return i
        if tok.startswith("-D") and len(tok) > 2:
            self._add_define(tok[2:], loc)
            return i
        if tok.startswith("-f") and len(tok) > 2:
            rest = tok[2:].lstrip("=")
            if self._looks_like_list_path(rest):
                self._include_list(rest, base_dir, loc, depth)
                return i
        if tok.startswith("-F") and len(tok) > 2:
            rest = tok[2:].lstrip("=")
            if self._looks_like_list_path(rest):
                self._include_list(rest, base_dir, loc, depth)
                return i
        if tok.startswith("-y") and len(tok) > 2:
            rest = tok[2:].lstrip("=")
            if self._looks_like_attached_path(rest, base_dir, want_dir=True):
                self._add_libdir(rest, base_dir, loc)
                return i
        if tok.startswith("-v") and len(tok) > 2:
            rest = tok[2:].lstrip("=")
            if self._looks_like_attached_path(rest, base_dir, want_dir=False):
                self._add_library(rest, base_dir, loc)
                return i

        # -- ignored "flag=value" forms -------------------------------
        if "=" in tok:
            base = tok.split("=", 1)[0]
            if base in _IGNORED_VALUE_FLAGS:
                self._warn(loc, f"忽略不支持的选项: {base}")
                return i

        # -- ignored value-taking flags -------------------------------
        if tok in _IGNORED_VALUE_FLAGS:
            value = None
            if i < n:
                nxt = tokens[i]
                if tok in _IGNORED_VALUE_ALWAYS or not _is_option_token(nxt):
                    value = nxt
                    i += 1
            if value is None:
                self._warn(loc, f"忽略不支持的选项（未提供参数）: {tok}")
            else:
                self._warn(loc, f"忽略不支持的选项: {tok} {value}")
            return i

        # -- ignored switches -----------------------------------------
        if tok in _IGNORED_SWITCH_FLAGS:
            self._warn(loc, f"忽略不支持的选项: {tok}")
            return i
        if tok.startswith("-Wno-"):
            self._warn(loc, f"忽略不支持的选项: {tok}")
            return i
        if tok.startswith("-O"):
            self._warn(loc, f"忽略不支持的选项: {tok}")
            return i

        # -- unknown flags: warn, never swallow the next token --------
        self._warn(loc, f"忽略未知选项: {tok}")
        return i


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def is_filelist(path: str) -> bool:
    """True when *path* exists as a regular file with a filelist suffix.

    Recognised suffixes (case-insensitive): ``.f``, ``.fl``, ``.f_list``,
    ``.files``.  A missing path, directory or ``None`` returns ``False``.
    """
    try:
        raw = os.fspath(path)
    except TypeError:
        return False
    if isinstance(raw, bytes):
        try:
            raw = os.fsdecode(raw)
        except Exception:  # noqa: BLE001 - never raise from a predicate
            return False
    if not raw:
        return False
    ext = os.path.splitext(raw.rstrip())[1].lower()
    if ext not in _FILELIST_SUFFIX_SET:
        return False
    try:
        return os.path.isfile(raw)
    except (OSError, ValueError):
        return False


def parse_filelist(
    path: str,
    project_dir: Optional[str] = None,
    *,
    env: Optional[dict] = None,
    max_depth: int = 16,
) -> FilelistResult:
    """Parse a Verilog / SystemVerilog filelist and its nested lists.

    Parameters
    ----------
    path:
        Root list file.  Relative paths are resolved against ``project_dir``
        when given, otherwise against the current working directory.
    project_dir:
        Only used to resolve a relative root ``path``.  Paths *inside* the
        lists always resolve against the directory of the list that names them.
    env:
        Mapping used for ``$NAME`` / ``${NAME}`` / ``$(NAME)`` / ``%NAME%``
        expansion and for the home directory (``HOME`` / ``USERPROFILE``).
        Defaults to a snapshot of ``os.environ``.  When passed explicitly it is
        used as the complete environment (nothing is merged in).
    max_depth:
        Maximum nesting depth of ``-f`` / ``-F`` lists.  The root list is depth
        0, so ``max_depth=0`` forbids nested lists and the default 16 allows
        sixteen levels of nesting below the root.

    Returns
    -------
    FilelistResult
        Always a result object, even for a missing/unreadable root or malformed
        content; never raises for bad input.
    """
    env_map: Dict[str, str] = (
        dict(os.environ) if env is None else {str(k): str(v) for k, v in env.items()}
    )
    try:
        depth_limit = max(0, int(max_depth))
    except (TypeError, ValueError):
        depth_limit = 16

    parser = _FilelistParser(env_map, depth_limit)
    result = parser.result

    try:
        raw = os.fspath(path)
    except TypeError:
        raw = str(path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)

    if not raw or not raw.strip():
        result.errors.append("文件列表路径为空")
        return result

    raw = _expand_home(raw, env_map)
    if os.path.isabs(raw):
        root = os.path.abspath(os.path.normpath(raw))
    elif project_dir is not None:
        try:
            base = os.fspath(project_dir)
        except TypeError:
            base = str(project_dir)
        if isinstance(base, bytes):
            base = os.fsdecode(base)
        base = _expand_home(base, env_map)
        if not os.path.isabs(base):
            base = os.path.abspath(base)
        root = os.path.abspath(os.path.normpath(os.path.join(base, raw)))
    else:
        root = os.path.abspath(os.path.normpath(raw))
    result.path = root

    if not os.path.exists(root):
        result.errors.append(f"文件列表不存在: {root}")
        return result
    if not os.path.isfile(root):
        result.errors.append(f"文件列表不是文件: {root}")
        return result
    parser._parse_file(root, 0)
    return result
