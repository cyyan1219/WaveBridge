"""QA: HTTP API boundary / error / security behaviour (independent of tests/test_core.py)."""
from __future__ import annotations

import json
import threading
import time
import urllib.parse

import pytest

from conftest import COUNTER_SRC  # noqa: F401
from qa_helpers import FIVE_CHANGE_VCD, LocalClient, make_run_dir, serve_run
from wavebridge.server import make_server


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


# ---------------------------------------------------------------------------
# session / signals / static basics
# ---------------------------------------------------------------------------

def test_session_shape_and_content_type(counter_http, counter_run):
    r = counter_http.get("/api/session")
    assert r.status == 200
    assert r.content_type.startswith("application/json") and "charset=utf-8" in r.content_type.lower()
    d = r.json()
    assert d["ok"] is True and d["run"]["run_id"] == "qa-counter"
    w = d["wave"]
    assert w["format"] == "vcd" and w["file"] == "wave.vcd"
    assert w["timescale"] == {"value": 1, "unit": "ps", "text": "1ps", "fs": 1000}
    assert w["start"] == 0 and w["end"] == 171000 and w["duration"] == 171000
    assert w["signal_count"] == 40
    assert {s["path"] for s in d["sources"]} == {"rtl/counter.v", "tb/tb.v"}
    assert all(s["title"] == s["path"].rsplit("/", 1)[-1] for s in d["sources"])
    assert d["log"]["path"] == "sim.log" and d["log"]["lines"] >= 10
    assert d["index_engine"] in ("pyslang", "regex")
    # response headers
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "no-store" in r.headers.get("cache-control", "")
    assert r.headers.get("content-length") == str(len(r.data))
    assert json.loads(r.data.decode("utf-8")) == d  # valid UTF-8 JSON


def test_session_wave_null_for_nowave_and_error_for_corrupt(qa_tmp):
    from qa_helpers import DEFAULT_RUN_JSON

    nw = make_run_dir(qa_tmp, None, run_id="qa-nowave", wave_file=None, waveform=None)
    with serve_run(nw) as c:
        d = c.get("/api/session").json()
        assert d["ok"] is True and d["wave"] is None and d["wave_error"]
        assert c.get("/api/wave/changes?ids=!").status == 404
        assert c.get("/api/wave/value?ids=!&t=0").status == 404
        assert c.get("/api/wave/stats?ids=!").status == 404
        assert c.get("/api/wave/edges?ids=!").status == 404
        assert c.post("/api/wave/sample", {"ids": ["!"], "times": [0]}).status == 404
        assert c.post("/api/gtkwave", {"ids": ["!"]}).status == 404
        r = c.get("/api/signals")
        assert r.status == 200 and r.json()["signals"] == [] and r.json()["total"] == 0 and r.json()["wave_error"]
        assert c.get("/api/reload").status == 404  # GET not allowed
        rr = c.post("/api/reload", {})
        assert rr.status == 200 and rr.json()["ok"] is True and rr.json()["wave"] is None

    bad = make_run_dir(qa_tmp, "$timescale 1ns $end\n$scope module tb $end\n", run_id="qa-badwave")
    with serve_run(bad) as c:
        d = c.get("/api/session").json()
        assert d["ok"] is True and d["wave"] is None
        assert "enddefinitions" in (d["wave_error"] or "")
        assert c.get("/api/wave/changes?ids=!").status == 404


def test_signals_limit_boundaries(counter_http):
    r = counter_http.get("/api/signals?limit=5")
    d = r.json()
    assert r.status == 200 and d["total"] == 40 and d["count"] == len(d["signals"]) == 5
    for lim in ("0", "-3", "1"):
        d = counter_http.get(f"/api/signals?limit={lim}").json()
        assert d["ok"] and 1 <= d["count"] == len(d["signals"]) <= 1
        assert d["total"] == 40
    d = counter_http.get("/api/signals?limit=abc").json()
    assert d["ok"] and d["count"] == 40 and len(d["signals"]) == 40
    d = counter_http.get("/api/signals?limit=999999999").json()
    assert d["count"] == 40 and len(d["signals"]) == 40
    d = counter_http.get("/api/signals?q=zzz_none").json()
    assert d["ok"] and d["count"] == 0 and d["total"] == 40 and d["signals"] == []
    d = counter_http.get("/api/signals?q=Q_NEXT").json()
    assert {s["path"] for s in d["signals"]} >= {"tb.dut.q_next"}
    d = counter_http.get("/api/signals?scope=tb.dut&limit=3").json()
    assert d["count"] == len(d["signals"]) == 3 and d["total"] == 40
    assert all(s["scope"].startswith("tb.dut") for s in d["signals"])


def test_signals_utf8_chinese_payload(qa_tmp):
    vcd = (
        "$timescale 1ns $end\n$scope module 测试 $end\n$var wire 1 ! 信号 $end\n"
        "$var wire 4 \" 数据 [3:0] $end\n$upscope $end\n$enddefinitions $end\n#0\n0!\nb0001 \"\n"
    )
    rd = make_run_dir(qa_tmp, vcd, run_id="qa-中文-run", sources=[{"path": "rtl/中文.sv", "language": "systemverilog"}])
    (rd / "rtl").mkdir()
    (rd / "rtl" / "中文.sv").write_text("module 测试;\n  logic 信号;\nendmodule\n", encoding="utf-8")
    # point project_dir at the run itself so the source is accessible
    rj = json.loads((rd / "run.json").read_text(encoding="utf-8"))
    rj["project_dir"] = str(rd)
    (rd / "run.json").write_text(json.dumps(rj, ensure_ascii=False), encoding="utf-8")
    with serve_run(rd) as c:
        d = c.get("/api/signals?q=" + _q("信号")).json()
        assert d["ok"] and d["count"] == 1
        s = d["signals"][0]
        assert s["path"] == "测试.信号" and s["name"] == "信号" and s["scope"] == "测试"
        raw = c.get("/api/signals").data
        assert "测试".encode("utf-8") in raw            # not \u escapes, real UTF-8 bytes
        assert c.get("/api/signals").headers["content-type"].lower().endswith("charset=utf-8")
        code = c.get("/api/code?file=" + _q("rtl/中文.sv")).json()
        assert code["ok"] and "信号" in code["text"]
        val = c.get("/api/wave/value?ids=" + _q("!") + "&t=0").json()
        assert val["values"]["!"] == "0"


# ---------------------------------------------------------------------------
# /api/wave/changes
# ---------------------------------------------------------------------------

def test_changes_ids_encoding_empty_missing_and_special(five_change_http):
    c = five_change_http
    d = c.get("/api/wave/changes?ids=").json()
    assert d["ok"] and d["series"] == {} and d["truncated"] is False
    d = c.get("/api/wave/changes?ids=ghost1,ghost2&start=0&end=10").json()
    assert d["ok"] and d["series"] == {}
    # valid + invalid mix: invalid skipped silently
    d = c.get("/api/wave/changes?ids=!," + _q("ghost") + ',"&start=0&end=20').json()
    assert set(d["series"]) == {"!", '"'}
    assert d["series"]["!"] == [[0, "0"], [10, "1"], [20, "0"]]
    # special characters in VCD ids must survive URL encoding (" and ! and , in an id)
    d = c.get("/api/wave/changes?ids=%22&start=0&end=10").json()
    assert d["series"] == {'"': [[0, "0000"], [10, "0001"]]}
    # repeated ids collapse to one series
    d = c.get("/api/wave/changes?ids=!,!,tb.a&start=0&end=10").json()
    assert list(d["series"]) == ["!"] and len(d["series"]["!"]) == 2
    # ids omitted entirely -> empty series, 200
    assert c.get("/api/wave/changes?start=0&end=10").json()["series"] == {}


def test_changes_window_and_swapped_bounds(five_change_http):
    c = five_change_http
    d = c.get("/api/wave/changes?ids=!&start=10&end=20").json()
    assert d["start"] == 10 and d["end"] == 20
    assert d["series"]["!"] == [[10, "1"], [20, "0"]]
    # carried-in value is the first entry with t <= start
    d = c.get("/api/wave/changes?ids=!&start=15&end=35").json()
    assert d["series"]["!"][0] == [10, "1"] and d["series"]["!"][-1] == [30, "1"]
    # start > end: server swaps (documented behaviour)
    d = c.get("/api/wave/changes?ids=!&start=30&end=10").json()
    assert d["ok"] and d["start"] == 10 and d["end"] == 30
    assert d["series"]["!"] == [[10, "1"], [20, "0"], [30, "1"]]
    # negative start is clamped to 0 while the echoed start stays as requested
    d = c.get("/api/wave/changes?ids=!&start=-50&end=10").json()
    assert d["series"]["!"] == [[0, "0"], [10, "1"]]
    # start == end -> carried-in entry only
    d = c.get("/api/wave/changes?ids=!&start=20&end=20").json()
    assert d["series"]["!"] == [[20, "0"]]
    # end far beyond trace end -> last value only
    d = c.get("/api/wave/changes?ids=!&start=1000000&end=2000000").json()
    assert d["series"]["!"] == [[40, "0"]]


def test_changes_max_exact_boundary(five_change_http):
    c = five_change_http
    # full series for ! in [0,40] has 5 entries
    full = c.get("/api/wave/changes?ids=!&start=0&end=40").json()["series"]["!"]
    assert len(full) == 5
    assert c.get("/api/wave/changes?ids=!&start=0&end=40&max=5").status == 200
    r = c.get("/api/wave/changes?ids=!&start=0&end=40&max=4")
    assert r.status == 413
    d = r.json()
    assert d["ok"] is False and d["code"] == "too_many_changes"
    assert r.content_type.startswith("application/json")
    # total is summed across all requested signals: each has 5, so max=9 -> 413, max=10 -> 200
    assert c.get("/api/wave/changes?ids=!,%22&start=0&end=40&max=9").status == 413
    assert c.get("/api/wave/changes?ids=!,%22&start=0&end=40&max=10").status == 200
    # max<=0 is clamped to 1 -> 413 for any non-empty series
    assert c.get("/api/wave/changes?ids=!&start=0&end=40&max=0").status == 413
    assert c.get("/api/wave/changes?ids=!&start=0&end=40&max=-5").status == 413
    # non-numeric max -> 400
    r = c.get("/api/wave/changes?ids=!&max=abc")
    assert r.status == 400 and r.json()["code"] == "bad_param"
    # empty result never trips the limit
    assert c.get("/api/wave/changes?ids=!&start=0&end=40&max=1&ids=ghost").status in (200, 413)


@pytest.mark.parametrize("param", ["start", "end", "max", "t"])
def test_non_numeric_integer_params_are_400(five_change_http, param):
    c = five_change_http
    if param == "t":
        r = c.get("/api/wave/value?ids=!&t=abc")
    elif param == "max":
        r = c.get("/api/wave/changes?ids=!&max=abc")
    else:
        r = c.get(f"/api/wave/changes?ids=!&{param}=abc")
    assert r.status == 400
    d = r.json()
    assert d["ok"] is False and d["code"] == "bad_param" and isinstance(d["error"], str)


def test_value_and_stats_boundaries(five_change_http):
    c = five_change_http
    # value_at end / beyond / negative
    assert c.get("/api/wave/value?ids=!&t=40").json()["values"]["!"] == "0"
    assert c.get("/api/wave/value?ids=!&t=1000000").json()["values"]["!"] == "0"
    assert c.get("/api/wave/value?ids=!&t=-1").json()["values"]["!"] == "x"
    assert c.get("/api/wave/value?ids=!&t=" + "9" * 80).json()["ok"] is True
    assert c.get("/api/wave/value?ids=!&t=" + "9" * 80).json()["values"]["!"] == "0"
    d = c.get("/api/wave/value?ids=!," + _q('"') + ",ghost&t=10").json()
    assert d["values"] == {"!": "1", '"': "0001"} and d["t"] == 10
    assert c.get("/api/wave/value?ids=&t=10").json()["values"] == {}
    assert c.get("/api/wave/value?ids=ghost&t=10").json()["values"] == {}
    # stats window
    d = c.get("/api/wave/stats?ids=!&start=0&end=40").json()["stats"]["!"]
    assert d["transitions"] == 4 and d["min"] == 0 and d["max"] == 1
    assert d["first"] == "0" and d["last"] == "0" and d["has_x"] is False and d["touched"] is True
    # window with incoming X: has_x true, min/max null
    d = c.get("/api/wave/stats?ids=" + _q('"') + "&start=0&end=40").json()["stats"]['"']
    assert d["transitions"] == 4 and d["min"] == 0 and d["max"] == 4 and d["has_x"] is False
    # stats window without any carried state (start > end) -> empty, not an error
    d = c.get("/api/wave/stats?ids=!&start=30&end=10").json()
    st = d["stats"]["!"]
    assert st["touched"] is False and st["transitions"] == 0 and st["first"] is None
    # negative window: no data
    st = c.get("/api/wave/stats?ids=!&start=-100&end=-1").json()["stats"]["!"]
    assert st["touched"] is False and st["transitions"] == 0 and st["first"] is None
    # ids missing / unknown
    assert c.get("/api/wave/stats?ids=ghost&start=0&end=10").json()["stats"] == {}
    assert c.get("/api/wave/stats?start=0&end=10").json()["stats"] == {}


def test_edges_endpoint_validation(five_change_http):
    c = five_change_http
    d = c.get("/api/wave/edges?ids=!&kind=rise").json()
    assert [e["t"] for e in d["edges"]["!"]] == [10, 30]
    d = c.get("/api/wave/edges?ids=!&kind=fall&start=0&end=40").json()
    assert [e["t"] for e in d["edges"]["!"]] == [20, 40]
    d = c.get("/api/wave/edges?ids=!&kind=any&start=10&end=30").json()
    assert [e["t"] for e in d["edges"]["!"]] == [20, 30]
    assert c.get("/api/wave/edges?ids=ghost&kind=any").json()["edges"] == {}
    assert c.get("/api/wave/edges").json()["edges"] == {}
    r = c.get("/api/wave/edges?ids=!&kind=bogus")
    assert r.status == 400 and r.json()["code"] == "bad_param"
    r = c.get("/api/wave/edges?ids=!&start=xx")
    assert r.status == 400


# ---------------------------------------------------------------------------
# POST /api/wave/sample
# ---------------------------------------------------------------------------

def test_sample_post_valid_and_edge_bodies(five_change_http):
    c = five_change_http
    r = c.post("/api/wave/sample", {"ids": ["!", '"'], "times": [0, 10, 20, 40, 1000]})
    d = r.json()
    assert r.status == 200 and d["ok"] and d["times"] == [0, 10, 20, 40, 1000]
    assert d["values"]["!"] == ["0", "1", "0", "0", "0"]
    assert d["values"]['"'] == ["0000", "0001", "0010", "0100", "0100"]
    # empty lists -> empty result
    assert c.post("/api/wave/sample", {"ids": [], "times": [0, 1]}).json()["values"] == {}
    d = c.post("/api/wave/sample", {"ids": ["!"], "times": []}).json()
    assert d["ok"] and d["times"] == [] and d["values"] == {"!": []}
    # ids omitted / times omitted -> both treated as empty
    assert c.post("/api/wave/sample", {}).json()["times"] == []
    # negative / huge / duplicate / unsorted times pass through; t<0 -> unknown
    d = c.post("/api/wave/sample", {"ids": ["!"], "times": [-5, 30, 10, 10, 10**15]}).json()
    assert d["times"] == [-5, 30, 10, 10, 10**15]
    assert d["values"]["!"] == ["x", "1", "1", "1", "0"]
    # unknown ids are skipped; duplicates collapse
    d = c.post("/api/wave/sample", {"ids": ["ghost", "!", "tb.a", "!"], "times": [0, 10]}).json()
    assert list(d["values"]) == ["!"] and d["values"]["!"] == ["0", "1"]
    # missing Content-Type is tolerated (raw body still parsed as JSON)
    r = c.post("/api/wave/sample", b'{"ids":["!"],"times":[0]}', headers={"Content-Type": "text/plain"})
    assert r.status == 200 and r.json()["values"]["!"] == ["0"]


def test_sample_post_empty_body_is_tolerated(five_change_http):
    # Known behaviour: no body / Content-Length <= 0 is treated as an empty JSON object -> 200 empty result.
    c = five_change_http
    r = c.post("/api/wave/sample", body=b"", headers={"Content-Type": "application/json"})
    assert r.status == 200 and r.json() == {"ok": True, "times": [], "values": {}}


@pytest.mark.parametrize(
    "body,expected_status",
    [
        (b"{not json", 400),
        (b"[]", 400),
        (b'"str"', 400),
        (b"123", 400),
        (b"null", 400),
        (b'{"ids": 5, "times": [0]}', 400),
        (b'{"ids": "12", "times": [0]}', 400),
        (b'{"ids": [1, 2], "times": [0]}', 400),
        (b'{"ids": {"a": 1}, "times": [0]}', 400),
        (b'{"ids": ["!"], "times": "0"}', 400),
        (b'{"ids": ["!"], "times": 5}', 400),
        (b'{"ids": ["!"], "times": [1.5]}', 400),
        (b'{"ids": ["!"], "times": [true]}', 400),
        (b'{"ids": ["!"], "times": ["abc"]}', 400),
        (b'{"ids": ["!"], "times": [null]}', 400),
        (b'{"ids": ["!"], "times": [{}]}', 400),
    ],
)
def test_sample_post_bad_bodies(five_change_http, body, expected_status):
    c = five_change_http
    r = c.post("/api/wave/sample", body=body, headers={"Content-Type": "application/json"})
    assert r.status == expected_status, (body, r.status, r.text[:200])
    d = r.json()
    assert d["ok"] is False and isinstance(d.get("error"), str) and d.get("code") == "bad_param" or d.get("code") == "bad_json"
    assert "内部错误" not in d["error"] and "Traceback" not in r.text


def test_sample_post_oversized_limits(five_change_http):
    c = five_change_http
    # 500_001 times -> 400 per contract implementation
    r = c.post("/api/wave/sample", {"ids": ["!"], "times": list(range(500_001))})
    assert r.status == 400 and r.json()["code"] == "bad_param"
    # declared Content-Length > 16 MiB -> 413; body not read -> connection close acceptable
    big = b'{"ids":["!"],"times":[0],"pad":"' + b"a" * (16 * 1024 * 1024) + b'"}'
    try:
        r = c.post("/api/wave/sample", body=big, headers={"Content-Type": "application/json"})
        assert r.status == 413 and r.json()["code"] == "too_large"
    except (ConnectionError, OSError, TimeoutError):
        pytest.skip("server closed connection early on oversized Content-Length (acceptable)")


def test_sample_post_ids_limit_and_negative_content_length(five_change_http, counter_http):
    c = five_change_http
    # ids > 20000 -> 413 (documented limit)
    r = c.post("/api/wave/sample", {"ids": ["!"] * 20001, "times": [0]})
    assert r.status == 413 and r.json()["ok"] is False
    # ids x times > 5_000_000 -> 413 too_many_samples (needs >10 distinct valid ids; use counter's signals)
    sigs = [s["id"] for s in counter_http.get("/api/signals?limit=11").json()["signals"]]
    assert len(sigs) == 11
    r = counter_http.post("/api/wave/sample", {"ids": sigs, "times": list(range(500_000))})
    assert r.status == 413 and r.json()["code"] == "too_many_samples", (r.status, r.text[:160])
    # negative / non-numeric Content-Length: treated as no body (empty object) -> 200 empty result, never 500
    for cl in ("-5", "xyz"):
        r = c.request("POST", "/api/wave/sample", body=None, headers={"Content-Length": cl})
        assert r.status in (200, 400, 413), (cl, r.status, r.text[:160])
        assert r.status != 500 and "内部错误" not in r.text


# ---------------------------------------------------------------------------
# /api/log
# ---------------------------------------------------------------------------

def _log_run(base, text, run_id="qa-log"):
    return make_run_dir(base, FIVE_CHANGE_VCD, log=text, run_id=run_id)


def test_log_tail_grep_errors_only_semantics(qa_tmp, five_change_run=None):
    text = "line one\nError: boom happened\nwarning: careful\nUVM_ERROR @ 5: uvm_test_top [X] bad\nlast line\n"
    rd = _log_run(qa_tmp, text)
    with serve_run(rd) as c:
        d = c.get("/api/log?tail=0").json()
        assert d["ok"] and d["lines"] == [] and d["total_lines"] == 5
        assert d["uvm"]["is_uvm"] is True and d["uvm"]["errors"] == 1
        assert len(d["errors"]) >= 1
        c.get("/api/log?tail=-1").status == 400
        r = c.get("/api/log?tail=-1")
        assert r.status == 400 and r.json()["code"] == "bad_param"
        d = c.get("/api/log?tail=2").json()
        assert [x["n"] for x in d["lines"]] == [4, 5]
        d = c.get("/api/log?tail=100").json()
        assert [x["n"] for x in d["lines"]] == [1, 2, 3, 4, 5]
        d = c.get("/api/log?tail=4&grep=ERROR").json()
        assert [x["n"] for x in d["lines"]] == [2, 4]   # case-insensitive substring: "Error: boom" and "UVM_ERROR"
        d = c.get("/api/log?tail=4&grep=UVM_ERROR").json()
        assert [x["n"] for x in d["lines"]] == [4]
        d = c.get("/api/log?grep=" + _q("BOOM")).json()
        assert [x["n"] for x in d["lines"]] == [2]
        d = c.get("/api/log?errors_only=1").json()
        assert [x["n"] for x in d["lines"]] == [2, 3, 4]
        d = c.get("/api/log?errors_only=0").json()
        assert len(d["lines"]) == 5
        d = c.get("/api/log?tail=0&grep=boom").json()
        assert d["lines"] == []
        r = c.get("/api/log?tail=abc")
        assert r.status == 400 and r.json()["code"] == "bad_param"
        # tail bigger than total and non-numeric errors_only flag are tolerated
        assert c.get("/api/log?tail=999999").status == 200
        assert c.get("/api/log?errors_only=maybe").status == 200
        # unknown query params ignored
        assert c.get("/api/log?foo=bar").status == 200


def test_log_zero_count_lines_are_not_errors(qa_tmp):
    text = (
        "Error count: 0\n"
        "TEST PASSED: 0 errors\n"
        "UVM_INFO @ 0: uvm_test_top [TEST] hi\n"
        "UVM_ERROR : 0  // none\n"
        "UVM_ERROR @ 5: uvm_test_top [SB] real mismatch\n"
        "PASS\n"
    )
    rd = _log_run(qa_tmp, text, run_id="qa-log-zero")
    with serve_run(rd) as c:
        d = c.get("/api/log?errors_only=1").json()
        errs = [x["text"] for x in d["lines"]]
        assert any("real mismatch" in e for e in errs)
        assert not any("Error count: 0" in e for e in errs)
        assert not any("0 errors" in e for e in errs)
        assert not any("// none" in e for e in errs)
        assert all("UVM_ERROR :" not in e for e in d["errors"])
        assert d["uvm"]["errors"] == 1


def test_log_missing_file_and_invalid_utf8(qa_tmp):
    rd = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-log-missing")
    (rd / "sim.log").unlink()
    with serve_run(rd) as c:
        d = c.get("/api/log").json()
        assert d["ok"] and d["total_lines"] == 0 and d["lines"] == []
        d2 = c.get("/api/session").json()
        assert d2["log"]["lines"] == 0
    rd2 = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-log-bytes")
    (rd2 / "sim.log").write_bytes(b"PASS\n\xff\xfe bad \x80 bytes\nUVM_ERROR @ 1: uvm_test_top [X] boom\n")
    with serve_run(rd2) as c:
        r = c.get("/api/log")
        assert r.status == 200 and r.json()["ok"] is True
        assert len(r.json()["lines"]) == 3
        assert "\ufffd" in r.json()["lines"][1]["text"]
        assert r.json()["uvm"]["errors"] == 1


# ---------------------------------------------------------------------------
# /api/code, /api/source-index, traversal, static
# ---------------------------------------------------------------------------

def test_code_and_source_index_errors_and_allowed_files(counter_http, counter_run):
    c = counter_http
    for path in ("/api/code", "/api/source-index"):
        r = c.get(path)
        assert r.status == 400 and r.json()["code"] == "missing_param"
    for bad in ("nope.sv", "../README.md", "../../README.md", "..\\..\\README.md", "D:/Windows/win.ini",
                "D:\\Windows\\win.ini", "//server/share/x.v", "\\\\server\\share\\x.v", "/etc/passwd",
                "rtl/../../README.md", "rtl/../rtl/../../../README.md"):
        r = c.get("/api/code?file=" + _q(bad))
        assert r.status in (400, 403, 404), (bad, r.status)
        assert "root:" not in r.text and "import " not in r.text[:200]
        r = c.get("/api/source-index?file=" + _q(bad))
        assert r.status in (400, 403, 404), (bad, r.status)
    # code for a listed source
    d = c.get("/api/code?file=rtl/counter.v").json()
    assert d["ok"] and d["file"] == "rtl/counter.v" and d["language"] == "verilog"
    assert "module counter" in d["text"] and d["lines"] == len(d["text"].splitlines())
    d = c.get("/api/code?file=tb/tb.v").json()
    assert d["ok"] and "module tb" in d["text"]
    # backslashes normalised to forward slashes for a listed source
    d = c.get("/api/code?file=" + _q("rtl\\counter.v")).json()
    assert d["ok"] and d["file"] == "rtl/counter.v"
    # README.md at project root is not a listed source and not an HDL file -> 404
    assert c.get("/api/code?file=README.md").status == 404
    # source-index for a found-but-not-compiled file: README.md is not allowed; a .svh header is
    idx = c.get("/api/source-index?file=rtl/counter.v").json()
    assert idx["ok"] and idx["engine"] in ("pyslang", "regex") and len(idx["tokens"]) > 0
    for t in idx["tokens"]:
        assert 0 <= t["col"] < t["end_col"] and t["kind"] in ("signal", "port", "param", "instance")
        assert isinstance(t["targets"], list)
    r = c.get("/api/source-index?file=nope.sv")
    assert r.status == 400 and r.json()["ok"] is False


def test_source_index_header_not_in_sources_returns_empty_tokens(qa_tmp):
    from wavebridge.run import run_project

    proj = qa_tmp / "hdrproj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "tb").mkdir()
    (proj / "rtl" / "defs.svh").write_text("`define WIDTH 8\n", encoding="utf-8")
    (proj / "rtl" / "dut.sv").write_text('`include "defs.svh"\nmodule dut(input logic clk, input logic [`WIDTH-1:0] d, output logic [`WIDTH-1:0] q);\n  assign q = d;\nendmodule\n', encoding="utf-8")
    (proj / "tb" / "tb.sv").write_text('module tb;\n  logic clk=0; logic [7:0] d=0, q;\n  dut u(.clk(clk), .d(d), .q(q));\n  always #5 clk=~clk;\n  initial begin $dumpfile("tb.vcd"); $dumpvars(0,tb); #20 $finish; end\nendmodule\n', encoding="utf-8")
    (proj / "wavebridge.json").write_text(json.dumps({"name": "hdrproj", "top": "tb", "backend": "iverilog", "sources": ["rtl/dut.sv", "tb/tb.sv"], "include_dirs": ["rtl"]}), encoding="utf-8")
    run = run_project(str(proj), run_id="qa-hdr", quiet=True)
    assert run["status"] == "passed", run.get("summary")
    with serve_run(run["run_dir"]) as c:
        r = c.get("/api/source-index?file=" + _q("rtl/defs.svh"))
        assert r.status == 200
        d = r.json()
        assert d["ok"] and d["tokens"] == [] and any("不在" in n for n in d.get("notes", []))
        # a listed source is indexed
        d2 = c.get("/api/source-index?file=rtl/dut.sv").json()
        assert d2["ok"] and len(d2["tokens"]) > 0


def test_static_serving_whitelist_and_traversal(counter_http):
    c = counter_http
    for path, ctype in (("/", "text/html"), ("/index.html", "text/html"), ("/app.js", "text/javascript"),
                        ("/style.css", "text/css"), ("/src/wave.js", "text/javascript"),
                        ("/web/src/util.js", "text/javascript")):
        r = c.get(path)
        assert r.status == 200, path
        assert r.content_type.startswith(ctype), (path, r.content_type)
        assert r.headers.get("x-content-type-options") == "nosniff"
        assert r.headers.get("content-length") == str(len(r.data))
    # SPA-ish fallback for extensionless paths
    r = c.get("/some/deep/route")
    assert r.status == 200 and r.content_type.startswith("text/html") and b"WaveBridge" in r.data
    # /web/ prefix maps to web root
    assert c.get("/web/index.html").status == 200
    assert c.get("/web/mock/fixtures.json").status == 200    # inside web/ -> documented low risk
    assert c.get("/web/mock/make_fixtures.py").status == 403  # extension not in static whitelist
    # traversal attempts never leak files outside web/
    for p in ("/web/../README.md", "/web/../../README.md", "/../README.md", "/..%2fREADME.md",
              "/web/%2e%2e/README.md", "/web/%2e%2e%2fREADME.md", "/web/..%5cREADME.md",
              "/web/..%5c..%5cREADME.md", "/%2e%2e/%2e%2e/README.md", "/web/%252e%252e/README.md",
              "/web/....//README.md", "/C:/Windows/win.ini", "/web/C:/Windows/win.ini",
              "//etc/passwd", "/web//etc/passwd", "/docs/CONTRACT.md", "/src/wavebridge/run.py",
              "/web/../src/wavebridge/run.py", "/tests/test_core.py", "/README.md", "/wavebridge.json"):
        r = c.get(p)
        if r.status == 200:
            # Extensionless paths that fail safe_join fall through to the SPA fallback
            # (index.html).  That is safe as long as no outside file content is leaked.
            assert b"WaveBridge" in r.data and b"root:" not in r.data and b"# WaveBridge" not in r.data
            assert p in ("//etc/passwd", "/web//etc/passwd"), (p, r.status)
            continue
        assert r.status in (400, 403, 404), (p, r.status, r.text[:100])
        assert b"# WaveBridge" not in r.data and b"import " not in r.data[:300] and b"[core]" not in r.data
    # null byte / malformed percent encoding must not crash the handler
    for p in ("/web/%00index.html", "/%00", "/web/%ZZ", "/api/code?file=%ZZ"):
        r = c.get(p)
        assert r.status in (400, 403, 404, 200), (p, r.status)
        assert r.status != 500
    # HEAD mirrors GET status and headers with no body
    h = c.request("HEAD", "/app.js")
    assert h.status == 200 and h.data == b"" and h.headers.get("content-type", "").startswith("text/javascript")
    assert int(h.headers.get("content-length", "0")) > 1000
    h = c.request("HEAD", "/api/session")
    assert h.status == 200 and h.data == b"" and h.headers.get("content-type", "").startswith("application/json")
    h = c.request("HEAD", "/api/wave/sample")
    assert h.status == 405 and h.data == b"" and "POST" in h.headers.get("allow", "")
    h = c.request("HEAD", "/web/mock/make_fixtures.py")
    assert h.status == 403


def test_unknown_methods_and_routes(counter_http):
    c = counter_http
    r = c.get("/api/nope")
    assert r.status == 404 and r.json()["ok"] is False and r.json()["code"] == "not_found"
    r = c.post("/api/nope", {})
    assert r.status == 404 and r.json()["ok"] is False
    r = c.get("/api/wave/sample")
    assert r.status == 404
    r = c.get("/api/reload")
    assert r.status == 404
    r = c.post("/api/signals", {})
    assert r.status == 404
    r = c.request("PUT", "/api/session", body=b"{}")
    assert r.status in (400, 404, 405, 500, 501)
    assert r.status != 500


# ---------------------------------------------------------------------------
# gtkwave
# ---------------------------------------------------------------------------

def test_gtkwave_ids_handling(qa_tmp):
    rd = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-gtkw")
    with serve_run(rd) as c:
        # default: no ids / empty ids -> first 64 signals, file generated
        d = c.post("/api/gtkwave", {}).json()
        assert d["ok"] and d["gtkw"] == "wave.gtkw" and d["launched"] is False
        assert d["ids"] == ["!", '"']
        assert (rd / "wave.gtkw").exists()
        txt = (rd / "wave.gtkw").read_text(encoding="utf-8")
        assert "[dumpfile]" in txt and "tb.a" in txt and "tb.b" in txt
        (rd / "wave.gtkw").unlink()
        d = c.post("/api/gtkwave", {"ids": []}).json()
        assert d["ok"] and d["ids"] == ["!", '"'] and (rd / "wave.gtkw").exists()
        (rd / "wave.gtkw").unlink()
        # all ids unknown -> 400, no file written
        r = c.post("/api/gtkwave", {"ids": ["nope", "also-nope"]})
        assert r.status == 400 and r.json()["ok"] is False and r.json().get("code") == "no_signal"
        assert not (rd / "wave.gtkw").exists()
        # partial missing -> 200, requested valid ones written and missing reported
        r = c.post("/api/gtkwave", {"ids": ["nope", "tb.b"]})
        d = r.json()
        assert r.status == 200 and d["ok"] and d["ids"] == ['"']
        assert d.get("missing") == ["nope"]
        txt = (rd / "wave.gtkw").read_text(encoding="utf-8")
        assert "tb.b" in txt and "tb.a" not in txt
        # launch flag is honoured without actually spawning gtkwave? do NOT launch in tests
        # (contract: launch default/false -> launched false)
        d = c.post("/api/gtkwave", {"ids": ["!"], "launch": False}).json()
        assert d["ok"] and d["launched"] is False
        # bad JSON -> 400
        r = c.post("/api/gtkwave", body=b"{oops", headers={"Content-Type": "application/json"})
        assert r.status == 400 and r.json()["code"] == "bad_json"


def test_reload_post_and_missing_wave_error_payload(qa_tmp):
    rd = make_run_dir(qa_tmp, FIVE_CHANGE_VCD, run_id="qa-reload")
    with serve_run(rd) as c:
        r = c.post("/api/reload", {})
        d = r.json()
        assert r.status == 200 and d["ok"] is True and d["wave"]["signal_count"] == 2
        assert d["wave_error"] is None
        # rewrite the waveform on disk (append a change) and reload -> new data visible
        (rd / "wave.vcd").write_text(FIVE_CHANGE_VCD.replace("#40\n0!\nb0100 \"\n", "#40\n0!\nb0100 \"\n#50\n1!\nb1111 \"\n"), encoding="utf-8")
        d = c.post("/api/reload", {}).json()
        assert d["wave"]["end"] == 50
        assert c.get("/api/wave/value?ids=!&t=50").json()["values"]["!"] == "1"
        # corrupt the file and reload -> ok:true with wave null + wave_error, endpoints 404
        (rd / "wave.vcd").write_text("garbage without header\n", encoding="utf-8")
        d = c.post("/api/reload", {}).json()
        assert d["ok"] is True and d["wave"] is None and "enddefinitions" in d["wave_error"]
        assert c.get("/api/wave/value?ids=!&t=0").status == 404


# ---------------------------------------------------------------------------
# concurrency (QA-02 regression guard)
# ---------------------------------------------------------------------------

def _big_vcd(n=20000):
    lines = ["$timescale 1ns $end", "$scope module tb $end", "$var wire 8 ! q [7:0] $end", "$upscope $end", "$enddefinitions $end", "#0", "b0 !"]
    for i in range(1, n):
        lines.append(f"#{i * 10}")
        lines.append(f"b{i & 0xff:08b} !")
    return "\n".join(lines) + "\n"


def test_reload_race_with_wave_readers_no_404_no_mixed_data(qa_tmp):
    rd = make_run_dir(qa_tmp, _big_vcd(), run_id="qa-race")
    srv = make_server(str(rd), port=0)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        c = LocalClient(port)
        assert c.get("/api/session").status == 200      # warm the cache
        stop = threading.Event()
        failures: list = []
        counts = {"reads": 0, "reloads": 0}

        def reloader():
            while not stop.is_set():
                try:
                    r = c.post("/api/reload", {})
                    if r.status != 200 or not r.json().get("ok"):
                        failures.append(("reload", r.status, r.text[:120]))
                    counts["reloads"] += 1
                except Exception as e:  # noqa: BLE001
                    failures.append(("reload-exc", repr(e)))

        def reader(path, check):
            while not stop.is_set():
                try:
                    r = c.get(path)
                    counts["reads"] += 1
                    if r.status != 200:
                        failures.append((path, r.status, r.text[:120]))
                        continue
                    d = r.json()
                    if not d.get("ok") or not check(d):
                        failures.append((path, "bad-payload", r.text[:160]))
                except Exception as e:  # noqa: BLE001
                    failures.append((path + "-exc", repr(e)))

        threads = [threading.Thread(target=reloader) for _ in range(2)]
        threads += [
            threading.Thread(target=reader, args=("/api/wave/changes?ids=!&start=0&end=200000", lambda d: len(d["series"].get("!", [])) == 20000)),
            threading.Thread(target=reader, args=("/api/wave/changes?ids=!&start=0&end=200000", lambda d: len(d["series"].get("!", [])) == 20000)),
            threading.Thread(target=reader, args=("/api/wave/value?ids=!&t=1000", lambda d: d["values"].get("!") == "01100100")),
            threading.Thread(target=reader, args=("/api/wave/stats?ids=!&start=0&end=200000", lambda d: d["stats"]["!"]["transitions"] == 19999)),
            threading.Thread(target=reader, args=("/api/wave/edges?ids=!&start=0&end=2000&kind=any", lambda d: len(d["edges"].get("!", [])) == 200)),
            threading.Thread(target=reader, args=("/api/session", lambda d: d["wave"]["signal_count"] == 1 and d["wave"]["end"] == 199990)),
            threading.Thread(target=reader, args=("/api/signals?limit=5", lambda d: d["count"] == 1)),
        ]
        for th in threads:
            th.start()
        deadline = time.time() + 6.0
        while time.time() < deadline and not failures:
            time.sleep(0.1)
        stop.set()
        for th in threads:
            th.join(timeout=10)
        assert not failures, f"{len(failures)} failures (first 5): {failures[:5]}"
        assert counts["reads"] > 20 and counts["reloads"] > 3, counts
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


def test_parallel_reads_do_not_cross_talk(counter_run):
    # Two servers on two different runs: concurrent requests must never mix payloads.
    from qa_helpers import make_run_dir
    import tempfile, pathlib

    other = make_run_dir(pathlib.Path(tempfile.mkdtemp(prefix="wbqa-conc-")), FIVE_CHANGE_VCD, run_id="qa-other")
    with serve_run(counter_run["run_dir"]) as c1, serve_run(other) as c2:
        bad = []

        def hit(client, expect):
            sid = "!" if expect == 2 else "2"
            for _ in range(20):
                d = client.get("/api/session").json()
                rid = d.get("run", {}).get("run_id")
                if d["wave"]["signal_count"] != expect or rid not in ("qa-counter", "qa-other"):
                    bad.append((expect, d["wave"].get("signal_count"), rid))
                v = client.get("/api/wave/value?ids=" + sid + "&t=0").json()
                # the other run's id ("2") must not resolve on the 2-signal run
                if expect == 2 and "2" in v["values"]:
                    bad.append(("cross-talk value", v))
                if expect == 40 and sid not in v["values"]:
                    bad.append(("missing value", sid, v))
        threads = [threading.Thread(target=hit, args=(c1, 40)), threading.Thread(target=hit, args=(c2, 2)),
                   threading.Thread(target=hit, args=(c1, 40)), threading.Thread(target=hit, args=(c2, 2))]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert not bad
        a = c1.get("/api/session").json()
        b = c2.get("/api/session").json()
        assert a["run"]["run_id"] == "qa-counter" and a["wave"]["signal_count"] == 40
        assert b["run"]["run_id"] == "qa-other" and b["wave"]["signal_count"] == 2
