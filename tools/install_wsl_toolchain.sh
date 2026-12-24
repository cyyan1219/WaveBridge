#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# install_wsl_toolchain.sh — reproducible EDA toolchain for WaveBridge in
# WSL2 / Linux (no sudo needed: installs into $HOME via micromamba).
#
#   bash tools/install_wsl_toolchain.sh
#
# Installs: Verilator 5.x, Icarus Verilog 1x, GTKWave (+ fst2vcd/vcd2fst),
#           lz4-c (headers needed by Verilator's FST writer).
# On native Linux / macOS use the same script if micromamba is available, or
# install the same packages with your system package manager / Homebrew:
#   macOS:  brew install verilator icarus-verilog gtkwave lz4
#   Ubuntu: sudo apt install verilator iverilog gtkwave liblz4-dev
# ---------------------------------------------------------------------------
set -euo pipefail

BIN="$HOME/.local/bin"
MAMBA_ROOT="${MAMBA_ROOT_PREFIX:-$HOME/.local/micromamba}"
ENV_NAME="${WAVEBRIDGE_CONDA_ENV:-eda}"

mkdir -p "$BIN" "$MAMBA_ROOT"

if [ ! -x "$BIN/micromamba" ]; then
  echo "[toolchain] downloading micromamba ..."
  rm -rf /tmp/wb-mm && mkdir -p /tmp/wb-mm && cd /tmp/wb-mm
  curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest -o mm.tar.bz2
  tar -xjf mm.tar.bz2 bin/micromamba
  cp bin/micromamba "$BIN/micromamba" && chmod +x "$BIN/micromamba"
  rm -rf /tmp/wb-mm
fi

export MAMBA_ROOT_PREFIX="$MAMBA_ROOT"
echo "[toolchain] creating/updating conda env '$ENV_NAME' (verilator, iverilog, gtkwave, lz4-c) ..."
"$BIN/micromamba" create -y -n "$ENV_NAME" -c conda-forge verilator iverilog gtkwave lz4-c 2>&1 | tail -3

ENV_DIR="$MAMBA_ROOT/envs/$ENV_NAME"
echo
echo "[toolchain] installed:"
"$ENV_DIR/bin/verilator" --version | head -1
"$ENV_DIR/bin/iverilog" -V 2>/dev/null | head -1 || true
ls "$ENV_DIR/bin" | grep -E '^(fst2vcd|vcd2fst|gtkwave)$' | tr '\n' ' '; echo
echo
echo "[toolchain] WaveBridge discovers this env automatically (PATH or ~/.local/micromamba/envs/$ENV_NAME/bin)."
echo "[toolchain] Add to your shell profile if you want them on PATH:"
echo "    export PATH=\"$ENV_DIR/bin:\$PATH\""
echo
echo "[toolchain] For UVM, clone chipsalliance/uvm-verilator:"
echo "    git clone --depth 1 https://github.com/chipsalliance/uvm-verilator.git \$HOME/uvm-verilator"
