# WaveBridge（波形桥）

**开源 Verilog / SystemVerilog 仿真 · 波形查看 · 源码联动调试的一体化工作台。**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-%E2%89%A53.10-blue.svg)](pyproject.toml)

![WaveBridge 界面截图：左侧设计层级、右上源码、下方波形（counter 演示）](assets/screenshot-counter.png)

WaveBridge 把「写 RTL → 编译仿真 → 看波形 → 回到源码」串成一个界面：一条命令跑仿真，一个窗口看波形；
点击层级或波形能直接跳到源码声明 / 赋值来源；支持多种开源与商用仿真器、中英文界面、AI Agent MCP 接口。

> **English (short):** WaveBridge is an open-source (MIT) Verilog/SystemVerilog simulation, waveform viewer and
> source-linked debugging workbench. It drives Icarus Verilog, Verilator and vendor simulators, renders
> VCD/FST/GHW waveforms, links them to the RTL source in both directions, ships a bilingual UI and an MCP server.

---

## 功能

- **仿真编排**：`iverilog`、`verilator`（原生或 WSL）、`verilator-uvm`、`script` 后端，以及 Vivado XSim、
  Cadence irun/xrun、Synopsys VCS、ModelSim/Questa。在「仿真 → 仿真器…」里选择默认仿真器、填写路径或扫描已安装仿真器，
  一个 **运行仿真 (F5)** 即可跑完并自动打开波形。
- **波形查看**：VCD（含 `.vcd.gz/.bz2/.xz`）原生解析；FST / GHW / FSDB / VPD / WLF / SHM / VWDB 通过本机外部工具转换后读取。
  支持多层次信号树与搜索、按位展开、模拟波形（折线 / 阶梯 / 点阵 / 柱状）、时间偏移、逻辑运算派生波形、数值搜索、
  游标 A/B、缩放平移。大波形自动启用磁盘索引，超大 VCD 按需读取（只读 header 秒开，信号首次显示时再提取）。
- **源码联动**：设计层级树与源码互跳、源码高亮 / 编辑 / 保存、**当前文件内字符串搜索（工具条放大镜按钮 / Ctrl+F：上下一个、计数、Aa 大小写）**、信号 token 拖到波形、波形行 ↔ 声明互跳、
  module 名双击跳到实例化位置、源码区 ← / → 返回前进、关闭当前波形并可载入新的波形文件。
- **信号追踪**：双击信号 token 立即跳到赋值来源（Verdi 式反向驱动追踪）——端口连接向上追到父模块 / 向下钻到子实例，
  `assign`、阻塞 / 非阻塞赋值、`if / else if / case` 分支均可定位；有波形时再按游标 A 之前最近一次数值变化
  细化到实际执行的那条赋值，并列出全部候选与驱动链。
- **工作台**：底部日志 / 编译 / 信号追踪面板、右侧终端侧栏、中英文界面可切换、首次启动向导；
  `wavebridge mcp` 提供 AI Agent 工具接口；Windows 免安装 exe 或 `wavebridge desktop` 原生窗口。

## 安装

需要 **Python ≥ 3.10**（核心仅标准库）。至少一个仿真器：Icarus Verilog 或 Verilator（UVM 还需 Verilator 5.x
+ 用户自备 `UVM_HOME`），或上面列出的商用仿真器。

```powershell
# 可编辑安装（安装后得到 wavebridge 命令）
python -m pip install -e .

# 可选增强：精准源码索引 pyslang（需 Python ≥ 3.11）+ MCP
python -m pip install -e ".[slang,mcp]"

# 开发 / 测试
python -m pip install -e ".[test,slang,mcp]"
```

不安装直接用源码：

```powershell
$env:PYTHONPATH = "<仓库>\src"; $env:PYTHONIOENCODING = "utf-8"
python -m wavebridge doctor
```

```bash
export PYTHONPATH="$PWD/src"     # Linux / macOS / WSL
python -m wavebridge doctor
```

安装完成后，典型的用法：

```powershell
wavebridge doctor                          # 查看工具链与后端可用性
wavebridge run examples\counter --run-id demo
wavebridge view examples\counter\runs\demo
```

Windows 免安装包（内置 Icarus Verilog）见 `release/` 下的 `WaveBridge-v*-windows-x64.zip`，解压后双击
`WaveBridge.exe` 即可。也可以自行编译：

```powershell
pip install pyinstaller pywebview
python tools\build_desktop.py            # → dist/WaveBridge/WaveBridge.exe
```

## 许可证

WaveBridge 自身以 **MIT License** 发布，见 [LICENSE](LICENSE)。
第三方组件（Icarus Verilog、Verilator、GTKWave、UVM、pyslang、xterm.js 等）的许可证与使用边界见
[THIRD_PARTY.md](THIRD_PARTY.md) 与 [NOTICE](NOTICE)。Windows 桌面包内置的 Icarus Verilog 二进制遵循
GPL-2.0（文本与源码获取说明见 `licenses/`）。
