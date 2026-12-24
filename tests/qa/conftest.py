"""Pytest fixtures for the WaveBridge independent QA suite."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for p in (str(SRC), str(Path(__file__).resolve().parent)):
    if p not in sys.path:
        sys.path.insert(0, p)

from qa_helpers import ROOT as H_ROOT, serve_run  # noqa: E402

COUNTER_SRC = H_ROOT / "examples" / "counter"


@pytest.fixture(scope="session")
def qa_tmp(tmp_path_factory):
    return tmp_path_factory.mktemp("wavebridge_qa")


@pytest.fixture(scope="session")
def counter_run(qa_tmp):
    """A fresh, isolated run of the counter example (never reuses repo runs/)."""
    from wavebridge.run import run_project

    proj = qa_tmp / "counter_proj"
    shutil.copytree(COUNTER_SRC, proj, ignore=shutil.ignore_patterns("runs", "_verilator", "*.gtkw", "*.vcd"))
    run = run_project(str(proj), run_id="qa-counter", quiet=True)
    assert run["status"] == "passed", run.get("summary")
    assert run.get("wave_file") == "wave.vcd", run.get("wave_error")
    return run


@pytest.fixture(scope="session")
def counter_session(counter_run):
    from wavebridge.session import RunSession

    s = RunSession(counter_run["run_dir"])
    assert s.wave is not None
    return s


@pytest.fixture(scope="session")
def counter_wave(counter_session):
    return counter_session.wave


@pytest.fixture(scope="session")
def counter_http(counter_run):
    with serve_run(counter_run["run_dir"]) as client:
        yield client


@pytest.fixture(scope="session")
def five_change_run(qa_tmp):
    from qa_helpers import FIVE_CHANGE_VCD, make_run_dir

    return make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-five")


@pytest.fixture(scope="session")
def five_change_http(five_change_run):
    with serve_run(five_change_run) as client:
        yield client
