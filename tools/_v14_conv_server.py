# -*- coding: utf-8 -*-
"""Dev helper: launch a viewer on 8792 with FAKE fsdb converters for e2e_v14.

Creates %TEMP%/wb_v14_fake_conv/{vcd2fsdb.cmd,fsdb2vcd.cmd,fake_conv.py} and starts
`wavebridge view examples/counter/runs/demo --port 8792 --no-browser` with
WAVEBRIDGE_VCD2FSDB / WAVEBRIDGE_FSDB2VCD pointing at them.  The fake tools just
copy bytes (vcd2fsdb: src→dst; fsdb2vcd: src + (-o) dst), enough to exercise
waveconv's invocation/success paths in the UI.
"""
import os
import subprocess
import sys
import textwrap

TMP = os.environ.get("TEMP", r"C:\Users\yanch\AppData\Local\Temp")
FAKE = os.path.join(TMP, "wb_v14_fake_conv")
os.makedirs(FAKE, exist_ok=True)
PY = sys.executable

with open(os.path.join(FAKE, "fake_conv.py"), "w", encoding="utf-8") as f:
    f.write(textwrap.dedent('''
        import shutil, sys
        mode = sys.argv[1]; args = sys.argv[2:]
        if mode == "vcd2fsdb":
            src, dst = args[0], args[1]
        else:  # fsdb2vcd: src -o dst  |  src dst
            src = args[0]
            dst = args[2] if len(args) >= 3 and args[1] == "-o" else args[1]
        shutil.copyfile(src, dst)
        sys.exit(0)
    '''))

for name in ("vcd2fsdb", "fsdb2vcd"):
    with open(os.path.join(FAKE, name + ".cmd"), "w", encoding="ascii") as f:
        f.write('@echo off\r\n"%s" "%s" %s %%*\r\n' % (PY, os.path.join(FAKE, "fake_conv.py"), name))

env = dict(os.environ)
env["PYTHONPATH"] = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
env["PYTHONIOENCODING"] = "utf-8"
env["WAVEBRIDGE_WAVE_STORE"] = "auto"
env["WAVEBRIDGE_VCD2FSDB"] = os.path.join(FAKE, "vcd2fsdb.cmd")
env["WAVEBRIDGE_FSDB2VCD"] = os.path.join(FAKE, "fsdb2vcd.cmd")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
p = subprocess.Popen([PY, "-m", "wavebridge", "view", os.path.join(ROOT, "examples", "counter", "runs", "demo"), "--port", "8792", "--no-browser"],
                     cwd=ROOT, env=env, stdout=open(os.path.join(TMP, "wb_v14_v8792.out.log"), "w"), stderr=subprocess.STDOUT)
print("started 8792 pid", p.pid, "fake dir", FAKE, flush=True)
