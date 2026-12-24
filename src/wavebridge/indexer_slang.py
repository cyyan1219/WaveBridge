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


def build_model(project_dir: str, source_files: List[str]) -> Optional[dict]:
    try:
        import pyslang as ps
    except Exception:
        return None

    old_cwd = os.getcwd()
    try:
        os.chdir(project_dir)
        comp = ps.ast.Compilation()
        texts: Dict[str, str] = {}
        trees = []
        for rel in source_files:
            rel_norm = rel.replace("\\", "/")
            try:
                with open(os.path.join(project_dir, rel_norm), "r", encoding="utf-8", errors="replace") as fh:
                    texts[rel_norm] = fh.read()
            except OSError:
                texts[rel_norm] = ""
            # Always parse from the text we just read: pyslang's fromFile()
            # caches source text / line maps per path inside the process, so
            # rebuilds after an edit (v0.7 source editing) would otherwise use
            # stale line numbers.  fromText also avoids the non-ASCII path
            # problem on Windows.
            try:
                st = ps.syntax.SyntaxTree.fromText(texts[rel_norm], rel_norm)
            except Exception:
                try:
                    st = ps.syntax.SyntaxTree.fromFile(rel_norm)
                except Exception:
                    return None
            if st is None:
                return None
            comp.addSyntaxTree(st)
            trees.append(st)

        root = comp.getRoot()
        if root is None:
            return None
        sm = comp.sourceManager

        def to_rel(fn: str) -> str:
            f = (fn or "").replace("\\", "/")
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
        return {"files": texts, "instances": instances, "modules": modules}
    except Exception:
        return None
    finally:
        try:
            os.chdir(old_cwd)
        except Exception:
            pass
