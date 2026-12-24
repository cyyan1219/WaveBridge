"""v0.19.0 — single-instance desktop GUI control ("no extra port" path).

The desktop window is one long-lived GUI process.  Agents / CLI / MCP tools can
ask that *already running* window to show another run instead of starting a
new HTTP viewer server (each of which used to take its own 127.0.0.1 port).

Two tiny JSON files under ``~/.wavebridge`` are the whole IPC:

* ``gui.json``      written by the running desktop app: ``{"pid", "url", ...}``
* ``gui_open.json`` written by anybody: ``{"seq", "run_dir", "ts", "focus"}``

The desktop app polls ``gui_open.json`` (0.4 s) and calls ``open_run(run_dir)``
when ``seq`` changes.  File writes use a temp file + ``os.replace`` so readers
never see a half-written document.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Optional

STATE_DIR = os.path.join(os.path.expanduser("~"), ".wavebridge")
GUI_STATE = os.path.join(STATE_DIR, "gui.json")
GUI_CMD = os.path.join(STATE_DIR, "gui_open.json")


def pid_alive(pid: Any) -> bool:
    """True when ``pid`` is a live process (Windows-safe; no signal is sent)."""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _read_json(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_json(path: str, data: dict) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def read_state() -> Optional[Dict[str, Any]]:
    """The live desktop GUI's state, or ``None`` when no live GUI is registered."""
    st = _read_json(GUI_STATE)
    if not st:
        return None
    pid = st.get("pid")
    if not pid_alive(pid):
        return None
    return st


def write_state(pid: Optional[int] = None, url: str = "", run_dir: str = "", **extra: Any) -> bool:
    data = {
        "pid": int(pid if pid is not None else os.getpid()),
        "url": url or "",
        "run_dir": run_dir or "",
        "ts": time.time(),
    }
    data.update(extra)
    return _write_json(GUI_STATE, data)


def clear_state(pid: Optional[int] = None) -> None:
    """Remove gui.json if it belongs to ``pid`` (or unconditionally when None)."""
    st = _read_json(GUI_STATE)
    if st is None:
        return
    if pid is not None and int(st.get("pid") or 0) != int(pid):
        return
    try:
        os.remove(GUI_STATE)
    except OSError:
        pass


def read_cmd() -> Optional[Dict[str, Any]]:
    return _read_json(GUI_CMD)


def send_open(run_dir: Optional[str] = None, focus: bool = True) -> int:
    """Ask the running desktop window to switch to ``run_dir`` (None = just focus).

    Returns the new command sequence number (``time.time_ns()`` based).
    """
    seq = time.time_ns()
    _write_json(GUI_CMD, {
        "seq": seq,
        "run_dir": os.path.abspath(run_dir) if run_dir else "",
        "focus": bool(focus),
        "ts": time.time(),
    })
    return seq


def desktop_exe() -> Optional[str]:
    """Locate a WaveBridge desktop exe (env override → repo dist → PATH)."""
    env = os.environ.get("WAVEBRIDGE_EXE")
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    try:
        from .paths import workspace_root

        cand = os.path.join(workspace_root(), "dist", "WaveBridge", "WaveBridge.exe")
        if os.path.isfile(cand):
            return cand
    except Exception:
        pass
    import shutil

    w = shutil.which("WaveBridge.exe") or shutil.which("WaveBridge")
    return w or None
