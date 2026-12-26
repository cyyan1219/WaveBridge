# WaveBridge（波形桥）

**开源 Verilog / SystemVerilog 仿真 · 波形查看 · 源码联动调试的一体化工作台。**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-%E2%89%A53.10-blue.svg)](pyproject.toml)

![WaveBridge 界面截图：左侧设计层级、右上源码、下方波形（counter 演示）](assets/screenshot-counter.png)

<sub>截图：counter 演示——左侧设计层级、右上源码（`tb.v`）、下方波形与游标 A/B；中英文界面可一键切换（English UI: [screenshot-counter-en.png](assets/screenshot-counter-en.png)）。</sub>

WaveBridge 把「写 RTL → 编译仿真 → 看波形 → 回到源码」串成一个界面：一条命令跑仿真，一个窗口看波形；
点击层级或波形能直接跳到源码声明 / 赋值来源；支持多种开源与商用仿真器、中英文界面、AI Agent MCP 接口。

> **English (short):** WaveBridge is an open-source (MIT) Verilog/SystemVerilog simulation, waveform viewer and
> source-linked debugging workbench. It drives Icarus Verilog, Verilator and vendor simulators (Vivado XSim,
> Cadence irun/xrun, Synopsys VCS, ModelSim/Questa), renders VCD/FST/GHW waveforms, links them to the RTL source
> in both directions, ships a bilingual (中文 / English) UI and an MCP server for AI agents.

---

## 功能

- **仿真编排**：`iverilog`、`verilator`（原生或 WSL）、`verilator-uvm`、`script`（项目自带 `run.sh`），
  以及 **Vivado XSim**、**Cadence irun/xrun**、**Synopsys VCS**、**ModelSim/Questa** 后端。
- **仿真器设置**（「仿真 → 仿真器…」）：选择默认仿真器、填写安装路径 / 额外参数、
  「扫描已安装仿真器」；保存在 `~/.wavebridge/simulators.json`，CLI 共用。`仿真` 菜单只有一个
  **运行仿真 (F5)** 按钮。
- **波形查看**：**VCD**（含 `.vcd.gz/.bz2/.xz` 压缩包，原生解析）以及通过外部工具转换后读取的 **FST**（`fst2vcd`）、**GHW**（`ghw2vcd`）、**FSDB**（Verdi `fsdb2vcd`）、**VPD**（VCS `vpd2vcd`）、**WLF**（Questa/ModelSim `wlf2vcd`）、**SHM**（Xcelium `simvisdbutil`）、**VWDB**（`vwdb2vcd`）；`wavebridge doctor` 会列出每种格式的转换工具是否可用。多层次信号树、信号搜索、
  按位展开、模拟波形（折线 / 阶梯 / 点阵 / 柱状）、时间偏移、逻辑运算派生波形、数值搜索、
  游标 A/B、缩放平移（工具栏 **← / →** 每次平移当前视图的 30%，到波形首尾自动停住并禁用）、大波形磁盘索引（>24 MB 自动启用）。
  **启动 / 打开项目进度**（v0.29.0）：打开项目、载入波形（含首次建立 `.wbw` 索引）、建立源码索引到整理信号表，界面上显示带阶段、百分比、已扫描字节/信号数和耗时的进度遮罩，不再像卡死；`GET /api/boot` 非阻塞返回同一进度（`/api/session` 仍阻塞到载入完成）。
  **按鼠标位置缩放**（v0.29.0）：鼠标悬停在波形上时，工具栏 **放大/缩小** 与 Ctrl+滚轮都以鼠标所在时刻为锚点（悬停后移到按钮上再点也保持该锚点）；未悬停过波形时沿用视图中心。
  **超大 VCD 按需读取**（v0.28.0）：≥512 MB 且还没有 `.wbw` 索引的 VCD，打开时只读 header（秒开：信号表、层次树、时间范围立刻可用），不再先花几十分钟预建索引；某个信号第一次显示时才扫描 VCD 提取**它自己**的变化（13.6 GB / 22,891 信号实测约数秒～二十几秒），并缓存到 `~/.wavebridge/cache/wavestore/<名称>-<hash>.lazy/`（内存 LRU + 磁盘，下次秒开）。`WAVEBRIDGE_LAZY_VCD=0` 回退到预建 `.wbw`，`WAVEBRIDGE_LAZY_VCD_MIN` 调整阈值（字节）。
- **源码联动**：设计层级树（实例 / 模块徽标 → 打开源码；可设为 top；列出源码里但不在 top 内的「仅源码」模块；右键层级实例可「复制路径 / 复制源码路径」）、
  源代码高亮 / 编辑 / 保存、信号 token 拖到波形、波形行 ↔ 声明互跳；
  **真正的信号追踪**（v0.29.0，Verdi 式反向驱动追踪）：双击任意信号 token（或波形行）→ 先定位该信号在**游标 A 之前最近一次数值变化**，再找出产生这次变化的赋值语句：按实例所属模块限定赋值候选（`assign`、声明初始化、阻塞/非阻塞赋值、拼接/位选 LHS），回放 `if / else if / else`、`case / default` 等分支条件与 RHS，只保留**实际执行**的那条并跳转（如 `if (load) q_next = load_value; else if (en) q_next = q + 1;` 会按当时 load/en 选对分支）；输入端口会沿父模块的实例化连接向上追（`tb.dut.en ← tb.en` → `en = 1'b1;`），内部线网若由子实例输出驱动会向下钻取；「信号追踪」底部面板列出全部候选、已执行/未生效/条件成立情况与驱动链。**没有载入波形**（或游标前尚无跳变）时直接跳到第一个赋值位置。Shift+双击保留旧的「全部出处」列表。
  **信号追踪精度与性能升级**（v0.30.0，按 GPT-6.3-Astra 评审建议）：
  **信号追踪再升级 + 源码跳转历史 + 关闭波形**（v0.31.0，按用户反馈与 GPT-6.3-Astra 二次评审）：
  **静态优先「双击即跳」+ 波形仅细化 + 内存治理**（v0.32.0，按用户反馈与 GPT-6.3-Astra 第三次评审）：
  · **双击立刻跳转，不等波形**：`/api/trace-data?mode=static` 只看源码模型 + 索引（`value_at / last_change / changes_in` 一律不调用，大 VCD 也不触发按需提取），前端先请求 static 并**立即跳转**（counter 实测双击后 ~50 ms 到第 42 行；13.64 GB 按需 VCD 上 ~150 ms 到第 71 行），随后再请求全量动态 trace 做「按波形细化」：目标相同 → 原地刷新「信号追踪」判定；不同且 <1.2 s 且用户未动 → 自动改跳实际执行行并**替换**历史条目（← 仍回双击的 token）；不同但慢 / 用户已移动 → **不抢视口**，面板给出「按波形细化：实际由 file:line 产生」+「跳到实际执行的赋值」按钮。无波形时只发 1 个 STATIC 请求；pending（大 VCD 首次提取）仍在后台轮询，不再阻塞跳转。
  · **内存**：`lazystore` 的 `_scan_signal` / `_build_ts_index` 从整文件 `mmap.find` 改为 **32 MB 复用读缓冲 + 分块 `bytes.find`（行尾 carry）**——13.64 GB 首次提取时进程 RSS 由 **14,049 MB → ~93 MB**，速度不变（~16 s 同量级）；series 值改紧凑 `_SeriesValues`（全 0/1 存 `array('Q')` 8 B/值，x/z 稀疏 dict，显示时再格式化）→ 315k 变化 20 MB → 5 MB；**修掉一个锁 bug**：`has_cached()` 无锁 + `_ts_index()` 用独立 `_ts_lock`，不再让 12 s 的时间戳索引构建把 pending 轮询 / 悬停取值 / `last_change` 堵住 ~14 s。
  · **源码区 ← / → 返回/前进**：源码面板工具栏新增两个箭头按钮（也支持 Alt+← / Alt+→），记录每一次跳转（双击 token 追踪、候选卡片、module 实例化位置、层级树、波形行、切换 tab…）——追踪跳到赋值行后点「←」回到刚才双击的 token 行，再点「→」回到赋值行；跨文件、跨实例可往返，tooltip 显示「第 N / M 步」，无历史时禁用。
  · **打开大波形的进度条立刻出现**：点「应用波形 / 打开项目」时先显示遮罩再发请求；`/api/project/update|open` 支持 `payload:false`，服务端只换 session 立即返回（不再在 POST 里同步读 13 GB VCD / 建 .wbw / 建源码索引）；页面 reload 后内联 `#boot-overlay` 立刻出现，`/api/boot` 报真实阶段与百分比。桌面版 `open_run` 也不再预先强制载入波形/索引（标题等元数据改读 run.json）。
  · **追踪更快、不再跳到「实例化那一行」**：① 大 VCD 按需读取模式下，未提取的信号不再在请求内同步扫全文件——`/api/trace-data` 立即返回 `pending:true` + 静态候选并启动后台单信号提取（单飞线程），前端显示「正在追踪…」并在 ~420 ms 轮询，提取完成自动重新动态追踪；② 端口连接 origin 现在记录每个 `.port(expr)` 的**连接行**（`conn_lines`）并跳到该行，而不是实例头 `xxx u_xxx(` 那一行；③ 常量绑定（`.test_mode(1'b0)`）标「父实例在实例化处接常量驱动」并跳连接行；④ 表达式连接（`.reset(~rst_n)`）会继续跟随在变化时刻跳变的那个标识符并在 `chain` 里记 `expression` 跳（用该标识符自己的跳变重设基准）；⑤ 读取 `run.json` 的 defines/incdirs，对 sigtrace 的单文件解析做**行号保持**的 `ifdef/`ifndef/`elsif/`else/`endif + `include` 宏收集（E203 的 `sirv_gnrl_dffr dtcm_active_dffr` 等 generate/ifdef 实例恢复）；⑥ declaration 回退 origin 自带文件，不再出现空 `best.file` 导致不跳转。
  · **关闭波形**：波形工具栏新增「关闭波形」按钮（仅已载入波形时显示）→ `POST /api/wave/close` 仅在内存中卸载当前波形（不删文件、不改 run.json/project.json）→ 页面显示「已关闭波形」空状态，提供「打开波形文件…」「项目设置…」；「打开波形文件…」用 `/api/project/update {wave_file}` 保留当前 RTL/top 只换波形（桌面版 `pick_wave_file` 原生选择框，浏览器版输入路径），随后遮罩 + boot 进度载入新波形。
  ① 性能：`WaveStore / LazyStore / WaveData.last_change(sid, t)` 二分查找直接取游标前最近一次变化（不再物化 0..t 的整段事件列表；E203 单信号 0.29s → 0.03–0.05s 冷、~1ms 热）；`Design` 按会话修订共享（RTL 保存 / 索引重建自动失效）；`module_sites` 只解析源码索引里真正实例化该模块的文件（137 → 1–19 个，2.9s → 0.02–0.2s）；trace 结果按 `(设计修订, 波形, 请求)` 做 48 条 LRU。
  ② 精度：`casez` / `casex` 按真实通配语义做 4 态匹配；`default` 排除**全部**显式项（不再只看写在前面的）；`if (x)` 走 else；位选 / 部分写入只比较被选中的位并要求变化位确实落在选择范围内；`<= #1 d` 剥离延迟、标记 `delay` 并降置信度；`always @(posedge clk or negedge rst_n)` 的异步复位分支在复位沿按 T 采样、普通时钟沿仍按 T-1；同一信号被不同 `always` / `assign` 并列驱动时标记 `multi_driver`、不再当成同一顺序块。
  ③ 结果契约：`/api/trace-data` 新增 `status`（`inferred` 波形回放推断 / `candidate` 候选或启发式 / `unknown` 无法判定）、`confidence`、`primary`、`candidates`、`evidence`、`reason` —— VCD 只记录值、不记录“执行了哪条语句”，所以唯一匹配也只称“推断”，多驱动 / 延迟会降级；“信号追踪”面板顶部显示判定与置信度，空状态说明判定规则。
  **双击 module 名 → 跳到实例化位置**（v0.29.0）：源码里的 `module counter` 定义名（`.moddef`）或实例化处的模块类型名（`.modref`）双击/Enter → 查该模块的全部实例化点；**只有 1 处直接跳转，多处则弹出可过滤的列表**（实例路径、文件:行、父模块、源码行）供选择；顶层模块未被实例化时提示。右键菜单仍保留「跳转到模块定义」。
  **源码信号悬停取值**（v0.29.0）：鼠标停在源码信号 / 端口名上时，提示框显示该信号在**游标 A 当前时刻的值**（`tb.en = 1  @ 20000 ps（游标 A）`），不再显示功能说明；打开 / 重新载入波形后游标 A 默认回到波形起点；**没有载入波形时不显示任何工具提示**。
  **平铺波形也能看设计层级**：当 VCD 只有一个顶层 scope（如 `$dumpvars(1, tb)`）时，层级面板按 RTL 展开完整实例树并给出「平铺」提示，不在波形中的实例 `＋` 置灰（不会把设计内模块误报成根级「仅源码」）。
  **编译上下文**：「项目设置」可填 include 目录 / 宏定义（手动项目同样支持，与 filelist 的 `+incdir+` / `+define+` 合并）；pyslang 索引按单个编译单元预处理 `include` / `` `ifdef ``，解析诊断（缺 include、语法错误）显示在状态栏 `index: pyslang ⚠` 的提示里。
- **底部面板与终端**：日志 / 编译 / 信号追踪 sheet；右侧终端侧栏（PowerShell 或 bash，可拖拽调宽，
  交互终端基于 xterm.js + ConPTY/POSIX pty），可直接跑 `opencode` / `claude` / `vim` 等全屏程序。
- **界面语言**：简体中文 / English 可切换；`language/` 目录放 `<code>.json` 即可新增语种（无需改代码）。
- **首次启动设置**：第一次打开界面会弹出两步向导 —— 选择界面语言 → 选择默认仿真器（可「跳过」以后在「仿真 → 仿真器…」里设置）；完成后不再出现，可用 `wavebridge onboarding --reset` 再看一次。`WAVEBRIDGE_ONBOARDING=0` 可跳过向导（自动化/脚本）。
- **AI MCP 工作台**：`wavebridge mcp` 提供 23 个工具（`open_project` 一键打开项目/波形，以及列 run、跑仿真、查日志、查信号 / 源码、采样波形等）。`open_project(viewer=True)` 在 Windows 上直接唤醒**同一个** WaveBridge 桌面窗口（已在运行就切换 run，不另开端口/浏览器）；`gui=False` 才启动浏览器 viewer 并返回 URL。
- **桌面软件**：Windows 免安装 exe（内置 Icarus Verilog）或 `wavebridge desktop`（pywebview）；纯桌面传输 **不监听任何端口**（WebView2 虚拟主机 + 进程内 API），中文/英文无刷新切换。也可 `wavebridge view` 用浏览器访问（Linux / WSL 可用）。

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

## 编译桌面版（Windows exe）

```powershell
pip install pyinstaller pywebview
python tools/build_desktop.py          # → dist/WaveBridge/WaveBridge.exe
python tools/build_desktop.py --onefile  # 单文件 exe（启动稍慢）
```

- 打包内容：WaveBridge 核心 + 查看器资源 + pywebview（WebView2）+ 可选 pyslang；把本机 Icarus Verilog
  （默认 `iverilog/bin`）复制到 `dist/WaveBridge/tools/iverilog/` 一并分发，并附带 `licenses/`
  （Icarus GPL-2.0 文本与源码获取说明）以及 `LICENSE` / `NOTICE` / `THIRD_PARTY.md` / `language/`。
- `dist/WaveBridge/` 是 onedir 目录，压成 zip 即可分发（不包含 `examples/`）。
- 修改了 `web/` 前端后先运行 `python tools/sync_web_assets.py` 同步到 `src/wavebridge/web_assets/`。

## 使用

### 1. 命令行

```powershell
wavebridge doctor                                   # 查看工具链与后端可用性
wavebridge run  <项目目录> [--top tb] [--backend auto|iverilog|verilator|verilator-uvm|xsim|irun|vcs|modelsim]
                              [--wave vcd|fst] [--timeout 秒] [--run-id ID] [--json]
wavebridge view <run 目录> [--port 8765] [--no-browser]   # 启动查看器（浏览器）
wavebridge open <项目或 run> [--exe]                # 打开项目 / run（桌面版 exe 或浏览器）
wavebridge desktop [run 目录]                       # 原生桌面窗口（需 pip install "wavebridge[desktop]"）
wavebridge list | info <run> | log <run> | src <run> | wave <run> summary|signals|value|edges|stats|sample|changes|dump
wavebridge mcp [--transport stdio|sse|streamable-http] [--port 8766]
```

典型流程：

```powershell
wavebridge run examples\counter --run-id demo
wavebridge view examples\counter\runs\demo
```

`run` 在 `<项目>/runs/<run_id>/` 生成 `run.json`、`sim.log`、`wave.vcd`（或 `wave.fst`）。
`wavebridge doctor` 失败时先检查仿真器是否在 PATH，或在「仿真 → 仿真器…」里填安装路径。

### 2. 桌面软件

双击 `WaveBridge.exe`（欢迎页可「打开项目文件夹… / 添加 RTL 文件… / 打开波形文件… / 打开 filelist…」），
或 `wavebridge open <项目> --exe` 直接打开。界面：左上设计层级、右上源码、下方波形；底部页签
「波形 / 日志 / 编译 / 信号追踪」，右侧终端侧栏。

- **仿真**：`仿真 → 运行仿真 (F5)` 用「仿真 → 仿真器…」里选中的仿真器（默认「自动（按项目配置）」）。
- **设置 → 语言**：切换中文 / English；新语种放进 `language/<code>.json` 即可出现在菜单里。
- **项目设置**（`文件 → 项目设置…`，Ctrl+P）：改 top、增删 RTL、挂 filelist、换波形。
- 快捷键：`?` 帮助、`/` 搜索层级、`F` 适应全部、`L` 日志、`T` 主色调、`Ctrl+S` 保存源码编辑、`Esc` 关闭。

### 3. 项目配置 `wavebridge.json`

放在项目目录（也可用 `wavebridge.toml`）；不写 `sources` 时会自动扫描目录下 `.v/.sv`：

```json
{
  "name": "counter",
  "top": "tb",
  "backend": "iverilog",
  "sources": ["rtl/counter.v", "tb/tb.v"],
  "include_dirs": ["rtl"],
  "defines": ["SOME_DEFINE=1"],
  "wave": "vcd",
  "timeout": 60
}
```

- `backend`：`auto | iverilog | verilator | verilator-uvm | script | xsim | irun | vcs | modelsim`；
  `script` 时由 `runner`（如 `run.sh`）负责整个流程，环境变量 `WAVEBRIDGE_RUN_DIR` 指向输出目录。
- `wave`：`vcd`（默认）或 `fst`。`uvm: true` 会启用 UVM 日志解析与 `verilator-uvm` 后端。
- 优先级：命令行 `--backend` > 「仿真 → 仿真器…」选中的仿真器 > `wavebridge.json` 的 `backend` > 自动探测。

### 4. 仿真器路径与自动扫描

桌面版 `仿真 → 仿真器…` 可填 **Icarus Verilog / Verilator / Vivado XSim / Cadence irun(xrun) /
Synopsys VCS / ModelSim(Questa)** 的安装路径（可执行文件、`bin` 目录或安装根目录均可）与附加参数，
并「扫描已安装仿真器」。设置保存在 `~/.wavebridge/simulators.json`：

```json
{ "selected": "xsim", "paths": { "xsim": "D:\\Xilinx\\Vivado\\2024.2\\bin" }, "args": {} }
```

也可用环境变量 `WAVEBRIDGE_IVERILOG` / `WAVEBRIDGE_VVP` / `WAVEBRIDGE_VERILATOR` 指定可执行文件。

### 5. 界面语言

`language/` 下每种语言一个 JSON（`zh-CN.json`、`en-US.json`），复制 `en-US.json` 改成
`ja-JP.json` 并翻译 `strings` 的值即可，详见 `language/README.md`。也可以放到
`~/.wavebridge/languages/`。选择保存在 `~/.wavebridge/preferences.json`。

### 6. MCP（AI Agent）

```json
{
  "mcpServers": {
    "wavebridge": { "command": "wavebridge", "args": ["mcp"] }
  }
}
```

需要 `pip install -e ".[mcp]"`；传输默认 stdio（也可 `--transport sse|streamable-http --port 8766`）。

## 目录结构

```text
src/wavebridge/         核心 Python 包（run / server / desktop / indexer / vcd …）
  web_assets/           查看器前端（由 web/ 同步而来，pip 包使用）
web/                    浏览器前端源码（原生 ES Modules，无构建步骤）
  src/                  wave / hierarchy / source / shell / i18n / simsettings …
  src/vendor/xterm/     xterm.js 6.0.0 + addon-fit 0.11.0（MIT，随许可证）
tests/                  单元测试（test_*.py）与浏览器 e2e 脚本（e2e_*.py）
tools/                  打包与工具：build_desktop.py、sync_web_assets.py …
language/               zh-CN.json / en-US.json / README.md（如何新增语种）
licenses/               Icarus Verilog GPL-2.0 文本与打包说明
LICENSE  NOTICE  THIRD_PARTY.md
```

## 测试

```powershell
python -m pytest tests/test_core.py tests/test_v15_simulators.py tests/test_v16_i18n.py -q
```

浏览器 e2e 需要先启动对应的 viewer，例如 `wavebridge view examples\counter\runs\demo --port 8765 --no-browser`，
再运行 `python tests/e2e_viewer.py`（或 `tests/e2e_v14.py` 等）。`examples/` 只是本地调试素材，不随仓库分发。

## 已知限制

- FSDB / VPD / WLF / SHM / VWDB 不原生解析：需要本机对应的厂商转换工具（`fsdb2vcd` / `vpd2vcd` / `wlf2vcd` / `simvisdbutil` / `vwdb2vcd`，均作为外部进程调用，`VERDI_HOME`/`VCS_HOME`/`QUESTA_HOME`/`XCELIUM_HOME` 或 `WAVEBRIDGE_<TOOL>` / `<TOOL>_BIN` 可指定路径），转换后的 VCD 会缓存到源文件旁；没有工具时会给出明确的缺失提示。`.wdb`（Vivado XSim）没有厂商 VCD 导出工具，目前不支持直接读取。
- Verilator + UVM 需要用户自备 `UVM_HOME`（如 chipsalliance/uvm-verilator），环境布置见项目文档与 `examples/uvm_hello/README.md`。
- Linux / WSL 下用浏览器 + `wavebridge view`（`wavebridge desktop` 需系统具备 pywebview 所需的 GTK/WebKit）。
- 大波形按磁盘索引 + **可见窗口**加载（v0.27.0 起窗口只跟随当前视图，不再为远处的游标 A/B 把窗口拉长导致抽稀失真；游标处数值改为精确点查），适合中小到较大仿真；超大 VCD 走按需读取（v0.28.0），首次显示每个信号时会扫描一遍 VCD（约数秒），之后从缓存读取。

## 许可证

WaveBridge 自身以 **MIT License** 发布，见 [LICENSE](LICENSE)。
第三方组件（Icarus Verilog、Verilator、GTKWave、UVM、pyslang、xterm.js 等）的许可证与使用边界见
[THIRD_PARTY.md](THIRD_PARTY.md) 与 [NOTICE](NOTICE)。Windows 桌面包内置的 Icarus Verilog 二进制遵循
GPL-2.0（文本与源码获取说明见 `licenses/`）。
