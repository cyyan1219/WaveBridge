"""pyslang-backed elaboration model for the source indexer.

Imports pyslang lazily.  Any failure returns ``None`` so ``indexer.py`` falls
back to its regex scanner.  pyslang (slang) is MIT-licensed; see THIRD_PARTY.md.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

from .indexer import _ENDMODULE_RE, _MODULE_RE, mask_comments_strings


def _find_modules(text: str) -> List[dict]:
    masked = mask_comments_strings(text)
    out = []
    for m in _MODULE_RE.finditer(masked):
        name = m.group(1)
        em = _ENDMODULE_RE.search(masked, m.end())
        end = em.start() if em else len(masked)
        out.append({"name": name, "start": m.start(), "end": end})
    return out


def _normalize_slang_defines(defines) -> List[str]:
    """Normalize run defines for pyslang PreprocessorOptions.predefines.

    Accepts "NAME", "NAME=VALUE", "-DNAME", "+define+NAME[=VALUE]" (filelist
    style) and drops malformed entries.
    """
    out: List[str] = []
    seen = set()
    for d in (defines or []):
        if not isinstance(d, str):
            continue
        t = d.strip()
        if not t:
            continue
        for pre in ("-D", "+define+", "+define"):
            if t.startswith(pre):
                t = t[len(pre):]
        if not t:
            continue
        name, val = (t.split("=", 1) + [""])[:2] if "=" in t else (t, "")
        name = name.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_$]*$", name):
            continue
        entry = name + ("=" + val if val != "" else "")
        if entry not in seen:
            seen.add(entry)
            out.append(entry)
    return out


def _diag_name(code) -> str:
    """'DiagCode(EmptyOutputPortConn)' → 'EmptyOutputPortConn'."""
    s = str(code)
    m = re.match(r"^DiagCode\((.+)\)$", s)
    return m.group(1) if m else s


def build_model(project_dir: str, source_files: List[str],
                incdirs=None, defines=None) -> Optional[dict]:
    """Elaborate the sources as ONE compilation unit.

    v0.25.0: accepts the compile context (``incdirs`` / ``defines``) and hands
    it to pyslang's preprocessor: every source becomes an in-memory
    SourceBuffer of one SyntaxTree (fromBuffers), so ``include / ``ifdef /
    derived macros resolve like the compiler does.  Before this each file was
    parsed on its own with fromText: ``include`` directives failed, ``ifdef
    branches were unresolved and declaration sets were incomplete (e.g. E203
    e203_srams had 1 decl instead of 25).

    In-memory buffers (rather than fromFiles) also work when the project path
    contains non-ASCII characters on Windows, where fromFiles() raises
    FileNotFoundError.
    """
    try:
        import pyslang as ps
    except Exception:
        return None

    old_cwd = os.getcwd()
    try:
        os.chdir(project_dir)
        comp = ps.ast.Compilation()
        texts: Dict[str, str] = {}
        abs_to_rel: Dict[str, str] = {}
        sm = ps.SourceManager()
        buffers = []
        for rel in source_files:
            rel_norm = rel.replace("\\", "/")
            absf = rel_norm if (os.path.isabs(rel_norm) or re.match(r"^[A-Za-z]:/", rel_norm)) \
                else os.path.join(project_dir, rel_norm)
            absf = os.path.abspath(absf)
            try:
                with open(absf, "r", encoding="utf-8", errors="replace") as fh:
                    texts[rel_norm] = fh.read()
            except OSError:
                texts[rel_norm] = ""
            abs_to_rel[os.path.normcase(absf)] = rel_norm
            # Always use the text we just read: pyslang caches source text /
            # line maps per path, so rebuilds after an edit (v0.7 source
            # editing) must not read a stale file.
            try:
                buffers.append(sm.assignText(absf.replace("\\", "/"), texts[rel_norm]))
            except Exception:
                try:
                    buffers.append(sm.assignText(rel_norm, texts[rel_norm]))
                except Exception:
                    return None

        # one preprocessing unit with the compile context
        po = ps.parsing.PreprocessorOptions()
        inc_abs: List[str] = []
        for d in (incdirs or []):
            if not isinstance(d, str) or not d.strip():
                continue
            dd = d.strip()
            if not (os.path.isabs(dd) or re.match(r"^[A-Za-z]:[\\/]", dd)):
                dd = os.path.join(project_dir, dd)
            dd = os.path.abspath(dd)
            if os.path.isdir(dd) and dd not in inc_abs:
                inc_abs.append(dd)
        try:
            po.additionalIncludePaths = inc_abs
        except Exception:
            pass
        try:
            po.predefines = _normalize_slang_defines(defines)
        except Exception:
            pass
        try:
            st = ps.syntax.SyntaxTree.fromBuffers(buffers, sm, ps.Bag([po]))
            if st is None:
                return None
            comp.addSyntaxTree(st)
        except Exception:
            return None

        root = comp.getRoot()
        if root is None:
            return None
        sm = comp.sourceManager

        def to_rel(fn: str) -> str:
            f = (fn or "").replace("\\", "/")
            try:
                key = os.path.normcase(os.path.abspath(f))
                if key in abs_to_rel:
                    return abs_to_rel[key]
            except Exception:
                pass
            if len(f) >= 2 and f[1] == ":":
                try:
                    f = os.path.relpath(f, project_dir).replace("\\", "/")
                except ValueError:
                    pass
            if f.startswith("./"):
                f = f[2:]
            return f

        def loc_of(sym, name: str, text: str) -> Optional[Tuple[str, int, int]]:
            try:
                loc = sym.location
                if loc is None or loc == ps.SourceLocation.NoLocation:
                    return None
                f = to_rel(sm.getFileName(loc))
                if f not in texts:
                    # match by basename
                    base = f.split("/")[-1]
                    for k in texts:
                        if k.split("/")[-1] == base:
                            f = k
                            break
                    else:
                        return None
                line1 = sm.getLineNumber(loc)
                col1 = sm.getColumnNumber(loc)
                lines = texts[f].splitlines()
                if line1 < 1 or line1 > len(lines):
                    return None
                line = lines[line1 - 1]
                # pyslang reports 1-based *byte* columns.  Convert to character
                # offsets so tokens/columns line up when a line contains
                # non-ASCII text (comments, strings, CJK identifiers).
                byte_col = max(0, col1 - 1)
                if byte_col and not line.isascii():
                    try:
                        raw = line.encode("utf-8")
                        col0 = len(raw[:byte_col].decode("utf-8", errors="replace"))
                    except Exception:
                        col0 = byte_col
                else:
                    col0 = byte_col
                if line[col0:col0 + len(name)] != name:
                    # Fall back to the first whole-word occurrence at/after the
                    # reported column; never jump backwards into a comment.
                    m = re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", line[col0:])
                    if not m:
                        return None
                    col0 = col0 + m.start()
                return f, line1, col0
            except Exception:
                return None

        instances: List[dict] = []
        seen_paths = set()
        counter = {"n": 0}

        def collect_child_instances(members, depth: int = 0) -> List[object]:
            """Instance symbols directly in `members`, descending into generate
            blocks (`if (ENABLE_MUL) begin : gen ... pcpi_mul u(...) ... end`).
            pyslang yields the instances inside a GenerateBlockSymbol, whose
            hierarchicalPath already includes the genblk segment."""
            out = []
            if depth > 8:
                return out
            for m in members:
                try:
                    k = m.kind
                    if k == ps.ast.SymbolKind.Instance:
                        out.append(m)
                    elif k == ps.ast.SymbolKind.GenerateBlock:
                        try:
                            out.extend(collect_child_instances(list(m), depth + 1))
                        except Exception:
                            pass
                except Exception:
                    continue
            return out

        def walk(inst, depth: int = 0) -> None:
            if depth > 40:
                return
            counter["n"] += 1
            if counter["n"] > 5000:
                return
            try:
                body = inst.body
                module = body.definition.name if body.definition else (inst.name or "?")
                path = str(inst.hierarchicalPath or inst.name or "")
            except Exception:
                return
            if not path or path in seen_paths:
                return
            seen_paths.add(path)
            decls: List[dict] = []
            decl_seen: Dict[Tuple[str, int, int], dict] = {}
            child_insts = []
            try:
                members = list(body)
            except Exception:
                members = []
            for m in members:
                try:
                    kind = m.kind
                    if kind == ps.ast.SymbolKind.Port:
                        nm = str(m.name)
                        if nm in ("", "0", "1"):
                            continue
                        loc = loc_of(m, nm, texts.get("", ""))
                        if loc:
                            key = (loc[0], loc[1], loc[2])
                            d = {"name": nm, "kind": "port", "file": loc[0], "line": loc[1], "col": loc[2]}
                            if key in decl_seen:
                                decl_seen[key]["kind"] = "port"
                            else:
                                decl_seen[key] = d
                                decls.append(d)
                    elif kind in (ps.ast.SymbolKind.Net, ps.ast.SymbolKind.Variable):
                        nm = str(m.name)
                        if nm in ("", "0", "1"):
                            continue
                        loc = loc_of(m, nm, texts.get("", ""))
                        if loc:
                            key = (loc[0], loc[1], loc[2])
                            if key not in decl_seen:
                                d = {"name": nm, "kind": "signal", "file": loc[0], "line": loc[1], "col": loc[2]}
                                decl_seen[key] = d
                                decls.append(d)
                    elif kind == ps.ast.SymbolKind.Instance:
                        child_insts.append(m)
                    elif kind == ps.ast.SymbolKind.GenerateBlock:
                        # instances declared inside generate blocks
                        try:
                            child_insts.extend(collect_child_instances(list(m)))
                        except Exception:
                            pass
                except Exception:
                    continue
            # de-duplicate same name (keep the first port declaration)
            uniq: Dict[str, dict] = {}
            for d in decls:
                if d["name"] not in uniq:
                    uniq[d["name"]] = d
            # Module *definition* location (where `module <name>` is declared)
            # so the hierarchy tree can open the right source file.
            def_loc = None
            try:
                defn = body.definition
                if defn is not None:
                    dl = loc_of(defn, module, texts.get("", ""))
                    if dl:
                        def_loc = {"file": dl[0], "line": dl[1], "col": dl[2]}
            except Exception:
                def_loc = None
            instances.append({"path": path, "module": module, "decls": list(uniq.values()), "def": def_loc})
            for ch in child_insts:
                try:
                    walk(ch, depth + 1)
                except Exception:
                    continue

        tops = list(root.topInstances)
        if not tops:
            return None
        for t in tops:
            try:
                walk(t)
            except Exception:
                continue
        if not instances:
            return None

        modules: Dict[str, List[dict]] = {}
        for f, text in texts.items():
            mods = _find_modules(text)
            if mods:
                modules[f] = mods

        # ---- v0.25.0: diagnostics summary + user-facing notes ---------------
        diag: Dict[str, object] = {"total": 0, "errors": 0, "warnings": 0,
                                   "include_missing": 0, "include_missing_files": [],
                                   "codes": []}
        notes: List[str] = []
        try:
            all_diags = list(comp.getAllDiagnostics())
        except Exception:
            all_diags = []
        if all_diags:
            by_code: Dict[str, int] = {}
            err_by_code: Dict[str, int] = {}
            errs = 0
            missing_incs: List[str] = []
            for d in all_diags:
                try:
                    nm = _diag_name(d.code)
                    by_code[nm] = by_code.get(nm, 0) + 1
                    is_err = bool(d.isError())
                    if is_err:
                        errs += 1
                        err_by_code[nm] = err_by_code.get(nm, 0) + 1
                    if nm == "CouldNotOpenIncludeFile":
                        try:
                            a = list(d.args)
                            if a and str(a[0]) not in missing_incs:
                                missing_incs.append(str(a[0]))
                        except Exception:
                            pass
                except Exception:
                    continue
            diag = {
                "total": len(all_diags), "errors": errs,
                "warnings": max(0, len(all_diags) - errs),
                "include_missing": len(missing_incs),
                "include_missing_files": missing_incs[:8],
                "codes": sorted(by_code.items(), key=lambda kv: -kv[1])[:10],
                "error_codes": sorted(err_by_code.items(), key=lambda kv: -kv[1])[:8],
            }
            if errs:
                top = "、".join("%s×%d" % (k, v) for k, v in sorted(err_by_code.items(), key=lambda kv: -kv[1])[:3])
                notes.append("pyslang 解析错误 %d 条（%s）" % (errs, top))
            if missing_incs:
                shown = "、".join(missing_incs[:4]) + (" 等" if len(missing_incs) > 4 else "")
                notes.append("有 %d 个 `include 文件未找到：%s —— 请在 项目设置 → 编译上下文 添加 include 目录"
                             % (len(missing_incs), shown))

        # v0.34.0: the ACTUAL include files pyslang read (buffer kind IncludeFile,
        # excluding Macro buffers / the source files) → stored as cache deps so a
        # changed `include invalidates the persisted index without hashing whole
        # include directories.
        include_files: List[str] = []
        try:
            src_norm = {os.path.normcase(os.path.abspath(f)) for f in
                        [(r if (os.path.isabs(r) or re.match(r"^[A-Za-z]:/", r)) else os.path.join(project_dir, r)) for r in source_files]}
            for bi in sm.getAllBuffers():
                try:
                    kind = sm.getBufferKind(bi)
                    if not str(kind).endswith("IncludeFile"):
                        continue
                    fp = str(sm.getFullPath(bi))
                    if not fp or fp == ".":
                        continue
                    afp = os.path.abspath(fp)
                    if os.path.normcase(afp) in src_norm:
                        continue
                    if afp not in include_files:
                        include_files.append(afp)
                except Exception:
                    continue
        except Exception:
            include_files = []
        return {"files": texts, "instances": instances, "modules": modules,
                "diag": diag, "notes": notes, "include_files": include_files}
    except Exception:
        return None
    finally:
        try:
            os.chdir(old_cwd)
        except Exception:
            pass
