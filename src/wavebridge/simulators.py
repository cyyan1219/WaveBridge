# -*- coding: utf-8 -*-
"""v0.15.0: simulator (compiler) preference store + discovery.

A *simulator* is the tool WaveBridge shells out to for a run: open-source
(Icarus Verilog, Verilator) or vendor simulators (Vivado XSim, Cadence
irun/xrun, Synopsys VCS, ModelSim/Questa).

Settings live in ``~/.wavebridge/simulators.json``::

    {"selected": "iverilog" | "verilator" | "xsim" | "irun" | "vcs" | "modelsim" | "auto",
     "paths": {"xsim": "D:\\\\program\\\\vivado\\\\Vivado\\\\2024.2\\\\bin", ...},
     "args":  {"vcs": "-full64 ..."}}

``paths[id]`` may be the executable itself or an install root / bin dir.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import threading
from typing import Dict, List, Optional


STATE_DIR = os.path.join(os.path.expanduser("~"), ".wavebridge")
SETTINGS_FILE = os.path.join(STATE_DIR, "simulators.json")

# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

SIMULATORS: List[dict] = [
    {
        "id": "iverilog", "name": "Icarus Verilog", "vendor": "开源", "kind": "open",
        "desc": "轻量事件驱动 Verilog / SystemVerilog 仿真器；安装快、启动快，内置 vvp。",
        "hint": "iverilog.exe 所在目录（同一目录还需有 vvp.exe），或直接填 iverilog.exe 的完整路径。",
        "roles": [("iverilog", "iverilog"), ("vvp", "vvp")],
        "primary": "iverilog", "version_args": ["-V"],
    },
    {
        "id": "verilator", "name": "Verilator", "vendor": "开源", "kind": "open",
        "desc": "把 Verilog 编译成 C++ 的高速仿真器；支持 SystemVerilog 与 UVM。",
        "hint": "verilator 可执行文件或其所在目录（如 .../bin）。",
        "roles": [("verilator", "verilator")],
        "primary": "verilator", "version_args": ["--version"],
    },
    {
        "id": "xsim", "name": "Vivado XSim", "vendor": "AMD/Xilinx", "kind": "pro",
        "desc": "Vivado 自带仿真器：xvlog 编译 → xelab 展开 → xsim 运行；支持 SystemVerilog。",
        "hint": "Vivado 安装目录（如 D:\\program\\vivado\\Vivado\\2024.2）或其中的 bin 目录。",
        "roles": [("xvlog", "xvlog"), ("xelab", "xelab"), ("xsim", "xsim")],
        "primary": "xvlog", "version_args": ["--version"],
    },
    {
        "id": "irun", "name": "Cadence Incisive / Xcelium", "vendor": "Cadence", "kind": "pro",
        "desc": "Cadence irun / xrun 一站式仿真器（Xcelium 使用 xrun 命令）。",
        "hint": "irun / xrun 可执行文件，或其所在目录（通常 .../tools/bin）。",
        "roles": [("irun", "irun"), ("xrun", "xrun")],
        "primary": "irun", "optional_roles": ["xrun"], "version_args": ["-version"],
    },
    {
        "id": "vcs", "name": "Synopsys VCS", "vendor": "Synopsys", "kind": "pro",
        "desc": "Synopsys VCS：编译生成 simv 后运行；支持 SystemVerilog / UVM。",
        "hint": "vcs 可执行文件（vcs.exe / vcs.bat）或其所在目录（...\\bin）。",
        "roles": [("vcs", "vcs")],
        "primary": "vcs", "version_args": ["-ID"],
    },
    {
        "id": "modelsim", "name": "ModelSim / Questa", "vendor": "Siemens", "kind": "pro",
        "desc": "ModelSim / Questa：vlib → vlog → vsim -c 脚本批处理运行。",
        "hint": "vsim / vlog 可执行文件所在目录（如 .../win64 或 .../bin）。",
        "roles": [("vlib", "vlib"), ("vlog", "vlog"), ("vsim", "vsim")],
        "primary": "vsim", "version_args": ["-version"],
    },
]

BY_ID = {s["id"]: s for s in SIMULATORS}

_OPEN_IDS = ("iverilog", "verilator")
_PRO_IDS = ("xsim", "irun", "vcs", "modelsim")
IDS = tuple(s["id"] for s in SIMULATORS)


# ---------------------------------------------------------------------------
# settings store
# ---------------------------------------------------------------------------

_lock = threading.RLock()
_cache = {"mtime": None, "data": None}


def _defaults() -> dict:
    return {"selected": "auto", "paths": {}, "args": {}}


def settings_path() -> str:
    """Where the settings live (env override: WAVEBRIDGE_SIMULATORS_FILE, tests)."""
    return os.environ.get("WAVEBRIDGE_SIMULATORS_FILE") or SETTINGS_FILE


def _reset_cache() -> None:
    _cache["data"] = None
    _cache["mtime"] = None


def _clean_paths(d) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        if k in BY_ID and isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


def _clean_args(d) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        if k in BY_ID and isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


def load_settings(force: bool = False) -> dict:
    """Read ``simulators.json`` (or defaults); never raises."""
    with _lock:
        fp = settings_path()
        try:
            mt = os.path.getmtime(fp)
        except OSError:
            mt = None
        if not force and _cache["data"] is not None and _cache["mtime"] == mt and _cache.get("file") == fp:
            return dict(_cache["data"])
        data = _defaults()
        if mt is not None:
            try:
                with open(fp, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    sel = raw.get("selected")
                    if sel in IDS or sel == "auto":
                        data["selected"] = sel
                    data["paths"] = _clean_paths(raw.get("paths"))
                    data["args"] = _clean_args(raw.get("args"))
            except Exception:
                pass
        _cache["data"] = data
        _cache["mtime"] = mt
        _cache["file"] = fp
        return dict(data)


def save_settings(patch: Optional[dict] = None) -> dict:
    """Merge + persist a patch: {selected?, paths?: {id: str}, args?: {id: str}}."""
    with _lock:
        cur = load_settings(force=True)
        out = {"selected": cur["selected"], "paths": dict(cur["paths"]), "args": dict(cur["args"])}
        if isinstance(patch, dict):
            if "selected" in patch:
                sel = patch.get("selected")
                if sel in IDS or sel == "auto":
                    out["selected"] = sel
            if isinstance(patch.get("paths"), dict):
                for k, v in patch["paths"].items():
                    if k not in BY_ID:
                        continue
                    if isinstance(v, str) and v.strip():
                        out["paths"][k] = v.strip()
                    else:
                        out["paths"].pop(k, None)
            if isinstance(patch.get("args"), dict):
                for k, v in patch["args"].items():
                    if k not in BY_ID:
                        continue
                    if isinstance(v, str) and v.strip():
                        out["args"][k] = v.strip()
                    else:
                        out["args"].pop(k, None)
        fp = settings_path()
        try:
            os.makedirs(os.path.dirname(fp) or STATE_DIR, exist_ok=True)
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(out, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, fp)
        except Exception:
            pass
        _cache["data"] = out
        _cache["file"] = fp
        try:
            _cache["mtime"] = os.path.getmtime(fp)
        except OSError:
            _cache["mtime"] = None
        return dict(out)


def selected_backend() -> str:
    """The app-level default simulator id, or ``"auto"``."""
    try:
        sel = load_settings().get("selected") or "auto"
    except Exception:
        sel = "auto"
    return sel if sel in IDS else "auto"


def extra_args(sid: str) -> List[str]:
    import shlex

    try:
        raw = (load_settings().get("args") or {}).get(sid) or ""
    except Exception:
        raw = ""
    if not raw.strip():
        return []
    try:
        return [p for p in shlex.split(raw, posix=(os.name != "nt")) if p]
    except Exception:
        return raw.split()


# ---------------------------------------------------------------------------
# locating executables
# ---------------------------------------------------------------------------

def _exe_variants(name: str) -> List[str]:
    if os.name == "nt":
        return [name + ".exe", name + ".bat", name + ".cmd", name]
    return [name]


def _dirs_for_setting(p: str) -> List[str]:
    """Expand a user path (exe file, bin dir, install root) to search dirs."""
    p = os.path.expandvars(os.path.expanduser(str(p or "").strip().strip('"')))
    if not p:
        return []
    out: List[str] = []
    if os.path.isfile(p):
        out.append(os.path.dirname(p))
    elif os.path.isdir(p):
        out.append(p)
    for sub in ("bin", "bin/win64", "win64", "bin64", "linux64", "bin/linux64",
                "tools/bin", "tools/bin/64bit", "Vivado/bin", "Vivado/2024.2/bin"):
        out.append(os.path.join(p, *sub.split("/")))
    seen, uniq = set(), []
    for d in out:
        n = os.path.normcase(os.path.abspath(d))
        if n not in seen and os.path.isdir(d):
            seen.add(n)
            uniq.append(d)
    return uniq


def _which(name: str) -> Optional[str]:
    try:
        return shutil.which(name)
    except Exception:
        return None


def _env_dirs(sid: str) -> List[str]:
    out: List[str] = []
    env = os.environ
    keys = {
        "xsim": ("XILINX_VIVADO", "XILINX_VITIS"),
        "vcs": ("VCS_HOME",),
        "irun": ("CDS_INST_DIR", "CDS_HOME", "XCELIUM_HOME"),
        "modelsim": ("MODELTECH", "QUESTA_HOME", "MODELSIM"),
        "verilator": ("VERILATOR_ROOT",),
        "iverilog": ("IVERILOG_HOME",),
    }.get(sid, ())
    for k in keys:
        v = env.get(k)
        if v:
            out += _dirs_for_setting(v)
    return out


def _glob_dirs(patterns: List[str]) -> List[str]:
    out: List[str] = []
    for pat in patterns:
        try:
            out += sorted(glob.glob(pat))
        except Exception:
            pass
    return out


def _known_dirs(sid: str) -> List[str]:
    """Well-known install locations (beyond PATH)."""
    home = os.path.expanduser("~")
    drives = [d + ":" for d in "CDEFGH" if os.path.isdir(d + ":\\")]
    pats: List[str] = []
    if sid == "iverilog":
        for dr in drives:
            pats += [dr + r"\iverilog\bin", dr + r"\iverilog", dr + r"\program\iverilog\bin",
                     dr + r"\tools\iverilog\bin", dr + r"\Program Files\iverilog\bin"]
        pats += [r"C:\ProgramData\chocolatey\bin", r"C:\msys64\mingw64\bin", r"C:\msys64\ucrt64\bin"]
    elif sid == "verilator":
        for dr in drives:
            pats += [dr + r"\verilator\bin", dr + r"\verilator", dr + r"\program\verilator\bin",
                     dr + r"\tools\verilator\bin"]
        pats += [r"C:\msys64\mingw64\bin", r"C:\msys64\ucrt64\bin"]
    elif sid == "xsim":
        for dr in drives:
            pats += [dr + r"\Xilinx\Vivado\*\bin", dr + r"\Xilinx\Vitis\*\bin",
                     dr + r"\AMD\Vivado\*\bin", dr + r"\AMD\Vitis\*\bin",
                     dr + r"\program\vivado\Vivado\*\bin", dr + r"\program\vivado\*\Vivado\bin",
                     dr + r"\program\Xilinx\Vivado\*\bin", dr + r"\program\AMD\Vivado\*\bin"]
    elif sid == "irun":
        for dr in drives:
            pats += [dr + r"\Cadence\*\tools\bin", dr + r"\Cadence\*\bin",
                     dr + r"\program\cadence\*\tools\bin", dr + r"\program\Cadence\*\tools\bin",
                     dr + r"\tools\cadence\*\tools\bin"]
    elif sid == "vcs":
        for dr in drives:
            pats += [dr + r"\Synopsys\*\bin", dr + r"\Synopsys\*\linux64\bin",
                     dr + r"\program\synopsys\*\bin", dr + r"\program\Synopsys\*\bin"]
    elif sid == "modelsim":
        for dr in drives:
            pats += [dr + r"\modelsim*\win64", dr + r"\modelsim*\win32", dr + r"\modelsim*\win32aloem",
                     dr + r"\questasim*\win64", dr + r"\questasim*\win32",
                     dr + r"\program\modelsim*\win64", dr + r"\program\questasim*\win64",
                     dr + r"\intelFPGA*\*\modelsim_ase\win32aloem",
                     dr + r"\intelFPGA*\*\qsim\win64"]
    for g in _glob_dirs(pats):
        if os.path.isdir(g):
            yield g
            for y in (os.path.join(g, "bin"), os.path.join(g, "bin", "win64"), os.path.join(g, "win64")):
                if os.path.isdir(y):
                    yield y
    # repo-local bundled iverilog (desktop exe sets WAVEBRIDGE_BUNDLED_TOOLS)
    bundled = os.environ.get("WAVEBRIDGE_BUNDLED_TOOLS", "")
    if bundled and os.path.isdir(bundled) and sid == "iverilog":
        yield bundled


def _find_in(dirs: List[str], name: str) -> Optional[str]:
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for v in _exe_variants(name):
            p = os.path.join(d, v)
            if os.path.isfile(p):
                return os.path.abspath(p)
    return None


_VER_CACHE: Dict[tuple, str] = {}


def _version_of(path: Optional[str], args: List[str]) -> str:
    if not path:
        return ""
    key = (path, tuple(args))
    if key in _VER_CACHE:
        return _VER_CACHE[key]
    exe = path
    cmd = [exe] + list(args)
    try:
        if os.name == "nt" and exe.lower().endswith((".bat", ".cmd")):
            cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c"] + [exe] + list(args)
        r = subprocess.run(cmd, capture_output=True, timeout=10)
        out = (r.stdout or b"") + (r.stderr or b"")
        text = out.decode("utf-8", errors="replace").strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        val = lines[0][:200] if lines else ""
        _VER_CACHE[key] = val
        return val
    except Exception:
        return ""


def _roles_for(sid: str) -> List[tuple]:
    return BY_ID[sid]["roles"]


def _locate_with(sid: str, extra_dirs: List[str]) -> Dict[str, Optional[str]]:
    """Find each required role's exe: extra dirs → PATH → known dirs."""
    sim = BY_ID[sid]
    known = list(_env_dirs(sid)) + list(_known_dirs(sid))
    resolved: Dict[str, Optional[str]] = {}
    for role, name in sim["roles"]:
        p = _find_in(extra_dirs, name) if extra_dirs else None
        if not p:
            p = _which(name)
        if not p:
            p = _find_in(known, name)
        resolved[role] = os.path.abspath(p) if p else None
    return resolved


def resolve_simulator(sid: str, settings: Optional[dict] = None) -> dict:
    """Resolve one simulator: available, exe paths, version, home."""
    sim = BY_ID.get(sid)
    if sim is None:
        return {"id": sid, "available": False, "error": "未知仿真器"}
    st = settings if settings is not None else load_settings()
    cfg_path = (st.get("paths") or {}).get(sid) or ""
    extra_dirs = _dirs_for_setting(cfg_path)
    roles = _locate_with(sid, extra_dirs)
    # irun may be provided as xrun only: accept either
    if sid == "irun":
        have = roles.get("irun") or roles.get("xrun")
        roles["irun"] = have
        if have and os.path.basename(have).lower().startswith("xrun"):
            roles["xrun"] = have
    primary = roles.get(sim["primary"]) or (roles.get("irun") if sid == "irun" else None)
    # all required roles must resolve (irun: irun OR xrun)
    required = [r for r, _ in sim["roles"]]
    if sid == "irun":
        required = ["irun"]
    missing = [r for r in required if not roles.get(r)]
    available = bool(primary) and not missing
    args = sim.get("version_args") or ["--version"]
    version = _version_of(primary, args) if primary else ""
    home = os.path.dirname(primary) if primary else ""
    return {
        "id": sid,
        "name": sim["name"],
        "vendor": sim["vendor"],
        "kind": sim["kind"],
        "desc": sim["desc"],
        "hint": sim["hint"],
        "available": available,
        "configured": bool(cfg_path),
        "path": cfg_path,
        "exe": primary,
        "home": home,
        "version": version,
        "roles": roles,
        "missing": missing,
        "detail": ("" if available else ("未找到 " + "/".join(missing) if missing else "未找到可执行文件")),
    }


def describe_all(settings: Optional[dict] = None) -> dict:
    """All simulators + the saved selection, for the settings window."""
    st = settings if settings is not None else load_settings()
    rows = [resolve_simulator(s, st) for s in IDS]
    return {
        "ok": True,
        "selected": st.get("selected") or "auto",
        "settings_file": settings_path(),
        "simulators": rows,
        "args": dict(st.get("args") or {}),
    }


def scan_simulators() -> dict:
    """Auto-scan the machine for installed simulators (ignores configured paths)."""
    st = _defaults()
    rows = [resolve_simulator(s, st) for s in IDS]
    found = [r for r in rows if r.get("available")]
    return {
        "ok": True,
        "simulators": rows,
        "found": [{"id": r["id"], "name": r["name"], "path": r["home"] or r["exe"], "exe": r["exe"], "version": r["version"]} for r in found],
        "message": ("扫描到 %d 个可用仿真器" % len(found)) if found else "没有扫描到已安装的仿真器，请手动填写安装路径",
    }
