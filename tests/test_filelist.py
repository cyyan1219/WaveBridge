"""Unit tests for wavebridge.filelist (stdlib + pytest only).

Run:  python -X utf8 -m pytest tests/test_filelist.py -q
"""
from __future__ import annotations

import inspect
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge.filelist import FilelistResult, is_filelist, parse_filelist  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write(path: Path, text) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return path


def _touch(base: Path, *rels: str) -> list[str]:
    out = []
    for rel in rels:
        p = base / rel
        _write(p, "// stub\n")
        out.append(str(p))
    return out


def _names(res: FilelistResult) -> list[str]:
    return [os.path.basename(p) for p in res.files]


# ---------------------------------------------------------------------------
# Public API / dataclass
# ---------------------------------------------------------------------------


def test_result_dataclass_defaults_are_independent():
    a = FilelistResult()
    b = FilelistResult()
    assert a.path == ""
    assert a.files == [] and a.incdirs == [] and a.defines == []
    assert a.libraries == [] and a.libdirs == []
    assert a.errors == [] and a.warnings == []
    assert a.files_missing == [] and a.list_files == []
    a.files.append("x")
    assert b.files == []
    # keyword construction with all documented fields
    r = FilelistResult(
        path="p",
        files=["f"],
        incdirs=["i"],
        defines=["D"],
        libraries=["l"],
        libdirs=["y"],
        errors=["e"],
        warnings=["w"],
        files_missing=["m"],
        list_files=["lf"],
    )
    assert (r.path, r.files, r.incdirs, r.defines) == ("p", ["f"], ["i"], ["D"])
    assert (r.libraries, r.libdirs, r.errors, r.warnings) == (["l"], ["y"], ["e"], ["w"])
    assert (r.files_missing, r.list_files) == (["m"], ["lf"])


def test_public_signature():
    sig = inspect.signature(parse_filelist)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["path", "project_dir", "env", "max_depth"]
    assert params[2].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[3].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[1].default is None
    assert params[2].default is None
    assert params[3].default == 16
    assert callable(is_filelist)


# ---------------------------------------------------------------------------
# Plain lists: whitespace, comments, quotes, order, dedupe, headers
# ---------------------------------------------------------------------------


def test_plain_list_comments_quotes_order_and_dedupe(tmp_path):
    _touch(
        tmp_path,
        "a.v",
        "b c.v",
        "d e.v",
        "foo#bar.v",
        "inc.vh",
        "defs.svh",
    )
    (tmp_path / "sub").mkdir()
    f = _write(
        tmp_path / "run.f",
        "\n".join(
            [
                "// full-line comment",
                "# hash comment",
                "   # indented hash comment",
                "",
                "   ",
                "a.v",
                '"b c.v"',
                "'d e.v'   // single-quoted path, trailing comment",
                "foo#bar.v   # trailing comment after a path containing '#'",
                "  ./a.v    # duplicate via different spelling",
                "sub/../a.v",
                "inc.vh",
                "defs.svh",
                "a.v // duplicate again",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.path == str(f)
    assert res.files == [
        str(tmp_path / "a.v"),
        str(tmp_path / "b c.v"),
        str(tmp_path / "d e.v"),
        str(tmp_path / "foo#bar.v"),
        str(tmp_path / "inc.vh"),
        str(tmp_path / "defs.svh"),
    ]
    assert res.list_files == [str(f)]
    assert res.errors == []
    assert res.warnings == []
    assert res.files_missing == []
    # every emitted path is absolute and normalised
    assert all(os.path.isabs(p) for p in res.files)


def test_crlf_bom_trailing_whitespace_and_invalid_utf8(tmp_path):
    _touch(tmp_path, "a.v", "b.v", "c.v")
    raw = (
        "\ufeff// 中文注释\r\n"
        "a.v   \r\n"
        "\r\n"
        "b.v\t// tail\r\n"
    ).encode("utf-8") + b"bad_\xff\xfe.v\r\nc.v\r\n"
    f = _write(tmp_path / "crlf.f", raw)
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "a.v"), str(tmp_path / "b.v"), str(tmp_path / "c.v")]
    assert res.errors, "the undecodable/missing entry should be reported"
    assert len(res.files_missing) == 1
    assert "bad_" in res.files_missing[0] and res.files_missing[0].endswith(".v")
    assert "bad_" in res.errors[0]
    assert res.warnings == []


def test_empty_and_comment_only_list(tmp_path):
    f = _write(tmp_path / "empty.f", "")
    res = parse_filelist(str(f), env={})
    assert res.path == str(f)
    assert res.files == [] and res.errors == [] and res.warnings == []
    assert res.list_files == [str(f)]

    f2 = _write(tmp_path / "only_comments.f", "// a\n# b\n   // c\n")
    res2 = parse_filelist(str(f2), env={})
    assert res2.files == [] and res2.errors == [] and res2.warnings == []
    assert res2.list_files == [str(f2)]


def test_headers_are_included_but_plain_f_is_not_recursed(tmp_path):
    _touch(tmp_path, "top.sv", "pkg.sv", "defs.svh", "legacy.vh", "other.f")
    _write(tmp_path / "other.f", "hidden_inner.v\n")
    _touch(tmp_path, "hidden_inner.v")
    f = _write(
        tmp_path / "root.f",
        "top.sv\ndefs.svh\nlegacy.vh\nother.f\npkg.sv\n",
    )
    res = parse_filelist(str(f), env={})
    assert _names(res) == ["top.sv", "defs.svh", "legacy.vh", "other.f", "pkg.sv"]
    # listing a .f without -f/-F is a plain file entry, not a recursive include
    assert res.list_files == [str(f)]
    assert str(tmp_path / "hidden_inner.v") not in res.files
    assert res.errors == []


# ---------------------------------------------------------------------------
# +incdir+ / -I / -I<dir>
# ---------------------------------------------------------------------------


def test_incdirs_multiple_segments_and_I_forms(tmp_path):
    for d in ("inc1", "inc2", "inc3", "inc4", "inc5", "inc6", "inc dir"):
        (tmp_path / d).mkdir()
    f = _write(
        tmp_path / "inc.f",
        "\n".join(
            [
                "+incdir+inc1+inc2",
                "+incdir+inc1+inc3++inc4+",
                "+incdir+",
                "+incdir+missing_inc",
                "-I inc5",
                "-Iinc6",
                '-I "inc dir"',
                "+incdir+inc1",
                "-I inc5",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.incdirs == [
        str(tmp_path / "inc1"),
        str(tmp_path / "inc2"),
        str(tmp_path / "inc3"),
        str(tmp_path / "inc4"),
        str(tmp_path / "missing_inc"),  # recorded as requested, no existence check
        str(tmp_path / "inc5"),
        str(tmp_path / "inc6"),
        str(tmp_path / "inc dir"),
    ]
    assert res.files == []
    assert res.errors == []
    assert res.warnings == []
    assert res.files_missing == []


# ---------------------------------------------------------------------------
# +define+ / -D
# ---------------------------------------------------------------------------


def test_defines_all_forms_quotes_and_dedupe(tmp_path):
    _touch(tmp_path, "top.v")
    f = _write(
        tmp_path / "defs.f",
        "\n".join(
            [
                '+define+SIM+WIDTH=8+TAG="hello world"',
                "+define+EMPTY=+FLAG",
                "+define+SIM",
                "+define+",
                "+define++",
                "-D FOO=1",
                "-DBAR",
                '-DBAZ="a b"',
                '-D STR="x y"',
                '+define+STR2=\\"escaped\\"',
                "+define+SIM+WIDTH=8",
                "-D",
                "-DWIDTH=8",
                "top.v",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.defines == [
        "SIM",
        "WIDTH=8",
        "TAG=hello world",
        "EMPTY=",
        "FLAG",
        "FOO=1",
        "BAR",
        "BAZ=a b",
        "STR=x y",
        "STR2=escaped",
    ]
    assert res.files == [str(tmp_path / "top.v")]
    # the trailing bare -D is an error, but parsing continues
    assert len(res.errors) == 1 and "-D" in res.errors[0] and "缺少参数" in res.errors[0]
    assert res.warnings == []


# ---------------------------------------------------------------------------
# -v libraries / -y libdirs
# ---------------------------------------------------------------------------


def test_libraries_and_libdirs(tmp_path):
    _touch(tmp_path, "lib/cells.v")
    (tmp_path / "libdir").mkdir()
    (tmp_path / "emptydir").mkdir()
    f = _write(
        tmp_path / "libs.f",
        "\n".join(
            [
                "-v lib/cells.v",
                "-v lib/cells.v",
                "-v lib/missing_lib.v",
                "-y libdir",
                "-y missing_dir",
                "-y libdir",
                "-y lib/cells.v",
                '-v "lib/cells.v"',
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.libraries == [str(tmp_path / "lib" / "cells.v")]
    assert res.files == [], "-v libraries are not compile units"
    assert res.files_missing == [str(tmp_path / "lib" / "missing_lib.v")]
    assert len(res.errors) == 1
    assert "missing_lib.v" in res.errors[0]
    assert res.libdirs == [
        str(tmp_path / "libdir"),
        str(tmp_path / "missing_dir"),
        str(tmp_path / "lib" / "cells.v"),
    ]
    warn_text = "\n".join(res.warnings)
    assert "missing_dir" in warn_text
    assert "lib" in warn_text and "cells.v" in warn_text  # -y pointing at a file
    assert len(res.warnings) == 2


# ---------------------------------------------------------------------------
# Nested -f / -F, relative resolution, list_files order
# ---------------------------------------------------------------------------


def test_nested_f_and_F_relative_to_containing_list(tmp_path):
    _touch(tmp_path, "rtl/top.v", "rtl/tail.v")
    _touch(tmp_path, "sub/a_src.v", "sub/a_tail.v")
    _touch(tmp_path, "sub/deeper/c_src.v")
    _touch(tmp_path, "sub dir/b_src.v")

    root = _write(
        tmp_path / "run.f",
        "\n".join(
            [
                "rtl/top.v",
                "-f sub/a.f",
                '-F "sub dir/b.f"',
                "rtl/tail.v",
                "",
            ]
        ),
    )
    a = _write(
        tmp_path / "sub" / "a.f",
        "\n".join(
            [
                "a_src.v",
                "-F deeper/c.f",
                "./a_tail.v",
                "",
            ]
        ),
    )
    c = _write(tmp_path / "sub" / "deeper" / "c.f", "c_src.v\n")
    b = _write(tmp_path / "sub dir" / "b.f", "b_src.v\n")

    res = parse_filelist(str(root), env={})
    assert res.errors == []
    assert res.warnings == []
    assert res.files == [
        str(tmp_path / "rtl" / "top.v"),
        str(tmp_path / "sub" / "a_src.v"),
        str(tmp_path / "sub" / "deeper" / "c_src.v"),
        str(tmp_path / "sub" / "a_tail.v"),
        str(tmp_path / "sub dir" / "b_src.v"),
        str(tmp_path / "rtl" / "tail.v"),
    ]
    assert res.list_files == [str(root), str(a), str(c), str(b)]
    # the decoy at the root directory must NOT be picked up for a_src.v
    assert not (tmp_path / "a_src.v").exists()
    assert res.path == str(root)


def test_attached_f_F_and_other_attached_forms(tmp_path):
    _touch(tmp_path, "top.v", "lib/cells.v")
    _touch(tmp_path, "sub/a_src.v")
    _touch(tmp_path, "sub/b_src.v")
    (tmp_path / "inc1").mkdir()
    (tmp_path / "inc2").mkdir()
    (tmp_path / "libdir").mkdir()
    a = _write(tmp_path / "sub" / "a.f", "a_src.v\n")
    b = _write(tmp_path / "sub" / "b.f", "b_src.v\n")
    f = _write(
        tmp_path / "attached.f",
        "\n".join(
            [
                "top.v",
                "-fsub/a.f",
                "-F=sub/b.f",
                "-Iinc1",
                "-Iinc2",
                "-DWIDTH=16",
                "-DDEBUG",
                "-vlib/cells.v",
                "-ylibdir",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert _names(res) == ["top.v", "a_src.v", "b_src.v"]
    assert res.list_files == [str(f), str(a), str(b)]
    assert res.incdirs == [str(tmp_path / "inc1"), str(tmp_path / "inc2")]
    assert res.defines == ["WIDTH=16", "DEBUG"]
    assert res.libraries == [str(tmp_path / "lib" / "cells.v")]
    assert res.libdirs == [str(tmp_path / "libdir")]
    assert res.errors == [] and res.warnings == []


def test_cycle_is_warning_not_error(tmp_path):
    _touch(tmp_path, "a.v", "b.v")
    a = _write(tmp_path / "a.f", "a.v\n-f b.f\n-f a.f\n")
    b = _write(tmp_path / "b.f", "b.v\n-f a.f\n")
    res = parse_filelist(str(a), env={})
    assert _names(res) == ["a.v", "b.v"]
    assert res.list_files == [str(a), str(b)]
    assert res.errors == []
    assert res.files_missing == []
    assert len(res.warnings) == 2
    assert all("循环" in w and "跳过" in w for w in res.warnings)
    assert any(str(a) in w for w in res.warnings)
    assert any(str(b) in w for w in res.warnings)


def test_diamond_include_visited_once(tmp_path):
    _touch(tmp_path, "r.v", "a.v", "b.v", "common.v")
    root = _write(tmp_path / "root.f", "r.v\n-f a.f\n-f b.f\n")
    a = _write(tmp_path / "a.f", "a.v\n-f common.f\n")
    b = _write(tmp_path / "b.f", "b.v\n-f common.f\n")
    common = _write(tmp_path / "common.f", "common.v\n")
    res = parse_filelist(str(root), env={})
    assert _names(res) == ["r.v", "a.v", "common.v", "b.v"]
    assert res.list_files == [str(root), str(a), str(common), str(b)]
    assert res.errors == []
    assert len(res.warnings) == 1 and "common.f" in res.warnings[0]


# ---------------------------------------------------------------------------
# max_depth
# ---------------------------------------------------------------------------


def test_max_depth(tmp_path):
    _touch(tmp_path, "r.v", "a.v", "b.v", "c.v")
    root = _write(tmp_path / "root.f", "r.v\n-f f1.f\n")
    f1 = _write(tmp_path / "f1.f", "a.v\n-f f2.f\n")
    f2 = _write(tmp_path / "f2.f", "b.v\n-f f3.f\n")
    f3 = _write(tmp_path / "f3.f", "c.v\n")

    full = parse_filelist(str(root), env={})
    assert _names(full) == ["r.v", "a.v", "b.v", "c.v"]
    assert full.errors == []
    assert full.list_files == [str(root), str(f1), str(f2), str(f3)]

    res = parse_filelist(str(root), env={}, max_depth=1)
    assert _names(res) == ["r.v", "a.v"]
    assert res.list_files == [str(root), str(f1)]
    assert len(res.errors) == 1
    assert "max_depth=1" in res.errors[0] and str(f2) in res.errors[0]
    assert res.files_missing == []

    res0 = parse_filelist(str(root), env={}, max_depth=0)
    assert _names(res0) == ["r.v"]
    assert res0.list_files == [str(root)]
    assert len(res0.errors) == 1
    assert "max_depth=0" in res0.errors[0] and str(f1) in res0.errors[0]
    assert res0.files_missing == []


# ---------------------------------------------------------------------------
# Missing entries and bad root
# ---------------------------------------------------------------------------


def test_missing_sources_nested_list_and_directory_entry(tmp_path):
    _touch(tmp_path, "top.v", "after.v")
    (tmp_path / "adir").mkdir()
    f = _write(
        tmp_path / "miss.f",
        "top.v\nmissing.v\nadir\n-f nope.f\n-F also_nope.f\nafter.v\n",
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "top.v"), str(tmp_path / "after.v")]
    assert res.files_missing == [
        str(tmp_path / "missing.v"),
        str(tmp_path / "adir"),
        str(tmp_path / "nope.f"),
        str(tmp_path / "also_nope.f"),
    ]
    assert len(res.errors) == 4
    assert res.list_files == [str(f)], "missing nested lists are not visited"
    assert res.warnings == []
    text = "\n".join(res.errors)
    assert "missing.v" in text and "nope.f" in text and "also_nope.f" in text
    assert res.path == str(f)


def test_missing_root_and_directory_root(tmp_path):
    missing = tmp_path / "ghost.f"
    res = parse_filelist(str(missing), env={})
    assert res.path == str(missing)
    assert len(res.errors) == 1 and "不存在" in res.errors[0] and str(missing) in res.errors[0]
    assert res.files == [] and res.list_files == [] and res.warnings == []

    d = tmp_path / "dir.f"
    d.mkdir()
    res2 = parse_filelist(str(d), env={})
    assert res2.path == str(d)
    assert len(res2.errors) == 1 and "不是文件" in res2.errors[0]
    assert res2.files == [] and res2.list_files == []

    res3 = parse_filelist("", env={})
    assert res3.path == ""
    assert len(res3.errors) == 1 and "为空" in res3.errors[0]
    assert res3.files == [] and res3.list_files == []


# ---------------------------------------------------------------------------
# Globs
# ---------------------------------------------------------------------------


def test_glob_expansion_sorted_and_no_match(tmp_path):
    _touch(tmp_path, "rtl/b.v", "rtl/a.v", "rtl/c.sv", "rtl/z.txt")
    _touch(tmp_path, "globs/sub/only_dir.v")
    (tmp_path / "empty_dir").mkdir()
    f = _write(
        tmp_path / "glob.f",
        "\n".join(
            [
                "rtl/*.v",
                "rtl/*.sv",
                "rtl/?.v",
                "rtl/[ab].v",
                "empty_dir/*.v",
                "globs/*",
                "rtl/*.svh",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [
        str(tmp_path / "rtl" / "a.v"),
        str(tmp_path / "rtl" / "b.v"),
        str(tmp_path / "rtl" / "c.sv"),
    ]
    assert res.files_missing == [
        str(tmp_path / "empty_dir" / "*.v"),
        str(tmp_path / "globs" / "*"),
        str(tmp_path / "rtl" / "*.svh"),
    ]
    assert len(res.errors) == 3
    assert all("通配符" in e for e in res.errors)
    assert res.warnings == []


def test_glob_relative_to_nested_list_dir_and_quoted_glob(tmp_path):
    _touch(tmp_path, "sub/b.v", "sub/a.v")
    _touch(tmp_path, "space dir/y.v", "space dir/x.v")
    _touch(tmp_path, "sub/decoy_not_matched.sv")
    n1 = _write(tmp_path / "sub" / "g1.f", "*.v\n")
    n2 = _write(tmp_path / "space dir" / "g2.f", '"*.v"\n')
    root = _write(tmp_path / "root.f", "-f sub/g1.f\n-f \"space dir/g2.f\"\n")
    res = parse_filelist(str(root), env={})
    assert res.files == [
        str(tmp_path / "sub" / "a.v"),
        str(tmp_path / "sub" / "b.v"),
        str(tmp_path / "space dir" / "x.v"),
        str(tmp_path / "space dir" / "y.v"),
    ]
    assert res.list_files == [str(root), str(n1), str(n2)]
    assert res.errors == [] and res.warnings == []


def test_double_star_glob_is_recursive(tmp_path):
    _touch(tmp_path, "src/top.v", "src/sub/a.v", "src/sub/deep/b.v")
    f = _write(tmp_path / "g.f", "src/**/*.v\n")
    res = parse_filelist(str(f), env={})
    assert res.files == [
        str(tmp_path / "src" / "sub" / "a.v"),
        str(tmp_path / "src" / "sub" / "deep" / "b.v"),
        str(tmp_path / "src" / "top.v"),
    ]
    assert res.errors == [] and res.files_missing == []


def test_quoted_plus_hash_and_urls_are_not_split_or_truncated(tmp_path):
    _touch(tmp_path, "a+b.v")
    (tmp_path / "inc+dir").mkdir()
    f = _write(
        tmp_path / "q.f",
        "\n".join(
            [
                '"a+b.v"',
                '+incdir+"inc+dir"',
                '+define+EXPR="a+b"',
                '-DEXPR2="c+d"',
                '+define+URL="http://example/x?y=1#z"',
                '+define+HASH="x#y"',
                "+define+MASK=8'hFF",
                "+define+WIDE='h1_0000",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "a+b.v")]
    assert res.incdirs == [str(tmp_path / "inc+dir")]
    assert res.defines == [
        "EXPR=a+b",
        "EXPR2=c+d",
        "URL=http://example/x?y=1#z",
        "HASH=x#y",
        "MASK=8'hFF",
        "WIDE='h1_0000",
    ]
    assert res.errors == [] and res.warnings == []


# ---------------------------------------------------------------------------
# Environment variables and ~
# ---------------------------------------------------------------------------


def test_env_vars_all_syntaxes_and_unknown_stay_literal(tmp_path):
    home = tmp_path / "home"
    src = tmp_path / "src"
    (home / "inc").mkdir(parents=True)
    (tmp_path / "x1").mkdir()
    (tmp_path / "x2").mkdir()
    _touch(home, "home_src.v")
    _touch(src, "top.v", "sub1.v", "sub2.v", "win.v", "a b.v")
    env = {
        "SRC": str(src),
        "INC": str(home / "inc"),
        "W": "8",
        "HOME": str(home),
        "BUNDLE": str(tmp_path / "x1") + "+" + str(tmp_path / "x2"),
    }
    f = _write(
        tmp_path / "env.f",
        "\n".join(
            [
                "$SRC/top.v",
                "${SRC}/sub1.v",
                "$(SRC)/sub2.v",
                "%SRC%/win.v",
                '"$SRC/a b.v"',
                "~/home_src.v",
                "+incdir+$INC+~/inc",
                "+incdir+$BUNDLE",
                "-I$INC",
                "+define+WIDTH=$W",
                "-DVAL=${W}",
                "-DUNK=$NOPE",
                "+define+U2=${NOPE2}",
                "+define+U3=%NOPE3%",
                "+define+U4=$(NOPE4)",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env=env)
    assert res.files == [
        str(src / "top.v"),
        str(src / "sub1.v"),
        str(src / "sub2.v"),
        str(src / "win.v"),
        str(src / "a b.v"),
        str(home / "home_src.v"),
    ]
    # $BUNDLE expands inside +incdir+ before the '+' split (shell-like), so
    # its value yields two separate incdirs; duplicates are dropped.
    assert res.incdirs == [str(home / "inc"), str(tmp_path / "x1"), str(tmp_path / "x2")]
    assert res.defines == [
        "WIDTH=8",
        "VAL=8",
        "UNK=$NOPE",
        "U2=${NOPE2}",
        "U3=%NOPE3%",
        "U4=$(NOPE4)",
    ]
    assert res.errors == []
    warn_text = "\n".join(res.warnings)
    for name in ("NOPE", "NOPE2", "NOPE3", "NOPE4"):
        assert name in warn_text
    assert len(res.warnings) == 4
    # literal unknown-variable text is preserved verbatim in the define values
    assert "UNK=$NOPE" in res.defines


def test_env_not_merged_with_os_environ_and_plus_in_env_splits_incdirs(tmp_path):
    for d in ("x", "y", "z"):
        (tmp_path / d).mkdir()
    f = _write(
        tmp_path / "e.f",
        "+incdir+$MULTI\n+define+$DEFS\n+define+PAIR=$DEFS\n$SRC_DIR/a.v\n",
    )
    env = {
        "MULTI": "x+y",
        "DEFS": "A=1+B=2",
        "SRC_DIR": str(tmp_path / "src"),
    }
    _touch(tmp_path, "src/a.v")
    res = parse_filelist(str(f), env=env)
    assert res.incdirs == [str(tmp_path / "x"), str(tmp_path / "y")]
    assert res.defines == ["A=1", "B=2", "PAIR=A=1"]
    assert res.files == [str(tmp_path / "src" / "a.v")]
    assert res.errors == [] and res.warnings == []

    # With an explicit env, variables that exist only in os.environ are unknown.
    os.environ["WAVEBRIDGE_TEST_ONLY_VAR"] = "should_not_be_used"
    try:
        f2 = _write(tmp_path / "e2.f", "+define+X=$WAVEBRIDGE_TEST_ONLY_VAR\n")
        res2 = parse_filelist(str(f2), env={})
        assert res2.defines == ["X=$WAVEBRIDGE_TEST_ONLY_VAR"]
        assert any("WAVEBRIDGE_TEST_ONLY_VAR" in w for w in res2.warnings)
    finally:
        os.environ.pop("WAVEBRIDGE_TEST_ONLY_VAR", None)


def test_default_env_is_os_environ(tmp_path, monkeypatch):
    _touch(tmp_path, "top.v")
    monkeypatch.setenv("WAVEBRIDGE_FL_ENV", str(tmp_path))
    f = _write(tmp_path / "e.f", "$WAVEBRIDGE_FL_ENV/top.v\n")
    res = parse_filelist(str(f))
    assert res.files == [str(tmp_path / "top.v")]
    assert res.errors == [] and res.warnings == []


# ---------------------------------------------------------------------------
# Ignored flags
# ---------------------------------------------------------------------------

IGNORED_FLAG_LINES = [
    "-timescale 1ns/1ps",
    "-s tb",
    "-top tb_top",
    "-o out/sim.out",
    "-l sim.log",
    "-L lib_dir_that_does_not_exist",
    "-M dep.d",
    "-Mdir depdir",
    "-work work",
    "-libmap libmap.cfg",
    "-sv",
    "-sverilog",
    "-g2012",
    "-g2005",
    "-g2001",
    "-g1995",
    "-Wall",
    "-Wno-TIMESCALEMOD",
    "-suppress 2181",
    "-error 100",
    "-nowarn 1234",
    "-incdir inc_ignored",
    "-define IGN=1",
    "-assert",
    "-fatal",
    "-notice",
    "-debug",
    "-O2",
    "-O3",
    "-CFLAGS -I/tmp/whatever",
    "-LDFLAGS -lm",
    "-P foo.tab",
]


def test_ignored_flags_warn_and_do_not_swallow_sources(tmp_path):
    _touch(tmp_path, "top.v")
    f = _write(tmp_path / "ignored.f", "\n".join(IGNORED_FLAG_LINES + ["top.v", ""]))
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "top.v")]
    assert res.errors == []
    assert res.files_missing == []
    assert res.incdirs == [] and res.defines == []
    assert res.libraries == [] and res.libdirs == []
    # one warning per ignored flag line, naming the flag
    assert len(res.warnings) == len(IGNORED_FLAG_LINES)
    for line in IGNORED_FLAG_LINES:
        flag = line.split()[0]
        assert any(flag in w for w in res.warnings), flag


def test_ignored_flag_equals_forms(tmp_path):
    _touch(tmp_path, "top.v")
    f = _write(
        tmp_path / "eq.f",
        "\n".join(
            [
                "-timescale=1ns/1ps",
                "-Mdir=obj_dir",
                "-error=100",
                "-suppress=1234",
                "-nowarn=5678",
                "-o=out",
                "-work=work",
                "-CFLAGS=-DEXTRA",
                "top.v",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "top.v")]
    assert res.errors == [] and res.files_missing == []
    assert len(res.warnings) == 8


def test_unknown_flags_warn_without_swallowing_next_token(tmp_path):
    _touch(tmp_path, "top.v", "after.v")
    f = _write(
        tmp_path / "unknown.f",
        "\n".join(
            [
                "-unknown_flag",
                "top.v",
                "-another_unknown value_missing",
                "+libext+.v+.sv",
                "+notanoption",
                "+incdir+inc_ok",
                "after.v",
                "",
            ]
        ),
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "top.v"), str(tmp_path / "after.v")]
    # the token following an *unknown* flag is handled normally -> missing source
    assert res.files_missing == [str(tmp_path / "value_missing")]
    assert len(res.errors) == 1 and "value_missing" in res.errors[0]
    assert res.incdirs == [str(tmp_path / "inc_ok")]
    assert len(res.warnings) == 4
    warn_text = "\n".join(res.warnings)
    for flag in ("-unknown_flag", "-another_unknown", "+libext+.v+.sv", "+notanoption"):
        assert flag in warn_text


# ---------------------------------------------------------------------------
# Malformed input never raises
# ---------------------------------------------------------------------------


def test_malformed_input_never_raises(tmp_path):
    _touch(tmp_path, "ok.v")
    f = _write(
        tmp_path / "bad.f",
        'ok.v\n"unterminated path.v\n-f\n-F\n-I\n-D\n-v\n-y\n',
    )
    res = parse_filelist(str(f), env={})
    assert res.files == [str(tmp_path / "ok.v")]
    assert any("unterminated path.v" in m for m in res.files_missing)
    assert any("引号未闭合" in w for w in res.warnings)
    missing_arg = [e for e in res.errors if "缺少参数" in e]
    assert len(missing_arg) == 5  # -f, -F, -I, -D, -v
    assert any("-y" in w and "缺少参数" in w for w in res.warnings)
    assert res.list_files == [str(f)]


def test_unreadable_root_is_reported_not_raised(tmp_path, monkeypatch):
    f = _write(tmp_path / "locked.f", "a.v\n")

    def _boom(*_a, **_k):
        raise PermissionError("denied for test")

    # patch builtins.open only for the filelist's read path
    import builtins

    real_open = builtins.open

    def fake_open(file, *args, **kwargs):
        if os.path.abspath(str(file)) == str(f):
            raise PermissionError("denied for test")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    res = parse_filelist(str(f), env={})
    assert res.path == str(f)
    assert res.list_files == [str(f)]
    assert len(res.errors) == 1 and "无法读取" in res.errors[0]
    assert res.files == []


# ---------------------------------------------------------------------------
# is_filelist
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("a.f", True),
        ("A.F", True),
        ("x.fl", True),
        ("x.FL", True),
        ("x.f_list", True),
        ("x.F_LIST", True),
        ("x.files", True),
        ("x.Files", True),
        ("x.v", False),
        ("x.sv", False),
        ("x.f.bak", False),
        ("f", False),
        ("x.f_list.txt", False),
    ],
)
def test_is_filelist_suffix_rules(tmp_path, name, expected):
    p = _write(tmp_path / name, "")
    assert is_filelist(str(p)) is expected
    assert is_filelist(p) is expected  # os.PathLike accepted


def test_is_filelist_requires_existing_regular_file(tmp_path):
    assert is_filelist(str(tmp_path / "ghost.f")) is False
    d = tmp_path / "dir.f"
    d.mkdir()
    assert is_filelist(str(d)) is False
    real = _write(tmp_path / "real.f", "")
    assert is_filelist(str(real)) is True
    assert is_filelist("") is False
    assert is_filelist(None) is False  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# project_dir / root path resolution
# ---------------------------------------------------------------------------


def test_relative_root_uses_project_dir_but_sources_use_list_dir(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    lists = proj / "lists"
    _touch(lists, "src/a.v")
    _touch(proj, "src/wrong.v")  # decoy: must NOT be used
    root = _write(lists / "root.f", "src/a.v\n")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    res = parse_filelist("lists/root.f", project_dir=str(proj), env={})
    assert res.path == str(root)
    assert res.files == [str(lists / "src" / "a.v")]
    assert res.errors == []

    # Path objects are accepted for project_dir too
    res2 = parse_filelist("lists/root.f", project_dir=proj, env={})
    assert res2.path == str(root)
    assert res2.files == res.files

    # with project_dir omitted, the relative root resolves against cwd
    monkeypatch.chdir(proj)
    res3 = parse_filelist("lists/root.f", env={})
    assert res3.path == str(root)
    assert res3.files == res.files

    # an absolute root ignores project_dir
    res4 = parse_filelist(str(root), project_dir=str(elsewhere), env={})
    assert res4.path == str(root)
    assert res4.files == res.files


def test_sibling_files_in_same_dir_and_missing_with_project_dir(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    _touch(proj, "top.v")
    (proj / "empty").mkdir()
    monkeypatch.chdir(tmp_path)
    res = parse_filelist("project.f", project_dir=str(proj), env={})
    assert res.path == str(proj / "project.f")
    assert len(res.errors) == 1 and "不存在" in res.errors[0]
    assert res.files == [] and res.list_files == []
