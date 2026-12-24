"""Unit tests for the WaveBridge waveform conversion engine (waveconv).

Run:  python -X utf8 -m pytest tests/test_waveconv.py -q
(from the repo root, with ``PYTHONPATH=src`` or without -- the file inserts
``src`` on sys.path itself).

No real FSDB / FST / GHW converter is required: tiny fake converter ``.cmd``
wrappers (driving a Python script) are generated in a temp directory and
selected through the ``WAVEBRIDGE_<TOOL>`` environment overrides.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import waveconv  # noqa: E402

TOOLS = ("fsdb2vcd", "vcd2fsdb", "fst2vcd", "vcd2fst", "ghw2vcd")

VCD_TEXT = (
    "$date\n"
    "    today\n"
    "$end\n"
    "$version\n"
    "    fake testbench\n"
    "$end\n"
    "$timescale 1ns $end\n"
    "$scope module tb $end\n"
    "$var wire 1 ! clk $end\n"
    "$upscope $end\n"
    "$enddefinitions $end\n"
    "#0\n"
    "$dumpvars\n"
    "0!\n"
    "$end\n"
    "#10\n"
    "1!\n"
    "#20\n"
    "0!\n"
)

# Leading bytes recognised as FST by wavebridge.adapters.detect_wave_format.
FST_PREFIX = b"\x00" * 7 + b"\x01I"

# ---------------------------------------------------------------------------
# Fake converter tool (one Python script, one .cmd wrapper per tool)
# ---------------------------------------------------------------------------

FAKE_TOOL_PY = r'''
import json
import os
import sys
import time

label = sys.argv[1] if len(sys.argv) > 1 else "fake"
args = sys.argv[2:]
tool = label[:-5] if label.endswith("_long") else label

log_path = os.environ.get("FAKE_LOG")
if log_path:
    try:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"tool": tool, "label": label, "argv": args}) + "\n")
    except OSError:
        pass


def flag(name):
    return os.environ.get(name, "") in ("1", "true", "yes", "on")


if args and args[0] in ("-V", "--version", "-v"):
    if label.endswith("_long"):
        print(label + " fake " + "x" * 200)
    else:
        print(label + " fake 1.0.0")
    sys.exit(0)

fail_tools = set(t for t in os.environ.get("FAKE_FAIL_TOOLS", "").split(",") if t)
partial = flag("FAKE_PARTIAL")


def parse_args(argv):
    if "-o" in argv:
        i = argv.index("-o")
        dst = argv[i + 1] if i + 1 < len(argv) else None
        rest = argv[:i] + argv[i + 2:]
        src = rest[0] if rest else None
        has_o = True
    else:
        has_o = False
        if len(argv) >= 2:
            src, dst = argv[0], argv[1]
        elif len(argv) == 1:
            src, dst = argv[0], None
        else:
            src, dst = None, None
    return src, dst, has_o


def write_partial(dst):
    if partial and dst:
        try:
            with open(dst, "wb") as fh:
                fh.write(b"PARTIAL-GARBAGE")
        except OSError:
            pass


src, dst, has_o = parse_args(args)

if tool in fail_tools:
    if flag("FAKE_LONG_STDERR"):
        sys.stderr.write("E" * 6000 + "\n")
    else:
        sys.stderr.write("fake " + tool + ": forced failure\n")
    sys.stderr.flush()
    write_partial(dst)
    sys.exit(3)

if flag("FAKE_REQUIRE_O") and not has_o:
    sys.stderr.write("fake " + tool + ": -o is required\n")
    sys.stderr.flush()
    write_partial(dst)
    sys.exit(4)

if flag("FAKE_REJECT_O") and has_o:
    sys.stderr.write("fake " + tool + ": -o is not supported\n")
    sys.stderr.flush()
    write_partial(dst)
    sys.exit(5)

sleep_s = os.environ.get("FAKE_SLEEP", "")
if sleep_s:
    time.sleep(float(sleep_s))

if flag("FAKE_NO_OUTPUT"):
    sys.exit(0)

if flag("FAKE_IGNORE_O") and has_o:
    dst = None

if not src:
    sys.stderr.write("fake " + tool + ": no source argument\n")
    sys.exit(6)
try:
    with open(src, "rb") as fh:
        data = fh.read()
except OSError as exc:
    sys.stderr.write("fake " + tool + ": cannot read source: " + str(exc) + "\n")
    sys.exit(6)

FST_PREFIX = b"\x00" * 7 + b"\x01I"
FST_MARK = b"FSTFAKE\n"


def strip_prefix(blob):
    if blob.startswith(FST_PREFIX + FST_MARK):
        return blob[len(FST_PREFIX) + len(FST_MARK):]
    if blob.startswith(FST_PREFIX):
        return blob[len(FST_PREFIX):]
    for prefix in (b"FSDBFAKE\n", b"GHWFAKE\n"):
        if blob.startswith(prefix):
            return blob[len(prefix):]
    return blob


if flag("FAKE_COPY_ONLY"):
    out = data
elif tool in ("fsdb2vcd", "fst2vcd", "ghw2vcd"):
    out = strip_prefix(data)
elif tool == "vcd2fsdb":
    out = b"FSDBFAKE\n" + data
elif tool == "vcd2fst":
    out = FST_PREFIX + FST_MARK + data
else:
    out = data

if dst is None:
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
else:
    with open(dst, "wb") as fh:
        fh.write(out)
    print("fake " + tool + ": converted " + src + " -> " + dst)
    marker = os.environ.get("WB_TEST_PARENT_ENV")
    if marker:
        print("parent-env=" + marker)
'''


def _write_wrapper(directory: Path, filename: str, label: str, tool_py: Path) -> Path:
    """Write a ``.cmd`` wrapper that runs fake_tool.py with a fixed tool label."""
    py = str(Path(sys.executable).resolve())
    path = directory / (filename + ".cmd")
    text = (
        "@echo off\r\n"
        f'"{py}" "{tool_py}" {label} %*\r\n'
        "@exit /b %ERRORLEVEL%\r\n"
    )
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def fake_bin(tmp_path_factory):
    """Module-scoped fake converter binaries (labels + PATH-layout copies)."""
    root = tmp_path_factory.mktemp("waveconv_fakebin")
    bin_dir = root / "fake tools"  # space in the path exercises quoting
    bin_dir.mkdir()
    tool_py = bin_dir / "fake_tool.py"
    tool_py.write_text(FAKE_TOOL_PY, encoding="utf-8")

    wrappers = {}
    for name in TOOLS:
        wrappers[name] = _write_wrapper(bin_dir, "fake_" + name, name, tool_py)
    wrappers["fsdb2vcd_long"] = _write_wrapper(
        bin_dir, "fake_fsdb2vcd_long", "fsdb2vcd_long", tool_py
    )

    # Plain "<tool>.cmd" names so a PATH lookup (shutil.which) can find them.
    pathbin = root / "pathbin"
    pathbin.mkdir()
    for name in TOOLS:
        shutil.copyfile(wrappers[name], pathbin / (name + ".cmd"))

    empty = root / "empty-path"
    empty.mkdir()
    return {
        "root": root,
        "bin": bin_dir,
        "wrappers": wrappers,
        "pathbin": pathbin,
        "empty": empty,
    }


@pytest.fixture
def make_env(fake_bin):
    """Build a probe/child env: isolated PATH + per-tool overrides + extras."""

    def build(tools=None, **extra):
        names = TOOLS if tools is None else tuple(tools)
        env = {"PATH": str(fake_bin["empty"])}
        for name in names:
            env[waveconv.ENV_VARS[name]] = str(fake_bin["wrappers"][name])
        for key, value in extra.items():
            env[key] = str(value)
        return env

    return build


# Capture the original common-dir search before the autouse isolation fixture.
_ORIG_COMMON_DIRS = waveconv._common_dirs


@pytest.fixture(autouse=True)
def _isolate_system_discovery(monkeypatch):
    """Never touch real Verdi / GTKWave installs from these tests."""
    monkeypatch.setattr(waveconv, "_common_dirs", lambda tool, env=None: [])
    monkeypatch.setattr(waveconv, "_bundled_dirs", lambda env=None: [])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REQUIRED_KEYS = {
    "ok",
    "src",
    "dst",
    "src_format",
    "dst_format",
    "bytes",
    "elapsed_s",
    "engine",
    "steps",
    "error",
    "error_code",
    "messages",
    "warnings",
}


def _check(res) -> None:
    """Every convert() result must be a complete, JSON-serialisable dict."""
    assert isinstance(res, dict)
    assert REQUIRED_KEYS <= set(res), sorted(REQUIRED_KEYS - set(res))
    assert isinstance(res["ok"], bool)
    assert isinstance(res["elapsed_s"], float)
    assert isinstance(res["engine"], list)
    assert isinstance(res["steps"], list)
    assert isinstance(res["messages"], list)
    assert isinstance(res["warnings"], list)
    if res["ok"]:
        assert res["error"] is None and res["error_code"] is None
    else:
        assert res["error"] and res["error_code"]
    json.dumps(res)  # result is returned by the web API, so keep it JSON-safe


def _vcd_bytes() -> bytes:
    return VCD_TEXT.encode("utf-8")


def _fsdb_bytes() -> bytes:
    return b"FSDBFAKE\n" + _vcd_bytes()


def _fst_bytes() -> bytes:
    return FST_PREFIX + b"FSTFAKE\n" + _vcd_bytes()


def _ghw_bytes() -> bytes:
    return b"GHWFAKE\n" + _vcd_bytes()


def _vcd_src(tmp_path: Path, name: str = "wave.vcd") -> Path:
    path = tmp_path / name
    # write_bytes keeps LF line endings on Windows (write_text would turn them
    # into CRLF and break the exact byte comparisons below).
    path.write_bytes(_vcd_bytes())
    return path


def _fsdb_src(tmp_path: Path, name: str = "wave.fsdb") -> Path:
    path = tmp_path / name
    path.write_bytes(_fsdb_bytes())
    return path


def _fst_src(tmp_path: Path, name: str = "wave.fst") -> Path:
    path = tmp_path / name
    path.write_bytes(_fst_bytes())
    return path


def _ghw_src(tmp_path: Path, name: str = "wave.ghw") -> Path:
    path = tmp_path / name
    path.write_bytes(_ghw_bytes())
    return path


def _read_calls(log_path) -> list:
    """Fake-tool invocations from the log, minus version probes."""
    path = Path(log_path)
    if not path.exists():
        return []
    calls = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if item.get("argv") and item["argv"][0] in ("-V", "--version", "-v"):
            continue
        calls.append(item)
    return calls


def _env_log(make_env, tmp_path: Path, *args, **kwargs):
    log = tmp_path / "calls.jsonl"
    env = make_env(*args, **kwargs, FAKE_LOG=str(log))
    return env, log


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


# ===========================================================================
# detect_format
# ===========================================================================


@pytest.mark.parametrize(
    "name,expected",
    [
        ("run.vcd", "vcd"),
        ("run.fsdb", "fsdb"),
        ("run.fst", "fst"),
        ("run.ghw", "ghw"),
        ("RUN.VCD", "vcd"),
        ("run.FsDb", "fsdb"),
    ],
)
def test_detect_format_extension_first(tmp_path, name, expected):
    path = tmp_path / name
    path.write_bytes(b"not necessarily valid content")
    assert waveconv.detect_format(str(path)) == expected
    assert waveconv.detect_format(path) == expected  # pathlib.Path accepted


def test_detect_format_missing_file_uses_known_extension_only(tmp_path):
    assert waveconv.detect_format(str(tmp_path / "ghost.vcd")) == "vcd"
    assert waveconv.detect_format(str(tmp_path / "ghost.fsdb")) == "fsdb"
    assert waveconv.detect_format(str(tmp_path / "ghost.bin")) is None


def test_detect_format_sniffs_unknown_extensions(tmp_path):
    vcd = tmp_path / "capture.txt"
    vcd.write_bytes(_vcd_bytes())
    assert waveconv.detect_format(str(vcd)) == "vcd"

    fst = tmp_path / "blob.bin"
    fst.write_bytes(_fst_bytes())
    assert waveconv.detect_format(str(fst)) == "fst"

    ghw = tmp_path / "blob.dat"
    ghw.write_bytes(_ghw_bytes())
    assert waveconv.detect_format(str(ghw)) == "ghw"

    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"definitely not a waveform")
    assert waveconv.detect_format(str(junk)) is None

    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    assert waveconv.detect_format(str(empty)) is None

    # FSDB has no stable public magic: an opaque FSDB under .txt is unknown.
    opaque = tmp_path / "opaque.txt"
    opaque.write_bytes(_fsdb_bytes())
    assert waveconv.detect_format(str(opaque)) is None


def test_detect_format_extension_wins_over_content(tmp_path):
    # Extension first: a VCD-named file containing FST magic is reported "vcd".
    mislabeled = tmp_path / "mislabeled.vcd"
    mislabeled.write_bytes(_fst_bytes())
    assert waveconv.detect_format(str(mislabeled)) == "vcd"

    txt = tmp_path / "actually_fst.txt"
    txt.write_bytes(_fst_bytes())
    assert waveconv.detect_format(str(txt)) == "fst"


# ===========================================================================
# probe_engines
# ===========================================================================


def test_probe_all_tools_from_env_overrides(make_env, fake_bin):
    probe = waveconv.probe_engines(make_env())
    assert set(probe) == {"verdi_home", "tools", "can", "notes"}
    assert probe["verdi_home"] is None
    assert probe["notes"] == []
    assert set(probe["tools"]) == set(TOOLS)
    for name in TOOLS:
        tool = probe["tools"][name]
        assert set(tool) == {"name", "path", "available", "source", "version"}
        assert tool["name"] == name
        assert tool["available"] is True
        assert tool["source"] == "env"
        assert _norm(tool["path"]) == _norm(fake_bin["wrappers"][name])
        assert tool["version"] == name + " fake 1.0.0"
    assert probe["can"] == {
        "fsdb_to_vcd": True,
        "vcd_to_fsdb": True,
        "vcd_to_fst": True,
        "fst_to_vcd": True,
        "fsdb_to_fst": True,
        "vcd_to_ghw": False,  # no GHW writer exists
        "ghw_to_vcd": True,
    }
    json.dumps(probe)


def test_probe_all_tools_from_path(fake_bin):
    env = {"PATH": str(fake_bin["pathbin"]), "PATHEXT": ".CMD;.EXE;.BAT"}
    probe = waveconv.probe_engines(env)
    for name in TOOLS:
        tool = probe["tools"][name]
        assert tool["available"] is True, name
        assert tool["source"] == "path", name
        assert Path(tool["path"]).name.lower() == name + ".cmd"
        assert tool["version"] == name + " fake 1.0.0"
    assert probe["can"]["fsdb_to_fst"] is True
    assert probe["notes"] == []


def test_probe_verdi_home_discovery(fake_bin, tmp_path):
    home = tmp_path / "Verdi_2023.03"
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("fsdb2vcd", "vcd2fsdb"):
        shutil.copyfile(fake_bin["pathbin"] / (name + ".cmd"), bin_dir / (name + ".cmd"))

    probe = waveconv.probe_engines(
        {"PATH": str(fake_bin["empty"]), "WAVEBRIDGE_VERDI_HOME": str(home)}
    )
    assert _norm(probe["verdi_home"]) == _norm(home)
    for name in ("fsdb2vcd", "vcd2fsdb"):
        tool = probe["tools"][name]
        assert tool["available"] is True
        assert tool["source"] == "verdi"
        assert _norm(tool["path"]) == _norm(bin_dir / (name + ".cmd"))
        assert tool["version"] == name + " fake 1.0.0"
    assert probe["can"]["fsdb_to_vcd"] is True
    assert probe["can"]["vcd_to_fsdb"] is True
    assert probe["can"]["fsdb_to_fst"] is False  # vcd2fst missing
    assert probe["can"]["fst_to_vcd"] is False
    assert any("GTKWave" in note for note in probe["notes"])
    assert not any("FSDB 转换需要" in note for note in probe["notes"])


def test_probe_verdi_home_precedence_and_bad_home_notes(fake_bin, tmp_path):
    good = tmp_path / "real-verdi"
    (good / "bin").mkdir(parents=True)
    shutil.copyfile(fake_bin["pathbin"] / "fsdb2vcd.cmd", good / "bin" / "fsdb2vcd.cmd")
    bad = tmp_path / "missing-verdi"

    env = {
        "PATH": str(fake_bin["empty"]),
        "WAVEBRIDGE_VERDI_HOME": str(bad),
        "VERDI_HOME": str(good),
        "NOVAS_HOME": str(tmp_path / "also-missing"),
    }
    probe = waveconv.probe_engines(env)
    assert _norm(probe["verdi_home"]) == _norm(good)
    tool = probe["tools"]["fsdb2vcd"]
    assert tool["available"] is True and tool["source"] == "verdi"
    assert any("WAVEBRIDGE_VERDI_HOME" in n and "不存在" in n for n in probe["notes"])
    assert any("NOVAS_HOME" in n and "不存在" in n for n in probe["notes"])

    # NOVAS_HOME alone is also honoured.
    probe2 = waveconv.probe_engines({"PATH": str(fake_bin["empty"]), "NOVAS_HOME": str(good)})
    assert _norm(probe2["verdi_home"]) == _norm(good)
    assert probe2["tools"]["fsdb2vcd"]["source"] == "verdi"
    assert probe2["tools"]["fsdb2vcd"]["available"] is True


def test_probe_missing_tools_reports_actionable_notes(make_env):
    probe = waveconv.probe_engines(make_env(tools=()))
    assert probe["verdi_home"] is None
    for name in TOOLS:
        assert probe["tools"][name] == {
            "name": name,
            "path": None,
            "available": False,
            "source": "none",
            "version": None,
        }
    assert not any(probe["can"].values())

    fsdb_notes = [n for n in probe["notes"] if "fsdb2vcd / vcd2fsdb" in n]
    assert len(fsdb_notes) == 1
    assert "未检测到" in fsdb_notes[0] and "VERDI_HOME" in fsdb_notes[0]
    assert "WAVEBRIDGE_FSDB2VCD" in fsdb_notes[0]
    assert "WAVEBRIDGE_VCD2FSDB" in fsdb_notes[0]

    gtk_notes = [n for n in probe["notes"] if "fst2vcd / vcd2fst / ghw2vcd" in n]
    assert len(gtk_notes) == 1
    assert "GTKWave" in gtk_notes[0]
    assert "WAVEBRIDGE_FST2VCD" in gtk_notes[0]
    assert "WAVEBRIDGE_VCD2FST" in gtk_notes[0]
    assert "WAVEBRIDGE_GHW2VCD" in gtk_notes[0]


def test_probe_partial_tools_can_flags_and_notes(make_env):
    probe = waveconv.probe_engines(make_env(tools=("vcd2fsdb", "fst2vcd", "ghw2vcd")))
    assert probe["can"] == {
        "fsdb_to_vcd": False,
        "vcd_to_fsdb": True,
        "vcd_to_fst": False,
        "fst_to_vcd": True,
        "fsdb_to_fst": False,
        "vcd_to_ghw": False,
        "ghw_to_vcd": True,
    }
    assert any(
        "未检测到 fsdb2vcd" in n and "WAVEBRIDGE_FSDB2VCD" in n for n in probe["notes"]
    )
    assert any(
        "vcd2fst" in n and "GTKWave" in n and "WAVEBRIDGE_VCD2FST" in n
        for n in probe["notes"]
    )
    # only vcd2fst is missing from the GTKWave trio -> no "all three missing" note
    assert not any("fst2vcd / vcd2fst" in n for n in probe["notes"])


def test_probe_env_replaces_os_environ(make_env, fake_bin, monkeypatch):
    monkeypatch.setenv("WAVEBRIDGE_VCD2FSDB", str(fake_bin["wrappers"]["vcd2fsdb"]))
    monkeypatch.setenv("PATH", str(fake_bin["pathbin"]))
    probe = waveconv.probe_engines({"PATH": str(fake_bin["empty"])})
    assert probe["tools"]["vcd2fsdb"]["available"] is False
    assert probe["tools"]["vcd2fsdb"]["source"] == "none"


def test_probe_invalid_override_warns_and_falls_back_to_path(fake_bin, tmp_path):
    missing = tmp_path / "no-such-tool.cmd"
    env = {"PATH": str(fake_bin["pathbin"]), "WAVEBRIDGE_VCD2FSDB": str(missing)}
    probe = waveconv.probe_engines(env)
    tool = probe["tools"]["vcd2fsdb"]
    assert tool["available"] is True and tool["source"] == "path"
    assert _norm(tool["path"]) == _norm(fake_bin["pathbin"] / "vcd2fsdb.cmd")
    assert any(
        "WAVEBRIDGE_VCD2FSDB" in n and "不存在" in n for n in probe["notes"]
    )


def test_probe_common_and_bundled_dir_sources(fake_bin, tmp_path, monkeypatch):
    common = tmp_path / "Synopsys" / "Verdi_2023.03" / "bin"
    common.mkdir(parents=True)
    shutil.copyfile(fake_bin["pathbin"] / "fsdb2vcd.cmd", common / "fsdb2vcd.cmd")
    monkeypatch.setattr(
        waveconv,
        "_common_dirs",
        lambda tool, env=None: [str(common)] if tool == "fsdb2vcd" else [],
    )
    probe = waveconv.probe_engines({"PATH": str(fake_bin["empty"])})
    tool = probe["tools"]["fsdb2vcd"]
    assert tool["available"] is True and tool["source"] == "verdi"
    assert _norm(tool["path"]) == _norm(common / "fsdb2vcd.cmd")

    bundled = tmp_path / "bundle" / "tools" / "gtkwave" / "bin"
    bundled.mkdir(parents=True)
    shutil.copyfile(fake_bin["pathbin"] / "fst2vcd.cmd", bundled / "fst2vcd.cmd")
    monkeypatch.setattr(waveconv, "_common_dirs", lambda tool, env=None: [])
    monkeypatch.setattr(waveconv, "_bundled_dirs", lambda env=None: [str(bundled)])
    probe2 = waveconv.probe_engines({"PATH": str(fake_bin["empty"])})
    tool2 = probe2["tools"]["fst2vcd"]
    assert tool2["available"] is True and tool2["source"] == "bundled"
    assert _norm(tool2["path"]) == _norm(bundled / "fst2vcd.cmd")


def test_common_dir_globs_cover_verdi_and_gtkwave_locations(tmp_path, monkeypatch):
    fake_verdi_bin = tmp_path / "Synopsys" / "Verdi_2023.03" / "bin"
    fake_verdi_bin.mkdir(parents=True)
    seen = []

    def fake_glob(pattern, *args, **kwargs):
        seen.append(pattern)
        return [str(fake_verdi_bin)] if ("Verdi" in pattern or "synopsys" in pattern) else []

    monkeypatch.setattr(waveconv.glob, "glob", fake_glob)
    dirs = _ORIG_COMMON_DIRS("fsdb2vcd", {})
    assert str(fake_verdi_bin) in dirs
    if os.name == "nt":
        assert any(p.startswith("C:\\Synopsys\\Verdi") for p in seen)
        assert any("D:\\Synopsys\\Verdi" in p for p in seen)
        assert any("Synopsys\\*_*\\bin" in p for p in seen)
    else:
        assert any("synopsys" in p for p in seen)

    seen.clear()
    gtk_dirs = _ORIG_COMMON_DIRS("fst2vcd", {})
    if os.name == "nt":
        assert any("GTKWave" in d for d in gtk_dirs)
        assert any(d.lower().endswith("\\gtkwave\\bin") for d in gtk_dirs)
    else:
        assert "/usr/bin" in gtk_dirs and "/usr/local/bin" in gtk_dirs


def test_probe_version_truncated_to_80_chars(fake_bin):
    env = {
        "PATH": str(fake_bin["empty"]),
        "WAVEBRIDGE_FSDB2VCD": str(fake_bin["wrappers"]["fsdb2vcd_long"]),
    }
    probe = waveconv.probe_engines(env)
    tool = probe["tools"]["fsdb2vcd"]
    assert tool["available"] is True
    assert tool["version"] is not None
    assert len(tool["version"]) == 80
    assert tool["version"].startswith("fsdb2vcd_long fake ")


def test_probe_never_raises_on_odd_env_values():
    probe = waveconv.probe_engines(
        {"PATH": 123, "WAVEBRIDGE_FSDB2VCD": None, "VERDI_HOME": "Z:\\no\\such\\verdi"}
    )
    assert isinstance(probe, dict)
    assert probe["verdi_home"] is None
    assert any("VERDI_HOME" in n and "不存在" in n for n in probe["notes"])
    assert not any(probe["can"].values())
    # and a completely broken env object still yields the full structure
    probe2 = waveconv.probe_engines(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert set(probe2) == {"verdi_home", "tools", "can", "notes"}
    assert set(probe2["tools"]) == set(TOOLS)


# ===========================================================================
# convert: successful single-tool conversions
# ===========================================================================


def test_convert_vcd_to_fsdb_success(make_env, fake_bin, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    env, log = _env_log(make_env, tmp_path)
    res = waveconv.convert(str(src), str(dst), env=env)
    _check(res)
    assert res["ok"] is True
    assert _norm(res["src"]) == _norm(src) and _norm(res["dst"]) == _norm(dst)
    assert res["src_format"] == "vcd" and res["dst_format"] == "fsdb"
    assert res["engine"] == ["vcd2fsdb"]
    assert res["bytes"] == dst.stat().st_size
    assert len(res["steps"]) == 1
    step = res["steps"][0]
    assert step["tool"] == "vcd2fsdb"
    assert step["cmd"] == [str(fake_bin["wrappers"]["vcd2fsdb"]), str(src), str(dst)]
    assert step["ok"] is True and step["returncode"] == 0 and step["attempt"] == 1
    assert dst.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()
    assert res["warnings"] == []
    assert res["elapsed_s"] >= 0
    assert any("fake vcd2fsdb: converted" in m for m in res["messages"])
    assert [c["argv"] for c in _read_calls(log)] == [[str(src), str(dst)]]


def test_convert_vcd_to_fsdb_retries_with_dash_o(make_env, fake_bin, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    env, log = _env_log(make_env, tmp_path, FAKE_REQUIRE_O="1", FAKE_PARTIAL="1")
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["engine"] == ["vcd2fsdb"]
    assert len(res["steps"]) == 2
    tool = str(fake_bin["wrappers"]["vcd2fsdb"])
    assert res["steps"][0]["cmd"] == [tool, str(src), str(dst)]
    assert res["steps"][0]["ok"] is False and res["steps"][0]["returncode"] == 4
    assert res["steps"][1]["cmd"] == [tool, str(src), "-o", str(dst)]
    assert res["steps"][1]["ok"] is True and res["steps"][1]["attempt"] == 2
    # the partial garbage written by the failed attempt must be gone
    assert dst.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()
    assert [c["argv"] for c in _read_calls(log)] == [
        [str(src), str(dst)],
        [str(src), "-o", str(dst)],
    ]
    assert any("fake vcd2fsdb: -o is required" in m for m in res["messages"])
    assert any("调用方式 1/2 失败" in m for m in res["messages"])


def test_convert_fsdb_to_vcd_prefers_dash_o(make_env, fake_bin, tmp_path):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env, log = _env_log(make_env, tmp_path)
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "fsdb" and res["dst_format"] == "vcd"
    assert res["engine"] == ["fsdb2vcd"] and len(res["steps"]) == 1
    assert res["steps"][0]["cmd"] == [
        str(fake_bin["wrappers"]["fsdb2vcd"]),
        str(src),
        "-o",
        str(dst),
    ]
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"] == []
    assert res["bytes"] == len(_vcd_bytes())
    assert [c["argv"] for c in _read_calls(log)] == [[str(src), "-o", str(dst)]]


def test_convert_fsdb_to_vcd_falls_back_to_positional(make_env, fake_bin, tmp_path):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env, log = _env_log(make_env, tmp_path, FAKE_REJECT_O="1", FAKE_PARTIAL="1")
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["engine"] == ["fsdb2vcd"]
    assert len(res["steps"]) == 2
    tool = str(fake_bin["wrappers"]["fsdb2vcd"])
    assert res["steps"][0]["cmd"] == [tool, str(src), "-o", str(dst)]
    assert res["steps"][0]["returncode"] == 5 and res["steps"][0]["ok"] is False
    assert res["steps"][1]["cmd"] == [tool, str(src), str(dst)]
    assert res["steps"][1]["ok"] is True and res["steps"][1]["attempt"] == 2
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"] == []
    assert any("fake fsdb2vcd: -o is not supported" in m for m in res["messages"])
    assert [c["argv"] for c in _read_calls(log)] == [
        [str(src), "-o", str(dst)],
        [str(src), str(dst)],
    ]


def test_convert_vcd_to_fst(make_env, fake_bin, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fst"
    env, log = _env_log(make_env, tmp_path)
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "vcd" and res["dst_format"] == "fst"
    assert res["engine"] == ["vcd2fst"]
    assert res["steps"][0]["cmd"] == [
        str(fake_bin["wrappers"]["vcd2fst"]),
        str(src),
        str(dst),
    ]
    assert dst.read_bytes() == _fst_bytes()
    assert waveconv.detect_format(str(dst)) == "fst"
    assert res["warnings"] == []
    assert [c["argv"] for c in _read_calls(log)] == [[str(src), str(dst)]]


def test_convert_fst_to_vcd_prefers_dash_o(make_env, fake_bin, tmp_path):
    src = _fst_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env, log = _env_log(make_env, tmp_path)
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "fst" and res["dst_format"] == "vcd"
    assert res["engine"] == ["fst2vcd"] and len(res["steps"]) == 1
    assert res["steps"][0]["cmd"] == [
        str(fake_bin["wrappers"]["fst2vcd"]),
        "-o",
        str(dst),
        str(src),
    ]
    assert res["steps"][0]["stdout_to_file"] is False
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"] == []
    assert [c["argv"] for c in _read_calls(log)] == [["-o", str(dst), str(src)]]


def test_convert_fst_to_vcd_stdout_fallback(make_env, fake_bin, tmp_path):
    src = _fst_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env, log = _env_log(make_env, tmp_path, FAKE_IGNORE_O="1")
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["engine"] == ["fst2vcd"]
    assert len(res["steps"]) == 2
    tool = str(fake_bin["wrappers"]["fst2vcd"])
    # first form (-o) "succeeded" with rc 0 but wrote to stdout only -> retried
    assert res["steps"][0]["cmd"] == [tool, "-o", str(dst), str(src)]
    assert res["steps"][0]["returncode"] == 0
    assert res["steps"][0]["ok"] is False
    assert res["steps"][0]["stdout_to_file"] is False
    # second form: stdout redirected into dst
    assert res["steps"][1]["cmd"] == [tool, str(src)]
    assert res["steps"][1]["ok"] is True
    assert res["steps"][1]["stdout_to_file"] is True
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"] == []
    assert any("调用方式 1/2 失败（退出码 0）" in m for m in res["messages"])
    assert [c["argv"] for c in _read_calls(log)] == [
        ["-o", str(dst), str(src)],
        [str(src)],
    ]


def test_convert_ghw_to_vcd(make_env, fake_bin, tmp_path):
    src = _ghw_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env, log = _env_log(make_env, tmp_path)
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "ghw" and res["dst_format"] == "vcd"
    assert res["engine"] == ["ghw2vcd"] and len(res["steps"]) == 1
    assert res["steps"][0]["cmd"] == [
        str(fake_bin["wrappers"]["ghw2vcd"]),
        str(src),
        str(dst),
    ]
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"] == []
    assert [c["argv"] for c in _read_calls(log)] == [[str(src), str(dst)]]


def test_convert_ghw_to_vcd_dash_o_fallback(make_env, fake_bin, tmp_path):
    src = _ghw_src(tmp_path)
    dst = tmp_path / "out.vcd"
    env = make_env(FAKE_REQUIRE_O="1")  # positional form rejected, -o form accepted
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["engine"] == ["ghw2vcd"]
    assert len(res["steps"]) == 2
    tool = str(fake_bin["wrappers"]["ghw2vcd"])
    assert res["steps"][0]["cmd"] == [tool, str(src), str(dst)]
    assert res["steps"][0]["returncode"] == 4 and res["steps"][0]["ok"] is False
    assert res["steps"][1]["cmd"] == [tool, "-o", str(dst), str(src)]
    assert res["steps"][1]["ok"] is True
    assert dst.read_bytes() == _vcd_bytes()


# ===========================================================================
# convert: FSDB -> FST chain
# ===========================================================================


def test_convert_fsdb_to_fst_chain(make_env, fake_bin, tmp_path, monkeypatch):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.fst"
    tmpdir = tmp_path / "chain-tmp"
    tmpdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmpdir))
    env, log = _env_log(make_env, tmp_path, tools=("fsdb2vcd", "vcd2fst"))
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "fsdb" and res["dst_format"] == "fst"
    assert res["engine"] == ["fsdb2vcd", "vcd2fst"]
    assert [s["tool"] for s in res["steps"]] == ["fsdb2vcd", "vcd2fst"]

    fsdb2vcd_tool = str(fake_bin["wrappers"]["fsdb2vcd"])
    vcd2fst_tool = str(fake_bin["wrappers"]["vcd2fst"])
    step0, step1 = res["steps"]
    assert step0["cmd"][:3] == [fsdb2vcd_tool, str(src), "-o"]
    tmp_vcd = step0["cmd"][3]
    assert tmp_vcd != str(dst) and tmp_vcd.lower().endswith(".vcd")
    assert _norm(tmpdir) in _norm(Path(tmp_vcd).parent)
    assert Path(tmp_vcd).parent.name.startswith("wavebridge-waveconv-")
    assert step1["cmd"] == [vcd2fst_tool, tmp_vcd, str(dst)]
    # temp VCD is gone and the temp directory is empty
    assert not Path(tmp_vcd).exists()
    assert list(tmpdir.iterdir()) == []
    assert dst.read_bytes() == _fst_bytes()
    assert waveconv.detect_format(str(dst)) == "fst"
    assert res["warnings"] == []
    assert res["bytes"] == dst.stat().st_size

    calls = _read_calls(log)
    assert [c["tool"] for c in calls] == ["fsdb2vcd", "vcd2fst"]
    assert calls[0]["argv"] == [str(src), "-o", tmp_vcd]
    assert calls[1]["argv"] == [tmp_vcd, str(dst)]


def test_convert_fsdb_to_fst_chain_failure_cleans_temp(make_env, tmp_path, monkeypatch):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.fst"
    tmpdir = tmp_path / "chain-tmp"
    tmpdir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmpdir))
    env = make_env(
        tools=("fsdb2vcd", "vcd2fst"),
        FAKE_FAIL_TOOLS="vcd2fst",
        FAKE_PARTIAL="1",
    )
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "failed"
    assert "vcd2fst" in res["error"] and "forced failure" in res["error"]
    assert res["engine"] == ["fsdb2vcd"]  # first stage succeeded, second did not
    assert res["bytes"] is None and not dst.exists()
    assert list(tmpdir.iterdir()) == []  # temp VCD cleaned up on failure too
    assert [s["tool"] for s in res["steps"]] == ["fsdb2vcd", "vcd2fst"]
    assert res["steps"][0]["ok"] is True and res["steps"][1]["ok"] is False
    assert any("fake vcd2fst: forced failure" in m for m in res["messages"])


# ===========================================================================
# convert: missing engines
# ===========================================================================


def test_convert_missing_engine_vcd_to_fsdb(make_env, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    env, log = _env_log(make_env, tmp_path, tools=())
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "missing_engine"
    assert res["error"] == (
        "未找到 vcd2fsdb：VCD → FSDB 需要 Synopsys Verdi 的 vcd2fsdb"
        "（设置 WAVEBRIDGE_VCD2FSDB 指向可执行文件，或安装 Verdi 并设置 VERDI_HOME）"
    )
    assert _norm(res["dst"]) == _norm(dst)
    assert res["src_format"] == "vcd" and res["dst_format"] == "fsdb"
    assert res["engine"] == [] and res["steps"] == [] and res["bytes"] is None
    assert not dst.exists()
    assert any("FSDB 转换需要" in m and "fsdb2vcd / vcd2fsdb" in m for m in res["messages"])
    assert _read_calls(log) == []


def test_convert_missing_engine_chain_lists_both_tools(make_env, tmp_path):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.fst"
    env = make_env(tools=())
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "missing_engine"
    assert "未找到 fsdb2vcd" in res["error"] and "未找到 vcd2fst" in res["error"]
    assert "WAVEBRIDGE_FSDB2VCD" in res["error"] and "WAVEBRIDGE_VCD2FST" in res["error"]
    assert res["steps"] == [] and res["engine"] == [] and not dst.exists()


def test_convert_missing_engine_chain_second_tool(make_env, tmp_path):
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.fst"
    env, log = _env_log(make_env, tmp_path, tools=("fsdb2vcd",))
    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "missing_engine"
    assert "未找到 vcd2fst" in res["error"]
    assert "未找到 fsdb2vcd" not in res["error"]
    # nothing was executed: the chain is aborted before the first stage
    assert res["steps"] == [] and res["engine"] == []
    assert _read_calls(log) == []
    assert not dst.exists()


def test_convert_missing_engine_keeps_existing_target_even_with_force(make_env, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    dst.write_bytes(b"OLD")
    env = make_env(tools=())
    res = waveconv.convert(src, dst, force=True, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "missing_engine"
    assert dst.read_bytes() == b"OLD"  # not deleted when the engine is missing


# ===========================================================================
# convert: target handling (exists / force / sibling / defaults / dirs)
# ===========================================================================


def test_convert_existing_target_requires_force(make_env, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    dst.write_bytes(b"OLD")
    env, log = _env_log(make_env, tmp_path)

    res = waveconv.convert(src, dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "exists"
    assert "已存在" in res["error"] and "force" in res["error"]
    assert res["engine"] == [] and res["steps"] == [] and res["bytes"] is None
    assert res["dst"] == str(dst)
    assert dst.read_bytes() == b"OLD"
    assert _read_calls(log) == []

    res2 = waveconv.convert(src, dst, force=True, env=env)
    _check(res2)
    assert res2["ok"] is True and res2["engine"] == ["vcd2fsdb"]
    assert dst.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()
    assert len(_read_calls(log)) == 1


def test_convert_force_failure_removes_stale_target(make_env, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    dst.write_bytes(b"OLD")
    env = make_env(FAKE_FAIL_TOOLS="vcd2fsdb", FAKE_PARTIAL="1")
    res = waveconv.convert(src, dst, force=True, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "failed"
    # the stale file was removed before the run so it cannot be mistaken for
    # fresh output; failed attempts cleaned up their partial files too
    assert not dst.exists()


def test_convert_dst_omitted_derives_sibling(make_env, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path, "wave.vcd")

    res = waveconv.convert(src, to="fsdb", env=env)
    _check(res)
    expected = tmp_path / "wave.fsdb"
    assert res["ok"] is True and res["dst_format"] == "fsdb"
    assert _norm(res["dst"]) == _norm(expected)
    assert expected.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()

    # explicit `to` (with a dot / uppercase) still wins
    res2 = waveconv.convert(src, to=".FST", env=env)
    _check(res2)
    assert res2["ok"] is True and res2["dst_format"] == "fst"
    assert _norm(res2["dst"]) == _norm(tmp_path / "wave.fst")
    assert (tmp_path / "wave.fst").read_bytes() == _fst_bytes()

    # neither dst nor to: VCD defaults to FSDB (which now exists -> exists error
    # proves the default target and the derived sibling name)
    res3 = waveconv.convert(src, env=env)
    _check(res3)
    assert res3["ok"] is False and res3["error_code"] == "exists"
    assert res3["dst_format"] == "fsdb"
    assert _norm(res3["dst"]) == _norm(expected)


def test_convert_default_target_for_non_vcd_is_vcd(make_env, tmp_path):
    env = make_env()
    sub = tmp_path / "sub"
    sub.mkdir()
    src = _fsdb_src(sub, "trace.fsdb")
    res = waveconv.convert(src, env=env)
    _check(res)
    assert res["ok"] is True and res["dst_format"] == "vcd"
    expected = sub / "trace.vcd"
    assert _norm(res["dst"]) == _norm(expected)
    assert expected.read_bytes() == _vcd_bytes()
    assert res["engine"] == ["fsdb2vcd"]


def test_convert_refuses_same_format_and_in_place(make_env, tmp_path):
    src = _vcd_src(tmp_path)
    env, log = _env_log(make_env, tmp_path)
    before = src.read_bytes()

    res = waveconv.convert(src, to="vcd", env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "unsupported"
    assert "源与目标格式相同" in res["error"]
    assert res["dst"] is None and res["steps"] == [] and res["engine"] == []

    res2 = waveconv.convert(src, dst=tmp_path / "copy.vcd", env=env)
    _check(res2)
    assert res2["ok"] is False and res2["error_code"] == "unsupported"
    assert "源与目标格式相同" in res2["error"]
    assert not (tmp_path / "copy.vcd").exists()

    res3 = waveconv.convert(src, dst=src, env=env)
    _check(res3)
    assert res3["ok"] is False and res3["error_code"] == "unsupported"
    assert "源与目标格式相同" in res3["error"]

    res4 = waveconv.convert(src, dst=src, to="fsdb", force=True, env=env)
    _check(res4)
    assert res4["ok"] is False and res4["error_code"] == "unsupported"
    assert "源与目标路径相同" in res4["error"]

    assert src.read_bytes() == before
    assert _read_calls(log) == []


def test_convert_dst_directory_derives_filename(make_env, tmp_path):
    env = make_env()
    outdir = tmp_path / "converted"
    outdir.mkdir()
    src = _vcd_src(tmp_path, "run.vcd")

    res = waveconv.convert(src, dst=outdir, env=env)
    _check(res)
    expected = outdir / "run.fsdb"
    assert res["ok"] is True and _norm(res["dst"]) == _norm(expected)
    assert expected.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()

    # trailing separator, explicit `to`
    res2 = waveconv.convert(src, dst=str(outdir) + os.sep, to="fst", env=env)
    _check(res2)
    expected2 = outdir / "run.fst"
    assert res2["ok"] is True and _norm(res2["dst"]) == _norm(expected2)
    assert expected2.read_bytes() == _fst_bytes()

    # derived file already exists -> exists error (untouched)
    res3 = waveconv.convert(src, dst=outdir, env=env)
    _check(res3)
    assert res3["ok"] is False and res3["error_code"] == "exists"
    assert expected.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()

    # derived target has the source format -> same-format refusal
    res4 = waveconv.convert(src, dst=outdir, to="vcd", env=env)
    _check(res4)
    assert res4["ok"] is False and res4["error_code"] == "unsupported"
    assert "源与目标格式相同" in res4["error"]


def test_convert_target_from_dst_suffix_and_unknown_suffix(make_env, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path)

    res = waveconv.convert(src, dst=tmp_path / "result.bin", env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "unsupported"
    assert "无法从目标路径推断目标格式" in res["error"]
    assert res["dst"] is None and res["steps"] == []
    assert not (tmp_path / "result.bin").exists()

    # explicit `to` makes an unknown suffix usable
    res2 = waveconv.convert(src, dst=tmp_path / "result.bin", to="fsdb", env=env)
    _check(res2)
    assert res2["ok"] is True and res2["dst_format"] == "fsdb"
    assert (tmp_path / "result.bin").read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()

    res3 = waveconv.convert(src, dst=tmp_path / "UPPER.FSDB", env=env)
    _check(res3)
    assert res3["ok"] is True and res3["dst_format"] == "fsdb"
    assert (tmp_path / "UPPER.FSDB").exists()

    res4 = waveconv.convert(src, to="vpd", env=env)
    _check(res4)
    assert res4["ok"] is False and res4["error_code"] == "unsupported"
    assert "不支持的目标格式" in res4["error"] and res4["dst"] is None

    res5 = waveconv.convert(src, dst=tmp_path / "noext", env=env)
    _check(res5)
    assert res5["ok"] is False and res5["error_code"] == "unsupported"
    assert "无法从目标路径推断目标格式" in res5["error"]


def test_convert_missing_target_directory(make_env, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path)
    dst = tmp_path / "no_such_dir" / "out.fsdb"
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "bad_input"
    assert "目标目录不存在" in res["error"]
    assert _norm(res["dst"]) == _norm(dst)
    assert res["steps"] == []


# ===========================================================================
# convert: output sniffing warnings
# ===========================================================================


def test_convert_explicit_to_wins_and_mismatch_warns(make_env, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path)
    dst = tmp_path / "weird.fst"
    res = waveconv.convert(src, dst=dst, to="fsdb", env=env)
    _check(res)
    assert res["ok"] is True
    assert res["dst_format"] == "fsdb" and res["src_format"] == "vcd"
    assert res["engine"] == ["vcd2fsdb"]
    assert dst.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()
    # content looks like an FST container by extension sniffing, not FSDB
    assert res["warnings"] and any("fst" in w and "fsdb" in w for w in res["warnings"])


def test_convert_content_mismatch_warns_but_succeeds(make_env, tmp_path):
    env = make_env(FAKE_COPY_ONLY="1")
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fst"
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is True  # warning never fails the conversion
    assert dst.read_bytes() == _vcd_bytes()
    assert res["warnings"]
    assert any("vcd" in w and "fst" in w for w in res["warnings"])


# ===========================================================================
# convert: bad input / unsupported
# ===========================================================================


def test_convert_bad_input_returns_dict(make_env, tmp_path):
    env, log = _env_log(make_env, tmp_path)

    missing = tmp_path / "nope.vcd"
    res = waveconv.convert(missing, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "bad_input"
    assert res["error"].startswith("源文件不存在:") and "nope.vcd" in res["error"]
    assert res["dst"] is None and res["steps"] == [] and res["engine"] == []

    folder = tmp_path / "adir"
    folder.mkdir()
    res2 = waveconv.convert(folder, env=env)
    _check(res2)
    assert res2["ok"] is False and res2["error_code"] == "bad_input"
    assert "不是文件" in res2["error"]

    res3 = waveconv.convert(None, env=env)
    _check(res3)
    assert res3["ok"] is False and res3["error_code"] == "bad_input"

    res4 = waveconv.convert("", env=env)
    _check(res4)
    assert res4["ok"] is False and res4["error_code"] == "bad_input"

    assert _read_calls(log) == []


def test_convert_unknown_source_format(make_env, tmp_path):
    env, log = _env_log(make_env, tmp_path)
    junk = tmp_path / "data.bin"
    junk.write_bytes(b"hello world, not a waveform")
    res = waveconv.convert(junk, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "unsupported"
    assert "无法识别源波形格式" in res["error"]
    assert res["src_format"] is None and res["dst"] is None
    assert res["steps"] == [] and res["engine"] == []
    assert _read_calls(log) == []


def test_convert_sniffs_vcd_named_txt(make_env, tmp_path):
    env = make_env()
    src = tmp_path / "capture.txt"
    src.write_bytes(_vcd_bytes())
    dst = tmp_path / "capture.fsdb"
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is True
    assert res["src_format"] == "vcd" and res["dst_format"] == "fsdb"
    assert dst.read_bytes() == b"FSDBFAKE\n" + _vcd_bytes()


@pytest.mark.parametrize(
    "src_fmt,dst_ext",
    [
        ("fsdb", "ghw"),
        ("ghw", "fsdb"),
        ("vcd", "ghw"),
        ("fst", "fsdb"),
        ("ghw", "fst"),
        ("fst", "ghw"),
    ],
)
def test_convert_unsupported_pairs(make_env, tmp_path, src_fmt, dst_ext):
    env, log = _env_log(make_env, tmp_path)
    sub = tmp_path / f"{src_fmt}_to_{dst_ext}"
    sub.mkdir()
    maker = {"vcd": _vcd_src, "fsdb": _fsdb_src, "fst": _fst_src, "ghw": _ghw_src}[src_fmt]
    src = maker(sub, "in." + src_fmt)
    dst = sub / ("out." + dst_ext)
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "unsupported"
    assert "不支持" in res["error"]
    assert res["src_format"] == src_fmt
    assert res["dst_format"] is None and res["dst"] is None
    assert res["engine"] == [] and res["steps"] == []
    assert not dst.exists()
    assert _read_calls(log) == []


# ===========================================================================
# convert: failures, timeout, message capture
# ===========================================================================


def test_convert_failed_cleans_partial_and_captures_stderr(make_env, fake_bin, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    env, log = _env_log(make_env, tmp_path, FAKE_FAIL_TOOLS="vcd2fsdb", FAKE_PARTIAL="1")
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "failed"
    assert "vcd2fsdb" in res["error"] and "forced failure" in res["error"]
    assert res["engine"] == [] and res["bytes"] is None and not dst.exists()
    assert [s["ok"] for s in res["steps"]] == [False, False]
    assert [s["returncode"] for s in res["steps"]] == [3, 3]
    assert all(s["error"] for s in res["steps"])
    assert any("fake vcd2fsdb: forced failure" in m for m in res["messages"])
    assert any("调用方式 1/2 失败" in m for m in res["messages"])
    assert any("调用方式 2/2 失败" in m for m in res["messages"])
    assert [c["argv"] for c in _read_calls(log)] == [
        [str(src), str(dst)],
        [str(src), "-o", str(dst)],
    ]


def test_convert_rc0_without_output_is_failure(make_env, tmp_path):
    env = make_env(FAKE_NO_OUTPUT="1")
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "failed"
    assert "未生成输出文件" in res["error"]
    assert len(res["steps"]) == 2
    assert all(s["returncode"] == 0 for s in res["steps"])
    assert all(s["ok"] is False for s in res["steps"])
    assert not dst.exists() and res["engine"] == [] and res["bytes"] is None


def test_convert_timeout_kills_process_tree(make_env, fake_bin, tmp_path):
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    env = make_env(FAKE_SLEEP="8")
    started = time.monotonic()
    res = waveconv.convert(src, dst=dst, timeout=0.3, env=env)
    wall = time.monotonic() - started
    _check(res)
    assert res["ok"] is False and res["error_code"] == "timeout"
    assert "超时" in res["error"] and "vcd2fsdb" in res["error"]
    assert res["dst"] == str(dst) and not dst.exists() and res["bytes"] is None
    assert res["engine"] == [] and len(res["steps"]) == 1
    step = res["steps"][0]
    assert step["timed_out"] is True and step["ok"] is False and step["returncode"] is None
    assert step["cmd"] == [
        str(fake_bin["wrappers"]["vcd2fsdb"]),
        str(src),
        str(dst),
    ]
    assert any("超时" in m for m in res["messages"])
    # the sleeping child must be killed promptly (not waited out for 8 s)
    assert wall < 5.0, f"timeout cleanup too slow: {wall:.2f}s"


def test_convert_caps_captured_streams(make_env, tmp_path):
    env = make_env(FAKE_FAIL_TOOLS="vcd2fsdb", FAKE_LONG_STDERR="1")
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"
    res = waveconv.convert(src, dst=dst, env=env)
    _check(res)
    assert res["ok"] is False and res["error_code"] == "failed"
    stderr_msgs = [m for m in res["messages"] if m.startswith("[vcd2fsdb] stderr:")]
    assert len(stderr_msgs) == 2
    for message in stderr_msgs:
        assert message.count("E") <= 4000
        assert len(message) <= len("[vcd2fsdb] stderr: ") + 4000
    assert any(m.count("E") > 100 for m in stderr_msgs)
    assert res["error"].count("E") <= 300


# ===========================================================================
# convert: env passing, progress, Verdi-home end-to-end
# ===========================================================================


def test_convert_child_env_merges_os_environ(make_env, tmp_path, monkeypatch):
    monkeypatch.setenv("WB_TEST_PARENT_ENV", "from-parent")
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"

    res = waveconv.convert(src, dst=dst, env=make_env())
    _check(res)
    assert res["ok"] is True
    assert any("parent-env=from-parent" in m for m in res["messages"])

    dst2 = tmp_path / "out2.fsdb"
    res2 = waveconv.convert(src, dst=dst2, env=make_env(WB_TEST_PARENT_ENV="from-env"))
    _check(res2)
    assert res2["ok"] is True
    assert any("parent-env=from-env" in m for m in res2["messages"])
    assert not any("from-parent" in m for m in res2["messages"])


def test_convert_progress_events(make_env, fake_bin, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fst"
    events = []
    res = waveconv.convert(src, dst=dst, env=env, progress=events.append)
    _check(res)
    assert res["ok"] is True
    stages = [e["stage"] for e in events]
    assert stages[0] == "start" and stages[-1] == "done" and "step" in stages
    start = events[0]
    assert start["src_format"] == "vcd" and start["dst_format"] == "fst"
    assert start["engine"] == ["vcd2fst"]
    step = next(e for e in events if e["stage"] == "step")
    assert step["tool"] == "vcd2fst" and step["attempt"] == 1
    assert step["index"] == 1 and step["total"] == 1
    assert step["cmd"] == [str(fake_bin["wrappers"]["vcd2fst"]), str(src), str(dst)]
    done = events[-1]
    assert done["ok"] is True and done["bytes"] == dst.stat().st_size
    assert done["engine"] == ["vcd2fst"] and done["error"] is None
    json.dumps(events)

    failed_events = []
    dst_bad = tmp_path / "out2.fst"
    res_bad = waveconv.convert(
        src, dst=dst_bad, env=make_env(FAKE_FAIL_TOOLS="vcd2fst"), progress=failed_events.append
    )
    assert res_bad["ok"] is False
    assert failed_events[-1]["stage"] == "done"
    assert failed_events[-1]["ok"] is False
    assert failed_events[-1]["error_code"] == "failed"
    json.dumps(failed_events)


def test_convert_ignores_progress_callback_errors(make_env, tmp_path):
    env = make_env()
    src = _vcd_src(tmp_path)
    dst = tmp_path / "out.fsdb"

    def boom(event):
        raise RuntimeError("ui exploded")

    res = waveconv.convert(src, dst=dst, env=env, progress=boom)
    _check(res)
    assert res["ok"] is True and dst.exists()


def test_convert_uses_verdi_home_tools(make_env, fake_bin, tmp_path):
    home = tmp_path / "Verdi_2023.03"
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("fsdb2vcd", "vcd2fsdb"):
        shutil.copyfile(fake_bin["pathbin"] / (name + ".cmd"), bin_dir / (name + ".cmd"))
    src = _fsdb_src(tmp_path)
    dst = tmp_path / "out.vcd"
    res = waveconv.convert(
        src, dst=dst, env={"PATH": str(fake_bin["empty"]), "VERDI_HOME": str(home)}
    )
    _check(res)
    assert res["ok"] is True and res["engine"] == ["fsdb2vcd"]
    assert dst.read_bytes() == _vcd_bytes()
    assert [s["cmd"][0] for s in res["steps"]] == [str(bin_dir / "fsdb2vcd.cmd")]
