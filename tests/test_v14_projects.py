"""v0.14 unit tests: manual projects, desktop welcome hub, CLI `open`.

Run:  python -m pytest tests/test_v14_projects.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import projects  # noqa: E402


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """Isolated ~/.wavebridge/projects + a temp project folder."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(projects, "PROJECTS_DIR", str(home / "projects"))
    pd = tmp_path / "proj"
    (pd / "rtl").mkdir(parents=True)
    (pd / "tb").mkdir()
    (pd / "inc").mkdir()
    shutil.copy(ROOT / "examples" / "counter" / "rtl" / "counter.v", pd / "rtl" / "counter.v")
    shutil.copy(ROOT / "examples" / "counter" / "tb" / "tb.v", pd / "tb" / "tb.v")
    shutil.copy(ROOT / "examples" / "counter" / "runs" / "demo" / "wave.vcd", pd / "wave.vcd")
    (pd / "inc" / "defs.svh").write_text("`define WIDTH 8\n", encoding="utf-8")
    (pd / "files.f").write_text("// f\n+incdir+inc\n+define+WB_TEST=1\nrtl/counter.v\ntb/tb.v\n", encoding="utf-8")
    (pd / "tb_only.f").write_text("tb/tb.v\n", encoding="utf-8")
    return pd


# --------------------------------------------------------------------------
# open_target: directories / filelists / waves
# --------------------------------------------------------------------------

def test_open_project_dir_picks_filelist_sources_top_wave(sandbox):
    res = projects.open_target(str(sandbox))
    assert res["ok"] and res["project"] is True
    run = res["run"]
    assert [s["path"] for s in run["sources"]] == ["rtl/counter.v", "tb/tb.v"]
    assert run["top"] == "tb"
    assert run["wave_file"].endswith("wave.vcd")
    assert run["via"] == "manual-project"
    assert os.path.isfile(os.path.join(res["run_dir"], "run.json"))
    assert os.path.isfile(os.path.join(res["run_dir"], "project.json"))
    assert os.path.isfile(os.path.join(res["run_dir"], "sim.log"))


def test_open_filelist_applies_incdir_define_and_drops_stale_rtl(sandbox):
    res = projects.open_target(str(sandbox / "files.f"))
    run = res["run"]
    assert [s["path"] for s in run["sources"]] == ["rtl/counter.v", "tb/tb.v"]
    assert run["incdirs"] == ["inc"] and run["defines"] == ["WB_TEST=1"]
    assert run["filelist"] == str(sandbox / "files.f")
    # same project folder again, now with a filelist that only names tb/tb.v:
    # the previously resolved sources must not linger
    res2 = projects.open_target(str(sandbox / "tb_only.f"))
    run2 = res2["run"]
    assert [s["path"] for s in run2["sources"]] == ["tb/tb.v"]
    assert run2["filelist"] == str(sandbox / "tb_only.f")


def test_open_run_dir_without_overrides_keeps_the_run(sandbox):
    run_dir = ROOT / "examples" / "counter" / "runs" / "demo"
    res = projects.open_target(str(run_dir))
    assert res["ok"] and res["project"] is False and res["run_dir"] == str(run_dir)


def test_open_wave_file_creates_project_from_sibling_run(sandbox):
    res = projects.open_target(str(sandbox / "wave.vcd"))
    assert res["ok"] and res["project"] is True
    run = res["run"]
    assert run["wave_file"].endswith("wave.vcd")
    assert [s["path"] for s in run["sources"]] == ["rtl/counter.v", "tb/tb.v"]
    assert run["top"] == "tb"


def test_open_unknown_path_fails_cleanly():
    res = projects.open_target(r"Z:\definitely\not\here\foo.f")
    assert res["ok"] is False and "不存在" in res["error"]


def test_open_no_args_is_welcome(sandbox):
    res = projects.open_target(None)
    assert res["ok"] is True and res["run_dir"] is None and res["project"] is False


# --------------------------------------------------------------------------
# update_project
# --------------------------------------------------------------------------

def test_add_remove_rtl_and_top_and_wave(sandbox):
    res = projects.open_target(str(sandbox / "tb_only.f"))
    pj = projects.load_project(res["run_dir"])
    pj = projects.update_project(pj, add_rtl=[str(sandbox / "rtl" / "counter.v")])
    run = json.load(open(os.path.join(pj["_dir"], "run.json"), encoding="utf-8"))
    paths = [s["path"] for s in run["sources"]]
    assert "tb/tb.v" in paths and any(p.endswith("counter.v") for p in paths)

    pj = projects.update_project(pj, remove_rtl=[str(sandbox / "rtl" / "counter.v")])
    run = json.load(open(os.path.join(pj["_dir"], "run.json"), encoding="utf-8"))
    assert [s["path"] for s in run["sources"]] == ["tb/tb.v"]

    pj = projects.update_project(pj, top="no_such_top")
    assert pj["top"] == "no_such_top"
    pj = projects.update_project(pj, top=None)
    assert pj["top"] is None

    pj = projects.update_project(pj, wave_file=None)
    assert pj["wave"] is None
    pj = projects.update_project(pj, wave_file=str(sandbox / "wave.vcd"))
    assert pj["wave"].endswith("wave.vcd")


def test_bad_values_raise_value_error_and_leave_project_unchanged(sandbox):
    res = projects.open_target(str(sandbox))
    pj = projects.load_project(res["run_dir"])
    before = json.load(open(os.path.join(pj["_dir"], "project.json"), encoding="utf-8"))
    for kwargs in ({"wave_file": str(sandbox / "nope.vcd")},
                   {"add_rtl": [str(sandbox / "nope.v")]},
                   {"filelist": str(sandbox / "nope.f")},
                   {"wave_file": str(sandbox / "files.f")}):
        with pytest.raises(ValueError):
            projects.update_project(pj, **kwargs)
    after = json.load(open(os.path.join(pj["_dir"], "project.json"), encoding="utf-8"))
    assert after == before
    # no-wave is allowed; FSDB/FST/GHW paths are accepted by extension even when the file is not a real waveform yet
    fake_fsdb = sandbox / "x.fsdb"
    fake_fsdb.write_bytes(b"\x00\x01not-a-real-fsdb")
    pj2 = projects.update_project(pj, wave_file=str(fake_fsdb))
    assert pj2["wave"].endswith("x.fsdb")


def test_manual_flag_and_list_projects(sandbox):
    res = projects.open_target(str(sandbox / "files.f"))
    assert projects.is_manual_run(res["run_dir"]) is True
    items = projects.list_projects(10)
    assert any(p["id"] == os.path.basename(res["run_dir"]) for p in items)
    p = items[0]
    assert p["name"] == os.path.basename(sandbox)
    assert p["top"] == "tb"
    assert p["rtl_count"] == 2
    assert p["filelist"].endswith("files.f")


# --------------------------------------------------------------------------
# session integration
# --------------------------------------------------------------------------

def test_session_payload_reports_manual_missing_and_top(sandbox):
    from wavebridge.session import RunSession

    res = projects.open_target(str(sandbox / "tb_only.f"))
    s = RunSession(res["run_dir"])
    payload = s.session_payload()
    assert payload["manual"] is True
    assert payload["project"]["name"] == os.path.basename(sandbox)
    assert [x["path"] for x in payload["sources"]] == ["tb/tb.v"]
    assert payload["top"] == "tb"
    mm = payload["missing_modules"]
    assert mm["top"]["defined"] is True
    assert [m["module"] for m in mm["missing"]] == ["counter"]
    assert any(x["line"] == 25 for x in mm["missing"][0]["sites"])


def test_session_source_path_allows_added_absolute_rtl_outside_project(sandbox, tmp_path):
    from wavebridge.session import RunSession

    res = projects.open_target(str(sandbox / "tb_only.f"))
    other = tmp_path / "elsewhere"
    other.mkdir()
    shutil.copy(sandbox / "rtl" / "counter.v", other / "counter.v")
    pj = projects.load_project(res["run_dir"])
    pj = projects.update_project(pj, add_rtl=[str(other / "counter.v")])
    s = RunSession(pj["_dir"])
    srcs = [x["path"] for x in s.run["sources"]]
    abs_src = [p for p in srcs if os.path.isabs(p)][0]
    assert s.source_path(abs_src) == os.path.normpath(str(other / "counter.v"))
    assert s.missing_modules()["missing"] == []


# --------------------------------------------------------------------------
# desktop: welcome hub (no auto-open)
# --------------------------------------------------------------------------

def test_desktop_no_arg_does_not_auto_open(monkeypatch):
    import wavebridge.desktop as d

    picked = []

    def fake_list():
        return [{"run_dir": str(ROOT / "examples" / "counter" / "runs" / "demo"), "run_id": "demo"}]

    monkeypatch.setattr(d, "_list_known_runs", fake_list)
    assert d._resolve_initial_run(None) is None, "no argument must show the welcome hub, not open a recent run"
    assert d._resolve_initial_run(r"Z:\nope") is None
    # explicit targets still resolve
    assert d._resolve_initial_run(str(ROOT / "examples" / "counter" / "runs" / "demo")).endswith("demo")


def test_desktop_landing_is_a_hub_with_project_actions(monkeypatch, sandbox):
    import wavebridge.desktop as d

    monkeypatch.setattr(projects, "PROJECTS_DIR", str(Path(sandbox).parent / "home" / "projects"))
    app = d.DesktopApp(None, 1600, 960)
    assert app.initial_run is None
    html = app._landing_page()
    for needle in ("打开项目文件夹…", "打开 filelist (.f)…", "打开波形文件…", "添加 RTL 文件…", "新建空白项目…", "波形转换 (VCD ⇄ FSDB)…",
                   "pick_project", "pick_filelist", "pick_wave", "pick_rtl", "new_project", "open_convert", "landing-projects", "landing-runs"):
        assert needle in html, needle
    from wavebridge import __version__ as wb_version
    assert f"v{wb_version}" in html or wb_version in html, wb_version
    assert "最近项目" in html and "最近运行 (run)" in html
    # after creating a project it is listed on the hub
    projects.open_target(str(sandbox / "files.f"))
    html2 = app._landing_page()
    assert "data-project-id" in html2 and "2 RTL" in html2


def test_desktop_parser_help_mentions_welcome_and_filelist():
    import wavebridge.desktop as d

    help_text = d.build_parser().format_help()
    assert "欢迎页" in help_text and "filelist" in help_text
    assert d.build_parser().parse_args([]).run_dir is None


# --------------------------------------------------------------------------
# CLI: wavebridge open / project / modcheck
# --------------------------------------------------------------------------

def _cli(*args):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", *args], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def test_cli_open_json_filelist(sandbox, tmp_path, monkeypatch):
    home = tmp_path / "home2"
    home.mkdir()
    env_home = str(home)
    # the CLI subprocess writes to the real ~/.wavebridge/projects unless HOME/USERPROFILE are redirected
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env["USERPROFILE"] = env_home
    env["HOME"] = env_home
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "open", str(sandbox / "files.f"), "--no-browser", "--json"],
                       cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    j = json.loads(r.stdout)
    assert j["ok"] and j["project"] is True
    assert [s["path"] for s in j["run"]["sources"]] == ["rtl/counter.v", "tb/tb.v"]
    assert j["run"]["top"] == "tb"
    assert j["run"]["incdirs"] == ["inc"] and j["run"]["defines"] == ["WB_TEST=1"]
    assert j["run"]["wave_file"].endswith("wave.vcd")
    r2 = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "open", str(sandbox / "tb_only.f"), "--no-browser"],
                        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r2.returncode == 0
    assert "缺少 1 个模块的源码" in r2.stdout and "counter" in r2.stdout
    r3 = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "modcheck", str(sandbox / "tb_only.f"), "--json"],
                        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r3.returncode == 1
    mj = json.loads(r3.stdout)
    assert [m["module"] for m in mj["missing"]] == ["counter"] and len(mj["missing"][0]["sites"]) == 2


def test_cli_open_without_target_is_welcome(sandbox):
    """`wavebridge open` with no target resolves the cwd (project folder)."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "open", str(sandbox), "--no-browser", "--top", "tb"],
                       cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0 and "top: tb" in r.stdout


# --------------------------------------------------------------------------
# v0.14.1 regression: 欢迎页「添加 RTL 文件…」/ 文件 → 打开 RTL 文件… 的路径
# --------------------------------------------------------------------------

def test_open_target_rtl_files_builds_manual_project(sandbox):
    """`open_target(<a .v file>, rtl=[files…])` (what pick_rtl_files now calls)
    must create a manual project from the picked RTL files."""
    files = [str(sandbox / "rtl" / "counter.v"), str(sandbox / "tb" / "tb.v")]
    res = projects.open_target(files[0], rtl=files)
    assert res["ok"] is True and res["project"] is True
    run = res["run"]
    assert [x["path"] for x in run["sources"]] == ["rtl/counter.v", "tb/tb.v"]
    assert run["top"] == "tb"
    assert run["wave_file"] and run["wave_file"].endswith("wave.vcd")


def test_open_target_rtl_files_from_different_folders(sandbox, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    import shutil as _sh
    _sh.copy(sandbox / "rtl" / "counter.v", other / "counter.v")
    files = [str(other / "counter.v"), str(sandbox / "tb" / "tb.v")]
    res = projects.open_target(files[0], rtl=files)
    assert res["ok"] is True
    run = res["run"]
    assert len(run["sources"]) == 2
    # both picked files resolve, whatever the project root was chosen to be
    for s in run["sources"]:
        p = s["path"]
        if not os.path.isabs(p):
            p = os.path.join(run["project_dir"], p)
        assert os.path.isfile(p), (p, run["sources"])
    assert {os.path.basename(s["path"]) for s in run["sources"]} == {"counter.v", "tb.v"}


def test_desktop_pick_rtl_files_opens_manual_project(monkeypatch, sandbox):
    import wavebridge.desktop as d

    monkeypatch.setattr(projects, "PROJECTS_DIR", str(sandbox.parent / "home" / "projects"))
    app = d.DesktopApp(None, 1600, 960)
    files = [str(sandbox / "rtl" / "counter.v"), str(sandbox / "tb" / "tb.v")]
    app._pick = lambda *a, **k: files
    errors = []
    app._toast_error = lambda m: errors.append(m)
    opened = []
    app.open_run = lambda rd: opened.append(rd) or {"ok": True, "run_dir": rd}
    res = app.pick_rtl_files()
    assert res.get("ok") is True, res
    assert errors == [], errors
    assert opened and os.path.isfile(os.path.join(opened[0], "project.json"))
    pj = projects.load_project(opened[0])
    assert pj["top"] == "tb" and len(pj["rtl"]) == 2


def test_desktop_pick_rtl_files_adds_to_current_run(monkeypatch, sandbox, tmp_path):
    """From an open plain run, 打开 RTL 文件… seeds a manual project and adds the file."""
    import wavebridge.desktop as d

    monkeypatch.setattr(projects, "PROJECTS_DIR", str(sandbox.parent / "home" / "projects"))
    run_dir = str(ROOT / "examples" / "counter" / "runs" / "demo")
    app = d.DesktopApp(run_dir, 1600, 960)
    # DesktopApp.__init__ does not start a server: stub the session that
    # pick_rtl_files inspects to decide "seed current run + add".
    import types
    app.server = types.SimpleNamespace(session=types.SimpleNamespace(run_dir=run_dir))
    extra = tmp_path / "extra"
    extra.mkdir()
    import shutil as _sh
    _sh.copy(sandbox / "rtl" / "counter.v", extra / "counter.v")
    app._pick = lambda *a, **k: [str(extra / "counter.v")]
    errors = []
    app._toast_error = lambda m: errors.append(m)
    opened = []
    app.open_run = lambda rd: opened.append(rd) or {"ok": True}
    res = app.pick_rtl_files()
    assert res.get("ok") is True, res
    assert errors == [], errors
    pj = projects.load_project(opened[0])
    assert any(str(r).endswith("counter.v") for r in pj["rtl"])


def test_landing_page_has_toast_for_errors():
    from wavebridge import desktop as d

    html = d.LANDING_HTML
    assert "wbLandingToast" in html and "landingCall" in html and "无法" in html or "尚未就绪" in html
    assert "ok === false" in html


# --------------------------------------------------------------------------
# v0.14.2 regression: absolute RTL added to a project could not be opened
# (session.sources kept backslashes, the index used forward slashes)
# --------------------------------------------------------------------------

def test_session_sources_use_posix_paths(tmp_path, monkeypatch):
    """session_payload sources must use forward slashes so SourcePanel's
    `f.path === loc.file` membership test matches module_defs.file / sig.src.file."""
    import shutil as _sh
    from wavebridge.session import RunSession
    from wavebridge import projects as _p

    monkeypatch.setattr(_p, "PROJECTS_DIR", str(tmp_path / "home" / "projects"))
    proj = tmp_path / "proj"
    (proj / "tb").mkdir(parents=True)
    (proj / "rtl").mkdir()
    _sh.copy(ROOT / "examples" / "counter" / "rtl" / "counter.v", proj / "rtl" / "counter.v")
    _sh.copy(ROOT / "examples" / "counter" / "tb" / "tb.v", proj / "tb" / "tb.v")
    other = tmp_path / "elsewhere"
    other.mkdir()
    _sh.copy(ROOT / "examples" / "counter" / "rtl" / "counter.v", other / "counter.v")
    res = _p.open_target(str(proj / "tb" / "tb.v"), rtl=[str(proj / "rtl" / "counter.v")])
    assert res["ok"], res
    pj = _p.load_project(res["run_dir"])
    pj = _p.update_project(pj, add_rtl=[str(other / "counter.v")])
    res = {"run_dir": pj["_dir"]}
    s = RunSession(res["run_dir"])
    payload = s.session_payload()
    paths = [x["path"] for x in payload["sources"]]
    assert all("\\" not in x for x in paths), paths
    abs_paths = [x for x in paths if os.path.isabs(x)]
    assert len(abs_paths) >= 1 and any(x.endswith("counter.v") for x in abs_paths), paths
    defs = s.index.hierarchy_payload().get("module_defs") or {}
    dfile = defs.get("counter", {}).get("file") or ""
    assert dfile in paths or dfile.replace("\\", "/") in paths, (dfile, paths)
    # source_path still resolves both slash forms
    assert s.source_path(dfile) and s.source_path(dfile.replace("/", "\\"))


def test_remove_rtl_by_posix_path(tmp_path, monkeypatch):
    import shutil as _sh
    import json as _json
    from wavebridge import projects as _p

    monkeypatch.setattr(_p, "PROJECTS_DIR", str(tmp_path / "home" / "projects"))
    proj = tmp_path / "proj"
    (proj / "rtl").mkdir(parents=True)
    _sh.copy(ROOT / "examples" / "counter" / "rtl" / "counter.v", proj / "rtl" / "counter.v")
    res = _p.open_target(str(proj / "rtl" / "counter.v"), rtl=[str(proj / "rtl" / "counter.v")])
    pj = _p.load_project(res["run_dir"])
    posix = str(proj / "rtl" / "counter.v").replace("\\", "/")
    pj = _p.update_project(pj, remove_rtl=[posix])
    assert pj["rtl"] == [], pj["rtl"]
    run = _json.load(open(os.path.join(pj["_dir"], "run.json"), encoding="utf-8"))
    assert run["sources"] == []
