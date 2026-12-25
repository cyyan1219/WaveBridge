"""Simulation runner: Icarus Verilog (native) and Verilator (native or via WSL).

Every run produces a self-contained directory ``<project>/runs/<run_id>/`` with
``run.json`` (machine readable), ``sim.log`` (compile + simulation output) and
a waveform (``wave.vcd`` / ``wave.fst``).  The viewer, CLI, and MCP server all
consume that directory.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

from . import __version__
from .adapters import find_tool, probe_tools, to_vcd
from .config import ProjectConfig, load_project
from .logparse import analyze_log, is_uvm_log, verdict
from .paths import is_windows, win_to_wsl_path, wsl_available

DEFAULT_RUN_TIMEOUT = 120.0
VERILATOR_COMPILE_TIMEOUT = 900.0


class RunError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# backend discovery
# --------------------------------------------------------------------------

def _wsl_verilator_check() -> Tuple[bool, str]:
    if not is_windows():
        return False, ""
    try:
        script = (
            'export PATH="$HOME/.local/micromamba/envs/eda/bin:$PATH"; '
            "command -v verilator && verilator --version"
        )
        r = subprocess.run(
            ["wsl.exe", "-e", "bash", "-lc", script],
            capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace",
        )
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if r.returncode == 0 and "Verilator" in out:
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            return True, lines[-1] if lines else out
    except Exception:
        pass
    return False, ""


def backend_status() -> Dict[str, dict]:
    """Report availability of each simulation backend (never raises)."""
    tools = probe_tools()
    res: Dict[str, dict] = {}
    iv = tools["iverilog"]
    vvp = tools["vvp"]
    res["iverilog"] = {
        "available": bool(iv.path and vvp.path),
        "version": iv.version,
        "path": iv.path,
        "vvp": vvp.path,
        "via": "native",
    }
    vl = tools["verilator"]
    native_ok = bool(vl.path) and not is_windows()
    wsl_ok, wsl_version = (False, "")
    if not native_ok and is_windows():
        wsl_ok, wsl_version = _wsl_verilator_check()
    res["verilator"] = {
        "available": bool(native_ok or wsl_ok),
        "version": vl.version if native_ok else wsl_version,
        "path": vl.path if native_ok else ("wsl:verilator" if wsl_ok else None),
        "via": "native" if native_ok else ("wsl" if wsl_ok else None),
    }
    res["verilator-uvm"] = dict(res["verilator"])
    uv = _find_uvm_home()
    res["verilator-uvm"]["uvm_home"] = uv
    res["verilator-uvm"]["available"] = bool(res["verilator"]["available"] and uv)
    return res


def _find_uvm_home(cfg: Optional[ProjectConfig] = None) -> Optional[str]:
    """Locate a UVM library: env > explicit config > known checkouts."""
    cands: List[str] = []
    for c in (
        (cfg.uvm_home if cfg else None),
        os.environ.get("UVM_HOME"),
    ):
        if c:
            cands.append(c)
    # repository-relative locations
    from .paths import workspace_root

    root = workspace_root()
    home = os.path.expanduser("~")
    cands += [
        os.path.join(root, "third_party", "uvm-verilator"),
        os.path.join(root, "third_party", "uvm-core"),
        os.path.join(root, "examples", "uvm_hello", "third_party", "uvm-verilator"),
        os.path.join(home, "uvm-verilator"),
        os.path.join(home, "uvm-core"),
    ]
    if is_windows():
        # WSL home is not directly readable via the same path; callers that
        # need WSL interpret a leading "@wsl:" marker.
        pass
    for c in cands:
        if c and _looks_like_uvm_home(c):
            return c
    if is_windows():
        ok, path = _wsl_find_uvm_home()
        if ok:
            return path
    return None


def _looks_like_uvm_home(path: str) -> bool:
    if not path or not os.path.isdir(path):
        return False
    # uvm-verilator has uvm_pkg.sv at root and src/; uvm-core has src/uvm_pkg.sv
    for rel in ("uvm_pkg.sv", "src/uvm_pkg.sv", "src/uvm/uvm_pkg.sv"):
        if os.path.exists(os.path.join(path, rel)):
            return True
    return False


def _wsl_find_uvm_home() -> Tuple[bool, str]:
    try:
        script = (
            'for d in "$HOME/uvm-verilator" "$HOME/uvm-core" "$HOME/.local/uvm-verilator" '
            '"/mnt/d/dsh/verilog仿真器/third_party/uvm-verilator"; do '
            'if [ -f "$d/uvm_pkg.sv" ] || [ -f "$d/src/uvm_pkg.sv" ]; then echo "$d"; exit 0; fi; done; exit 1'
        )
        r = subprocess.run(
            ["wsl.exe", "-e", "bash", "-lc", script],
            capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace",
        )
        p = (r.stdout or "").strip().splitlines()
        if r.returncode == 0 and p:
            return True, p[0].strip()
    except Exception:
        pass
    return False, ""


# --------------------------------------------------------------------------
# run id / helpers
# --------------------------------------------------------------------------

def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def make_run_id(project_name: str, runs_dir: str, explicit: Optional[str] = None) -> str:
    if explicit:
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", explicit).strip("-") or "run"
    else:
        ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", project_name).strip("-") or "project"
        base = f"{ts}-{safe}"
    rid = base
    n = 2
    while os.path.exists(os.path.join(runs_dir, rid)):
        rid = f"{base}-{n}"
        n += 1
    return rid


def _write_run_json(run_dir: str, data: dict) -> str:
    path = os.path.join(run_dir, "run.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def _wave_ext(wave: str) -> str:
    return ".fst" if str(wave).lower() == "fst" else ".vcd"


def _decode(data: Optional[bytes]) -> str:
    """Decode simulator output robustly across Windows code pages.

    Simulators write UTF-8 on Linux/macOS and either UTF-8 or the ANSI code
    page (GBK on Chinese Windows) on Windows.  Try UTF-8 strictly first, then
    GBK, then latin-1 so paths in log lines stay readable.
    """
    if not data:
        return ""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _kill_process_tree(pid: int) -> None:
    """Kill a process AND its children (v0.25.0).

    Windows .bat/.cmd wrappers (xvlog.bat, xsim.bat, modelsim, …) spawn the real
    tool as a grandchild; subprocess.run(timeout=…) only kills cmd.exe, so an
    orphaned xsim.exe keeps running forever.  On Windows use taskkill /T; on
    POSIX the child was started in its own process group → killpg.
    """
    try:
        if is_windows():
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(int(pid))],
                           capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
    except Exception:
        try:
            os.kill(int(pid), 9)
        except Exception:
            pass


def _run_capture_tree(cmd: List[str], timeout: float, cwd: str) -> Tuple[int, bytes, bytes, bool]:
    """subprocess.run(capture_output, timeout=…) that kills the whole tree on timeout.

    Returns (returncode, stdout, stderr, timed_out).  On timeout returncode=124
    and whatever output was produced before the kill is returned.
    """
    posix_kw = {}
    if not is_windows():
        posix_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **posix_kw)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or b"", err or b"", False
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            out, err = proc.communicate(timeout=15)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            out, err = b"", b""
        return 124, out or b"", err or b"", True


def _find_wave(run_dir: str, started: float, want_ext: Optional[str] = None) -> Optional[str]:
    """Largest waveform file created by this run (searches nested dirs)."""
    best = None
    best_size = -1
    # v0.26.0: also pick up VPD / WLF / compressed VCD dumps produced by the run
    exts = (".vcd", ".fst", ".ghw", ".fsdb", ".vpd", ".wlf", ".vcd.gz", ".vcd.bz2", ".vcd.xz", ".wlf.gz")
    for root, _dirs, files in os.walk(run_dir):
        # skip build artefacts that might contain unrelated traces
        for f in files:
            low = f.lower()
            if not low.endswith(exts):
                continue
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            if want_ext and not low.endswith(want_ext) and not low.endswith(".vcd"):
                continue
            if st.st_size > best_size:
                best = p
                best_size = st.st_size
    return best


# --------------------------------------------------------------------------
# iverilog backend (native)
# --------------------------------------------------------------------------

def _run_iverilog(cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float) -> dict:
    tools = probe_tools()
    iverilog = tools["iverilog"].path
    vvp = tools["vvp"].path
    if not iverilog or not vvp:
        raise RunError(
            "未找到 Icarus Verilog（iverilog/vvp）。请安装 iverilog 并加入 PATH，"
            "或设置环境变量 WAVEBRIDGE_IVERILOG / WAVEBRIDGE_VVP 指向可执行文件。"
        )
    vvp_file = os.path.join(run_dir, "sim.vvp")
    compile_cmd: List[str] = [iverilog, "-g2012", "-o", vvp_file]
    for inc in cfg.include_dirs:
        compile_cmd += ["-I", os.path.join(cfg.project_dir, inc)]
    for d in cfg.defines:
        compile_cmd += ["-D", d]
    if top:
        compile_cmd += ["-s", top]
    for f in cfg.iverilog_flags:
        compile_cmd.append(f)
    compile_cmd += [os.path.join(cfg.project_dir, s) for s in cfg.sources]
    run_cmd: List[str] = [vvp, vvp_file]
    # Icarus only emits a real FST when vvp gets `-fst`; writing $dumpfile("x.fst")
    # without it silently produces ASCII VCD.  (Verified on Icarus 12.0 / 13.0.)
    if str(wave).lower() == "fst" and "-fst" not in cfg.vvp_flags:
        run_cmd.append("-fst")
    run_cmd += list(cfg.vvp_flags)

    log_path = os.path.join(run_dir, "sim.log")
    t0 = time.time()
    comp = subprocess.run(compile_cmd, capture_output=True, timeout=max(60, timeout), cwd=cfg.project_dir)
    compile_log = _decode(comp.stdout) + _decode(comp.stderr)
    if comp.returncode != 0:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("==== WaveBridge compile (iverilog) ====\n")
            fh.write("$ " + " ".join(compile_cmd) + "\n")
            fh.write(compile_log)
        return {
            "command": compile_cmd, "compile_command": compile_cmd, "run_command": run_cmd,
            "exit_code": comp.returncode, "compile_exit_code": comp.returncode,
            "compile_log": compile_log, "status": "compile_error",
            "duration_s": round(time.time() - t0, 3), "timed_out": False,
        }

    sim_started = time.time()
    timed_out = False
    exit_code = 0
    sim_out = ""
    try:
        sim = subprocess.run(run_cmd, capture_output=True, timeout=timeout, cwd=run_dir)
        exit_code = sim.returncode
        sim_out = _decode(sim.stdout) + _decode(sim.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        out = e.stdout or ""
        err = e.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        sim_out = out + err + f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"

    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile (iverilog) ====\n")
        fh.write("$ " + " ".join(compile_cmd) + "\n")
        if compile_log.strip():
            fh.write(compile_log.rstrip() + "\n")
        fh.write("\n==== WaveBridge simulate (vvp) ====\n")
        fh.write("$ " + " ".join(run_cmd) + "\n")
        fh.write(sim_out)
    return {
        "command": compile_cmd + ["&&"] + run_cmd,
        "compile_command": compile_cmd, "run_command": run_cmd,
        "exit_code": exit_code, "compile_exit_code": 0, "compile_log": compile_log,
        "timed_out": timed_out,
        "duration_s": round(time.time() - t0, 3),
        "sim_duration_s": round(time.time() - sim_started, 3),
    }


# --------------------------------------------------------------------------
# verilator backend (native or WSL)
# --------------------------------------------------------------------------

def _uvm_flags_wsl(uvm_home_wsl: str) -> Tuple[List[str], List[str]]:
    """Flags + source files for building UVM 1.2 (chipsalliance/uvm-verilator).

    Returns ``(verilator_args, uvm_sources)``.  Kept in one place because UVM
    on Verilator needs the library compiled *with* the design.
    """
    args = [
        "--timing",
        "-Wno-fatal",
        "-Wno-WIDTHTRUNC",
        "-Wno-WIDTHEXPAND",
        "-Wno-UNOPTFLAT",
        "-Wno-UNSIGNED",
        "-Wno-CASEINCOMPLETE",
        "-Wno-ASSIGNDLY",
        "-Wno-TIMESCALEMOD",
        "-Wno-MULTIDRIVEN",
        "-Wno-BLKANDNBLK",
        "-Wno-IGNOREDRETURN",
        "-Wno-ENUMVALUE",
        "-Wno-PINMISSING",
        "-Wno-IMPLICITSTATIC",
        "-Wno-CONSTRAINTIGN",
        "-Wno-MISINDENT",
        "-Wno-SYNCASYNCNET",
        "-Wno-INITIALDLY",
        "-Wno-PROCASSINIT",
        "-Wno-DECLFILENAME",
        "-Wno-UNUSEDSIGNAL",
        "-Wno-UNUSEDPARAM",
        "-Wno-VARHIDDEN",
        "-Wno-REALCVT",
        "-Wno-CASTCONST",
        "-Wno-UNUSEDGENVAR",
        "-Wno-ZERODLY",
    ]
    inc = uvm_home_wsl.rstrip("/") + "/"
    args += ["+incdir+" + inc, "+incdir+" + inc + "src/"]
    sources = [inc + "uvm_pkg.sv"]
    return args, sources


def _wsl_script_verilator(
    cfg: ProjectConfig,
    run_dir: str,
    top: Optional[str],
    wave: str,
    timeout: float,
    uvm_home: Optional[str],
    uvm: bool,
) -> str:
    """Build the bash script executed inside WSL to compile+run Verilator."""
    E = win_to_wsl_path(os.path.join(run_dir, "_verilator"))
    q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"
    lines: List[str] = ["#!/bin/bash", "set -u"]
    lines.append('export PATH="$HOME/.local/micromamba/envs/eda/bin:$HOME/.local/bin:$PATH"')
    # The conda-forge Verilator needs lz4 headers/libs from the same env when
    # building the FST backend (--trace-fst).  Harmless for VCD builds.
    lines.append('for d in "$HOME/.local/micromamba/envs/eda" "$HOME/miniconda3" "$HOME/miniforge3" "$HOME/mambaforge"; do '
                 'if [ -d "$d/include" ]; then export CPATH="$d/include:${CPATH:-}"; export LIBRARY_PATH="$d/lib:${LIBRARY_PATH:-}"; export LD_LIBRARY_PATH="$d/lib:${LD_LIBRARY_PATH:-}"; fi; done')
    lines.append('export CPATH="$HOME/.local/micromamba/envs/eda/include:${CPATH:-}"; export LIBRARY_PATH="$HOME/.local/micromamba/envs/eda/lib:${LIBRARY_PATH:-}"; export LD_LIBRARY_PATH="$HOME/.local/micromamba/envs/eda/lib:${LD_LIBRARY_PATH:-}"')
    lines.append("if ! command -v verilator >/dev/null 2>&1; then echo 'WaveBridge: verilator not found in WSL PATH' >&2; exit 127; fi")
    lines.append(f"cd {q(E)} || exit 2")
    obj_dir = "obj_dir"
    mdir = q(obj_dir)
    args: List[str] = ["verilator", "--binary", "--timing", "-Wno-fatal"]
    args += [f"-Mdir {mdir}", "-o simv", "--top-module " + q(top or "tb")]
    if str(wave).lower() == "fst":
        args.append("--trace-fst")
    else:
        args.append("--trace")
    for inc in cfg.include_dirs:
        args.append("+incdir+" + q(win_to_wsl_path(os.path.join(cfg.project_dir, inc))))
    for d in cfg.defines:
        args.append("+define+" + q(d))
    for f in cfg.verilator_flags:
        args.append(q(f))
    uvm_sources: List[str] = []
    if uvm:
        if not uvm_home:
            lines.append("echo 'WaveBridge: UVM_HOME not found; cannot build UVM testbench' >&2; exit 3")
            return "\n".join(lines) + "\n"
        uflags, uvm_sources = _uvm_flags_wsl(uvm_home)
        lines.append(f"export UVM_HOME={q(uvm_home)}")
        args += uflags
    srcs = [q(win_to_wsl_path(os.path.join(cfg.project_dir, s))) for s in cfg.sources]
    args += srcs + [q(s) for s in uvm_sources]
    # compile
    lines.append("echo '==== WaveBridge compile (verilator) ===='")
    lines.append(" ".join(args) + " > compile.log 2>&1")
    lines.append("COMPILE_RC=$?")
    lines.append('if [ "$COMPILE_RC" -ne 0 ]; then cat compile.log; echo "__WAVEBRIDGE_COMPILE_EXIT__=$COMPILE_RC"; exit 0; fi')
    # run
    lines.append("echo '==== WaveBridge simulate (simv) ===='")
    sim_timeout = max(1, int(round(timeout)))
    lines.append(f"timeout -k 5 {sim_timeout} ./{obj_dir}/simv > sim.log 2>&1; SIM_RC=$?")
    lines.append('echo "__WAVEBRIDGE_SIM_EXIT__=$SIM_RC"')
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def _run_verilator_wsl(
    cfg: ProjectConfig,
    run_dir: str,
    top: Optional[str],
    wave: str,
    timeout: float,
    uvm_home: Optional[str],
    uvm: bool,
) -> dict:
    vdir = os.path.join(run_dir, "_verilator")
    os.makedirs(vdir, exist_ok=True)
    script = _wsl_script_verilator(cfg, run_dir, top, wave, timeout, uvm_home, uvm)
    script_win = os.path.join(vdir, "run_in_wsl.sh")
    with open(script_win, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(script)
    t0 = time.time()
    timed_out = False
    compile_rc = 0
    sim_rc = 0
    wsl_out = ""
    try:
        proc = subprocess.run(
            ["wsl.exe", "-e", "bash", win_to_wsl_path(script_win)],
            capture_output=True, timeout=VERILATOR_COMPILE_TIMEOUT + timeout + 30,
            cwd=run_dir,
        )
        wsl_out = _decode(proc.stdout) + _decode(proc.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        wsl_out = ""
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        wsl_out = out + f"\n[WaveBridge] TIMEOUT: Verilator flow exceeded {VERILATOR_COMPILE_TIMEOUT + timeout + 30}s.\n"

    compile_log_path = os.path.join(vdir, "compile.log")
    sim_log_path = os.path.join(vdir, "sim.log")
    compile_log = ""
    sim_log = ""
    if os.path.exists(compile_log_path):
        compile_log = open(compile_log_path, "r", encoding="utf-8", errors="replace").read()
    if os.path.exists(sim_log_path):
        sim_log = open(sim_log_path, "r", encoding="utf-8", errors="replace").read()

    # Sentinel lines printed by the script (may be preceded by compile output).
    m_c = re.search(r"__WAVEBRIDGE_COMPILE_EXIT__=(\d+)", wsl_out)
    m_s = re.search(r"__WAVEBRIDGE_SIM_EXIT__=(\d+)", wsl_out)
    if m_c:
        compile_rc = int(m_c.group(1))
    elif not compile_log and not timed_out:
        compile_rc = 1  # script failed before compiling
    if m_s:
        sim_rc = int(m_s.group(1))
    elif compile_rc == 0 and not timed_out:
        sim_rc = 1

    # Write unified sim.log (compile + simulate), as the viewer/CLI read that.
    log_path = os.path.join(run_dir, "sim.log")
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile (verilator) ====\n")
        fh.write(compile_log.rstrip() + "\n")
        if m_c and compile_rc != 0:
            fh.write(f"\n[WaveBridge] compile failed (exit {compile_rc})\n")
        if compile_rc == 0:
            fh.write("\n==== WaveBridge simulate (simv) ====\n")
            fh.write(sim_log.rstrip() + "\n")
            if m_s and sim_rc != 0 and not timed_out:
                if sim_rc == 124:
                    fh.write(f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n")
                else:
                    fh.write(f"\n[WaveBridge] simulator exited with code {sim_rc}\n")
        if timed_out:
            fh.write("\n[WaveBridge] TIMEOUT: flow exceeded the wall-clock limit.\n")
    if timed_out or sim_rc == 124:
        timed_out = True
        sim_rc = 124

    duration = round(time.time() - t0, 3)
    if compile_rc != 0:
        return {
            "command": ["wsl.exe", "bash", script_win],
            "exit_code": compile_rc, "compile_exit_code": compile_rc,
            "compile_log": compile_log, "status": "compile_error",
            "duration_s": duration, "timed_out": False, "via": "wsl",
        }
    return {
        "command": ["wsl.exe", "bash", script_win],
        "exit_code": sim_rc, "compile_exit_code": 0, "compile_log": compile_log,
        "timed_out": timed_out, "duration_s": duration, "via": "wsl",
    }


def _run_verilator_native(
    cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float,
    uvm_home: Optional[str], uvm: bool,
) -> dict:
    tool = find_tool("verilator")
    if not tool:
        raise RunError("未找到 verilator。")
    vdir = os.path.join(run_dir, "_verilator")
    os.makedirs(vdir, exist_ok=True)
    obj_dir = os.path.join(vdir, "obj_dir")
    os.makedirs(obj_dir, exist_ok=True)
    os.makedirs(obj_dir, exist_ok=True)
    cmd: List[str] = [tool, "--binary", "--timing", "-Wno-fatal", "-Mdir", obj_dir, "-o", "simv",
                      "--top-module", top or "tb"]
    cmd.append("--trace-fst" if str(wave).lower() == "fst" else "--trace")
    for inc in cfg.include_dirs:
        cmd.append("+incdir+" + os.path.join(cfg.project_dir, inc))
    for d in cfg.defines:
        cmd.append("+define+" + d)
    cmd += list(cfg.verilator_flags)
    uvm_sources: List[str] = []
    env = dict(os.environ)
    if uvm:
        if not uvm_home:
            raise RunError("未找到 UVM 库（UVM_HOME）；请设置环境变量 UVM_HOME 或项目配置 uvm_home。")
        uflags, uvm_sources = _uvm_flags_wsl(uvm_home)  # same flags on POSIX
        cmd += [f for f in uflags if not f.startswith("+incdir+")]
        for inc in (uvm_home.rstrip("/") + "/", uvm_home.rstrip("/") + "/src/"):
            cmd.append("+incdir+" + inc)
        env["UVM_HOME"] = uvm_home
    cmd += [os.path.join(cfg.project_dir, s) for s in cfg.sources] + uvm_sources
    t0 = time.time()
    comp = subprocess.run(cmd, capture_output=True, timeout=VERILATOR_COMPILE_TIMEOUT, cwd=vdir, env=env)
    compile_log = _decode(comp.stdout) + _decode(comp.stderr)
    log_path = os.path.join(run_dir, "sim.log")
    if comp.returncode != 0:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("==== WaveBridge compile (verilator) ====\n" + compile_log)
        return {"command": cmd, "exit_code": comp.returncode, "compile_exit_code": comp.returncode,
                "compile_log": compile_log, "status": "compile_error",
                "duration_s": round(time.time() - t0, 3), "timed_out": False}
    simv = os.path.join(obj_dir, "simv")
    timed_out = False
    exit_code = 0
    sim_out = ""
    try:
        sim = subprocess.run([simv], capture_output=True, timeout=timeout, cwd=vdir, env=env)
        exit_code = sim.returncode
        sim_out = _decode(sim.stdout) + _decode(sim.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        sim_out = out + f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile (verilator) ====\n" + compile_log.rstrip() + "\n")
        fh.write("\n==== WaveBridge simulate (simv) ====\n" + sim_out)
    return {"command": cmd + ["&&", simv], "exit_code": exit_code, "compile_exit_code": 0,
            "compile_log": compile_log, "timed_out": timed_out,
            "duration_s": round(time.time() - t0, 3)}


# --------------------------------------------------------------------------
# v0.15.0: vendor simulators chosen in 设置 → 仿真器
#   Vivado XSim (xvlog/xelab/xsim) · Cadence irun/xrun · Synopsys VCS
#   · ModelSim/Questa (vlib/vlog/vsim)
# --------------------------------------------------------------------------

def _tool_argv(exe: str, args: List[str]) -> List[str]:
    """Build argv; Windows .bat/.cmd launchers need cmd.exe /c."""
    if is_windows() and exe.lower().endswith((".bat", ".cmd")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", exe] + list(args)
    return [exe] + list(args)


def _sim_extra(sid: str) -> List[str]:
    try:
        from .simulators import extra_args

        return extra_args(sid)
    except Exception:
        return []


def _missing_sim_error(sid: str, label: str, hint: str) -> RunError:
    return RunError(
        f"未找到 {label}。请打开 仿真 → 仿真器设置…（设置 → 仿真器），"
        f"选择它并填写安装路径（{hint}），或点击「扫描已安装仿真器」。"
    )


def _run_xsim(cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float) -> dict:
    """Vivado XSim: xvlog --sv --work work … → xelab work.<top> -s sim → xsim sim -R."""
    from .simulators import resolve_simulator

    info = resolve_simulator("xsim")
    if not info.get("available"):
        raise _missing_sim_error("xsim", "Vivado XSim（xvlog / xelab / xsim）",
                                 "Vivado 安装目录，例如 D:\\Xilinx\\Vivado\\2024.2 或它下面的 bin 目录")
    roles = info["roles"]
    top = top or "tb"
    files = [os.path.join(cfg.project_dir, s) for s in cfg.sources]
    xvlog_args = ["--sv", "--work", "work"]
    for inc in cfg.include_dirs:
        xvlog_args += ["-i", os.path.join(cfg.project_dir, inc)]
    for d in cfg.defines:
        xvlog_args += ["-d", d]
    xvlog_args += files
    xelab_args = ["work." + top, "-s", "sim", "-debug", "typical"] + _sim_extra("xsim")
    xsim_args = ["sim", "-R"]
    xvlog_cmd = _tool_argv(roles["xvlog"], xvlog_args)
    xelab_cmd = _tool_argv(roles["xelab"], xelab_args)
    xsim_cmd = _tool_argv(roles["xsim"], xsim_args)
    log_path = os.path.join(run_dir, "sim.log")
    t0 = time.time()

    def _fail(stage: str, cmd: List[str], rc: int, out: str) -> dict:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(f"==== WaveBridge compile ({stage}) ====\n$ " + " ".join(cmd) + "\n" + out)
        return {"command": cmd, "compile_command": cmd, "run_command": xsim_cmd,
                "exit_code": rc, "compile_exit_code": rc, "compile_log": out,
                "status": "compile_error", "duration_s": round(time.time() - t0, 3),
                "timed_out": False}

    comp_logs = []
    for stage, cmd in (("xvlog", xvlog_cmd), ("xelab", xelab_cmd)):
        c_rc, c_out, c_err, c_to = _run_capture_tree(cmd, max(60.0, timeout), run_dir)
        out = _decode(c_out) + _decode(c_err)
        if c_to:
            out += f"\n[WaveBridge] TIMEOUT: {stage} exceeded {max(60.0, timeout)}s.\n"
            return _fail(stage, cmd, 124, out)
        comp_logs.append((stage, cmd, out))
        if c_rc != 0:
            return _fail(stage, cmd, c_rc, out)

    timed_out = False
    exit_code = 0
    sim_out = ""
    sim_started = time.time()
    # v0.25.0: xsim.bat → cmd.exe → xsim.exe; kill the whole tree on timeout,
    # otherwise the grandchild xsim.exe survives as an orphan CPU burner.
    rc, s_out, s_err, s_to = _run_capture_tree(xsim_cmd, timeout, run_dir)
    exit_code = rc
    sim_out = _decode(s_out) + _decode(s_err)
    if s_to:
        timed_out = True
        exit_code = 124
        sim_out += f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"

    with open(log_path, "w", encoding="utf-8") as fh:
        for stage, cmd, out in comp_logs:
            fh.write(f"==== WaveBridge compile ({stage}) ====\n$ " + " ".join(cmd) + "\n")
            if out.strip():
                fh.write(out.rstrip() + "\n")
            fh.write("\n")
        fh.write("==== WaveBridge simulate (xsim) ====\n$ " + " ".join(xsim_cmd) + "\n" + sim_out)
    return {
        "command": xvlog_cmd + ["&&"] + xelab_cmd + ["&&"] + xsim_cmd,
        "compile_command": xvlog_cmd, "elab_command": xelab_cmd, "run_command": xsim_cmd,
        "exit_code": exit_code, "compile_exit_code": 0, "compile_log": comp_logs[-1][2],
        "timed_out": timed_out,
        "duration_s": round(time.time() - t0, 3),
        "sim_duration_s": round(time.time() - sim_started, 3),
    }


def _run_irun(cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float) -> dict:
    """Cadence irun / xrun: one-step compile+elab+sim (``-access +rwc`` for VCD)."""
    from .simulators import resolve_simulator

    info = resolve_simulator("irun")
    if not info.get("available"):
        raise _missing_sim_error("irun", "Cadence irun / xrun",
                                 "irun / xrun 可执行文件或它所在的目录，例如 .../tools/bin")
    exe = info["roles"].get("irun") or info["roles"].get("xrun")
    args = ["-64bit", "-sv", "-access", "+rwc", "-top", top or "tb"]
    for inc in cfg.include_dirs:
        args += ["-incdir", os.path.join(cfg.project_dir, inc)]
    for d in cfg.defines:
        args += ["-define", d]
    args += _sim_extra("irun")
    args += [os.path.join(cfg.project_dir, s) for s in cfg.sources]
    cmd = _tool_argv(exe, args)
    log_path = os.path.join(run_dir, "sim.log")
    t0 = time.time()
    timed_out = False
    exit_code = 0
    out = ""
    try:
        cp = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=run_dir)
        exit_code = cp.returncode
        out = _decode(cp.stdout) + _decode(cp.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        out = _decode(e.stdout) + _decode(e.stderr)
        out += f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile+simulate (irun) ====\n$ " + " ".join(cmd) + "\n" + out)
    return {
        "command": cmd, "compile_command": cmd, "run_command": cmd,
        "exit_code": exit_code, "compile_exit_code": 0, "compile_log": out,
        "timed_out": timed_out, "duration_s": round(time.time() - t0, 3),
    }


def _run_vcs(cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float) -> dict:
    """Synopsys VCS: vcs -full64 -sverilog … -o simv → ./simv."""
    from .simulators import resolve_simulator

    info = resolve_simulator("vcs")
    if not info.get("available"):
        raise _missing_sim_error("vcs", "Synopsys VCS", "vcs 可执行文件或它所在的 bin 目录")
    exe = info["roles"]["vcs"]
    simv = os.path.join(run_dir, "simv" + (".exe" if is_windows() else ""))
    args = ["-full64", "-sverilog", "-timescale=1ns/1ps", "-debug_access+all",
            "-top", top or "tb", "-o", simv, "-Mdir=" + os.path.join(run_dir, "csrc")]
    for inc in cfg.include_dirs:
        args.append("+incdir+" + os.path.join(cfg.project_dir, inc))
    for d in cfg.defines:
        args.append("+define+" + d)
    args += _sim_extra("vcs")
    args += [os.path.join(cfg.project_dir, s) for s in cfg.sources]
    comp_cmd = _tool_argv(exe, args)
    sim_cmd = [simv]
    log_path = os.path.join(run_dir, "sim.log")
    t0 = time.time()
    try:
        cp = subprocess.run(comp_cmd, capture_output=True, timeout=max(60.0, timeout), cwd=run_dir)
    except subprocess.TimeoutExpired as e:
        out = _decode(e.stdout) + _decode(e.stderr)
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("==== WaveBridge compile (vcs) ====\n$ " + " ".join(comp_cmd) + "\n" + out)
        return {"command": comp_cmd, "compile_command": comp_cmd, "run_command": sim_cmd,
                "exit_code": 124, "compile_exit_code": 124, "compile_log": out,
                "status": "compile_error", "duration_s": round(time.time() - t0, 3), "timed_out": False}
    comp_log = _decode(cp.stdout) + _decode(cp.stderr)
    if cp.returncode != 0:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write("==== WaveBridge compile (vcs) ====\n$ " + " ".join(comp_cmd) + "\n" + comp_log)
        return {"command": comp_cmd, "compile_command": comp_cmd, "run_command": sim_cmd,
                "exit_code": cp.returncode, "compile_exit_code": cp.returncode,
                "compile_log": comp_log, "status": "compile_error",
                "duration_s": round(time.time() - t0, 3), "timed_out": False}

    timed_out = False
    exit_code = 0
    out = ""
    sim_started = time.time()
    try:
        sp = subprocess.run(sim_cmd, capture_output=True, timeout=timeout, cwd=run_dir)
        exit_code = sp.returncode
        out = _decode(sp.stdout) + _decode(sp.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        out = _decode(e.stdout) + _decode(e.stderr)
        out += f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"
    except FileNotFoundError:
        exit_code = 127
        out = "simv was not produced by VCS compile.\n"
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile (vcs) ====\n$ " + " ".join(comp_cmd) + "\n" + comp_log.rstrip() + "\n")
        fh.write("\n==== WaveBridge simulate (simv) ====\n$ " + " ".join(sim_cmd) + "\n" + out)
    return {
        "command": comp_cmd + ["&&"] + sim_cmd, "compile_command": comp_cmd, "run_command": sim_cmd,
        "exit_code": exit_code, "compile_exit_code": 0, "compile_log": comp_log,
        "timed_out": timed_out, "duration_s": round(time.time() - t0, 3),
        "sim_duration_s": round(time.time() - sim_started, 3),
    }


def _run_modelsim(cfg: ProjectConfig, run_dir: str, top: Optional[str], wave: str, timeout: float) -> dict:
    """ModelSim/Questa batch: vlib work → vlog -sv … → vsim -c -do "run -all; quit -f"."""
    from .simulators import resolve_simulator

    info = resolve_simulator("modelsim")
    if not info.get("available"):
        raise _missing_sim_error("modelsim", "ModelSim / Questa（vlib / vlog / vsim）",
                                 "vsim 与 vlog 可执行文件所在目录，例如 .../win64")
    roles = info["roles"]
    files = [os.path.join(cfg.project_dir, s) for s in cfg.sources]
    vlib_cmd = _tool_argv(roles["vlib"], ["work"])
    vlog_args = ["-work", "work", "-sv"]
    for inc in cfg.include_dirs:
        vlog_args.append("+incdir+" + os.path.join(cfg.project_dir, inc))
    for d in cfg.defines:
        vlog_args.append("+define+" + d)
    vlog_args += files
    vlog_cmd = _tool_argv(roles["vlog"], vlog_args)
    vsim_args = ["-c", "-voptargs=+acc", "-do", "run -all; quit -f", "work." + (top or "tb")] + _sim_extra("modelsim")
    vsim_cmd = _tool_argv(roles["vsim"], vsim_args)
    log_path = os.path.join(run_dir, "sim.log")
    t0 = time.time()

    def _fail(stage, cmd, rc, out):
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(f"==== WaveBridge compile ({stage}) ====\n$ " + " ".join(cmd) + "\n" + out)
        return {"command": cmd, "compile_command": cmd, "run_command": vsim_cmd,
                "exit_code": rc, "compile_exit_code": rc, "compile_log": out,
                "status": "compile_error", "duration_s": round(time.time() - t0, 3), "timed_out": False}

    try:
        subprocess.run(vlib_cmd, capture_output=True, timeout=60, cwd=run_dir)
    except Exception:
        pass
    try:
        cp = subprocess.run(vlog_cmd, capture_output=True, timeout=max(60.0, timeout), cwd=run_dir)
    except subprocess.TimeoutExpired as e:
        out = _decode(e.stdout) + _decode(e.stderr) + f"\n[WaveBridge] TIMEOUT: vlog.\n"
        return _fail("vlog", vlog_cmd, 124, out)
    comp_log = _decode(cp.stdout) + _decode(cp.stderr)
    if cp.returncode != 0:
        return _fail("vlog", vlog_cmd, cp.returncode, comp_log)

    timed_out = False
    exit_code = 0
    out = ""
    sim_started = time.time()
    try:
        sp = subprocess.run(vsim_cmd, capture_output=True, timeout=timeout, cwd=run_dir)
        exit_code = sp.returncode
        out = _decode(sp.stdout) + _decode(sp.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        out = _decode(e.stdout) + _decode(e.stderr)
        out += f"\n[WaveBridge] TIMEOUT: simulation exceeded {timeout}s and was killed.\n"
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("==== WaveBridge compile (vlog) ====\n$ " + " ".join(vlog_cmd) + "\n" + comp_log.rstrip() + "\n")
        fh.write("\n==== WaveBridge simulate (vsim) ====\n$ " + " ".join(vsim_cmd) + "\n" + out)
    return {
        "command": vlog_cmd + ["&&"] + vsim_cmd, "compile_command": vlog_cmd, "run_command": vsim_cmd,
        "exit_code": exit_code, "compile_exit_code": 0, "compile_log": comp_log,
        "timed_out": timed_out, "duration_s": round(time.time() - t0, 3),
        "sim_duration_s": round(time.time() - sim_started, 3),
    }


# --------------------------------------------------------------------------
# script backend: delegate to a project-provided runner (e.g. run.sh)
# --------------------------------------------------------------------------

SCRIPT_TIMEOUT = 900.0


def _run_script(cfg: ProjectConfig, run_dir: str, rid: str, timeout: float) -> dict:
    """Execute ``cfg.runner`` with ``WAVEBRIDGE_RUN_DIR=<run_dir>``.

    The script owns compilation and simulation (e.g. a complex UVM flow with
    its own build cache) and should write ``run.json``, ``sim.log`` and a
    waveform into ``run_dir``.  If it does not write run.json, this function
    synthesises one from sim.log + exit code.
    """
    if not cfg.runner:
        raise RunError("backend=script 需要项目配置里提供 runner（例如 \"runner\": \"run.sh\"）。")
    script = os.path.join(cfg.project_dir, cfg.runner)
    if not os.path.exists(script):
        raise RunError(f"找不到 runner 脚本: {script}")
    env = dict(os.environ)
    t0 = time.time()
    # On Windows, shell runners are expected to target the WSL/Linux toolchain
    # (e.g. Verilator UVM via chipsalliance/uvm-verilator), so always go
    # through wsl.exe with POSIX paths.  On macOS/Linux run them directly.
    use_wsl = is_windows() and script.lower().endswith(".sh")
    if use_wsl:
        env["WAVEBRIDGE_RUN_DIR"] = win_to_wsl_path(run_dir)
        env["WAVEBRIDGE_RUN_ID"] = rid
        env["PYTHONIOENCODING"] = "utf-8"
        # WSL only forwards Windows environment variables listed in WSLENV.
        wsl_env = env.get("WSLENV", "")
        forward = ["WAVEBRIDGE_RUN_DIR", "WAVEBRIDGE_RUN_ID"]
        # Optional knobs a user may set on the Windows side for the runner.
        # Path-valued variables (UVM_HOME, VERILATOR, build dir) are NOT
        # forwarded: Windows paths would be invalid inside WSL; set those in
        # the WSL environment or in the script.
        for k in ("INJECT_BUG", "NUM_RANDOM", "JOBS"):
            if env.get(k):
                forward.append(k)
        for k in forward:
            if k not in wsl_env.split(":"):
                wsl_env = (wsl_env + ":" + k) if wsl_env else k
        env["WSLENV"] = wsl_env
        # Serialise shell runners on this machine: heavyweight flows such as
        # the UVM/Verilator example share a build directory, and two cold
        # builds racing on it can corrupt the PCH/obj_dir.  flock is part of
        # util-linux (present in every mainstream WSL distro).
        script_wsl = win_to_wsl_path(script).replace("'", "'\\''")
        cmd = ["wsl.exe", "-e", "bash", "-c",
               f"flock -w 1800 /tmp/wavebridge_runner.lock bash '{script_wsl}'"]
    else:
        env["WAVEBRIDGE_RUN_DIR"] = run_dir
        env["WAVEBRIDGE_RUN_ID"] = rid
        cmd = [shutil.which("bash") or "bash", script]
    limit = max(60.0, float(timeout or SCRIPT_TIMEOUT))
    timed_out = False
    rc = 0
    out = ""
    try:
        proc = subprocess.run(cmd, cwd=cfg.project_dir, env=env, capture_output=True, timeout=limit)
        rc = proc.returncode
        out = _decode(proc.stdout) + _decode(proc.stderr)
    except subprocess.TimeoutExpired as e:
        timed_out = True
        rc = 124
        out = _decode(e.stdout) + _decode(e.stderr) + f"\n[WaveBridge] TIMEOUT: runner exceeded {limit}s.\n"
    except Exception as e:  # noqa: BLE001
        raise RunError(f"无法执行 runner: {e}")
    with open(os.path.join(run_dir, "_runner.log"), "w", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(cmd) + "\n" + out)
    return {
        "exit_code": rc, "compile_exit_code": 0, "timed_out": timed_out,
        "duration_s": round(time.time() - t0, 3), "via": "script",
        "command": cmd,
    }


# --------------------------------------------------------------------------
# main entry
# --------------------------------------------------------------------------

def run_project(
    project_dir: Optional[str] = None,
    *,
    top: Optional[str] = None,
    backend: Optional[str] = None,
    wave: Optional[str] = None,
    timeout: Optional[float] = None,
    run_id: Optional[str] = None,
    runs_dir: Optional[str] = None,
    quiet: bool = False,
    extra_uvm_home: Optional[str] = None,
) -> dict:
    """Run a project and return the persisted ``run.json`` dict."""
    cfg = load_project(project_dir)
    if top:
        cfg.top = top
    # v0.15.0: simulator precedence
    #   explicit backend argument (CLI --backend iverilog / F6-like callers)  >
    #   simulator chosen in 设置 → 仿真器 (when the argument is auto/None)    >
    #   the project's wavebridge.json backend                               >
    #   auto detection rules.
    _explicit = (str(backend).lower() if backend else None)
    if _explicit and _explicit != "auto":
        cfg.backend = _explicit
    elif backend is None or _explicit == "auto":
        try:
            from .simulators import selected_backend

            _sel = selected_backend()
        except Exception:
            _sel = "auto"
        if _sel and _sel != "auto":
            cfg.backend = _sel
        elif backend:
            cfg.backend = str(backend).lower()
    if wave:
        cfg.wave = wave.lower()
    if timeout is not None:
        cfg.timeout = float(timeout)
    if extra_uvm_home:
        cfg.uvm_home = extra_uvm_home
    uv_flag = cfg.uvm or cfg.backend == "verilator-uvm"
    if cfg.runner:
        cfg.backend = "script"
    if cfg.backend == "auto":
        status = backend_status()
        if uv_flag and status["verilator-uvm"]["available"]:
            cfg.backend = "verilator-uvm"
        elif status["iverilog"]["available"] and not uv_flag:
            cfg.backend = "iverilog"
        elif status["verilator"]["available"]:
            cfg.backend = "verilator-uvm" if uv_flag else "verilator"
        else:
            raise RunError(
                "没有可用的仿真后端：未找到 iverilog，也未找到 verilator（或 WSL 中的 verilator）。"
                "请运行 `wavebridge doctor` 查看工具链状态。"
            )
    if cfg.backend not in ("iverilog", "verilator", "verilator-uvm", "script", "xsim", "irun", "vcs", "modelsim"):
        raise RunError(f"未知 backend: {cfg.backend}（可选 auto | iverilog | verilator | verilator-uvm | script | xsim | irun | vcs | modelsim）")
    if cfg.backend == "verilator-uvm":
        uv_flag = True

    runs_base = runs_dir or os.path.join(cfg.project_dir, "runs")
    os.makedirs(runs_base, exist_ok=True)
    rid = make_run_id(cfg.name, runs_base, run_id or cfg.run_id)
    run_dir = os.path.join(runs_base, rid)
    os.makedirs(run_dir, exist_ok=True)

    started_at = _now_iso()
    t0 = time.time()
    error: Optional[str] = None
    result: dict = {}
    uvm_home = None
    try:
        if cfg.backend == "iverilog":
            result = _run_iverilog(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout)
        elif cfg.backend == "xsim":
            result = _run_xsim(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout)
        elif cfg.backend == "irun":
            result = _run_irun(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout)
        elif cfg.backend == "vcs":
            result = _run_vcs(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout)
        elif cfg.backend == "modelsim":
            result = _run_modelsim(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout)
        elif cfg.backend == "script":
            script_limit = float(cfg.raw.get("script_timeout") or SCRIPT_TIMEOUT)
            result = _run_script(cfg, run_dir, rid, script_limit)
        else:
            st = backend_status()
            uvm_home = _resolve_uvm_home(cfg)
            if uv_flag and not uvm_home:
                raise RunError(
                    "UVM 仿真需要 UVM 库：请设置环境变量 UVM_HOME（指向 chipsalliance/uvm-verilator 或 uvm-core 检出），"
                    "或在项目配置里写 uvm_home。参考 examples/uvm_hello/ 的安装脚本。"
                )
            if cfg.backend == "verilator" and not uv_flag:
                uvm_home = None
            if is_windows() and not find_tool("verilator"):
                if not st["verilator"]["available"]:
                    raise RunError("未找到 verilator（本机及 WSL 均不可用）。")
                result = _run_verilator_wsl(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout, uvm_home, uv_flag)
            else:
                result = _run_verilator_native(cfg, run_dir, cfg.top, cfg.wave, cfg.timeout, uvm_home, uv_flag)
    except RunError as e:
        error = str(e)
        result = {"status": "error", "exit_code": 1, "error": error, "duration_s": round(time.time() - t0, 3)}
    except Exception as e:  # pragma: no cover - defensive
        error = f"{type(e).__name__}: {e}"
        result = {"status": "error", "exit_code": 1, "error": error, "duration_s": round(time.time() - t0, 3)}

    log_path = os.path.join(run_dir, "sim.log")
    if not os.path.exists(log_path):
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(f"==== WaveBridge ====\n{error or 'no simulation output produced'}\n")
    log_text = open(log_path, "r", encoding="utf-8", errors="replace").read()
    analysis = analyze_log(log_text)

    # --- locate waveform --------------------------------------------------
    wave_file: Optional[str] = None
    wave_format: Optional[str] = None
    wave_error: Optional[str] = None
    found = _find_wave(run_dir, t0)
    if found:
        from .adapters import detect_wave_format

        sniffed = detect_wave_format(found) or os.path.splitext(found)[1].lower().lstrip(".")
        ext = "." + sniffed
        canonical = os.path.join(run_dir, "wave" + ext)
        if os.path.abspath(found) != os.path.abspath(canonical):
            try:
                shutil.move(found, canonical)
                found = canonical
            except OSError:
                pass
        wave_file = os.path.basename(found)
        wave_format = ext.lstrip(".")
        # Validate parseability now (cheap for modest traces) so the viewer
        # gets a clear message instead of failing later.
        try:
            from .adapters import read_waveform

            wd = read_waveform(found)
            if wd.end_time == 0 and len(wd.signals) == 0:
                wave_error = "波形文件为空（没有 $dumpvars 或信号）。"
        except Exception as e:  # noqa: BLE001
            wave_error = f"波形文件无法解析: {e}"

    status = result.get("status")
    compile_rc = result.get("compile_exit_code", 0)
    exit_code = int(result.get("exit_code", 1))
    timed_out = bool(result.get("timed_out"))
    if error is not None and status == "error":
        pass
    elif status == "compile_error" or compile_rc not in (0, None):
        status = "compile_error"
    else:
        status, _summary = verdict(exit_code, log_text, cfg.backend, timed_out=timed_out)
        if wave_error and status == "passed":
            # Waveform failure does not change pass/fail verdict, but is
            # surfaced in run.json + doctor output.
            pass

    summary_text = error or result.get("error") or ""
    if not summary_text:
        if status == "compile_error":
            summary_text = "COMPILE ERROR"
        elif status == "timeout":
            summary_text = "TIMEOUT"
        elif status == "failed":
            uvm = analysis["uvm"]
            summary_text = (
                f"UVM FAIL (UVM_ERROR {uvm['errors']}, UVM_FATAL {uvm['fatals']})"
                if uvm["is_uvm"] else f"FAIL (exit code {exit_code})"
            )
        elif status == "passed":
            uvm = analysis["uvm"]
            summary_text = (
                f"UVM PASS (UVM_ERROR 0, UVM_FATAL 0)" if uvm["is_uvm"] else "PASS"
            )
        else:
            summary_text = str(status).upper()

    run = {
        "schema": 1,
        "run_id": rid,
        "project": cfg.name,
        "project_dir": cfg.project_dir,
        "run_dir": run_dir,
        "top": cfg.top,
        "backend": cfg.backend,
        "via": result.get("via", "native"),
        "waveform": wave_format,
        "wave_file": wave_file,
        "wave_error": wave_error,
        "log_file": "sim.log",
        "sources": [
            {"path": s, "language": "systemverilog" if s.lower().endswith((".sv", ".svh")) else "verilog"}
            for s in cfg.sources
        ],
        "uvm": {
            "is_uvm": analysis["uvm"]["is_uvm"],
            "tests": analysis["uvm"]["tests"],
            "errors": analysis["uvm"]["errors"],
            "fatals": analysis["uvm"]["fatals"],
            "warnings": analysis["uvm"]["warnings"],
            "infos": analysis["uvm"]["infos"],
        },
        "exit_code": exit_code,
        "status": status,
        "summary": summary_text,
        "error": error,
        "command": result.get("command"),
        "compile_command": result.get("compile_command"),
        "run_command": result.get("run_command"),
        "uvm_home": uvm_home,
        "started_at": started_at,
        "finished_at": _now_iso(),
        "duration_s": round(time.time() - t0, 3),
        "wavebridge_version": __version__,
    }
    # For the script backend the runner may have written its own run.json with
    # rich extra metadata (UV / seed / build cache / waveform checks).  Keep
    # those extensions while our canonical fields stay authoritative.
    if cfg.backend == "script":
        rj = os.path.join(run_dir, "run.json")
        try:
            if os.path.exists(rj):
                with open(rj, "r", encoding="utf-8-sig") as fh:
                    ext = json.load(fh)
                if isinstance(ext, dict):
                    canonical = set(run.keys())
                    for k, v in ext.items():
                        if k not in canonical and k not in ("run_dir", "project_dir"):
                            run[k] = v
                    # The runner script knows its flow best (e.g. UVM_ERROR>0
                    # with exit 0, or compile_error with exit 3), so trust its
                    # explicit status when present.
                    if ext.get("status") in ("passed", "failed", "compile_error", "timeout", "error"):
                        if ext.get("status") != run["status"]:
                            run["verdict_by_wavebridge"] = run["status"]
                        run["status"] = ext["status"]
                        ours = run.get("summary") or ""
                        generic = ("PASS", "FAIL", "PASSED", "FAILED", "COMPILE ERROR", "TIMEOUT", "ERROR")
                        if ext.get("summary") and (not ours or ours in generic):
                            run["summary"] = ext["summary"]
                    if not run.get("uvm_home") and isinstance(ext.get("uvm_library"), dict):
                        run["uvm_home"] = ext["uvm_library"].get("home") or ext.get("uvm_home")
        except Exception:
            pass

    _write_run_json(run_dir, run)
    if not quiet:
        print(f"[WaveBridge] {cfg.name} → {run['status'].upper()}  ({run['summary']})")
        print(f"[WaveBridge] run dir: {run_dir}")
        if wave_file:
            print(f"[WaveBridge] waveform: {wave_file}  log: sim.log")
        elif wave_error:
            print(f"[WaveBridge] waveform warning: {wave_error}")
    return run


def _resolve_uvm_home(cfg: ProjectConfig) -> Optional[str]:
    if cfg.uvm_home:
        if cfg.uvm_home.startswith("@wsl:"):
            return cfg.uvm_home[len("@wsl:"):]
        # On Windows with WSL-based Verilator, a Windows path must be converted;
        # a POSIX path (e.g. /home/cyyan/uvm-verilator) is used as-is in WSL.
        if is_windows() and not find_tool("verilator"):
            p = cfg.uvm_home
            if len(p) >= 2 and p[1] == ":":
                return win_to_wsl_path(p)
            if p.startswith("/") or p.startswith("~"):
                return p
            return win_to_wsl_path(p)
        return cfg.uvm_home
    found = _find_uvm_home(cfg)
    if not found:
        return None
    if is_windows() and not find_tool("verilator") and len(found) >= 2 and found[1] == ":":
        return win_to_wsl_path(found)
    return found
