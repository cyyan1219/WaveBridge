"""v0.14 manual projects: pick RTL files + top + waveform (and/or a filelist)
without running a simulator first.

A *manual project* is a small JSON record stored under
``~/.wavebridge/projects/<id>/project.json``.  Every time it changes we
regenerate ``run.json`` next to it (same shape as a simulator run, with
``via="manual-project"``), so the whole viewer (RunSession, source indexer,
waveform loader, search, drag, terminal, CLI ``view``) works unchanged.

Layout of a manual project::

    ~/.wavebridge/projects/<slug>-<hash>/
        project.json   # the user-editable model (rtl / filelist / top / wave)
        run.json       # generated: sources + top + wave_file + incdirs
        sim.log        # small placeholder log (kept so /api/log never 404s)

Paths inside ``project.json`` are absolute; ``project_dir`` is the folder the
user picked (used to resolve relative entries in filelists and to display
short paths).  Nothing is copied: RTL files are referenced in place, so edits
in the viewer go to the real files (same as runs).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional

from . import __version__
from .adapters import WAVE_EXTENSIONS as _WAVE_EXTENSIONS, is_wave_path, wave_format

STATE_DIR = os.path.join(os.path.expanduser("~"), ".wavebridge")
PROJECTS_DIR = os.path.join(STATE_DIR, "projects")

# v0.26.0: VPD / WLF / SHM / VWDB + compressed VCD (.vcd.gz/.bz2/.xz)
WAVE_EXTS = tuple(_WAVE_EXTENSIONS)
SRC_EXTS = (".v", ".sv", ".vh", ".svh", ".vams")
FILELIST_EXTS = (".f", ".fl", ".f_list", ".files")

_UNSET = object()


# --------------------------------------------------------------------------
# small path helpers
# --------------------------------------------------------------------------

def _norm(p: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser((p or "").strip().strip('"'))))


def _is_under(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        if p == r:
            return True
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False


def _stored(path: str, project_dir: Optional[str]) -> str:
    """Store a path relative to project_dir when inside it, else absolute."""
    p = _norm(path)
    if project_dir and _is_under(p, project_dir):
        rel = os.path.relpath(p, project_dir).replace("\\", "/")
        if rel != ".":
            return rel
    return p


def _absolute(stored: str, project_dir: Optional[str]) -> str:
    s = (stored or "").strip()
    if not s:
        return ""
    s = s.replace("\\", "/")
    if os.path.isabs(s) or re.match(r"^[A-Za-z]:/", s) or s.startswith("//"):
        return _norm(s)
    return _norm(os.path.join(project_dir or os.getcwd(), s))


def _parse_list(value: Any) -> List[str]:
    """Accepts a list (UI/API sends a list) or a newline / ; separated string."""
    if value is None:
        return []
    if isinstance(value, str):
        items: List[Any] = [value]
    else:
        try:
            items = list(value)
        except Exception:
            return []
    out: List[str] = []
    for it in items:
        if not isinstance(it, str):
            continue
        for part in it.replace("\r", "\n").replace(";", "\n").split("\n"):
            s = part.strip()
            if s and s not in out:
                out.append(s)
    return out


def _clean_incdirs(value: Any, project_dir: Optional[str]) -> List[str]:
    """Normalize include directories (stored relative to project_dir when inside)."""
    out: List[str] = []
    for s in _parse_list(value):
        p = _norm(s) if os.path.isabs(s) else _norm(os.path.join(project_dir or os.getcwd(), s))
        st = _stored(p, project_dir)
        if st not in out:
            out.append(st)
    return out


def _clean_defines(value: Any) -> List[str]:
    """Normalize macro definitions: 'NAME', 'NAME=VALUE', '-DNAME' → 'NAME[=VALUE]'."""
    out: List[str] = []
    for s in _parse_list(value):
        t = s
        for pre in ("-D", "+define+"):
            if t.startswith(pre):
                t = t[len(pre):]
        t = t.strip()
        if t and t not in out:
            out.append(t)
    return out


def _lang(path: str) -> str:
    low = path.lower()
    if low.endswith((".sv", ".svh")):
        return "systemverilog"
    if low.endswith(".vams"):
        return "veriloga"
    return "verilog"


def _json_load(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _json_dump(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-._")
    return s[:48] or "project"


def _stable_id(name: str, seed: str) -> str:
    h = hashlib.sha1(os.path.normcase(os.path.abspath(seed)).encode("utf-8", "replace")).hexdigest()[:6]
    return f"{_slug(name)}-{h}"


# --------------------------------------------------------------------------
# lookup
# --------------------------------------------------------------------------

def is_manual_run(run_dir: str) -> bool:
    """True when ``run_dir`` is a session directory generated by this module."""
    pj = os.path.join(run_dir or "", "project.json")
    rj = os.path.join(run_dir or "", "run.json")
    if not (os.path.isfile(pj) and os.path.isfile(rj)):
        return False
    try:
        pjn = _norm(os.path.dirname(os.path.abspath(pj)))
        return _is_under(pjn, PROJECTS_DIR)
    except Exception:
        return False


def project_dir_for_id(pid: str) -> str:
    return os.path.join(PROJECTS_DIR, pid)


def load_project(pid_or_dir: str) -> Optional[dict]:
    """Load a project.json by id or by directory path."""
    if not pid_or_dir:
        return None
    cand = pid_or_dir
    if not os.path.isdir(cand):
        cand = project_dir_for_id(pid_or_dir)
    pj = os.path.join(cand, "project.json")
    data = _json_load(pj)
    if data is None:
        return None
    data.setdefault("id", os.path.basename(cand))
    data["_dir"] = os.path.abspath(cand)
    data["_path"] = os.path.abspath(pj)
    return data


def list_projects(limit: int = 30) -> List[dict]:
    """Newest-updated first.  Each entry: id/name/project_dir/top/rtl_count/wave/updated."""
    out: List[dict] = []
    if not os.path.isdir(PROJECTS_DIR):
        return out
    for name in os.listdir(PROJECTS_DIR):
        pj = load_project(os.path.join(PROJECTS_DIR, name))
        if not pj:
            continue
        out.append(project_summary(pj))
    out.sort(key=lambda r: r.get("updated_ts") or 0, reverse=True)
    return out[:limit]


def project_summary(pj: dict) -> dict:
    return {
        "id": pj.get("id") or os.path.basename(pj.get("_dir", "")),
        "name": pj.get("name") or pj.get("id") or "project",
        "project_dir": pj.get("project_dir") or "",
        "top": pj.get("top") or None,
        "rtl": list(pj.get("rtl") or []),
        "rtl_count": len(pj.get("rtl") or []) or int(pj.get("source_count") or 0),
        "filelist": pj.get("filelist") or None,
        "wave": pj.get("wave") or None,
        "incdirs": list(pj.get("incdirs") or []),
        "defines": list(pj.get("defines") or []),
        "run_dir": pj.get("_dir") or "",
        "updated": pj.get("updated") or "",
        "updated_ts": _ts(pj.get("updated")),
    }


def _ts(s: Any) -> float:
    try:
        return time.mktime(time.strptime(str(s), "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


# --------------------------------------------------------------------------
# creation / update
# --------------------------------------------------------------------------

def new_project(name: Optional[str] = None, project_dir: Optional[str] = None) -> dict:
    """Create (or reuse) an empty manual project record and its run.json."""
    pd = _norm(project_dir) if project_dir else ""
    nm = (name or (os.path.basename(pd.rstrip("\\/")) if pd else "") or "project").strip()
    pid = _stable_id(nm, pd or nm)
    d = project_dir_for_id(pid)
    os.makedirs(d, exist_ok=True)
    existing = _json_load(os.path.join(d, "project.json"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    pj = existing or {
        "id": pid, "name": nm, "project_dir": pd, "rtl": [], "filelist": None,
        "top": None, "wave": None, "created": now, "updated": now,
    }
    pj["_dir"] = d
    _json_dump(os.path.join(d, "project.json"), {k: v for k, v in pj.items() if not k.startswith("_")})
    sync_run_json(pj)
    return pj


def update_project(
    project: dict,
    *,
    add_rtl: Optional[Iterable[str]] = None,
    remove_rtl: Optional[Iterable[str]] = None,
    set_rtl: Optional[Iterable[str]] = None,
    top: Any = _UNSET,
    wave_file: Any = _UNSET,
    filelist: Any = _UNSET,
    name: Any = _UNSET,
    project_dir: Any = _UNSET,
    incdirs: Any = _UNSET,
    defines: Any = _UNSET,
) -> dict:
    """Apply changes to a project record, persist project.json + run.json."""
    pj = dict(project)
    pd = _norm(pj.get("project_dir") or "") if pj.get("project_dir") else ""
    rtl: List[str] = [r for r in (pj.get("rtl") or []) if isinstance(r, str) and r.strip()]

    def add_one(entry: str) -> None:
        nonlocal pd
        p = _norm(entry) if os.path.isabs(entry) else _norm(os.path.join(pd or os.getcwd(), entry))
        if not os.path.isfile(p):
            raise ValueError(f"RTL 文件不存在: {entry}")
        if os.path.splitext(p)[1].lower() not in SRC_EXTS + (".f", ".fl", ".txt"):
            raise ValueError(f"不是 HDL 源文件: {entry}（支持 .v/.sv/.vh/.svh）")
        st = _stored(p, pd)
        if st not in rtl:
            rtl.append(st)

    if project_dir is not _UNSET and project_dir:
        pd = _norm(str(project_dir))
        pj["project_dir"] = pd
    if set_rtl is not None:
        rtl = []
        for e in set_rtl:
            if e:
                add_one(str(e))
    if add_rtl:
        for e in add_rtl:
            if e:
                add_one(str(e))
    if remove_rtl:
        remove_set = {str(x) for x in remove_rtl}
        remove_abs = {_norm(x) if os.path.isabs(x) else _norm(os.path.join(pd or os.getcwd(), x)) for x in remove_set}
        rtl = [r for r in rtl if r not in remove_set and _absolute(r, pd) not in remove_abs]
    if top is not _UNSET:
        t = "" if top is None else str(top).strip()
        pj["top"] = t or None
    if wave_file is not _UNSET:
        w = "" if wave_file is None else str(wave_file).strip()
        if w:
            p = _norm(w) if os.path.isabs(w) else _norm(os.path.join(pd or os.getcwd(), w))
            if not os.path.exists(p):
                raise ValueError(f"波形文件不存在: {w}")
            fmt = wave_format(p)
            if fmt is None or not is_wave_path(p):
                raise ValueError(
                    f"不支持的波形文件类型: {os.path.splitext(p)[1] or '(无扩展名)'}"
                    "（支持 VCD / FST / GHW / FSDB / VPD / WLF / SHM / VWDB；VCD 可为 .vcd.gz/.bz2/.xz）"
                )
            if os.path.isdir(p) and fmt not in ("shm", "vwdb"):
                raise ValueError(f"波形路径是一个目录，但不是 SHM/VWDB 数据库: {w}")
            if (not os.path.isdir(p)) and fmt in ("shm", "vwdb"):
                raise ValueError(f"{fmt.upper()} 波形应当是一个目录（.{fmt}）: {w}")
            pj["wave"] = p
        else:
            pj["wave"] = None
    if filelist is not _UNSET:
        fl = "" if filelist is None else str(filelist).strip()
        if fl:
            p = _norm(fl) if os.path.isabs(fl) else _norm(os.path.join(pd or os.getcwd(), fl))
            if not os.path.isfile(p):
                raise ValueError(f"filelist 不存在: {fl}")
            pj["filelist"] = p
        else:
            pj["filelist"] = None
    if name is not _UNSET and name is not None and str(name).strip():
        pj["name"] = str(name).strip()
    # v0.25.0: manual compile context (include dirs + macros) — used by the
    # pyslang indexer and merged with the filelist-derived ones in run.json.
    if incdirs is not _UNSET:
        pj["incdirs"] = _clean_incdirs(incdirs, pd)
    if defines is not _UNSET:
        pj["defines"] = _clean_defines(defines)
    pj["rtl"] = rtl
    pj["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    d = pj.get("_dir") or project_dir_for_id(pj.get("id") or _stable_id(pj.get("name") or "project", pd or "x"))
    os.makedirs(d, exist_ok=True)
    pj["_dir"] = d
    _json_dump(os.path.join(d, "project.json"), {k: v for k, v in pj.items() if not k.startswith("_")})
    sync_run_json(pj)
    return pj


def sync_run_json(pj: dict) -> dict:
    """Regenerate run.json from the project model (sources/top/wave/filelist)."""
    pd = pj.get("project_dir") or ""
    d = pj.get("_dir") or project_dir_for_id(pj.get("id") or "project")
    os.makedirs(d, exist_ok=True)
    sources: List[dict] = []
    seen = set()

    def add_src(abs_path: str) -> None:
        p = _norm(abs_path)
        if not os.path.isfile(p):
            return
        st = _stored(p, pd)
        if st in seen:
            return
        seen.add(st)
        sources.append({"path": st, "language": _lang(p), "abs": p})

    errors: List[str] = []
    # v0.25.0: manual incdirs/defines come first; filelist-derived entries are
    # appended (deduped, order preserved).
    incdirs: List[str] = list(_clean_incdirs(pj.get("incdirs") or [], pd))
    defines: List[str] = list(_clean_defines(pj.get("defines") or []))
    fl_info = None
    for r in pj.get("rtl") or []:
        add_src(_absolute(r, pd))
    if pj.get("filelist"):
        try:
            from .filelist import parse_filelist

            fl = parse_filelist(pj["filelist"], project_dir=pd or None)
            for f in fl.files:
                # headers included in the list are not compile units but may still be
                # useful in the source panel; keep everything the list names
                add_src(f)
            for inc in fl.incdirs:
                st = _stored(inc, pd)
                if st not in incdirs:
                    incdirs.append(st)
            for df in (fl.defines or []):
                if df not in defines:
                    defines.append(df)
            errors = list(fl.errors or [])
            fl_info = {"path": pj["filelist"], "files": len(fl.files), "errors": errors}
        except Exception as exc:  # noqa: BLE001 — a bad filelist must not break opening
            errors = [f"filelist 解析失败: {exc}"]
            fl_info = {"path": pj["filelist"], "files": 0, "errors": errors}

    wave = pj.get("wave") or None
    wave_ext = os.path.splitext(wave)[1].lower().lstrip(".") if wave else None
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    run = {
        "schema": 1,
        "run_id": pj.get("id") or "manual",
        "project": pj.get("name") or "project",
        "project_dir": pd or d,
        "run_dir": d,
        "top": pj.get("top") or None,
        "backend": "manual",
        "via": "manual-project",
        "waveform": wave_ext,
        "wave_file": wave,
        "wave_error": None,
        "log_file": "sim.log",
        "sources": [{"path": s["path"], "language": s["language"]} for s in sources],
        "incdirs": incdirs,
        "defines": defines,
        "filelist": pj.get("filelist") or None,
        "filelist_errors": errors,
        "uvm": {"is_uvm": False, "tests": [], "errors": 0, "fatals": 0, "warnings": 0, "infos": 0},
        "exit_code": 0,
        "status": "manual",
        "summary": f"手动项目 · {len(sources)} 个 RTL 文件 · top {pj.get('top') or '未设置'}",
        "error": None,
        "started_at": None,
        "finished_at": None,
        "duration_s": None,
        "wavebridge_version": __version__,
        "manual_project": pj.get("id"),
    }
    _json_dump(os.path.join(d, "run.json"), run)
    # remember the effective source count (filelists provide sources without rtl[])
    try:
        if pj.get("source_count") != len(sources):
            pj["source_count"] = len(sources)
            _json_dump(os.path.join(d, "project.json"), {k: v for k, v in pj.items() if not k.startswith("_")})
    except Exception:
        pass
    log = os.path.join(d, "sim.log")
    if not os.path.exists(log):
        try:
            with open(log, "w", encoding="utf-8") as fh:
                fh.write("==== WaveBridge 手动项目 ====\n")
                fh.write(f"项目: {run['project']}  ({d})\n")
                fh.write("此文件由手动项目会话生成（无仿真日志）。\n")
        except OSError:
            pass
    return run


# --------------------------------------------------------------------------
# discovery helpers (create a project from an existing folder / run)
# --------------------------------------------------------------------------

def _find_waves(project_dir: str, max_depth: int = 4) -> List[str]:
    """Find waveform files under project_dir, newest first."""
    found: List[str] = []
    base = _norm(project_dir)
    if not os.path.isdir(base):
        return found
    base_depth = base.rstrip("\\/").count(os.sep)
    skip = {".git", "node_modules", "__pycache__", "obj_dir", ".tmp", "build", "dist"}
    for root, dirs, files in os.walk(base):
        if root.count(os.sep) - base_depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        # v0.26.0: SHM / VWDB are directories that ARE waveforms — record them
        # and do not descend into the database.
        for d in list(dirs):
            if wave_format(d) in ("shm", "vwdb"):
                p = os.path.join(root, d)
                try:
                    found.append((os.path.getmtime(p), p))
                except OSError:
                    pass
                dirs.remove(d)
        for f in files:
            if is_wave_path(f):
                p = os.path.join(root, f)
                try:
                    found.append((os.path.getmtime(p), p))
                except OSError:
                    pass
    found.sort(reverse=True)
    return [p for _, p in found]


def _find_filelists(project_dir: str) -> List[str]:
    out: List[str] = []
    try:
        for f in sorted(os.listdir(project_dir)):
            p = os.path.join(project_dir, f)
            if os.path.isfile(p) and os.path.splitext(f)[1].lower() in FILELIST_EXTS:
                out.append(p)
    except OSError:
        pass
    return out


def _load_config_quiet(project_dir: str):
    try:
        from .config import load_project

        return load_project(project_dir)
    except Exception:
        return None


def _project_from_dir(project_dir: str, *, name: Optional[str] = None, top: Any = _UNSET,
                      wave: Any = _UNSET, filelist: Any = _UNSET, rtl: Optional[Iterable[str]] = None,
                      reuse: bool = True) -> dict:
    """Create or refresh a manual project from a project folder."""
    pd = _norm(project_dir)
    nm = (name or os.path.basename(pd.rstrip("\\/")) or "project").strip()
    pid = _stable_id(nm, pd)
    d = project_dir_for_id(pid)
    existing = _json_load(os.path.join(d, "project.json")) if reuse else None

    cfg = _load_config_quiet(pd)
    fl_candidates = _find_filelists(pd)
    if filelist is _UNSET:
        filelist = None
    fl_list = list(filelist) if isinstance(filelist, (list, tuple)) else ([filelist] if filelist else [])

    if fl_list:
        # an explicit filelist is the source of truth for the RTL list
        srcs = [str(x) for x in rtl if x] if rtl is not None else []
    elif rtl is not None:
        srcs = [str(x) for x in rtl if x]
    elif cfg is not None and getattr(cfg, "sources", None):
        srcs = list(cfg.sources)
    else:
        srcs = []
    use_fl = None
    if fl_list:
        use_fl = _norm(fl_list[0]) if os.path.isabs(fl_list[0]) else _norm(os.path.join(pd, fl_list[0]))
    elif cfg is not None and getattr(cfg, "filelist", None):
        use_fl = cfg.filelist
    elif existing and existing.get("filelist"):
        use_fl = existing.get("filelist")
    elif not srcs and len(fl_candidates) == 1:
        use_fl = fl_candidates[0]

    eff_top: Any
    if top is not _UNSET:
        eff_top = top
    elif existing and existing.get("top"):
        eff_top = existing["top"]
    elif cfg is not None and getattr(cfg, "top", None):
        eff_top = cfg.top
    else:
        eff_top = _UNSET  # let update_project keep None
        # leave unset -> falls back to heuristic below
    if eff_top is _UNSET:
        if use_fl:
            # guess from the RTL files the filelist resolves to
            try:
                from .filelist import parse_filelist as _parse_fl

                _flr = _parse_fl(use_fl, project_dir=pd or None)
                eff_top = _guess_top(pd, list(_flr.files))
            except Exception:
                eff_top = None
        else:
            eff_top = _guess_top(pd, srcs)

    eff_wave: Any
    if wave is not _UNSET:
        eff_wave = wave
    elif existing and existing.get("wave"):
        eff_wave = existing["wave"]
    elif cfg is not None and getattr(cfg, "raw", {}).get("wave_file"):
        eff_wave = cfg.raw.get("wave_file")
    else:
        # prefer the waveform of the newest run under <project>/runs/*/run.json
        ws = []
        runs_dir = os.path.join(pd, "runs")
        try:
            cands = []
            for name in os.listdir(runs_dir) if os.path.isdir(runs_dir) else []:
                rj = os.path.join(runs_dir, name, "run.json")
                if os.path.isfile(rj):
                    cands.append((os.path.getmtime(rj), rj))
            cands.sort(reverse=True)
            for _, rj in cands:
                rj_d = _json_load(rj) or {}
                wf = rj_d.get("wave_file")
                if wf:
                    wp = wf if os.path.isabs(wf) else os.path.join(os.path.dirname(rj), wf)
                    if os.path.exists(wp):
                        ws.append(wp)
                        break
        except OSError:
            pass
        if not ws:
            ws = _find_waves(pd)
        eff_wave = ws[0] if ws else None

    pj = existing or {"id": pid, "name": nm, "project_dir": pd, "rtl": [], "filelist": None,
                      "top": None, "wave": None,
                      "created": time.strftime("%Y-%m-%d %H:%M:%S"), "updated": ""}
    pj["id"] = pid
    pj["_dir"] = d
    pj["name"] = nm
    pj["project_dir"] = pd
    if fl_list:
        rtl_updates = {"set_rtl": srcs} if srcs else {"set_rtl": []}
    elif srcs:
        rtl_updates = {"set_rtl": srcs}
    else:
        rtl_updates = {}
    pj = update_project(
        pj,
        top=eff_top if eff_top not in (None, _UNSET) else None,
        wave_file=eff_wave if eff_wave not in (None, _UNSET) else None,
        filelist=use_fl,
        **rtl_updates,
    )
    return pj


def _guess_top(project_dir: str, sources: List[str]) -> Optional[str]:
    """Best-effort top: a module that is defined but never instantiated."""
    try:
        from . import modcheck

        files = {}
        for s in sources:
            p = s if os.path.isabs(s) else os.path.join(project_dir, s)
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    files[s] = fh.read()
            except OSError:
                pass
        if not files:
            return None
        # prefer conventional testbench names first
        defs = []
        for name in files:
            text = files[name]
            for m in re.finditer(r"(?m)^\s*(?:module|macromodule)\s+(?:automatic\s+|static\s+)?([A-Za-z_][\w$]*)", text):
                if m.group(1) not in defs:
                    defs.append(m.group(1))
        for d in defs:
            low = d.lower()
            if low in ("tb", "testbench", "test", "top", "sim_top") or low.endswith("_tb"):
                return d
        info = modcheck.analyze_sources(files)
        inst = set()
        for it in info.get("instances", []):
            inst.add(it.get("module"))
        roots = [d for d in defs if d not in inst]
        return roots[0] if roots else (defs[0] if defs else None)
    except Exception:
        return None


def _project_from_run(run_dir: str, **kw) -> dict:
    """Seed a manual project from an existing run.json (its sources/top/wave)."""
    rd = _norm(run_dir)
    run = _json_load(os.path.join(rd, "run.json")) or {}
    pd = run.get("project_dir") or rd
    if not os.path.isdir(pd):
        pd = rd
    rtl = []
    for s in run.get("sources") or []:
        p = s.get("path") if isinstance(s, dict) else str(s)
        if p:
            rtl.append(p if os.path.isabs(p) else os.path.join(pd, p.replace("/", os.sep)))
    wf = run.get("wave_file")
    wave = None
    if wf:
        wave = wf if os.path.isabs(wf) else os.path.join(rd, wf)
    name = kw.pop("name", None) or run.get("project") or os.path.basename(pd.rstrip("\\/"))
    eff_top = kw.pop("top", _UNSET)
    eff_wave = kw.pop("wave", _UNSET)
    eff_fl = kw.pop("filelist", _UNSET)
    eff_rtl = kw.pop("rtl", None)
    return _project_from_dir(pd, name=name, rtl=(eff_rtl if eff_rtl else rtl),
                             top=(eff_top if eff_top is not _UNSET else run.get("top")),
                             wave=(eff_wave if eff_wave is not _UNSET else wave),
                             filelist=(eff_fl if eff_fl is not _UNSET else (run.get("filelist") or None)), **kw)


def _project_from_wave(wave_path: str, **kw) -> dict:
    """Create a project around a standalone waveform file (RTL optional)."""
    w = _norm(wave_path)
    d = os.path.dirname(w)
    name = kw.pop("name", None) or os.path.splitext(os.path.basename(w))[0]
    # If this wave lives in a run dir, reuse that run's sources.
    rj = os.path.join(d, "run.json")
    if os.path.isfile(rj):
        run = _json_load(rj) or {}
        pd = run.get("project_dir") or d
        rtl = []
        for s in run.get("sources") or []:
            p = s.get("path") if isinstance(s, dict) else str(s)
            if p and os.path.isfile(p if os.path.isabs(p) else os.path.join(pd, p.replace("/", os.sep))):
                rtl.append(p if os.path.isabs(p) else os.path.join(pd, p.replace("/", os.sep)))
        eff_top = kw.pop("top", _UNSET)
        eff_fl = kw.pop("filelist", _UNSET)
        eff_rtl = kw.pop("rtl", None)
        return _project_from_dir(pd, name=kw.pop("name", None) or run.get("project") or name,
                                 rtl=eff_rtl if eff_rtl else rtl,
                                 top=(eff_top if eff_top is not _UNSET else run.get("top")),
                                 wave=w, filelist=(eff_fl if eff_fl is not _UNSET else (run.get("filelist") or None)),
                                 reuse=True, **kw)
    return _project_from_dir(d, name=name, wave=w, **kw)


def open_target(path: Optional[str] = None, *, name: Optional[str] = None, top: Any = _UNSET,
                wave: Any = _UNSET, filelist: Any = _UNSET, rtl: Optional[Iterable[str]] = None,
                force_project: bool = False) -> dict:
    """Resolve a CLI/desktop "open" argument into a run directory.

    Returns ``{"ok": True, "run_dir": <dir with run.json>, "project": bool, "run": {...}}``
    or ``{"ok": False, "error": "..."}``.  ``run_dir`` is what ``wavebridge view`` /
    ``WaveBridge.exe`` / ``RunSession`` expect.

    * ``path=None`` (no overrides) → ``{"ok": True, "run_dir": None}`` = welcome page.
    * a run directory (run.json) with no overrides → that run, unchanged.
    * a project directory → manual project (filelist / sources / top / wave auto-detected).
    * a ``.f`` filelist → manual project rooted at its folder.
    * a waveform file → manual project with that wave (RTL auto-detected nearby).
    * explicit --top/--wave/--filelist/--rtl force a manual project.
    """
    overrides = (top is not _UNSET) or (wave is not _UNSET) or (filelist is not _UNSET) or bool(rtl) or bool(name)

    if not path:
        if not overrides:
            return {"ok": True, "run_dir": None, "project": False}
        pd = os.getcwd()
        pj = _project_from_dir(pd, name=name, top=top, wave=wave, filelist=filelist, rtl=rtl, reuse=bool(name is None))
        return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}

    p = _norm(path)
    if not os.path.exists(p):
        # allow a project id under ~/.wavebridge/projects
        cand = project_dir_for_id(str(path))
        if os.path.isdir(cand):
            p = cand
        else:
            return {"ok": False, "error": f"路径不存在: {path}"}

    if os.path.isfile(p):
        ext = os.path.splitext(p)[1].lower()
        if ext == ".json" and os.path.basename(p) in ("run.json", "project.json"):
            p = os.path.dirname(p)
            os.path.isfile(p)
        elif ext in FILELIST_EXTS:
            pj = _project_from_dir(os.path.dirname(p), name=name, top=top, wave=wave,
                                   filelist=filelist if filelist is not _UNSET else p, rtl=rtl)
            return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}
        elif is_wave_path(p):
            base_dir = os.path.dirname(p)
            # look one level up for a project folder that owns this wave
            pj = _project_from_wave(p, name=name, top=top, filelist=filelist, rtl=rtl)
            return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}
        elif ext in SRC_EXTS:
            # v0.14.1: "add RTL files…" passes the first picked file as the
            # target (+ rtl=[all picked files]).  Build a manual project rooted
            # at the common folder, list every picked file as RTL.
            files = []
            for f in (rtl if rtl is not None else [p]):
                ff = _norm(f) if os.path.isabs(str(f)) else _norm(os.path.join(os.path.dirname(p), str(f)))
                if os.path.isfile(ff):
                    files.append(ff)
            if not files:
                files = [p]
            dirs = sorted({os.path.dirname(f) for f in files})
            try:
                base = os.path.commonpath(dirs) if len(dirs) > 1 else dirs[0]
            except ValueError:
                base = dirs[0]
            if not base or not os.path.isdir(base):
                base = os.path.dirname(files[0])
            nm = name or os.path.basename(base.rstrip("\\/")) or "project"
            pj = _project_from_dir(base, name=nm, rtl=files, top=top, wave=wave,
                                   filelist=filelist, reuse=True)
            return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}
        else:
            return {"ok": False, "error": f"无法识别的文件类型: {p}（支持 run 目录 / 项目目录 / .f / 波形文件 / .v·.sv 源码）"}

    # directory
    # v0.26.0: *.shm / *.vwdb directories are waveform databases, not project
    # folders — open them as the wave of a new manual project.
    if os.path.isdir(p) and wave_format(p) in ("shm", "vwdb") \
            and not os.path.isfile(os.path.join(p, "project.json")) \
            and not os.path.isfile(os.path.join(p, "run.json")):
        pj = _project_from_wave(p, name=name, top=top, filelist=filelist, rtl=rtl)
        return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}
    if os.path.isfile(os.path.join(p, "project.json")) and os.path.isfile(os.path.join(p, "run.json")) and _is_under(p, PROJECTS_DIR):
        return {"ok": True, "run_dir": p, "project": True, "run": _json_load(os.path.join(p, "run.json"))}
    is_run = os.path.isfile(os.path.join(p, "run.json"))
    if is_run and not overrides and not force_project:
        return {"ok": True, "run_dir": p, "project": False, "run": _json_load(os.path.join(p, "run.json"))}
    if is_run:
        pj = _project_from_run(p, name=name, top=top, wave=wave, filelist=filelist, rtl=rtl)
        return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}
    pj = _project_from_dir(p, name=name, top=top, wave=wave, filelist=filelist, rtl=rtl)
    return {"ok": True, "run_dir": pj["_dir"], "project": True, "run": _json_load(os.path.join(pj["_dir"], "run.json"))}


def ensure_project_for_run(run_dir: str) -> dict:
    """Return the manual project for a session; if session is a plain run, seed one."""
    pj = None
    if is_manual_run(run_dir):
        pj = load_project(run_dir)
    if pj is None:
        pj = _project_from_run(run_dir)
    return pj
