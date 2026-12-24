# Third-Party Components / 第三方组件清单（草稿）

> 事实核查日期：**2026-12-22**。对应调研：[`docs/02-open-source-research.md`](docs/02-open-source-research.md)；原始核实数据：[`docs/_research/open-source-raw.md`](docs/_research/open-source-raw.md)。
> 本文件随仓库分发，用于说明 WaveBridge 与第三方组件的关系、许可证与署名。不是法律意见；对外分发二进制包前请法务复核。

## 1. 我们的许可证

**WaveBridge 采用 MIT License**（© 2026 WaveBridge contributors，全文见仓库根 `LICENSE`）。`NOTICE` 见仓库根（列出第三方组件与 vendored 的 xterm.js）。除 §3.2 的 **xterm.js（MIT，vendored）** 外，WaveBridge 自身**不包含**下列第三方组件的源代码；它们要么是用户机器上的独立可执行程序（通过子进程调用），要么是 pip 可选安装的 Python 库。

## 2. 运行时调用的外部程序（不随 WaveBridge 分发、不链接）

| 组件 | 仓库 URL | 许可证（SPDX） | 版本（核实日） | 使用方式 | 是否修改 | 备注 |
|---|---|---|---|---|---|---|
| **Verilator** | https://github.com/verilator/verilator | `LGPL-3.0-only OR Artistic-2.0`（双许可，二选一）。GitHub API 报 `NOASSERTION`，因仓库 `LICENSE` 仅 LGPL-3.0 全文，SPDX 写在 `README.rst` | 最新 tag `v5.054`（2026-11-01）；本机 WSL 5.054 | **可选外部进程**：`verilator --binary --timing ...` 编译用户设计；只读其 stdout/stderr 与产物 | 否；不链接、不分发 | 用户自行安装。不随包分发其二进制/源码；若未来打包，须履行所选许可（源码/声明等）并更新本表。README 自述 UVM 支持仍在开发中 |
| **Icarus Verilog** | https://github.com/steveicarus/iverilog | GPL-2.0 | Windows 桌面包内置 12.0 devel（2021 快照，`licenses/README.md`）；WSL 13.0 | **默认外部进程**：`iverilog -g2012 -o sim.vvp ...` + `vvp sim.vvp [-fst]` | 否；不链接；**Windows 桌面发行包捆绑未修改的二进制**（`tools/iverilog/`，GPL-2.0），源码仓库不含二进制；GPL 文本 + 源码获取说明见 `licenses/` | GPL 仅约束 Icarus 自身；独立进程 + 命令行/文件交互，不影响 WaveBridge 的 Apache-2.0。分发桌面包须同时带上 GPL 文本并让对应源码可获取 |
| **GTKWave**（`gtkwave`） | https://github.com/gtkwave/gtkwave | GPL-2.0 | tag `v3.3.116`；本机 Win 3.3.100 / WSL 3.3.121 | **可选外部进程**：检测 PATH；生成 `.gtkw`（数据文件，非代码）；用户手动或 `launch` 打开 | 否；不链接、不分发 | 不随包分发。`.gtkw` 是我们生成的纯文本配置，不包含 GTKWave 源码 |
| **GTKWave helpers**（`fst2vcd`、`vcd2fst`） | 同上（`src/helpers/fst2vcd.c`、`vcd2fst.c`；`libfst` 见 https://github.com/gtkwave/libfst） | 应用整体 GPL-2.0；**这两个 helper 的源文件头为 MIT 风格**（© Tony Bybell）；实际二进制可能静态链接 LZ4（BSD-2）、FastLZ（MIT）、jrb（LGPL-2.1-or-later）等子库 | 随 GTKWave 安装（本机 WSL 3.3.121） | **可选外部进程**：`fst2vcd wave.fst -o wave.vcd` / `vcd2fst wave.vcd wave.fst` | 否；不链接、不重新分发 | 因为二进制可能含 LGPL 子库，**不随包分发**；只探测/调用用户已装版本。若将来把编译产物放进发行包，需重新评估并附源码/许可 |

**FSDB 相关外部工具（非开源，仅运行时探测；不列入开源组件，特此声明边界）**

| 工具/库 | 归属 | 使用方式 | 是否分发 | 备注 |
|---|---|---|---|---|
| `fsdb2vcd`、`vcd2fsdb`、`fsdbdebug` | Synopsys（随 Verdi/VCS 安装） | 仅当用户显式使用 `.fsdb` 且 PATH 中存在时，作为外部进程调用 | 否 | 受 Synopsys 软件许可/EULA 约束；本机未安装、未验证；不在本仓库提供 |
| `FsdbReader`（`libnffr.so`、`libnsys.so`）等 Verdi 运行库/PLI（`novas.tab`、`pli.a`） | Synopsys | **WaveBridge 不使用、不链接** | 否 | 其他开源项目（wave-mcp、TraceWeave、GTKWave 的可选 FSDB 支持）依赖它们；我们只做 `fsdb2vcd` 命令行桥接 |

## 3. 可选 Python 依赖（pip 安装；不随仓库源码分发）

| 组件 | 仓库 URL | 许可证 | 版本（核实日） | 使用方式 | 是否修改 | 备注 |
|---|---|---|---|---|---|---|
| **pyslang**（slang 的 Python 绑定） | https://github.com/MikePopoloski/slang ；https://pypi.org/project/pyslang/ | MIT（© 2015-2026 Michael Popoloski） | 12.2.0（PyPI；GitHub `v12.2` 2026-11-20） | **可选 Python 库**：`indexer.py` 解析/elaborate SV，做源码 ↔ VCD 映射；不可用时正则回退 | 否 | `requires_python >=3.11`，而核心支持 ≥3.10 → 必须作为 optional extra（如 `wavebridge[index]`），不得成为核心硬依赖。若随包分发 wheel，需附 MIT 全文与版权声明 |

说明：核心 `wavebridge` 仅用 Python 标准库（契约要求），**没有**任何强制第三方运行时依赖。

### 3.1 桌面版（v0.2）新增依赖

| 组件 | 仓库 URL | 许可证 | 使用方式 | 是否随 exe 分发 | 备注 |
|---|---|---|---|---|---|
| **pywebview** | https://github.com/r0x0r/pywebview | BSD-3-Clause | 可选 Python 依赖（`wavebridge[desktop]`）；原生窗口宿主：Windows 用 Edge WebView2（WinForms + pythonnet/clr_loader）、macOS WKWebView、Linux WebKitGTK | 是（PyInstaller 打进 exe） | 未修改其源码；`desktop.py` 通过公开 API（`create_window`/`start`/`create_file_dialog`/`evaluate_js`）使用 |
| **pythonnet / clr_loader** | https://github.com/pythonnet/pythonnet · https://github.com/pythonnet/clr-loader | MIT | pywebview 在 Windows 上的 .NET 桥（WinForms 宿主） | 是 | 由 pywebview 引入 |
| **nanobind-backend** | https://github.com/wjakob/nanobind | BSD-3-Clause | pyslang 12 扩展模块的运行时后端（split 模式）；冻结时必须 `--collect-all nanobind_backend` | 是（随 exe） | 由 pyslang 引入；此前遗漏导致冻结版 pyslang 导入失败，已修 |
| **PyInstaller** | https://github.com/pyinstaller/pyinstaller | GPL-2.0-or-later WITH bootloader-exception | **仅构建期**工具；生成的 exe 不受 GPL 约束（bootloader exception） | 否（仅产物） | 不修改；`tools/build_desktop.py` 调用 |
| **z3-solver**（可选，仅测试/研究） | https://github.com/Z3Prover/z3 | MIT | Verilator 约束随机调用的外部求解器（`z3 --in`）；`examples/uvm_probe` 研究时安装在 WSL conda env；核心不依赖 | 否 | `examples/uvm_hello` 不依赖它（用 `$urandom_range`） |
| **RISC-V GCC**（仅构建示例固件） | https://github.com/riscv-collab/riscv-gnu-toolchain 或 xPack 发行版 | GPL（工具链自身） | 仅用于编译 `examples/picorv32_uvm/tb/firmware.S` 生成 `firmware.elf/bin/hex`；固件源码与产物（目标码）随示例提交，工具链不随仓库分发 | 否 | `tb/build_firmware.sh` 可复现 |
| **PicoRV32**（示例 RTL） | https://github.com/YosysHQ/picorv32 | ISC | `examples/picorv32_uvm/rtl/picorv32.v` 为上游单文件源码的**原样副本**（含 `COPYING`），仅作示例 DUT | 随仓库（示例内，带许可证） | 未修改；版本/commit 见 `examples/picorv32_uvm/README.md` |

> 说明：**Icarus Verilog 的二进制随 Windows 桌面发行包分发**（`tools/iverilog/`，GPL-2.0，见 `licenses/`）；Verilator、GTKWave、UVM 库不随包分发。桌面 exe 还自带 Python 运行时、pywebview/pythonnet 等 Python 依赖、查看器资源（含 xterm.js，MIT）、WaveBridge 自身代码与可选 pyslang。WebView2 运行时是 Windows 系统组件，不随 exe 分发。

## 3.2 随仓库分发的第三方源码（vendored，MIT）

| 组件 | 仓库 URL | 许可证 | 版本 | 本仓库路径 | 是否修改 |
|---|---|---|---|---|---|
| **xterm.js** | https://github.com/xtermjs/xterm.js | MIT | 6.0.0 | `web/src/vendor/xterm/xterm.mjs`、`xterm.css`；同一份拷贝在 `src/wavebridge/web_assets/src/vendor/xterm/` | 否（原样） |
| **@xterm/addon-fit** | 同上（xterm.js addon） | MIT | 0.11.0 | `web/src/vendor/xterm/addon-fit.mjs`（及 web_assets 副本） | 否（原样） |

- 许可证原文 `LICENSE-xterm.txt` / `LICENSE-addon-fit.txt` 与 `xterm.mjs` 同目录，随仓库、pip 包与桌面发行包一并分发；`NOTICE` 已列明。
- MIT 只要求保留版权与许可声明；WaveBridge 未修改其源码。**此前 NOTICE 写「无可 vendored 第三方源码」是笔误，已更正。**
- xterm.js 只由浏览器加载（`web/src/shell.js` 的 `ensureXterm()` 动态 import），用于侧栏交互终端。

## 4. 仅作参考/致谢（未使用其代码、未引入依赖）

| 组件 | 仓库 URL | 许可证 | 版本（核实日） | 关系 | 是否修改 | 备注 |
|---|---|---|---|---|---|---|
| **Surfer** | https://gitlab.com/surfer-project/surfer （**官方在 GitLab；GitHub 无官方仓库**） | **EUPL-1.2** | `v0.7.0`（2026-04-27） | **仅借鉴交互设计**（分栏、层次树、缩放/光标、命令面板）；未拷贝代码/样式/文案 | 否 | EUPL 有互惠条款；不嵌入、不 iframe、不拷代码 |
| **Wellen / pywellen** | https://github.com/ekiwi/wellen ；https://pypi.org/project/pywellen/ | BSD-3-Clause | 0.25.7 | 仅参考其 VCD/FST/GHW 数据模型与 `source_loc` 设计；未引入 | 否 | 二期若引入，保留版权/许可/免责声明 |
| **wave-mcp**（Tencent） | https://github.com/Tencent/wave-mcp | **Apache-2.0**（自定义 LICENSE + 第三方清单；GitHub API 显示 NOASSERTION） | v1.1.1（2026-10-23） | 仅借鉴架构（FST 优先、波形+网表双索引、显式降级）；未拷代码 | 否 | 其 `fsdb2fst` 依赖 Verdi FsdbReader 运行库，我们未采用；其文档对 `fsdb2fst.cpp` 许可证有 Apache-2.0/MIT 两种表述，未深究 |
| **WCP**（Waveform Control Protocol） | https://gitlab.com/waveform-control-protocol/wcp | MIT（© 2024 Lucas Klemmer） | version 0 | 仅借鉴协议思想（viewer 控制与数据/索引解耦、稳定不透明 item id）；MVP 未实现 WCP | 否 | 不是 JSON-RPC；NUL 分隔 JSON；若二期实现，注明协议出处 |
| **vcdvcd** | https://github.com/cirosantilli/vcdvcd | **Perl_5**（Artistic-1.0 或 GPL-1.0；Ciro 的改动“另外”MIT）；不是纯 MIT | PyPI 2.6.0 | 仅参考 VCD 边缘用例；未引入、未拷代码 | 否 | 许可解释成本高，避免使用 |
| **cocotb** | https://github.com/cocotb/cocotb | BSD-3-Clause | v2.1.0（2026-08-30） | 仅列生态；未接入 | 否 | Python testbench 路线，与 SV/UVM 不同层 |
| **TraceWeave** | https://github.com/gokeshenzhen/TraceWeave | MIT | v2.1.2（2026-11-23） | 仅作 FSDB 生态旁证（其 FSDB 依赖 Verdi FSDB Reader SDK）；未引入 | 否 | 不拷代码 |
| **Verdi nTrace / nWave** | https://www.synopsys.com/verification/debug/verdi.html | 商业专有 | — | 仅借鉴“源码↔波形交叉探测”的交互与 KDB 思路 | — | 不使用其软件、不逆向 FSDB 格式 |
| **Accellera UVM / chipsalliance/uvm-verilator** | https://github.com/accellera-official/uvm-core ；https://github.com/chipsalliance/uvm-verilator | Apache-2.0（含 `NOTICE.txt`，AMD/Accellera 等声明） | uvm-core 2020.3.1；chipsalliance 2020.3.2（分支 `uvm-2020-3.2-vlt`） | **未随仓库分发**；用户自备 `UVM_HOME`（本机 `~/uvm-verilator`）；WaveBridge 只提供命令模板并解析 UVM 日志/报告 | 否 | 本机 2026-12-22 已用 Verilator 5.054 + 该库跑通子集（见 `docs/_research/uvm-notes.md`）；库源码未被复制进工作区。若将来 vendor UVM 源码，必须原文保留 `LICENSE.txt` + `NOTICE.txt` 并更新本表“已分发” |
| **AsFigo af_vlt_uvm**（仅参考编译参数） | https://github.com/AsFigo/af_vlt_uvm | 未核实（仅借鉴 `--binary --timing -DUVM_NO_DPI -Wno-fatal` 参数组合；未复制其代码或 UVM 2017 BCL） | — | 仅参数组合参考 | 否 | 来自 `uvm-notes.md` §1/§8；如未来复制其任何文件，需先核对其许可证并更新本表 |

## 5. NOTICE 草稿（建议置于仓库根，最终以发布时的 `LICENSE` 为准）

```text
WaveBridge
Copyright 2026 WaveBridge contributors

This product is licensed under the MIT License (see LICENSE).

WaveBridge itself contains no third-party source code. It optionally invokes
or depends on separately installed third-party software, which remains under
its own license:

  * Verilator — LGPL-3.0-only OR Artistic-2.0 — https://github.com/verilator/verilator
  * Icarus Verilog — GPL-2.0 — https://github.com/steveicarus/iverilog
  * GTKWave (gtkwave, fst2vcd, vcd2fst) — GPL-2.0 — https://github.com/gtkwave/gtkwave
  * slang / pyslang (optional Python dependency) — MIT — https://github.com/MikePopoloski/slang
  * Universal Verification Methodology (UVM) reference implementation, if supplied
    by the user — Apache-2.0, with notices from Accellera and other contributors —
    https://github.com/accellera-official/uvm-core
  * Surfer (interaction design reference only; no code included) — EUPL-1.2 —
    https://gitlab.com/surfer-project/surfer
  * wave-mcp (architecture reference only; no code included) — Apache-2.0 —
    https://github.com/Tencent/wave-mcp

No endorsement by the above projects or their authors is implied.
```

若后续 vendor 了 pyslang wheel、UVM 源码或任何第三方代码，`NOTICE` 需追加其完整版权声明，并在 §2–§4 中把“是否分发”改为“是”。

## 6. 合规要点（给维护者/评审）

1. **不把** Icarus、GTKWave、Verilator 的二进制或源码放进 WaveBridge 发行物；只做 PATH 探测与外部进程调用。
2. **不拷贝** Surfer（EUPL-1.2）、vcdvcd（Perl_5）、wave-mcp 的代码/样式/文案；借鉴仅限文档描述的行为与公开交互模式。
3. **不删** pyslang 的 MIT 声明；`pyslang` 只能出现在 optional extra（`python>=3.11`），3.10 用户走正则回退。
4. **FSDB 措辞**：任何“支持 FSDB”都必须紧跟“需本机 Verdi 自带 `fsdb2vcd`/`vcd2fsdb`，不随包分发、不保证可用”。README/help/FAQ 统一使用 `docs/02-open-source-research.md` §4.5 的文案；禁止“开源写 FSDB / 免 license 读 FSDB / 内嵌 FSDB 解析器”等表述。
5. **生成文件**（`wave.gtkw`、`run.json`、`wave.vcd`/`wave.fst`、`sim.log`）是用户数据，不加 WaveBridge 的许可证头；我们的源代码文件加 SPDX 头。
6. 本清单未列出任何被修改的第三方代码（当前全部“否”）；一旦改动，须在表内标 “是” 并附补丁与许可说明。
