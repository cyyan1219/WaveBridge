"""Unit tests for wavebridge.modcheck (missing-module detection)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from wavebridge.modcheck import analyze_sources


ROOT = Path(__file__).resolve().parents[1]


def _by_name(result):
    return {m["module"]: m for m in result["missing"]}


# ---------------------------------------------------------------------------
# Complete designs / top handling
# ---------------------------------------------------------------------------


def test_complete_two_module_design():
    files = {
        "rtl/leaf.v": (
            "module leaf(input wire a, output wire y);\n"
            "  assign y = a;\n"
            "endmodule\n"
        ),
        "rtl/top.v": (
            "module top;\n"
            "  wire a, y;\n"
            "  leaf u_leaf(.a(a), .y(y));\n"
            "endmodule\n"
        ),
    }
    r = analyze_sources(files, top="top")
    assert r["ok"] is True
    assert r["missing"] == []
    assert r["missing_top"] is False
    assert r["top"] == {
        "name": "top",
        "defined": True,
        "file": "rtl/top.v",
        "line": 1,
    }
    assert r["defined_modules"] == {
        "leaf": {"file": "rtl/leaf.v", "line": 1},
        "top": {"file": "rtl/top.v", "line": 1},
    }
    assert r["instance_count"] == 1
    assert r["notes"] == []


def test_top_defined_in_second_file_and_first_definition_wins():
    files = {
        "rtl/leaf.v": "module leaf;\nendmodule\n",
        "tb/top.v": "module top;\n  leaf u_leaf();\nendmodule\n",
        "rtl/dup.v": "module leaf;\nendmodule\n",
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["top"]["file"] == "tb/top.v"
    assert r["top"]["line"] == 1
    # first definition in files order wins
    assert r["defined_modules"]["leaf"] == {"file": "rtl/leaf.v", "line": 1}
    assert r["instance_count"] == 1


def test_missing_child_reports_site_file_line_parent():
    files = {
        "tb/tb.v": (
            "module tb;\n"
            "  wire clk;\n"
            "  // instantiate the missing DUT\n"
            "  fifo_core u_fifo (.clk(clk));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert r["ok"] is True
    assert r["missing"] == [
        {
            "module": "fifo_core",
            "instances": [],
            "sites": [
                {
                    "file": "tb/tb.v",
                    "line": 4,
                    "parent_module": "tb",
                    "instance": "u_fifo",
                }
            ],
            "from_hierarchy": False,
            "in_sources": False,
        }
    ]
    assert r["instance_count"] == 1
    assert r["missing_top"] is False
    # top was not specified, so this is not a missing-top error
    assert r["top"] == {"name": None, "defined": False, "file": None, "line": None}
    assert "top 未指定" in r["notes"]


def test_missing_root_top():
    files = {"tb/tb.v": "module tb;\nendmodule\n"}
    r = analyze_sources(files, top="ghost_top")
    assert r["missing_top"] is True
    assert r["top"] == {
        "name": "ghost_top",
        "defined": False,
        "file": None,
        "line": None,
    }
    # A top module is not instantiated, so it is not in `missing`.
    assert r["missing"] == []
    assert r["instance_count"] == 0
    assert any("ghost_top" in n for n in r["notes"])


def test_top_given_and_defined_is_not_missing():
    files = {"a.v": "module only_top;\nendmodule\n"}
    r = analyze_sources(files, top="only_top")
    assert r["missing_top"] is False
    assert r["top"]["defined"] is True
    assert r["top"]["file"] == "a.v"
    assert r["top"]["line"] == 1
    assert r["notes"] == []


def test_no_top_given():
    r = analyze_sources({"a.v": "module a;\nendmodule\n"})
    assert r["top"] == {"name": None, "defined": False, "file": None, "line": None}
    assert r["missing_top"] is False
    assert r["notes"] == ["top 未指定"]


def test_whitespace_top_is_treated_as_not_given():
    r = analyze_sources({"a.v": "module a;\nendmodule\n"}, top="   ")
    assert r["top"]["name"] is None
    assert r["missing_top"] is False
    assert "top 未指定" in r["notes"]


# ---------------------------------------------------------------------------
# Instantiation syntax
# ---------------------------------------------------------------------------


def test_parameterized_multiline_instantiation_and_definition():
    files = {
        "rtl/top.v": (
            "module top;\n"
            "  wire clk, rst_n;\n"
            "  async_fifo #(\n"
            "      .DATA_W(32),   // data width\n"
            "      .DEPTH(16)\n"
            "  ) u_fifo (\n"
            "      .clk(clk),\n"
            "      .rst_n(rst_n)\n"
            "  );\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert list(_by_name(r)) == ["async_fifo"]
    entry = r["missing"][0]
    assert entry["sites"] == [
        {
            "file": "rtl/top.v",
            "line": 3,
            "parent_module": "top",
            "instance": "u_fifo",
        }
    ]
    assert entry["from_hierarchy"] is False
    assert r["instance_count"] == 1
    # The parameterised *definition* of a module must not look like an instance.
    files2 = {
        "rtl/async_fifo.v": (
            "module async_fifo #(\n"
            "    parameter int DATA_W = 8,\n"
            "    parameter int DEPTH = 16\n"
            ") (\n"
            "    input wire clk,\n"
            "    input wire rst_n\n"
            ");\n"
            "endmodule\n"
        )
    }
    r2 = analyze_sources(files2, top="async_fifo")
    assert r2["missing"] == []
    assert r2["missing_top"] is False
    assert r2["instance_count"] == 0
    assert r2["defined_modules"]["async_fifo"] == {
        "file": "rtl/async_fifo.v",
        "line": 1,
    }


def test_instance_array():
    files = {
        "top.v": (
            "module top;\n"
            "  wire clk;\n"
            "  fifo_core u_fifo [3:0] (.clk(clk));\n"
            "  fifo_core u_fifo2 [ 1 : 0 ] (.clk(clk));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    entry = _by_name(r)["fifo_core"]
    assert [(s["line"], s["instance"]) for s in entry["sites"]] == [
        (3, "u_fifo"),
        (4, "u_fifo2"),
    ]
    assert r["instance_count"] == 2
    # An instance array declaration (not an instantiation) must not match.
    r2 = analyze_sources(
        {"top.v": "module top;\n  fifo_core u_fifo [3:0];\nendmodule\n"}
    )
    assert r2["missing"] == []
    assert r2["instance_count"] == 0


def test_parameter_override_with_nested_parens_and_function_call():
    files = {
        "top.v": (
            "module top;\n"
            "  localparam int N = 4;\n"
            "  ram #(.DEPTH($clog2(N) + 1), .WIDTH((8 + 4) / 2)) u_ram ();\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    entry = _by_name(r)["ram"]
    assert entry["sites"] == [
        {"file": "top.v", "line": 3, "parent_module": "top", "instance": "u_ram"}
    ]
    assert r["instance_count"] == 1


def test_same_line_multiple_instantiations():
    files = {
        "top.v": (
            "module top;\n"
            "  wire a;\n"
            "  fifo_core u0 (.a(a)); fifo_core u1 (.a(a));\n"
            "  fifo_core u2 (.a(a));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert list(_by_name(r)) == ["fifo_core"]
    entry = r["missing"][0]
    assert [(s["line"], s["instance"]) for s in entry["sites"]] == [
        (3, "u0"),
        (3, "u1"),
        (4, "u2"),
    ]
    assert r["instance_count"] == 3


def test_multiple_instantiations_merged_and_missing_sorted():
    files = {
        "top.v": (
            "module top;\n"
            "  zeta u_z ();\n"
            "  alpha u_a1 ();\n"
            "  alpha u_a2 ();\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert [m["module"] for m in r["missing"]] == ["alpha", "zeta"]
    alpha = _by_name(r)["alpha"]
    assert [(s["line"], s["instance"], s["parent_module"]) for s in alpha["sites"]] == [
        (3, "u_a1", "top"),
        (4, "u_a2", "top"),
    ]
    assert _by_name(r)["zeta"]["sites"][0]["instance"] == "u_z"
    assert r["instance_count"] == 3


def test_module_defined_in_one_file_instantiated_in_another_both_orders():
    leaf = "module leaf;\nendmodule\n"
    top = "module top;\n  leaf u_leaf ();\nendmodule\n"
    for files in (
        {"rtl/leaf.v": leaf, "rtl/top.v": top},
        {"rtl/top.v": top, "rtl/leaf.v": leaf},
    ):
        r = analyze_sources(files, top="top")
        assert r["missing"] == []
        assert r["missing_top"] is False
        assert r["instance_count"] == 1


def test_one_line_module_and_instances():
    files = {"a.v": "module a; endmodule\nmodule b; a u_a(); endmodule\n"}
    r = analyze_sources(files)
    assert r["missing"] == []
    # first module `a` is only defined, never instantiated; b's body instantiates it
    assert r["instance_count"] == 1
    assert r["defined_modules"] == {
        "a": {"file": "a.v", "line": 1},
        "b": {"file": "a.v", "line": 2},
    }
    # `module b; a u_a(); endmodule` : the site's parent module is b.
    r2 = analyze_sources({"a.v": "module b; missing_mod u_m(); endmodule\n"})
    assert _by_name(r2)["missing_mod"]["sites"] == [
        {"file": "a.v", "line": 1, "parent_module": "b", "instance": "u_m"}
    ]


def test_instantiation_after_various_statement_prefixes():
    # v0.24.0: the condition is an UNKNOWN identifier so both generate branches
    # stay active (a constant `if (1)` would make the else branch inactive).
    files = {
        "top.v": (
            "module top;\n"
            "  wire a;\n"
            "  generate\n"
            "    if (UNKNOWN_COND) fifo_core u_after_paren (.a(a));\n"
            "    else fifo_core u_after_else (.a(a));\n"
            "    begin : g_label\n"
            "      fifo_core u_after_label (.a(a));\n"
            "    end : g_label\n"
            "    fifo_core u_after_end (.a(a));\n"
            "  endgenerate\n"
            "  initial begin\n"
            "  end\n"
            "  fifo_core u_after_end2 (.a(a));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    entry = _by_name(r)["fifo_core"]
    assert [(s["line"], s["instance"]) for s in entry["sites"]] == [
        (4, "u_after_paren"),
        (5, "u_after_else"),
        (7, "u_after_label"),
        (9, "u_after_end"),
        (13, "u_after_end2"),
    ]
    assert all(s["parent_module"] == "top" for s in entry["sites"])
    assert r["instance_count"] == 5


# ---------------------------------------------------------------------------
# Things that must NOT be reported
# ---------------------------------------------------------------------------


def test_builtin_primitives_not_flagged():
    files = {
        "top.v": (
            "module top(input a, b, output y);\n"
            "  wire n1, n2;\n"
            "  and g1(n1, a, b);\n"
            "  nand g2(n2, a, b);\n"
            "  or g3(y, n1, n2);\n"
            "  nor g4(y, a, b);\n"
            "  xor g5(y, a, b);\n"
            "  xnor g6(y, a, b);\n"
            "  not g7(y, a);\n"
            "  buf g8(y, a);\n"
            "  bufif0 g9(y, a, b);\n"
            "  bufif1 g10(y, a, b);\n"
            "  notif0 g11(y, a, b);\n"
            "  notif1 g12(y, a, b);\n"
            "  nmos g13(y, a, b);\n"
            "  pmos g14(y, a, b);\n"
            "  cmos g15(y, a, b);\n"
            "  rnmos g16(y, a, b);\n"
            "  rpmos g17(y, a, b);\n"
            "  rcmos g18(y, a, b);\n"
            "  tran g19(a, b);\n"
            "  rtran g20(a, b);\n"
            "  tranif0 g21(a, b, y);\n"
            "  tranif1 g22(a, b, y);\n"
            "  rtranif0 g23(a, b, y);\n"
            "  rtranif1 g24(a, b, y);\n"
            "  pullup g25(y);\n"
            "  pulldown g26(y);\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 0


def test_procedural_and_keyword_statements_not_flagged():
    files = {
        "top.v": (
            "module top #(parameter W = 8) (\n"
            "    input logic clk,\n"
            "    input logic rst_n,\n"
            "    output logic [W-1:0] q\n"
            ");\n"
            "  logic [W-1:0] n;\n"
            "  always_ff @(posedge clk or negedge rst_n) begin\n"
            "    if (!rst_n) q <= '0;\n"
            "    else q <= n;\n"
            "  end\n"
            "  always_comb begin\n"
            "    case (q)\n"
            "      8'h00: n = 8'h01;\n"
            "      default: n = q + 8'h01;\n"
            "    endcase\n"
            "  end\n"
            "  assign n = q;\n"
            "  function automatic [W-1:0] inc(input [W-1:0] v);\n"
            "    inc = v + 1'b1;\n"
            "  endfunction\n"
            "  task automatic do_nothing(input int x);\n"
            "    if (x > 0) begin\n"
            "      repeat (x) begin\n"
            "        #1;\n"
            "      end\n"
            "    end\n"
            "  endtask\n"
            "  initial begin\n"
            "    for (int i = 0; i < 4; i++) begin\n"
            "      while (i < 2) begin\n"
            "        $display(\"i=%0d\", i);\n"
            "        i++;\n"
            "      end\n"
            "    end\n"
            "  end\n"
            "  generate\n"
            "    for (genvar gi = 0; gi < 2; gi++) begin : g_loop\n"
            "      if (gi == 0) begin : g_zero\n"
            "        assign n = q;\n"
            "      end\n"
            "    end\n"
            "  endgenerate\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 0
    assert r["missing_top"] is False


def test_function_declarations_with_user_return_types_not_flagged():
    files = {
        "top.v": (
            "module top;\n"
            "  typedef logic [7:0] byte_t;\n"
            "  function byte_t next_val(input byte_t v);\n"
            "    return v + 1;\n"
            "  endfunction\n"
            "  function automatic my_type make(input int x);\n"
            "    make = x;\n"
            "  endfunction\n"
            "  extern function my_ret_t calc(input int x);\n"
            "  import \"DPI-C\" function int add(input int a, input int b);\n"
            "  import \"DPI-C\" function my_type dpi_make(input int a);\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert r["missing"] == []
    assert r["instance_count"] == 0


def test_variable_declarations_with_user_types_not_flagged():
    files = {
        "top.v": (
            "module top;\n"
            "  foo bar;\n"
            "  foo baz = x;\n"
            "  foo qux [3:0];\n"
            "  wire foo wbar;\n"
            "  logic [7:0] mem [0:3];\n"
            "  my_pkg::some_type_t obj;\n"
            "  my_class #(8) obj2 = new();\n"
            "  my_class #(.W(8)) obj3 = new();\n"
            "  my_class #(8) obj4;\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert r["missing"] == []
    assert r["instance_count"] == 0


def test_comments_and_strings_containing_fake_instantiations_ignored():
    files = {
        "top.v": (
            "module top;\n"
            "  // fake_line u_comment (.a(a));\n"
            "  /* fake_block u_block (\n"
            "       .a(a)\n"
            "     ); */\n"
            "  wire a;\n"
            "  initial begin\n"
            "    $display(\"fake_string u_string (.a(a));\");\n"
            "    $display(\"/* not a comment */ fake_in_str u_s (.a(a));\");\n"
            "    $display(\"http://example.invalid/x\"); real_after u_after (.a(a));\n"
            "  end\n"
            "  // module fake_module; endmodule\n"
            "  /* module another_fake; endmodule */\n"
            "  real_mod u_real (.a(a));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert sorted(_by_name(r)) == ["real_after", "real_mod"]
    assert _by_name(r)["real_mod"]["sites"] == [
        {"file": "top.v", "line": 14, "parent_module": "top", "instance": "u_real"}
    ]
    assert _by_name(r)["real_after"]["sites"] == [
        {"file": "top.v", "line": 10, "parent_module": "top", "instance": "u_after"}
    ]
    assert set(r["defined_modules"]) == {"top"}
    assert r["instance_count"] == 2


def test_fake_module_definitions_in_comments_and_strings_do_not_define():
    files = {
        "top.v": (
            "// module missing_a; endmodule\n"
            "/* module missing_b; endmodule */\n"
            "module top;\n"
            "  initial $display(\"module missing_c; endmodule\");\n"
            "  missing_a u_a ();\n"
            "  missing_b u_b ();\n"
            "  missing_c u_c ();\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert sorted(_by_name(r)) == ["missing_a", "missing_b", "missing_c"]
    assert r["defined_modules"] == {"top": {"file": "top.v", "line": 3}}
    assert r["instance_count"] == 3


def test_compiler_directives_and_multiline_defines_ignored():
    files = {
        "top.v": (
            "`timescale 1ns/1ps\n"
            "`include \"defs.vh\"\n"
            "`define FAKE_INST(name) \\\n"
            "    fake_from_macro name (.a(a));\n"
            "`define DECL module fake_def; endmodule\n"
            "`define WIDTH 8\n"
            "`ifdef WIDTH\n"
            "module top;\n"
            "  wire a;\n"
            "  real_mod u_real (.a(a));\n"
            "`endif\n"
            "`define ANOTHER \\\n"
            "  missing_cont u_cont (.a(a));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert sorted(_by_name(r)) == ["real_mod"]
    assert _by_name(r)["real_mod"]["sites"] == [
        {"file": "top.v", "line": 10, "parent_module": "top", "instance": "u_real"}
    ]
    for bad in ("fake_def", "fake_from_macro", "missing_cont"):
        assert bad not in r["defined_modules"]
        assert bad not in _by_name(r)
    assert r["instance_count"] == 1


def test_directive_text_does_not_define_or_instantiate_inside_module_body():
    files = {
        "top.v": (
            "module top;\n"
            "  `define LOCAL_FAKE fake_local u_f (.a(a));\n"
            "  wire a;\n"
            "  real_mod u_real (.a(a));\n"
            "  `include \"more_instances.vh\"\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert sorted(_by_name(r)) == ["real_mod"]
    assert r["instance_count"] == 1


# ---------------------------------------------------------------------------
# Generate blocks
# ---------------------------------------------------------------------------


def test_generated_instances_inside_generate_are_found():
    files = {
        "top.v": (
            "module top;\n"
            "  wire a;\n"
            "  generate\n"
            "    for (genvar i = 0; i < 2; i++) begin : g_lane\n"
            "      fifo_core u_fifo (.a(a));\n"
            "    end\n"
            "    if (1) begin : g_cond\n"
            "      fifo_core u_cond (.a(a));\n"
            "    end\n"
            "    else fifo_core u_else (.a(a));\n"
            "  endgenerate\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    entry = _by_name(r)["fifo_core"]
    # v0.24.0: `if (1)` is constant → the else branch is inactive and dropped.
    assert [(s["line"], s["instance"], s["parent_module"]) for s in entry["sites"]] == [
        (5, "u_fifo", "top"),
        (8, "u_cond", "top"),
    ]
    assert r["instance_count"] == 2
    assert r["missing_top"] is False

    # ...but an unknown condition keeps BOTH branches active (conservative).
    unknown = files["top.v"].replace("if (1) begin : g_cond", "if (SOME_FLAG) begin : g_cond")
    r2 = analyze_sources({"top.v": unknown}, top="top")
    entry2 = _by_name(r2)["fifo_core"]
    assert [(s["line"], s["instance"]) for s in entry2["sites"]] == [
        (5, "u_fifo"),
        (8, "u_cond"),
        (10, "u_else"),
    ]
    assert r2["instance_count"] == 3


def test_generate_instance_of_defined_module_not_missing():
    files = {
        "rtl/fifo_core.v": "module fifo_core(input wire a);\nendmodule\n",
        "rtl/top.v": (
            "module top;\n"
            "  wire a;\n"
            "  generate\n"
            "    for (genvar i = 0; i < 2; i++) begin : g_lane\n"
            "      fifo_core u_fifo (.a(a));\n"
            "    end\n"
            "  endgenerate\n"
            "endmodule\n"
        ),
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 1


# ---------------------------------------------------------------------------
# Hierarchy merging
# ---------------------------------------------------------------------------


def test_hierarchy_def_none_is_merged_with_textual_finding():
    files = {
        "tb/tb.v": (
            "module tb;\n"
            "  wire clk;\n"
            "  fifo_core u_fifo (.clk(clk));\n"
            "endmodule\n"
        )
    }
    hierarchy = {
        "instances": [
            {
                "path": "tb",
                "module": "tb",
                "parent": None,
                "def": {"file": "tb/tb.v", "line": 1, "col": 0},
            },
            {
                "path": "tb.u_fifo",
                "module": "fifo_core",
                "parent": "tb",
                "def": None,
            },
        ],
        "module_defs": {"tb": {"file": "tb/tb.v", "line": 1, "col": 0}},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["missing"] == [
        {
            "module": "fifo_core",
            "instances": [
                {
                    "path": "tb.u_fifo",
                    "parent_module": "tb",
                    "file": "tb/tb.v",
                    "line": 3,
                }
            ],
            "sites": [
                {
                    "file": "tb/tb.v",
                    "line": 3,
                    "parent_module": "tb",
                    "instance": "u_fifo",
                }
            ],
            "from_hierarchy": True,
            "in_sources": False,
        }
    ]
    assert r["instance_count"] == 1
    assert r["missing_top"] is False
    assert r["notes"] == []


def test_hierarchy_only_missing_instance():
    files = {"tb/tb.v": "module tb;\n  wire clk;\nendmodule\n"}
    hierarchy = {
        "instances": [
            {
                "path": "tb",
                "module": "tb",
                "parent": None,
                "def": {"file": "tb/tb.v", "line": 1, "col": 0},
            },
            {
                "path": "tb.u_fifo",
                "module": "fifo_core",
                "parent": "tb",
                "def": None,
            },
        ],
        "module_defs": {"tb": {"file": "tb/tb.v", "line": 1, "col": 0}},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["missing"] == [
        {
            "module": "fifo_core",
            "instances": [
                {
                    "path": "tb.u_fifo",
                    "parent_module": "tb",
                    "file": None,
                    "line": None,
                }
            ],
            "sites": [],
            "from_hierarchy": True,
            "in_sources": False,
        }
    ]
    assert r["instance_count"] == 1
    assert any("fifo_core" in n and "层级" in n for n in r["notes"])


def test_hierarchy_module_def_and_instance_def_are_definition_evidence():
    files = {
        "tb/tb.v": (
            "module tb;\n"
            "  fifo_core u_fifo (.clk(clk));\n"
            "  counter u_cnt ();\n"
            "endmodule\n"
        )
    }
    hierarchy = {
        "instances": [
            {
                "path": "tb.u_fifo",
                "module": "fifo_core",
                "parent": "tb",
                "def": {"file": "rtl/fifo_core.v", "line": 5, "col": 0},
            },
            {
                "path": "tb.u_cnt",
                "module": "counter",
                "parent": "tb",
                "def": {"file": "rtl/counter.v", "line": 7, "col": 0},
            },
        ],
        "module_defs": {"fifo_core": {"file": "rtl/fifo_core.v", "line": 5, "col": 0}},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["missing"] == []
    assert r["defined_modules"]["fifo_core"] == {"file": "rtl/fifo_core.v", "line": 5}
    assert r["defined_modules"]["counter"] == {"file": "rtl/counter.v", "line": 7}
    assert r["instance_count"] == 2
    assert r["top"] == {
        "name": "tb",
        "defined": True,
        "file": "tb/tb.v",
        "line": 1,
    }


def test_hierarchy_def_none_does_not_override_textual_definition():
    files = {
        "rtl/fifo_core.v": "module fifo_core;\nendmodule\n",
        "tb/tb.v": "module tb;\n  fifo_core u_fifo ();\nendmodule\n",
    }
    hierarchy = {
        "instances": [
            {
                "path": "tb",
                "module": "tb",
                "parent": None,
                "def": {"file": "tb/tb.v", "line": 1, "col": 0},
            },
            {"path": "tb.u_fifo", "module": "fifo_core", "parent": "tb", "def": None},
        ],
        "module_defs": {},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["missing"] == []
    assert r["missing_top"] is False
    assert r["instance_count"] == 1
    assert r["defined_modules"] == {
        "fifo_core": {"file": "rtl/fifo_core.v", "line": 1},
        "tb": {"file": "tb/tb.v", "line": 1},
    }


def test_hierarchy_missing_root_with_def_none():
    hierarchy = {
        "instances": [
            {"path": "ghost", "module": "ghost", "parent": None, "def": None}
        ],
        "module_defs": {},
    }
    r = analyze_sources({}, top="ghost", hierarchy=hierarchy)
    assert r["missing_top"] is True
    assert r["top"]["defined"] is False
    assert [m["module"] for m in r["missing"]] == ["ghost"]
    entry = r["missing"][0]
    assert entry["from_hierarchy"] is True
    assert entry["sites"] == []
    assert entry["instances"] == [
        {"path": "ghost", "parent_module": None, "file": None, "line": None}
    ]
    assert r["instance_count"] == 1
    assert "no source files" in r["notes"]


def test_hierarchy_can_fill_root_top_definition():
    files = {"tb/tb.v": "// top source not loaded\n"}
    hierarchy = {
        "instances": [
            {
                "path": "tb",
                "module": "tb",
                "parent": None,
                "def": {"file": "tb/tb.v", "line": 7, "col": 0},
            }
        ],
        "module_defs": {},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["top"] == {
        "name": "tb",
        "defined": True,
        "file": "tb/tb.v",
        "line": 7,
    }
    assert r["missing_top"] is False
    assert r["missing"] == []
    assert r["instance_count"] == 0


def test_hierarchy_known_instance_without_text_site_is_counted_but_not_missing():
    files = {"tb/tb.v": "module tb;\n  wire clk;\nendmodule\n"}
    hierarchy = {
        "instances": [
            {
                "path": "tb",
                "module": "tb",
                "parent": None,
                "def": {"file": "tb/tb.v", "line": 1, "col": 0},
            },
            {
                "path": "tb.u_fifo",
                "module": "fifo_core",
                "parent": "tb",
                "def": {"file": "rtl/fifo_core.v", "line": 3, "col": 0},
            },
        ],
        "module_defs": {"fifo_core": {"file": "rtl/fifo_core.v", "line": 3, "col": 0}},
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert r["missing"] == []
    assert r["instance_count"] == 1
    assert r["defined_modules"]["fifo_core"] == {"file": "rtl/fifo_core.v", "line": 3}
    assert r["notes"] == []


def test_hierarchy_duplicate_and_malformed_entries_do_not_crash():
    files = {
        "tb/tb.v": (
            "module tb;\n"
            "  fifo_core u_fifo ();\n"
            "endmodule\n"
        )
    }
    hierarchy = {
        "instances": [
            None,
            "not-a-dict",
            {"path": "", "module": "fifo_core", "parent": "tb", "def": None},
            {"path": "tb.u_other", "module": "?", "parent": "tb", "def": None},
            {"path": "tb.u_bad", "module": "", "parent": "tb", "def": None},
            {"path": "tb.u_fifo", "module": "fifo_core", "parent": "tb", "def": {}},
            {"path": "tb.u_fifo", "module": "fifo_core", "parent": "tb", "def": None},
            {"path": "tb.u_two", "module": "fifo_core", "parent": "tb", "def": None},
        ],
        "module_defs": "not-a-dict",
    }
    r = analyze_sources(files, top="tb", hierarchy=hierarchy)
    assert sorted(_by_name(r)) == ["fifo_core"]
    entry = _by_name(r)["fifo_core"]
    assert [i["path"] for i in entry["instances"]] == ["tb.u_fifo", "tb.u_two"]
    assert len(entry["sites"]) == 1
    assert entry["from_hierarchy"] is True
    # one textual site + one hierarchy-only instance (tb.u_two)
    assert r["instance_count"] == 2


# ---------------------------------------------------------------------------
# Interface / class / UVM-style code
# ---------------------------------------------------------------------------


def test_class_uvm_style_and_interface_instance_no_false_positives():
    files = {
        "tb/my_if.sv": (
            "interface my_if(input logic clk);\n"
            "  logic [7:0] data;\n"
            "endinterface\n"
        ),
        "rtl/counter_dut.sv": (
            "module counter_dut(input logic clk, output logic [7:0] q);\n"
            "  assign q = 8'h00;\n"
            "endmodule\n"
        ),
        "tb/my_pkg.sv": (
            "package my_pkg;\n"
            "  import uvm_pkg::*;\n"
            "  `include \"uvm_macros.svh\"\n"
            "  class my_item extends uvm_sequence_item;\n"
            "    rand bit [7:0] data;\n"
            "    constraint c_data { data inside {[1:10]}; }\n"
            "    function new(string name = \"my_item\");\n"
            "      super.new(name);\n"
            "    endfunction\n"
            "    virtual function string convert2string();\n"
            "      return $sformatf(\"data=%0d\", data);\n"
            "    endfunction\n"
            "  endclass\n"
            "  class my_test extends uvm_test;\n"
            "    my_env env;\n"
            "    virtual my_if vif;\n"
            "    function new(string name = \"my_test\", uvm_component parent = null);\n"
            "      super.new(name, parent);\n"
            "    endfunction\n"
            "    function void build_phase(uvm_phase phase);\n"
            "      super.build_phase(phase);\n"
            "      env = my_env::type_id::create(\"env\", this);\n"
            "      uvm_config_db#(virtual my_if)::set(this, \"env.agent*\", \"vif\", vif);\n"
            "      uvm_config_db#(int)::set(this, \"env\", \"count\", 4);\n"
            "    endfunction\n"
            "    task run_phase(uvm_phase phase);\n"
            "      my_item item;\n"
            "      my_seq seq;\n"
            "      phase.raise_objection(this);\n"
            "      seq = my_seq::type_id::create(\"seq\");\n"
            "      seq.start(env.agent.sequencer);\n"
            "      `uvm_info(\"TEST\", $sformatf(\"done %0d\", 1), UVM_LOW)\n"
            "      phase.drop_objection(this);\n"
            "    endtask\n"
            "  endclass\n"
            "endpackage\n"
        ),
        "tb/tb_top.sv": (
            "module tb_top;\n"
            "  import uvm_pkg::*;\n"
            "  import my_pkg::*;\n"
            "  logic clk;\n"
            "  logic [7:0] q;\n"
            "  my_if vif(.clk(clk));\n"
            "  counter_dut dut(.clk(clk), .q(q));\n"
            "  initial run_test(\"my_test\");\n"
            "endmodule\n"
        ),
    }
    r = analyze_sources(files, top="tb_top")
    assert r["missing"] == []
    assert r["missing_top"] is False
    assert r["instance_count"] == 1
    assert "my_if" not in r["defined_modules"]
    assert set(r["defined_modules"]) == {"counter_dut", "tb_top"}


def test_interface_declared_in_same_file_is_not_reported_missing():
    files = {
        "tb.sv": (
            "interface bus_if(input logic clk);\n"
            "  logic [7:0] data;\n"
            "endinterface\n"
            "module tb;\n"
            "  logic clk;\n"
            "  bus_if u_if(.clk(clk));\n"
            "  real_dut u_dut(.clk(clk));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="tb")
    assert [m["module"] for m in r["missing"]] == ["real_dut"]
    assert _by_name(r)["real_dut"]["sites"] == [
        {"file": "tb.sv", "line": 7, "parent_module": "tb", "instance": "u_dut"}
    ]
    assert "bus_if" not in r["defined_modules"]
    assert r["instance_count"] == 1


def test_bind_statement_not_flagged_as_instantiation():
    files = {
        "top.v": (
            "module top;\n"
            "  wire a;\n"
            "endmodule\n"
            "bind top checker_mod u_chk (.a(a));\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 0


def test_bind_inside_module_not_flagged():
    files = {
        "top.v": (
            "module top;\n"
            "  wire a;\n"
            "  bind top checker_mod u_chk (.a(a));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 0


# ---------------------------------------------------------------------------
# Definition syntax
# ---------------------------------------------------------------------------


def test_module_definition_syntax_variants():
    files = {
        "defs.v": (
            "// header comment\n"
            "`timescale 1ns/1ps\n"
            "module automatic m_auto;\n"
            "endmodule\n"
            "module static m_static (input wire a);\n"
            "endmodule\n"
            "macromodule m_macro #(\n"
            "  parameter W = 8\n"
            ") (\n"
            "  input wire [W-1:0] d,\n"
            "  output wire [W-1:0] q\n"
            ");\n"
            "endmodule\n"
            "module m_import import pkg::*; (input logic clk);\n"
            "endmodule\n"
            "module m_oneline(input a); endmodule : m_oneline\n"
            "module m_plain;\n"
            "endmodule : m_plain\n"
            "module\n"
            "  m_newline_name;\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert r["missing"] == []
    assert r["instance_count"] == 0
    assert r["defined_modules"] == {
        "m_auto": {"file": "defs.v", "line": 3},
        "m_static": {"file": "defs.v", "line": 5},
        "m_macro": {"file": "defs.v", "line": 7},
        "m_import": {"file": "defs.v", "line": 14},
        "m_oneline": {"file": "defs.v", "line": 16},
        "m_plain": {"file": "defs.v", "line": 17},
        "m_newline_name": {"file": "defs.v", "line": 19},
    }


def test_module_keyword_in_comment_does_not_define_and_site_line_numbers_survive():
    files = {
        "a.v": (
            "/* a block comment that spans\n"
            "   several lines and mentions module fake_one; endmodule */\n"
            "// module fake_two; endmodule\n"
            "module real_mod;\n"
            "  // q\n"
            "endmodule\n"
        ),
    }
    r = analyze_sources(files, top="real_mod")
    assert r["defined_modules"] == {"real_mod": {"file": "a.v", "line": 4}}
    assert r["missing"] == []
    assert r["top"] == {"name": "real_mod", "defined": True, "file": "a.v", "line": 4}


def test_module_body_after_import_header_assigns_parent_module():
    files = {
        "top.sv": (
            "module top import some_pkg::*; (input logic clk);\n"
            "  missing_mod u_m (.clk(clk));\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files)
    assert _by_name(r)["missing_mod"]["sites"] == [
        {"file": "top.sv", "line": 2, "parent_module": "top", "instance": "u_m"}
    ]


def test_definitions_and_sites_across_multiple_modules_in_one_file():
    files = {
        "all.v": (
            "module first;\n"
            "  second u_second ();\n"
            "endmodule\n"
            "\n"
            "module second;\n"
            "  third u_third ();\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="first")
    assert r["missing_top"] is False
    assert len(r["missing"]) == 1
    entry = _by_name(r)["third"]
    assert entry["sites"] == [
        {"file": "all.v", "line": 6, "parent_module": "second", "instance": "u_third"}
    ]
    assert r["defined_modules"] == {
        "first": {"file": "all.v", "line": 1},
        "second": {"file": "all.v", "line": 5},
    }
    assert r["instance_count"] == 2


# ---------------------------------------------------------------------------
# Real examples + robustness
# ---------------------------------------------------------------------------


def test_real_counter_example_has_no_missing_modules():
    counter = (ROOT / "examples" / "counter" / "rtl" / "counter.v").read_text(
        encoding="utf-8"
    )
    tb = (ROOT / "examples" / "counter" / "tb" / "tb.v").read_text(encoding="utf-8")
    files = {"rtl/counter.v": counter, "tb/tb.v": tb}
    r = analyze_sources(files, top="tb")
    assert r["ok"] is True
    assert r["missing"] == []
    assert r["missing_top"] is False
    assert r["top"] == {"name": "tb", "defined": True, "file": "tb/tb.v", "line": 7}
    assert r["defined_modules"] == {
        "counter": {"file": "rtl/counter.v", "line": 7},
        "tb": {"file": "tb/tb.v", "line": 7},
    }
    # tb.v instantiates `counter` twice (dut, u_small); both are defined.
    assert r["instance_count"] == 2
    assert r["notes"] == []


def test_real_counter_example_with_missing_dut_is_detected():
    tb = (ROOT / "examples" / "counter" / "tb" / "tb.v").read_text(encoding="utf-8")
    r = analyze_sources({"tb/tb.v": tb}, top="tb")
    assert [m["module"] for m in r["missing"]] == ["counter"]
    entry = r["missing"][0]
    assert entry["sites"] == [
        {"file": "tb/tb.v", "line": 25, "parent_module": "tb", "instance": "dut"},
        {"file": "tb/tb.v", "line": 41, "parent_module": "tb", "instance": "u_small"},
    ]
    assert entry["from_hierarchy"] is False
    assert r["missing_top"] is False
    assert r["instance_count"] == 2


def test_real_picorv32_file_reasonable_time_and_consistent():
    path = ROOT / "examples" / "picorv32_uvm" / "rtl" / "picorv32.v"
    text = path.read_text(encoding="utf-8")
    t0 = time.perf_counter()
    r = analyze_sources({"rtl/picorv32.v": text}, top="picorv32")
    elapsed = time.perf_counter() - t0
    assert r["ok"] is True
    assert r["missing"] == []
    assert r["missing_top"] is False
    assert r["top"] == {
        "name": "picorv32",
        "defined": True,
        "file": "rtl/picorv32.v",
        "line": 62,
    }
    for name in (
        "picorv32",
        "picorv32_regs",
        "picorv32_pcpi_mul",
        "picorv32_pcpi_fast_mul",
        "picorv32_pcpi_div",
        "picorv32_axi",
        "picorv32_axi_adapter",
        "picorv32_wb",
    ):
        assert name in r["defined_modules"], name
    # generate-block instances inside picorv32 are found
    assert r["instance_count"] >= 5
    # generous bound: the real file is ~100 KB and should be well under this
    assert elapsed < 5.0


def test_empty_inputs():
    r = analyze_sources({})
    assert r["ok"] is True
    assert r["top"] == {"name": None, "defined": False, "file": None, "line": None}
    assert r["missing_top"] is False
    assert r["missing"] == []
    assert r["defined_modules"] == {}
    assert r["instance_count"] == 0
    assert "no source files" in r["notes"]
    assert "top 未指定" in r["notes"]

    r2 = analyze_sources({"empty.v": ""}, top="top")
    assert r2["ok"] is True
    assert r2["missing"] == []
    assert r2["missing_top"] is True
    assert "no source files" in r2["notes"]


def test_blank_comment_only_files():
    r = analyze_sources(
        {
            "a.v": "// nothing but a comment\n/* and a block comment */\n",
            "b.v": "`timescale 1ns/1ps\n",
        },
        top="nothing",
    )
    assert r["ok"] is True
    assert r["missing"] == []
    assert r["defined_modules"] == {}
    assert r["instance_count"] == 0
    assert r["missing_top"] is True


def test_weird_binary_and_unterminated_content_does_not_raise():
    weird = (
        "\x00\x01\x02\xff\xfe garbage (((( )))) \"unterminated string\n"
        "module still_found;\n"
        "  `define X \\\n"
        "endmodule\n"
    )
    r = analyze_sources(
        {"weird.bin": weird, "none.v": None, "num.v": 123},
        top="still_found",
        hierarchy={"instances": "not-a-list", "module_defs": [1, 2, 3]},
    )
    assert r["ok"] is True
    assert "still_found" in r["defined_modules"]
    assert r["missing_top"] is False
    assert isinstance(r["missing"], list)

    r2 = analyze_sources(
        {"weird2.bin": "\x00\xff ) ( [ ] { } ` \" \n module x; endmodule\n"}
    )
    assert r2["ok"] is True
    assert "x" in r2["defined_modules"]


def test_bytes_values_are_decoded():
    files = {"a.v": b"module bytes_top;\nendmodule\n"}
    r = analyze_sources(files, top="bytes_top")
    assert r["defined_modules"] == {"bytes_top": {"file": "a.v", "line": 1}}
    assert r["missing_top"] is False


def test_malformed_hierarchy_types_do_not_raise():
    files = {"tb.v": "module tb;\n  missing_mod u_m ();\nendmodule\n"}
    for hierarchy in (
        None,
        [],
        "nope",
        42,
        {"instances": None, "module_defs": None},
        {"instances": [123, {"path": "tb.u_m"}, {"module": "x"}], "module_defs": {}},
    ):
        r = analyze_sources(files, top="tb", hierarchy=hierarchy)
        assert r["ok"] is True
        assert [m["module"] for m in r["missing"]] == ["missing_mod"]
        assert r["instance_count"] == 1


def test_input_files_are_not_mutated():
    files = {"a.v": "module a;\n  missing_mod u_m ();\nendmodule\n"}
    snapshot = dict(files)
    hierarchy = {
        "instances": [
            {"path": "a.u_m", "module": "missing_mod", "parent": "a", "def": None}
        ],
        "module_defs": {},
    }
    h_snapshot = repr(hierarchy)
    analyze_sources(files, top="a", hierarchy=hierarchy)
    assert files == snapshot
    assert repr(hierarchy) == h_snapshot




# ---------------------------------------------------------------------------
# v0.24.0 — false "missing source" reports: block labels + conditional branches
# (E203 CoreMark report: fake_qspi0_model_top / proc_s_int_evnt / sirv_gnrl_rrobin)
# ---------------------------------------------------------------------------


_MINI_UNUSED_BRANCHES = (
    "module child (\n"
    "    input  wire clk,\n"
    "    output wire y\n"
    ");\n"
    "    assign y = clk;\n"
    "endmodule\n"
    "\n"
    "module mini_top (\n"
    "    input  wire clk,\n"
    "    output wire y,\n"
    "    output reg  ev\n"
    ");\n"
    "    wire child_y;\n"
    "\n"
    "    child u_child (.clk(clk), .y(child_y));\n"
    "    assign y = child_y;\n"
    "\n"
    "    // (A) Undefined macro: the whole block is inactive, never compiled.\n"
    "`ifdef FAKE_FLASH_MODEL\n"
    "    fake_qspi0_model_top u_fake_qspi0_model_top (\n"
    "        .clk (clk)\n"
    "    );\n"
    "`endif\n"
    "\n"
    "    // (B) Inactive generate branch: ARBT_SCHEME is 0, so this is never elaborated.\n"
    "    localparam integer ARBT_SCHEME = 0;\n"
    "    generate\n"
    "        if (ARBT_SCHEME == 1) begin : rrobin_arbt\n"
    "            sirv_gnrl_rrobin u_sirv_gnrl_rrobin (\n"
    "                .grt_vec  (),\n"
    "                .req_vec  (),\n"
    "                .arbt_ena (),\n"
    "                .clk      (clk),\n"
    "                .rst_n    (clk)\n"
    "            );\n"
    "        end\n"
    "    endgenerate\n"
    "\n"
    "    // (C) Named always block: proc_s_int_evnt is a LABEL, not a module.\n"
    "    reg [2:0] r_mode;\n"
    "    always @(*) begin : proc_s_int_evnt\n"
    "        case (r_mode)\n"
    "            3'b000: ev = 1'b1;\n"
    "            3'b001: ev = ~clk;\n"
    "            default: ev = 1'b0;\n"
    "        endcase\n"
    "    end\n"
    "endmodule\n"
)


def test_v24_e203_minimal_repro_reports_no_missing_modules():
    """The report's mini reproducer: 3 bogus entries before v0.24.0 → 0 now."""
    files = {"mini_unused_branches.v": _MINI_UNUSED_BRANCHES}
    r = analyze_sources(files, top="mini_top")
    assert r["ok"] is True
    assert r["missing"] == [], [(m["module"], m["sites"]) for m in r["missing"]]
    assert r["missing_top"] is False
    # only child u_child and ... the inactive generate branch is gone; the
    # always-block label and case are not instantiations
    assert r["instance_count"] == 1
    assert r["defined_modules"]["mini_top"]["line"] == 8

    # same answer when the (incomplete) elaborated hierarchy is supplied
    hierarchy = {
        "instances": [
            {"path": "mini_top", "module": "mini_top", "parent": None, "def": None},
            {"path": "mini_top.u_child", "module": "child", "parent": "mini_top", "def": None},
        ],
        "module_defs": {},
    }
    r2 = analyze_sources(files, top="mini_top", hierarchy=hierarchy)
    assert r2["missing"] == []


def test_v24_named_block_label_before_case_is_not_an_instantiation():
    # Bug C: `begin : label` label must not be read as a TYPE followed by `case`.
    files = {
        "input_stage.v": (
            "module input_stage (input wire clk, input [2:0] r_mode, output reg ev);\n"
            "    always @(*) begin : proc_s_int_evnt\n"
            "        case (r_mode)\n"
            "            3'b000: ev = 1'b1;\n"
            "            default: ev = 1'b0;\n"
            "        endcase\n"
            "    end\n"
            "    always @(posedge clk) begin : other_proc\n"
            "        if (clk) ev <= 1'b1;\n"
            "    end\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="input_stage")
    assert r["missing"] == []
    assert r["instance_count"] == 0
    # a real instantiation *after* the label is still found
    files2 = {
        "top.v": (
            "module top;\n"
            "  always @(*) begin : proc_a\n"
            "    case (x)\n"
            "      default: ;\n"
            "    endcase\n"
            "  end\n"
            "  fifo_core u_fifo ();\n"
            "  generate if (FLAG) begin : g\n"
            "    fifo_core u_g ();\n"
            "  end endgenerate\n"
            "endmodule\n"
        )
    }
    r2 = analyze_sources(files2)
    assert [m["module"] for m in r2["missing"]] == ["fifo_core"]
    assert [(s["instance"], s["line"]) for s in r2["missing"][0]["sites"]] == [("u_fifo", 7), ("u_g", 9)]


def test_v24_case_casex_casez_are_keywords_not_instance_names():
    # `case (...)` right after a statement boundary used to be accepted as an
    # instance name because case/casex/casez were missing from _EXCLUDED.
    files = {
        "top.v": (
            "module top(input [1:0] sel, output reg y);\n"
            "  always @(*) begin\n"
            "    case (sel)\n"
            "      2'b00: y = 1'b0;\n"
            "      default: y = 1'b1;\n"
            "    endcase\n"
            "  end\n"
            "  always @(*) begin\n"
            "    casex (sel)\n"
            "      default: ;\n"
            "    endcase\n"
            "    casez (sel)\n"
            "      default: ;\n"
            "    endcase\n"
            "  end\n"
            "endmodule\n"
        )
    }
    r = analyze_sources(files, top="top")
    assert r["missing"] == []
    assert r["instance_count"] == 0
    assert "case" in _modcheck_excluded()


def _modcheck_excluded():
    from wavebridge import modcheck

    return modcheck._EXCLUDED


def test_v24_ifdef_undefined_branch_is_skipped_and_defined_branch_kept():
    text = (
        "module top;\n"
        "  wire clk;\n"
        "  real_ok u_ok (.clk(clk));\n"
        "`ifdef FAKE_FLASH_MODEL\n"
        "  fake_qspi0_model_top u_fake (.clk(clk));\n"
        "`endif\n"
        "`ifdef HAS_EXTRA\n"
        "  extra_mod u_extra (.clk(clk));\n"
        "`endif\n"
        "endmodule\n"
    )
    files = {"top.v": text}
    # without the macro: only real_ok is reported as missing
    r = analyze_sources(files, top="top")
    assert [m["module"] for m in r["missing"]] == ["real_ok"]
    assert r["missing"][0]["sites"] == [
        {"file": "top.v", "line": 3, "parent_module": "top", "instance": "u_ok"}
    ]
    # with HAS_EXTRA defined (run config defines) extra_mod is also reported
    r2 = analyze_sources(files, top="top", defines=["HAS_EXTRA", "-DOTHER=1"])
    assert [m["module"] for m in r2["missing"]] == ["extra_mod", "real_ok"]
    # FAKE_FLASH_MODEL defined → its instance becomes active too
    r3 = analyze_sources(files, top="top", defines=["HAS_EXTRA", "FAKE_FLASH_MODEL=1"])
    assert [m["module"] for m in r3["missing"]] == ["extra_mod", "fake_qspi0_model_top", "real_ok"]
    assert [s["instance"] for s in _by_name(r3)["fake_qspi0_model_top"]["sites"]] == ["u_fake"]


def test_v24_ifdef_elsif_else_and_macros_defined_in_sources():
    text = (
        "`define WANT_A\n"
        "`define WIDTH 8\n"
        "module top;\n"
        "`ifdef WANT_A\n"
        "  mod_a u_a ();\n"
        "`elsif WANT_B\n"
        "  mod_b u_b ();\n"
        "`else\n"
        "  mod_c u_c ();\n"
        "`endif\n"
        "`ifndef NOT_DEFINED\n"
        "  mod_d u_d ();\n"
        "`endif\n"
        "`ifdef WIDTH\n"
        "  mod_e u_e ();\n"
        "`endif\n"
        "endmodule\n"
    )
    r = analyze_sources({"top.v": text}, top="top")
    assert sorted(_by_name(r)) == ["mod_a", "mod_d", "mod_e"]
    assert r["instance_count"] == 3


def test_v24_ifdef_nested_and_inactive_define_ignored():
    text = (
        "`define OUTER\n"
        "module top;\n"
        "`ifdef OUTER\n"
        "  `ifdef INNER\n"
        "    wrong_inner u_1 ();\n"
        "  `else\n"
        "    right_else u_2 ();\n"
        "  `endif\n"
        "`else\n"
        "  `define OUTER_FROM_DEAD_BRANCH\n"
        "  dead_mod u_3 ();\n"
        "`endif\n"
        "`ifdef OUTER_FROM_DEAD_BRANCH\n"
        "  dead_leak u_4 ();\n"
        "`endif\n"
        "endmodule\n"
    )
    r = analyze_sources({"top.v": text}, top="top")
    assert [m["module"] for m in r["missing"]] == ["right_else"]
    assert r["instance_count"] == 1


def test_v24_macro_defined_by_include_and_by_earlier_file():
    inc = "`define FEATURE_X 1\n`define FEATURE_Y\n"
    files = {
        "inc/defs.vh": inc,
        "rtl/a.v": (
            "`include \"defs.vh\"\n"
            "module a;\n"
            "`ifdef FEATURE_X\n"
            "  from_x u_x ();\n"
            "`endif\n"
            "`ifdef FEATURE_Y\n"
            "  from_y u_y ();\n"
            "`endif\n"
            "endmodule\n"
        ),
        "rtl/b.v": (
            "module b;\n"
            "`ifdef FEATURE_X\n"
            "  b_from_x u_bx ();\n"
            "`endif\n"
            "endmodule\n"
        ),
    }
    r = analyze_sources(files, top="a")
    # defs.vh is included by a.v: both macros defined; a.v is scanned before b.v
    # so FEATURE_X is visible in b.v too (single compilation unit).
    assert sorted(_by_name(r)) == ["b_from_x", "from_x", "from_y"]


def test_v24_generate_if_uses_module_parameters_and_else_is_inactive():
    text = (
        "module arb #(parameter SCHEME = 0, parameter N = 4) (input clk);\n"
        "  generate\n"
        "    if (SCHEME == 0) begin : prio\n"
        "      prio_core u_prio (.clk(clk));\n"
        "    end\n"
        "    if (SCHEME == 1) begin : rr\n"
        "      rr_core u_rr (.clk(clk));\n"
        "    end\n"
        "    if (1) begin : cond_true\n"
        "      always_active u_yes (.clk(clk));\n"
        "    end else begin : cond_false\n"
        "      never_active u_no (.clk(clk));\n"
        "    end\n"
        "    if (N == 4) begin : n4\n"
        "      n4_core u_n4 (.clk(clk));\n"
        "    end\n"
        "  endgenerate\n"
        "endmodule\n"
    )
    r = analyze_sources({"arb.v": text}, top="arb")
    assert sorted(_by_name(r)) == ["always_active", "n4_core", "prio_core"]
    assert [s["instance"] for s in _by_name(r)["prio_core"]["sites"]] == ["u_prio"]
    assert r["instance_count"] == 3


def test_v24_generate_if_unknown_condition_is_conservative():
    text = (
        "module top #(parameter W = 8);\n"
        "  wire [W-1:0] bus;\n"
        "  generate\n"
        "    if (W > 4) begin : wide\n"
        "      wide_core u_wide (.bus(bus));\n"
        "    end\n"
        "    if (SOME_RUNTIME_FLAG) begin : unknown\n"
        "      maybe_core u_maybe (.bus(bus));\n"
        "    end else begin : unknown_else\n"
        "      maybe_else u_else (.bus(bus));\n"
        "    end\n"
        "    if (i == 0) begin : gen_item\n"
        "      item_core u_item (.bus(bus));\n"
        "    end\n"
        "  endgenerate\n"
        "endmodule\n"
    )
    r = analyze_sources({"top.v": text}, top="top")
    names = sorted(_by_name(r))
    assert "wide_core" in names and "maybe_core" in names and "maybe_else" in names and "item_core" in names
    assert r["instance_count"] == 4


def test_v24_generate_if_parameter_override_agreement():
    # module default SCHEME=0, but the only instance overrides it to 1 → the
    # rrobin branch is the active one and the priority branch is inactive.
    lib = (
        "module arb #(parameter SCHEME = 0) (input clk);\n"
        "  generate\n"
        "    if (SCHEME == 0) prio_core u_prio (.clk(clk));\n"
        "    else rr_core u_rr (.clk(clk));\n"
        "  endgenerate\n"
        "endmodule\n"
    )
    top1 = "module top(input clk);\n  arb #(.SCHEME(1)) u_arb (.clk(clk));\nendmodule\n"
    r = analyze_sources({"arb.v": lib, "top.v": top1}, top="top")
    assert sorted(_by_name(r)) == ["rr_core"]

    top0 = "module top(input clk);\n  arb #(.SCHEME(0)) u_arb (.clk(clk));\nendmodule\n"
    r0 = analyze_sources({"arb.v": lib, "top.v": top0}, top="top")
    assert sorted(_by_name(r0)) == ["prio_core"]

    # conflicting overrides → condition considered unknown → both branches kept
    top2 = (
        "module top(input clk);\n"
        "  arb #(.SCHEME(0)) u_arb0 (.clk(clk));\n"
        "  arb #(.SCHEME(1)) u_arb1 (.clk(clk));\n"
        "endmodule\n"
    )
    r2 = analyze_sources({"arb.v": lib, "top.v": top2}, top="top")
    assert sorted(_by_name(r2)) == ["prio_core", "rr_core"]


def test_v24_procedural_if_is_not_treated_as_generate_if():
    # constant procedural `if (0)` inside an always block must NOT blank the
    # statements/instances around it; only generate-scope ifs are evaluated.
    text = (
        "module top(input wire clk, input wire rst_n, output reg q);\n"
        "  reg a, b;\n"
        "  always @(posedge clk or negedge rst_n) begin\n"
        "    if (0) begin\n"
        "      q <= 1'b0;\n"
        "    end else if (1) begin\n"
        "      q <= a;\n"
        "    end else begin\n"
        "      q <= b;\n"
        "    end\n"
        "  end\n"
        "  initial begin\n"
        "    if (0) begin end\n"
        "  end\n"
        "  always_comb begin\n"
        "    case (a)\n"
        "      1'b0: b = 1'b0;\n"
        "      default: b = 1'b1;\n"
        "    endcase\n"
        "  end\n"
        "  mod_x u_x (.clk(clk));\n"
        "endmodule\n"
    )
    r = analyze_sources({"top.v": text}, top="top")
    assert [m["module"] for m in r["missing"]] == ["mod_x"]
    assert r["missing"][0]["sites"] == [
        {"file": "top.v", "line": 21, "parent_module": "top", "instance": "u_x"}
    ]
    assert r["instance_count"] == 1


def test_v24_nested_generate_if_in_true_branch_is_still_evaluated():
    text = (
        "module top #(parameter A = 1, parameter B = 0);\n"
        "  generate\n"
        "    if (A == 1) begin : outer\n"
        "      if (B == 0) begin : inner0\n"
        "        inner_zero u_zero ();\n"
        "      end else begin : inner1\n"
        "        inner_one u_one ();\n"
        "      end\n"
        "    end else begin : outer_else\n"
        "      outer_never u_never ();\n"
        "    end\n"
        "  endgenerate\n"
        "endmodule\n"
    )
    r = analyze_sources({"top.v": text}, top="top")
    assert [m["module"] for m in r["missing"]] == ["inner_zero"]
    assert r["instance_count"] == 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
