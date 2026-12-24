"""Path helpers shared by CLI / server / MCP (portable across OSes)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import List, Optional


def workspace_root() -> str:
    """Repository root: two levels above this package (``<root>/src/wavebridge``)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "web" / "index.html").exists() or (parent / "pyproject.toml").exists():
            return str(parent)
    return str(here.parents[2])


def web_dir() -> str:
    env = os.environ.get("WAVEBRIDGE_WEB_DIR")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    import wavebridge

    # editable/source checkout: <repo>/src/wavebridge → <repo>/web
    pkg_parent = Path(wavebridge.__file__).resolve().parent.parent
    for cand in (pkg_parent / "web", Path(workspace_root()) / "web"):
        if (cand / "index.html").exists():
            return str(cand)
    # wheel install: the web assets are shipped inside the package as
    # ``wavebridge/web_assets`` (see pyproject package-data).
    bundled = Path(wavebridge.__file__).resolve().parent / "web_assets"
    if (bundled / "index.html").exists():
        return str(bundled)
    return os.path.join(workspace_root(), "web")


def to_posix(p: str) -> str:
    return p.replace("\\", "/")


def is_windows() -> bool:
    return os.name == "nt"


def wsl_available() -> bool:
    if not is_windows():
        return False
    try:
        import subprocess

        r = subprocess.run(
            ["wsl.exe", "-e", "bash", "-lc", "uname -s"],
            capture_output=True, timeout=8, text=True, errors="replace",
        )
        return r.returncode == 0 and "Linux" in (r.stdout or "")
    except Exception:
        return False


def win_to_wsl_path(path: str) -> str:
    """Convert ``D:\\a\\b`` → ``/mnt/d/a/b`` (best effort, no subprocess)."""
    p = os.path.abspath(path)
    drive, rest = os.path.splitdrive(p)
    if not drive:
        return p.replace("\\", "/")
    letter = drive[0].lower()
    return f"/mnt/{letter}" + rest.replace("\\", "/")


def wsl_to_win_path(path: str) -> str:
    """Convert ``/mnt/d/a`` → ``D:\\a`` (best effort)."""
    p = path.replace("\\", "/")
    if p.startswith("/mnt/") and len(p) > 6 and p[5].isalpha() and p[6] == "/":
        return f"{p[5].upper()}:\\" + p[7:].replace("/", "\\")
    return p


def rel_to(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path.replace("\\", "/")


def safe_join(root: str, rel: str) -> Optional[str]:
    """Join ``rel`` under ``root``; return None if it escapes the root."""
    if rel is None:
        return None
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or "\x00" in rel:
        return None
    # Windows drive letters / UNC
    if len(rel) >= 2 and rel[1] == ":":
        return None
    target = os.path.abspath(os.path.join(root, rel))
    root_abs = os.path.abspath(root)
    try:
        if os.path.commonpath([root_abs, target]) != root_abs:
            return None
    except ValueError:
        return None
    return target
