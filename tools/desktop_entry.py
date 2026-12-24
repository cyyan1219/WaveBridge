"""PyInstaller entry point for the WaveBridge desktop application.

Build (Windows)::

    python tools/build_desktop.py

This file is only used by the bundler; from a pip install use
``wavebridge desktop`` (or the ``wavebridge-desktop`` GUI script).
"""
import sys

from wavebridge.desktop import main

if __name__ == "__main__":
    sys.exit(main())
