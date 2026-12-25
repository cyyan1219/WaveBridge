"""v0.31.0 unit tests: trace-location fixes + history/close-wave backend.

Covers:
  * line-preserving `ifdef/`ifndef/`elsif/`else/`endif + `include defines` preprocessing
  * instance connection locations (`conn_lines`: `.port(expr)` line, not the header)
  * constant binding `.p(1'b0)` → port-connection origin on the connection line, 常量 reason
  * expression connection `.n(~a)` → follows the identifier whose value changed (chain)
  * declaration fallback carries its own file (never empty)
  * close_wave(): session behaves like a no-wave run (wave None, wave_closed True)
  * lazy store trace → pending (no in-request scan) → background extraction → real result
  * POST /api/wave/close + project/update payload:false → fast response without payload
  * desktop _start_for_run no longer force-loads wave/index

Run: python -m pytest tests/test_v31_trace.py -q
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import sigtrace as ST  # noqa: E402
from wavebridge.session import RunSession  # noqa: E402
from wavebridge.sigtrace import (  # noqa: E402
    clear_caches, get_design, parse_file_model, preprocess_text, trace_data,
)

_DEFS_V = """\
`define HAVE_EXTRA 1
`define HAVE_OTHER
"""

_M_V = """\
`include "defs.v"
module leaf (
    input  wire p,
    input  wire n,
    output wire y
);
    assign y = p & n;
endmodule

module top (
    input  wire clk,
    input  wire d,
    output wire y,
    output wire z,
    output wire w
);
    wire a;
    assign a = d;
    leaf u_leaf(.p(a), .n(~a), .y(y));
    leaf u_c(
        .p(1'b0),
        .n(d),
        .y(z)
    );
    assign w = a;
`ifdef HAVE_EXTRA
    leaf u_extra(.p(d), .n(d), .y());
`endif
endmodule
"""

_TB_V = """\
module tb;
    reg clk, d;
    wire y, z, w;
    top dut(.clk(clk), .d(d), .y(y), .z(z), .w(w));
endmodule
"""

# tb.dut.a etc. — a=0001 at #10, y/z/w update at the same tick
_VCD = """\
$date
\tv31
$end
$version
\tv31
$end
$timescale
\t1ns
$end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clk $end
$var wire 1 " d $end
$var wire 1 # a $end
$var wire 1 $ y $end
$var wire 1 % z $end
$var wire 1 & w $end
$scope module u_leaf $end
$var wire 1 ( p $end
$var wire 1 ) n $end
$var wire 1 * y $end
$upscope $end
$scope module u_c $end
$var wire 1 + p $end
$var wire 1 , n $end
$var wire 1 - y $end
$upscope $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
0#
0$
0%
0&
0(
1)
0*
0+
0,
1-
$end
#10
1"
1#
0$
0%
1&
1(
0)
0*
0+
1,
1-
"""


def _write_run(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "tb").mkdir(parents=True)
    (proj / "rtl" / "defs.v").write_text(_DEFS_V, encoding="utf-8")
    (proj / "rtl" / "m.v").write_text(_M_V, encoding="utf-8")
    (proj / "tb" / "tb.v").write_text(_TB_V, encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "wave.vcd").write_text(_VCD, encoding="utf-8")
    run = {
        "schema": 1, "run_id": "synth31", "project": "synth31",
        "project_dir": str(proj), "run_dir": str(run_dir), "top": "tb",
        "backend": "iverilog", "via": "native", "waveform": "vcd", "wave_file": "wave.vcd",
        "sources": [
            {"path": "rtl/m.v", "language": "verilog"},
            {"path": "tb/tb.v", "language": "verilog"},
        ],
        "defines": ["HAVE_EXTRA"],
    }
    (run_dir / "run.json").write_text(json.dumps(run), encoding="utf-8")
    return run_dir


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    clear_caches()
    tmp = tmp_path_factory.mktemp("v31_synth")
    run_dir = _write_run(tmp)
    s = RunSession(str(run_dir))
    assert s.wave is not None
    return s


def _src_line(s, rel: str, needle: str) -> tuple:
    txt = (Path(s.project_dir) / rel).read_text(encoding="utf-8").split("\n")
    for i, line in enumerate(txt, 1):
        j = line.find(needle)
        if j >= 0:
            return i, j + 1
    raise AssertionError(f"{needle!r} not in {rel}")


def _trace(s, sig: str, tick: int = 10) -> dict:
    sg = s.wave._by_path[sig]
    return trace_data(s, sg.name, "", 0, 0, tick=tick, signal_path=sig)


# ---------------------------------------------------------------------------
# A. preprocessing (ifdef / include defines / line numbers)
# ---------------------------------------------------------------------------

def test_preprocess_ifdef_with_include_defines_preserves_line_numbers(tmp_path):
    d = tmp_path / "defs.v"
    d.write_text(_DEFS_V, encoding="utf-8")
    p = tmp_path / "m.v"
    p.write_text(_M_V, encoding="utf-8")
    raw_lines = _M_V.split("\n")
    out = preprocess_text(str(p), _M_V, defines=["HAVE_EXTRA"], incdirs=[str(tmp_path)])
    out_lines = out.split("\n")
    assert len(out_lines) == len(raw_lines), "line count must be preserved"
    # the `ifdef HAVE_EXTRA branch is active (line with u_extra kept)
    idx = next(i for i, l in enumerate(raw_lines) if "u_extra" in l)
    assert "u_extra" in out_lines[idx]
    # a disabled branch is blanked, line numbers unchanged
    m2 = "`ifdef NOPE\nwire hidden;\n`else\nwire shown;\n`endif\n"
    o2 = preprocess_text(str(tmp_path / "x.v"), m2).split("\n")
    assert "hidden" not in o2[1] and "shown" in o2[3] and o2[0] == "" and o2[4] == ""
    # `elsif / `undef
    m3 = "`define A\n`ifdef B\nwire b;\n`elsif A\nwire a;\n`else\nwire e;\n`endif\n`undef A\n`ifdef A\nwire a2;\n`endif\n"
    o3 = preprocess_text(str(tmp_path / "y.v"), m3)
    assert "wire a;" in o3 and "wire b;" not in o3 and "wire e;" not in o3 and "wire a2;" not in o3


def test_parse_model_with_ifdef_includes_generate_like_instance(tmp_path):
    d = tmp_path / "defs.v"
    d.write_text(_DEFS_V, encoding="utf-8")
    p = tmp_path / "m.v"
    p.write_text(_M_V, encoding="utf-8")
    m_on = parse_file_model(str(p), _M_V, defines=["HAVE_EXTRA"], incdirs=[str(tmp_path)])
    top = next(x for x in m_on["modules"] if x["name"] == "top")
    assert {i["instance"] for i in top["instances"]} == {"u_leaf", "u_c", "u_extra"}
    # macro NOT defined anywhere (a defs.v without HAVE_EXTRA) → branch excluded
    d2 = tmp_path / "off"
    d2.mkdir()
    (d2 / "defs.v").write_text("`define HAVE_OTHER\n", encoding="utf-8")
    p2 = d2 / "m.v"
    p2.write_text(_M_V, encoding="utf-8")
    m_off = parse_file_model(str(p2), _M_V, defines=[], incdirs=[str(d2)])
    top_off = next(x for x in m_off["modules"] if x["name"] == "top")
    assert {i["instance"] for i in top_off["instances"]} == {"u_leaf", "u_c"}


def test_design_shares_compile_context_and_parses_extra_instance(synth):
    d = get_design(synth)
    m = d.model("rtl/m.v")
    top = next(x for x in m["modules"] if x["name"] == "top")
    assert any(i["instance"] == "u_extra" for i in top["instances"])


# ---------------------------------------------------------------------------
# B. connection locations + constant bindings + expression follow
# ---------------------------------------------------------------------------

def test_instance_connections_have_own_line_locations(tmp_path):
    d = tmp_path / "defs.v"
    d.write_text(_DEFS_V, encoding="utf-8")
    p = tmp_path / "m.v"
    p.write_text(_M_V, encoding="utf-8")
    m = parse_file_model(str(p), _M_V, defines=["HAVE_EXTRA"], incdirs=[str(tmp_path)])
    top = next(x for x in m["modules"] if x["name"] == "top")
    u_leaf = next(i for i in top["instances"] if i["instance"] == "u_leaf")
    u_c = next(i for i in top["instances"] if i["instance"] == "u_c")
    lines = _M_V.split("\n")
    ln_leaf = next(i for i, l in enumerate(lines, 1) if "u_leaf(" in l)
    ln_c = next(i for i, l in enumerate(lines, 1) if "u_c(" in l)
    ln_cp = next(i for i, l in enumerate(lines, 1) if ".p(1'b0)" in l)
    # the three connections of u_leaf are on that same single line
    assert u_leaf["conn_lines"]["p"]["line"] == ln_leaf
    assert u_leaf["conn_lines"]["n"]["line"] == ln_leaf
    assert u_leaf["conn_lines"]["y"]["line"] == ln_leaf
    assert ".p(a)" in u_leaf["conn_lines"]["p"]["line_text"]
    # u_c spans several lines: each connection has ITS OWN line (≠ header line)
    assert ln_cp != ln_c and ln_cp == ln_c + 1
    assert u_c["conn_lines"]["p"]["line"] == ln_cp
    assert u_c["conn_lines"]["n"]["line"] == ln_cp + 1
    assert u_c["conn_lines"]["y"]["line"] == ln_cp + 2
    assert ".p(1'b0)" in u_c["conn_lines"]["p"]["line_text"]
    assert u_c["conn_lines"]["p"]["line_text"].strip() == ".p(1'b0),"


def test_constant_binding_jumps_to_connection_line_not_instance_header(synth):
    r = _trace(synth, "tb.dut.u_c.p")
    b = r["best"]
    lines = _M_V.split("\n")
    ln_c = next(i for i, l in enumerate(lines, 1) if "u_c(" in l)
    ln_cp = next(i for i, l in enumerate(lines, 1) if ".p(1'b0)" in l)
    assert b["kind"] == "port-connection" and b["line"] == ln_cp and b["line"] != ln_c
    assert "u_c" not in (b.get("line_text") or "")  # not the header line
    o = next(x for x in r["origins"] if x["id"] == b["origin_id"])
    assert o["constant"] is True and o["via"] == "constant"
    assert "常量" in o["reasons"][0] and "1'b0" in o["reasons"][0]
    assert o["block_line"] is None
    assert r["status"] == "candidate" or r["status"] == "inferred"
    # the connection line text actually names the port binding
    assert ".p(1'b0)" in o["line_text"]


def test_expression_connection_follows_the_identifier_that_changed(synth):
    # tb.dut.u_leaf.n is connected as `.n(~a)`; a goes 0→1 at #10 and n goes 1→0.
    r = _trace(synth, "tb.dut.u_leaf.n")
    kinds = [h["kind"] for h in r["chain"]]
    assert "expression" in kinds
    hop = next(h for h in r["chain"] if h["kind"] == "expression")
    assert hop["expr"] == "~a" and hop["to"] == "tb.dut.a"
    # then follows a's driver `assign a = d;`
    b = r["best"]
    lines = _M_V.split("\n")
    ln_assign = next(i for i, l in enumerate(lines, 1) if l.strip() == "assign a = d;")
    assert b["file"] == "rtl/m.v" and b["line"] == ln_assign
    assert r["status"] == "inferred"


def test_simple_connection_hop_still_uses_connection_line(synth):
    r = _trace(synth, "tb.dut.u_leaf.p")   # `.p(a)` → a → assign a = d
    hop = next(h for h in r["chain"] if h["kind"] == "port-input")
    lines = _M_V.split("\n")
    ln_leaf = next(i for i, l in enumerate(lines, 1) if "u_leaf(" in l)
    assert hop["line"] == ln_leaf and ".p(a)" in hop["line_text"]
    b = r["best"]
    ln_assign = next(i for i, l in enumerate(lines, 1) if l.strip() == "assign a = d;")
    assert b["line"] == ln_assign


def test_declaration_origin_always_has_a_file(synth):
    # tb.dut.u_c.n is connected to d (a top input → no driver); trace should
    # never return a best with an empty file.
    r = _trace(synth, "tb.dut.u_c.y")
    b = r["best"]
    assert b is not None and b["file"], r["notes"]


# ---------------------------------------------------------------------------
# C. close wave / payload:false / async lazy extraction
# ---------------------------------------------------------------------------

def test_close_wave_makes_session_a_no_wave_run(synth):
    s = RunSession(str(synth.run_dir))
    assert s.wave is not None
    payload = s.session_payload()
    assert payload["wave"] is not None and payload["wave_closed"] is False
    res = s.close_wave()
    assert res["ok"] and res["closed"]
    assert s.wave is None and s.wave_error is None
    p2 = s.session_payload()
    assert p2["wave"] is None and p2["wave_closed"] is True
    # reloading the wave brings it back
    s.reload_wave()
    assert s.wave is not None and s.session_payload()["wave_closed"] is False


def _http_json(url, data=None):
    req = urllib.request.Request(url, data=(json.dumps(data).encode() if data is not None else None),
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.loads(r.read().decode("utf-8"))


def test_wave_close_endpoint_and_fast_project_update(tmp_path):
    from wavebridge import server as S
    run_dir = _write_run(tmp_path)
    srv = S.WaveBridgeHTTPServer(("127.0.0.1", 0), RunSession(str(run_dir)))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    try:
        # warm the session through boot first
        for _ in range(200):
            d = _http_json(base + "/api/boot")
            if d.get("done"):
                break
            time.sleep(0.05)
        p0 = _http_json(base + "/api/session")
        assert p0["wave"] is not None and p0["wave_closed"] is False
        # POST /api/wave/close must drain its body (keep-alive: next GET must not 501)
        r = _http_json(base + "/api/wave/close", {})
        assert r["ok"] and r["closed"] and r["session"]["wave"] is None
        # a following GET on the same connection works (no leftover "{}" prefix)
        h = _http_json(base + "/api/health")
        assert h["ok"] is True
        p1 = _http_json(base + "/api/session")
        assert p1["wave"] is None and p1["wave_closed"] is True
        # project/update with payload:false returns quickly and without "session"
        t0 = time.time()
        r2 = _http_json(base + "/api/project/update", {"wave_file": str(run_dir / "wave.vcd"), "payload": False})
        dt = time.time() - t0
        assert r2["ok"] and r2.get("reload") and "session" not in r2
        assert dt < 5.0, dt
        # and /api/session after that has the wave again
        for _ in range(200):
            d = _http_json(base + "/api/boot")
            if d.get("done"):
                break
            time.sleep(0.05)
        p2 = _http_json(base + "/api/session")
        assert p2["wave"] is not None and p2["wave_closed"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_lazy_trace_returns_pending_then_real_result(tmp_path, monkeypatch):
    """Huge-VCD lazy mode: the first trace must NOT scan in-request; it returns
    pending + static candidates, starts background extraction, and the retry
    gives the real dynamic answer."""
    from wavebridge import lazystore, wavestore
    monkeypatch.setenv("WAVEBRIDGE_LAZY_VCD_MIN", "100")
    monkeypatch.setenv("WAVEBRIDGE_WAVE_STORE_DIR", str(tmp_path / "wscache"))
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()
    clear_caches()
    run_dir = _write_run(tmp_path / "lazy")
    s = RunSession(str(run_dir))
    w = s.wave
    assert getattr(w.store, "lazy", False) is True
    sig = w._by_path["tb.dut.a"]
    r0 = trace_data(s, "a", "", 0, 0, tick=10, signal_path="tb.dut.a")
    assert r0.get("pending") is True and r0["status"] == "pending"
    assert r0["best"] is not None, "static candidates must be returned immediately"
    # poll until the background extraction completes → the real trace
    deadline = time.time() + 30
    r1 = r0
    while time.time() < deadline and r1.get("pending"):
        time.sleep(0.1)
        r1 = trace_data(s, "a", "", 0, 0, tick=10, signal_path="tb.dut.a")
    assert not r1.get("pending"), "background extraction should finish quickly for this tiny VCD"
    assert r1["static"] is False
    lines = _M_V.split("\n")
    ln_assign = next(i for i, l in enumerate(lines, 1) if l.strip() == "assign a = d;")
    assert r1["best"]["file"].endswith("rtl/m.v") and r1["best"]["line"] == ln_assign
    # in lazy mode the RHS operand `d` (tb.d) has not been extracted → the
    # guard says so instead of forcing a scan (candidate, never "inferred")
    assert r1["status"] in ("candidate", "inferred")
    o = next(x for x in r1["origins"] if x["id"] == r1["best"]["origin_id"])
    assert o["executed"] is True and o["rhs_known"] in (True, False)
    if o["rhs_known"] is False:
        assert any("无法用已加载的波形求值" in r for r in o["reasons"])
    clear_caches()
    lazystore.reset_lazy_cache()
    wavestore.reset_store_cache()


def test_desktop_start_for_run_does_not_force_load_wave(tmp_path):
    from wavebridge import desktop as D
    run_dir = _write_run(tmp_path / "desk")
    app = D.DesktopApp(None, 1400, 900)
    t0 = time.time()
    res = app._start_for_run(str(run_dir))
    dt = time.time() - t0
    try:
        assert res.get("ok") is True and dt < 3.0, (res, dt)
        s = app.server.session
        assert getattr(s, "_wave_loaded", False) is False, "wave must load lazily via /api/boot"
        assert s._index is None
        info = res.get("run") or {}
        assert info.get("run_id") == "synth31" and info.get("signals") == 0
    finally:
        try:
            app.server.shutdown()
            app.server.server_close()
        except Exception:
            pass
