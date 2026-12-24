# -*- coding: utf-8 -*-
"""v0.19.1 unit tests: portless desktop transport (LocalApi + desktop-bridge.js).

The Windows desktop build no longer starts an HTTP server: WebView2 serves the
viewer from https://wavebridge.local via WebResourceRequested and every /api/*
request is routed in-process through window.pywebview.api.wb_api → LocalApi.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _demo_run() -> str:
    return str(ROOT / "examples" / "counter" / "runs" / "demo")


def test_local_api_dispatches_get_and_post():
    from wavebridge.server import LocalApi, make_local_api

    api = make_local_api(_demo_run())
    assert isinstance(api, LocalApi)

    r = api.dispatch("GET", "/api/session")
    assert r["ok"] is True and r["status"] == 200
    d = json.loads(r["body"])
    assert d["ok"] is True and d["run"]["run_id"] == "demo"

    r2 = api.dispatch("GET", "/api/signals?q=q_next")
    d2 = json.loads(r2["body"])
    assert r2["status"] == 200 and d2["count"] >= 1 and d2["signals"][0]["path"] == "tb.dut.q_next"

    r3 = api.dispatch("POST", "/api/reload", "{}")
    assert r3["status"] == 200 and json.loads(r3["body"])["ok"] is True

    r4 = api.dispatch("GET", "/api/does-not-exist")
    assert r4["status"] == 404 and json.loads(r4["body"])["ok"] is False


def test_local_api_switches_session_in_place():
    from wavebridge.server import make_local_api

    api = make_local_api(_demo_run())
    first = api.session
    other = str(ROOT / "examples" / "picorv32_sv" / "runs" / "demo")
    if not (Path(other) / "run.json").is_file():
        import pytest
        pytest.skip("picorv32_sv demo run not present")
    new = api.switch_session(other)
    assert api.session is new and new is not first
    r = api.dispatch("GET", "/api/session")
    assert json.loads(r["body"])["run"]["run_id"] == "demo"
    # shutdown/server_close exist for API parity with WaveBridgeHTTPServer
    api.shutdown(); api.server_close()


def test_desktop_bridge_is_referenced_and_shipped():
    idx = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert '/src/desktop-bridge.js' in idx
    assert (ROOT / "web" / "src" / "desktop-bridge.js").is_file()
    assert (ROOT / "src" / "wavebridge" / "web_assets" / "src" / "desktop-bridge.js").is_file()
    js = (ROOT / "web" / "src" / "desktop-bridge.js").read_text(encoding="utf-8")
    assert "wavebridge.local" in js and "wb_api" in js and "window.fetch" in js


def test_desktop_local_transport_default_on_windows(monkeypatch):
    from wavebridge import desktop as d

    app = d.DesktopApp(None, 1600, 960)
    monkeypatch.delenv("WAVEBRIDGE_DESKTOP_TRANSPORT", raising=False)
    monkeypatch.setattr(d.os, "name", "nt")
    assert app._use_local_transport() is True
    monkeypatch.setenv("WAVEBRIDGE_DESKTOP_TRANSPORT", "http")
    assert app._use_local_transport() is False
    monkeypatch.setattr(d.os, "name", "posix")
    monkeypatch.delenv("WAVEBRIDGE_DESKTOP_TRANSPORT", raising=False)
    assert app._use_local_transport() is False
