"""Shared helpers for the independent WaveBridge QA suite (tests/qa).

Only stdlib + pytest; the suite never touches the repository's own runs/ dirs
for writes (all runs are created under pytest tmp dirs).
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

DEFAULT_RUN_JSON = {
    "schema": 1,
    "run_id": "qa-synthetic",
    "project": "qa",
    "project_dir": "",
    "run_dir": "",
    "top": "tb",
    "backend": "iverilog",
    "waveform": "vcd",
    "wave_file": "wave.vcd",
    "wave_error": None,
    "log_file": "sim.log",
    "sources": [],
    "exit_code": 0,
    "status": "passed",
    "summary": "PASS",
    "started_at": "2026-12-22T11:00:00+08:00",
    "finished_at": "2026-12-22T11:00:01+08:00",
    "duration_s": 0.1,
    "uvm": {"is_uvm": False, "tests": [], "errors": 0, "fatals": 0, "warnings": 0, "infos": 0},
}


def make_run_dir(
    base: Path,
    vcd: str | None = None,
    *,
    log: str = "PASS\n",
    run_id: str = "qa-synthetic",
    sources: list | None = None,
    wave_file: str | None = "wave.vcd",
    waveform: str | None = "vcd",
    **overrides,
) -> Path:
    """Create a self-contained synthetic run directory under ``base``."""
    run_dir = Path(base) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if vcd is not None:
        (run_dir / "wave.vcd").write_text(vcd, encoding="utf-8", newline="\n")
    (run_dir / "sim.log").write_text(log, encoding="utf-8", newline="\n")
    data = dict(DEFAULT_RUN_JSON)
    data.update(
        run_id=run_id,
        project="qa",
        project_dir=str(base),
        run_dir=str(run_dir),
        sources=sources or [],
        wave_file=wave_file,
        waveform=waveform,
    )
    data.update(overrides)
    (run_dir / "run.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return run_dir


def write_project(base: Path, files: dict[str, str], config: dict | None = None, name: str = "proj") -> Path:
    """Create a small HDL project directory from ``{relpath: text}``."""
    proj = Path(base) / name
    proj.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        p = proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    if config is not None:
        (proj / "wavebridge.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return proj


def run_cli(args, *, cwd=None, timeout: float = 120.0, env_extra: dict | None = None):
    """Run ``python -m wavebridge ...`` in a subprocess with UTF-8 output."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if env_extra:
        env.update(env_extra)
    r = subprocess.run(
        [sys.executable, "-m", "wavebridge", *[str(a) for a in args]],
        capture_output=True,
        cwd=str(cwd or ROOT),
        env=env,
        timeout=timeout,
    )
    return (
        r.returncode,
        r.stdout.decode("utf-8", "replace"),
        r.stderr.decode("utf-8", "replace"),
    )


class Resp:
    def __init__(self, status: int, data: bytes, headers: dict):
        self.status = status
        self.data = data
        self.headers = headers

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "replace")

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    def json(self):
        return json.loads(self.data.decode("utf-8"))


class LocalClient:
    """Minimal HTTP client bound to one local WaveBridge test server."""

    def __init__(self, port: int, host: str = "127.0.0.1"):
        self.host = host
        self.port = port

    def request(self, method: str, path: str, body=None, headers: dict | None = None, timeout: float = 60.0) -> Resp:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            hdrs = dict(headers or {})
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=body, headers=hdrs)
            r = conn.getresponse()
            data = r.read()
            resp_headers = {k.lower(): v for k, v in r.getheaders()}
            return Resp(r.status, data, resp_headers)
        finally:
            conn.close()

    def get(self, path: str, **kw) -> Resp:
        return self.request("GET", path, **kw)

    def post(self, path: str, body=None, **kw) -> Resp:
        return self.request("POST", path, body=body, **kw)


@contextlib.contextmanager
def serve_run(run_dir, *, max_changes=None):
    """Run a temporary viewer server for ``run_dir`` on an ephemeral port."""
    import threading

    from wavebridge.server import make_server

    srv = make_server(str(run_dir), port=0, max_changes=max_changes)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        yield LocalClient(srv.server_address[1])
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


# A tiny VCD with 5 changes on a 1-bit and a 4-bit signal, for exact boundary tests.
FIVE_CHANGE_VCD = """\
$timescale 1ns $end
$scope module tb $end
$var wire 1 ! a $end
$var wire 4 " b [3:0] $end
$upscope $end
$enddefinitions $end
#0
0!
b0000 "
#10
1!
b0001 "
#20
0!
b0010 "
#30
1!
b0011 "
#40
0!
b0100 "
"""
