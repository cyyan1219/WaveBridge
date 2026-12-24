# -*- coding: utf-8 -*-
"""v0.19.0 unit tests: single-instance desktop GUI control (guictl) and the MCP
`open_project(gui=...)` path — the GUI window is reused instead of opening a new port.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import guictl  # noqa: E402


@pytest.fixture()
def gui_files(tmp_path, monkeypatch):
    st = tmp_path / "gui.json"
    cm = tmp_path / "gui_open.json"
    monkeypatch.setattr(guictl, "GUI_STATE", str(st))
    monkeypatch.setattr(guictl, "GUI_CMD", str(cm))
    monkeypatch.setattr(guictl, "STATE_DIR", str(tmp_path))
    return st, cm


def test_pid_alive_self_and_bogus():
    assert guictl.pid_alive(os.getpid()) is True
    assert guictl.pid_alive(999999999) is False
    assert guictl.pid_alive("nope") is False
    assert guictl.pid_alive(None) is False


def test_state_roundtrip_and_liveness(gui_files):
    st, _ = gui_files
    assert guictl.read_state() is None
    assert guictl.write_state(pid=os.getpid(), url="http://127.0.0.1:1234/", run_dir="r1")
    s = guictl.read_state()
    assert s and s["pid"] == os.getpid() and s["url"].endswith(":1234/")
    # a dead pid is treated as "no GUI"
    assert guictl.write_state(pid=999999999, url="x")
    assert guictl.read_state() is None
    # clear only when the pid matches (or unconditionally with None)
    guictl.write_state(pid=os.getpid())
    guictl.clear_state(999999999)
    assert guictl.read_state() is not None
    guictl.clear_state(os.getpid())
    assert guictl.read_state() is None


def test_send_open_writes_increasing_seq(gui_files, tmp_path):
    st, cm = gui_files
    a = guictl.send_open(str(tmp_path))
    b = guictl.send_open(str(tmp_path), focus=False)
    assert b > a
    c = guictl.read_cmd()
    assert c and c["seq"] == b and c["focus"] is False and c["run_dir"] == os.path.abspath(tmp_path)


def test_mcp_open_in_gui_reuses_running_window(gui_files, tmp_path, monkeypatch):
    from wavebridge import mcp_server

    guictl.write_state(pid=os.getpid(), url="http://127.0.0.1:9999/")
    run = tmp_path / "run1"
    run.mkdir()
    (run / "run.json").write_text("{}", encoding="utf-8")
    r = mcp_server._open_in_gui(str(run))
    assert r["ok"] is True and r["mode"] == "desktop" and r["reused"] is True
    cmd = guictl.read_cmd()
    assert cmd and cmd["run_dir"] == os.path.abspath(str(run))
    assert cmd["focus"] is True


def test_mcp_open_in_gui_launches_exe_when_not_running(gui_files, tmp_path, monkeypatch):
    from wavebridge import mcp_server

    run = tmp_path / "run2"
    run.mkdir()
    (run / "run.json").write_text("{}", encoding="utf-8")
    called = {}

    class FakePopen:
        def __init__(self, argv, **kw):
            called["argv"] = argv

    monkeypatch.setattr(guictl, "desktop_exe", lambda: r"C:\fake\WaveBridge.exe")
    monkeypatch.setattr(mcp_server, "_open_in_gui", mcp_server._open_in_gui)
    import subprocess

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    r = mcp_server._open_in_gui(str(run))
    assert r["ok"] is True and r["mode"] == "desktop" and r["reused"] is False
    assert called["argv"][0] == r"C:\fake\WaveBridge.exe" and called["argv"][1].endswith("run2")


def test_mcp_open_in_gui_no_exe(gui_files, tmp_path, monkeypatch):
    from wavebridge import mcp_server

    monkeypatch.setattr(guictl, "desktop_exe", lambda: None)
    r = mcp_server._open_in_gui(str(tmp_path))
    assert r["ok"] is False and "error" in r
