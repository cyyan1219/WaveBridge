# Bundled third-party binaries in the WaveBridge Desktop distribution

The WaveBridge **source repository** does not contain third-party binaries.
The PyInstaller-built desktop distribution (`dist/WaveBridge/`) bundles the
following unmodified third-party executable for zero-setup simulation:

## Icarus Verilog (bundled under `tools/iverilog/`)

| Item | Value |
|---|---|
| Component | Icarus Verilog (`iverilog.exe`, `vvp.exe`, `ivl.exe`, `ivlpp.exe`, `lib/ivl/*`, `include/`) |
| Upstream | https://github.com/steveicarus/iverilog |
| Version bundled | 12.0 (devel), build `s20150603-1539-g2693dd32b` — the win32 build from bleyer.org / the Icarus Windows installer (`Icarus Verilog 12.0` 2021 snapshot) |
| License | GNU GPL v2 (see `IcarusVerilog-GPL-2.0.txt`) |
| Modifications | **None.** Binaries are copied as installed. |
| Corresponding source | Upstream repository at the matching version: https://github.com/steveicarus/iverilog (the Windows build is produced from it by the Icarus Verilog / bleyer.org win32 port; source is available from the upstream repository and on request from the distributor). |
| How WaveBridge uses it | Spawned as an **independent process** (`iverilog -g2012 …`, `vvp sim.vvp`); WaveBridge does not link against it. |
| Why it is bundled | So the desktop exe can compile and simulate Verilog-2001 / SV-subset projects (e.g. `examples/counter`, `examples/xz_demo`) and show the resulting VCD **without any user installation**. |

GPL-2.0 compliance note: the bundled Icarus binaries remain under GPL-2.0.
Redistributing WaveBridge Desktop therefore also redistributes Icarus Verilog;
the distributor must (a) keep this notice and the GPL-2.0 text with the
distribution, and (b) make the corresponding source available (link above, or
written offer). WaveBridge's own code is MIT-licensed; the GPL applies only
to the bundled Icarus files in `tools/iverilog/`.

Other components in the distribution: Python runtime (PSF license), pywebview
(BSD-3-Clause), pythonnet / clr_loader (MIT), pyslang / nanobind-backend
(MIT / BSD-3-Clause), the WaveBridge viewer assets (MIT). See
`THIRD_PARTY.md` and `NOTICE` in the repository root.

> Note: the `verilator` / Verilator+UVM backends are **not** bundled (they need
> a C++ toolchain and the UVM library). If the user has Verilator installed
> (natively, or inside WSL on Windows), WaveBridge Desktop detects it
> automatically and the 仿真 menu runs those projects too. Plain Verilog and
> SV-subset projects work with zero setup thanks to the bundled Icarus.
