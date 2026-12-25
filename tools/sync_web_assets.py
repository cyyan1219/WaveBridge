#!/usr/bin/env python3
"""Copy the offline viewer assets into the Python package for wheel builds.

``web/`` at the repository root is the single source of truth (it is also
served directly by ``wavebridge view`` from a source checkout).  A built wheel
cannot see the repository, so the same files are bundled under
``src/wavebridge/web_assets/``.  Run this before ``python -m build`` / before
committing viewer changes:

    python tools/sync_web_assets.py           # copy
    python tools/sync_web_assets.py --check   # exit 1 if out of sync (CI)
"""
from __future__ import annotations

import argparse
import filecmp
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "web")
DST = os.path.join(ROOT, "src", "wavebridge", "web_assets")
# v0.24.0: the language files also have a package copy (for wheel installs,
# ``src/wavebridge/language/``); a stale copy there silently overrides the
# repository ``language/`` files because later dirs win in i18n.language_dirs().
LANG_SRC = os.path.join(ROOT, "language")
LANG_DST = os.path.join(ROOT, "src", "wavebridge", "language")
# Files/dirs that are part of the runtime viewer (mock server and dev tests
# are intentionally NOT bundled).
INCLUDE_FILES = ["index.html", "app.js", "style.css"]
INCLUDE_DIRS = ["src"]


def _iter_pairs():
    for f in INCLUDE_FILES:
        sp = os.path.join(SRC, f)
        if os.path.isfile(sp):
            yield sp, os.path.join(DST, f)
    for d in INCLUDE_DIRS:
        base = os.path.join(SRC, d)
        for root, _dirs, files in os.walk(base):
            for name in sorted(files):
                if name.endswith((".js", ".mjs", ".css", ".html", ".svg", ".png", ".woff2", ".txt")):  # .mjs/.txt = vendored xterm.js + licenses (v0.13)
                    sp = os.path.join(root, name)
                    rel = os.path.relpath(sp, SRC)
                    yield sp, os.path.join(DST, rel)
    # language/*.json → src/wavebridge/language/*.json (package copy)
    if os.path.isdir(LANG_SRC):
        for name in sorted(os.listdir(LANG_SRC)):
            sp = os.path.join(LANG_SRC, name)
            if os.path.isfile(sp) and name.endswith(".json"):
                yield sp, os.path.join(LANG_DST, name)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only verify; non-zero exit if out of sync")
    args = ap.parse_args()
    pairs = list(_iter_pairs())
    if args.check:
        bad = [sp for sp, dp in pairs if not os.path.exists(dp) or not filecmp.cmp(sp, dp, shallow=False)]
        if bad:
            print("web_assets out of sync with web/:")
            for b in bad:
                print("  " + os.path.relpath(b, ROOT))
            print("Run: python tools/sync_web_assets.py")
            return 1
        print(f"web_assets in sync ({len(pairs)} files)")
        return 0
    if os.path.isdir(DST):
        shutil.rmtree(DST)
    for sp, dp in pairs:
        os.makedirs(os.path.dirname(dp), exist_ok=True)
        shutil.copy2(sp, dp)
    print(f"copied {len(pairs)} files → {os.path.relpath(DST, ROOT)} + {os.path.relpath(LANG_DST, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
