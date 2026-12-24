"""Waveform conversion engine: VCD ↔ FSDB / FST / GHW via external vendor tools.

FSDB is a Synopsys proprietary format and GHW has no writer in the open-source
ecosystem, so WaveBridge does not implement parsers or writers itself.  This
module discovers and drives the vendor command line tools:

* ``fsdb2vcd`` / ``vcd2fsdb``  -- Synopsys Verdi (FSDB ⇄ VCD)
* ``fst2vcd``  / ``vcd2fst``   -- GTKWave (FST ⇄ VCD)
* ``ghw2vcd``                  -- GTKWave / GHDL (GHW → VCD)

Supported conversions (``PAIRS`` maps ``(src_format, dst_format)`` to the
ordered tuple of tools used):

    VCD ⇄ FSDB    vcd2fsdb / fsdb2vcd
    VCD ⇄ FST     vcd2fst / fst2vcd
    GHW → VCD     ghw2vcd
    FSDB → FST    fsdb2vcd → temporary VCD → vcd2fst  (chained, temp cleaned)

Everything else (e.g. FSDB → GHW, VCD → GHW, FST → FSDB) is reported as
``error_code="unsupported"``.

Public API
----------
``KINDS``, ``PAIRS``, ``ENV_VARS``, ``DEFAULT_TARGETS``
    Constants describing formats, supported pairs, env overrides and the
    default target format used when neither ``dst`` nor ``to`` is given.
``detect_format(path)``
    Extension first, then leading-bytes sniffing via
    :func:`wavebridge.adapters.detect_wave_format`.
``probe_engines(env=None)``
    Discover the five converter tools and report ``can[...]`` flags and
    actionable Chinese hints.  Never raises.
``convert(src, dst=None, *, to=None, force=False, timeout=600.0, env=None, progress=None)``
    Convert one waveform file.  Always returns a result dict (never raises for
    expected failures).

Engine discovery order (per tool, first hit wins)
-------------------------------------------------
1. ``WAVEBRIDGE_<TOOLNAME>`` env override (``WAVEBRIDGE_FSDB2VCD``,
   ``WAVEBRIDGE_VCD2FSDB``, ``WAVEBRIDGE_FST2VCD``, ``WAVEBRIDGE_VCD2FST``,
   ``WAVEBRIDGE_GHW2VCD``).
2. ``env["PATH"]``.
3. ``$WAVEBRIDGE_VERDI_HOME/bin``, ``$VERDI_HOME/bin``, ``$NOVAS_HOME/bin``.
4. Tools bundled next to the app (``tools/gtkwave/bin``, ``tools/bin``,
   ``tools``) when present.
5. Common install dirs: ``C:\\Synopsys\\Verdi*\\bin``, ``D:\\Synopsys\\Verdi*\\bin``,
   ``C:\\Synopsys\\*_*\\bin`` (shallow glob) and ``/opt/synopsys/*/bin``,
   ``/usr/synopsys/*/bin`` for Verdi; ``C:\\Program Files\\GTKWave\\bin``,
   ``C:\\GTKWave\\bin``, ``/usr/bin``, ``/usr/local/bin`` for GTKWave.

``env`` given to :func:`probe_engines` / :func:`convert` *replaces* the process
environment for discovery (so tests can isolate it).  Child converter processes
get a copy of ``os.environ`` updated with ``env`` (so a fake tool still runs
with the inherited system variables and the overrides from ``env``).

Notes for integrators
---------------------
* ``dst`` may be a file path, an existing directory (derived file name is
  ``<src stem>.<target ext>`` inside it), or ``None`` (sibling of ``src``).
  When both ``dst`` and ``to`` are omitted the target defaults to
  ``DEFAULT_TARGETS[src_format]``: VCD → FSDB, everything else → VCD.
* ``to`` is explicit and wins over a ``dst`` suffix (a sniff-mismatch warning
  is added if the produced content does not look like the target format).
* In-place conversion (same path) and same-format conversion are always
  refused with ``error_code="unsupported"``, even with ``force=True``.
* Existing ``dst`` without ``force=True`` → ``error_code="exists"`` and the
  original file is left untouched.  With ``force=True`` the old ``dst`` is
  removed *before* the engine runs, so a failed forced conversion does not
  leave a stale file that could be mistaken for fresh output.
* ``progress`` (optional callable) receives JSON-serialisable event dicts:
  ``{"stage": "start", ...}``, ``{"stage": "step", "tool": ..., "cmd": [...],
  "attempt": n, ...}`` and ``{"stage": "done", "ok": ..., ...}``.  Exceptions
  raised by the callback are swallowed.
"""

from __future__ import annotations

import glob
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .adapters import detect_wave_format

__all__ = [
    "KINDS",
    "PAIRS",
    "TOOL_NAMES",
    "ENV_VARS",
    "DEFAULT_TARGETS",
    "detect_format",
    "probe_engines",
    "convert",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

KINDS: Tuple[str, ...] = ("vcd", "fsdb", "fst", "ghw")

TOOL_NAMES: Tuple[str, ...] = ("fsdb2vcd", "vcd2fsdb", "fst2vcd", "vcd2fst", "ghw2vcd")

ENV_VARS: Dict[str, str] = {name: "WAVEBRIDGE_" + name.upper() for name in TOOL_NAMES}

#: ``(src_format, dst_format)`` -> ordered tuple of converter tools required.
PAIRS: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("vcd", "fsdb"): ("vcd2fsdb",),
    ("fsdb", "vcd"): ("fsdb2vcd",),
    ("vcd", "fst"): ("vcd2fst",),
    ("fst", "vcd"): ("fst2vcd",),
    ("ghw", "vcd"): ("ghw2vcd",),
    ("fsdb", "fst"): ("fsdb2vcd", "vcd2fst"),
}

#: Target used when neither ``dst`` nor ``to`` says what to produce.
DEFAULT_TARGETS: Dict[str, str] = {
    "vcd": "fsdb",
    "fsdb": "vcd",
    "fst": "vcd",
    "ghw": "vcd",
}

#: Prefix of temporary directories created for chained conversions.
TEMP_PREFIX = "wavebridge-waveconv-"

_FSDB_TOOLS: Tuple[str, ...] = ("fsdb2vcd", "vcd2fsdb")

_TOOL_INFO: Dict[str, Dict[str, str]] = {
    "fsdb2vcd": {
        "provider": "Synopsys Verdi 的 fsdb2vcd",
        "install": "安装 Verdi 并设置 VERDI_HOME",
    },
    "vcd2fsdb": {
        "provider": "Synopsys Verdi 的 vcd2fsdb",
        "install": "安装 Verdi 并设置 VERDI_HOME",
    },
    "fst2vcd": {
        "provider": "GTKWave 的 fst2vcd",
        "install": "安装 GTKWave 并加入 PATH",
    },
    "vcd2fst": {
        "provider": "GTKWave 的 vcd2fst",
        "install": "安装 GTKWave 并加入 PATH",
    },
    "ghw2vcd": {
        "provider": "GTKWave/GHDL 的 ghw2vcd",
        "install": "安装 GTKWave 或 GHDL 并加入 PATH",
    },
}

_SUPPORTED_SUMMARY = "VCD↔FSDB、VCD↔FST、GHW→VCD、FSDB→FST"

# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def _creationflags() -> int:
    """CREATE_NO_WINDOW on Windows (keeps console windows from flashing)."""
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    return 0


def _as_env(env: Optional[dict]) -> Dict[str, str]:
    """Normalise an env mapping to ``dict[str, str]`` (never raises)."""
    if env is None:
        return {str(k): str(v) for k, v in os.environ.items() if v is not None}
    out: Dict[str, str] = {}
    try:
        items = env.items()
    except Exception:
        return out
    for key, value in items:
        if value is None:
            continue
        out[str(key)] = str(value)
    return out


def _env_get(env: Dict[str, str], key: str) -> str:
    value = env.get(key)
    return "" if value is None else str(value)


def _child_env(env: Optional[dict]) -> Dict[str, str]:
    """Environment for child processes: os.environ updated with ``env``."""
    base = {str(k): str(v) for k, v in os.environ.items() if v is not None}
    if env:
        try:
            for key, value in env.items():
                if value is None:
                    continue
                base[str(key)] = str(value)
        except Exception:
            pass
    return base


def _dedupe(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _same_path(a: str, b: str) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except Exception:
        return False


def _safe_remove(path: Optional[str]) -> None:
    if not path:
        return
    try:
        if os.path.isfile(path) or os.path.islink(path):
            os.remove(path)
    except OSError:
        pass


def _notify(progress: Optional[Callable[[dict], Any]], event: dict) -> None:
    if not callable(progress):
        return
    try:
        progress(event)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------


def detect_format(path: str) -> Optional[str]:
    """Return ``"vcd"`` / ``"fsdb"`` / ``"fst"`` / ``"ghw"`` or ``None``.

    The file extension wins when it names a supported kind (``.vcd``, ``.fsdb``,
    ``.fst``, ``.ghw``, case-insensitive).  Otherwise the leading bytes are
    sniffed with :func:`wavebridge.adapters.detect_wave_format` so a VCD saved
    as ``capture.txt`` is still recognised.
    """
    try:
        name = os.fspath(path)
    except TypeError:
        return None
    if not isinstance(name, str):
        try:
            name = os.fsdecode(name)
        except Exception:
            return None
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext in KINDS:
        return ext
    try:
        sniffed = detect_wave_format(name)
    except Exception:
        sniffed = None
    if sniffed in KINDS:
        return sniffed
    return None


# ---------------------------------------------------------------------------
# Engine discovery
# ---------------------------------------------------------------------------


def _exe_names(name: str) -> Tuple[str, ...]:
    if os.name == "nt":
        return (name + ".exe", name + ".cmd", name + ".bat", name + ".com", name)
    return (name,)


def _which_in_path(name: str, env: Dict[str, str]) -> Optional[str]:
    """``shutil.which`` against ``env["PATH"]`` (honours ``env["PATHEXT"]``)."""
    path_value = _env_get(env, "PATH")
    if not path_value:
        return None
    try:
        found = shutil.which(name, path=path_value)
    except Exception:
        found = None
    if found:
        return found
    if os.name == "nt":
        pathext = _env_get(env, "PATHEXT") or os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        exts = [e.strip() for e in pathext.split(os.pathsep) if e.strip()]
        if not any(name.lower().endswith(e.lower()) for e in exts):
            for entry in path_value.split(os.pathsep):
                directory = entry.strip().strip('"').strip("'")
                if not directory:
                    continue
                for ext in exts:
                    try:
                        cand = os.path.join(directory, name + ext)
                    except Exception:
                        continue
                    if os.path.isfile(cand):
                        return os.path.abspath(cand)
    return None


def _verdi_homes(env: Dict[str, str]) -> List[Tuple[str, str]]:
    """``[(env_key, abs_dir), ...]`` in precedence order (existing or not)."""
    out: List[Tuple[str, str]] = []
    for key in ("WAVEBRIDGE_VERDI_HOME", "VERDI_HOME", "NOVAS_HOME"):
        raw = _env_get(env, key).strip().strip('"').strip("'")
        if raw:
            out.append((key, os.path.abspath(os.path.expanduser(raw))))
    return out


def _bundled_dirs(env: Optional[dict] = None) -> List[str]:
    """Directories where WaveBridge may ship GTKWave's command line tools."""
    env_map = _as_env(env) if env is not None else {}
    bases: List[str] = []
    try:
        bases.append(str(Path(__file__).resolve().parents[2]))
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        try:
            bases.insert(0, os.path.dirname(os.path.abspath(sys.executable)))
        except Exception:
            pass
    extra = _env_get(env_map, "WAVEBRIDGE_BUNDLED_TOOLS").strip().strip('"').strip("'")
    if extra:
        bases.insert(0, os.path.abspath(os.path.expanduser(extra)))
    dirs: List[str] = []
    for base in bases:
        dirs.extend(
            [
                os.path.join(base, "tools", "gtkwave", "bin"),
                os.path.join(base, "tools", "bin"),
                os.path.join(base, "tools"),
            ]
        )
    seen = set()
    out: List[str] = []
    for directory in dirs:
        key = os.path.normcase(directory)
        if key not in seen:
            seen.add(key)
            out.append(directory)
    return out


def _common_dirs(tool: str, env: Optional[dict] = None) -> List[str]:
    """Well-known install dirs for ``tool`` (shallow globs, sorted)."""
    dirs: List[str] = []
    if os.name == "nt":
        if tool in _FSDB_TOOLS:
            patterns = (
                r"C:\Synopsys\Verdi*\bin",
                r"D:\Synopsys\Verdi*\bin",
                r"C:\Synopsys\*_*\bin",
                r"D:\Synopsys\*_*\bin",
            )
            for pattern in patterns:
                try:
                    dirs.extend(sorted(glob.glob(pattern)))
                except Exception:
                    pass
        else:
            dirs.extend(
                [
                    r"C:\Program Files\GTKWave\bin",
                    r"C:\Program Files (x86)\GTKWave\bin",
                    r"C:\GTKWave\bin",
                    r"C:\msys64\mingw64\bin",
                    r"C:\msys64\ucrt64\bin",
                ]
            )
    else:
        if tool in _FSDB_TOOLS:
            for pattern in ("/opt/synopsys/*/bin", "/usr/synopsys/*/bin"):
                try:
                    dirs.extend(sorted(glob.glob(pattern)))
                except Exception:
                    pass
        dirs.extend(["/usr/bin", "/usr/local/bin"])
    return dirs


def _locate_tool(name: str, env: Dict[str, str], notes: List[str]) -> Tuple[Optional[str], str]:
    """Locate one tool.  Returns ``(abs_path | None, source)``."""
    env_key = ENV_VARS[name]

    # 1. explicit override
    raw = _env_get(env, env_key).strip().strip('"').strip("'")
    if raw:
        cand = os.path.abspath(os.path.expanduser(raw))
        if os.path.isfile(cand):
            return cand, "env"
        notes.append(f"{env_key} 指向的文件不存在或不是文件: {raw}；已继续搜索其他位置。")

    # 2. PATH from the probe environment
    found = _which_in_path(name, env)
    if found and os.path.isfile(found):
        return os.path.abspath(found), "path"

    # 3. WAVEBRIDGE_VERDI_HOME / VERDI_HOME / NOVAS_HOME -> bin
    for _key, home in _verdi_homes(env):
        if not os.path.isdir(home):
            continue
        for exe in _exe_names(name):
            cand = os.path.join(home, "bin", exe)
            if os.path.isfile(cand):
                return os.path.abspath(cand), "verdi"

    # 4. tools bundled with the app / repo
    for directory in _bundled_dirs(env):
        for exe in _exe_names(name):
            cand = os.path.join(directory, exe)
            if os.path.isfile(cand):
                return os.path.abspath(cand), "bundled"

    # 5. common install directories
    for directory in _common_dirs(name, env):
        for exe in _exe_names(name):
            cand = os.path.join(directory, exe)
            if os.path.isfile(cand):
                return os.path.abspath(cand), "verdi" if name in _FSDB_TOOLS else "path"

    return None, "none"


def _decode(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return str(data)


def _first_nonempty_line(text: Any) -> str:
    if not text:
        return ""
    for line in str(text).splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _extract_version(text: Any) -> Optional[str]:
    """First meaningful non-empty line of version output, capped at 80 chars."""
    if not text:
        return None
    for line in str(text).splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if low.startswith(("usage", "用法")):
            continue
        if any(
            token in low
            for token in (
                "unknown option",
                "unrecognized option",
                "invalid option",
                "unknown argument",
                "not recognized",
                "command not found",
            )
        ):
            continue
        return s[:80]
    return None


_VERSION_CACHE: Dict[Tuple[str, int, int], Optional[str]] = {}
_VERSION_LOCK = threading.Lock()
_VERSION_TIMEOUT = 3.0


def _probe_version(path: Optional[str], child_env: Dict[str, str]) -> Optional[str]:
    """Best-effort ``tool -V`` / ``--version`` / ``-v``; never raises."""
    if not path:
        return None
    cache_key: Optional[Tuple[str, int, int]] = None
    try:
        st = os.stat(path)
        cache_key = (
            os.path.normcase(os.path.abspath(path)),
            int(getattr(st, "st_mtime_ns", 0)),
            int(st.st_size),
        )
        with _VERSION_LOCK:
            if cache_key in _VERSION_CACHE:
                return _VERSION_CACHE[cache_key]
    except OSError:
        cache_key = None

    version: Optional[str] = None
    for flag in ("-V", "--version", "-v"):
        try:
            proc = subprocess.Popen(
                [path, flag],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env,
                creationflags=_creationflags(),
            )
        except Exception:
            break
        try:
            out_b, err_b = proc.communicate(timeout=_VERSION_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=2.0)
            except Exception:
                pass
            break
        except Exception:
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=2.0)
            except Exception:
                pass
            break
        candidate = _extract_version(_decode(out_b)) or _extract_version(_decode(err_b))
        if candidate:
            version = candidate
            break

    if cache_key is not None:
        with _VERSION_LOCK:
            _VERSION_CACHE[cache_key] = version
    return version


def _missing_engine_notes(tools: Dict[str, dict]) -> List[str]:
    notes: List[str] = []
    missing_fsdb = [t for t in ("fsdb2vcd", "vcd2fsdb") if not tools[t]["available"]]
    if len(missing_fsdb) == 2:
        notes.append(
            "FSDB 转换需要 Synopsys Verdi 的 fsdb2vcd / vcd2fsdb；未检测到。"
            "请安装 Verdi 并设置 VERDI_HOME（或 NOVAS_HOME），"
            "或设置 WAVEBRIDGE_FSDB2VCD / WAVEBRIDGE_VCD2FSDB 指向可执行文件。"
        )
    elif missing_fsdb:
        tool = missing_fsdb[0]
        notes.append(
            f"未检测到 {tool}：FSDB 转换需要 Synopsys Verdi 的 {tool}；"
            f"请安装 Verdi 并设置 VERDI_HOME，或设置 {ENV_VARS[tool]} 指向可执行文件。"
        )

    missing_gtk = [t for t in ("fst2vcd", "vcd2fst", "ghw2vcd") if not tools[t]["available"]]
    if len(missing_gtk) == 3:
        notes.append(
            "FST/GHW 转换需要 GTKWave 的 fst2vcd / vcd2fst / ghw2vcd；未检测到。"
            "请安装 GTKWave 并将 bin 目录加入 PATH，"
            "或设置 WAVEBRIDGE_FST2VCD / WAVEBRIDGE_VCD2FST / WAVEBRIDGE_GHW2VCD 指向可执行文件。"
        )
    elif missing_gtk:
        names = " / ".join(missing_gtk)
        envs = " / ".join(ENV_VARS[t] for t in missing_gtk)
        notes.append(
            f"未检测到 GTKWave 转换工具：{names}。FST/GHW 转换需要 GTKWave（GHW 也可用 GHDL 自带的 ghw2vcd）；"
            f"请安装 GTKWave 并将 bin 目录加入 PATH，或设置 {envs} 指向可执行文件。"
        )
    return notes


def _empty_probe(error: Optional[str] = None) -> dict:
    tools = {
        name: {"name": name, "path": None, "available": False, "source": "none", "version": None}
        for name in TOOL_NAMES
    }
    can = {
        "fsdb_to_vcd": False,
        "vcd_to_fsdb": False,
        "vcd_to_fst": False,
        "fst_to_vcd": False,
        "fsdb_to_fst": False,
        "vcd_to_ghw": False,
        "ghw_to_vcd": False,
    }
    notes = [error] if error else []
    return {"verdi_home": None, "tools": tools, "can": can, "notes": notes}


def probe_engines(env: Optional[dict] = None) -> dict:
    """Discover FSDB / FST / GHW conversion engines.  Never raises.

    Returns ``{"verdi_home": str|None, "tools": {name: {name, path, available,
    source, version}}, "can": {...}, "notes": [str, ...]}``.  ``source`` is one
    of ``"env" | "path" | "verdi" | "bundled" | "none"``.
    """
    try:
        probe_env = _as_env(env)
        child_env = _child_env(env)
        notes: List[str] = []

        homes = _verdi_homes(probe_env)
        verdi_home: Optional[str] = None
        for key, home in homes:
            if os.path.isdir(home):
                if verdi_home is None:
                    verdi_home = home
            else:
                notes.append(
                    f"{key} 指向的目录不存在: {home}；请将其设为有效的 Synopsys Verdi 安装目录"
                    "（FSDB 转换需要 fsdb2vcd / vcd2fsdb）。"
                )

        tools: Dict[str, dict] = {}
        for name in TOOL_NAMES:
            path, source = _locate_tool(name, probe_env, notes)
            version = _probe_version(path, child_env) if path else None
            tools[name] = {
                "name": name,
                "path": path,
                "available": bool(path),
                "source": source if path else "none",
                "version": version,
            }

        can = {
            "fsdb_to_vcd": bool(tools["fsdb2vcd"]["available"]),
            "vcd_to_fsdb": bool(tools["vcd2fsdb"]["available"]),
            "vcd_to_fst": bool(tools["vcd2fst"]["available"]),
            "fst_to_vcd": bool(tools["fst2vcd"]["available"]),
            "fsdb_to_fst": bool(tools["fsdb2vcd"]["available"] and tools["vcd2fst"]["available"]),
            # GTKWave has no GHW writer; WaveBridge only reads GHW.
            "vcd_to_ghw": False,
            "ghw_to_vcd": bool(tools["ghw2vcd"]["available"]),
        }
        notes.extend(_missing_engine_notes(tools))
        return {"verdi_home": verdi_home, "tools": tools, "can": can, "notes": _dedupe(notes)}
    except Exception as exc:  # pragma: no cover - defensive
        return _empty_probe(f"探测波形转换引擎时发生错误: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Subprocess helpers
# ---------------------------------------------------------------------------


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill a converter and its children (Windows ``.cmd`` wrappers spawn one)."""
    if os.name == "nt":
        try:
            if proc.poll() is None:
                taskkill = shutil.which("taskkill") or "taskkill"
                subprocess.run(
                    [taskkill, "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    creationflags=_creationflags(),
                )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _run_command(
    cmd: Sequence[str],
    *,
    timeout: float,
    child_env: Dict[str, str],
    stdout_path: Optional[str] = None,
) -> Tuple[Optional[int], str, str, bool, Optional[str]]:
    """Run one converter command.

    Returns ``(returncode|None, stdout_text, stderr_text, timed_out, spawn_error)``.
    When ``stdout_path`` is given the child's stdout is written straight to that
    file (for tools that only write to stdout) and ``stdout_text`` is ``""``.
    """
    out_fh = None
    try:
        if stdout_path is not None:
            try:
                out_fh = open(stdout_path, "wb")
            except OSError as exc:
                return None, "", "", False, f"{type(exc).__name__}: {exc}"
            stdout_arg: Any = out_fh
        else:
            stdout_arg = subprocess.PIPE

        try:
            proc = subprocess.Popen(
                list(cmd),
                stdin=subprocess.DEVNULL,
                stdout=stdout_arg,
                stderr=subprocess.PIPE,
                env=child_env,
                creationflags=_creationflags(),
            )
        except (OSError, ValueError) as exc:
            return None, "", "", False, f"{type(exc).__name__}: {exc}"

        try:
            out_b, err_b = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                out_b, err_b = proc.communicate(timeout=5.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                out_b, err_b = None, None
            return None, _decode(out_b), _decode(err_b), True, None
        except Exception as exc:
            _kill_process_tree(proc)
            try:
                proc.communicate(timeout=2.0)
            except Exception:
                pass
            return None, "", "", False, f"{type(exc).__name__}: {exc}"

        return proc.returncode, _decode(out_b), _decode(err_b), False, None
    finally:
        if out_fh is not None:
            try:
                out_fh.close()
            except OSError:
                pass


def _tool_forms(tool: str, tool_exe: str, src_path: str, dst_path: str) -> List[Tuple[List[str], Optional[str]]]:
    """Invocation forms to try, in order.  Each item is ``(cmd, stdout_path)``.

    ``stdout_path`` is set for stdout-writing fallbacks: the child's stdout is
    redirected into that file instead of being captured.  ``tool`` is the
    canonical tool name (``fsdb2vcd`` ...) and ``tool_exe`` the resolved path.
    """
    if tool == "fsdb2vcd":
        return [
            ([tool_exe, src_path, "-o", dst_path], None),
            ([tool_exe, src_path, dst_path], None),
        ]
    if tool == "vcd2fsdb":
        return [
            ([tool_exe, src_path, dst_path], None),
            ([tool_exe, src_path, "-o", dst_path], None),
        ]
    if tool == "fst2vcd":
        # fst2vcd writes to stdout unless "-o <file>" is given.
        return [
            ([tool_exe, "-o", dst_path, src_path], None),
            ([tool_exe, src_path], dst_path),
        ]
    if tool == "vcd2fst":
        return [([tool_exe, src_path, dst_path], None)]
    if tool == "ghw2vcd":
        # Some builds accept an output file as the second positional argument,
        # others only "-o <file>" or stdout; try all three.
        return [
            ([tool_exe, src_path, dst_path], None),
            ([tool_exe, "-o", dst_path, src_path], None),
            ([tool_exe, src_path], dst_path),
        ]
    return []


def _short_failure(rc: Optional[int], out_text: str, err_text: str, spawn_error: Optional[str]) -> str:
    if spawn_error:
        return f"无法启动进程（{spawn_error}）"
    line = _first_nonempty_line(err_text) or _first_nonempty_line(out_text)
    if line:
        return line[:300]
    if rc == 0:
        return "命令返回 0，但未生成输出文件（或输出文件为空）"
    return f"退出码 {rc}"


_STREAM_CAP = 4000


def _run_tool(
    tool: str,
    tool_exe: str,
    src_path: str,
    dst_path: str,
    *,
    timeout: float,
    child_env: Dict[str, str],
    steps: List[dict],
    messages: List[str],
    engine: List[str],
    progress: Optional[Callable[[dict], Any]] = None,
    index: int = 1,
    total: int = 1,
) -> dict:
    """Run one converter tool through its invocation forms.

    Returns ``{"ok", "error_code", "error"}``.  ``engine`` is appended only
    when the tool produced a valid output file.
    """
    forms = _tool_forms(tool, tool_exe, src_path, dst_path)
    last_detail = ""
    total_forms = len(forms)

    for form_index, (cmd, stdout_path) in enumerate(forms, start=1):
        _notify(
            progress,
            {
                "stage": "step",
                "message": f"调用 {tool}（方式 {form_index}/{total_forms}）",
                "tool": tool,
                "src": src_path,
                "dst": dst_path,
                "cmd": list(cmd),
                "attempt": form_index,
                "index": index,
                "total": total,
            },
        )

        # Never let a leftover (partial or forced-overwrite) file masquerade
        # as this attempt's output.
        _safe_remove(dst_path)

        started = time.monotonic()
        rc, out_text, err_text, timed_out, spawn_error = _run_command(
            cmd, timeout=timeout, child_env=child_env, stdout_path=stdout_path
        )
        took = time.monotonic() - started

        if out_text.strip():
            messages.append(f"[{tool}] stdout: {out_text.strip()[:_STREAM_CAP]}")
        if err_text.strip():
            messages.append(f"[{tool}] stderr: {err_text.strip()[:_STREAM_CAP]}")

        ok = False
        if not timed_out and spawn_error is None and rc == 0:
            try:
                ok = os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0
            except OSError:
                ok = False

        step = {
            "tool": tool,
            "cmd": list(cmd),
            "attempt": form_index,
            "returncode": rc,
            "ok": bool(ok),
            "timed_out": bool(timed_out),
            "stdout_to_file": stdout_path is not None,
            "elapsed_s": round(took, 3),
            "error": None,
        }
        steps.append(step)

        if timed_out:
            step["error"] = f"超时（{timeout:g} 秒）"
            messages.append(f"[{tool}] 转换超时（{timeout:g} 秒），已终止进程")
            _safe_remove(dst_path)
            return {
                "ok": False,
                "error_code": "timeout",
                "error": f"转换超时（{timeout:g} 秒）：{tool} 未在限定时间内完成，进程已终止",
            }

        if ok:
            engine.append(tool)
            return {"ok": True, "error_code": None, "error": None}

        detail = _short_failure(rc, out_text, err_text, spawn_error)
        last_detail = detail
        step["error"] = detail[:300]
        _safe_remove(dst_path)
        if spawn_error:
            messages.append(f"[{tool}] 无法启动转换进程: {spawn_error}")
        messages.append(
            f"[{tool}] 调用方式 {form_index}/{total_forms} 失败"
            f"（退出码 {rc if rc is not None else '无'}）"
        )

    if last_detail:
        error = f"{tool} 转换失败: {last_detail}"
    else:
        error = f"{tool} 转换失败: 未生成有效输出文件"
    return {"ok": False, "error_code": "failed", "error": error}


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------


def _normalise_kind(value: Any) -> Optional[str]:
    try:
        text = str(value).strip().lower().lstrip(".")
    except Exception:
        return None
    return text if text in KINDS else None


def _normalise_timeout(value: Any) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 600.0
    if not math.isfinite(seconds) or seconds <= 0:
        return 600.0
    return seconds


def _unsupported_message(src_fmt: str, dst_fmt: str) -> str:
    if dst_fmt == "ghw":
        return (
            f"不支持 {src_fmt.upper()} → GHW 转换：GTKWave 不提供 GHW 写入工具，"
            "WaveBridge 仅支持 GHW → VCD（需要 ghw2vcd）"
        )
    if src_fmt == "ghw":
        return (
            f"不支持 GHW → {dst_fmt.upper()} 转换：GHW 仅支持先转为 VCD（ghw2vcd），"
            "再按需由 VCD 转为其他格式"
        )
    return f"不支持的转换: {src_fmt} → {dst_fmt}（当前支持 {_SUPPORTED_SUMMARY}）"


def _missing_tool_message(tool: str, src_fmt: str, dst_fmt: str) -> str:
    info = _TOOL_INFO.get(tool, {"provider": tool, "install": "安装对应工具并加入 PATH"})
    env_key = ENV_VARS.get(tool, "WAVEBRIDGE_" + tool.upper())
    return (
        f"未找到 {tool}：{src_fmt.upper()} → {dst_fmt.upper()} 需要 {info['provider']}"
        f"（设置 {env_key} 指向可执行文件，或{info['install']}）"
    )


def _resolve_target(
    src_abs: str, src_fmt: str, dst: Any, to: Any
) -> Dict[str, Any]:
    """Work out ``(dst_abs, dst_format)`` or an ``error`` string.

    Returns ``{"dst": str|None, "dst_format": str|None, "error": str|None}``.
    """
    to_fmt: Optional[str] = None
    if to is not None and str(to).strip() != "":
        to_fmt = _normalise_kind(to)
        if to_fmt is None:
            return {
                "dst": None,
                "dst_format": None,
                "error": f"不支持的目标格式: {to}（支持: vcd, fsdb, fst, ghw）",
            }

    stem = os.path.splitext(os.path.basename(src_abs))[0]
    dst_raw: Optional[str] = None
    if dst is not None and str(dst).strip() != "":
        try:
            dst_raw = os.fspath(dst)
        except TypeError:
            return {"dst": None, "dst_format": None, "error": f"无效的目标路径: {dst!r}"}
        if isinstance(dst_raw, bytes):
            dst_raw = os.fsdecode(dst_raw)

    if dst_raw is None:
        dst_fmt = to_fmt or DEFAULT_TARGETS.get(src_fmt)
        if dst_fmt is None:
            return {
                "dst": None,
                "dst_format": None,
                "error": f"无法确定目标格式：请通过 to= 指定（支持: vcd, fsdb, fst, ghw）",
            }
        dst_abs = os.path.join(os.path.dirname(src_abs), stem + "." + dst_fmt)
    else:
        expanded = os.path.expanduser(dst_raw)
        dir_like = os.path.isdir(expanded) or dst_raw.endswith(("/", os.sep))
        if dir_like:
            dst_fmt = to_fmt or DEFAULT_TARGETS.get(src_fmt)
            if dst_fmt is None:
                return {
                    "dst": None,
                    "dst_format": None,
                    "error": "无法确定目标格式：请通过 to= 指定（支持: vcd, fsdb, fst, ghw）",
                }
            dst_abs = os.path.join(os.path.abspath(expanded), stem + "." + dst_fmt)
        else:
            dst_abs = os.path.abspath(expanded)
            if to_fmt is not None:
                dst_fmt = to_fmt
            else:
                ext = os.path.splitext(dst_abs)[1].lower().lstrip(".")
                if ext not in KINDS:
                    return {
                        "dst": None,
                        "dst_format": None,
                        "error": (
                            f"无法从目标路径推断目标格式: {dst_abs}"
                            "（请使用 .vcd/.fsdb/.fst/.ghw 扩展名，或通过 to= 指定目标格式）"
                        ),
                    }
                dst_fmt = ext

    if dst_fmt == src_fmt:
        return {
            "dst": None,
            "dst_format": None,
            "error": f"源与目标格式相同（{src_fmt} → {dst_fmt}），无需转换",
        }
    if _same_path(src_abs, dst_abs):
        return {
            "dst": None,
            "dst_format": None,
            "error": f"源与目标路径相同，拒绝原地覆盖: {src_abs}",
        }
    if (src_fmt, dst_fmt) not in PAIRS:
        return {"dst": None, "dst_format": None, "error": _unsupported_message(src_fmt, dst_fmt)}
    return {"dst": dst_abs, "dst_format": dst_fmt, "error": None}


# ---------------------------------------------------------------------------
# Public conversion entry point
# ---------------------------------------------------------------------------


def _new_result() -> dict:
    return {
        "ok": False,
        "src": "",
        "dst": None,
        "src_format": None,
        "dst_format": None,
        "bytes": None,
        "elapsed_s": 0.0,
        "engine": [],
        "steps": [],
        "error": None,
        "error_code": None,
        "messages": [],
        "warnings": [],
    }


def convert(
    src: str,
    dst: Optional[str] = None,
    *,
    to: Optional[str] = None,
    force: bool = False,
    timeout: float = 600.0,
    env: Optional[dict] = None,
    progress: Optional[Callable[[dict], Any]] = None,
) -> dict:
    """Convert a waveform file between VCD / FSDB / FST / GHW.

    Parameters
    ----------
    src : source waveform path.
    dst : target file path, existing directory (derived filename inside it), or
          ``None`` for a sibling of ``src`` with the target extension.
    to  : explicit target format (``"vcd"`` / ``"fsdb"`` / ``"fst"`` /
          ``"ghw"``); wins over the ``dst`` suffix.
    force : overwrite an existing ``dst`` (removed before the engine runs).
    timeout : seconds allowed for each converter invocation.
    env : environment overrides used for tool discovery and merged into the
          child process environment.
    progress : optional callable receiving event dicts (see module docstring).

    Returns
    -------
    dict with keys ``ok, src, dst, src_format, dst_format, bytes, elapsed_s,
    engine, steps, error, error_code, messages, warnings``.  Expected failures
    are reported through ``ok=False`` / ``error_code`` and never raise.
    """
    started_at = time.monotonic()
    result = _new_result()
    steps: List[dict] = result["steps"]
    messages: List[str] = result["messages"]
    warnings: List[str] = result["warnings"]
    engine: List[str] = result["engine"]
    timeout_s = _normalise_timeout(timeout)

    def done(ok: bool, error_code: Optional[str] = None, error: Optional[str] = None) -> dict:
        result["ok"] = bool(ok)
        result["error_code"] = None if ok else error_code
        result["error"] = None if ok else error
        result["elapsed_s"] = round(max(0.0, time.monotonic() - started_at), 4)
        _notify(
            progress,
            {
                "stage": "done",
                "ok": result["ok"],
                "src": result["src"],
                "dst": result["dst"],
                "src_format": result["src_format"],
                "dst_format": result["dst_format"],
                "bytes": result["bytes"],
                "engine": list(engine),
                "error": result["error"],
                "error_code": result["error_code"],
                "elapsed_s": result["elapsed_s"],
            },
        )
        return result

    try:
        # ---- source ------------------------------------------------------
        if src is None:
            return done(False, "bad_input", "缺少源文件路径")
        try:
            src_text = os.fspath(src)
        except TypeError:
            return done(False, "bad_input", f"无效的源路径: {src!r}")
        if isinstance(src_text, bytes):
            src_text = os.fsdecode(src_text)
        try:
            src_abs = os.path.abspath(os.path.expanduser(src_text))
        except Exception:
            return done(False, "bad_input", f"无效的源路径: {src_text!r}")
        result["src"] = src_abs

        if not os.path.exists(src_abs):
            return done(False, "bad_input", f"源文件不存在: {src_abs}")
        if not os.path.isfile(src_abs):
            return done(False, "bad_input", f"源路径不是文件: {src_abs}")

        src_fmt = detect_format(src_abs)
        result["src_format"] = src_fmt
        if src_fmt is None:
            return done(
                False,
                "unsupported",
                f"无法识别源波形格式: {src_abs}"
                "（支持 .vcd/.fsdb/.fst/.ghw；其他扩展名会按内容嗅探 VCD/FST/GHW）",
            )

        # ---- target ------------------------------------------------------
        try:
            resolved = _resolve_target(src_abs, src_fmt, dst, to)
        except Exception as exc:  # defensive
            return done(False, "unsupported", f"无法确定目标路径: {type(exc).__name__}: {exc}")
        if resolved.get("error"):
            return done(False, "unsupported", str(resolved["error"]))
        dst_abs = str(resolved["dst"])
        dst_fmt = str(resolved["dst_format"])
        result["dst"] = dst_abs
        result["dst_format"] = dst_fmt

        if os.path.isdir(dst_abs):
            return done(False, "bad_input", f"目标路径是目录，无法写入: {dst_abs}")
        parent = os.path.dirname(dst_abs) or os.curdir
        if not os.path.isdir(parent):
            return done(False, "bad_input", f"目标目录不存在: {parent}")
        if os.path.exists(dst_abs) and not force:
            return done(False, "exists", f"目标文件已存在: {dst_abs}（使用 force=True 覆盖）")

        required = PAIRS[(src_fmt, dst_fmt)]
        _notify(
            progress,
            {
                "stage": "start",
                "message": f"开始转换: {src_fmt.upper()} → {dst_fmt.upper()}",
                "src": src_abs,
                "dst": dst_abs,
                "src_format": src_fmt,
                "dst_format": dst_fmt,
                "engine": list(required),
            },
        )

        # ---- engine discovery -------------------------------------------
        probe = probe_engines(env)
        tools = probe.get("tools", {}) if isinstance(probe, dict) else {}
        missing = [name for name in required if not tools.get(name, {}).get("available")]
        if missing:
            for note in probe.get("notes", []) if isinstance(probe, dict) else []:
                if note not in messages:
                    messages.append(str(note))
            error = "；".join(_missing_tool_message(name, src_fmt, dst_fmt) for name in missing)
            return done(False, "missing_engine", error)

        child_env = _child_env(env)
        tool_paths = {name: str(tools[name]["path"]) for name in required}

        # force overwrite: drop the stale target before running anything so a
        # tool that exits 0 without writing cannot be mistaken for success.
        if force and os.path.exists(dst_abs):
            try:
                os.remove(dst_abs)
            except OSError as exc:
                return done(False, "failed", f"无法覆盖已存在的目标文件: {dst_abs}（{exc}）")

        # ---- run ---------------------------------------------------------
        stem = os.path.splitext(os.path.basename(src_abs))[0]

        if (src_fmt, dst_fmt) == ("fsdb", "fst"):
            # fsdb2vcd → temporary VCD → vcd2fst, cleaning the temp dir always.
            tmp_root = tempfile.mkdtemp(prefix=TEMP_PREFIX)
            try:
                tmp_vcd = os.path.join(tmp_root, (stem or "waveform") + ".vcd")
                first = _run_tool(
                    "fsdb2vcd",
                    tool_paths["fsdb2vcd"],
                    src_abs,
                    tmp_vcd,
                    timeout=timeout_s,
                    child_env=child_env,
                    steps=steps,
                    messages=messages,
                    engine=engine,
                    progress=progress,
                    index=1,
                    total=2,
                )
                if not first["ok"]:
                    return done(False, first["error_code"], first["error"])
                second = _run_tool(
                    "vcd2fst",
                    tool_paths["vcd2fst"],
                    tmp_vcd,
                    dst_abs,
                    timeout=timeout_s,
                    child_env=child_env,
                    steps=steps,
                    messages=messages,
                    engine=engine,
                    progress=progress,
                    index=2,
                    total=2,
                )
                if not second["ok"]:
                    return done(False, second["error_code"], second["error"])
            finally:
                shutil.rmtree(tmp_root, ignore_errors=True)
        else:
            tool_name = required[0]
            run = _run_tool(
                tool_name,
                tool_paths[tool_name],
                src_abs,
                dst_abs,
                timeout=timeout_s,
                child_env=child_env,
                steps=steps,
                messages=messages,
                engine=engine,
                progress=progress,
                index=1,
                total=1,
            )
            if not run["ok"]:
                return done(False, run["error_code"], run["error"])

        # ---- validate output --------------------------------------------
        try:
            size = os.path.getsize(dst_abs) if os.path.isfile(dst_abs) else 0
        except OSError:
            size = 0
        if size <= 0:
            _safe_remove(dst_abs)
            return done(
                False,
                "failed",
                f"转换命令已执行，但未生成有效的输出文件: {dst_abs}",
            )
        result["bytes"] = int(size)

        # Content sniff: never fatal, only a warning.  (Use the sniffer directly
        # rather than detect_format(), which trusts the extension first.)
        try:
            sniffed = detect_wave_format(dst_abs)
        except Exception:
            sniffed = None
        if sniffed in KINDS and sniffed != dst_fmt:
            warnings.append(
                f"输出文件内容检测为 {sniffed}，与目标格式 {dst_fmt} 不一致"
                f"（转换工具可能未按预期输出，请确认 {dst_abs} 是否为目标格式）"
            )
        return done(True)
    except Exception as exc:  # never raise for callers
        result["ok"] = False
        result["error_code"] = "failed"
        result["error"] = f"转换时发生未预期错误: {type(exc).__name__}: {exc}"
        result["elapsed_s"] = round(max(0.0, time.monotonic() - started_at), 4)
        _notify(
            progress,
            {
                "stage": "done",
                "ok": False,
                "src": result["src"],
                "dst": result["dst"],
                "src_format": result["src_format"],
                "dst_format": result["dst_format"],
                "bytes": None,
                "engine": list(engine),
                "error": result["error"],
                "error_code": result["error_code"],
                "elapsed_s": result["elapsed_s"],
            },
        )
        return result
