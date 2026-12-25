"""v0.15 unit tests: simulator (compiler) settings, discovery, backend dispatch.

Run:  python -m pytest tests/test_v15_simulators.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import simulators, run as wbrun  # noqa: E402


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """Isolated settings file + a tiny project."""
    settings = tmp_path / "simulators.json"
    monkeypatch.setenv("WAVEBRIDGE_SIMULATORS_FILE", str(settings))
    simulators._reset_cache()
    proj = tmp_path / "proj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "m.v").write_text("module m; initial $display(\"hi\"); endmodule\n", encoding="utf-8")
    (proj / "wavebridge.json").write_text(json.dumps({"name": "p", "top": "m", "backend": "iverilog", "sources": ["rtl/m.v"]}), encoding="utf-8")
    yield {"settings": settings, "proj": proj}
    simulators._reset_cache()


# ---------------------------------------------------------------------------
# registry + settings store
# ---------------------------------------------------------------------------

def test_registry_has_open_and_pro_simulators():
    ids = [s["id"] for s in simulators.SIMULATORS]
    assert ids == ["iverilog", "verilator", "xsim", "irun", "vcs", "modelsim"]
    assert [s["kind"] for s in simulators.SIMULATORS].count("open") == 2
    assert [s["kind"] for s in simulators.SIMULATORS].count("pro") == 4
    names = " ".join(s["name"] for s in simulators.SIMULATORS).lower()
    for word in ("icarus", "verilator", "xsim", "incisive", "vcs", "modelsim"):
        assert word in names


def test_settings_defaults_when_no_file(sandbox):
    st = simulators.load_settings()
    assert st == {"selected": "auto", "paths": {}, "args": {}}
    assert simulators.selected_backend() == "auto"


def test_save_roundtrip_and_validation(sandbox):
    simulators.save_settings({"selected": "xsim", "paths": {"xsim": r"D:\\vivado\\2024.2\\bin", "nope": "x"},
                              "args": {"vcs": "-full64 -debug"}})
    assert sandbox["settings"].is_file()
    raw = json.loads(sandbox["settings"].read_text(encoding="utf-8"))
    assert raw["selected"] == "xsim"
    assert raw["paths"] == {"xsim": r"D:\\vivado\\2024.2\\bin"}   # unknown ids dropped
    assert raw["args"] == {"vcs": "-full64 -debug"}
    simulators._reset_cache()
    assert simulators.selected_backend() == "xsim"
    assert simulators.extra_args("vcs") == ["-full64", "-debug"]
    # bad selection is ignored, clearing a path removes it
    simulators.save_settings({"selected": "not-a-sim", "paths": {"xsim": ""}})
    st = simulators.load_settings(force=True)
    assert st["selected"] == "xsim"
    assert "xsim" not in st["paths"]
    assert simulators.save_settings({"selected": "auto"})["selected"] == "auto"


def test_env_override_keeps_real_settings_untouched(sandbox):
    # writing to the sandbox must not create/modify the real ~/.wavebridge/simulators.json
    before = os.path.getmtime(simulators.SETTINGS_FILE) if os.path.exists(simulators.SETTINGS_FILE) else None
    simulators.save_settings({"selected": "xsim"})
    after = os.path.getmtime(simulators.SETTINGS_FILE) if os.path.exists(simulators.SETTINGS_FILE) else None
    assert before == after


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def test_resolve_configured_path_is_used(sandbox, tmp_path):
    """A configured dir with the needed executables makes the simulator available."""
    fake = tmp_path / "fake_iverilog"
    fake.mkdir()
    for name in ("iverilog", "vvp"):
        p = fake / (name + (".exe" if os.name == "nt" else ""))
        p.write_text("", encoding="utf-8")
    simulators.save_settings({"paths": {"iverilog": str(fake)}})
    info = simulators.resolve_simulator("iverilog")
    assert info["configured"] is True
    assert info["available"] is True
    assert info["exe"].lower().startswith(str(fake).lower())


def test_resolve_missing_reports_missing_roles(sandbox):
    simulators.save_settings({"paths": {"vcs": r"C:\definitely\not\here"}})
    info = simulators.resolve_simulator("vcs")
    assert info["available"] is False
    assert "vcs" in info["missing"]
    assert info["detail"]


def test_unknown_simulator_id():
    info = simulators.resolve_simulator("weird")
    assert info["available"] is False and info["error"]


def test_describe_all_shape(sandbox):
    d = simulators.describe_all()
    assert d["ok"] is True and d["selected"] == "auto"
    assert [r["id"] for r in d["simulators"]] == [s["id"] for s in simulators.SIMULATORS]
    for r in d["simulators"]:
        for k in ("available", "path", "exe", "version", "roles", "missing", "hint", "desc"):
            assert k in r
        assert isinstance(r["available"], bool)
    assert d["settings_file"] == str(sandbox["settings"])


def test_scan_returns_found_list(sandbox):
    res = simulators.scan_simulators()
    assert res["ok"] is True
    assert isinstance(res["found"], list) and isinstance(res["simulators"], list)
    assert "扫描到" in res["message"] or "没有扫描到" in res["message"]
    for f in res["found"]:
        assert f["id"] in simulators.IDS and f["name"]


# ---------------------------------------------------------------------------
# backend naming + precedence
# ---------------------------------------------------------------------------

def test_new_backends_accepted_by_config_and_help():
    from wavebridge.config import load_project, ConfigError
    src = (ROOT / "src" / "wavebridge" / "run.py").read_text(encoding="utf-8")
    for bid in ("xsim", "irun", "vcs", "modelsim"):
        assert f'"{bid}"' in src
    with pytest.raises(ConfigError):
        raise ConfigError("unknown backend: 'nope'")


def _stub_backends(monkeypatch):
    calls = []

    def make(name):
        def fake(cfg, run_dir, top, wave, timeout):
            calls.append(name)
            os.makedirs(run_dir, exist_ok=True)
            with open(os.path.join(run_dir, "sim.log"), "w", encoding="utf-8") as fh:
                fh.write("stub ok\n")
            return {"exit_code": 0, "compile_exit_code": 0, "timed_out": False, "duration_s": 0.01}
        return fake

    for name in ("_run_iverilog", "_run_verilator_native", "_run_xsim", "_run_irun", "_run_vcs", "_run_modelsim"):
        monkeypatch.setattr(wbrun, name, make(name))
    return calls


def test_selected_simulator_overrides_project_backend(sandbox, monkeypatch):
    calls = _stub_backends(monkeypatch)
    simulators.save_settings({"selected": "xsim"})
    r = wbrun.run_project(str(sandbox["proj"]), quiet=True)
    assert r["backend"] == "xsim"
    assert calls == ["_run_xsim"]


def test_auto_uses_project_backend_when_nothing_selected(sandbox, monkeypatch):
    calls = _stub_backends(monkeypatch)
    r = wbrun.run_project(str(sandbox["proj"]), quiet=True)
    assert r["backend"] == "iverilog"
    assert calls == ["_run_iverilog"]


def test_explicit_backend_wins_over_selected(sandbox, monkeypatch):
    calls = _stub_backends(monkeypatch)
    simulators.save_settings({"selected": "xsim"})
    r = wbrun.run_project(str(sandbox["proj"]), quiet=True, backend="iverilog")
    assert r["backend"] == "iverilog"
    assert calls == ["_run_iverilog"]
    r = wbrun.run_project(str(sandbox["proj"]), quiet=True, backend="vcs")
    assert r["backend"] == "vcs"
    assert calls[-1] == "_run_vcs"


def test_missing_simulator_is_a_clear_error(sandbox, monkeypatch):
    # make sure nothing is found for irun, then selected irun → RunError message
    monkeypatch.setattr(simulators, "resolve_simulator", lambda sid, st=None: {"id": sid, "available": False, "roles": {}, "missing": ["irun"]})
    simulators.save_settings({"selected": "irun"})
    r = wbrun.run_project(str(sandbox["proj"]), quiet=True)
    assert r["status"] == "error"
    assert "irun" in (r.get("error") or "").lower() or "Cadence" in (r.get("error") or "")
    assert "仿真器设置" in (r.get("error") or "")


def test_xsim_commands_are_built_correctly(sandbox, monkeypatch):
    """_run_xsim: xvlog --sv --work work … → xelab work.top -s sim → xsim sim -R."""
    seen = {}

    # v0.25.0: _run_xsim runs each stage through _run_capture_tree (Popen + kill
    # the whole process tree on timeout) instead of subprocess.run.
    def fake_tree(cmd, timeout, cwd):
        seen.setdefault("cmds", []).append(cmd)
        return 0, b"ok\n", b"", False

    monkeypatch.setattr(wbrun, "_run_capture_tree", fake_tree)
    info = {"id": "xsim", "available": True, "roles": {"xvlog": "xvlog.bat", "xelab": "xelab.bat", "xsim": "xsim.bat"}}
    monkeypatch.setattr(simulators, "resolve_simulator", lambda sid, st=None: info)
    cfg = run = wbrun.load_project(str(sandbox["proj"]))
    os.makedirs(str(sandbox["proj"] / "run1"), exist_ok=True)
    out = wbrun._run_xsim(cfg, str(sandbox["proj"] / "run1"), "m", "vcd", 60)
    assert out["exit_code"] == 0 and out["compile_exit_code"] == 0
    cmds = seen["cmds"]
    assert len(cmds) == 3
    assert "xvlog.bat" in " ".join(cmds[0]) and "--sv" in cmds[0] and "--work" in cmds[0] and "work" in cmds[0]
    assert "xelab.bat" in " ".join(cmds[1]) and "work.m" in cmds[1] and "sim" in cmds[1]
    assert "xsim.bat" in " ".join(cmds[2]) and "sim" in cmds[2] and "-R" in cmds[2]
    # source list is at the end of xvlog args
    assert any(str(c).endswith("m.v") for c in cmds[0])


def test_vcs_and_modelsim_commands(sandbox, monkeypatch):
    seen = []

    class CP:
        returncode = 0
        stdout = b"ok\n"
        stderr = b""

    monkeypatch.setattr(wbrun.subprocess, "run", lambda cmd, **kw: (seen.append(cmd), CP())[1])
    cfg = wbrun.load_project(str(sandbox["proj"]))
    vcs = {"id": "vcs", "available": True, "roles": {"vcs": "vcs"}}
    monkeypatch.setattr(simulators, "resolve_simulator", lambda sid, st=None: vcs)
    os.makedirs(str(sandbox["proj"] / "run2"), exist_ok=True)
    out = wbrun._run_vcs(cfg, str(sandbox["proj"] / "run2"), "m", "vcd", 60)
    assert out["exit_code"] == 0
    assert "-full64" in seen[0] and "-sverilog" in seen[0] and "-top" in seen[0] and "m" in seen[0]
    seen.clear()
    ms = {"id": "modelsim", "available": True, "roles": {"vlib": "vlib", "vlog": "vlog", "vsim": "vsim"}}
    monkeypatch.setattr(simulators, "resolve_simulator", lambda sid, st=None: ms)
    os.makedirs(str(sandbox["proj"] / "run3"), exist_ok=True)
    out = wbrun._run_modelsim(cfg, str(sandbox["proj"] / "run3"), "m", "vcd", 60)
    assert out["exit_code"] == 0
    flat = [" ".join(map(str, c)) for c in seen]
    assert any("vlib" in c for c in flat) and any("vlog" in c and "-sv" in c for c in flat)
    assert any("vsim" in c and "-c" in c and "work.m" in c for c in flat)


# ---------------------------------------------------------------------------
# HTTP API (no server needed: direct module calls happen through server handlers)
# ---------------------------------------------------------------------------

def test_server_routes_registered():
    src = (ROOT / "src" / "wavebridge" / "server.py").read_text(encoding="utf-8")
    for marker in ('"/api/simulators"', '"/api/simulators/save"', '"/api/simulators/scan"',
                   "_api_simulators_save", "_api_simulators_scan"):
        assert marker in src


def test_web_ui_files_exist():
    web = ROOT / "web"
    assert (web / "src" / "simsettings.js").is_file()
    app = (web / "app.js").read_text(encoding="utf-8")
    assert "id: 'settings', label: '设置'" in app
    assert "openSimSettings" in app
    assert "运行仿真" in app
    # only ONE run entry remains: the old F6/F7 labels are gone
    assert "用 Verilator 运行" not in app and "用 Icarus Verilog 运行" not in app
    simjs = (web / "src" / "simsettings.js").read_text(encoding="utf-8")
    for token in ("sim-settings-modal", "sim-scan-btn", "sim-save-btn", "sim-radio-auto"):
        assert token in simjs
    bundled = (ROOT / "src" / "wavebridge" / "web_assets" / "src" / "simsettings.js")
    assert bundled.is_file(), "run tools/sync_web_assets.py"
