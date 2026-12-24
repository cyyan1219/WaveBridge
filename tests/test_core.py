"""Unit tests for WaveBridge core (stdlib + pytest).

Run:  python -m pytest tests/test_core.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import logparse, vcd  # noqa: E402
from wavebridge.adapters import detect_wave_format, find_tool, to_vcd, write_gtkw  # noqa: E402
from wavebridge.wave import WaveData  # noqa: E402

SAMPLE_VCD = """\
$date
    today
$end
$version
    hand-written
$end
$timescale
    1ns
$end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 8 " bus [7:0] $end
$var reg 1 # flag $end
$scope module dut $end
$var wire 4 $ nib [3:0] $end
$scope module g [0] $end
$var wire 1 % bit0 $end
$upscope $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
b0 "
x#
bx $
0%
$end
#5
1!
b1010 "
1#
bz $
#10
0!
b1010 "
0#
bz $
#10
b1111 "
#15
1!
b1111 "
1#
b1 $
#20
0!
bxxxx "
#25
1!
"""


@pytest.fixture()
def sample(tmp_path):
    p = tmp_path / "sample.vcd"
    p.write_text(SAMPLE_VCD, encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------------------
# VCD parser
# ---------------------------------------------------------------------------

def test_vcd_header_and_hierarchy(sample):
    parsed = vcd.parse_vcd(sample)
    assert parsed.timescale.to_dict() == {"value": 1, "unit": "ns", "text": "1ns", "fs": 1_000_000}
    paths = [v.path for v in parsed.vars]
    assert paths == ["tb.clk", "tb.bus", "tb.flag", "tb.dut.nib", "tb.dut.g[0].bit0"]
    assert parsed.end_time == 25


def test_vcd_value_normalisation(sample):
    parsed = vcd.parse_vcd(sample)
    bus = [v for v in parsed.vars if v.name == "bus"][0]
    seq = parsed.changes[bus.vcd_id]
    # b0 at #0 -> 8-bit zeros; same-timestamp override at #10 keeps last (b1111)
    assert seq[0] == (0, "00000000")
    assert (10, "00001111") in seq
    assert all(len(v) == 8 for _, v in seq)
    nib = [v for v in parsed.vars if v.name == "nib"][0]
    # 'bx' extends as xxxx; 'bz' extends as zzzz
    assert parsed.changes[nib.vcd_id][0] == (0, "xxxx")
    assert parsed.changes[nib.vcd_id][1] == (5, "zzzz")


def test_vcd_missing_enddefinitions(tmp_path):
    p = tmp_path / "bad.vcd"
    p.write_text("$timescale 1ns $end\n$scope module tb $end\n")
    with pytest.raises(vcd.VcdError):
        vcd.parse_vcd(str(p))


def test_vcd_accepts_comment_and_dumpall(tmp_path):
    p = tmp_path / "c.vcd"
    p.write_text(
        "$timescale 10ps $end\n$scope module t $end\n$var wire 2 ! a [1:0] $end\n$upscope $end\n"
        "$enddefinitions $end\n$comment hello world $end\n#0\n$dumpall\nb1 !\n$end\n#3\n$dumpoff\nbx !\n$end\n"
        "#4\n$dumpon\nb10 !\n$end\n",
        encoding="utf-8",
    )
    parsed = vcd.parse_vcd(str(p))
    assert parsed.timescale.value == 10 and parsed.timescale.unit == "ps"
    assert parsed.changes["!"][0] == (0, "01")
    assert parsed.changes["!"][-1] == (4, "10")
    assert parsed.end_time == 4


# ---------------------------------------------------------------------------
# WaveData queries
# ---------------------------------------------------------------------------

def test_changes_in_carries_start_value(sample):
    wd = WaveData.from_vcd(sample)
    bus = wd.resolve("tb.bus")
    ev = wd.changes_in(bus, 7, 12)
    assert ev[0][0] == 5 and ev[0][1] == "00001010"  # value carried into t=7
    assert ev[-1] == [10, "00001111"]
    # window before the first change -> initial value at time 0
    ev0 = wd.changes_in(wd.resolve("tb.clk"), 0, 4)
    assert ev0 == [[0, "0"]]


def test_value_at_and_sample(sample):
    wd = WaveData.from_vcd(sample)
    clk = wd.resolve("tb.clk")
    assert wd.value_at(clk, 0) == "0"
    assert wd.value_at(clk, 5) == "1"
    assert wd.value_at(clk, 9) == "1"
    assert wd.value_at(clk, 10) == "0"
    vals = wd.sample([clk], [0, 5, 10, 15, 25])
    assert list(vals.values())[0] == ["0", "1", "0", "1", "1"]


def test_edges_and_stats(sample):
    wd = WaveData.from_vcd(sample)
    clk = wd.resolve("tb.clk")
    rises = wd.edges(clk, 0, 25, kind="rise")
    assert [e["t"] for e in rises] == [5, 15, 25]
    falls = wd.edges(clk, 0, 25, kind="fall")
    assert [e["t"] for e in falls] == [10, 20]
    st = wd.stats(clk, 0, 25)
    assert st["transitions"] == 5 and st["has_x"] is False and st["min"] == 0 and st["max"] == 1
    # bus carries X at t=20 -> has_x, no numeric min/max
    bus = wd.resolve("tb.bus")
    stb = wd.stats(bus, 0, 25)
    assert stb["has_x"] is True and stb["min"] is None and stb["max"] is None
    assert stb["transitions"] >= 3
    flag = wd.resolve("tb.flag")
    assert wd.stats(flag, 0, 10)["has_x"] is True  # x at t=0 carried into window


def test_resolve_and_search(sample):
    wd = WaveData.from_vcd(sample)
    assert wd.resolve("tb.clk") is not None
    assert wd.resolve("dut.nib") is not None  # unique suffix
    assert wd.resolve("nope") is None
    assert [s.path for s in wd.search("bus")] == ["tb.bus"]
    assert len(wd.search("")) == len(wd.signals)
    # natural sort: g[0] vs others not crashing
    assert len(wd.scopes()) >= 3


def test_aliased_ids_get_unique_signal_ids(tmp_path):
    p = tmp_path / "alias.vcd"
    p.write_text(
        "$timescale 1ns $end\n$scope module tb $end\n$var wire 8 ! a [7:0] $end\n$var wire 8 ! b [7:0] $end\n"
        "$upscope $end\n$enddefinitions $end\n#0\nb1010 !\n#5\nb1111 !\n",
        encoding="utf-8",
    )
    wd = WaveData.from_vcd(str(p))
    ids = [s.id for s in wd.signals]
    assert len(ids) == len(set(ids)) == 2
    for s in wd.signals:
        assert wd.value_at(s.id, 0) == "00001010"
    assert [s.path for s in wd.search("b")] == ["tb.b"] or "tb.b" in [s.path for s in wd.search("b")]


# ---------------------------------------------------------------------------
# log parsing
# ---------------------------------------------------------------------------

UVM_LOG = """\
UVM_INFO @ 0: uvm_test_top.env [ENV] build phase
UVM_INFO @ 15: uvm_test_top.env.drv [DRV] driving item 0
UVM_WARNING @ 20: uvm_test_top [TEST] something odd
UVM_ERROR @ 30: uvm_test_top.sb [SB] mismatch exp=1 got=2
UVM_FATAL @ 40: uvm_test_top [TEST] giving up

--- UVM Report Summary ---
UVM_INFO :    2
UVM_WARNING :    1
UVM_ERROR :    1
UVM_FATAL :    1
"""


def test_uvm_log_summary():
    res = logparse.summarize_uvm(UVM_LOG)
    assert res["is_uvm"] is True
    assert res["errors"] == 1 and res["fatals"] == 1 and res["warnings"] == 1 and res["infos"] == 2
    assert res["tests"] == ["uvm_test_top"]
    st, summary = logparse.verdict(0, UVM_LOG, "verilator-uvm")
    assert st == "failed" and "UVM_ERROR 1" in summary
    a = logparse.analyze_log(UVM_LOG)
    assert len(a["error_lines"]) == 2  # UVM_ERROR + UVM_FATAL message lines
    assert all("UVM_INFO :" not in e["text"] for e in a["error_lines"])


def test_uvm_pass_and_no_summary():
    log = "UVM_INFO @ 0: uvm_test_top [TEST] hello\nUVM_INFO : 1\nUVM_WARNING : 0\nUVM_ERROR : 0\nUVM_FATAL : 0\n"
    st, summary = logparse.verdict(0, log, "verilator-uvm")
    assert st == "passed" and "UVM PASS" in summary
    # summary missing -> derive from messages
    log2 = "UVM_INFO @ 0: uvm_test_top [TEST] hello\nUVM_ERROR @ 5: uvm_test_top [TEST] boom\n"
    res = logparse.summarize_uvm(log2)
    assert res["is_uvm"] and res["errors"] == 1 and res["summary_seen"] is False
    assert logparse.verdict(0, log2, "verilator-uvm")[0] == "failed"


def test_plain_log_and_compile_error():
    plain = "PASS: hello\nTEST PASSED: 0 errors\n"
    assert logparse.verdict(0, plain, "iverilog")[0] == "passed"
    assert logparse.verdict(1, plain, "iverilog")[0] == "failed"
    assert logparse.verdict(0, "FAIL: mismatch\n", "iverilog")[0] == "failed"
    assert logparse.verdict(0, plain, "iverilog", timed_out=True)[0] == "timeout"
    assert logparse.summarize_uvm(plain)["is_uvm"] is False


# ---------------------------------------------------------------------------
# adapters
# ---------------------------------------------------------------------------

def test_detect_wave_format(sample):
    assert detect_wave_format(sample) == "vcd"
    fst_magic = b"\x00\x00\x00\x00\x00\x00\x00\x01I\x00\x00\x00\x00\x00\x00\x00"
    p = Path(sample).with_suffix(".dat")
    p.write_bytes(fst_magic + b"\x00" * 32)
    assert detect_wave_format(str(p)) == "fst"


def test_fst_roundtrip_if_tools_available(tmp_path):
    vcd2fst = find_tool("vcd2fst")
    fst2vcd = find_tool("fst2vcd")
    if not (vcd2fst and fst2vcd):
        pytest.skip("GTKWave vcd2fst/fst2vcd not installed")
    p = tmp_path / "s.vcd"
    p.write_text(SAMPLE_VCD, encoding="utf-8")
    fst = tmp_path / "s.fst"
    import subprocess

    r = subprocess.run([vcd2fst, str(p), str(fst)], capture_output=True)
    if r.returncode != 0 or not fst.exists():
        pytest.skip("vcd2fst failed on this platform")
    out_vcd, warnings = to_vcd(str(fst))
    assert os.path.exists(out_vcd)
    wd = WaveData.from_vcd(out_vcd)
    # vcd2fst may drop never-toggling signals, so only check the essentials.
    assert len(wd.signals) >= 4
    assert wd.resolve("tb.clk") and wd.value_at(wd.resolve("tb.clk"), 5) == "1"


def test_gtkw_writer(sample, tmp_path):
    wd = WaveData.from_vcd(sample)
    out = tmp_path / "w.gtkw"
    write_gtkw(wd, [wd.resolve("tb.clk"), wd.resolve("tb.bus")], str(out))
    txt = out.read_text(encoding="utf-8")
    assert "[dumpfile]" in txt and "tb.clk" in txt and "tb.bus" in txt
    assert "[timestart] 0" in txt


# ---------------------------------------------------------------------------
# indexer (pyslang + regex fallback)
# ---------------------------------------------------------------------------

def _counter_project(tmp_path):
    dst = tmp_path / "counter"
    shutil.copytree(ROOT / "examples" / "counter", dst, ignore=shutil.ignore_patterns("runs"))
    return dst


def test_indexer_pyslang_and_regex(tmp_path, monkeypatch):
    from wavebridge.indexer import SourceIndex
    from wavebridge.run import run_project

    proj = _counter_project(tmp_path)
    run = run_project(str(proj), run_id="idx", quiet=True)
    assert run["status"] == "passed", run.get("summary")
    from wavebridge.session import RunSession

    s = RunSession(run["run_dir"])
    w = s.wave
    idx = s.index
    assert idx.engine == "pyslang"
    assert w is not None
    file_idx = idx.file_index("rtl/counter.v")
    toks = {(t["line"], t["text"]): t for t in file_idx["tokens"]}
    # port q on line 16 of counter.v has two instances
    q_tok = [t for t in file_idx["tokens"] if t["text"] == "q" and t["kind"] == "port"][0]
    assert len(q_tok["targets"]) == 2 and len(q_tok["instances"]) == 2
    paths = {w.get(t).path for t in q_tok["targets"]}
    assert paths == {"tb.dut.q", "tb.u_small.q"}
    # src attached to waveform signals
    sig_q = w.resolve("tb.dut.q")
    assert w.get(sig_q).src["file"] == "rtl/counter.v" and w.get(sig_q).src["line"] == 16
    # every token's line/col slices back to its text
    lines = (ROOT / "examples" / "counter" / "rtl" / "counter.v").read_text(encoding="utf-8").splitlines()
    for t in file_idx["tokens"]:
        assert lines[t["line"] - 1][t["col"]:t["end_col"]] == t["text"]

    # regex fallback
    monkeypatch.setenv("WAVEBRIDGE_NO_PYSLANG", "1")
    idx2 = SourceIndex(str(proj), ["rtl/counter.v", "tb/tb.v"], w.signals)
    assert idx2.engine == "regex"
    fi = idx2.file_index("rtl/counter.v")
    q2 = [t for t in fi["tokens"] if t["text"] == "q" and t["kind"] == "port"]
    assert q2 and len(q2[0]["targets"]) == 2
    for t in fi["tokens"]:
        assert lines[t["line"] - 1][t["col"]:t["end_col"]] == t["text"]


# ---------------------------------------------------------------------------
# run + session + HTTP server
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def counter_run(tmp_path_factory):
    from wavebridge.run import run_project

    base = tmp_path_factory.mktemp("wb")
    proj = base / "counter"
    shutil.copytree(ROOT / "examples" / "counter", proj, ignore=shutil.ignore_patterns("runs"))
    run = run_project(str(proj), run_id="t1", quiet=True)
    assert run["status"] == "passed", run.get("summary")
    return run


def test_run_json_shape(counter_run):
    run = counter_run
    for k in ("schema", "run_id", "project", "project_dir", "run_dir", "top", "backend", "waveform", "wave_file",
              "log_file", "sources", "exit_code", "status", "summary", "duration_s", "started_at", "finished_at", "uvm"):
        assert k in run, k
    assert run["waveform"] == "vcd" and run["wave_file"] == "wave.vcd"
    assert run["exit_code"] == 0 and run["uvm"]["is_uvm"] is False
    assert os.path.isfile(os.path.join(run["run_dir"], "run.json"))
    assert os.path.isfile(os.path.join(run["run_dir"], "sim.log"))
    assert os.path.isfile(os.path.join(run["run_dir"], "wave.vcd"))
    # saved run.json equals the returned dict
    on_disk = json.load(open(os.path.join(run["run_dir"], "run.json"), encoding="utf-8"))
    assert on_disk["run_id"] == "t1"


def test_compile_error_status(tmp_path):
    from wavebridge.run import run_project

    proj = tmp_path / "broken"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "bad.v").write_text("module bad(input a, output b); assign b = a +; endmodule\n", encoding="utf-8")
    (proj / "wavebridge.json").write_text(json.dumps({"name": "broken", "top": "bad", "backend": "iverilog", "sources": ["rtl/bad.v"]}), encoding="utf-8")
    run = run_project(str(proj), run_id="bad", quiet=True)
    assert run["status"] == "compile_error"
    assert run["exit_code"] != 0
    assert run["wave_file"] is None


def test_timeout_status(tmp_path):
    from wavebridge.run import run_project

    proj = tmp_path / "hang"
    proj.mkdir()
    (proj / "hang.v").write_text(
        "module hang; reg clk = 0; always #1 clk = ~clk; initial begin $dumpfile(\"h.vcd\"); $dumpvars(0, hang); end endmodule\n",
        encoding="utf-8",
    )
    (proj / "wavebridge.json").write_text(json.dumps({"name": "hang", "top": "hang", "backend": "iverilog", "sources": ["hang.v"]}), encoding="utf-8")
    run = run_project(str(proj), run_id="hang", quiet=True, timeout=1.5)
    assert run["status"] == "timeout", run.get("summary")
    assert "TIMEOUT" in open(os.path.join(run["run_dir"], "sim.log"), encoding="utf-8").read()


@pytest.fixture(scope="module")
def http_server(counter_run):
    from wavebridge.server import make_server

    srv = make_server(counter_run["run_dir"], port=0)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base
    srv.shutdown()
    srv.server_close()


def _get(url, timeout=10):
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_http_session_and_static(http_server):
    st, body = _get(http_server + "/api/session")
    assert st == 200
    d = json.loads(body)
    assert d["ok"] and d["run"]["run_id"] == "t1"
    assert d["wave"]["signal_count"] == 40 and d["wave"]["timescale"]["unit"] == "ps"
    assert d["wave"]["end"] == 171000
    assert len(d["sources"]) == 2
    assert d["index_engine"] in ("pyslang", "regex")

    st, html = _get(http_server + "/")
    assert st == 200 and b"WaveBridge" in html and b"wave-canvas" in html
    st, js = _get(http_server + "/app.js")
    assert st == 200 and b"WaveView" in js or b"addSignal" in js
    st, css = _get(http_server + "/style.css")
    assert st == 200 and b"--accent" in css
    st, js2 = _get(http_server + "/src/wave.js")
    assert st == 200 and b"export class WaveView" in js2


def test_http_signals_and_index(http_server):
    st, body = _get(http_server + "/api/signals?q=q")
    d = json.loads(body)
    assert st == 200 and d["ok"] and d["total"] == 40 and d["count"] == 6
    paths = {s["path"] for s in d["signals"]}
    assert "tb.dut.q" in paths
    q = [s for s in d["signals"] if s["path"] == "tb.dut.q"][0]
    assert q["width"] == 8 and q["msb"] == 7 and q["lsb"] == 0
    assert q["src"]["file"] == "rtl/counter.v" and q["src"]["line"] == 16

    st, body = _get(http_server + "/api/source-index?file=rtl/counter.v")
    idx = json.loads(body)
    assert st == 200 and idx["ok"] and idx["engine"] in ("pyslang", "regex")
    toks = [t for t in idx["tokens"] if t["text"] == "q" and t["kind"] == "port" and t["line"] == 16]
    assert len(toks) == 1 and len(toks[0]["targets"]) == 2
    for t in idx["tokens"]:
        assert 0 <= t["col"] < t["end_col"]

    st, body = _get(http_server + "/api/code?file=tb/tb.v")
    code = json.loads(body)
    assert st == 200 and code["ok"] and "module tb" in code["text"] and code["lines"] > 50


def test_http_wave_queries(http_server):
    st, body = _get(http_server + "/api/wave/changes?ids=2,3&start=0&end=171000")
    d = json.loads(body)
    assert st == 200 and d["ok"] and set(d["series"]) == {"2", "3"}
    q_series = d["series"]["2"]
    assert q_series[0][1] == "00000000" and any(v == "00001000" for _, v in q_series)
    # windowed: carried-in value first
    st, body = _get(http_server + "/api/wave/changes?ids=2&start=100000&end=120000")
    d = json.loads(body)
    first = d["series"]["2"][0]
    assert first[0] <= 100000 and first[1] == "00001000"

    st, body = _get(http_server + "/api/wave/value?ids=2,3&t=100000")
    d = json.loads(body)
    assert d["values"]["2"] == "00001000"

    st, body = _post(http_server + "/api/wave/sample", {"ids": ["2", "2"], "times": [0, 100000, 171000]})
    d = json.loads(body)
    assert st == 200 and d["times"] == [0, 100000, 171000]
    assert d["values"]["2"][1] == "00001000"

    st, body = _get(http_server + "/api/wave/stats?ids=2&start=0&end=171000")
    d = json.loads(body)
    assert d["stats"]["2"]["transitions"] == 13 and d["stats"]["2"]["max"] == 255 and d["stats"]["2"]["has_x"] is False

    st, body = _get(http_server + "/api/wave/edges?ids=2&kind=fall&start=0&end=171000")
    d = json.loads(body)
    assert d["edges"]["2"][0]["to"] == "11111110" or len(d["edges"]["2"]) >= 1

    st, body = _get(http_server + "/api/wave/changes?ids=2&start=0&end=171000&max=3")
    assert st == 413
    d = json.loads(body)
    assert d["ok"] is False and d["code"] == "too_many_changes"
    st, body = _get(http_server + "/api/wave/changes?ids=does_not_exist&start=0&end=100")
    assert st == 200 and json.loads(body)["series"] == {}


def test_http_log_and_gtkwave(http_server, counter_run):
    st, body = _get(http_server + "/api/log?tail=5")
    d = json.loads(body)
    assert st == 200 and d["ok"] and len(d["lines"]) == 5 and d["total_lines"] >= 10
    assert d["uvm"]["is_uvm"] is False and d["errors"] == []
    st, body = _get(http_server + "/api/log?grep=TEST%20PASSED")
    d = json.loads(body)
    assert len(d["lines"]) == 1 and "TEST PASSED" in d["lines"][0]["text"]
    st, body = _get(http_server + "/api/log?errors_only=1")
    assert json.loads(body)["lines"] == []

    st, body = _post(http_server + "/api/gtkwave", {"ids": ["2", "3"], "launch": False})
    d = json.loads(body)
    assert st == 200 and d["ok"] and d["gtkw"] == "wave.gtkw" and d["launched"] is False
    gtkw = os.path.join(counter_run["run_dir"], "wave.gtkw")
    assert os.path.exists(gtkw) and "tb.dut.q" in open(gtkw, encoding="utf-8").read()


def test_http_security_traversal_and_missing(http_server):
    for path in ("/api/code?file=../../Windows/win.ini", "/api/code?file=..%2F..%2Fsecret.txt",
                 "/api/source-index?file=../../x", "/web/../src/wavebridge/run.py", "/web/%2e%2e/%2e%2e/README.md"):
        st, body = _get(http_server + path)
        assert st in (400, 403, 404), (path, st)
        assert b"root:" not in body and b"import " not in body[:200] or st == 404
    st, body = _get(http_server + "/api/nope")
    assert st == 404 and json.loads(body)["ok"] is False
    st, body = _get(http_server + "/api/code")
    assert st == 400
    st, body = _get(http_server + "/api/wave/value?ids=2&t=abc")
    assert st == 400


# ---------------------------------------------------------------------------
# CLI (in-process)
# ---------------------------------------------------------------------------

def test_cli_wave_subcommands(counter_run, capsys):
    from wavebridge.cli import main

    rd = counter_run["run_dir"]
    assert main(["wave", rd, "summary", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["wave"]["signal_count"] == 40

    assert main(["wave", rd, "signals", "--q", "dut", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert all("dut" in s["path"] for s in out["signals"])

    assert main(["wave", rd, "value", "tb.dut.q", "--t", "100000", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["values"]["tb.dut.q"][0]["hex"] == "0x08"

    assert main(["wave", rd, "edges", "tb.clk", "--kind", "rise", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["edges"]) == 17 and out["edges"][0]["t"] == 5000

    assert main(["wave", rd, "stats", "tb.dut.q", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert list(out["stats"].values())[0]["transitions"] == 13

    assert main(["log", rd, "--grep", "TEST PASSED", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["lines"]) == 1

    assert main(["info", rd, "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run"]["run_id"] == "t1" and out["wave"]["signal_count"] == 40
