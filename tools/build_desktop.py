#!/usr/bin/env python3
"""Build the standalone WaveBridge desktop executable with PyInstaller.

    python tools/build_desktop.py            # Windows: dist/WaveBridge/WaveBridge.exe
    python tools/build_desktop.py --onefile  # single-file exe (slower start)
    python tools/build_desktop.py --no-slang # skip bundling the pyslang indexer

What gets bundled
-----------------
* ``wavebridge`` Python package (core: server, VCD parser, indexer, desktop shell)
* the offline viewer from ``src/wavebridge/web_assets`` (kept in sync with
  ``web/`` by ``tools/sync_web_assets.py``)
* ``pywebview`` + its WebView2 runtime loader (Edge WebView2 itself is a
  system component on Windows 10/11; the Evergreen Runtime is present on
  virtually every modern Windows box and ships with Windows 11)
* optionally ``pyslang`` (accurate SystemVerilog source index; without it the
  regex fallback is used — everything still works, interface instances are
  just not resolved in the hierarchy panel)

External simulators (Icarus Verilog, Verilator, GTKWave) are NOT bundled:
WaveBridge drives whatever the user has installed (``wavebridge doctor``).
The exe opens a run directory; produce runs with ``wavebridge run`` from a
source/CLI install, or point it at any existing run directory.

Output: ``dist/WaveBridge/`` (onedir) — zip it to distribute.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onefile", action="store_true", help="single-file exe (slower cold start)")
    ap.add_argument("--no-slang", action="store_true", help="do not bundle pyslang (regex fallback only)")
    ap.add_argument("--name", default="WaveBridge")
    ap.add_argument("--keep-build", action="store_true", help="keep the temporary work directory")
    args = ap.parse_args()

    # 1) make sure the bundled viewer matches web/
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "sync_web_assets.py")], cwd=ROOT)
    if r.returncode != 0:
        return r.returncode

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is required:  python -m pip install pyinstaller", file=sys.stderr)
        return 2

    icon = os.path.join(ROOT, "src", "wavebridge", "assets", "wavebridge.ico")
    if os.name != "nt":
        alt = os.path.join(ROOT, "src", "wavebridge", "assets", "wavebridge.png")
        icon = alt if os.path.exists(alt) else ""
    web_assets = os.path.join(ROOT, "src", "wavebridge", "web_assets") + os.pathsep + os.path.join("wavebridge", "web_assets")
    assets = os.path.join(ROOT, "src", "wavebridge", "assets") + os.pathsep + os.path.join("wavebridge", "assets")

    work = os.path.join(ROOT, "build", "pyinstaller")
    dist = os.path.join(ROOT, "dist")
    spec = os.path.join(ROOT, "build", "WaveBridge.spec")
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--name", args.name,
        "--distpath", dist, "--workpath", work, "--specpath", os.path.dirname(spec),
        "--paths", os.path.join(ROOT, "src"),
        "--collect-data", "wavebridge",
        "--add-data", f"{web_assets}",
        "--add-data", f"{assets}",
        "--hidden-import", "wavebridge.desktop",
        "--hidden-import", "wavebridge.cli",
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "webview.platforms.winforms",
        "--hidden-import", "clr_loader",
        "--hidden-import", "pythonnet",
        "--collect-submodules", "webview",
    ]
    if icon and os.path.exists(icon):
        cmd += ["--icon", icon]
    if args.onefile:
        cmd.append("--onefile")
    if not args.no_slang:
        try:
            import pyslang  # noqa: F401

            cmd += ["--collect-all", "pyslang"]
            # pyslang >= 12 uses nanobind in "split" mode: its extension module
            # loads the separate `nanobind_backend` package at runtime.
            try:
                import nanobind_backend  # noqa: F401

                cmd += ["--collect-all", "nanobind_backend"]
            except ImportError:
                print("[build] WARNING: nanobind_backend not installed — frozen pyslang may fail to load. "
                      "Install with: python -m pip install nanobind-backend")
        except ImportError:
            print("[build] pyslang not installed in this Python — bundling without it (regex index fallback).")
    cmd.append(os.path.join(ROOT, "tools", "desktop_entry.py"))

    print("[build] " + " ".join(cmd))
    rc = subprocess.run(cmd, cwd=ROOT).returncode
    if rc != 0:
        print(f"[build] PyInstaller failed (exit {rc})", file=sys.stderr)
        return rc
    out = os.path.join(dist, args.name + (".exe" if args.onefile and os.name == "nt" else ""))
    if not args.onefile:
        app_dir = os.path.join(dist, args.name)
        stage_tools(app_dir)
        strip_examples(app_dir)
        stage_readme(app_dir)
        stage_legal(app_dir)
        stage_language(app_dir)
    print(f"[build] done → {out}")
    return 0


def stage_tools(app_dir: str) -> None:
    """Bundle the Icarus Verilog toolchain (bin + lib/ivl + include) inside
    the app directory so the desktop exe can simulate Verilog / SV-subset
    projects with **zero user setup** (the 'all-in-one' requirement).

    Source: $WAVEBRIDGE_ICARUS_DIR or common install locations (Windows:
    D:\\program\\iverilog, C:\\iverilog; POSIX: /usr, /usr/local, Homebrew).
    Relocatability was verified: copied to a temp dir and run with only its
    own bin/ on PATH → iverilog/vvp compile & run fine.
    """
    candidates = []
    env = os.environ.get("WAVEBRIDGE_ICARUS_DIR")
    if env:
        candidates.append(env)
    if os.name == "nt":
        candidates += [r"D:\program\iverilog", r"C:\iverilog", r"C:\Program Files\iverilog", r"C:\Program Files (x86)\iverilog"]
    else:
        candidates += ["/usr", "/usr/local", "/opt/homebrew", "/opt/local"]
    src = None
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "bin", "iverilog" + (".exe" if os.name == "nt" else ""))):
            src = c
            break
    dst = os.path.join(app_dir, "tools", "iverilog")
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    if not src:
        print("[build] WARNING: Icarus Verilog not found (set WAVEBRIDGE_ICARUS_DIR) — the exe will NOT be able to simulate without a user-installed iverilog.")
        return
    os.makedirs(dst, exist_ok=True)
    for d in ("bin", "lib", "include"):
        s = os.path.join(src, d)
        if os.path.isdir(s):
            shutil.copytree(s, os.path.join(dst, d))
    # optional: gtkwave helpers next to it (fst2vcd/vcd2fst) if present inside the Icarus dir
    gsrc = os.path.join(src, "gtkwave", "bin")
    if os.path.isdir(gsrc):
        gdst = os.path.join(dst, "gtkwave", "bin")
        os.makedirs(gdst, exist_ok=True)
        for nm in ("fst2vcd.exe", "vcd2fst.exe"):
            p = os.path.join(gsrc, nm)
            if os.path.isfile(p):
                shutil.copy2(p, os.path.join(gdst, nm))
    total = sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(dst) for f in fs)
    print(f"[build] bundled Icarus Verilog from {src} → tools/iverilog ({total / 1024 / 1024:.1f} MB)")
    # GPL-2.0 compliance: ship the license text + notice next to the binary
    lic_src = os.path.join(ROOT, "licenses")
    if os.path.isdir(lic_src):
        lic_dst = os.path.join(app_dir, "licenses")
        if os.path.isdir(lic_dst):
            shutil.rmtree(lic_dst)
        shutil.copytree(lic_src, lic_dst)
        print("[build] bundled licenses/ (Icarus Verilog GPL-2.0 notice)")


def strip_examples(app_dir: str) -> None:
    """v0.14.3: the release app must NOT bundle examples.

    ``examples/`` is source-checkout-only debug material (also not tracked by
    git).  The release folder ships only the exe + bundled toolchain +
    licenses.  Remove an ``examples`` dir left behind by an older build.
    """
    old = os.path.join(app_dir, "examples")
    if os.path.isdir(old):
        shutil.rmtree(old, ignore_errors=True)
        print("[build] removed bundled examples (source-checkout debug only)")


def stage_language(app_dir: str) -> None:
    """v0.16.0: ship the language/ folder next to the exe (editable by users)."""
    src = os.path.join(ROOT, "language")
    dst = os.path.join(app_dir, "language")
    if os.path.isdir(src):
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)


def stage_legal(app_dir: str) -> None:
    """v0.17.0: ship WaveBridge's own LICENSE / NOTICE / THIRD_PARTY with the desktop package."""
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY.md"):
        src = os.path.join(ROOT, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(app_dir, name))


def stage_readme(app_dir: str) -> None:
    """Copy the Chinese quick-start (tools/DESKTOP-README.txt) next to the exe."""
    readme = os.path.join(ROOT, "tools", "DESKTOP-README.txt")
    if os.path.isfile(readme):
        shutil.copy2(readme, os.path.join(app_dir, "使用说明.txt"))


if __name__ == "__main__":
    sys.exit(main())
