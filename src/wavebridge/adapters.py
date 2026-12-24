"""Format adapters: FST / GHW / FSDB → VCD bridge and external tool discovery.

WaveBridge's native in-memory reader is VCD.  FST (open, fast, compact, used
by Verilator ``--trace-fst`` and Icarus ``-fst``) and GHW are converted to VCD
through the GTKWave command line tools (``fst2vcd`` / ``ghw2vcd``) or the
``fst2vcd`` shipped in ``gtkwave`` packages.  FSDB is Synopsys proprietary:
there is no open-source writer/reader.  If the user has a Synopsys tool
installation providing ``fsdb2vcd`` (or ``fsdbreport``), we invoke it; we never
reverse-engineer the format and we never silently claim to support it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .vcd import VcdError, parse_vcd

WAVE_EXTENSIONS = (".vcd", ".fst", ".ghw", ".fsdb", ".vpd", ".shm", ".wlf")


@dataclass
class ToolInfo:
    name: str
    path: Optional[str]
    version: str = ""
    source: str = ""


def _win_candidates(name: str) -> List[str]:
    exe = name + (".exe" if os.name == "nt" else "")
    cands: List[str] = []
    env_home = os.environ.get("WAVEBRIDGE_TOOLS", "")
    if env_home:
        cands.append(os.path.join(env_home, exe))
        cands.append(os.path.join(env_home, "bin", exe))
    # Desktop bundle: tools shipped next to the executable (WaveBridge.exe →
    # tools/iverilog/bin/iverilog.exe, tools/iverilog/lib/ivl/..., tools/gtkwave/...).
    # This is what makes the all-in-one desktop app work without any user
    # installation for the Icarus backend.
    app_dirs: List[str] = []
    if getattr(sys, "frozen", False):
        app_dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    else:
        app_dirs.append(str(Path(__file__).resolve().parents[2]))  # repo root (dev tree)
    # env override: WaveBridge.exe may set WAVEBRIDGE_BUNDLED_TOOLS at startup
    bundled = os.environ.get("WAVEBRIDGE_BUNDLED_TOOLS", "")
    if bundled:
        app_dirs.insert(0, bundled)
    for app_dir in app_dirs:
        cands += [
            os.path.join(app_dir, "tools", "iverilog", "bin", exe),
            os.path.join(app_dir, "tools", "iverilog", "gtkwave", "bin", exe),
            os.path.join(app_dir, "tools", "gtkwave", "bin", exe),
            os.path.join(app_dir, "tools", "bin", exe),
            os.path.join(app_dir, "tools", exe),
        ]
    here = Path(__file__).resolve()
    # repository-local third_party/tools (optional vendored binaries)
    for parent in list(here.parents)[:5]:
        cands.append(str(parent / "tools" / "bin" / exe))
    if os.name == "nt":
        drive = Path("D:/program/iverilog")
        cands += [
            str(drive / "bin" / exe),
            str(drive / "gtkwave" / "bin" / exe),
            r"C:\iverilog\bin" + "\\" + exe,
            r"C:\iverilog\gtkwave\bin" + "\\" + exe,
            r"C:\Program Files\iverilog\bin" + "\\" + exe,
            r"C:\Program Files\gtkwave\bin" + "\\" + exe,
            r"C:\Program Files (x86)\gtkwave\bin" + "\\" + exe,
            r"C:\msys64\mingw64\bin" + "\\" + exe,
            r"C:\msys64\ucrt64\bin" + "\\" + exe,
        ]
    else:
        cands += [
            "/usr/local/bin/" + name,
            "/opt/homebrew/bin/" + name,
            "/usr/bin/" + name,
            "/usr/local/eda/bin/" + name,
        ]
    # WSL / micromamba toolchain (useful when this Python runs on Windows and
    # a Linux toolchain was installed for the portability demo).
    home = Path.home()
    cands += [
        str(home / ".local/micromamba/envs/eda/bin" / name),
        str(home / ".local/bin" / name),
    ]
    return cands


def find_tool(name: str, extra: Optional[List[str]] = None) -> Optional[str]:
    """Locate an external executable (PATH first, then well-known locations)."""
    env_key = "WAVEBRIDGE_" + name.upper().replace("-", "_")
    if os.environ.get(env_key):
        p = os.environ[env_key]
        if os.path.exists(p):
            return p
    if extra:
        for p in extra:
            if p and os.path.exists(p):
                return p
    # Import from the python-shipped package if it exists (e.g. iverilog wheel
    # or conda env).  Never raise.
    try:
        found = shutil.which(name)
        if found:
            return found
    except Exception:
        pass
    for c in _win_candidates(name):
        if os.path.exists(c):
            return c
    # Also try sibling of the current interpreter (venv / conda env).
    bin_dir = Path(sys.executable).parent
    for suffix in ("", ".exe"):
        p = bin_dir / (name + suffix)
        if p.exists():
            return str(p)
    return None


def tool_version(path: Optional[str], args: Sequence[str] = ("--version",)) -> str:
    if not path:
        return ""
    try:
        r = subprocess.run(
            [path, *args], capture_output=True, timeout=8, text=True,
            encoding="utf-8", errors="replace",
        )
        out = (r.stdout or r.stderr or "").strip().splitlines()
        return out[0].strip() if out else ""
    except Exception:
        return ""


def probe_tools() -> Dict[str, ToolInfo]:
    """Discover the external toolchain.  Never raises."""
    verilator = find_tool("verilator")
    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")
    gtkwave = find_tool("gtkwave")
    fst2vcd = find_tool("fst2vcd")
    vcd2fst = find_tool("vcd2fst")
    # Icarus on Windows ships vvp next to iverilog.
    if iverilog and not vvp:
        cand = os.path.join(os.path.dirname(iverilog), "vvp" + (".exe" if os.name == "nt" else ""))
        if os.path.exists(cand):
            vvp = cand
    tools = {
        "verilator": ToolInfo("verilator", verilator, tool_version(verilator, ("--version",)), "PATH/local"),
        "iverilog": ToolInfo("iverilog", iverilog, tool_version(iverilog, ("-V",)), "PATH/local"),
        "vvp": ToolInfo("vvp", vvp, "", "PATH/local"),
        "gtkwave": ToolInfo("gtkwave", gtkwave, "", "PATH/local"),
        "fst2vcd": ToolInfo("fst2vcd", fst2vcd, "", "PATH/local"),
        "vcd2fst": ToolInfo("vcd2fst", vcd2fst, "", "PATH/local"),
    }
    return tools


# --------------------------------------------------------------------------
# magic-byte format detection (simulators sometimes name FST data "*.vcd",
# e.g. Verilator --trace-fst with a testbench $dumpfile("tb.vcd"))
# --------------------------------------------------------------------------

def detect_wave_format(path: str) -> Optional[str]:
    """Sniff a waveform file's real format from its leading bytes."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return None
    if not head:
        return None
    if head.startswith(b"GHW"):
        return "ghw"
    # FST: little-endian u64 length of the first section; the first 8 bytes
    # are almost always 00..00 01 (an offset/length), followed by "I" + zeros.
    if head[:6] == b"\x00\x00\x00\x00\x00\x00" and head[7:9] in (b"\x01I", b"\x01\x00"):
        return "fst"
    txt = head.lstrip()
    if txt.startswith(b"$"):
        return "vcd"
    # FSDB has no stable public magic; only rely on the extension there.
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in ("fst", "ghw", "fsdb", "vcd"):
        return ext
    return None


# --------------------------------------------------------------------------
# VCD → FST  (for handing a compact, fast waveform to GTKWave / Surfer)
# --------------------------------------------------------------------------

def convert_to_fst(vcd_path: str, fst_path: Optional[str] = None) -> Optional[str]:
    """Convert VCD to FST using GTKWave's ``vcd2fst``.  Returns path or None."""
    vcd2fst = find_tool("vcd2fst")
    if not vcd2fst:
        return None
    if fst_path is None:
        fst_path = os.path.splitext(vcd_path)[0] + ".fst"
    r = subprocess.run([vcd2fst, vcd_path, fst_path], capture_output=True, timeout=180)
    if r.returncode != 0 or not os.path.exists(fst_path):
        return None
    return fst_path


# --------------------------------------------------------------------------
# FST / GHW / FSDB → VCD
# --------------------------------------------------------------------------

def _run_converter(cmd: List[str], timeout: int = 300) -> Tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = (r.stdout or b"") + (r.stderr or b"")
        text = out.decode("utf-8", errors="replace").strip()
        return r.returncode == 0, text[-2000:]
    except FileNotFoundError:
        return False, f"executable not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return False, f"conversion timed out after {timeout}s"
    except Exception as e:  # pragma: no cover - defensive
        return False, str(e)


def to_vcd(path: str, cache_dir: Optional[str] = None, force: bool = False) -> Tuple[str, List[str]]:
    """Ensure ``path`` is readable as VCD.  Returns ``(vcd_path, warnings)``.

    * ``.vcd`` → returned as is.
    * ``.fst`` → ``fst2vcd`` (GTKWave); cached next to the source file or in
      ``cache_dir`` (default: same directory as the waveform, ``<name>.fst.vcd``).
    * ``.ghw`` → ``ghw2vcd`` if available.
    * ``.fsdb`` → external Synopsys ``fsdb2vcd`` if installed; otherwise raise
      ``VcdError`` with an actionable message.
    * anything else → raise ``VcdError`` explaining the supported formats.
    """
    path = os.path.abspath(path)
    warnings: List[str] = []
    if not os.path.exists(path):
        raise VcdError(f"波形文件不存在: {path}")
    ext = os.path.splitext(path)[1].lower()
    detected = detect_wave_format(path)
    # FST/GHW data mislabelled as .vcd is handled using the sniffed format.
    if detected and detected != "vcd":
        ext = "." + detected
    if ext == ".vcd" and detected in (None, "vcd"):
        return path, warnings

    out_dir = cache_dir or os.path.dirname(path)
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    out_vcd = os.path.join(out_dir, base + ".vcd")
    if os.path.abspath(out_vcd) == os.path.abspath(path):
        # Never overwrite the source (e.g. FST data stored with a .vcd name).
        out_vcd = os.path.join(out_dir, base + ".converted.vcd")

    if ext == ".fst":
        tool = find_tool("fst2vcd")
        if not tool:
            raise VcdError(
                "读取 FST 需要 GTKWave 的 fst2vcd。请安装 GTKWave（含 fst2vcd），"
                "或设置环境变量 WAVEBRIDGE_FST2VCD 指向该可执行文件；"
                "也可以先用仿真器直接输出 VCD。"
            )
        if not force and os.path.exists(out_vcd) and os.path.getmtime(out_vcd) >= os.path.getmtime(path) and os.path.getsize(out_vcd) > 0:
            return out_vcd, warnings
        # Note: fst2vcd writes to stdout unless "-o <file>" is given.
        ok, msg = _run_converter([tool, "-o", out_vcd, path])
        if not ok or not os.path.exists(out_vcd):
            raise VcdError(f"fst2vcd 转换失败: {msg}")
        warnings.append(f"FST 已通过 {os.path.basename(tool)} 转换为 VCD 缓存: {out_vcd}")
        return out_vcd, warnings

    if ext == ".ghw":
        tool = find_tool("ghw2vcd")
        if not tool:
            raise VcdError("读取 GHW 需要 GTKWave 的 ghw2vcd（GHDL 安装通常自带）。")
        ok, msg = _run_converter([tool, path, out_vcd])
        if not ok or not os.path.exists(out_vcd):
            raise VcdError(f"ghw2vcd 转换失败: {msg}")
        return out_vcd, warnings

    if ext == ".fsdb":
        tool = find_tool("fsdb2vcd")
        if not tool:
            raise VcdError(
                "FSDB 是 Synopsys 的专有波形格式，目前没有可用的开源解析器。"
                "WaveBridge 不自带 FSDB 读写能力。请安装 Synopsys Verdi 并使用其自带的 "
                "fsdb2vcd（或 fsdbreport）后重试；或让仿真器输出 VCD/FST "
                "（Icarus: $dumpfile; Verilator: --trace / --trace-fst）。"
            )
        ok, msg = _run_converter([tool, path, out_vcd])
        if not ok or not os.path.exists(out_vcd):
            raise VcdError(
                f"fsdb2vcd 转换失败（{msg}）。请确认 Verdi 许可与 fsdb2vcd 可用。"
            )
        warnings.append("FSDB 已通过外部 fsdb2vcd 转换为 VCD 缓存；WaveBridge 本身不解析 FSDB。")
        return out_vcd, warnings

    raise VcdError(
        f"不支持的波形格式 '{ext}'。WaveBridge 原生支持 VCD（以及通过 GTKWave 工具转换的 FST/GHW；"
        "FSDB 需 Synopsys fsdb2vcd）。"
    )


def read_waveform(path: str, max_changes: Optional[int] = None, src_map: Optional[dict] = None):
    """Parse any supported waveform file into a :class:`WaveData`."""
    vcd_path, warnings = to_vcd(path)
    from .wave import WaveData

    wd = WaveData.from_vcd(vcd_path, max_changes=max_changes, src_map=src_map)
    wd.warnings.extend(warnings)
    wd.source_path = os.path.abspath(path)
    return wd


# --------------------------------------------------------------------------
# GTKWave save file (.gtkw) generation
# --------------------------------------------------------------------------

def write_gtkw(wave: "WaveData", ids: List[str], out_path: str, source_vcd: Optional[str] = None) -> str:
    """Write a GTKWave save file for the selected signals.

    GTKWave is an independent GPL-2.0 program; we only generate its documented
    plain-text save format and launch it as an external process.
    """
    from .wave import WaveData  # noqa: F401  (typing only)

    lines: List[str] = []
    if source_vcd:
        lines.append(f"[dumpfile] {os.path.abspath(source_vcd)}")
    # GTKWave uses the VCD declared time unit; compute from timescale.
    try:
        unit_ns = max(1e-15, wave.timescale.fs / 1e6)
        lines.append(f"[timestart] {wave.start_time}")
        lines.append(f"[dumpfile] {os.path.abspath(wave.source_path)}")
        if wave.end_time:
            lines.append(f"[endtime] {wave.end_time}")
    except Exception:
        pass
    # Collect scopes of selected signals for trace flags.
    trace_idx = 0
    for sid in ids:
        s = wave.get(sid)
        if s is None:
            continue
        # "@<idx>" marks trace flags; 28 = hex-ish defaults, keep simple.
        if s.scope:
            lines.append(f"@28")
            lines.append(f"-{s.scope.replace('.', '_') if False else s.scope}")
        lines.append(s.name)
        lines.append(f"@28")
        trace_idx += 1
    # Simpler and more robust: GTKWave accepts fully qualified names.
    lines = []
    lines.append(f"[dumpfile] {os.path.abspath(wave.source_path)}")
    lines.append(f"[timestart] {wave.start_time}")
    for sid in ids:
        s = wave.get(sid)
        if s is None:
            continue
        lines.append("@28")
        lines.append(s.path)
    lines.append("@28")
    lines.append("")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return out_path


def launch_gtkwave(gtkwave: str, wave_path: str, gtkw_path: str) -> Tuple[bool, str]:
    """Spawn GTKWave detached (non-blocking).  Returns (started, message)."""
    try:
        args = [gtkwave, wave_path, gtkw_path]
        if os.name == "nt":
            subprocess.Popen(args, close_fds=True, creationflags=0x00000008)  # DETACHED_PROCESS
        else:
            subprocess.Popen(args, close_fds=True, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "GTKWave 已启动"
    except Exception as e:
        return False, f"无法启动 GTKWave: {e}"
