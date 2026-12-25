"""Format adapters: external waveform formats → VCD bridge + tool discovery.

WaveBridge's native in-memory reader is VCD.  Everything else is converted to
VCD through the vendor/GTKWave command line tools and then parsed by the same
built-in parser:

* ``.vcd`` / ``.vcd.gz`` / ``.vcd.bz2`` / ``.vcd.xz`` — read natively (compressed
  VCD is decompressed into the VCD cache first, v0.26.0)
* ``.fst``  → GTKWave ``fst2vcd``
* ``.ghw``  → GHDL/GTKWave ``ghw2vcd``
* ``.fsdb`` → Synopsys Verdi ``fsdb2vcd``
* ``.vpd``  → Synopsys VCS ``vpd2vcd``            (v0.26.0)
* ``.wlf``  → Questa/ModelSim ``wlf2vcd``          (v0.26.0; ``.wlf.gz`` too)
* ``.shm``  → Cadence Xcelium ``simvisdbutil``     (v0.26.0; directory database)
* ``.vwdb`` → Cadence Verisium Debug ``vwdb2vcd``  (v0.26.0; directory database)

None of the closed formats is reverse-engineered: when the vendor tool is not
installed we raise a VcdError that says which tool is missing and how to point
at it.  ``.wdb`` (Vivado XSim) has no vendor VCD export and is not supported.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .vcd import VcdError, parse_vcd

#: Waveform formats WaveBridge can read (directly or through a converter).
READABLE_FORMATS = ("vcd", "fst", "ghw", "fsdb", "vpd", "wlf", "shm", "vwdb")
#: Directory-shaped waveform databases.
DIR_FORMATS = ("shm", "vwdb")
#: Extension → logical format (compression suffixes are stripped by wave_format).
EXT_TO_FORMAT = {
    ".vcd": "vcd", ".fst": "fst", ".ghw": "ghw", ".fsdb": "fsdb",
    ".vpd": "vpd", ".wlf": "wlf", ".shm": "shm", ".vwdb": "vwdb",
}
COMPRESS_SUFFIXES = (".gz", ".bz2", ".xz")
#: Extensions accepted in project settings / file pickers / CLI open.
WAVE_EXTENSIONS = (
    ".vcd", ".vcd.gz", ".vcd.bz2", ".vcd.xz",
    ".fst", ".ghw", ".fsdb", ".vpd", ".wlf", ".wlf.gz", ".shm", ".vwdb",
)

#: Converter tool per format (None = built-in reader).
FORMAT_TOOL = {
    "vcd": None, "fst": "fst2vcd", "ghw": "ghw2vcd", "fsdb": "fsdb2vcd",
    "vpd": "vpd2vcd", "wlf": "wlf2vcd", "shm": "simvisdbutil", "vwdb": "vwdb2vcd",
}
FORMAT_LABELS = {
    "vcd": "VCD", "fst": "FST", "ghw": "GHW", "fsdb": "FSDB",
    "vpd": "VPD", "wlf": "WLF", "shm": "SHM", "vwdb": "VWDB",
}


def wave_format(path: str) -> Optional[str]:
    """Logical waveform format of a path name (strips ``.gz`` / ``.bz2`` / ``.xz``)."""
    s = str(path or "").replace("\\", "/").rstrip("/").lower()
    base = s.rsplit("/", 1)[-1]
    for suf in COMPRESS_SUFFIXES:
        if base.endswith(suf):
            base = base[: -len(suf)]
            break
    return EXT_TO_FORMAT.get(os.path.splitext(base)[1])


def wave_extension(path: str) -> str:
    """Canonical extension (keeps the compression suffix): ``.vcd.gz`` etc."""
    s = str(path or "").replace("\\", "/").rstrip("/").lower()
    base = s.rsplit("/", 1)[-1]
    ext = os.path.splitext(base)[1]
    for suf in COMPRESS_SUFFIXES:
        if base.endswith(suf):
            inner = os.path.splitext(base[: -len(suf)])[1]
            return inner + suf
    return ext


def is_wave_path(path: str) -> bool:
    """True when the name looks like a waveform WaveBridge can read."""
    return wave_format(path) in READABLE_FORMATS


def is_compressed_wave(path: str) -> bool:
    return (not os.path.isdir(path)) and wave_extension(path).endswith(COMPRESS_SUFFIXES)


def read_support(tools: Optional[Dict[str, "ToolInfo"]] = None) -> List[dict]:
    """Describe every readable format + whether its converter is available."""
    if tools is None:
        tools = probe_tools()
    out: List[dict] = []
    for fmt in READABLE_FORMATS:
        tool = FORMAT_TOOL[fmt]
        if tool is None:
            avail, path = True, ""
        else:
            ti = tools.get(tool)
            path = (ti.path if ti else None) or ""
            avail = bool(path)
        out.append({
            "format": fmt, "label": FORMAT_LABELS[fmt], "tool": tool,
            "available": avail, "path": path,
            "directory": fmt in DIR_FORMATS,
            "extensions": [e for e in WAVE_EXTENSIONS if wave_format("x" + e) == fmt],
        })
    return out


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


#: Env var that directly points at a converter executable.
_TOOL_BIN_ENV = {
    "fsdb2vcd": ("FSDB2VCD_BIN",), "vpd2vcd": ("VPD2VCD_BIN",),
    "wlf2vcd": ("WLF2VCD_BIN",), "simvisdbutil": ("SIMVISDBUTIL_BIN",),
    "vwdb2vcd": ("VWDB2VCD_BIN",), "ghw2vcd": ("GHW2VCD_BIN",),
    "fst2vcd": ("FST2VCD_BIN",), "vcd2fst": ("VCD2FST_BIN",),
}

#: Vendor installation roots (env var → sub-directories holding the tool).
_TOOL_HOMES = {
    "vpd2vcd": [("VCS_HOME", ("bin", "linux64/bin", "win64/bin", "bin/win64")), ("VCS_TARGET_ARCH", ("bin",))],
    "wlf2vcd": [("QUESTA_HOME", ("win64", "bin", "linux_x86_64", "linux64")),
                ("MODELSIM_HOME", ("win64", "bin", "linux_x86_64")),
                ("MODEL_TECH", (".", ".."))],
    "simvisdbutil": [("XCELIUM_HOME", ("tools/bin", "bin")), ("CDS_INST_DIR", ("tools/bin",)),
                     ("XLM_ROOT", ("tools/bin",))],
    "vwdb2vcd": [("XCELIUM_HOME", ("tools/bin", "bin")), ("CDS_INST_DIR", ("tools/bin",)),
                 ("VERISIUM_DEBUG_HOME", ("tools/bin", "bin"))],
    "fsdb2vcd": [("VERDI_HOME", ("bin",)), ("NOVAS_HOME", ("bin",))],
    "ghw2vcd": [("GHDL_PREFIX", ("bin", ".")), ("GHDL_HOME", ("bin",))],
}


def _vendor_tool_candidates(name: str) -> List[str]:
    """Well-known vendor install locations for a converter (VCS/Verdi/Xcelium/Questa)."""
    exe = name + (".exe" if os.name == "nt" else "")
    cands: List[str] = []
    for env_name, rels in _TOOL_HOMES.get(name, ()):
        home = (os.environ.get(env_name) or "").strip().strip('"')
        if not home:
            continue
        for rel in rels:
            cands.append(os.path.normpath(os.path.join(home, rel, exe)))
    return cands


def find_tool(name: str, extra: Optional[List[str]] = None) -> Optional[str]:
    """Locate an external executable (PATH first, then well-known locations)."""
    env_key = "WAVEBRIDGE_" + name.upper().replace("-", "_")
    if os.environ.get(env_key):
        p = os.environ[env_key]
        if os.path.exists(p):
            return p
    for alias in _TOOL_BIN_ENV.get(name, ()):
        p = (os.environ.get(alias) or "").strip().strip('"')
        if p and os.path.exists(p):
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
    for c in _vendor_tool_candidates(name):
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
    # v0.26.0: extra waveform-format converters (vendor CLIs / GHDL)
    ghw2vcd = find_tool("ghw2vcd")
    fsdb2vcd = find_tool("fsdb2vcd")
    vpd2vcd = find_tool("vpd2vcd")
    wlf2vcd = find_tool("wlf2vcd")
    simvisdbutil = find_tool("simvisdbutil")
    vwdb2vcd = find_tool("vwdb2vcd")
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
        "ghw2vcd": ToolInfo("ghw2vcd", ghw2vcd, "", "PATH/local"),
        "fsdb2vcd": ToolInfo("fsdb2vcd", fsdb2vcd, "", "vendor"),
        "vpd2vcd": ToolInfo("vpd2vcd", vpd2vcd, "", "vendor"),
        "wlf2vcd": ToolInfo("wlf2vcd", wlf2vcd, "", "vendor"),
        "simvisdbutil": ToolInfo("simvisdbutil", simvisdbutil, "", "vendor"),
        "vwdb2vcd": ToolInfo("vwdb2vcd", vwdb2vcd, "", "vendor"),
    }
    return tools


# --------------------------------------------------------------------------
# magic-byte format detection (simulators sometimes name FST data "*.vcd",
# e.g. Verilator --trace-fst with a testbench $dumpfile("tb.vcd"))
# --------------------------------------------------------------------------

def _sniff_head(head: bytes) -> Optional[str]:
    if not head:
        return None
    if head.startswith(b"GHW"):
        return "ghw"
    # FST: little-endian u64 length of the first section; the first 8 bytes
    # are almost always 00..00 01 (an offset/length), followed by "I" + zeros.
    if head[:6] == b"\x00\x00\x00\x00\x00\x00" and head[7:9] in (b"\x01I", b"\x01\x00"):
        return "fst"
    if head.lstrip().startswith(b"$"):
        return "vcd"
    return None


def _read_head(path: str, n: int = 64) -> bytes:
    """First bytes of a (possibly gzip/bzip2/xz compressed) waveform."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(n)
    except OSError:
        return b""
    if raw[:2] == b"\x1f\x8b":
        try:
            with gzip.open(path, "rb") as fh:
                return fh.read(n)
        except Exception:
            return b""
    if raw[:3] == b"BZh":
        try:
            with bz2.open(path, "rb") as fh:
                return fh.read(n)
        except Exception:
            return b""
    if raw[:6] == b"\xfd7zXZ\x00":
        try:
            with lzma.open(path, "rb") as fh:
                return fh.read(n)
        except Exception:
            return b""
    return raw


def detect_wave_format(path: str) -> Optional[str]:
    """Sniff a waveform file's real format from its leading bytes.

    Compressed VCD (.gz/.bz2/.xz) is decompressed just far enough to sniff the
    inner text.  FSDB/VPD/WLF have no stable public magic — fall back to the
    extension there.
    """
    if os.path.isdir(path):
        fmt = wave_format(path)
        return fmt if fmt in DIR_FORMATS else None
    head = _read_head(path, 64)
    hit = _sniff_head(head)
    if hit:
        return hit
    ext = wave_extension(path).lstrip(".")
    if ext in ("fst", "ghw", "fsdb", "vpd", "wlf", "vcd"):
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

def _run_converter(cmd: List[str], timeout: int = 300, cwd: Optional[str] = None) -> Tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd)
        out = (r.stdout or b"") + (r.stderr or b"")
        text = out.decode("utf-8", errors="replace").strip()
        return r.returncode == 0, text[-2000:]
    except FileNotFoundError:
        return False, f"executable not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return False, f"conversion timed out after {timeout}s"
    except Exception as e:  # pragma: no cover - defensive
        return False, str(e)


_MISSING_TOOL_MSG = {
    "fst": (
        "读取 FST 需要 GTKWave 的 fst2vcd。请安装 GTKWave（含 fst2vcd），"
        "或设置环境变量 WAVEBRIDGE_FST2VCD 指向该可执行文件；"
        "也可以先用仿真器直接输出 VCD。"
    ),
    "ghw": "读取 GHW 需要 GTKWave / GHDL 的 ghw2vcd（GHDL 安装通常自带；可设置 WAVEBRIDGE_GHW2VCD）。",
    "fsdb": (
        "FSDB 是 Synopsys 的专有波形格式，目前没有可用的开源解析器。"
        "WaveBridge 不自带 FSDB 读写能力。请安装 Synopsys Verdi 并使用其自带的 "
        "fsdb2vcd（或 fsdbreport）后重试；或让仿真器输出 VCD/FST "
        "（Icarus: $dumpfile; Verilator: --trace / --trace-fst）。"
    ),
    "vpd": (
        "读取 VPD 需要 Synopsys VCS 自带的 vpd2vcd（$VCS_HOME/bin 或 PATH），"
        "或设置 WAVEBRIDGE_VPD2VCD / VPD2VCD_BIN 指向它；也可以让仿真器改输出 VCD/FST。"
    ),
    "wlf": (
        "读取 WLF 需要 Questa / ModelSim 自带的 wlf2vcd（$QUESTA_HOME/win64 或 PATH），"
        "或设置 WAVEBRIDGE_WLF2VCD / WLF2VCD_BIN 指向它；也可以让仿真器改输出 VCD/FST。"
    ),
    "shm": (
        "读取 SHM（Cadence Xcelium 波形数据库）需要 Xcelium 自带的 simvisdbutil"
        "（$XCELIUM_HOME/tools/bin 或 PATH），或设置 WAVEBRIDGE_SIMVISDBUTIL / SIMVISDBUTIL_BIN；"
        "也可以让仿真器改输出 VCD/FST。"
    ),
    "vwdb": (
        "读取 VWDB（Cadence Verisium Debug 波形数据库）需要 Xcelium / Verisium Debug 自带的 vwdb2vcd"
        "（$XCELIUM_HOME/tools/bin 或 PATH），或设置 WAVEBRIDGE_VWDB2VCD / VWDB2VCD_BIN；"
        "也可以让仿真器改输出 VCD/FST。"
    ),
}


def _decompress_to(src: str, dst: str) -> None:
    """Decompress a .gz/.bz2/.xz waveform into ``dst`` (atomic enough: tmp + replace)."""
    ext = wave_extension(src)
    tmp = dst + ".wb-tmp"
    try:
        if ext.endswith(".gz"):
            opener = gzip.open
        elif ext.endswith(".bz2"):
            opener = bz2.open
        else:
            opener = lzma.open
        with opener(src, "rb") as fh_in, open(tmp, "wb") as fh_out:
            shutil.copyfileobj(fh_in, fh_out, length=1024 * 1024)
        os.replace(tmp, dst)
    except Exception as exc:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise VcdError(f"解压 {os.path.basename(src)} 失败: {type(exc).__name__}: {exc}")


def _source_mtime(path: str) -> float:
    """mtime of a file, or the newest mtime inside a directory database."""
    try:
        if not os.path.isdir(path):
            return os.path.getmtime(path)
        newest = os.path.getmtime(path)
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(root, f)))
                except OSError:
                    pass
        return newest
    except OSError:
        return 0.0


def _unsupported_message(path: str) -> str:
    ext = wave_extension(path) or "(无扩展名)"
    if ext == ".wdb":
        return (
            "WDB（Vivado XSim 的原生波形数据库）没有官方命令行 VCD 导出工具，"
            "WaveBridge 目前不支持直接读取 .wdb。请在 testbench 里用 $dumpfile(\"wave.vcd\") / "
            "$dumpvars 输出 VCD，或用 xsim 的 VCD 选项重新导出后再打开。"
        )
    return (
        f"不支持的波形格式 '{ext}'。可读取：VCD（.vcd，及 .vcd.gz/.vcd.bz2/.vcd.xz 压缩包）、"
        "FST、GHW、FSDB、VPD、WLF、SHM、VWDB —— 后七种需要本机安装对应转换工具"
        "（fst2vcd / ghw2vcd / fsdb2vcd / vpd2vcd / wlf2vcd / simvisdbutil / vwdb2vcd），"
        "运行 `wavebridge doctor` 可查看可用性。"
    )


def to_vcd(path: str, cache_dir: Optional[str] = None, force: bool = False) -> Tuple[str, List[str]]:
    """Ensure ``path`` is readable as VCD.  Returns ``(vcd_path, warnings)``.

    v0.26.0 readable formats:
      * ``.vcd`` — returned as is; ``.vcd.gz/.bz2/.xz`` is decompressed into the
        VCD cache next to the source and then parsed.
      * ``.fst`` → ``fst2vcd`` (GTKWave); cached next to the source file or in
        ``cache_dir``.
      * ``.ghw`` → ``ghw2vcd``.
      * ``.fsdb`` → Synopsys ``fsdb2vcd``.
      * ``.vpd`` → Synopsys VCS ``vpd2vcd <in> <out>``.
      * ``.wlf`` (also ``.wlf.gz``) → Questa/ModelSim ``wlf2vcd -o <out> <in>``.
      * ``.shm`` (directory) → Cadence ``simvisdbutil <shm> -vcd -output <out> -overwrite``.
      * ``.vwdb`` (directory) → Cadence ``vwdb2vcd -64 -db <db> -o <out>``.
    Anything else raises ``VcdError`` explaining the supported formats.
    """
    path = os.path.abspath(path)
    warnings: List[str] = []
    if not os.path.exists(path):
        raise VcdError(f"波形文件不存在: {path}")
    is_dir = os.path.isdir(path)
    fmt = wave_format(path)
    if fmt is None or fmt not in READABLE_FORMATS:
        # Unknown extension on a plain file: sniff the content.
        sniffed = detect_wave_format(path) if not is_dir else None
        if sniffed in READABLE_FORMATS:
            fmt = sniffed
        else:
            raise VcdError(_unsupported_message(path))
    if is_dir and fmt not in DIR_FORMATS:
        raise VcdError(f"这是一个目录，不是可读取的波形数据库: {path}（只有 .shm / .vwdb 目录格式可以直接打开）")
    if not is_dir and fmt in DIR_FORMATS:
        raise VcdError(f"{FORMAT_LABELS[fmt]} 波形应当是一个目录（.{fmt}）: {path}")

    out_dir = cache_dir or os.path.dirname(path)
    os.makedirs(out_dir, exist_ok=True)
    name = os.path.basename(path.rstrip("\\/"))
    if name.lower().endswith(COMPRESS_SUFFIXES):
        name = os.path.splitext(name)[0]
    base = os.path.splitext(name)[0]

    # ---- compressed single-file waveform: decompress into the cache first ----
    compressed = (not is_dir) and wave_extension(path).endswith(COMPRESS_SUFFIXES)
    if compressed:
        out_wave = os.path.join(out_dir, base + "." + fmt)
        if os.path.abspath(out_wave) == os.path.abspath(path):
            out_wave = os.path.join(out_dir, base + ".converted." + fmt)
        if force or not os.path.exists(out_wave) or os.path.getsize(out_wave) <= 0 \
                or os.path.getmtime(out_wave) < os.path.getmtime(path):
            _decompress_to(path, out_wave)
            note = f"压缩波形已解压: {os.path.basename(path)} → {out_wave}"
        else:
            note = ""
        inner_vcd, inner_warn = to_vcd(out_wave, cache_dir=cache_dir, force=False)
        if note:
            warnings.append(note)
        warnings.extend(inner_warn)
        return inner_vcd, warnings

    # ---- content sniff: FST/GHW data mislabelled as .vcd (existing behaviour) ----
    if not is_dir:
        detected = detect_wave_format(path)
        if detected in ("fst", "ghw") and detected != fmt:
            fmt = detected
    if fmt == "vcd":
        return path, warnings

    out_vcd = os.path.join(out_dir, base + ".vcd")
    if os.path.abspath(out_vcd) == os.path.abspath(path):
        # Never overwrite the source (e.g. FST data stored with a .vcd name).
        out_vcd = os.path.join(out_dir, base + ".converted.vcd")

    # cached conversion next to the source (or in cache_dir) is reused
    if not force and os.path.exists(out_vcd) and os.path.getsize(out_vcd) > 0 \
            and os.path.getmtime(out_vcd) >= _source_mtime(path):
        return out_vcd, warnings

    tool_name = FORMAT_TOOL.get(fmt) or ""
    tool = find_tool(tool_name) if tool_name else None
    if not tool:
        raise VcdError(_MISSING_TOOL_MSG.get(fmt, f"读取 {FORMAT_LABELS.get(fmt, fmt)} 需要外部转换工具 {tool_name}。"))

    timeout = 300
    if fmt == "fst":
        # Note: fst2vcd writes to stdout unless "-o <file>" is given.
        cmd = [tool, "-o", out_vcd, path]
    elif fmt == "ghw":
        cmd = [tool, path, out_vcd]
    elif fmt == "fsdb":
        cmd = [tool, path, out_vcd]
    elif fmt == "vpd":
        cmd = [tool, path, out_vcd]
    elif fmt == "wlf":
        cmd = [tool, "-o", out_vcd, path]
    elif fmt == "shm":
        cmd = [tool, path, "-vcd", "-output", out_vcd, "-overwrite"]
        timeout = 1800
    elif fmt == "vwdb":
        cmd = [tool, "-64", "-db", path, "-o", out_vcd]
        timeout = 1800
    else:  # pragma: no cover - guarded above
        raise VcdError(_unsupported_message(path))

    ok, msg = _run_converter(cmd, timeout=timeout, cwd=out_dir)
    if not ok or not os.path.exists(out_vcd):
        label = os.path.basename(tool)
        if fmt == "fst":
            raise VcdError(f"fst2vcd 转换失败: {msg}")
        if fmt == "ghw":
            raise VcdError(f"ghw2vcd 转换失败: {msg}")
        if fmt == "fsdb":
            raise VcdError(f"fsdb2vcd 转换失败（{msg}）。请确认 Verdi 许可与 fsdb2vcd 可用。")
        raise VcdError(f"{label} 转换 {FORMAT_LABELS.get(fmt, fmt)} → VCD 失败: {msg or '未生成输出文件'}")

    if fmt == "fst":
        warnings.append(f"FST 已通过 {os.path.basename(tool)} 转换为 VCD 缓存: {out_vcd}")
    elif fmt == "fsdb":
        warnings.append("FSDB 已通过外部 fsdb2vcd 转换为 VCD 缓存；WaveBridge 本身不解析 FSDB。")
    elif fmt == "ghw":
        warnings.append(f"GHW 已通过 ghw2vcd 转换为 VCD 缓存: {out_vcd}")
    else:
        warnings.append(f"{FORMAT_LABELS[fmt]} 已通过 {os.path.basename(tool)} 转换为 VCD 缓存: {out_vcd}")
    return out_vcd, warnings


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
