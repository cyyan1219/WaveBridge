"""Source ↔ waveform indexer.

Builds, for each source file, a table of *signal tokens* that map identifiers
in the HDL source to VCD signal ids.  This is what makes "drag a signal from
code into the waveform viewer" (and click-to-source) work like Verdi nTrace.

Primary engine: **pyslang** (MIT) — real SystemVerilog parsing + elaboration
gives accurate declaration positions and the module-instance hierarchy.
Fallback: a tolerant regular-expression scanner (works without pyslang, but
does not understand macros / generate / interfaces in depth).
"""

from __future__ import annotations

import hashlib
import os
import pickle
import re
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Any

from .wave import SignalInfo

# ---------------------------------------------------------------------------
# Language helpers
# ---------------------------------------------------------------------------

_VERILOG_KEYWORDS = {
    "module", "endmodule", "input", "output", "inout", "wire", "reg", "logic", "bit",
    "int", "integer", "byte", "shortint", "longint", "real", "realtime", "time",
    "always", "always_ff", "always_comb", "always_latch", "initial", "final",
    "begin", "end", "if", "else", "case", "casex", "casez", "endcase", "for",
    "while", "repeat", "forever", "assign", "posedge", "negedge", "or", "and",
    "not", "xor", "nand", "nor", "xnor", "buf", "function", "endfunction",
    "task", "endtask", "generate", "endgenerate", "genvar", "parameter",
    "localparam", "typedef", "struct", "enum", "packed", "signed", "unsigned",
    "interface", "endinterface", "modport", "class", "endclass", "package",
    "endpackage", "import", "export", "program", "endprogram", "clocking",
    "property", "endproperty", "sequence", "endsequence", "assert", "assume",
    "cover", "default", "return", "break", "continue", "fork", "join", "join_any",
    "join_none", "wait", "disable", "force", "release", "deassign", "event",
    "specify", "endspecify", "primitive", "endprimitive", "table", "endtable",
    "supply0", "supply1", "tri", "triand", "trior", "tri0", "tri1", "wand", "wor",
    "uwire", "unique", "priority", "inside", "with", "null", "this", "super",
    "new", "virtual", "const", "static", "automatic", "ref", "var", "type",
    "do", "foreach", "iff", "bind", "checker", "endchecker", "let", "rand",
    "randc", "constraint", "solve", "before", "dist", "soft", "matches", "tagged",
    "void", "chandle", "string", "shortreal", "interconnect", "nettype",
}

_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?P<dir>input|output|inout)?\s*"
    r"(?:(?:wire|reg|logic|bit|int|integer|byte|shortint|longint|real|realtime|time|signed|unsigned|var)\s+)*"
    r"(?P<name>[A-Za-z_][\w$]*)\s*(?P<range>\[[^\]]+\])?\s*(?=[;,)=]|\s*$|\s*//)"
)
_ANSI_PORT_RE = re.compile(
    r"\b(?:input|output|inout)\b\s*(?:(?:wire|reg|logic|bit|int|integer|byte|shortint|longint|real|signed|unsigned|var)\s+)*"
    r"(?:\[[^\]]+\]\s*)?([A-Za-z_][\w$]*)"
)
_BARE_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:wire|reg|logic|bit|int|integer|byte|shortint|longint|real|realtime|time|tri|wand|wor|uwire|supply0|supply1|var)\b\s*"
    r"(?:(?:signed|unsigned)\s+)?(?:\[[^\]]+\]\s*)?([A-Za-z_][\w$]*)"
)
_MODULE_RE = re.compile(r"\bmodule\s+([A-Za-z_][\w$]*)")
_ENDMODULE_RE = re.compile(r"\bendmodule\b")
_INSTANCE_RE = re.compile(
    r"(?m)^[ \t]*([A-Za-z_][\w$]*)\s*(?:#\s*\((?:[^()]|\([^()]*\))*\)\s*)?([A-Za-z_][\w$]*)\s*(?:\[[^\]]*\]\s*)?\("
)
# v0.24.0: module instantiation anywhere in a module body (not only at line start):
# `counter #(.WIDTH(8)) u_dut (` / `counter u_small (` — group 1 is the module type.
_MOD_INST_RE = re.compile(
    r"(?<![\w$.])([A-Za-z_][\w$]*)\s*(?:#\s*\((?:[^()]|\([^()]*\))*\)\s*)?([A-Za-z_][\w$]*)\s*(?:\[[^\]]*\]\s*)?\("
)
_NON_INSTANCE_TYPES = {
    "module", "if", "else", "for", "while", "case", "casex", "casez", "always",
    "always_ff", "always_comb", "always_latch", "initial", "final", "assign",
    "function", "task", "begin", "end", "generate", "endgenerate", "return",
    "assert", "assume", "cover", "property", "sequence", "typedef", "struct",
    "union", "enum", "class", "interface", "package", "program", "clocking",
    "import", "export", "parameter", "localparam", "genvar", "integer", "int",
    "logic", "wire", "reg", "bit", "real", "string", "void", "input", "output",
    "inout", "default", "else", "do", "forever", "repeat", "wait", "fork",
    "join", "join_any", "join_none", "new", "constraint", "rand", "randc",
    "static", "automatic", "virtual", "extern", "pure", "bind", "checker",
    "let", "timeunit", "timeprecision", "specify", "primitive", "table",
}


def mask_comments_strings(text: str) -> str:
    """Replace comments and string literals with spaces (keeps newlines/length)."""
    out: List[str] = []
    i = 0
    n = len(text)
    state = "code"
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line"
                out.append("  ")
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                out.append("  ")
                i += 2
                continue
            if c == '"':
                state = "str"
                out.append(" ")
                i += 1
                continue
            out.append(c)
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
                out.append(c)
            else:
                out.append(" ")
            i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                state = "code"
                out.append("  ")
                i += 2
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
        else:  # string
            if c == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if c == '"':
                state = "code"
                out.append(" ")
            else:
                out.append("\n" if c == "\n" else " ")
            i += 1
    return "".join(out)


def mask_comments(text: str) -> str:
    """Mask comments only (strings kept) — used for module/instance scanning."""
    out: List[str] = []
    i = 0
    n = len(text)
    state = "code"
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line"
                out.append("  ")
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                out.append("  ")
                i += 2
                continue
            if c == '"':
                state = "str"
                out.append(c)
                i += 1
                continue
            out.append(c)
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
                out.append(c)
            else:
                out.append(" ")
            i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                state = "code"
                out.append("  ")
                i += 2
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
        else:
            if c == "\\" and i + 1 < n:
                out.append(c + text[i + 1])
                i += 2
                continue
            out.append(c)
            if c == '"':
                state = "code"
            i += 1
    return "".join(out)


def _mask_task_functions(text: str) -> str:
    """Replace task/function bodies with spaces (length/newlines preserved)."""
    return re.sub(
        r"\b(task|function)\b[\s\S]*?\b(endtask|endfunction)\b",
        lambda mm: re.sub(r"[^\n]", " ", mm.group(0)),
        text,
    )


def _offset_to_line_col(text: str, offset: int) -> Tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    nl = text.rfind("\n", 0, offset)
    col = offset if nl < 0 else offset - nl - 1
    return line, col


# ---------------------------------------------------------------------------
# Index data
# ---------------------------------------------------------------------------

_INDEX_CACHE_VERSION = "v34.0"
_INDEX_CACHE_KEEP = 12          # prune old cache files (per project / per edit)


def _index_cache_dir() -> str:
    d = os.environ.get("WAVEBRIDGE_SOURCE_INDEX_CACHE", "").strip()
    if not d:
        d = os.path.join(os.path.expanduser("~"), ".wavebridge", "cache", "sourceindex")
    return d


def _index_cache_enabled() -> bool:
    return os.environ.get("WAVEBRIDGE_NO_INDEX_CACHE", "").strip().lower() not in ("1", "true", "yes", "on")


def _slang_version() -> str:
    try:
        from importlib.metadata import version
        return version("pyslang")
    except Exception:
        try:
            import pyslang  # type: ignore
            return str(getattr(pyslang, "__version__", "?"))
        except Exception:
            return "none"


class SourceIndex:
    """Per-run source index (tokens + signal source locations)."""

    def __init__(self, project_dir: str, source_files: Sequence[str], signals: Sequence[SignalInfo],
                 incdirs: Optional[Sequence[str]] = None, defines: Optional[Sequence[str]] = None):
        self.project_dir = os.path.abspath(project_dir)
        self.source_files = [s.replace("\\", "/") for s in source_files]
        self.signals = list(signals)
        # v0.25.0: compile context for pyslang — include dirs and macros
        # (run.json incdirs / defines; manual projects can set them too).
        self.incdirs = [str(x) for x in (incdirs or []) if str(x).strip()]
        self.defines = [str(x) for x in (defines or []) if str(x).strip()]
        self._by_scope_name: Dict[Tuple[str, str], List[SignalInfo]] = {}
        self._scopes: List[str] = []
        # v0.25.0: lookup maps for _resolve_targets — with a full elaborated
        # hierarchy (hundreds of scopes) the old linear scan over all scopes
        # per (instance, signal) call was ~65 s on E203 (80k calls × 733 scopes).
        self._scope_set: set = set()
        self._scope_by_suffix: Dict[str, List[str]] = {}
        self._scope_by_last: Dict[str, List[str]] = {}
        self._target_cache: Dict[Tuple[str, str], List[str]] = {}
        self._signal_paths: set = set()
        # v0.28.0: O(1) signal lookup by id — the old ``next(s for s in self.signals…)``
        # scan was O(signals) per declaration and made a 22,891-signal full-VCD
        # project take ~27 s to index (vs ~12 s with 804 signals).
        self._sig_by_id: Dict[str, SignalInfo] = {}
        for s in self.signals:
            self._sig_by_id.setdefault(s.id, s)
            self._by_scope_name.setdefault((s.scope, s.name), []).append(s)
            if s.scope and s.scope not in self._scopes:
                self._scopes.append(s.scope)
            self._signal_paths.add(s.path)
        for sc in self._scopes:
            self._scope_set.add(sc)
            parts = sc.split(".")
            for i in range(len(parts)):
                self._scope_by_suffix.setdefault(".".join(parts[i:]), []).append(sc)
            self._scope_by_last.setdefault(parts[-1], []).append(sc)
        self.tokens_by_file: Dict[str, List[dict]] = {}
        self.decl_by_file: Dict[str, List[dict]] = {}
        # v0.24.0: module-type names at instantiation sites ("counter #(...) u_dut (")
        # → the module definition location.  Rendered as .modref spans; double-click
        # jumps to `module counter`.  Kept out of `tokens` (which stays signal/port only).
        self.module_refs_by_file: Dict[str, List[dict]] = {}
        self.src_map: Dict[str, dict] = {}
        self.engine = "regex"
        self.notes: List[str] = []
        self.diag: Dict[str, Any] = {"total": 0, "errors": 0, "warnings": 0,
                                     "include_missing": 0, "include_missing_files": [], "codes": []}
        self.hierarchy: Dict[str, Any] = {"instances": [], "roots": [], "module_defs": {}}
        self.cache_status = "off"          # v0.33.0: hit | miss | built+saved | off
        self._build()

    # -------------------------------------------------------------- hierarchy
    def _finalize_hierarchy(self, inst_infos: List[dict], module_defs: Dict[str, dict]) -> None:
        """Turn a flat instance list into a tree-friendly hierarchy payload."""
        by_path = {}
        for it in inst_infos:
            p = it.get("path") or ""
            if not p or p in by_path:
                continue
            by_path[p] = it
        root_paths = set(by_path)
        for p in list(by_path):
            if "." in p:
                # nearest ancestor instance (generate-block instances live at
                # `...core.genblk1.pcpi_mul`, whose parent genblk1 is not an
                # instance node → attach to `...core`).
                parent = p.rsplit(".", 1)[0]
                while parent and parent not in by_path and "." in parent:
                    parent = parent.rsplit(".", 1)[0]
                if parent in by_path:
                    by_path[p]["parent"] = parent
                    root_paths.discard(p)
        for p, it in by_path.items():
            it["name"] = p.rsplit(".", 1)[-1]
            it["depth"] = p.count(".")
            if not it.get("def"):
                md = module_defs.get(it.get("module", ""))
                if md:
                    it["def"] = dict(md)
        out = []
        for p in sorted(by_path, key=lambda x: (x.count("."), x)):
            it = by_path[p]
            out.append({
                "path": p,
                "name": it["name"],
                "module": it.get("module", ""),
                "parent": it.get("parent"),
                "depth": it["depth"],
                "def": it.get("def"),
            })
        self.hierarchy = {
            "instances": out,
            "roots": sorted(root_paths, key=lambda x: (x.count("."), x)),
            "module_defs": module_defs,
        }

    def hierarchy_payload(self) -> dict:
        """Payload for ``GET /api/hierarchy`` (design hierarchy → source file)."""
        h = self.hierarchy or {"instances": [], "roots": [], "module_defs": {}}
        # signal counts per scope (direct signals only)
        counts: Dict[str, int] = {}
        for s in self.signals:
            counts[s.scope] = counts.get(s.scope, 0) + 1
        all_insts = list(h.get("instances", []))

        # Keep only instances that are relevant to *this waveform*: the file
        # being simulated may declare other modules never instantiated by the
        # top (e.g. picorv32.v also defines picorv32_axi / picorv32_wb), and
        # UVM packages contribute no design hierarchy.  An instance is kept if
        # its path is a VCD scope, or an ancestor scope of one, or has any
        # signal in its subtree.  If the waveform has no scopes at all, keep
        # everything (pure source-only view).
        scopes = set(counts)
        flat_waveform = False
        if scopes:
            keep = set()
            for it in all_insts:
                p = it["path"]
                if p in scopes:
                    keep.add(p)
                elif any(sc.startswith(p + ".") for sc in scopes):
                    keep.add(p)
            # close under ancestors (synthetic/generate parents)
            for p in list(keep):
                cur = p
                while "." in cur:
                    cur = cur.rsplit(".", 1)[0]
                    if cur in {i["path"] for i in all_insts}:
                        keep.add(cur)
            if keep:
                # v0.25.0: distinguish a FLAT waveform (e.g. $dumpvars(1, tb):
                # only the top scope has signals, every sub-instance is absent)
                # from an actually hierarchical one.  The old filter kept only
                # the scoped instances, so a flat VCD collapsed the whole design
                # to the top instance (E203: 855 instances → 1) and the frontend
                # then dumped 151 module definitions as misleading "仅源码" roots.
                # If a kept instance has design descendants that are not kept,
                # treat the waveform as flat/partial and keep the full RTL
                # subtree rooted at the waveform's scopes instead.
                # "Flat" = the waveform's scopes are only TOP-LEVEL (kept instances
                # are all roots: no kept instance is an ancestor of another kept
                # instance) while the RTL design has instances below them.  A
                # normal hierarchical VCD where a few leaf instances simply have
                # no scopes is NOT flat and keeps the old waveform-relevance filter.
                all_paths = {it["path"] for it in all_insts}
                unkept = all_paths - keep
                keep_has_nested = any(
                    any(o != p and p.startswith(o + ".") for o in keep) for p in keep
                )
                has_unkept_descendant = False
                for p in unkept:
                    cur = p
                    while "." in cur:
                        cur = cur.rsplit(".", 1)[0]
                        if cur in keep:
                            has_unkept_descendant = True
                            break
                    if has_unkept_descendant:
                        break
                if has_unkept_descendant and not keep_has_nested:
                    flat_waveform = True
                    root_keep = set()
                    for it in all_insts:
                        p = it["path"]
                        if any(sc == p or sc.startswith(p + ".") or p.startswith(sc + ".") for sc in scopes):
                            root_keep.add(p)
                    if root_keep:
                        all_insts = [it for it in all_insts if it["path"] in root_keep]
                else:
                    all_insts = [it for it in all_insts if it["path"] in keep]
        roots = [it["path"] for it in all_insts if not it.get("parent")]
        insts = []
        for it in all_insts:
            d = dict(it)
            d["signals"] = counts.get(it["path"], 0)
            # signals in the whole subtree (incl. generate blocks / synthetic scopes)
            p = it["path"]
            d["subtree_signals"] = sum(n for sc, n in counts.items() if sc == p or sc.startswith(p + "."))
            # v0.25.0: flat/partial waveform marker — True when this instance has
            # no scope (nor descendant scope) in the loaded waveform.
            d["waveform_absent"] = not any(sc == p or sc.startswith(p + ".") for sc in counts)
            insts.append(d)
        # v0.25.0: note shown by the hierarchy panel when the waveform is flat
        flat_note = ""
        if flat_waveform:
            flat_note = ("当前波形是平铺的（只有顶层 scope，没有子实例的 $scope）："
                         "层级按 RTL 展开显示；未出现在波形里的实例没有信号，无法从波形添加信号。")
        return {
            "ok": True,
            "engine": self.engine,
            "instances": insts,
            "roots": roots,
            "module_defs": dict(h.get("module_defs", {})),
            "scope_counts": counts,
            "flat_waveform": flat_waveform,
            "flat_note": flat_note,
        }

    # ----------------------------------------------------------- signal match
    def _resolve_targets(self, inst_path: str, name: str) -> List[str]:
        """VCD signal ids for signal ``name`` inside instance ``inst_path``."""
        key = (inst_path, name)
        cached = self._target_cache.get(key)
        if cached is not None:
            return list(cached)
        scopes = [inst_path]
        # Some simulators flatten the root or append generate indices; try
        # scopes that end with the instance path, then any scope ending with
        # the last component.
        for sc in self._scope_by_suffix.get(inst_path, ()):
            if sc != inst_path and sc not in scopes:
                scopes.append(sc)
        # ...or an instance path that ends with the scope path (scope is a
        # dotted suffix of the instance path, e.g. a flattened/hierarchical blend)
        parts = inst_path.split(".")
        for i in range(1, len(parts)):
            suf = ".".join(parts[i:])
            if suf in self._scope_set and suf not in scopes:
                scopes.append(suf)
        out: List[str] = []
        for sc in scopes:
            for sig in self._by_scope_name.get((sc, name), []):
                if sig.id not in out:
                    out.append(sig.id)
        if not out:
            last = inst_path.split(".")[-1]
            for sc in self._scope_by_last.get(last, ()):
                for sig in self._by_scope_name.get((sc, name), []):
                    if sig.id not in out:
                        out.append(sig.id)
        # De-dup aliases of the same vcd id family: keep all distinct ids.
        self._target_cache[key] = list(out)
        return out

    # ----------------------------------------------------------------- build
    def _build(self) -> None:
        for f in self.source_files:
            self.tokens_by_file.setdefault(f, [])
            self.decl_by_file.setdefault(f, [])
        used_pyslang = False
        disabled = os.environ.get("WAVEBRIDGE_NO_PYSLANG", "").strip().lower() in ("1", "true", "yes", "on")
        if disabled:
            self.notes.append("WAVEBRIDGE_NO_PYSLANG=1：强制使用正则索引。")
        try:
            if disabled:
                raise ImportError("pyslang disabled by WAVEBRIDGE_NO_PYSLANG")
            from . import indexer_slang  # local module (keeps pyslang optional)

            # v0.33.0 (GPT-6.3-Astra): persist the elaborated *lightweight* index
            # (tokens / hierarchy / src_map — plain Python data, no pyslang AST).
            # A cache hit skips the whole pyslang build: E203 iter1 9.7 s → ~0.1 s.
            t_cache = time.time()
            cache_key = self._cache_key()
            state = self._load_state(cache_key) if cache_key else None
            if state is not None:
                self._apply_state(state)
                used_pyslang = True
                self.engine = "pyslang"
                self.cache_status = "hit"
            else:
                self.cache_status = "miss"
                model = indexer_slang.build_model(self.project_dir, self.source_files,
                                                  incdirs=self.incdirs, defines=self.defines)
                if model is not None:
                    self._build_from_model(model)
                    used_pyslang = True
                    self.engine = "pyslang"
                    self.diag = model.get("diag") or self.diag
                    for n in (model.get("notes") or []):
                        if n not in self.notes:
                            self.notes.append(n)
                    if cache_key:
                        try:
                            self._save_state(cache_key, time.time() - t_cache)
                            self.cache_status = "built+saved" if _index_cache_enabled() else "off"
                        except Exception:
                            pass
        except Exception as e:  # noqa: BLE001 - fall back to regex
            self.notes.append(f"pyslang 不可用或解析失败，使用正则回退: {type(e).__name__}: {e}")
        if not used_pyslang:
            self._build_from_regex()

    # ---- v0.33.0: lightweight index persistence ---------------------------
    _STATE_KEYS = ("tokens_by_file", "decl_by_file", "module_refs_by_file", "src_map",
                   "diag", "notes", "hierarchy")
    # cache-only metadata (not attributes of the index itself)
    _STATE_EXTRA = ("include_files", "incdir_listing", "deps")

    def _incdir_listing(self) -> str:
        """Fingerprint of the *file names* under the include dirs (v0.34.0).

        A changed include file content is caught by the recorded deps (below);
        this listing only catches a NEW file appearing in an include dir that
        could shadow a `include (name resolution) — so it is names-only and does
        not over-invalidate the cache on edits to unrelated files.
        """
        h = hashlib.sha1()
        base = self.project_dir
        exts = (".v", ".sv", ".vh", ".svh", ".vams", ".h", ".inc", ".f")
        for d in self.incdirs:
            dd = d if (os.path.isabs(d) or re.match(r"^[A-Za-z]:[\\/]", d)) else os.path.join(base, d)
            dd = os.path.abspath(dd)
            h.update(("|dir:" + d).encode("utf-8"))
            if not os.path.isdir(dd):
                h.update(b":missing")
                continue
            names = []
            try:
                for root, _dirs, files in os.walk(dd):
                    for fn in files:
                        if fn.lower().endswith(exts):
                            names.append(os.path.relpath(os.path.join(root, fn), dd).replace("\\", "/"))
            except OSError:
                pass
            names.sort()
            h.update((":" + "|".join(names)).encode("utf-8", "replace"))
        return h.hexdigest()[:16]

    def _cache_key(self) -> Optional[str]:
        """Fingerprint of everything that affects the elaborated index (v0.34.0).

        * format version + pyslang version + project_dir
        * defines / incdirs / sources in their ORIGINAL order (compile order)
        * each source file's size + sha1, in order
        * the waveform signal table (token targets are resolved against it)
        * include-dir file-name listing (shadowing guard; content is checked by
          the recorded include deps on cache load)
        """
        try:
            h = hashlib.sha1()
            h.update(_INDEX_CACHE_VERSION.encode("utf-8"))
            h.update(("|pyslang:" + _slang_version()).encode("utf-8"))
            h.update(("|project:" + os.path.abspath(self.project_dir)).encode("utf-8"))
            h.update(("|defines:" + "\x1f".join(self.defines)).encode("utf-8"))
            h.update(("|incdirs:" + "\x1f".join(self.incdirs)).encode("utf-8"))
            # the index resolves token targets against the waveform's signal
            # table → the signal set (ids + paths) is part of the cache key.
            sigs = []
            for sg in (self.signals or []):
                try:
                    sigs.append("%s|%s|%s|%s|%s" % (getattr(sg, "id", ""), getattr(sg, "path", ""),
                                                   getattr(sg, "scope", ""), getattr(sg, "name", ""),
                                                   getattr(sg, "width", "")))
                except Exception:
                    pass
            sigs.sort()
            h.update(("|signals:%d:" % len(sigs)).encode("utf-8"))
            h.update(hashlib.sha1("\n".join(sigs).encode("utf-8", "replace")).digest())
            base = self.project_dir
            for rel in self.source_files:                 # compile order preserved
                absp = rel if (os.path.isabs(rel) or re.match(r"^[A-Za-z]:/", rel)) else os.path.join(base, rel)
                absp = os.path.abspath(absp)
                try:
                    st = os.stat(absp)
                    with open(absp, "rb") as fh:
                        data = fh.read()
                    h.update(("|s:" + rel + ":" + str(st.st_size) + ":").encode("utf-8"))
                    h.update(hashlib.sha1(data).digest())
                except OSError:
                    h.update(("|s:" + rel + ":missing").encode("utf-8"))
            h.update(("|inclist:" + self._incdir_listing()).encode("utf-8"))
            return h.hexdigest()[:24]
        except Exception:
            return None

    # ---- recorded include dependencies -----------------------------------
    def _deps_now(self) -> List[dict]:
        """size + sha1 of every include file the last build actually read."""
        out: List[dict] = []
        for fp in (getattr(self, "include_files", None) or []):
            try:
                st = os.stat(fp)
                with open(fp, "rb") as fh:
                    data = fh.read()
                out.append({"path": fp, "size": st.st_size, "sha1": hashlib.sha1(data).hexdigest()})
            except OSError:
                out.append({"path": fp, "missing": True})
        return out

    def _deps_valid(self, deps) -> bool:
        """True when every recorded include dep still has the same content."""
        if not deps:
            return True
        for d in deps:
            try:
                fp = d.get("path")
                st = os.stat(fp)
                if d.get("missing"):
                    return False
                if int(st.st_size) != int(d.get("size", -1)):
                    return False
                with open(fp, "rb") as fh:
                    if hashlib.sha1(fh.read()).hexdigest() != d.get("sha1"):
                        return False
            except OSError:
                return False
            except Exception:
                return False
        return True

    def _cache_path(self, key: str) -> str:
        return os.path.join(_index_cache_dir(), "srcidx-%s.pkl" % key)

    def _load_state(self, key: str) -> Optional[dict]:
        if not _index_cache_enabled():
            return None
        path = self._cache_path(key)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "rb") as fh:
                state = pickle.load(fh)
            if not isinstance(state, dict) or state.get("version") != _INDEX_CACHE_VERSION:
                return None
            for k in self._STATE_KEYS:
                if k not in state:
                    return None
            if not self._deps_valid(state.get("deps")):
                return None
            if state.get("incdir_listing") != self._incdir_listing():
                return None
            self.include_files = list(state.get("include_files") or [])
            return state
        except Exception:
            return None

    def _apply_state(self, state: dict) -> None:
        for k in self._STATE_KEYS:
            setattr(self, k, state.get(k))
        if not isinstance(self.hierarchy, dict):
            self.hierarchy = {"instances": [], "roots": [], "module_defs": {}}

    def _save_state(self, key: str, build_seconds: float) -> None:
        if not _index_cache_enabled():
            return
        try:
            d = _index_cache_dir()
            os.makedirs(d, exist_ok=True)
            state = {"version": _INDEX_CACHE_VERSION, "key": key,
                     "created": time.time(), "build_seconds": round(build_seconds, 2),
                     "engine": "pyslang"}
            for k in self._STATE_KEYS:
                state[k] = getattr(self, k, None)
            state["include_files"] = list(getattr(self, "include_files", None) or [])
            state["incdir_listing"] = self._incdir_listing()
            state["deps"] = self._deps_now()
            path = self._cache_path(key)
            tmp = path + ".%d.tmp" % os.getpid()
            with open(tmp, "wb") as fh:
                pickle.dump(state, fh, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, path)
            # prune old cache files (keep the most recent _INDEX_CACHE_KEEP)
            try:
                files = [os.path.join(d, f) for f in os.listdir(d) if f.startswith("srcidx-") and f.endswith(".pkl")]
                files.sort(key=lambda f: os.path.getmtime(f), reverse=True)
                for old in files[_INDEX_CACHE_KEEP:]:
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            except Exception:
                pass
        except Exception:
            pass

    def _build_from_model(self, model: dict) -> None:
        """model = {files: {rel: text}, instances: [...], modules: {...}}."""
        texts: Dict[str, str] = model["files"]
        self.include_files = list(model.get("include_files") or [])
        instances: List[dict] = model["instances"]  # [{path, module, decls: [{name, kind, file, line, col}]}]
        # module -> declared names
        module_names: Dict[str, Dict[str, str]] = {}  # module -> {name: kind}
        for inst in instances:
            mn = module_names.setdefault(inst["module"], {})
            for d in inst["decls"]:
                mn.setdefault(d["name"], d["kind"])
        # instances of a module (paths)
        module_inst_paths: Dict[str, List[str]] = {}
        for inst in instances:
            module_inst_paths.setdefault(inst["module"], []).append(inst["path"])

        # 1) declaration tokens
        for inst in instances:
            for d in inst["decls"]:
                f = d["file"]
                if f not in self.tokens_by_file:
                    continue
                key = (f, d["line"], d["col"])
                targets = self._resolve_targets(inst["path"], d["name"])
                tok = self._find_or_add_token(f, d["line"], d["col"], d["name"], "port" if d["kind"] == "port" else "signal")
                for tid in targets:
                    if tid not in tok["targets"]:
                        tok["targets"].append(tid)
                if inst["path"] not in tok["instances"]:
                    tok["instances"].append(inst["path"])
                tok["module"] = inst["module"]
                decl = {"file": f, "line": d["line"], "col": d["col"], "end_col": d["col"] + len(d["name"]), "name": d["name"], "kind": d["kind"]}
                for tid in targets:
                    sig = self._sig_by_id.get(tid)
                    if sig and sig.path not in self.src_map:
                        self.src_map[sig.path] = {"file": f, "line": d["line"], "col": d["col"], "end_col": d["col"] + len(d["name"])}

        # 2) reference tokens: scan each module's text for declared names
        for f, text in texts.items():
            masked = mask_comments_strings(text)
            # module bodies in this file (from model definitions or regex)
            for mod_name, body_range in self._module_ranges(masked, model, f):
                names = module_names.get(mod_name, {})
                if not names:
                    continue
                start, end = body_range
                seg = masked[start:end]
                pattern = re.compile(r"(?<![\w$])(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?![\w$])")
                for m in pattern.finditer(seg):
                    name = m.group(1)
                    off = start + m.start()
                    line, col = _offset_to_line_col(text, off)
                    existing = self._token_at(f, line, col)
                    if existing is not None:
                        continue
                    tok = {
                        "line": line, "col": col, "end_col": col + len(name), "text": name,
                        "kind": names[name], "targets": [], "module": mod_name, "instances": [],
                    }
                    for ip in module_inst_paths.get(mod_name, []):
                        for tid in self._resolve_targets(ip, name):
                            if tid not in tok["targets"]:
                                tok["targets"].append(tid)
                        if ip not in tok["instances"]:
                            tok["instances"].append(ip)
                    self.tokens_by_file[f].append(tok)

        for f in self.tokens_by_file:
            self.tokens_by_file[f].sort(key=lambda t: (t["line"], t["col"]))

        # hierarchy: instances → module definition location (from pyslang's
        # elaborated instance tree; modules never instantiated get a regex
        # fallback location).
        module_defs: Dict[str, dict] = {}
        for inst in instances:
            d = inst.get("def")
            if d and inst["module"] not in module_defs:
                module_defs[inst["module"]] = dict(d)
        for f, text in texts.items():
            masked = mask_comments_strings(text)
            for mod_name, (start, end) in self._module_ranges(masked, model, f):
                if mod_name in module_defs:
                    continue
                mm = re.search(r"\bmodule\s+" + re.escape(mod_name) + r"\b", masked[start:end])
                if mm:
                    off = start + mm.start() + mm.group(0).rfind(mod_name)
                    _ln, _col = _offset_to_line_col(text, off)
                    module_defs[mod_name] = {"file": f, "line": _ln, "col": _col}
        self._finalize_hierarchy(instances, module_defs)
        # v0.24.0: module instantiation references → jump-to-definition anchors
        for f, text in texts.items():
            masked = mask_comments_strings(text)
            self._add_module_refs(f, text, masked, self._module_ranges(masked, model, f), module_defs)
        for f in self.module_refs_by_file:
            self.module_refs_by_file[f].sort(key=lambda t: (t["line"], t["col"]))

    def _module_ranges(self, masked: str, model: dict, f: str):
        """Yield (module_name, (start_offset, end_offset)) for the file."""
        out = []
        for mod in model.get("modules", {}).get(f, []):
            out.append((mod["name"], (mod["start"], mod["end"])))
        if out:
            return out
        # Fallback: regex range detection.
        for m in _MODULE_RE.finditer(masked):
            name = m.group(1)
            em = _ENDMODULE_RE.search(masked, m.end())
            end = em.start() if em else len(masked)
            out.append((name, (m.start(), end)))
        return out

    def _find_or_add_token(self, f: str, line: int, col: int, text: str, kind: str) -> dict:
        existing = self._token_at(f, line, col)
        if existing is not None:
            if existing["kind"] != "port" and kind == "port":
                existing["kind"] = "port"
            return existing
        tok = {"line": line, "col": col, "end_col": col + len(text), "text": text, "kind": kind, "targets": [], "instances": []}
        self.tokens_by_file[f].append(tok)
        return tok

    def _token_at(self, f: str, line: int, col: int) -> Optional[dict]:
        for t in self.tokens_by_file.get(f, []):
            if t["line"] == line and t["col"] == col:
                return t
        return None

    # --------------------------------------------------------- regex fallback
    def _regex_declarations(
        self, masked: str, text: str, mod_start: int, mod_end: int, mod_end_pos: int
    ) -> Dict[str, Tuple[str, int, int]]:
        """Extract port/signal declarations for one module without pyslang.

        Returns ``{name: (kind, line, col)}``.  Designed to be conservative:
        parameters and task/function arguments are never reported as ports.
        """
        decls: Dict[str, Tuple[str, int, int]] = {}
        n = len(masked)

        def skip_ws(p: int) -> int:
            while p < n and masked[p] in " \t\r\n":
                p += 1
            return p

        def match_group(p: int, open_ch: str = "(", close_ch: str = ")") -> int:
            """Given index of open_ch, return index just after matching close."""
            depth = 0
            i = p
            while i < n:
                c = masked[i]
                if c == open_ch:
                    depth += 1
                elif c == close_ch:
                    depth -= 1
                    if depth == 0:
                        return i + 1
                i += 1
            return n

        def blank_ranges(s: str) -> str:
            return re.sub(r"\[[^\]]*\]", lambda mm: " " * len(mm.group(0)), s)

        def idents(s: str) -> List[Tuple[str, int]]:
            return [(mm.group(1), mm.start(1)) for mm in re.finditer(r"(?<![\w$])([A-Za-z_][\w$]*)(?![\w$])", s)]

        def to_line_col(off: int) -> Tuple[int, int]:
            return _offset_to_line_col(text, off)

        # --- optional #( parameter list ) then ( port list ) ---------------
        p = skip_ws(mod_end)
        if p < n and masked[p] == "#":
            p = skip_ws(p + 1)
            if p < n and masked[p] == "(":
                p = match_group(p)
        p = skip_ws(p)
        port_region = None
        if p < n and masked[p] == "(":
            pe = match_group(p)
            port_region = (p + 1, pe - 1)
        elif p < n and masked[p] == ";":
            port_region = None

        has_ansi_dir = False
        header_port_names: List[str] = []
        if port_region is not None:
            ps, pe = port_region
            region = blank_ranges(masked[ps:pe])
            if re.search(r"\b(input|output|inout)\b", region):
                has_ansi_dir = True
                cur_dir = None
                seg_start = 0
                # split on commas at top level (ranges already blanked)
                segments: List[Tuple[int, int]] = []
                depth = 0
                for i, ch in enumerate(region):
                    if ch in "([{":
                        depth += 1
                    elif ch in ")]}":
                        depth -= 1
                    elif ch == "," and depth == 0:
                        segments.append((seg_start, i))
                        seg_start = i + 1
                segments.append((seg_start, len(region)))
                for a, b in segments:
                    seg = region[a:b]
                    dm = re.search(r"\b(input|output|inout)\b", seg)
                    if dm:
                        cur_dir = dm.group(1)
                    ids = [(nm, off) for nm, off in idents(seg) if nm not in _VERILOG_KEYWORDS]
                    if not ids:
                        continue
                    nm, off = ids[-1]
                    header_port_names.append(nm)
                    if cur_dir:
                        line, col = to_line_col(ps + a + off)
                        decls.setdefault(nm, ("port", line, col))
            else:
                # non-ANSI header: bare port names
                for nm, off in idents(region):
                    if nm in _VERILOG_KEYWORDS:
                        continue
                    header_port_names.append(nm)

        # Non-ANSI port declarations live in the module body: `input a, b;`
        # (scan the task/function-masked body so task arguments are ignored).
        body_start = mod_start
        body_no_tf = _mask_task_functions(masked[body_start:mod_end_pos])
        if not has_ansi_dir:
            for stmt in re.finditer(r"(?m)^[ \t]*(input|output|inout)\b([^;]*);", body_no_tf):
                seg_text = blank_ranges(stmt.group(2))
                base = stmt.start(2)
                seg_start = 0
                for part in seg_text.split(","):
                    ids2 = [(nm, off) for nm, off in idents(part) if nm not in _VERILOG_KEYWORDS]
                    if ids2:
                        nm, off = ids2[-1]
                        line, col = to_line_col(body_start + base + seg_start + off)
                        decls.setdefault(nm, ("port", line, col))
                        if nm not in header_port_names:
                            header_port_names.append(nm)
                    seg_start += len(part) + 1
            # header-only names without a body declaration: locate in header
            if port_region is not None:
                ps, pe = port_region
                region = masked[ps:pe]
                for nm in header_port_names:
                    if nm in decls:
                        continue
                    mm = re.search(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])", region)
                    if mm:
                        line, col = to_line_col(ps + mm.start())
                        decls.setdefault(nm, ("port", line, col))

        # --- body signal declarations --------------------------------------
        for dm in _BARE_DECL_RE.finditer(body_no_tf):
            nm = dm.group(1)
            if nm in _VERILOG_KEYWORDS:
                continue
            line, col = to_line_col(body_start + dm.start(1))
            decls.setdefault(nm, ("signal", line, col))
        return decls

    # --------------------------------------------------------- regex fallback
    def _build_from_regex(self) -> None:
        self.engine = "regex"
        texts: Dict[str, str] = {}
        for f in self.source_files:
            p = os.path.join(self.project_dir, f)
            try:
                texts[f] = open(p, "r", encoding="utf-8", errors="replace").read()
            except OSError:
                texts[f] = ""
        # 1) module blocks per file
        blocks: Dict[str, List[dict]] = {}
        declared: Dict[str, Dict[str, str]] = {}
        module_defs: Dict[str, dict] = {}
        for f, text in texts.items():
            masked = mask_comments(text)
            blocks[f] = []
            for m in _MODULE_RE.finditer(masked):
                name = m.group(1)
                em = _ENDMODULE_RE.search(masked, m.end())
                end = em.start() if em else len(masked)
                if name not in module_defs:
                    _ln, _col = _offset_to_line_col(text, m.start(1))
                    module_defs[name] = {"file": f, "line": _ln, "col": _col}
                body = masked[m.start():end]
                # Mask task/function bodies: their input/output arguments are
                # NOT module ports and must never be linked to waveform signals.
                body_no_tf = _mask_task_functions(body)
                decls: Dict[str, Tuple[str, int, int]] = self._regex_declarations(
                    masked, text, m.start(), m.end(), end
                )
                # Only real ports / signals are indexed.  Parameters and
                # task arguments are deliberately excluded (they are not
                # waveform signals in the VCD sense).
                declared.setdefault(name, {})
                for nm, (kind, line, col) in decls.items():
                    declared[name].setdefault(nm, kind)
                blocks[f].append({"name": name, "start": m.start(), "end": end, "text": body,
                                  "text_no_tf": body_no_tf, "decl_pos": decls})
        # 2) instances
        # v0.14: non-module type declarations (interface / class / package /
        # program / primitive / checker).  Instances of those must NOT become
        # "module without source" nodes, while an instance whose TYPE is not
        # declared anywhere and not one of these is kept as a missing module
        # (def=None) so the hierarchy can flag "缺源码".
        _non_module_types = set()
        _nm_re = re.compile(r"\b(?:interface|class|package|program|primitive|checker)\s+(?:automatic\s+|static\s+)?([A-Za-z_][\w$]*)")
        for _f, _text in texts.items():
            for _m in _nm_re.finditer(mask_comments(_text)):
                _non_module_types.add(_m.group(1))
        inst_edges: List[Tuple[str, str, str]] = []  # (parent_module, module, inst_name)
        for f, text in texts.items():
            masked = mask_comments(text)
            for b in blocks[f]:
                body = masked[b["start"]:b["end"]]
                for im in _INSTANCE_RE.finditer(body):
                    typ, inst = im.group(1), im.group(2)
                    if typ in _NON_INSTANCE_TYPES or typ in _VERILOG_KEYWORDS:
                        continue
                    if typ not in declared and typ in _non_module_types:
                        continue
                    if inst in _VERILOG_KEYWORDS:
                        continue
                    inst_edges.append((b["name"], typ, inst))
        # top modules: declared but never instantiated; prefer configured top
        instantiated = {m for _, m, _ in inst_edges}
        tops = [m for m in declared if m not in instantiated]
        # Build instance paths by walking from tops (guard against cycles).
        inst_paths: Dict[str, List[str]] = {}
        children: Dict[str, List[Tuple[str, str]]] = {}
        for parent, mod, inst in inst_edges:
            children.setdefault(parent, []).append((mod, inst))
        hier_insts: List[dict] = []

        def walk(mod: str, prefix: str, depth: int = 0):
            if depth > 20:
                return
            for child_mod, inst_name in children.get(mod, []):
                path = f"{prefix}.{inst_name}" if prefix else inst_name
                inst_paths.setdefault(child_mod, []).append(path)
                hier_insts.append({"path": path, "module": child_mod, "def": dict(module_defs.get(child_mod) or {}) or None})
                walk(child_mod, path, depth + 1)

        for t in tops:
            inst_paths.setdefault(t, []).append(t)
            hier_insts.append({"path": t, "module": t, "def": dict(module_defs.get(t) or {}) or None})
            walk(t, t)
        # Any module not reachable (e.g. parameterised top) gets its own name.
        for mod in declared:
            if mod not in inst_paths:
                inst_paths[mod] = [mod]
                hier_insts.append({"path": mod, "module": mod, "def": dict(module_defs.get(mod) or {}) or None})
        self._finalize_hierarchy(hier_insts, module_defs)

        module_names = declared
        module_inst_paths = inst_paths
        # 3) decl tokens
        for f, blks in blocks.items():
            text = texts[f]
            for b in blks:
                mod = b["name"]
                decl_pos = b.get("decl_pos") or {}
                for nm, kind in module_names.get(mod, {}).items():
                    pos = decl_pos.get(nm)
                    if pos is None:
                        continue
                    _, line, col = pos
                    tok = self._find_or_add_token(f, line, col, nm, kind)
                    tok["module"] = mod
                    for ip in module_inst_paths.get(mod, []):
                        for tid in self._resolve_targets(ip, nm):
                            if tid not in tok["targets"]:
                                tok["targets"].append(tid)
                        if ip not in tok["instances"]:
                            tok["instances"].append(ip)
                    for tid in tok["targets"]:
                        sig = self._sig_by_id.get(tid)
                        if sig and sig.path not in self.src_map:
                            self.src_map[sig.path] = {"file": f, "line": line, "col": col, "end_col": col + len(nm)}
            # 4) reference tokens
            for b in blks:
                mod = b["name"]
                names = module_names.get(mod, {})
                if not names:
                    continue
                masked = mask_comments_strings(text)
                seg = masked[b["start"]:b["end"]]
                # Do not create reference tokens inside task/function bodies
                # for their own arguments (they are not module signals).
                seg_no_tf = _mask_task_functions(seg)
                pattern = re.compile(r"(?<![\w$])(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?![\w$])")
                for m in pattern.finditer(seg_no_tf):
                    nm = m.group(1)
                    off = b["start"] + m.start()
                    line, col = _offset_to_line_col(text, off)
                    if self._token_at(f, line, col) is not None:
                        continue
                    tok = {"line": line, "col": col, "end_col": col + len(nm), "text": nm,
                           "kind": names[nm], "targets": [], "module": mod, "instances": []}
                    for ip in module_inst_paths.get(mod, []):
                        for tid in self._resolve_targets(ip, nm):
                            if tid not in tok["targets"]:
                                tok["targets"].append(tid)
                        if ip not in tok["instances"]:
                            tok["instances"].append(ip)
                    self.tokens_by_file[f].append(tok)
        for f in self.tokens_by_file:
            self.tokens_by_file[f].sort(key=lambda t: (t["line"], t["col"]))
        # v0.24.0: module instantiation references → jump-to-definition anchors
        for f, blks in blocks.items():
            masked = mask_comments_strings(texts[f])
            ranges = [(b["name"], (b["start"], b["end"])) for b in blks]
            self._add_module_refs(f, texts[f], masked, ranges, module_defs)
        for f in self.module_refs_by_file:
            self.module_refs_by_file[f].sort(key=lambda t: (t["line"], t["col"]))

    # ------------------------------------------------- v0.24.0 module refs
    def _add_module_refs(self, f: str, text: str, masked: str,
                         module_ranges: List[Tuple[str, Tuple[int, int]]],
                         module_defs: Dict[str, dict]) -> int:
        """Find module instantiations inside each module body and record the
        module-type name (e.g. ``counter`` in ``counter #(...) u_dut (``) with the
        location of its definition.

        The regex is deliberately applied only to known module names so
        function calls / variable declarations are never tagged.
        """
        known = set(module_defs.keys())
        if not known:
            return 0
        added = 0
        out = self.module_refs_by_file.setdefault(f, [])
        seen = set()
        for mod_name, (start, end) in module_ranges:
            seg = masked[start:end]
            for im in _MOD_INST_RE.finditer(seg):
                typ = im.group(1)
                inst = im.group(2)
                if typ not in known or typ == mod_name:
                    continue
                if typ in _NON_INSTANCE_TYPES or inst in _VERILOG_KEYWORDS or inst in _NON_INSTANCE_TYPES:
                    continue
                off = start + im.start(1)
                line, col = _offset_to_line_col(text, off)
                key = (line, col)
                if key in seen:
                    continue
                # a signal/port token at the same spot wins (never shadow declarations)
                if self._token_at(f, line, col) is not None:
                    continue
                seen.add(key)
                d = module_defs.get(typ) or {}
                out.append({
                    "line": line, "col": col, "end_col": col + len(typ), "text": typ,
                    "module": typ, "instance": inst, "in_module": mod_name,
                    "def": {"file": d.get("file"), "line": d.get("line"), "col": d.get("col")},
                })
                added += 1
        return added

    def _find_decl_pos(self, text: str, block: dict, mod: str, nm: str, kind: str) -> Optional[Tuple[int, int]]:
        body_text = text[block["start"]:block["end"]]
        if kind == "port":
            for dm in _ANSI_PORT_RE.finditer(body_text):
                if dm.group(1) == nm:
                    line, col = _offset_to_line_col(text, block["start"] + dm.start(1))
                    return line, col
            # non-ANSI: input ... nm
            for dm in re.finditer(r"\b(input|output|inout)\b([^;)]*)", body_text):
                mm = re.search(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])", dm.group(2))
                if mm:
                    line, col = _offset_to_line_col(text, block["start"] + dm.start(2) + mm.start())
                    return line, col
        for dm in _BARE_DECL_RE.finditer(body_text):
            if dm.group(1) == nm:
                line, col = _offset_to_line_col(text, block["start"] + dm.start(1))
                return line, col
        # last resort: first occurrence inside the module
        mm = re.search(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])", body_text)
        if mm:
            line, col = _offset_to_line_col(text, block["start"] + mm.start())
            return line, col
        return None

    # --------------------------------------------------------------- queries
    def file_index(self, rel_file: str) -> dict:
        rel_file = rel_file.replace("\\", "/")
        toks = self.tokens_by_file.get(rel_file, [])
        # v0.29.0: module declaration names in this file (`module counter`) —
        # rendered as .moddef spans; double-click jumps to instantiation sites.
        mdecls = []
        try:
            defs = ((self.hierarchy or {}).get("module_defs") or {})
            for nm, d in defs.items():
                f = (d.get("file") or "").replace("\\", "/")
                if f != rel_file:
                    continue
                col = d.get("col")
                if col is None:
                    continue
                mdecls.append({
                    "text": nm, "module": nm, "line": d.get("line"), "col": int(col),
                    "end_col": int(col) + len(nm), "file": rel_file,
                    "def": {"file": f, "line": d.get("line"), "col": int(col)},
                })
            mdecls.sort(key=lambda x: (int(x.get("line") or 0), int(x.get("col") or 0)))
        except Exception:
            mdecls = []
        return {
            "file": rel_file,
            "language": "systemverilog" if rel_file.lower().endswith((".sv", ".svh")) else "verilog",
            "engine": self.engine,
            "tokens": toks,
            "module_refs": self.module_refs_by_file.get(rel_file, []),
            "module_decls": mdecls,
            "notes": self.notes,
        }

    def src_for_signal(self, sig: SignalInfo) -> Optional[dict]:
        return self.src_map.get(sig.path)
