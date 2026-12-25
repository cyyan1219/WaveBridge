"""v0.25.0 unit tests: pyslang compile context (incdirs/defines + one
preprocessing unit), manual-project incdirs/defines, flat-waveform hierarchy.

Background: D:\\dsh\\riscv\\docs\\wavebridge_hierarchy_flat_vcd_bug.md
  * P1  build_model / SourceIndex / Session now take incdirs + defines and parse
        all sources as ONE pyslang preprocessing unit (fromBuffers) so `include,
        `ifdef and derived macros resolve.  Diag/notes are surfaced.
  * P2  manual projects can store incdirs / defines (project.json → run.json,
        merged with filelist-derived entries); API + project modal use them.
  * P2  hierarchy_payload() keeps the full RTL instance tree when the waveform is
        FLAT (only top-level scopes) and marks flat_waveform + waveform_absent
        so the frontend no longer mislabels design modules as 仅源码.

Run:  python -m pytest tests/test_v25_index_context.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import indexer_slang, projects  # noqa: E402
from wavebridge.indexer import SourceIndex  # noqa: E402
from wavebridge.session import RunSession  # noqa: E402
from wavebridge.wave import SignalInfo  # noqa: E402

HAS_SLANG = True
try:
    import pyslang  # noqa: F401
except Exception:  # pragma: no cover
    HAS_SLANG = False

needs_slang = pytest.mark.skipif(not HAS_SLANG, reason="pyslang not installed")


@pytest.fixture()
def iso_projects(tmp_path, monkeypatch):
    """Isolated ~/.wavebridge/projects for manual-project tests."""
    pdir = tmp_path / "projects"
    pdir.mkdir()
    monkeypatch.setattr(projects, "PROJECTS_DIR", str(pdir))
    return pdir


# ---------------------------------------------------------------------------
# A. pyslang compile context on a synthetic project
# ---------------------------------------------------------------------------

def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _mini_project(tmp_path: Path):
    _write(tmp_path / "inc" / "defs.vh",
           "`define FEATURE_A\n`define SUB_WIDTH 4\n")
    _write(tmp_path / "rtl" / "sub.sv",
           "module sub #(parameter W = 8) (\n"
           "  input  logic [W-1:0] a,\n"
           "  output logic [W-1:0] y\n"
           ");\n"
           "  assign y = a;\n"
           "endmodule\n")
    _write(tmp_path / "rtl" / "top.sv",
           "`include \"defs.vh\"\n"
           "module top (\n"
           "  input  logic clk,\n"
           "  input  logic [3:0] a,\n"
           "  output logic [3:0] y\n"
           ");\n"
           "`ifdef ENABLE_SUB\n"
           "  sub #(.W(`SUB_WIDTH)) u_sub (.a(a), .y(y));\n"
           "`else\n"
           "  assign y = a;\n"
           "`endif\n"
           "`ifdef EXTRA_MOD\n"
           "  missing_extra u_extra (.clk(clk));\n"
           "`endif\n"
           "endmodule\n")
    return tmp_path


def test_normalize_slang_defines():
    assert indexer_slang._normalize_slang_defines(
        ["iverilog", "DISABLE_SV_ASSERTION=1", "-DFOO", "+define+BAR=2", "  ", "bad name", "X="]
    ) == ["iverilog", "DISABLE_SV_ASSERTION=1", "FOO", "BAR=2", "X"]
    assert indexer_slang._normalize_slang_defines(None) == []


@needs_slang
def test_build_model_uses_incdirs_and_defines_one_unit(tmp_path):
    proj = _mini_project(tmp_path)
    files = ["rtl/top.sv", "rtl/sub.sv"]
    m = indexer_slang.build_model(str(proj), files,
                                  incdirs=["inc"], defines=["ENABLE_SUB"])
    assert m is not None
    paths = {i["path"]: i for i in m["instances"]}
    assert set(paths) == {"top", "top.u_sub"}, sorted(paths)
    assert paths["top.u_sub"]["module"] == "sub"
    sub = paths["top.u_sub"]
    # parameter override W=4 → sub ports are 4 bits wide; both ports declared
    assert {d["name"] for d in sub["decls"]} == {"a", "y"}
    # top: clk/a/y declared (macro-derived width and ifdef branch did not break parsing)
    assert {"clk", "a", "y"} <= {d["name"] for d in paths["top"]["decls"]}
    diag = m["diag"]
    assert diag["errors"] == 0, diag
    assert diag["include_missing"] == 0 and m["notes"] == [], (diag, m["notes"])
    assert all(i.get("def") for i in m["instances"])


@needs_slang
def test_build_model_without_context_reports_missing_include_and_inactive_ifdef(tmp_path):
    proj = _mini_project(tmp_path)
    files = ["rtl/top.sv", "rtl/sub.sv"]
    m = indexer_slang.build_model(str(proj), files)      # no incdirs / defines
    assert m is not None
    paths = {i["path"] for i in m["instances"]}
    # ENABLE_SUB is not defined → the `ifdef branch is inactive, u_sub is not
    # elaborated under top (pyslang lists the now-uninstantiated `sub` module as
    # its own top-level instance, which is expected).
    assert "top.u_sub" not in paths and "top" in paths, sorted(paths)
    diag = m["diag"]
    assert diag["include_missing"] >= 1
    assert any("include" in n for n in m["notes"]), m["notes"]

    # with ENABLE_SUB defined but STILL no incdir: include fails, sub is instantiated
    m2 = indexer_slang.build_model(str(proj), files, defines=["ENABLE_SUB"])
    assert "top.u_sub" in {i["path"] for i in m2["instances"]}
    assert m2["diag"]["include_missing"] >= 1
    assert m2["diag"]["errors"] >= 1
    assert any("include" in n for n in m2["notes"])


@needs_slang
def test_build_model_extra_define_enables_conditional_instantiation(tmp_path):
    proj = _mini_project(tmp_path)
    _write(proj / "rtl" / "extra.v",
           "module missing_extra(input wire clk);\nendmodule\n")
    files = ["rtl/top.sv", "rtl/sub.sv", "rtl/extra.v"]
    m = indexer_slang.build_model(str(proj), files, incdirs=["inc"],
                                  defines=["ENABLE_SUB", "EXTRA_MOD"])
    paths = {i["path"] for i in m["instances"]}
    assert "top.u_extra" in paths and "top.u_sub" in paths, sorted(paths)


@needs_slang
def test_build_model_non_ascii_project_dir(tmp_path):
    # Windows fromFiles() raises FileNotFoundError for a non-ASCII path; the
    # in-memory fromBuffers path must work (the real checkout is under D:\dsh\verilog仿真器).
    proj = tmp_path / "中文工程"
    _write(proj / "rtl" / "leaf.v", "module leaf(input wire a, output wire y); assign y = a; endmodule\n")
    _write(proj / "rtl" / "top.v", "module top(input wire a, output wire y); leaf u_leaf(.a(a), .y(y)); endmodule\n")
    m = indexer_slang.build_model(str(proj), ["rtl/leaf.v", "rtl/top.v"])
    assert m is not None
    paths = {i["path"]: i for i in m["instances"]}
    assert set(paths) == {"top", "top.u_leaf"}
    assert paths["top"]["def"]["file"] == "rtl/top.v"
    assert paths["top.u_leaf"]["def"]["file"] == "rtl/leaf.v"


# ---------------------------------------------------------------------------
# B. SourceIndex / Session wiring
# ---------------------------------------------------------------------------

@needs_slang
def test_source_index_accepts_context_and_surfaces_diag(tmp_path, iso_projects):
    proj = _mini_project(tmp_path)
    files = ["rtl/top.sv", "rtl/sub.sv"]

    idx = SourceIndex(str(proj), files, [], incdirs=["inc"], defines=["ENABLE_SUB"])
    assert idx.engine == "pyslang"
    assert idx.incdirs == ["inc"] and idx.defines == ["ENABLE_SUB"]
    assert idx.diag["errors"] == 0 and idx.notes == []
    h = idx.hierarchy_payload()
    assert {i["path"] for i in h["instances"]} == {"top", "top.u_sub"}
    # declaration tokens exist for the parameterised sub ports
    sub_toks = idx.tokens_by_file.get("rtl/sub.sv", [])
    assert {t["text"] for t in sub_toks if t["line"] == 2} >= {"a"}

    # no include dir → the indexer falls back to a parse with errors; notes explain
    idx2 = SourceIndex(str(proj), files, [], incdirs=[], defines=["ENABLE_SUB"])
    assert idx2.engine == "pyslang"
    assert idx2.diag["include_missing"] >= 1
    assert any("include" in n for n in idx2.notes), idx2.notes


@needs_slang
def test_session_passes_run_context_to_index(tmp_path, iso_projects):
    proj = _mini_project(tmp_path)
    vcd = (
        "$timescale 1ns $end\n$scope module top $end\n"
        "$var wire 1 ! clk $end\n$var wire 4 \" a [3:0] $end\n"
        "$upscope $end\n$enddefinitions $end\n#0\n$dumpvars\n0!\nb0 \"\n$end\n"
    )
    wpath = proj / "mini.vcd"
    wpath.write_text(vcd, encoding="utf-8")
    pj = projects.new_project("v25 ctx", str(proj))
    pj = projects.update_project(
        pj, set_rtl=["rtl/top.sv", "rtl/sub.sv"], top="top",
        wave_file=str(wpath),
        incdirs=["inc"], defines=["ENABLE_SUB"],
    )
    s = RunSession(pj["_dir"])
    idx = s.index
    assert idx.engine == "pyslang"
    assert idx.incdirs == ["inc"] and "ENABLE_SUB" in idx.defines
    h = idx.hierarchy_payload()
    assert {i["path"] for i in h["instances"]} == {"top", "top.u_sub"}
    payload = s.session_payload()
    assert payload["index_engine"] == "pyslang"
    assert payload["index_notes"] == []
    assert payload["index_diag"]["errors"] == 0
    assert payload["incdirs"] == ["inc"] and payload["defines"] == ["ENABLE_SUB"]


# ---------------------------------------------------------------------------
# C. manual project incdirs / defines (P2)
# ---------------------------------------------------------------------------

def test_update_project_persists_incdirs_and_defines(tmp_path, iso_projects):
    proj = tmp_path / "proj"
    proj.mkdir()
    _write(proj / "rtl" / "a.v", "module a; endmodule\n")
    pj = projects.new_project("v25 manual", str(proj))
    pj = projects.update_project(
        pj, set_rtl=["rtl/a.v"], top="a",
        incdirs=["inc", "rtl/inc", str(proj / "abs_inc")],
        defines=["FOO", "WIDTH=8", "-DBAR", "+define+BAZ=1"],
    )
    saved = json.loads(Path(pj["_dir"], "project.json").read_text(encoding="utf-8"))
    # stored relative to project_dir when inside it
    assert saved["incdirs"] == ["inc", "rtl/inc", str((proj / "abs_inc")).replace("\\", "/")] or \
           saved["incdirs"][:2] == ["inc", "rtl/inc"]
    assert saved["defines"] == ["FOO", "WIDTH=8", "BAR", "BAZ=1"]
    run = json.loads(Path(pj["_dir"], "run.json").read_text(encoding="utf-8"))
    assert run["incdirs"][:2] == ["inc", "rtl/inc"]
    assert run["defines"] == ["FOO", "WIDTH=8", "BAR", "BAZ=1"]
    # summary (project list / API) carries the context
    summ = projects.project_summary(pj)
    assert summ["incdirs"] == saved["incdirs"] and summ["defines"] == saved["defines"]

    # replace / clear
    pj = projects.update_project(pj, incdirs="one\ntwo; three", defines="ONLY_ONE")
    run2 = json.loads(Path(pj["_dir"], "run.json").read_text(encoding="utf-8"))
    assert run2["incdirs"] == ["one", "two", "three"] and run2["defines"] == ["ONLY_ONE"]
    pj = projects.update_project(pj, incdirs=[], defines=[])
    run3 = json.loads(Path(pj["_dir"], "run.json").read_text(encoding="utf-8"))
    assert run3["incdirs"] == [] and run3["defines"] == []


def test_manual_incdirs_defines_merge_with_filelist(tmp_path, iso_projects):
    proj = tmp_path / "proj"
    proj.mkdir()
    _write(proj / "rtl" / "a.v", "module a; endmodule\n")
    _write(proj / "inc" / "x.vh", "`define X 1\n")
    _write(proj / "files.f",
           "+incdir+fl_inc\n+define+FL_DEF=2\n+define+SHARED\nrtl/a.v\n")
    pj = projects.new_project("v25 merge", str(proj))
    pj = projects.update_project(
        pj, filelist=str(proj / "files.f"), top="a",
        incdirs=["manual_inc"], defines=["MANUAL_DEF", "SHARED"],
    )
    run = json.loads(Path(pj["_dir"], "run.json").read_text(encoding="utf-8"))
    # manual entries first, filelist entries appended (deduped)
    assert run["incdirs"][0] == "manual_inc"
    assert "fl_inc" in run["incdirs"]
    assert run["defines"][:2] == ["MANUAL_DEF", "SHARED"]
    assert "FL_DEF=2" in run["defines"]
    # SHARED is not duplicated
    assert run["defines"].count("SHARED") == 1
    assert run["sources"] == [{"path": "rtl/a.v", "language": "verilog"}]


# ---------------------------------------------------------------------------
# D. flat waveform hierarchy (P2 UX)
# ---------------------------------------------------------------------------

def _sig(i, scope, name, path=None):
    return SignalInfo(id=str(i), path=path or f"{scope}.{name}", name=name, scope=scope, width=1)


_DESIGN = (
    ("rtl/leaf.v", "module leaf(input wire a, output wire y);\n  assign y = a;\nendmodule\n"),
    ("rtl/mid.v", "module mid(input wire a, output wire y);\n  leaf u_leaf (.a(a), .y(y));\nendmodule\n"),
    ("rtl/top.v", "module top(input wire clk, output wire y);\n  wire m;\n  mid u_mid (.a(clk), .y(m));\n  assign y = m;\nendmodule\n"),
)


def _flat_index(tmp_path, signals):
    proj = tmp_path / "design"
    for rel, text in _DESIGN:
        _write(proj / rel, text)
    return SourceIndex(str(proj), [r for r, _ in _DESIGN], signals)


@needs_slang
def test_flat_waveform_keeps_full_rtl_hierarchy(tmp_path):
    # FLAT VCD: every signal is in the top scope only ($dumpvars(1, top))
    idx = _flat_index(tmp_path, [_sig(1, "top", "clk"), _sig(2, "top", "y")])
    h = idx.hierarchy_payload()
    assert h["flat_waveform"] is True
    assert h["flat_note"] and "平铺" in h["flat_note"]
    paths = [i["path"] for i in h["instances"]]
    assert paths == ["top", "top.u_mid", "top.u_mid.u_leaf"], paths
    assert h["roots"] == ["top"]
    by = {i["path"]: i for i in h["instances"]}
    assert by["top"]["waveform_absent"] is False and by["top"]["signals"] == 2
    assert by["top.u_mid"]["waveform_absent"] is True and by["top.u_mid"]["subtree_signals"] == 0
    assert by["top.u_mid.u_leaf"]["waveform_absent"] is True
    assert by["top.u_mid"]["parent"] == "top" and by["top.u_mid.u_leaf"]["parent"] == "top.u_mid"
    # 3 module defs but only top has an instance in the waveform → no 仅源码 mislabel
    assert set(h["module_defs"]) == {"leaf", "mid", "top"}


@needs_slang
def test_hierarchical_waveform_is_not_flagged_flat(tmp_path):
    sigs = [
        _sig(1, "top", "clk"), _sig(2, "top", "y"),
        _sig(3, "top.u_mid", "a"), _sig(4, "top.u_mid", "y"),
        _sig(5, "top.u_mid.u_leaf", "a"), _sig(6, "top.u_mid.u_leaf", "y"),
    ]
    idx = _flat_index(tmp_path, sigs)
    h = idx.hierarchy_payload()
    assert h["flat_waveform"] is False and h["flat_note"] == ""
    paths = [i["path"] for i in h["instances"]]
    assert paths == ["top", "top.u_mid", "top.u_mid.u_leaf"]
    by = {i["path"]: i for i in h["instances"]}
    assert all(not i["waveform_absent"] for i in h["instances"])
    assert by["top"]["signals"] == 2 and by["top.u_mid"]["signals"] == 2
    assert by["top.u_mid.u_leaf"]["signals"] == 2


@needs_slang
def test_partial_hierarchical_waveform_keeps_old_filter(tmp_path):
    # a normal hierarchical VCD that happens to have no scope for the leaf:
    # NOT flat → the leaf (no waveform relevance) is dropped as before.
    idx = _flat_index(tmp_path, [_sig(1, "top", "clk"), _sig(2, "top.u_mid", "a")])
    h = idx.hierarchy_payload()
    assert h["flat_waveform"] is False
    assert [i["path"] for i in h["instances"]] == ["top", "top.u_mid"]
    assert all(not i["waveform_absent"] for i in h["instances"])


@needs_slang
def test_no_signals_is_pure_source_view_not_flat(tmp_path):
    idx = _flat_index(tmp_path, [])
    h = idx.hierarchy_payload()
    assert h["flat_waveform"] is False
    assert [i["path"] for i in h["instances"]] == ["top", "top.u_mid", "top.u_mid.u_leaf"]
    assert all(i["waveform_absent"] is True for i in h["instances"])


@needs_slang
def test_flat_vcd_session_end_to_end(tmp_path, iso_projects):
    vcd = (
        "$timescale 1ns $end\n"
        "$scope module top $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" y $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n$dumpvars\n0!\n0\"\n$end\n#5\n1!\n1\"\n"
    )
    proj = tmp_path / "design"
    for rel, text in _DESIGN:
        _write(proj / rel, text)
    wpath = proj / "flat.vcd"
    wpath.write_text(vcd, encoding="utf-8")
    pj = projects.new_project("v25 flat", str(proj))
    pj = projects.update_project(pj, set_rtl=[r for r, _ in _DESIGN], top="top", wave_file=str(wpath))
    s = RunSession(pj["_dir"])
    h = s.index.hierarchy_payload()
    assert h["flat_waveform"] is True
    assert [i["path"] for i in h["instances"]] == ["top", "top.u_mid", "top.u_mid.u_leaf"]
    assert h["instances"][1]["waveform_absent"] is True
    assert [i["path"] for i in h["instances"] if not i["waveform_absent"]] == ["top"]
    assert s.missing_modules()["missing"] == []
    assert s.session_payload()["wave"]["signal_count"] == 2


# ---------------------------------------------------------------------------
# E. simulator timeout kills the whole process tree (xsim orphan fix)
# ---------------------------------------------------------------------------

def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                                 capture_output=True, text=True, timeout=15).stdout
            return str(pid) in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@pytest.mark.skipif(os.name != "nt", reason="Windows .bat → cmd → exe grandchild scenario")
def test_capture_timeout_kills_grandchild_process(tmp_path):
    """v0.25.0: a timeout must kill the grandchild (like cmd.exe → xsim.exe)."""
    from wavebridge import run as wbrun

    marker = tmp_path / "child.pid"
    parent = tmp_path / "spawn_child.py"
    parent.write_text(
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(r'%s', 'w').write(str(p.pid))\n"
        "time.sleep(120)\n" % str(marker), encoding="utf-8")
    rc, out, err, timed_out = wbrun._run_capture_tree([sys.executable, str(parent)], 3.0, str(tmp_path))
    assert rc == 124 and timed_out is True
    pid = int(marker.read_text(encoding="utf-8").strip())
    deadline = time.time() + 10
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.25)
    assert not _pid_alive(pid), "grandchild pid %d survived the timeout" % pid
