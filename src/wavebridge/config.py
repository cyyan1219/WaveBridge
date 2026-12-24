"""Project configuration discovery (``wavebridge.json`` / ``wavebridge.toml``)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SOURCE_EXTS = (".v", ".sv", ".vh", ".svh", ".vams", ".vp")
SRC_EXTS_COMPILE = (".v", ".sv")
CONFIG_NAMES = ("wavebridge.json", "wavebridge.toml")


@dataclass
class ProjectConfig:
    name: str
    project_dir: str
    top: Optional[str] = None
    backend: str = "auto"  # auto | iverilog | verilator | verilator-uvm | script | xsim | irun | vcs | modelsim
    sources: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    defines: List[str] = field(default_factory=list)
    wave: str = "vcd"  # vcd | fst
    timeout: float = 120.0
    uvm: bool = False
    uvm_home: Optional[str] = None
    verilator_flags: List[str] = field(default_factory=list)
    iverilog_flags: List[str] = field(default_factory=list)
    vvp_flags: List[str] = field(default_factory=list)
    runner: Optional[str] = None
    run_id: Optional[str] = None
    config_path: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "project_dir": self.project_dir,
            "top": self.top,
            "backend": self.backend,
            "sources": list(self.sources),
            "include_dirs": list(self.include_dirs),
            "defines": list(self.defines),
            "wave": self.wave,
            "timeout": self.timeout,
            "uvm": self.uvm,
            "uvm_home": self.uvm_home,
            "verilator_flags": list(self.verilator_flags),
            "iverilog_flags": list(self.iverilog_flags),
            "vvp_flags": list(self.vvp_flags),
            "runner": self.runner,
            "run_id": self.run_id,
            "config_path": self.config_path,
        }


class ConfigError(ValueError):
    pass


def _read_config_file(path: str) -> Dict[str, Any]:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except json.JSONDecodeError as e:
            raise ConfigError(f"配置文件不是合法 JSON: {path}（第 {e.lineno} 行第 {e.colno} 列: {e.msg}）")
        except UnicodeDecodeError as e:
            raise ConfigError(f"配置文件不是 UTF-8 编码: {path}（{e}）")
        except OSError as e:
            raise ConfigError(f"无法读取配置文件 {path}: {e}")
    elif ext == ".toml":
        try:
            import tomllib  # Python 3.11+
        except ModuleNotFoundError:  # pragma: no cover - py3.10
            try:
                import tomli as tomllib  # type: ignore
            except ModuleNotFoundError:
                raise ConfigError(
                    "读取 wavebridge.toml 需要 Python 3.11+ 的 tomllib（或安装 tomli）。"
                    "也可以改用 wavebridge.json。"
                )
        try:
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
        except OSError as e:
            raise ConfigError(f"无法读取配置文件 {path}: {e}")
        except Exception as e:  # TOMLDecodeError
            raise ConfigError(f"配置文件不是合法 TOML: {path}（{e}）")
    else:
        raise ConfigError(f"未知配置文件类型: {path}（支持 wavebridge.json / wavebridge.toml）")
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是对象/表。")
    return data


def _discover_sources(project_dir: str) -> List[str]:
    excluded_dirs = {"runs", ".tmp", ".git", "obj_dir", "node_modules", "third_party", "__pycache__", "build", "out"}
    found: List[str] = []
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = sorted(d for d in dirs if d not in excluded_dirs and not d.startswith("."))
        rel_root = os.path.relpath(root, project_dir).replace("\\", "/")
        for f in sorted(files):
            if os.path.splitext(f)[1].lower() in SRC_EXTS_COMPILE:
                rel = f if rel_root == "." else f"{rel_root}/{f}"
                found.append(rel)
    # testbenches last so `-s top` still works regardless of order; stable sort.
    def key(p: str):
        base = os.path.basename(p).lower()
        is_tb = any(k in base for k in ("tb", "test", "top")) or any(
            k in p.lower() for k in ("/tb/", "/test/", "/tests/", "/sim/")
        )
        return (1 if is_tb else 0, p)

    found.sort(key=key)
    return found


def load_project(project_dir: Optional[str] = None) -> ProjectConfig:
    """Load a project from a directory (or a config file path)."""
    from .paths import workspace_root  # local import to avoid cycles

    if project_dir is None:
        project_dir = os.getcwd()
    project_dir = os.path.abspath(project_dir)
    if os.path.isfile(project_dir):
        cfg_path = project_dir
        project_dir = os.path.dirname(cfg_path)
        raw = _read_config_file(cfg_path)
    else:
        if not os.path.isdir(project_dir):
            raise ConfigError(f"项目目录不存在: {project_dir}")
        cfg_path = None
        raw = {}
        for name in CONFIG_NAMES:
            cand = os.path.join(project_dir, name)
            if os.path.exists(cand):
                cfg_path = cand
                raw = _read_config_file(cand)
                break

    def _opt_str(key: str) -> Optional[str]:
        v = raw.get(key)
        if v is None:
            return None
        if not isinstance(v, str):
            raise ConfigError(f"配置项 {key} 必须是字符串，当前为 {type(v).__name__}: {v!r}")
        return v

    def _list(key: str) -> List[str]:
        v = raw.get(key)
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        if not isinstance(v, list) or any(not isinstance(x, str) for x in v):
            raise ConfigError(f"配置项 {key} 必须是字符串或字符串数组")
        return list(v)

    _name_raw = raw.get("name")
    if _name_raw is not None and not isinstance(_name_raw, str):
        raise ConfigError(f"配置项 name 必须是字符串，当前为 {type(_name_raw).__name__}: {_name_raw!r}")
    name = str(_name_raw or os.path.basename(project_dir.rstrip("/\\")) or "project")

    for _flag_key in ("uvm",):
        if raw.get(_flag_key) is not None and not isinstance(raw.get(_flag_key), bool):
            raise ConfigError(f"配置项 {_flag_key} 必须是 true/false")
    for _str_key in ("backend", "wave", "runner", "script", "uvm_home", "run_id", "description"):
        _opt_str(_str_key)

    sources = _list("sources")
    if not sources:
        sources = _discover_sources(project_dir)
    # Validate sources exist (allow globs).
    resolved: List[str] = []
    import glob as _glob

    for pat in sources:
        matches = sorted(_glob.glob(os.path.join(project_dir, pat))) if any(c in pat for c in "*?[") else [os.path.join(project_dir, pat)]
        if not matches or not any(os.path.exists(m) for m in matches):
            raise ConfigError(f"源文件不存在: {pat}（相对于 {project_dir}）")
        for m in matches:
            rel = os.path.relpath(m, project_dir).replace("\\", "/")
            if rel not in resolved:
                resolved.append(rel)

    top = _opt_str("top")
    if top is not None and not top.strip():
        top = None
    if not top:
        # heuristic: first module that looks like a testbench
        for src in resolved:
            try:
                with open(os.path.join(project_dir, src), "r", encoding="utf-8", errors="replace") as fh:
                    import re

                    for m in re.finditer(r"(?m)^\s*module\s+([A-Za-z_][\w$]*)", fh.read()):
                        cand = m.group(1)
                        if cand.lower() in ("tb", "testbench", "test", "top", "sim_top") or cand.lower().endswith("_tb"):
                            top = cand
                            break
            except OSError:
                pass
            if top:
                break

    runner = raw.get("runner") or raw.get("script")
    if not resolved and not runner:
        raise ConfigError(
            f"未找到任何 Verilog/SystemVerilog 源文件: {project_dir}。"
            "请检查目录，或在 wavebridge.json 中用 \"sources\" 显式列出源文件。"
        )

    backend = str(raw.get("backend") or ("verilator-uvm" if raw.get("uvm") else "auto")).lower()
    if raw.get("uvm") and backend == "auto":
        backend = "verilator-uvm"
    # A project may delegate the whole compile/simulate flow to its own
    # portable script (e.g. an existing UVM Makefile wrapper).  The script gets
    # WAVEBRIDGE_RUN_DIR and must leave run.json + sim.log + waveform there.
    if runner:
        backend = "script"
    if backend not in ("auto", "iverilog", "verilator", "verilator-uvm", "script", "xsim", "irun", "vcs", "modelsim"):
        raise ConfigError(
            f"未知 backend: {backend!r}（可选 auto | iverilog | verilator | verilator-uvm | script | xsim | irun | vcs | modelsim）"
        )
    wave = str(raw.get("wave") or "vcd").lower()
    if wave not in ("vcd", "fst"):
        raise ConfigError(f"未知 wave 格式: {wave!r}（可选 vcd | fst）")
    _to = raw.get("timeout")
    if _to is not None and (isinstance(_to, bool) or not isinstance(_to, (int, float))):
        raise ConfigError(f"timeout 必须是数字（秒）: {_to!r}")
    try:
        timeout = float(_to if _to is not None else 120.0)
    except (TypeError, ValueError):
        raise ConfigError(f"timeout 必须是数字（秒）: {raw.get('timeout')!r}")
    if timeout <= 0:
        raise ConfigError(f"timeout 必须 > 0 秒: {timeout}")
    uvm = bool(raw.get("uvm") or backend == "verilator-uvm")
    cfg = ProjectConfig(
        name=name,
        project_dir=project_dir,
        top=top,
        backend=backend,
        sources=resolved,
        include_dirs=_list("include_dirs"),
        defines=_list("defines"),
        wave=wave,
        timeout=timeout,
        uvm=uvm,
        uvm_home=raw.get("uvm_home") or os.environ.get("UVM_HOME"),
        verilator_flags=_list("verilator_flags"),
        iverilog_flags=_list("iverilog_flags"),
        vvp_flags=_list("vvp_flags"),
        runner=str(runner) if runner else None,
        run_id=raw.get("run_id"),
        config_path=cfg_path,
        raw=raw,
    )
    return cfg
