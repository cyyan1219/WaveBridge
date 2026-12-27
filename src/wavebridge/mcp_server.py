"""WaveBridge MCP server — let AI agents run simulations, read logs and
analyse waveforms through the Model Context Protocol.

Run with::

    wavebridge mcp [--run-dir RUN_DIR] [--transport stdio|sse|streamable-http]

Design notes
------------
* **Stateless-friendly**: every tool accepts an explicit ``run`` (run_id, run
  directory or project name) but falls back to a *current run* selected with
  ``open_run``.  The current run is persisted to a small JSON state file so a
  fresh stdio session remembers the last opened run.
* **Compact, structured output**: tools return JSON-serialisable dicts with
  explicit units, both binary strings and decoded numbers, and next-step hints
  so an LLM can iterate without dumping megabytes into the context.
* **Read-mostly**: only ``run_project`` executes user code (HDL simulation).
  ``launch_viewer`` starts a local HTTP server on 127.0.0.1.
* Requires the optional ``mcp`` package (official Python SDK).  The simulation
  and waveform core works without it.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import threading
from typing import Any, Dict, List, Optional

from . import __version__
from .adapters import find_tool, probe_tools
from .config import ConfigError
from .paths import safe_join, workspace_root
from .run import RunError, backend_status, run_project as _run_project_impl
from .session import RunSession, SessionError
from .wave import SignalInfo, WaveData

STATE_DIR = os.path.join(os.path.expanduser("~"), ".wavebridge")
STATE_FILE = os.path.join(STATE_DIR, "mcp_state.json")

# Global server state (single user, local stdio server).
_STATE: Dict[str, Any] = {
    "current_run": None,
    "viewer": None,  # {"server": srv, "url": str, "run_dir": str}
    "sessions": {},  # run_dir -> RunSession
}
_LOCK = threading.RLock()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _load_state_file() -> None:
    try:
        with open(STATE_FILE, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("current_run"):
            _STATE["current_run"] = data["current_run"]
    except Exception:
        pass


def _save_state_file() -> None:
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump({"current_run": _STATE.get("current_run")}, fh)
    except Exception:
        pass


def _list_runs(project_root: Optional[str] = None) -> List[dict]:
    """All run directories under known project roots (newest first)."""
    roots: List[str] = []
    if project_root:
        roots.append(os.path.abspath(project_root))
    env_root = os.environ.get("WAVEBRIDGE_PROJECT_ROOT")
    if env_root:
        roots.append(os.path.abspath(env_root))
    roots.append(os.getcwd())
    # v0.14.3: the frozen release app must not sniff a source checkout (examples/
    # is dev-only debug material).  Only the source install scans the repo.
    if not getattr(sys, "frozen", False):
        ws = workspace_root()
        roots.append(os.path.join(ws, "examples"))
        roots.append(ws)
    seen = set()
    runs: List[dict] = []
    candidates: List[str] = []
    skip_dirs = {".git", ".tmp", "node_modules", "web", "docs", "src", "tests", "tools", "__pycache__", ".venv", "third_party", "_verilator"}

    def scan(base: str, depth: int) -> None:
        if depth < 0 or not os.path.isdir(base):
            return
        if os.path.isfile(os.path.join(base, "run.json")):
            candidates.append(base)
            return
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            return
        for name in entries:
            if name.startswith(".") or name in skip_dirs:
                continue
            d = os.path.join(base, name)
            if os.path.isdir(d):
                scan(d, depth - 1)

    for r in roots:
        if not os.path.isdir(r):
            continue
        if os.path.isfile(os.path.join(r, "run.json")):
            candidates.append(r)
            continue
        # r itself may be a runs/ directory, a project dir, or a folder of
        # projects (examples/, workspace root).  Depth 3 covers
        # examples/<project>/runs/<run_id>/run.json.
        scan(r, 3)
    for d in candidates:
        rd = os.path.abspath(d)
        if rd in seen:
            continue
        seen.add(rd)
        try:
            with open(os.path.join(rd, "run.json"), "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except Exception:
            continue
        runs.append({
            "run_id": data.get("run_id"),
            "project": data.get("project"),
            "status": data.get("status"),
            "summary": data.get("summary"),
            "backend": data.get("backend"),
            "wave_file": data.get("wave_file"),
            "waveform": data.get("waveform"),
            "started_at": data.get("started_at"),
            "duration_s": data.get("duration_s"),
            "run_dir": rd,
            "uvm": data.get("uvm"),
        })
    runs.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    return runs


def _resolve_run(run: Optional[str] = None, required: bool = True) -> Optional[str]:
    """Resolve ``run`` (run_id | run_dir | project) to an absolute run dir."""
    with _LOCK:
        if not run:
            cur = _STATE.get("current_run")
            if cur and os.path.isfile(os.path.join(cur, "run.json")):
                return cur
            runs = _list_runs()
            if runs:
                _STATE["current_run"] = runs[0]["run_dir"]
                _save_state_file()
                return runs[0]["run_dir"]
            if required:
                raise ValueError("还没有任何运行记录。请先调用 run_project 运行一次仿真，或调用 list_runs 查看可用 run。")
            return None
        if os.path.isdir(run) and os.path.isfile(os.path.join(run, "run.json")):
            return os.path.abspath(run)
        if os.path.isdir(run):
            for cand in (os.path.join(run, "run.json"),):
                if os.path.isfile(cand):
                    return os.path.abspath(run)
            rd = os.path.join(run, "runs")
            if os.path.isdir(rd):
                sub = _list_runs(os.path.dirname(rd)) if False else None
                # pick newest under run/runs
                best = None
                for name in os.listdir(rd):
                    d = os.path.join(rd, name)
                    if os.path.isfile(os.path.join(d, "run.json")):
                        m = os.path.getmtime(os.path.join(d, "run.json"))
                        if best is None or m > best[0]:
                            best = (m, d)
                if best:
                    return os.path.abspath(best[1])
        runs = _list_runs()
        for r in runs:
            if r["run_id"] == run or r["project"] == run:
                return r["run_dir"]
        # explicit path even if run.json missing → let session raise a clear error
        p = os.path.abspath(run)
        if os.path.exists(p):
            return p
        if required:
            raise ValueError(f"找不到 run: {run!r}。可用 run 列表见 list_runs。")
        return None


def _session(run: Optional[str] = None) -> RunSession:
    rd = _resolve_run(run)
    assert rd is not None
    try:
        mtime = os.path.getmtime(os.path.join(rd, "run.json"))
    except OSError:
        mtime = 0.0
    with _LOCK:
        s = _STATE["sessions"].get(rd)
        if s is not None and getattr(s, "_run_json_mtime", None) != mtime:
            s = None  # run.json was rewritten (e.g. re-run with same run_id)
        if s is None:
            s = RunSession(rd)
            s._run_json_mtime = mtime
            _STATE["sessions"][rd] = s
        return s


def _get_wave(run: Optional[str] = None):
    s = _session(run)
    if s.wave is None:
        raise ValueError(f"该 run 没有可用波形: {s.wave_error or 'unknown'}。请确认 testbench 中有 $dumpfile/$dumpvars（或 Verilator --trace）。")
    return s, s.wave


def _clean(s: RunSession) -> None:
    """Invalidate cached sessions after a new run (files on disk changed)."""
    with _LOCK:
        _STATE["sessions"].pop(s.run_dir, None)


def _fmt_hex(bits: str, width: int) -> Optional[str]:
    if any(c not in "01" for c in bits):
        return None
    return f"0x{int(bits, 2):0{(width + 3) // 4}x}"


def _fmt_dec(bits: str, width: int) -> Optional[int]:
    if any(c not in "01" for c in bits):
        return None
    return int(bits, 2)


def _slim_signal(s: SignalInfo) -> dict:
    d = {"id": s.id, "path": s.path, "width": s.width, "type": s.var_type}
    if s.src:
        d["src"] = s.src
    return d


def _run_brief(s: RunSession) -> dict:
    r = s.run
    w = s.wave
    out = {
        "run_id": r.get("run_id"),
        "project": r.get("project"),
        "status": r.get("status"),
        "summary": r.get("summary"),
        "backend": r.get("backend"),
        "top": r.get("top"),
        "run_dir": s.run_dir,
        "wave_file": r.get("wave_file"),
        "wave_error": s.wave_error,
        "uvm": r.get("uvm"),
        "duration_s": r.get("duration_s"),
    }
    if w is not None:
        out["wave"] = {
            "timescale": w.timescale.to_dict(),
            "start": w.start_time,
            "end": w.end_time,
            "signal_count": len(w.signals),
        }
    return out


def _parse_ids(w: WaveData, ids: Any) -> tuple:
    """Accept list[str] or comma-separated str; return (resolved_ids, missing)."""
    if ids is None:
        return [], []
    if isinstance(ids, str):
        raw = [x.strip() for x in ids.split(",") if x.strip()]
    else:
        raw = [str(x).strip() for x in ids if str(x).strip()]
    resolved: List[str] = []
    missing: List[str] = []
    for r in raw:
        sid = w.resolve(r)
        if sid:
            if sid not in resolved:
                resolved.append(sid)
        else:
            missing.append(r)
    return resolved, missing


def _suggest(w: WaveData, name: str, limit: int = 8) -> List[str]:
    base = name.split(".")[-1].lower()
    cands = [s.path for s in w.signals if base in s.name.lower() or base in s.path.lower()]
    return cands[:limit]


def _looks_like_signal_arg(w: WaveData, name: str) -> Optional[str]:
    sid = w.resolve(name)
    if sid:
        return sid
    return None


# --------------------------------------------------------------------------
# server factory
# --------------------------------------------------------------------------

def _open_in_gui(run_dir: str) -> dict:
    """v0.19.0: show ``run_dir`` in the single desktop GUI window (no new HTTP port).

    If a desktop window is already running (guictl.read_state), send it a switch
    command; otherwise launch WaveBridge.exe with the run dir.  Returns
    {"ok": True, "mode": "desktop", "reused": bool} or an error dict.
    """
    from . import guictl

    rd = os.path.abspath(run_dir)
    st = guictl.read_state()
    if st:
        guictl.send_open(rd)
        return {"ok": True, "mode": "desktop", "reused": True, "run_dir": rd,
                "pid": st.get("pid"),
                "detail": "the running WaveBridge window switched to this run (same window, no new port)"}
    exe = guictl.desktop_exe()
    if not exe:
        return {"ok": False, "mode": "desktop",
                "error": "no WaveBridge desktop exe found",
                "hint": "pass gui=False for the browser viewer, or set WAVEBRIDGE_EXE"}
    try:
        import subprocess

        subprocess.Popen([exe, rd], cwd=os.path.dirname(exe) or None,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "mode": "desktop", "error": f"failed to start the desktop GUI: {e}"}
    return {"ok": True, "mode": "desktop", "reused": False, "run_dir": rd,
            "detail": "opened the WaveBridge desktop window (single window; no browser port URL)"}


def create_server(default_run_dir: Optional[str] = None):
    try:
        from mcp.server.mcpserver import MCPServer
    except Exception as e:  # pragma: no cover
        raise RuntimeError(
            "MCP 服务器需要官方 Python SDK：`pip install mcp`。"
            f"（导入失败: {e}）"
        )

    _load_state_file()
    if default_run_dir:
        try:
            _STATE["current_run"] = _resolve_run(default_run_dir)
        except Exception:
            pass

    mcp = MCPServer(
        name="wavebridge",
        title="WaveBridge — Verilog/SystemVerilog simulation & waveform MCP",
        description=(
            "Run RTL simulations (Icarus Verilog / Verilator / Verilator+UVM), inspect logs and UVM reports, "
            "query VCD/FST waveforms (values, edges, statistics, transitions), search signals, "
            "map signals to source code, and launch the source-linked web waveform viewer."
        ),
        instructions=(
            "WaveBridge is a local RTL simulation + waveform analysis toolbox. Typical agent workflow:\n"
            "0. ONE-CALL OPEN: `open_project(project_dir=..., run=True|False)` opens sources + top + waveform. viewer=True (default) shows it in the single WaveBridge desktop window (on Windows; no per-call port) — result.viewer.mode == \"desktop\". Pass gui=False for a browser URL (port=0 → free port).\n"
            "1. `list_runs` to see existing runs; or `run_project(project_dir=...)` to simulate.\n"
            "2. `get_run_info` for status/UVM counters; `get_log` / `search_log` for errors.\n"
            "3. `search_signals` or `get_hierarchy` to find signals; `get_signal_source` for RTL location.\n"
            "4. `sample_wave`, `get_edges`, `get_wave_stats`, `find_first`, `get_wave_changes` to analyse timing/value problems.\n"
            "5. `launch_viewer` starts a browser viewer server (new 127.0.0.1 port) and returns its URL — use it only when a browser URL is wanted.\n"
            "Times are integer simulation ticks in the run's timescale (see wave.timescale); use `end` from get_run_info as the default window end.\n"
            "All tools return JSON; prefer narrow time windows / few signals for large waveforms."
        ),
        version=__version__,
    )

    # ------------------------------------------------------------- run tools
    @mcp.tool()
    def list_runs(project_root: Optional[str] = None) -> dict:
        """List available simulation runs (newest first) with status, waveform and UVM summary."""
        runs = _list_runs(project_root)
        return {"ok": True, "count": len(runs), "current_run": _STATE.get("current_run"), "runs": runs}

    @mcp.tool()
    def run_project(
        project_dir: str = ".",
        top: Optional[str] = None,
        backend: Optional[str] = None,
        wave: Optional[str] = None,
        timeout_s: Optional[float] = None,
        run_id: Optional[str] = None,
        uvm_home: Optional[str] = None,
    ) -> dict:
        """Run an RTL simulation project and return a compact run summary.

        project_dir: directory containing wavebridge.json (or plain .v/.sv files + testbench).
        backend: auto | iverilog | verilator | verilator-uvm. wave: vcd | fst. timeout_s: simulation timeout.
        After success, the new run becomes the current run for subsequent tools.
        """
        # Restrict to the workspace by default for safety unless the caller
        # passes an explicit absolute path outside; running simulations is
        # inherently executing local HDL, so treat this as a trusted local tool.
        pdir = os.path.abspath(project_dir)
        if not os.path.isdir(pdir):
            # try relative to workspace / examples
            for base in (workspace_root(), os.path.join(workspace_root(), "examples")):
                cand = os.path.join(base, project_dir)
                if os.path.isdir(cand):
                    pdir = cand
                    break
        try:
            run = _run_project_impl(
                pdir, top=top, backend=backend, wave=wave, timeout=timeout_s,
                run_id=run_id, quiet=True, extra_uvm_home=uvm_home,
            )
        except (RunError, ConfigError) as e:
            return {"ok": False, "error": str(e), "hint": "Run `doctor()` to check available simulators."}
        # A run_id may reuse an existing directory: drop any cached session so
        # subsequent tools read the freshly written run.json/waveform.
        with _LOCK:
            _STATE["sessions"].pop(run["run_dir"], None)
            _STATE["current_run"] = run["run_dir"]
        _save_state_file()
        return {"ok": run["status"] == "passed", "run": run, "next": "get_log / get_run_info / launch_viewer"}

    @mcp.tool()
    def open_run(run: str) -> dict:
        """Select a run (run_id, project directory or run directory) as the current run."""
        rd = _resolve_run(run)
        assert rd is not None
        _STATE["current_run"] = rd
        _save_state_file()
        s = _session(rd)
        return {"ok": True, "current_run": rd, "info": _run_brief(s)}

    @mcp.tool()
    def get_run_info(run: Optional[str] = None) -> dict:
        """Summary of a run: status, exit code, backend, UVM counters, waveform range/timescale, sources, log path."""
        s = _session(run)
        info = _run_brief(s)
        info["ok"] = True
        info["exit_code"] = s.run.get("exit_code")
        info["sources"] = [x.get("path") for x in s.run.get("sources", [])]
        info["log_file"] = os.path.join(s.run_dir, s.run.get("log_file") or "sim.log")
        info["index_engine"] = s.index.engine if s.wave is not None else None
        if s.wave is not None:
            info["wave"]["scopes"] = s.wave.scopes()[:200]
        return info

    # ------------------------------------------------------------- log tools
    @mcp.tool()
    def get_log(
        tail: int = 120,
        grep: Optional[str] = None,
        errors_only: bool = False,
        run: Optional[str] = None,
    ) -> dict:
        """Read the simulation log (compiler + runtime). Returns lines with numbers, UVM summary and error lines.

        tail: number of trailing lines to return. tail=0 returns metadata/summaries only (no lines); tail<0 is rejected.
        """
        s = _session(run)
        tail = int(tail)
        if tail < 0:
            return {"ok": False, "error": "tail must be >= 0 (0 = summary only, no lines)"}
        payload = s.log_payload(tail=tail, grep=grep or "", errors_only=errors_only)
        payload["run_id"] = s.run.get("run_id")
        payload["status"] = s.run.get("status")
        payload["summary"] = s.run.get("summary")
        return payload

    @mcp.tool()
    def search_log(pattern: str, context: int = 2, max_matches: int = 50, run: Optional[str] = None) -> dict:
        """Search the simulation log (case-insensitive literal or regex when wrapped in /.../) with context lines."""
        import re

        context = max(0, min(int(context), 20))
        max_matches = max(1, min(int(max_matches), 500))
        s = _session(run)
        lines = s.log_text(refresh=True).splitlines()
        rx = None
        if len(pattern) >= 2 and pattern.startswith("/") and pattern.endswith("/"):
            try:
                rx = re.compile(pattern[1:-1], re.IGNORECASE)
            except re.error as e:
                return {"ok": False, "error": f"invalid regex: {e}"}
        pl = pattern.lower()
        matches: List[dict] = []
        seen = set()
        for i, ln in enumerate(lines):
            hit = bool(rx.search(ln)) if rx is not None else (pl in ln.lower())
            if not hit:
                continue
            for j in range(max(0, i - context), min(len(lines), i + context + 1)):
                if j not in seen:
                    seen.add(j)
                    matches.append({"n": j + 1, "text": lines[j], "match": j == i})
            if len([m for m in matches if m["match"]]) >= max_matches:
                break
        total_matches = sum(1 for ln in lines if (rx.search(ln) if rx is not None else pl in ln.lower()))
        return {"ok": True, "pattern": pattern, "total_matches": total_matches, "lines": matches[: max_matches * (2 * context + 2)]}

    # ------------------------------------------------------- signal/hierarchy
    @mcp.tool()
    def search_signals(query: str = "", limit: int = 60, run: Optional[str] = None) -> dict:
        """Search waveform signals by path/name substring (case-insensitive). Empty query lists the first signals."""
        s, w = _get_wave(run)
        res = w.search(query or "", limit=max(1, min(int(limit), 500)))
        return {
            "ok": True, "run_id": s.run.get("run_id"), "total": len(w.signals), "count": len(res),
            "signals": [_slim_signal(x) for x in res],
            "timescale": w.timescale.to_dict(), "end": w.end_time,
        }

    @mcp.tool()
    def get_hierarchy(run: Optional[str] = None) -> dict:
        """Return the waveform scope hierarchy with signal counts and names (compact for planning queries)."""
        s, w = _get_wave(run)
        scopes: Dict[str, dict] = {}
        for sig in w.signals:
            parts = sig.scope.split(".") if sig.scope else []
            for i in range(1, len(parts) + 1):
                sc = ".".join(parts[:i])
                scopes.setdefault(sc, {"path": sc, "signals": 0, "children": []})
                if i > 1:
                    parent = ".".join(parts[: i - 1])
                    if sc not in scopes[parent]["children"]:
                        scopes[parent]["children"].append(sc)
            if sig.scope:
                scopes[sig.scope]["signals"] += 1
        out = []
        for sc, d in sorted(scopes.items(), key=lambda kv: kv[0].count(".")):
            names = [x.name for x in w.signals if x.scope == sc][:40]
            out.append({"path": sc, "direct_signals": d["signals"], "children": d["children"], "sample_names": names})
        return {"ok": True, "run_id": s.run.get("run_id"), "scopes": out, "signal_count": len(w.signals)}

    @mcp.tool()
    def get_signal_source(signal: str, run: Optional[str] = None) -> dict:
        """Locate a waveform signal in RTL source (file, line, column) and list its instance paths. Accepts id, full path or unique suffix."""
        s, w = _get_wave(run)
        sid = w.resolve(signal)
        if not sid:
            return {"ok": False, "error": f"signal not found: {signal}", "suggestions": _suggest(w, signal)}
        sig = w.get(sid)
        assert sig is not None
        src = s.index.src_map.get(sig.path)
        toks = []
        if src:
            fi = s.index.file_index(src["file"])
            toks = [t for t in fi["tokens"] if t["line"] == src["line"] and t["text"] == sig.name]
        return {
            "ok": True, "signal": sig.path, "id": sid, "width": sig.width,
            "src": src, "occurrences_in_file": toks[:20],
            "instances": (toks[0].get("instances") if toks else None),
            "hint": "Use get_source(file, line) to read the code around this location.",
        }

    @mcp.tool()
    def get_source(file: str, start_line: int = 1, end_line: int = 400, run: Optional[str] = None) -> dict:
        """Read RTL source code (a line range) of a file from the run's project."""
        s = _session(run)
        p = s.source_path(file)
        if p is None:
            return {
                "ok": False,
                "error": f"source file not found or not allowed: {file}",
                "available": [x.get("path") for x in s.run.get("sources", [])],
            }
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        a = max(1, int(start_line))
        b = min(len(lines), int(end_line))
        return {
            "ok": True, "file": file, "total_lines": len(lines),
            "start_line": a, "end_line": b,
            "text": "\n".join(f"{i:>4}: {lines[i - 1]}" for i in range(a, b + 1)),
        }

    @mcp.tool()
    def get_source_index(file: str, run: Optional[str] = None) -> dict:
        """List signal tokens in a source file with their waveform target ids (source↔waveform mapping)."""
        s = _session(run)
        try:
            data = s.source_index(file)
        except SessionError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "file": data["file"], "engine": data.get("engine"),
                "tokens": [{"line": t["line"], "col": t["col"], "text": t["text"], "kind": t["kind"],
                            "targets": t.get("targets", [])} for t in data["tokens"]]}

    # ------------------------------------------------------------- wave tools
    @mcp.tool()
    def get_wave_changes(
        signals: List[str], start: Optional[int] = None, end: Optional[int] = None,
        max_changes: int = 20000, run: Optional[str] = None,
    ) -> dict:
        """Raw value-change series for selected signals in [start, end]. First entry is the value carried into `start`."""
        s, w = _get_wave(run)
        ids, missing = _parse_ids(w, signals)
        if not ids:
            return {"ok": False, "error": "no valid signals", "missing": missing,
                    "suggestions": {m: _suggest(w, m, 5) for m in missing[:5]}}
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        total = 0
        series: Dict[str, list] = {}
        truncated = False
        w.ensure_store_refs(ids)      # v0.36.0: one merged lazy extraction pass
        for sid in ids:
            ev = w.changes_in(sid, a, b)
            total += len(ev)
            if total > max_changes:
                truncated = True
                break
            series[w.get(sid).path] = ev
        return {
            "ok": True, "run_id": s.run.get("run_id"), "start": a, "end": b,
            "timescale": w.timescale.to_dict(), "series": series,
            "missing": missing, "total_changes": total, "truncated": truncated,
            "hint": "Values are binary strings MSB-first; use sample_wave/stats for decoded numbers."
            if truncated else None,
        }

    @mcp.tool()
    def sample_wave(
        signals: List[str], times: List[int], run: Optional[str] = None,
    ) -> dict:
        """Sample signal values at explicit integer times (ticks). Returns binary strings plus hex/dec when fully known."""
        s, w = _get_wave(run)
        ids, missing = _parse_ids(w, signals)
        if not ids:
            return {"ok": False, "error": "no valid signals", "missing": missing,
                    "suggestions": {m: _suggest(w, m, 5) for m in missing[:5]}}
        ts = [int(t) for t in times][:100000]
        w.ensure_store_refs(ids)      # v0.36.0: one merged lazy extraction pass
        vals = w.sample(ids, ts)
        out: Dict[str, dict] = {}
        for sid, arr in vals.items():
            sig = w.get(sid)
            assert sig is not None
            out[sig.path] = {
                "width": sig.width,
                "bits": arr,
                "hex": [_fmt_hex(v, sig.width) for v in arr],
                "dec": [_fmt_dec(v, sig.width) for v in arr],
            }
        return {"ok": True, "run_id": s.run.get("run_id"), "times": ts,
                "timescale": w.timescale.to_dict(), "values": out, "missing": missing}

    @mcp.tool()
    def get_value_at(signals: List[str], time: int, run: Optional[str] = None) -> dict:
        """Get signal values at one simulation time (tick)."""
        s, w = _get_wave(run)
        ids, missing = _parse_ids(w, signals)
        w.ensure_store_refs(ids)      # v0.36.0: one merged lazy extraction pass
        out = {}
        for sid in ids:
            sig = w.get(sid)
            assert sig is not None
            bits = w.value_at(sid, int(time))
            out[sig.path] = {"bits": bits, "hex": _fmt_hex(bits, sig.width), "dec": _fmt_dec(bits, sig.width), "width": sig.width}
        return {"ok": True, "t": int(time), "timescale": w.timescale.to_dict(), "values": out, "missing": missing}

    @mcp.tool()
    def get_wave_stats(
        signals: Optional[List[str]] = None, start: Optional[int] = None, end: Optional[int] = None,
        run: Optional[str] = None,
    ) -> dict:
        """Per-signal window statistics: transition count, min/max numeric value, has_x, first/last value. Defaults to all signals."""
        s, w = _get_wave(run)
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        if signals:
            ids, missing = _parse_ids(w, signals)
        else:
            ids, missing = [x.id for x in w.signals], []
        w.ensure_store_refs(ids)      # v0.36.0: one merged lazy extraction pass
        stats = {}
        for sid in ids:
            sig = w.get(sid)
            st = w.stats(sid, a, b)
            stats[sig.path] = {
                "width": st["width"], "transitions": st["transitions"], "min": st["min"], "max": st["max"],
                "has_x": st["has_x"], "first": st["first"], "last": st["last"],
            }
        return {"ok": True, "run_id": s.run.get("run_id"), "start": a, "end": b,
                "timescale": w.timescale.to_dict(), "stats": stats, "missing": missing}

    @mcp.tool()
    def get_edges(
        signal: str, start: Optional[int] = None, end: Optional[int] = None,
        kind: str = "any", max_events: int = 500, run: Optional[str] = None,
    ) -> dict:
        """List value transitions of one signal. kind: any | rise | fall (rise/fall match 0->1 / 1->0 on the full width)."""
        if kind not in ("any", "rise", "fall"):
            return {"ok": False, "error": "kind must be one of: any, rise, fall"}
        s, w = _get_wave(run)
        sid = w.resolve(signal)
        if not sid:
            return {"ok": False, "error": f"signal not found: {signal}", "suggestions": _suggest(w, signal)}
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        sig = w.get(sid)
        assert sig is not None
        w.ensure_store_refs([sid])   # v0.36.0: one merged lazy extraction pass
        ev = w.edges(sid, a, b, kind=kind, max_events=max(1, min(int(max_events), 5000)))
        return {"ok": True, "signal": sig.path, "width": sig.width, "start": a, "end": b, "kind": kind,
                "count": len(ev), "edges": ev, "timescale": w.timescale.to_dict()}

    @mcp.tool()
    def find_first(
        signal: str, value: str, start: Optional[int] = None, end: Optional[int] = None,
        run: Optional[str] = None,
    ) -> dict:
        """Find the first time a signal equals `value` (binary like 1010, decimal like 10, or hex like 0x0a) within [start, end]."""
        s, w = _get_wave(run)
        sid = w.resolve(signal)
        if not sid:
            return {"ok": False, "error": f"signal not found: {signal}", "suggestions": _suggest(w, signal)}
        sig = w.get(sid)
        assert sig is not None
        v = value.strip().lower()
        if not v:
            return {"ok": False, "error": "value must not be empty"}
        if v.startswith("0x"):
            try:
                n = int(v, 16)
            except ValueError:
                return {"ok": False, "error": f"invalid hex value: {value}"}
            if n < 0 or n >= (1 << sig.width):
                return {"ok": False, "error": f"value {value} does not fit in {sig.width} bits"}
            target = format(n, f"0{sig.width}b")
        elif set(v) <= set("01xz") and len(v) <= sig.width:
            target = v.rjust(sig.width, "0")
        else:
            # decimal (may be negative for signed interpretation); must fit
            # the signal width after two's complement, no silent truncation.
            try:
                n = int(v, 10)
            except ValueError:
                return {"ok": False, "error": f"cannot parse value: {value} (use binary, 0xHEX or decimal)"}
            if n < -(1 << (sig.width - 1)) or n >= (1 << sig.width):
                return {"ok": False, "error": f"decimal value {value} does not fit in {sig.width} bits"}
            target = format(n & ((1 << sig.width) - 1), f"0{sig.width}b")
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        ev = w.values_in_window(sid, a, b)
        # Find first time the value holds `target` within the window (including carried-in).
        for i, (t, val) in enumerate(ev):
            if val == target and t <= b:
                t_end = ev[i + 1][0] if i + 1 < len(ev) else b
                return {"ok": True, "signal": sig.path, "target_bits": target, "found": True,
                        "t": t, "until": min(t_end, b), "match": True}
        return {"ok": True, "signal": sig.path, "target_bits": target, "found": False}

    @mcp.tool()
    def find_transitions(
        signals: Optional[List[str]] = None, start: Optional[int] = None, end: Optional[int] = None,
        min_transitions: int = 1, limit: int = 60, run: Optional[str] = None,
    ) -> dict:
        """Rank signals by activity inside a window (useful to find clocks, toggling buses, stuck signals)."""
        s, w = _get_wave(run)
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        if signals:
            ids, _missing = _parse_ids(w, signals)
            sigs = [w.get(x) for x in ids]
        else:
            sigs = w.signals
        rows = []
        for sig in sigs:
            if sig is None:
                continue
            ev = w.values_in_window(sig.id, a, b)
            n = sum(1 for k in range(1, len(ev)) if ev[k][0] > a and ev[k][1] != ev[k - 1][1])
            if n >= min_transitions:
                rows.append({"path": sig.path, "width": sig.width, "transitions": n})
        rows.sort(key=lambda d: (-d["transitions"], d["path"]))
        return {"ok": True, "start": a, "end": b, "count": len(rows), "signals": rows[: max(1, min(int(limit), 1000))]}

    @mcp.tool()
    def dump_wave_table(
        signals: List[str], start: Optional[int] = None, end: Optional[int] = None,
        step: Optional[int] = None, max_rows: int = 40, format: str = "hex", run: Optional[str] = None,
    ) -> dict:
        """Sample several signals on a regular time grid and return a compact table (rows).

        format: hex | bin | dec. max_rows: 2..5000. step: positive integer ticks (omit to auto-fit the window).
        """
        if format not in ("hex", "bin", "dec"):
            return {"ok": False, "error": "format must be one of: hex, bin, dec"}
        try:
            max_rows = int(max_rows)
            if step is not None:
                step = int(step)
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_rows and step must be integers"}
        if max_rows < 2:
            return {"ok": False, "error": "max_rows must be >= 2 (need at least start and end samples)"}
        max_rows = min(max_rows, 5000)
        if step is not None and step <= 0:
            return {"ok": False, "error": "step must be a positive integer (ticks)"}
        s, w = _get_wave(run)
        ids, missing = _parse_ids(w, signals)
        if not ids:
            return {"ok": False, "error": "no valid signals", "missing": missing,
                    "suggestions": {m: _suggest(w, m, 5) for m in missing[:5]}}
        a = w.start_time if start is None else int(start)
        b = w.end_time if end is None else int(end)
        if b < a:
            a, b = b, a
        auto_step = step is None
        if auto_step:
            # fit the window into max_rows samples, including both endpoints
            step = max(1, -(-(b - a) // (max_rows - 1))) if b > a else 1
        times = list(range(a, b + 1, step))[:max_rows]
        if auto_step and times and times[-1] < b:
            # keep the final row at the window end (replace the last grid point)
            if len(times) < max_rows:
                times.append(b)
            else:
                times[-1] = b
        times = sorted(set(times))
        w.ensure_store_refs(ids)      # v0.36.0: one merged lazy extraction pass
        vals = w.sample(ids, times)
        cols = [w.get(k).path for k in ids]
        rows = []
        for i, t in enumerate(times):
            row = []
            for k in ids:
                bits = vals[k][i]
                sig = w.get(k)
                if format == "bin":
                    row.append(bits)
                elif format == "dec":
                    row.append(_fmt_dec(bits, sig.width) if sig.width <= 62 else None)
                else:
                    row.append(_fmt_hex(bits, sig.width) or bits)
            rows.append([t] + row)
        return {"ok": True, "start": a, "end": b, "step": step, "format": format,
                "columns": ["t"] + cols, "rows": rows,
                "timescale": w.timescale.to_dict(), "missing": missing}

    @mcp.tool()
    def compare_runs(run_a: str, run_b: str) -> dict:
        """Compare two runs: status, summary, UVM counters, duration, log error lines and waveform size."""
        sa, sb = _session(run_a), _session(run_b)
        def brief(s: RunSession) -> dict:
            r = s.run
            return {
                "run_id": r.get("run_id"), "project": r.get("project"), "status": r.get("status"),
                "summary": r.get("summary"), "backend": r.get("backend"), "exit_code": r.get("exit_code"),
                "duration_s": r.get("duration_s"), "uvm": r.get("uvm"),
                "wave": s.wave.summary() if s.wave is not None else None,
                "errors": s.log_payload(tail=0, errors_only=True)["errors"][:20],
            }
        a, b = brief(sa), brief(sb)
        diffs = []
        for k in ("status", "summary", "backend", "exit_code"):
            if a.get(k) != b.get(k):
                diffs.append({"field": k, "a": a.get(k), "b": b.get(k)})
        if (a.get("uvm") or {}).get("errors") != (b.get("uvm") or {}).get("errors"):
            diffs.append({"field": "uvm.errors", "a": (a.get("uvm") or {}).get("errors"), "b": (b.get("uvm") or {}).get("errors")})
        return {"ok": True, "a": a, "b": b, "differences": diffs, "same_status": a.get("status") == b.get("status")}

    # ---------------------------------------------------------- viewer / env
    @mcp.tool()
    def open_project(
        project_dir: str,
        run: bool = False,
        run_id: Optional[str] = None,
        top: Optional[str] = None,
        backend: Optional[str] = None,
        wave: Optional[str] = None,
        timeout_s: Optional[float] = None,
        viewer: bool = True,
        port: int = 0,
        gui: Optional[bool] = None,
    ) -> dict:
        """One-click open a project: sources + top + waveform, and optionally show it in the GUI.

        This is the short path for an agent: call it once, get back the current run
        (sources, top, waveform range/signal count) and — with viewer=True — the GUI.

        project_dir: a project directory (with wavebridge.json, or with .v/.sv + testbench),
                     or a path to a run directory / filelist / waveform / RTL file.
        run=True runs a fresh simulation first; run=False (default) reuses the latest
        run / existing waveform (or opens a manual project with the sources only).

        viewer=True (default) shows the run in the GUI without taking a new port:
        on Windows the *single* WaveBridge desktop window is used — if it is already
        running it switches to this run (result.viewer = {mode: "desktop", reused: true}),
        otherwise the exe is started.  No browser URL / HTTP server is created by MCP.
        gui=False → start the local browser viewer server instead and return its URL
        (port=0 picks a free port).  gui=True → force the desktop window (error if
        no exe is available).  WAVEBRIDGE_MCP_NO_GUI=1 forces the browser path.
        """
        from . import projects

        pdir = os.path.abspath(project_dir)
        if not os.path.isdir(pdir) and not os.path.exists(pdir):
            for base in (workspace_root(), os.path.join(workspace_root(), "examples"), os.getcwd()):
                cand = os.path.join(base, project_dir)
                if os.path.exists(cand):
                    pdir = os.path.abspath(cand)
                    break
        if not os.path.exists(pdir):
            return {"ok": False, "error": f"project not found: {project_dir}",
                    "hint": "call list_runs() to see existing runs, or pass an absolute project directory"}

        try:
            if run:
                rr = _run_project_impl(pdir, top=top, backend=backend, wave=wave,
                                       timeout=timeout_s, run_id=run_id, quiet=True)
                rd = rr["run_dir"]
                run_status = rr.get("status")
            else:
                from .projects import _UNSET
                res = projects.open_target(
                    pdir,
                    top=(top if top else _UNSET),
                    wave=(wave if wave else _UNSET),
                )
                if not res.get("ok"):
                    return {"ok": False, "error": res.get("error") or "unable to open project"}
                rd = res.get("run_dir")
                if not rd:
                    return {"ok": False, "error": "no run directory could be resolved for this project",
                            "hint": "run the simulation first (run=True) or pass a run directory"}
                run_status = (res.get("run") or {}).get("status")
        except (RunError, ConfigError) as e:
            return {"ok": False, "error": str(e), "hint": "Run `doctor()` to check available simulators."}
        except Exception as e:  # keep the MCP server alive; report the reason
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

        with _LOCK:
            _STATE["sessions"].pop(rd, None)
            _STATE["current_run"] = rd
        _save_state_file()
        try:
            s = _session(rd)
            info = _run_brief(s)
        except Exception as e:
            return {"ok": False, "error": f"opened {rd} but could not read the session: {e}", "run_dir": rd}

        out = {"ok": True, "run_dir": rd, "status": run_status, "info": info,
               "sources": [x.get("path") for x in (s.run.get("sources") or [])],
               "next": "search_signals / get_signal_source / get_source / get_wave_changes / sample_wave"}
        if viewer:
            # v0.19.0: prefer the single desktop window → no per-call HTTP port.
            gui_try = (os.name == "nt") if gui is None else bool(gui)
            if gui_try and not os.environ.get("WAVEBRIDGE_MCP_NO_GUI"):
                g = _open_in_gui(rd)
                out["viewer"] = g
                if g.get("ok") or gui is True:
                    return out
            if gui is True:
                out["viewer"] = {"ok": False, "mode": "desktop",
                                 "error": "desktop GUI is not available on this machine"}
                return out
            from .server import serve_background
            with _LOCK:
                cur = _STATE.get("viewer")
                if cur and cur.get("run_dir") == rd and not cur.get("closed"):
                    out["viewer"] = {"mode": "web", "url": cur["url"], "reused": True}
                else:
                    try:
                        srv, url = serve_background(rd, port=port)
                        _STATE["viewer"] = {"server": srv, "url": url, "run_dir": rd, "closed": False}
                        out["viewer"] = {"mode": "web", "url": url, "reused": False,
                                         "hint": "Open the URL in a browser; the viewer already shows this project's sources and waveform."}
                    except Exception as e:
                        out["viewer"] = {"mode": "web", "error": f"{type(e).__name__}: {e}"}
        return out

    @mcp.tool()
    def launch_viewer(port: int = 0, run: Optional[str] = None) -> dict:
        """Start the WaveBridge web waveform viewer (source ↔ waveform drag & drop) in the background and return its URL.

        port=0 picks a free port on 127.0.0.1. If a viewer for the same run is already running it is reused.
        Open the returned URL in a browser. The server keeps running until the MCP process exits.
        """
        from .server import serve_background

        rd = _resolve_run(run)
        assert rd is not None
        with _LOCK:
            cur = _STATE.get("viewer")
            if cur and cur.get("run_dir") == rd and not cur.get("closed"):
                return {"ok": True, "url": cur["url"], "run_dir": rd, "reused": True}
            srv, url = serve_background(rd, port=port)
            _STATE["viewer"] = {"server": srv, "url": url, "run_dir": rd, "closed": False}
            return {"ok": True, "url": url, "run_dir": rd, "reused": False,
                    "hint": "Open the URL in a browser; drag signals from source/hierarchy into the waveform pane."}

    @mcp.tool()
    def doctor() -> dict:
        """Check toolchain availability: Icarus Verilog, Verilator (native or WSL), GTKWave, FST converters, UVM_HOME."""
        tools = probe_tools()
        return {"ok": True, "wavebridge": __version__, "tools": {k: {"path": v.path, "version": v.version} for k, v in tools.items()},
                "backends": backend_status()}

    return mcp


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="wavebridge mcp", description="WaveBridge MCP server (stdio / HTTP)")
    parser.add_argument("--run-dir", default=os.environ.get("WAVEBRIDGE_RUN_DIR"))
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--project-root", default=os.environ.get("WAVEBRIDGE_PROJECT_ROOT"))
    args = parser.parse_args(argv)

    try:
        import mcp  # noqa: F401
    except Exception:
        print("WaveBridge MCP server requires the 'mcp' Python package: pip install mcp", file=sys.stderr)
        return 2
    if args.project_root:
        os.environ["WAVEBRIDGE_PROJECT_ROOT"] = os.path.abspath(args.project_root)
    server = create_server(args.run_dir)
    if args.transport == "stdio":
        # NEVER write to stdout in stdio mode (it is the protocol channel).
        server.run(transport="stdio")
    else:
        server.run(transport=args.transport, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
