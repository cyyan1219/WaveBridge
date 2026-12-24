"""QA: run/config/CLI robustness (subprocess-level, isolated tmp projects)."""
from __future__ import annotations

import json
import os
import shutil
import sys

import pytest

from conftest import COUNTER_SRC, ROOT
from qa_helpers import make_run_dir, run_cli, write_project

TB_SIMPLE = (
    "module tb;\n"
    "  reg clk = 0;\n"
    "  reg [3:0] c = 0;\n"
    "  always #5 clk = ~clk;\n"
    "  always @(posedge clk) c <= c + 1;\n"
    '  initial begin $dumpfile("tb.vcd"); $dumpvars(0, tb); #60 $finish; end\n'
    "endmodule\n"
)


def _cfg(name="t", top="tb", **kw):
    d = {"name": name, "top": top, "backend": "iverilog", "sources": ["tb.v"]}
    d.update(kw)
    return d


# ---------------------------------------------------------------------------
# error handling: clear message + non-zero exit, no traceback
# ---------------------------------------------------------------------------

def test_run_nonexistent_project_is_clean_error(tmp_path):
    missing = tmp_path / "does-not-exist"
    rc, out, err = run_cli(["run", str(missing), "--json"])
    assert rc == 2, (rc, out[-300:], err[-300:])
    assert "Traceback" not in err
    assert "不存在" in err or "not exist" in err.lower()
    assert not missing.exists(), "run must not create the missing project directory"
    assert out.strip() == ""


def test_run_empty_project_is_clean_error(tmp_path):
    proj = tmp_path / "empty"
    proj.mkdir()
    rc, out, err = run_cli(["run", str(proj)])
    assert rc == 2 and "Traceback" not in err
    # an error must be reported, and no fake run dir may be produced
    assert err.strip() and not list(proj.glob("runs/*"))


def test_run_missing_source_file_is_clean_error(tmp_path):
    proj = write_project(tmp_path, {}, _cfg(name="ms", sources=["nope.v"]), name="ms")
    rc, out, err = run_cli(["run", str(proj)])
    assert rc == 2 and "Traceback" not in err
    assert "nope.v" in err
    assert not list(proj.glob("runs/*"))


def test_run_malformed_config_json_is_clean_error(tmp_path):
    proj = tmp_path / "badcfg"
    proj.mkdir()
    (proj / "tb.v").write_text(TB_SIMPLE, encoding="utf-8")
    (proj / "wavebridge.json").write_text("{ not json", encoding="utf-8")
    rc, out, err = run_cli(["run", str(proj)])
    assert rc == 2, (rc, err[-400:])
    assert "Traceback" not in err and "JSONDecodeError" not in err
    assert err.count("\n") <= 2 and "wavebridge.json" in err or "JSON" in err


def test_run_bad_config_fields_are_clean_errors(tmp_path):
    cases = [
        ({"backend": "nope"}, 2),
        ({"wave": "vcdx"}, 2),
        ({"timeout": "soon"}, 2),
        # QA-22 fixed: wrong value *type* for top is a ConfigError -> exit 2, no run dir
        ({"top": 123}, 2),
        ({"sources": 123}, 2),
        ({"uvm": "yes"}, 2),
        ({"timeout": -5}, 2),
    ]
    for i, (extra, expected_rc) in enumerate(cases):
        cfg = {"name": f"bad{i}", "top": "tb", "backend": "iverilog", "sources": ["tb.v"]}
        cfg.update(extra)
        if "name" in extra and isinstance(extra["name"], int):
            cfg["name"] = "badname"
        proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, cfg, name=f"p{i}")
        rc, out, err = run_cli(["run", str(proj), "--json"])
        assert rc == expected_rc, (extra, rc, out[-200:], err[-300:])
        assert "Traceback" not in err, (extra, err[-400:])
        assert err.strip() and "Traceback" not in err, extra
        assert out.strip() == "", (extra, out[:200])
        assert not list(proj.glob("runs/*")), (extra, "must not create a run dir on config error")


def test_run_unknown_backend_cli_is_argparse_error(tmp_path):
    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(), name="p")
    rc, out, err = run_cli(["run", str(proj), "--backend", "nope"])
    assert rc == 2 and "Traceback" not in err
    assert "invalid choice" in err or "backend" in err


def test_run_unknown_top_is_compile_error_with_nonzero_exit(tmp_path):
    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(name="bt", top="nosuch"), name="bt")
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-badtop", "--json"])
    assert rc == 1, (rc, err[-300:])
    d = json.loads(out)
    assert d["status"] == "compile_error" and d["exit_code"] != 0
    assert d["wave_file"] is None and d["summary"] == "COMPILE ERROR"
    log = open(os.path.join(d["run_dir"], "sim.log"), encoding="utf-8").read()
    assert "compile" in log.lower() and "nosuch" in log


def test_run_compile_error_has_nonzero_exit_and_json(tmp_path):
    proj = write_project(
        tmp_path,
        {"bad.v": "module bad(input a, output b); assign b = a +; endmodule\n"},
        {"name": "broken", "top": "bad", "backend": "iverilog", "sources": ["bad.v"]},
        name="broken",
    )
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-broken", "--json"])
    assert rc == 1
    d = json.loads(out)
    assert d["status"] == "compile_error" and d["exit_code"] != 0 and d["wave_file"] is None
    assert d["run_id"] == "qa-broken" and os.path.isfile(os.path.join(d["run_dir"], "run.json"))
    # run.json on disk equals stdout JSON (UTF-8, no BOM)
    raw = open(os.path.join(d["run_dir"], "run.json"), "rb").read()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert json.loads(raw.decode("utf-8"))["run_id"] == "qa-broken"


def test_run_timeout_status(tmp_path):
    hang = write_project(
        tmp_path,
        {"hang.v": "module hang; reg clk = 0; always #1 clk = ~clk; initial begin $dumpfile(\"h.vcd\"); $dumpvars(0, hang); end endmodule\n"},
        {"name": "hang", "top": "hang", "backend": "iverilog", "sources": ["hang.v"]},
        name="hang",
    )
    rc, out, err = run_cli(["run", str(hang), "--run-id", "qa-hang", "--timeout", "2", "--json"])
    assert rc == 1, (rc, err[-300:])
    d = json.loads(out)
    assert d["status"] == "timeout" and d["exit_code"] == 124
    assert "TIMEOUT" in d["summary"].upper()
    log = open(os.path.join(d["run_dir"], "sim.log"), encoding="utf-8").read()
    assert "TIMEOUT" in log


# ---------------------------------------------------------------------------
# successful runs: run.json contract, FST, defines/include/globs, collisions
# ---------------------------------------------------------------------------

def test_run_json_contract_and_utf8(tmp_path):
    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(name="契约-测试"), name="contract")
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-contract", "--json"])
    assert rc == 0, (rc, err[-300:])
    d = json.loads(out)
    for k in ("schema", "run_id", "project", "project_dir", "run_dir", "top", "backend", "command", "waveform",
              "wave_file", "log_file", "sources", "exit_code", "status", "started_at", "finished_at",
              "duration_s", "uvm", "summary"):
        assert k in d, k
    assert d["schema"] == 1 and d["status"] == "passed" and d["exit_code"] == 0
    assert d["waveform"] == "vcd" and d["wave_file"] == "wave.vcd" and d["log_file"] == "sim.log"
    assert d["sources"] == [{"path": "tb.v", "language": "verilog"}]
    assert d["uvm"] == {"is_uvm": False, "tests": [], "errors": 0, "fatals": 0, "warnings": 0, "infos": 0}
    assert isinstance(d["command"], list) and d["command"]
    assert d["started_at"] and d["finished_at"] and d["duration_s"] >= 0
    assert os.path.isdir(d["run_dir"]) and os.path.isfile(os.path.join(d["run_dir"], "wave.vcd"))
    raw = open(os.path.join(d["run_dir"], "run.json"), "rb").read()
    assert not raw.startswith(b"\xef\xbb\xbf")
    on_disk = json.loads(raw.decode("utf-8"))
    assert on_disk["run_id"] == "qa-contract" and on_disk["project"] == "契约-测试"
    # raw stdout is valid JSON only (no extra banner lines)
    json.loads(out)


def test_fst_output_from_iverilog_is_real_fst_and_readable(tmp_path):
    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(name="fstp"), name="fstp")
    rc, out, err = run_cli(["run", str(proj), "--wave", "fst", "--run-id", "qa-fst", "--json"])
    assert rc == 0, (rc, err[-300:])
    d = json.loads(out)
    assert d["status"] == "passed" and d["waveform"] == "fst" and d["wave_file"] == "wave.fst"
    wf = os.path.join(d["run_dir"], "wave.fst")
    head = open(wf, "rb").read(24)
    assert not head.lstrip().startswith(b"$"), "wave.fst must not be ASCII VCD"
    assert head[:8] in (b"\x00\x00\x00\x00\x00\x00\x00\x01", b"\x00\x00\x00\x00\x00\x00\x00\x02") or head[7:9] == b"\x01I"
    from wavebridge.adapters import detect_wave_format, read_waveform

    assert detect_wave_format(wf) == "fst"
    wd = read_waveform(wf)
    assert wd.format == "vcd"  # converted to VCD for the in-memory reader
    assert len(wd.signals) >= 2 and wd.end_time > 0
    assert wd.resolve("tb.clk") is not None
    r = json.loads(out)
    assert r.get("wave_error") in (None, "")


def test_run_id_collision_gets_suffix(tmp_path):
    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(), name="dup")
    ids = []
    for _ in range(3):
        rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-dup", "--json"])
        assert rc == 0, err[-200:]
        ids.append(json.loads(out)["run_id"])
    assert ids == ["qa-dup", "qa-dup-2", "qa-dup-3"]
    assert len(list((proj / "runs").iterdir())) == 3


def test_defines_and_include_dirs_take_effect(tmp_path):
    files = {
        "inc/params.svh": "`define WIDTH 6\n`define MAGIC 4'hA\n",
        "tb.v": (
            '`include "params.svh"\n'
            "module tb;\n"
            "  reg [7:0] v;\n"
            "  initial begin\n"
            "    `ifdef USE_ALT\n"
            "      v = 8'h5A;\n"
            "    `else\n"
            "      v = 8'hA5;\n"
            "    `endif\n"
            '    $dumpfile("tb.vcd"); $dumpvars(0, tb); #10 $display("W=%0d V=%h", `WIDTH, v); $finish;\n'
            "  end\n"
            "endmodule\n"
        ),
    }
    cfg = _cfg(name="inc", include_dirs=["inc"], defines=["USE_ALT"])
    proj = write_project(tmp_path, files, cfg, name="incproj")
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-inc", "--json"])
    assert rc == 0, (rc, err[-500:])
    d = json.loads(out)
    log = open(os.path.join(d["run_dir"], "sim.log"), encoding="utf-8").read()
    assert "W=6 V=5a" in log, log[-800:]
    # without the define, the other branch is compiled (proves -D is really passed)
    cfg2 = dict(cfg)
    cfg2.pop("defines")
    proj2 = write_project(tmp_path, files, cfg2, name="incproj2")
    rc, out, err = run_cli(["run", str(proj2), "--run-id", "qa-inc", "--json"])
    assert rc == 0
    log2 = open(os.path.join(json.loads(out)["run_dir"], "sim.log"), encoding="utf-8").read()
    assert "W=6 V=a5" in log2, log2[-800:]
    # a bad include dir must surface as compile_error, not a crash
    cfg3 = dict(cfg, include_dirs=["no_such_dir"])
    proj3 = write_project(tmp_path, files, cfg3, name="incproj3")
    rc, out, err = run_cli(["run", str(proj3), "--run-id", "qa-inc", "--json"])
    assert rc == 1
    assert json.loads(out)["status"] == "compile_error"


def test_glob_sources_expand(tmp_path):
    files = {
        "rtl/a.v": "module a; initial $display(\"A\"); endmodule\n",
        "rtl/b.v": "module b; initial $display(\"B\"); endmodule\n",
        "tb.v": "module tb; a ua(); b ub(); initial begin $dumpfile(\"tb.vcd\"); $dumpvars(0, tb); #5 $finish; end endmodule\n",
    }
    cfg = _cfg(name="glob", sources=["rtl/*.v", "tb.v"])
    proj = write_project(tmp_path, files, cfg, name="globproj")
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-glob", "--json"])
    assert rc == 0, (rc, err[-400:])
    d = json.loads(out)
    assert {s["path"] for s in d["sources"]} == {"rtl/a.v", "rtl/b.v", "tb.v"}
    log = open(os.path.join(d["run_dir"], "sim.log"), encoding="utf-8").read()
    assert "A" in log and "B" in log
    # a glob that matches nothing is a clean config error
    cfg2 = dict(cfg, sources=["rtl/*.sv"])
    proj2 = write_project(tmp_path, files, cfg2, name="globproj2")
    rc, out, err = run_cli(["run", str(proj2)])
    assert rc == 2 and "Traceback" not in err


def test_run_without_waveform_is_passed_with_wave_error(tmp_path):
    proj = write_project(
        tmp_path,
        {"tb.v": "module tb; initial begin #5 $display(\"hi\"); $finish; end endmodule\n"},
        _cfg(name="nowave"),
        name="nowave",
    )
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-nowave", "--json"])
    assert rc == 0
    d = json.loads(out)
    assert d["status"] == "passed" and d["wave_file"] is None
    # run.json itself has no wave_error; the session derives an explanatory message lazily
    from wavebridge.session import RunSession
    assert RunSession(d["run_dir"]).wave_error
    # info on a nowave run still works and reports the warning
    rc2, out2, err2 = run_cli(["info", d["run_dir"], "--json"])
    assert rc2 == 0 and json.loads(out2)["wave"] is None and json.loads(out2)["wave_error"]
    # wave queries on a nowave run fail cleanly (non-zero, no traceback)
    rc3, out3, err3 = run_cli(["wave", d["run_dir"], "summary"])
    assert rc3 != 0 and "Traceback" not in err3


# ---------------------------------------------------------------------------
# CLI subcommands: bad args / missing run -> clean exit codes
# ---------------------------------------------------------------------------

def _assert_clean_failure(rc, out, err):
    assert rc != 0, (rc, out[-200:])
    assert "Traceback" not in err, err[-500:]
    assert "Traceback" not in out
    assert (err.strip() or out.strip())


def test_cli_missing_run_dir_is_clean_for_all_subcommands(tmp_path):
    missing = tmp_path / "nope-run"
    commands = [
        ["info", str(missing)],
        ["log", str(missing)],
        ["src", str(missing)],
        ["wave", str(missing), "summary"],
        ["wave", str(missing), "signals"],
        ["wave", str(missing), "value", "tb.q"],
        ["wave", str(missing), "edges", "tb.q"],
        ["wave", str(missing), "sample", "tb.q", "--times", "0,1"],
        ["wave", str(missing), "changes", "tb.q"],
        ["wave", str(missing), "dump", "tb.q"],
    ]
    for args in commands:
        rc, out, err = run_cli(args)
        _assert_clean_failure(rc, out, err)


def test_cli_wave_bad_arguments_are_clean(counter_run):
    rd = counter_run["run_dir"]
    cases = [
        ["wave", rd, "unknownsub"],
        ["wave", rd, "sample", "tb.dut.q", "--times", "abc"],
        ["wave", rd, "sample", "tb.dut.q", "--times", "1,abc,3"],
        ["wave", rd, "sample", "tb.dut.q", "--times", ""],
        ["wave", rd, "value", "no.such.signal"],
        ["wave", rd, "edges", "no.such.signal"],
        ["wave", rd, "edges", "tb.clk", "--kind", "bogus"],
        ["wave", rd, "dump", "tb.clk", "--step", "0"],
        ["wave", rd, "dump", "tb.clk", "--step", "-10"],
        ["wave", rd, "summary", "--limit", "-1"],
        ["wave", rd, "value"],
        ["wave", rd, "stats"],
    ]
    for args in cases:
        rc, out, err = run_cli(args)
        # either a clean non-zero exit or a graceful clamp is acceptable; tracebacks are not
        assert "Traceback" not in err and "Traceback" not in out, (args, err[-400:])
        if rc != 0:
            assert err.strip() or out.strip()


def test_cli_wave_json_outputs_are_valid_json(counter_run):
    rd = counter_run["run_dir"]
    for args in (
        ["wave", rd, "summary", "--json"],
        ["wave", rd, "signals", "--q", "clk", "--json"],
        ["wave", rd, "value", "tb.clk", "--t", "5000", "--t", "10000", "--json"],
        ["wave", rd, "edges", "tb.clk", "--kind", "rise", "--json"],
        ["wave", rd, "stats", "tb.dut.q", "--json"],
        ["wave", rd, "sample", "tb.clk", "--times", "0,5,5000", "--json"],
        ["wave", rd, "changes", "tb.clk", "--start", "0", "--end", "20000", "--json"],
        ["wave", rd, "dump", "tb.clk", "--start", "0", "--end", "1000", "--step", "500", "--json"],
        ["log", rd, "--tail", "3", "--json"],
        ["info", rd, "--json"],
        ["src", rd, "--file", "rtl/counter.v", "--json"],
        ["list", "--project", str(ROOT / "examples" / "counter"), "--json"],
        ["doctor", "--json"],
    ):
        rc, out, err = run_cli(args)
        assert rc == 0, (args, rc, err[-300:])
        json.loads(out)
        assert "Traceback" not in err


def test_cli_wave_value_and_sample_outputs_match_api(counter_run, capsys):
    from wavebridge.cli import main

    rd = counter_run["run_dir"]
    assert main(["wave", rd, "value", "tb.dut.q", "--t", "0", "--t", "100000", "--t", "171000", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert [r["hex"] for r in d["values"]["tb.dut.q"]] == ["0x00", "0x08", "0x02"]
    assert [r["dec"] for r in d["values"]["tb.dut.q"]] == ["0", "8", "2"]  # CLI JSON prints dec as string
    assert main(["wave", rd, "sample", "tb.dut.q", "--times", "0,100000,171000", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["times"] == [0, 100000, 171000]
    assert d["values"]["tb.dut.q"] == ["00000000", "00001000", "00000010"]
    # unknown signal among known ones: unknown is dropped, no crash
    assert main(["wave", rd, "sample", "tb.dut.q", "nope", "--times", "0", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert list(d["values"]) == ["tb.dut.q"]
    # stats for an unknown signal resolves to empty map in json mode
    rc = main(["wave", rd, "stats", "nope", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["stats"] == {}


def test_cli_src_and_log_behaviour(counter_run, tmp_path):
    rd = counter_run["run_dir"]
    rc, out, err = run_cli(["src", rd])
    assert rc == 0 and "rtl/counter.v" in out and "tb/tb.v" in out
    rc, out, err = run_cli(["src", rd, "--file", "nope.sv"])
    _assert_clean_failure(rc, out, err)
    rc, out, err = run_cli(["src", rd, "--file", "../README.md"])
    _assert_clean_failure(rc, out, err)
    rc, out, err = run_cli(["log", rd, "--tail", "2"])
    assert rc == 0 and "Traceback" not in err
    rc, out, err = run_cli(["log", rd, "--tail", "0", "--json"])
    assert rc == 0 and json.loads(out)["lines"] == []


def test_cli_log_negative_tail_is_clean_error(counter_run):
    rc, out, err = run_cli(["log", counter_run["run_dir"], "--tail", "-1"])
    assert "Traceback" not in err, err[-300:]
    assert rc == 2 and err.strip()


def test_cli_list_and_info_on_tmp_project(tmp_path, capsys):
    from wavebridge.cli import main

    proj = write_project(tmp_path, {"tb.v": TB_SIMPLE}, _cfg(name="listme"), name="listme")
    rc, out, err = run_cli(["run", str(proj), "--run-id", "qa-l1", "--json"])
    assert rc == 0
    rc, out, err = run_cli(["list", "--project", str(proj), "--json"])
    rows = json.loads(out)
    assert rc == 0 and len(rows) == 1 and rows[0]["run_id"] == "qa-l1"
    assert rows[0]["status"] == "passed" and rows[0]["project"] == "listme"
    rc, out, err = run_cli(["list", "--project", str(tmp_path / "no-runs-dir"), "--json"])
    assert rc == 0 and json.loads(out) == []
    rc, out, err = run_cli(["list", "--project", str(tmp_path / "no-runs-dir")])
    assert rc == 0 and out.strip() and "Traceback" not in err


def test_examples_regression_runs(qa_tmp):
    """The three iverilog-based examples must pass on a fresh copy (counter/sv_features/xz_demo)."""
    results = {}
    for ex in ("counter", "sv_features", "xz_demo"):
        src = ROOT / "examples" / ex
        dst = qa_tmp / f"ex_{ex}"
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("runs", "_verilator", "*.gtkw"))
        from wavebridge.run import run_project

        run = run_project(str(dst), run_id=f"qa-ex-{ex}", quiet=True)
        results[ex] = run
        assert run["status"] == "passed", (ex, run.get("summary"), run.get("wave_error"))
        assert run["wave_file"] == "wave.vcd" and run["wave_error"] is None
        assert run["exit_code"] == 0 and run["uvm"]["is_uvm"] is False
        assert os.path.isfile(os.path.join(run["run_dir"], "run.json"))
        raw = open(os.path.join(run["run_dir"], "run.json"), "rb").read()
        assert not raw.startswith(b"\xef\xbb\xbf")
        json.loads(raw.decode("utf-8"))
    assert {k: v["run_id"] for k, v in results.items()} == {
        "counter": "qa-ex-counter", "sv_features": "qa-ex-sv_features", "xz_demo": "qa-ex-xz_demo",
    }
    # xz_demo really contains 4-state values in its wave
    from wavebridge.wave import WaveData

    wd = WaveData.from_vcd(os.path.join(results["xz_demo"]["run_dir"], "wave.vcd"))
    assert any(any(ch in "xz" for ch in v) for _, v in wd.changes[wd.signals[0].id]) or any(
        any(ch in "xz" for ch in v) for s in wd.signals[:10] for _, v in wd.changes[s.id]
    )
