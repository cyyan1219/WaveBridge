"""v0.26.0: more readable waveform formats.

* compressed VCD: .vcd.gz / .vcd.bz2 / .vcd.xz (native, decompressed into the VCD cache)
* .vpd  → Synopsys VCS  vpd2vcd <in> <out>
* .wlf  → Questa/ModelSim wlf2vcd -o <out> <in>            (.wlf.gz too)
* .shm  → Cadence Xcelium simvisdbutil <shm> -vcd -output <out> -overwrite
* .vwdb → Cadence Verisium Debug vwdb2vcd -64 -db <db> -o <out>
* .wdb  → clear "not supported" message (no vendor VCD export)
* projects / open_target / doctor / RunSession accept the new formats

All vendor tools are fake .cmd/.sh wrappers here (like tests/test_waveconv.py).
Run: python -m pytest tests/test_v26_formats.py -q
"""
from __future__ import annotations

import bz2
import gzip
import json
import lzma
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from wavebridge import adapters, projects  # noqa: E402
from wavebridge.adapters import (  # noqa: E402
    VcdError, detect_wave_format, is_wave_path, read_support, to_vcd, wave_format,
)
from wavebridge.wave import WaveData  # noqa: E402

VCD = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 8 " bus [7:0] $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
b00000000 "
$end
#5
1!
b10101010 "
#10
0!
b00000001 "
"""


def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# Fake vendor converters (one Python script, .cmd / sh wrapper per tool)
# ---------------------------------------------------------------------------

FAKE_TOOL_PY = r'''
import json, os, sys

label = sys.argv[1]
args = sys.argv[2:]
logp = os.environ.get("FAKE_TOOL_LOG")
if logp:
    with open(logp, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"tool": label, "argv": args}) + "\n")

def flag(name):
    if name in args:
        i = args.index(name)
        return args[i + 1] if i + 1 < len(args) else None
    return None

if label == "simvisdbutil":
    src = args[0] if args else None
    dst = flag("-output")
elif label == "vwdb2vcd":
    src = flag("-db")
    dst = flag("-o")
elif label in ("wlf2vcd", "fst2vcd"):
    dst = flag("-o")
    src = args[-1] if args else None
else:  # vpd2vcd / ghw2vcd / fsdb2vcd: <in> <out>
    src = args[0] if args else None
    dst = args[1] if len(args) > 1 else None

if os.environ.get("FAKE_FAIL"):
    sys.stderr.write("fake " + label + ": forced failure\n")
    sys.exit(3)

if not dst:
    sys.stderr.write("fake " + label + ": no output path in " + repr(args) + "\n")
    sys.exit(4)

data = open(os.environ["FAKE_SRC_VCD"], "rb").read()
with open(dst, "wb") as fh:
    fh.write(data)
print("fake " + label + ": ok")
'''


def _make_wrapper(bin_dir: Path, tool: str, script: Path) -> Path:
    label = tool
    if os.name == "nt":
        p = bin_dir / (tool + ".cmd")
        p.write_text("@echo off\r\n\"%s\" \"%s\" %s %%*\r\n@exit /b %%ERRORLEVEL%%\r\n"
                     % (sys.executable, script, label), encoding="utf-8")
    else:
        p = bin_dir / tool
        p.write_text("#!/bin/sh\nexec \"%s\" \"%s\" %s \"$@\"\n" % (sys.executable, script, label),
                     encoding="utf-8")
        p.chmod(0o755)
    return p


@pytest.fixture()
def fake_tools(tmp_path, monkeypatch):
    """Fake converters wired through WAVEBRIDGE_<TOOL>; returns (bin_dir, log_path, env_setter)."""
    script = tmp_path / "fake_tool.py"
    script.write_text(FAKE_TOOL_PY, encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("vpd2vcd", "wlf2vcd", "simvisdbutil", "vwdb2vcd", "fst2vcd", "ghw2vcd", "fsdb2vcd"):
        w = _make_wrapper(bindir, tool, script)
        monkeypatch.setenv("WAVEBRIDGE_" + tool.upper(), str(w))
    log = tmp_path / "tool.log"
    monkeypatch.setenv("FAKE_TOOL_LOG", str(log))
    monkeypatch.setenv("FAKE_SRC_VCD", str(_write(tmp_path / "src_fixture.vcd", VCD)))
    return bindir, log


def _calls(log: Path):
    if not log.exists():
        return []
    return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def test_wave_format_helpers():
    cases = {
        "a.vcd": ("vcd", ".vcd"), "a.VCD": ("vcd", ".vcd"),
        "a.vcd.gz": ("vcd", ".vcd.gz"), "a.vcd.bz2": ("vcd", ".vcd.bz2"),
        "a.vcd.xz": ("vcd", ".vcd.xz"), "a.fst": ("fst", ".fst"),
        "a.ghw": ("ghw", ".ghw"), "a.fsdb": ("fsdb", ".fsdb"),
        "a.vpd": ("vpd", ".vpd"), "a.wlf": ("wlf", ".wlf"),
        "a.wlf.gz": ("wlf", ".wlf.gz"), "waves.shm": ("shm", ".shm"),
        "waves.shm/": ("shm", ".shm"), "waves.vwdb": ("vwdb", ".vwdb"),
    }
    for name, (fmt, ext) in cases.items():
        assert wave_format(name) == fmt, name
        assert is_wave_path(name) is True, name
    assert wave_format("a.wdb") is None and is_wave_path("a.wdb") is False
    assert wave_format("a.txt") is None and is_wave_path("a.txt") is False
    assert wave_format(r"C:\x\waves.shm") == "shm"
    # every advertised extension round-trips
    for ext in adapters.WAVE_EXTENSIONS:
        assert is_wave_path("x" + ext), ext
        assert wave_format("x" + ext) in adapters.READABLE_FORMATS


# ---------------------------------------------------------------------------
# A. compressed VCD
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".gz", ".bz2", ".xz"])
def test_compressed_vcd_read(tmp_path, suffix):
    src = _write(tmp_path / f"wave.vcd{suffix}", "")
    raw = VCD.encode("utf-8")
    if suffix == ".gz":
        src.write_bytes(gzip.compress(raw))
    elif suffix == ".bz2":
        src.write_bytes(bz2.compress(raw))
    else:
        src.write_bytes(lzma.compress(raw))
    out, warnings = to_vcd(str(src))
    assert out == str(tmp_path / "wave.vcd") and os.path.isfile(out)
    assert any("解压" in w for w in warnings), warnings
    wd = WaveData.from_vcd(out)
    assert len(wd.signals) == 2 and wd.resolve("tb.clk") and wd.resolve("tb.bus")
    assert wd.value_at(wd.resolve("tb.bus"), 5) == "10101010"
    assert detect_wave_format(str(src)) == "vcd"


def test_compressed_vcd_cache_reuse_force_and_staleness(tmp_path):
    gz = tmp_path / "dump.vcd.gz"
    gz.write_bytes(gzip.compress(VCD.encode("utf-8")))
    out1, _ = to_vcd(str(gz))
    first_mtime = os.path.getmtime(out1)
    time.sleep(0.05)
    out2, w2 = to_vcd(str(gz))
    assert out2 == out1 and w2 == [] and os.path.getmtime(out1) == first_mtime
    # a newer compressed source invalidates the cache
    gz.write_bytes(gzip.compress(VCD.replace("10101010", "01010101").encode("utf-8")))
    os.utime(gz, (time.time() + 5, time.time() + 5))
    out3, w3 = to_vcd(str(gz))
    assert "01010101" in Path(out3).read_text(encoding="utf-8")
    assert any("解压" in w for w in w3)
    # force re-decompresses even when the cache is newer
    os.utime(gz, (time.time() - 100, time.time() - 100))
    out4, w4 = to_vcd(str(gz), force=True)
    assert out4 == out1 and any("解压" in w for w in w4)


def test_compressed_vcd_cache_dir_and_corrupt(tmp_path):
    gz = tmp_path / "a.vcd.gz"
    gz.write_bytes(gzip.compress(VCD.encode("utf-8")))
    cdir = tmp_path / "cache"
    out, _ = to_vcd(str(gz), cache_dir=str(cdir))
    assert out == str(cdir / "a.vcd") and os.path.isfile(out)
    bad = tmp_path / "bad.vcd.gz"
    bad.write_bytes(b"not a gzip file at all")
    with pytest.raises(VcdError) as ei:
        to_vcd(str(bad))
    assert "解压" in str(ei.value) and "bad.vcd.gz" in str(ei.value)


# ---------------------------------------------------------------------------
# B. vendor converters: VPD / WLF / SHM / VWDB (+ existing formats still wired)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["vpd", "wlf", "shm", "vwdb", "fst", "ghw", "fsdb"])
def test_vendor_converter_commands_and_cache(tmp_path, fake_tools, fmt):
    log = fake_tools[1]
    if fmt in ("shm", "vwdb"):
        src = tmp_path / ("waves." + fmt)
        src.mkdir()
        _write(src / ("waves.trn" if fmt == "shm" else "waves.vwdb"), "db")
        src_ref = str(src)
    else:
        src = _write(tmp_path / ("dump." + fmt), "binary")
        src_ref = str(src)
    out, warnings = to_vcd(src_ref)
    expected = tmp_path / ("waves.vcd" if fmt in ("shm", "vwdb") else "dump.vcd")
    assert out == str(expected)
    assert os.path.isfile(out)
    wd = WaveData.from_vcd(out)
    assert len(wd.signals) == 2
    calls = _calls(log)
    assert len(calls) == 1 and calls[0]["tool"] == adapters.FORMAT_TOOL[fmt], calls
    argv = calls[0]["argv"]
    if fmt == "vpd" or fmt == "ghw" or fmt == "fsdb":
        assert argv == [src_ref, out], argv
    elif fmt in ("wlf", "fst"):
        assert argv == ["-o", out, src_ref], argv
    elif fmt == "shm":
        assert argv == [src_ref, "-vcd", "-output", out, "-overwrite"], argv
    elif fmt == "vwdb":
        assert argv == ["-64", "-db", src_ref, "-o", out], argv
    # a warning names the conversion; the cache is reused on the next call
    assert any(adapters.FORMAT_LABELS[fmt] in w for w in warnings), warnings
    time.sleep(0.05)
    out2, w2 = to_vcd(src_ref)
    assert out2 == out and w2 == [] and len(_calls(log)) == 1
    # force re-runs the converter
    out3, w3 = to_vcd(src_ref, force=True)
    assert out3 == out and len(_calls(log)) == 2 and w3


def test_missing_converter_messages_are_actionable(tmp_path, monkeypatch):
    monkeypatch.setattr(adapters, "find_tool", lambda name, extra=None: None)
    for fmt, hint in (("vpd", "vpd2vcd"), ("wlf", "wlf2vcd"), ("shm", "simvisdbutil"), ("vwdb", "vwdb2vcd")):
        if fmt in ("shm", "vwdb"):
            src = tmp_path / ("waves." + fmt)
            src.mkdir(exist_ok=True)
        else:
            src = _write(tmp_path / ("dump." + fmt), "x")
        with pytest.raises(VcdError) as ei:
            to_vcd(str(src))
        msg = str(ei.value)
        assert hint in msg and "WAVEBRIDGE_" + hint.upper() in msg, msg


def test_converter_failure_message(tmp_path, fake_tools, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "1")
    src = _write(tmp_path / "dump.vpd", "x")
    with pytest.raises(VcdError) as ei:
        to_vcd(str(src))
    assert "vpd2vcd" in str(ei.value) and "forced failure" in str(ei.value)
    assert not (tmp_path / "dump.vcd").exists()


def test_wdb_is_reported_unsupported_not_crashed(tmp_path):
    p = _write(tmp_path / "sim.wdb", "x")
    assert not is_wave_path(str(p))
    with pytest.raises(VcdError) as ei:
        to_vcd(str(p))
    msg = str(ei.value)
    assert ".wdb" in msg and "Vivado" in msg and "$dumpfile" in msg, msg
    # unknown extension message lists the new formats + doctor hint
    q = _write(tmp_path / "mystery.xyz", "x")
    with pytest.raises(VcdError) as ei2:
        to_vcd(str(q))
    m2 = str(ei2.value)
    for word in ("VPD", "WLF", "SHM", "VWDB", "wavebridge doctor"):
        assert word in m2, m2


def test_to_vcd_missing_path_and_dir_rules(tmp_path):
    with pytest.raises(VcdError):
        to_vcd(str(tmp_path / "nope.vpd"))
    d = tmp_path / "plain_dir.vcd"
    d.mkdir()
    with pytest.raises(VcdError) as ei:
        to_vcd(str(d))
    assert "目录" in str(ei.value)
    f = _write(tmp_path / "wrong.shm", "not a dir")
    with pytest.raises(VcdError) as ei2:
        to_vcd(str(f))
    assert "目录" in str(ei2.value)


# ---------------------------------------------------------------------------
# C. projects / RunSession / open_target integration
# ---------------------------------------------------------------------------

@pytest.fixture()
def iso_projects(tmp_path, monkeypatch):
    pdir = tmp_path / "projects"
    pdir.mkdir()
    monkeypatch.setattr(projects, "PROJECTS_DIR", str(pdir))
    return pdir


def test_projects_accept_new_wave_formats(tmp_path, iso_projects):
    proj = tmp_path / "proj"
    proj.mkdir()
    _write(proj / "a.v", "module a; endmodule\n")
    gz = _write(proj / "w.vcd.gz", "")
    gz.write_bytes(gzip.compress(VCD.encode("utf-8")))
    pj = projects.new_project("v26 formats", str(proj))
    pj = projects.update_project(pj, set_rtl=["a.v"], top="a", wave_file=str(gz))
    assert pj["wave"] == str(gz)
    # vpd / wlf accepted
    for name in ("x.vpd", "x.wlf", "x.wlf.gz"):
        f = _write(proj / name, "x")
        pj = projects.update_project(pj, wave_file=str(f))
        assert pj["wave"] == str(f)
    # shm / vwdb directories accepted
    for name in ("waves.shm", "waves.vwdb"):
        d = proj / name
        d.mkdir()
        pj = projects.update_project(pj, wave_file=str(d))
        assert pj["wave"] == str(d)
    # wdb and plain dirs rejected with the new format list
    wdb = _write(proj / "sim.wdb", "x")
    with pytest.raises(ValueError) as ei:
        projects.update_project(pj, wave_file=str(wdb))
    assert "VPD" in str(ei.value) and "VWDB" in str(ei.value)
    with pytest.raises(ValueError):
        projects.update_project(pj, wave_file=str(proj))
    with pytest.raises(ValueError):
        projects.update_project(pj, wave_file=str(_write(proj / "fake.shm", "x")))


@pytest.mark.parametrize("kind", ["shm", "vwdb"])
def test_open_target_on_shm_vwdb_dir_and_session_roundtrip(tmp_path, iso_projects, fake_tools, kind):
    base = tmp_path / "ws"
    base.mkdir()
    d = base / ("waves." + kind)
    d.mkdir()
    _write(d / ("waves.trn" if kind == "shm" else "waves.vwdb"), "db")
    res = projects.open_target(str(d))
    assert res["ok"] and res["project"] is True, res
    rj = res["run"]
    assert rj["wave_file"] == str(d) and rj["manual_project"]
    pjf = json.loads(Path(res["run_dir"], "project.json").read_text(encoding="utf-8"))
    assert pjf["wave"] == str(d)
    from wavebridge.session import RunSession

    s = RunSession(res["run_dir"])
    w = s.wave
    assert w is not None and len(w.signals) == 2, s.wave_error
    assert w.value_at(w.resolve("tb.clk"), 5) == "1"


def test_opens_compressed_vcd_project_session(tmp_path, iso_projects):
    proj = tmp_path / "gzp"
    proj.mkdir()
    _write(proj / "a.v", "module a; endmodule\n")
    gz = proj / "w.vcd.gz"
    gz.write_bytes(gzip.compress(VCD.encode("utf-8")))
    res = projects.open_target(str(gz))
    assert res["ok"] and res["project"], res
    from wavebridge.session import RunSession

    s = RunSession(res["run_dir"])
    assert s.wave is not None and len(s.wave.signals) == 2, s.wave_error
    assert s.wave.value_at(s.wave.resolve("tb.bus"), 10) == "00000001"


def test_find_wave_recognizes_new_dump_extensions(tmp_path):
    from wavebridge.run import _find_wave

    rd = tmp_path / "run"
    rd.mkdir()
    _write(rd / "dump.vpd", "x" * 50)
    assert _find_wave(str(rd), 0) == str(rd / "dump.vpd")
    _write(rd / "dump.vcd.gz", "y" * 80)
    assert _find_wave(str(rd), 0) == str(rd / "dump.vcd.gz")


# ---------------------------------------------------------------------------
# D. doctor / support table
# ---------------------------------------------------------------------------

def test_read_support_table_and_doctor_cli():
    sup = read_support()
    by = {x["format"]: x for x in sup}
    assert set(by) == set(adapters.READABLE_FORMATS)
    assert by["vcd"]["available"] is True and by["vcd"]["tool"] is None
    assert by["vpd"]["tool"] == "vpd2vcd" and by["wlf"]["tool"] == "wlf2vcd"
    assert by["shm"]["directory"] is True and by["vwdb"]["directory"] is True
    assert ".vcd.gz" in by["vcd"]["extensions"] and ".wlf.gz" in by["wlf"]["extensions"]

    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("WAVEBRIDGE_ONBOARDING", "0")
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "doctor", "--json"],
                       cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-500:]
    d = json.loads(r.stdout)
    assert {x["format"] for x in d["formats"]} == set(adapters.READABLE_FORMATS)
    for tool in ("vpd2vcd", "wlf2vcd", "simvisdbutil", "vwdb2vcd", "fsdb2vcd", "ghw2vcd"):
        assert tool in d["tools"], tool
    r2 = subprocess.run([sys.executable, "-X", "utf8", "-m", "wavebridge", "doctor"],
                        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
    assert r2.returncode == 0
    out = r2.stdout
    assert "Waveform formats (read):" in out
    for word in ("vpd", "wlf", "shm", "vwdb"):
        assert word in out, word
    assert "fst2vcd" in out and "built-in parser" in out
