"""Shared pytest fixtures.

v0.25.0: keep the test-suite deterministic regardless of the developer's
personal simulator choice.  ``run_project()`` prefers the simulator selected in
设置 → 仿真器 (~/.wavebridge/simulators.json) over the project's
wavebridge.json backend — after onboarding a user may have picked xsim, which
makes tests that expect iverilog invoke Vivado XSim (slow / hanging).
Every test gets an isolated, auto-selected simulator store unless it sets
WAVEBRIDGE_SIMULATORS_FILE itself (v15 / v24 tests do).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# IMPORTANT: set the isolated simulator store at IMPORT time (before pytest
# creates session-scoped fixtures such as counter_run → run_project()).
# A function-scoped autouse fixture is too late for session-scoped fixtures.
if not os.environ.get("WAVEBRIDGE_SIMULATORS_FILE"):
    _d = tempfile.mkdtemp(prefix="wb_test_sims_")
    _f = os.path.join(_d, "simulators.json")
    with open(_f, "w", encoding="utf-8") as _fh:
        _fh.write(json.dumps({"selected": "auto", "paths": {}, "args": {}}))
    os.environ["WAVEBRIDGE_SIMULATORS_FILE"] = _f


@pytest.fixture(autouse=True)
def _isolated_simulator_selection(tmp_path, monkeypatch):
    """selected=auto + empty paths: project wavebridge.json backend wins."""
    if not os.environ.get("WAVEBRIDGE_SIMULATORS_FILE"):
        f = tmp_path / "simulators.json"
        f.write_text(json.dumps({"selected": "auto", "paths": {}, "args": {}}), encoding="utf-8")
        monkeypatch.setenv("WAVEBRIDGE_SIMULATORS_FILE", str(f))
    try:
        from wavebridge import simulators

        simulators._reset_cache()
    except Exception:
        pass
    yield
    try:
        from wavebridge import simulators

        simulators._reset_cache()
    except Exception:
        pass
