# WaveBridge 查看器收尾 · 测试报告（`web/_dev/TEST_REPORT.md`）

> 任务：`task-7`（前端收尾、查漏、修 UI bug、补 e2e 证据）。基线 `f17ed22`；工作目录 `D:\dsh\verilog仿真器`。
> 写入范围：`web/**`（含 `web/_dev/**`）与 `docs/03-viewer.md`；未修改 `src/`、`tests/`、`README.md`、`examples/`、`docs/` 其它文件。
> 本报告所有数字来自最后一次完整运行（`web/_dev/e2e_full_report.json`，2026-12-22 11:58:41，耗时 151.0s）。
>
> **v0.2 更新（2026-12-22 下午，task-9 / viewer3）**：查看器已改为桌面软件式布局（层级左上 · 源码右上 · 波形底部整宽 + 两条可拖拽分隔条 + 双击层级实例打开模块定义源码）。§1–§8 保留为 v0.1 三栏布局的历史记录；**最新结果见 §9「新布局 v0.2」**：`tests/e2e_viewer.py` 98/98、`web/_dev/e2e_full.py` 475/475（0 skip），`web/_dev/e2e_full_report.json` 与 `web/_dev/screenshots/` 已按新布局刷新。

## 1. 环境

| 项 | 值 |
|---|---|
| OS | Windows（PowerShell），工作目录 `D:\dsh\verilog仿真器` |
| Python | 3.14（`C:\Python314\python.exe`），已装 `playwright`；`PYTHONPATH=src` 使用仓库内 `wavebridge` |
| 浏览器 | 系统 Chrome `C:\Program Files\Google\Chrome\Application\chrome.exe`，Playwright 无头启动，`--disable-gpu` |
| 视口 | 主流程 1600×960；窄屏 1440×900 / 1280×800 / 1024×768；错误屏 1440×900；mock 1440×900 |
| 语言/区域 | `locale="zh-CN"`；`--force-device-scale-factor=1`（dpr=1） |
| 被测后端 | 真实 `wavebridge view`：8765 counter、8766 sv_features、8767 xz_demo、8768 uvm_hello(pass)、8770 uvm_hello(inject-bug, FAIL)；另用 8769 mock 做对照；GTKWave 克隆测试在随机空闲端口起临时 `wavebridge view` |
| 证据 | `web/_dev/e2e_full_report.json`（422 条明细：suite/name/ok/detail）、`web/_dev/screenshots/*.png`（28 张） |

## 2. 后端启动方式（可复现）

```powershell
cd D:\dsh\verilog仿真器
$env:PYTHONPATH='D:\dsh\verilog仿真器\src'
# 真实示例 run（只读打开；不要在这些目录里触发 /api/gtkwave 写文件）
python -m wavebridge view examples/counter/runs/demo     --port 8765 --no-browser
python -m wavebridge view examples/sv_features/runs/demo --port 8766 --no-browser
python -m wavebridge view examples/xz_demo/runs/demo     --port 8767 --no-browser
python -m wavebridge view examples/uvm_hello/runs/wb-uvm-test --port 8768 --no-browser
# 失败 run（UVM_ERROR 22，供 fail 套件用）
python -m wavebridge view examples/uvm_hello/runs/20261222-uvm-hello-inject-bug --port 8770 --no-browser
# 可选：mock
python web/mock/server.py --port 8769
```

各后端事实（`GET /api/session` / `/api/signals` / `/api/log` 探测）：

| 端口 | project / run_id | status | signals | 时间范围 | 源码 | 日志 | UVM |
|---|---|---|---|---|---|---|---|
| 8765 | counter / demo | passed | 39（brief 里写 40，实际 39：`/api/session.wave.signal_count=39`、`/api/signals.count=39`） | 0..171000 ticks，1 ps | `rtl/counter.v`、`tb/tb.v` | 13 行 | 否 |
| 8766 | sv_features / demo | passed | 55 | 0..305000 ticks，1 ps | `rtl/sv_pkg.sv`、`rtl/stream_if.sv`、`rtl/stream_proc.sv`、`tb/tb.sv` | 39 行 | 否 |
| 8767 | xz_demo / demo | passed | 9 | 0..122000 ticks，1 ps | `tb.sv` | 11 行 | 否 |
| 8768 | uvm_hello / wb-uvm-test | passed | 85 | 0..237000 ticks，1 ps | `rtl/counter_dut.sv`、`tb/counter_if.sv`、`tb/uvm_hello_pkg.sv`、`tb/tb_top.sv` | 80 行 | 是：E0 F0 W2 I14，`counter_smoke_test`，UVM PASS |
| 8770 | uvm_hello / 20261222-uvm-hello-inject-bug | failed（exit 0，UVM_ERROR=22） | 85 | 0..237000 ticks | 同上 | 102 行 | 是：E22 F0 W2 I13，`counter_smoke_test`，UVM FAIL |
| 8769(mock) | counter / 20261222-110000-counter | passed | 38 | 0..240（无 timescale 字段） | `rtl/counter.sv`、`tb/tb_counter.sv` | 46 行 | 否 |

> 8765–8768 为 lead 启动、本任务复用；8770 由本任务在收尾期间启动（结束前未停，留给 lead 统一清理，或在最终回报中说明）。`index_engine` 在 4 个真实 run 上均为 `pyslang`；mock 的 `/api/session` 无 `index_engine`（界面显示 `index: —`）。

## 3. 自动化测试

### 3.1 `web/_dev/e2e_full.py`（本轮新增，完整交互套件）

```powershell
$env:PYTHONIOENCODING='utf-8'
python web/_dev/e2e_full.py                      # 全量 5 套件（422 项）
python web/_dev/e2e_full.py --suite counter --no-auto     # 只跑 counter（默认 http://127.0.0.1:8765/）
python web/_dev/e2e_full.py --suite sv,xz --no-auto       # 8766 / 8767
python web/_dev/e2e_full.py --suite uvm,fail --no-auto    # 8768 / 8770
python web/_dev/e2e_full.py --url http://127.0.0.1:8765/ --suite counter --no-auto   # 自定义 counter 地址
# 可选：--sv-url/--xz-url/--uvm-url/--fail-url、--shots DIR、--report FILE、--headed
```

- 退出码 0 = 全部执行到的检查通过；未连上的其它套件记为 SKIP（本次 `skipped: []`，`--no-auto` 时显式套件不可达也记 SKIP 并在末尾列出）。
- 每个 check 记录 `{suite, name, ok, detail}` 到 `web/_dev/e2e_full_report.json`；控制台打印 `PASS/FAIL` 与汇总。
- 脚本只读访问真实后端；唯一写操作是：① 自己创建并清理 `web/_dev/_runs/counter-gtkw/`（复制 counter run 的 `run.json/sim.log/wave.vcd`，用于真实 `POST /api/gtkwave {launch:false}`，测试后删除副本里的 `wave.vcd`、保留生成的 `wave.gtkw` 作证据）；② 失败注入用 Playwright `page.route` 在浏览器侧伪造 500/413，不触碰服务端；③ 不启动 GTKWave GUI。
- Playwright 的 `drag_to` 对 HTML5 DnD 支持有限，DnD 用例统一用 `page.evaluate` 构造 `DataTransfer` + `DragEvent('dragstart'/'dragenter'/'dragover'/'drop'/'dragend')`，并读取 `dataTransfer.types/getData` 校验 MIME 与 payload 结构。

**最后一次全量结果（`web/_dev/e2e_full_report.json`，2026-12-22 11:58:41，151.0s）：**

| 套件 | 目标 | 通过 / 总数 | 失败 |
|---|---|---|---|
| counter | 8765 counter/demo | **312 / 312** | 0 |
| sv | 8766 sv_features/demo | **26 / 26** | 0 |
| xz | 8767 xz_demo/demo | **22 / 22** | 0 |
| uvm | 8768 uvm_hello/wb-uvm-test（PASS） | **28 / 28** | 0 |
| fail | 8770 uvm_hello/inject-bug（FAIL） | **34 / 34** | 0 |
| **合计** | | **422 / 422** | **0** |

检查项（按套件分组；编号与报告中的 name 前缀一致）：

- **counter（312）**：`A01–A20` 启动/元信息/空态/源码渲染/语法高亮 → `B01–B39` HTML5 拖放（多实例 `q`/`clk`/`rst_n`/`en` 候选菜单、键盘 ↑↓/Enter/Esc、鼠标点选、落到已有波形行、树→波形、源码→树、单目标 `wrap` 直加、0 目标 warn、纯文本/JSON 回退、未知路径、param/instance 不可拖、清空）与 `tb.load_value` 逗号短 id 回归（`B29a/B29b`）→ `C01–C11` 行重排 DnD（MIME/payload、drop-before/after 指示、首行→尾、尾行→首、自拖 no-op、无残留、刷新后顺序与值保留）→ `D01–D32` 游标/HEX/BIN/DEC/SIGNED/ASCII、1-bit 与未知值格式、行内覆盖五态循环、覆盖在全局切换下保留、右键菜单重置、右键/画布/标尺菜单与键盘、util.js 格式化单位（ASCII/补码/未知/xz/游标字面量/1÷Δ/nice ticks）→ `E01–E12` 眼睛隐藏/显示、行删除、选中+Del、清空后空态、建议芯片 → `F01–F33` Fit/缩放按钮/滚轮锚点/拖拽平移/边界夹取/F 键/双击 Fit、单击游标、Shift+单击副游标、Δ=40000 ps、1/Δ=25 MHz、Δ 带像素、sb-delta-clear、←→ 与 Shift=10 ticks、hover tip → `G01–G28` 页签、语法大类（字符串/系统任务/注释/关键字）、token 点击链接（已加→行 linked；未加→树定位+提示）、双击/ Ctrl+点击（多实例全加）、行→源码（`q_next`→counter.v:21）、树→源码（counter.v:16）、无源码警告、复制路径（clipboard 权限）→ `H01–H23` 树搜索/高亮/空态/清除/展开折叠全部/单 scope 折叠/`+` 整 scope（含键盘 focus 可见）/双击/Ctrl+Enter/Enter/搜索 Enter → `I01–I19` 日志抽屉开/关/×/scrim/Esc/L/刷新/grep/高亮/空态/仅错误/计数 → `J01–J07` 帮助弹窗、遮罩、`?`、`/` → `K01–K09` GTKWave 按钮（请求体 `{ids,launch:true}` 桩验证、无进程启动；真实 `.gtkw` 生成、内容、dumpfile 指向副本、原 demo 目录 SHA-256 前后一致）→ `L01–L21` localStorage key/内容/刷新恢复（行/隐藏/行内进制/全局进制/缩放/双游标/Δ）、`?signals=` 优先与未知项跳过、`?file=&line=`（精确、`rtl/counter.v:28`、basename `tb.v`、token 闪烁约 1.5s 后消退）、清 localStorage 后空态与刷新仍空 → `M01–M04b` 长值/长名截断、39 行全加后纵向滚动与 sticky canvas 命中一致、1600/1440/1280/1024 四档布局溢出指标与截图 → `N01` 主页面零 console 错误 → `O01–O11` 注入 500/413：ERR 行、toast、tooltip、点击 ERR 重试恢复、too_many_changes 文案、仅有预期的资源 5xx/413 console 记录 → `P01–P04` 后端不可达 → 错误屏 → 重试恢复 → `Q01–Q03` `prefers-reduced-motion`。
- **sv（26）**：`S01–S24` 4 个 SV 页签、`stream_proc.sv` 84 token（20 port/64 signal，全可拖）、SV 关键字/类型高亮、嵌套 scope（`tb.dut.s`/`tb.sif`）、树搜索 `s.data`、`+` 整 interface scope（10/10）、`tb.dut.work` 20-bit 值（`20'h24f0f` / DEC 151311 / BIN 字面量）、2-bit `2'h3`、光标在 150000 的值与 API 一致、行/树→源码（`stream_proc.sv`）、日志 39 行、源码 token 拖入、零 console/pageerror。
- **xz（22）**：`X01–X20` 9 信号、`+` 根 scope 全加、t≈5000 的 4 态：HEX `8'hzz/8'hxx/x/2'hx`、`.is-unknown` 计数、BIN 原样位、DEC/SIGNED/ASCII 的 x/z 表现、t≈62000 已知窗口、红色 X / 橙色 Z hatch 像素计数、hover tip `(x/z)`、行→tb.sv 声明、清空空态、零 console/pageerror。
- **uvm（28）**：`U01–U25` 顶栏 PASS + `UVM E0 · F0 · W2`、通过 run 不自动开抽屉、85 信号、搜索过滤+双击加 `tb_top.dut.q`、值对照 API（q=0c，inc=09）、日志 80 行、摘要卡 E0/F0/W2/I14、test 名、`UVM PASS`、无 summary 缺失提示、零 error 行、仅错误=5 行（2 warning + 3 计数）、零计数行不标红/黄、warning 行 3（2 事件+非零计数）、grep（MISMATCH 命中 2 条 INFO 的 “0 mismatches”；无匹配空态；`counter_smoke_test` 高亮）、Esc Esc、`uvm_hello_pkg.sv` 语法高亮（0 token 的已知索引限制，元信息提示「无可联动 token」）、`tb_top.sv` 7 token 且点击链接、行→`counter_dut.sv:14` 闪烁 → 零 console/pageerror。
- **fail（34）**：`F01–F30` FAIL 徽标 + `UVM E22 · F0 · W2`、失败 run 自动开抽屉且 102 行已加载、红点、摘要卡 E22/F0/W2/I13、`UVM FAIL`、错误/警告着色（23 error 行含非零 `UVM_ERROR : 22` 计数，3 warn）、首条错误为 `UVM_ERROR … MISMATCH` 且颜色为浅红字 `rgb(255,154,163)` + 红底 `rgba(255,93,108,0.07)`、`UVM_FATAL : 0` 不标红、打开滚到底、仅错误=27 行（22 事件+2 warning+3 计数）、与 grep 叠加（MISMATCH→22 行，`MISMATCH #7:`→1 行，无匹配空态与 `显示 0 / 102 行`）、Esc 先清 grep、刷新保持过滤、取消仅错误恢复 102 行、× / L 重开、失败 run 波形仍可用、行→`counter_dut.sv:14`、零 console/pageerror。

### 3.2 既有测试（未改动，仅重跑确认）

```powershell
python tests/e2e_viewer.py --url http://127.0.0.1:8765/ --shots web/_dev/screenshots/_baseline
```

- 修复前（读代码 + 首次重跑基线）：**29 / 29 PASS**；修复后再次重跑：**29 / 29 PASS**（`--shots` 指到 `web/_dev/screenshots/_baseline`，未覆盖 `docs/screenshots/`；该临时目录已删除）。
- `python tests/screenshot_sv.py` / `screenshot_xz.py` / `screenshot_uvm.py` 未重跑（其 `--shots` 固定为 `docs/screenshots/`，属 lead 范围；内容与本轮无冲突，未修改）。
- `tools/sync_web_assets.py --check`：本任务最后修改 `web/index.html` 后曾报仅 `index.html` 不同步；lead 已执行 `python tools/sync_web_assets.py`，之后 `--check` 通过（本任务未再改 `web/` 运行时代码）。

### 3.3 手工/探测性验证（非 e2e_full 的一部分）

- 用一次性脚本测过 `dpr=1.5` 下 Canvas 背板尺寸（`canvas.width = round(plotW*1.5)`，绘制内容左右半区均有像素、无 console 错误）；未纳入正式断言（见 §7 限制）。
- mock 冒烟（8769）：启动 → project/run/status、2 个页签、47 token、32 个树信号、加 `tb.clk` + `tb.dut_q` 得到 `['0', "8'h00"]`、日志抽屉 46 行、非 UVM 摘要；零 console 错误；截图 `screenshots/30-mock-fixture-1440x900.png`。
- GTKWave：`POST /api/gtkwave {ids, launch:false}` 针对 `web/_dev/_runs/counter-gtkw/` 副本返回 `{"ok":true,"gtkw":"wave.gtkw","launched":false,"message":"已生成 wave.gtkw",...}`；生成文件含 `[dumpfile] <副本>/wave.vcd`、`[timestart] 0`、`@28`、`tb.clk`、`tb.dut.q`；全程未启动 GTKWave GUI（`tasklist` 无 gtkwave）。
- 早期（11:21）曾对 8765/demo 的 `/api/gtkwave` 做参数探测，在 `examples/counter/runs/demo/` 留下了 `wave.gtkw`；之后已由 lead/qa 清理（当前 demo 目录只有 `run.json/sim.log/sim.vvp/wave.vcd`，gate 通过）。此后所有 GTKWave 写测试都改在副本目录进行。

## 4. 截图证据（`web/_dev/screenshots/`，28 张）

| 文件 | 内容 |
|---|---|
| `00-counter-empty-1600x960.png` | counter 首次打开空态：源码 + 层次 + 空态引导/建议芯片 |
| `01-counter-candidate-menu-1600x960.png` | 源码 `q` 多实例拖放后的候选菜单（tb.dut.q / tb.u_small.q） |
| `02-counter-zoomed-1600x960.png` | 放大后的总线/单 bit 波形 |
| `03-counter-cursors-delta-1600x960.png` | 主/副游标 + Δ 带 + 状态条 `40000 ps / 25 MHz` |
| `04-counter-waveform-1600x960.png` | 常规波形（hover tip 已隐藏） |
| `05-counter-source-linked-1600x960.png` | 点击 `q_next` 行 → counter.v:21 行高亮 + token 闪烁 |
| `06-counter-tree-search-1600x960.png` | 树搜索 `wrap`（6 行 + `<mark>` 高亮 + `6 / 39`） |
| `07-counter-tree-scope-added-1600x960.png` | `+` 添加 `tb.check` 整 scope 后 |
| `08-counter-log-drawer-1600x960.png` | 非 UVM 日志抽屉（13 行，运行通过） |
| `09-counter-help-1600x960.png` | 快捷键/操作帮助弹窗 |
| `10-counter-reloaded-1600x960.png` | 刷新后行/隐藏/行内进制/全局 BIN/缩放/双游标恢复 |
| `11-counter-empty-again-1600x960.png` | 清 localStorage 后回到空态 |
| `12-counter-allrows-1600x960.png` | 全部 39 信号加入：滚动 + 长名/长值截断 |
| `13-final-counter-1600x960.png` | 1600×960 终态（14 行） |
| `14-narrow-counter-1440x900.png` / `15-narrow-counter-1280x800.png` / `16-narrow-counter-1024x768.png` | 三档窄屏（三栏可用、无溢出/重叠；1024 下层次头不再裁切） |
| `17-counter-error-row-1600x960.png` | 注入 500 后的 ERR 行 + 错误 toast |
| `18-error-screen-1440x900.png` | 后端不可达时的错误屏 |
| `20-sv-features-1600x960.png` | sv_features：20-bit `work`、接口/结构层次、X/Z 无关的总线值 |
| `21-xz-4state-1600x960.png` / `22-xz-binary-zoom-1600x960.png` | xz_demo 4 态 hex 与放大后的 BIN |
| `23-uvm-waveform-1600x960.png` / `24-uvm-pass-drawer-1600x960.png` | UVM pass run 波形与摘要卡 E0/F0/W2/I14 + UVM PASS |
| `25-uvm-fail-drawer-1600x960.png` / `26-uvm-fail-errors-only-1600x960.png` / `27-uvm-fail-waveform-1600x960.png` | FAIL run：E22/F0/W2/I13 + UVM FAIL、错误高亮；仅错误/警告；失败 run 波形 |
| `30-mock-fixture-1440x900.png` | mock 服务 fixture 冒烟 |

`docs/screenshots/01–16` 为 lead 验收时的标准截图（本任务未修改，亦未用 `--shots` 覆盖）。

## 5. 已修复问题

全部位于 `web/`（未改 `src/`）。按「现象 → 根因 → 修复 → 验证」列出；行号为修改后的大致位置。

| # | 文件 | 现象（修复前） | 根因与修复 | 验证 |
|---|---|---|---|---|
| 1 | `web/app.js` `handleDropPayload` | 把源码多实例 token（如 `q`）拖到波形区，直接把 `tb.dut.q` 和 `tb.u_small.q` **全部加入**，从不弹候选菜单；与 CONTRACT §5「多个 target 弹候选选择」不符 | payload 的 `ids` 有 2 个时没有单选分支判断。现改为：`sigs.length > 1` 时在落点 `(clientX, clientY)` 调 `showCandidateMenu`，选中后只加 1 个；`Ctrl+点击`（`addFromToken` 的 `modifier` 路径）仍一次性全加 | B02–B14（拖 `q` 弹 2 项、↑↓/Enter/鼠标选择各加 1 个）、B18–B20、G13–G14；counter 重跑后 312/312 |
| 2 | `web/app.js` `setupDropZones` | 把源码 token（或多实例 token）拖到**已有波形行**上没有任何反应（不添加、不弹菜单），同时 `dragover` 也不给「可放下」的反馈 | 面板级 dragenter/dragover/drop 里有 `if (ev.target.closest('.wave-row')) return;` 的早退（本意是避开行重排）。行重排已由 `isRowReorderDrag`（检查 `application/x-wavebridge-row`）区分，故删除这三处早退；行重排仍由 `wave.js` 在 `#wave-labels` 上 `stopPropagation` 处理 | B21–B22（拖到行上 → 弹候选 → 加 `tb.dut.rst_n`）、C02–C09（行重排不受影响、无信号添加 toast） |
| 3 | `web/src/tree.js` 构造函数 | 层次树 scope 行的 `+`（「添加该 scope 下全部信号」）按钮完全无效，点击无任何反应 | `SignalTree` 构造函数解构参数里没有 `onAddMany`，也没存 `this.onAddMany`；`app.js` 传了但被丢弃，按钮回调 `this.onAddMany && ...` 永远短路。现改为解构并 `this.onAddMany = onAddMany \|\| (() => {})` | H16–H18（`tb.check` 2 个）、S12（`tb.sif` 10 个）、X05（根 scope 9 个） |
| 4 | `web/src/wave.js` `setGlobalRadix` | 切全局进制（HEX→BIN/DEC…）后，波形值文本变了，但每行的行内进制小按钮仍显示旧进制、tooltip 也旧；行内覆盖按钮与实际值不一致 | `setGlobalRadix` 只 `updateValues()`，没重建标签列（行内按钮文本来自 `_buildRowEl` 时的 `effectiveRadix`）。现切全局进制时 `renderLabels()` 重绘标签列（保留行内覆盖） | D09、D17–D19；D22 重置后读 `DEC` |
| 5 | `web/src/wave.js` 标签列 click | 加载失败（500/413）的行显示 `ERR`，tooltip 写着「点击重试」，但点 `ERR` 值无反应；实际只认不存在的 `.row-retry` 按钮 | 行内 click 处理只识别 `.row-del/.row-eye/.row-radix/.row-retry`，没有 `row-val.is-error` 分支。现补上：`ev.target.closest('.row-val.is-error')` → `loadSeriesForRows([row], true)`（`renderLabels` 重建行的正常点击仍跳源码） | O01–O09（500 与 413 注入、点 ERR 重试恢复） |
| 6 | `web/app.js` 日志抽屉（3 处小 bug） | (a) 请求进行中改 grep/切「仅错误」时，新一轮 `fetchLog` 被 `if (logState.loading) return` 吞掉，抽屉最终显示的是**旧过滤条件**的结果；(b) 焦点在 grep 里按 `Esc` 只 `stopPropagation`，抽屉不关也不清空（要先把 grep 清空再点外面）；(c) UVM 汇总行 `UVM_ERROR : 0`、`UVM_FATAL : 0` 被标成红色错误行（干净 run 也显示红色「错误」） | (a) 增加 `logState.queued`：loading 中置位，`finally` 里若置位则立刻用最新条件重取；(b) grep 的 Esc：输入非空 → 清空并重取全量（抽屉保持打开）；输入为空 → `closeLog()`；(c) 新增 `ZERO_COUNTER_RE` / `logLineClass()`：`UVM_(ERROR\|FATAL\|WARNING) : 0` 保持中性类，非零计数与真实事件行才着色 | U15–U18b（5 行 errors-only：2 个真 warning、3 个零计数；零计数无 `.is-error/.is-warn`）、I08–I11、F13、F24 |
| 7 | `web/src/wave.js` `loadSeriesForRows` | counter demo 的 `tb.load_value`（8-bit）加入后行值永远 `ERR`，提示「后端未返回该信号的波形数据」；批量请求全部信号时唯独它缺失 | 该信号 VCD 短 id 是 `","`。`/api/wave/changes?ids=...,','...` 用逗号分隔，`ids=` 里的 `,` 被服务端拆成空串而丢弃（`resolve_many([''])` → 空），响应里没有该 key。前端改为：对含 `,`/空白的 id，用**信号 path**（`tb.load_value`）作为请求 token（后端 `resolve_many` 支持 path；响应仍以规范 id `,` 为键），413 的逐信号重试同样走 `tokenFor(id)` | B29a/B29b（`tb.load_value` = `8'h00` → t=101000 时 `8'hfe`）、M03b（39 行全部有值） |
| 8 | `web/style.css` `.toast-host` / `.toast` | toast（如「已添加 …」）浮在 60px 处，正好盖住波形工具条的 Fit / 放大 / 清空按钮，且 `.toast` 是 `pointer-events:auto`：连续操作时点击被 toast 拦截（e2e 里 Playwright 报 `.toast-x` intercepts pointer events） | `.toast-host` 下移到 `top:106px`（顶栏 52 + 面板头 40 之下，仅轻压面板右上角空白）；`.toast` 本体 `pointer-events:none`，仅 `.toast-x` 关闭按钮恢复 `auto` —— toast 不再吞任何点击 | C05、E/F 段与全量 counter 312/312（修复前该点超时） |
| 9 | `web/style.css` `@media (max-width:1120px)` | 1024×768 下层次面板头（196px 列）内容溢出：`展开/折叠` 按钮被面板右缘裁掉 ~17px（`scrollWidth 211 > clientWidth 194`） | 该断点下隐藏层次头里的 `count-pill`（标题已含「层次」，树内 scope 有计数；tooltip 仍在）、收紧 padding/gap。修复后 `treeHead sw/cw=194/194`，`toolsRight=481 ≤ panelRight=487` | M 1024×768 的 tree header 检查 + `16-narrow-counter-1024x768.png` |
| 10 | `web/style.css` `.tree-scope-actions` | scope 的 `+` 只在 `:hover` 时显示，键盘用户 Tab 到 scope 行后看不到/点不到加号（可访问性退化） | 增加 `:focus-within` 与 hover 同样显示 `+`、隐藏 count | H16a/H16b（focus 后 `.tree-mini` 可见） |
| 11 | `web/app.js` 树 `onSelect` | 点击没有源码位置的树信号（如 `tb.check.expected`）时什么也不发生，用户不知道原因 | 之前 `if (sig.src) jumpToSource(sig)` 静默跳过；现统一 `jumpToSource(sig)`，无 `src` 时给 warn toast「没有源码位置…」且不切换文件 | G26 |
| 12 | `web/index.html` 日志抽屉 | 首屏加载时日志抽屉有一段约 0.22s 的「从右侧滑入再消失」动画残影（初始没有 `hidden`，仅靠 CSS `transform: translateX(100%)` 藏在屏幕外） | `<aside id="log-drawer" … hidden>` 初始即隐藏；打开时 `openLog()` 先 `hidden=false` 再 rAF 加 `.is-open`，关闭动画结束后再 `hidden=true`（逻辑本就兼容） | U03 / I01 / F03 等（通过 run 不自动开、失败 run 自动开并有动画） |

另外两处「非 bug 但影响测试/体验」的调整：
- `web/_dev/e2e_full.py` 中与真实数据不符的断言已按 API 实测值修正（例如 1ps timescale 下 Δ 显示 `40000 ps` 而非 `40 ns`、`2'h3` 字面量、xz 在 t=62000 的值、UVM 用例改为对照 `/api/wave/value` 与后端日志行），没有为了让测试变绿而改产品行为。
- `web/src/ui.js` 右键菜单 `ArrowDown/ArrowUp/Enter` 的 keydown 加了 `stopPropagation`（与候选菜单一致，避免按键泄漏到页面级快捷键，例如在右键菜单按 Enter 时同时触发其他 `Enter` 逻辑）。

## 6. 与 mock / 真实后端的差异

| 维度 | 真实后端（8765–8768/8770） | mock 服务（8769，`web/mock/`） |
|---|---|---|
| run 身份 | counter/demo（`run_id=demo`）、uvm_hello/wb-uvm-test 等 | counter / `20261222-110000-counter` |
| 信号 | 39 个（counter），路径 `tb.dut.q`、`tb.u_small.q`、`tb.load_value`… | 38 个，路径 `tb.clk`、`tb.dut_q`、`tb.dut_b_q`、`tb.load_data`…（扁平，无 `dut.*` 子 scope 的深度） |
| 时间范围 | 0..171000 ticks（1 ps） | 0..240（无 timescale 对象/`index_engine` 字段；界面显示 `index: —`、timescale `—`） |
| 源码 | `rtl/counter.v`（39 token：29 port + 10 signal）、`tb/tb.v`（92 token） | `rtl/counter.sv`（47 token）、`tb/tb_counter.sv` |
| 日志 | 13 行，非 UVM | 46 行，非 UVM |
| 多实例联动 | `q`/`clk`/`rst_n`/`en` 等 → 2 个实例（tb.dut / tb.u_small） | fixture 中同名信号多为唯一的扁平路径（候选菜单场景用真实后端验证） |
| 短 id 含逗号 | 有（`tb.load_value` 的 id 是 `,`） | 未验证；因前端按 id 是否含逗号自动改 path，理论上同样适用 |
| 用途 | e2e_full 全部断言、截图 | 无仿真产物时手工调 UI；本轮只做冒烟（`30-mock-fixture-1440x900.png`） |

> e2e_full 的断言绑定真实数据（信号数、值、行号、日志行数、UVM 计数），**不适用于 mock**；mock 仅做页面能启动/能加信号/能看日志的冒烟。

## 7. 已知限制与未解问题

1. **`tb.load_value` 短 id 逗号**：前端已按 path 请求规避，后端 `ids` 的逗号分隔语义未变（属 `src/`，未改）。若其它 API 消费方（MCP、脚本、`/api/wave/sample` 的 body ids 不会拆，GET 类才会）直接用裸 id 拼 GET 查询仍会踩坑；建议后端后续把 `ids` 改为可重复参数或 JSON。已同步 lead。
2. **`too_many_changes`（413）无法在界面内真正恢复**：错误行可点击重试，但重试仍请求同一个全范围窗口，若服务端上限不变会再次 413。可行路径是调大 `max` 或后续做「按可视窗口增量获取」；本轮未实现窗口按需加载（与 `docs/CONTRACT.md` 的 `max` 语义一致，属于已知设计取舍）。
3. **`uvm_hello_pkg.sv` 0 token**：class/package 体内声明未被 `indexer` 覆盖（后端限制）；UI 正确显示「无可联动 token」，不影响语法高亮与阅读；`tb_top.sv`/`counter_dut.sv`/`stream_proc.sv` 等 module 内联动正常。已告知 lead，未改 `src/`。
4. **HiDPI（dpr≠1）**：只做了 `dpr=1.5` 的探测（画布背板正确、内容居中、无报错），未把「Canvas CSS 宽度 = plotWidth」显式写死，dpr≠1 时存在亚像素宽度差；未在 Retina/macOS 实机验证。Safari/Firefox/触屏未测。
5. **`docs/CONTRACT.md` 旧文案**：帮助里把 Fit 写成 `F` 键（与实现一致），而状态条/按钮 tooltip 均为「Fit」；`docs/CONTRACT.md` §4 的 `getValues/sample/stats` 前端未用（本地二分），`/api/wave/edges`、`/api/reload`、`/api/doctor` 等新端点也未接入查看器。
6. **运行时代码与 `web_assets` 同步**：`web/` 是源，`src/wavebridge/web_assets/` 是构建副本；本任务最后一次改 `web/index.html` 后由 lead 执行了 `tools/sync_web_assets.py`。后续若再改 `web/`，请重跑并 `--check`。
7. **`examples/counter/runs/demo/wave.gtkw`**：早期探测遗留、已清理；当前 8765 服务若再次收到 `launch:true` 的 POST 仍会在 demo 目录生成 `wave.gtkw`（服务端行为），所以验收期间不要点「GTKWave」按钮；GTKWave GUI 的真实启动留给 lead 验证（本任务全程未启动任何 GTKWave 进程）。
8. **8770 进程**：为本报告 fail 套件启动的 `wavebridge view .../20261222-uvm-hello-inject-bug --port 8770` 在收尾时保留，供 QA/最终截图复用；由 lead 统一清理（或使用 `Get-CimInstance Win32_Process` 按命令行 8770 定位后停止）。
9. **`tests/e2e_report.json`**：`tests/e2e_viewer.py` 每次运行都会重写它（属 `tests/`，本任务未改其内容，但重跑会更新其中 `console_errors` 等；当前文件是 lead/最近一次运行结果）。

## 8. 交付物清单

- `web/_dev/e2e_full.py` — 完整交互 e2e（2085 行，5 套件 422 项，可重复运行）。
- `web/_dev/e2e_full_report.json` — 最后一次全量运行明细（422/422）。
- `web/_dev/TEST_REPORT.md` — 本文件。
- `web/_dev/screenshots/*.png` — 28 张证据截图。
- `web/_dev/_runs/counter-gtkw/{run.json,sim.log,wave.gtkw}` — 真实 `.gtkw` 生成的克隆 run 副本（`wave.vcd` 已删；保留作证据，可随时删）。
- `docs/03-viewer.md` — 查看器正式文档（244 行）。
- 修改的运行时代码：`web/app.js`、`web/index.html`、`web/style.css`、`web/src/wave.js`、`web/src/tree.js`、`web/src/ui.js`（全部在 `web/` 写入范围内）。

---

## 9. 新布局 v0.2（2026-12-22，task-9 / viewer3）

> 基线：本文 §1–§8 记录的是 v0.1 三栏布局（`task-7`，422 项）。v0.2 按用户新要求把查看器改成桌面软件式布局：
> **层级左上 · 源码右上 · 波形底部整宽**，两条可拖拽分隔条，层级节点来自 `/api/hierarchy`，**双击实例打开模块定义源码**。本节记录 v0.2 的改动、修复、测试与结果；正式文档见 [`docs/03-viewer.md`](../docs/03-viewer.md) §3。

### 9.1 改了什么

| 文件 | 改动 |
|---|---|
| `web/src/hierarchy.js`（新） | 设计层级树 `HierarchyTree`：实例（`def`/`module`/`signals` 总数）→ 合成 VCD scope（`tb.check`、`tb.dut.s`、`uvm_pkg`、`tb_top.unnamedblk1` 等，挂最近祖先实例，无祖先则顶层）→ 信号叶；`/api/hierarchy` 失败时回退用 `/api/signals` scope 推导；搜索（path/module/scope/信号名，自动展开、`<mark>`、空态、`x / 40 信号`）、展开/折叠全部、`+` 整子树、双击信号添加、拖拽信号（沿用旧 payload）、单击跳源码、`flashPaths` 同时高亮所属实例（`.is-linked`）、双击实例/模块徽标打开模块定义（`source.reveal({file,line,col,endCol})`）。旧 `src/tree.js` 保留但 `app.js` 不再引用。 |
| `web/src/layout.js`（新） | 两条分隔条的拖拽/键盘/双击复位、最小尺寸夹取、`wavebridge.layout.v1` 持久化、`ResizeObserver`/`resize`，并在拖动后 `wave._updatePlotHeight()` + `wave.scheduleDraw()`。 |
| `web/index.html` | 工作台重排：`#tree-panel`（左上）→ `#split-tree`（`role=separator`、`aria-orientation=vertical`、`tabindex=0`）→ `#source-panel`（右上）→ `#split-main`（horizontal）→ `#wave-panel`（整宽底部）；层级标题改「层级」，搜索 placeholder「搜索实例 / 模块 / 信号…」，空态/帮助文案更新（指向左上方层级 / 右上方源码、双击实例、分隔条快捷键）。`#wave-panel` 内部 ID/结构未动。 |
| `web/style.css` | `.workbench` 改 3×3 Grid（`--tree-w`/`--top-h`/`--split` 变量）；`.splitter` 7px、悬停/聚焦/拖动高亮、`col-resize`/`row-resize`、全页 resize 光标；层级实例/模块徽标/`scope` 标签/已添加绿点/选中/联动高亮样式；`.code-view` 去 `min-width:max-content` 改 `min-width:100%`；`.tok-range` 模块名闪烁；`≤1000px` 降级最小尺寸（不再隐藏层级）、`≤640px` 高降级；`.app` 去掉 `min-width:980px`。 |
| `web/app.js` | `api.getSignals` + `api.getHierarchy` 并行（`allSettled`）；`setupLayout`；`new HierarchyTree` + `onOpenSource/onNotice/onJump`；`__wavebridge.app.layout` 暴露；`?desktop=1` / `window.pywebview` → `<html>/<body>.desktop`。 |
| `web/src/api.js` | 新增 `getHierarchy()` → `GET /api/hierarchy`。 |
| `web/src/source.js` | `_applyActiveLine` 在没有 token 覆盖 `col..endCol` 时用 `_wrapRangeFlash` 把纯文本区间包成 `.tok-range` 并闪烁（模块名 `counter` 不是 signal token）；下一次 reveal 自动还原。`?file=&line=` 行为不变。 |
| `tests/e2e_viewer.py` | 重写为新布局冒烟：**98 项**（boot/布局/层级实例/双击打开/模块闪烁/点击选中/箭头/Enter/信号拖拽与双击/添加绿点/值/canvas/缩放/游标/Δ/行→源码与 token 闪烁/源码 token 点击→行+所属实例/层级搜索（信号名、module、path、空态、Enter、Esc）/折叠展开/VCD scope 无源码 warn/分隔条拖动+canvas 重绘+行对齐/持久化/双击复位/键盘/最小值夹取/日志/帮助/刷新恢复（行+布局）/UVM 布局与合成 scope/回退 404/`?desktop=1`/console 0 error）。截图：`docs/screenshots/20-layout-counter.png`、`21-layout-uvm.png`、`22-layout-uvm-log.png`，并覆盖 `01`–`09`。 |
| `web/_dev/e2e_full.py` | 最小适配：`layout_metrics` 增加 `wb/splitV/splitH/ruler/canvasH/canvasW/scrollH/firstRowTop/hitFirst/hitLast/treeW/topH/colhW` 等字段；A06/A07/A08、H02/H05/H06/H12/H14/H15、S09、M 段断言按新布局重写；新增 **R 段（R00–R21，36 项）**：新布局几何、`/api/hierarchy` 实例/模块/总数、双击实例打开 `rtl/counter.v:7` + 模块名闪烁短暂、模块徽标点击、单击只选中、箭头/Enter 切换、token 点击→所属实例高亮、module/path 搜索、两条分隔条拖动（`264→+84px`；上排 `→-68px`）、`wavebridge.layout.v1` 与视图 key 分离、拖动后 canvas 高度/宽度/顶边/标尺/标签列/首末行命中/非空、reload 持久化+重绘、双击复位、键盘 ±16/±24px、ARIA/cursor、拖到极值的最小尺寸夹取（层级 200 / 源码 360 / 上排 150 / 波形 180）与复位；M 段新增 `900×700` 档并断言新布局几何、`canvasH == scrollH`、`canvas.top == ruler.top+44 == labels.top+44`、首行对齐、标尺/画布/列头等宽。 |
| `docs/03-viewer.md` | §3 重写为新布局（ASCII 图、响应式）；新增 §3.1 设计层级面板与双击打开源码（`/api/hierarchy` 结构、树构建、交互表、模块名闪烁、回退规则）、§3.2 可拖拽分隔条（表格、持久化语义、canvas 重绘、未做第三根）、§3.3 桌面壳集成、§3.4 代码面板与宽屏适配；更新文件表、启动数据流、键盘表、持久化、已知限制（14 条）、开发与 e2e 数字。 |

**未改**：`src/**`（后端由 lead 维护；`/api/hierarchy` 与 `/api/session.index_notes` 是 lead 的改动）、`README.md`、其他 `docs/**`、`examples/**`、`tests/` 下除 `tests/e2e_viewer.py` 外的文件；`web/src/wave.js` 未改。

### 9.2 修复的问题（v0.2 开发中发现并修掉）

1. **实例重复渲染**：初版 `buildHierarchyModel` 先 `makeNode(..., null)` 把每个实例 push 进 `top`，随后链接父子时又把子实例 push 进父节点 → 树里出现 `tb.dut` 两份、40 行信号重复。修复：实例节点先不挂载（`attach=false`），由链接阶段统一决定挂父或顶层；`tb.check` 等合成 scope 仍按最近祖先挂载。验证：4 个 heads、40 行信号、`3 实例 · 40 信号`。
2. **有直接信号的实例/scope 不能展开**：`_hasContent` 只看 `children.length`，`tb` 有 14 个直接信号但无子实例时箭头不生效、默认也没展开。修复：`_hasContent = children.length || signals.length`，默认展开 `depth ≤ 1 && _hasContent`，`toggle/expandTo/flashPaths/ArrowRight` 统一用它。
3. **单击合成 scope 会重渲染吞掉双击**：初版让单击 scope 立刻 `toggle()`，dblclick 的第二下落在新 DOM 上 → 回退模式下双击 scope 打不开源码。修复：**单击任何 head 都只选中**（`selectInstance`），展开/折叠只由箭头或键盘（Enter/Space/←/→）触发；滑块同样改为无重渲染的选中。
4. **模块名不闪烁**：`module counter` 的 `counter` 不是 indexer 的 signal/port token，`source.reveal` 找不到 `.tok` 可闪。修复：`source.js` 新增 `_wrapRangeFlash(lineEl, col, endCol)` 把纯文本区间包成 `.tok-range` + `.is-flash`（`tokFlash` 动画 1.5s），下一次 reveal 先拆掉旧 `.tok-range` 并 `normalize()`；`?file=&line=` 不传 `endCol` 不受影响。验证：`tb.dut`/`tb.u_small`/`sv tb.dut`/`tb.sif`/`xz tb`/`uvm tb_top.dut`/`tb_top` 均命中模块定义行并闪烁模块名（`tok-range is-flash`），1.7s 后 `.is-flash` 归零而 `.code-line.is-active` 保留。
5. **e2e 自身**：`R00`/`H14` 等最初对 splitter 宽度的不等式、`topRatio` 与取整后像素的容差写错，按实测公式（`topPx / (wb.h - 14)`，`±0.01`）修正；`layout_metrics` 漏了 `ruler` 键导致 `KeyError`，补上。

### 9.3 测试结果（真实后端，Chrome headless dpr=1）

环境：Windows 11 + Python 3.14 + 系统 Chrome，Playwright headless `--disable-gpu --force-device-scale-factor=1`，locale `zh-CN`。后端：8765 counter/demo、8766 sv_features/demo、8767 xz_demo/demo、8768 uvm_hello/wb-uvm-test、8770 uvm_hello/inject-bug（均为当前工作树后端，`pyslang`；**旧的 8765 进程 PID 29244 没有 `/api/hierarchy`，已停掉并以当前后端重启**）。8770 由 viewer3 启动并保留运行。

**`tests/e2e_viewer.py`：98 / 98 PASS（exit 0）**

```powershell
$env:PYTHONIOENCODING='utf-8'
python tests/e2e_viewer.py            # 默认 8765 + 8768，截图写 docs/screenshots/
# 本次验证：98/98，日志无 SKIP；uvm_ran=true；console/pageerror 均为 0（含 UVM 页；回退页仅 1 条预期的 /api/hierarchy 404 资源错误）
```

**`web/_dev/e2e_full.py` 全量：475 / 475 PASS（exit 0，158.8s，0 skip）** — `web/_dev/e2e_full_report.json`（2026-12-22 13:04 左右最后一次运行）：

| 套件 | 目标 | 通过 / 总数 | v0.1 基线 |
|---|---|---|---|
| counter | 8765 counter/demo | **365 / 365** | 312 |
| sv | 8766 sv_features/demo | **26 / 26** | 26 |
| xz | 8767 xz_demo/demo | **22 / 22** | 22 |
| uvm | 8768 uvm_hello/wb-uvm-test（PASS） | **28 / 28** | 28 |
| fail | 8770 uvm_hello/inject-bug（FAIL） | **34 / 34** | 34 |
| **合计** | | **475 / 475** | 422 |

counter 净增 **+53** 项 = R 段新增 36 项（层级/分隔条/持久化/极值）+ M 段 +16 项（原 4 档「三栏」4 项改写为新布局几何 + 最小尺寸 8 项 → +4；新增 900×700 第 5 档 2 项 → +2；5 档各加 canvas 重绘与对齐 2 项 → +10）+ H14a 1 项。其余套件检查数不变。

> **非布局适配说明（重要）**：本轮期间 lead 后端调整了 `/api/log?errors_only=1` 的语义——只返回真正的 error/warning 事件行，不再包含 `UVM_ERROR : 0` 等 0 计数汇总行。旧断言期望 uvm 5 行 / fail 27 行；当前 API 返回 uvm **2** 行（2 个 `UVM_WARNING` 事件）、fail **24** 行（22 error + 2 warning）。因此 `e2e_full.py` 的 U15/U16/U17、F15/F16/F17/F18/F24/F25 按新行为改成 2 / 24，并把「零计数行不标红/标黄」的检查移到取消 `仅错误/警告` 之后的全量日志里验证（`UVM_ERROR : 0`、`UVM_FATAL : 0` 中性；非零 `UVM_WARNING : 2` 仍是 warn 行，全量日志 3 个 warn 行）。这些是后端行为变更的适配，不是 v0.2 布局引入的回归；其余 467 项原样通过。

`python tools/sync_web_assets.py --check`：见 §9.5。

### 9.4 截图证据（新布局）

`docs/screenshots/`（`tests/e2e_viewer.py` 直接输出）：

| 文件 | 内容 |
|---|---|
| `20-layout-counter.png` | counter 新布局主截图（默认尺寸：层级 264px 左上且 `tb`/`tb.dut` 展开、`tb.dut` 选中；源码右上 1313px、停在 `rtl/counter.v` 第 7 行 `module counter`；波形整宽底部 1584×496，10 行、游标 60000/100000 ps + Δ 40000 ps） |
| `21-layout-uvm.png` | UVM pass run 新布局：层级含 `tb_top`/`tb_top.dut`/`tb_top.vif` + 合成 scopes；双击 `tb_top.dut` 打开 `rtl/counter_dut.sv:9`；5 行波形 + 游标/Δ |
| `22-layout-uvm-log.png` | 同上 + 日志抽屉（UVM 摘要 E0 F0 W2 I14、UVM PASS、80 行） |
| `01`–`09` | 按新布局重新生成：空态、候选菜单、波形、缩放、游标与 Δ、源码联动、日志抽屉、帮助、刷新恢复（布局也恢复） |
| `web/_dev/screenshots/25-counter-new-layout-dragged-1600x960.png` | e2e_full R 段：层级加宽 84px + 上排上移 68px 后的布局（40 行、canvas 对齐） |
| `web/_dev/screenshots/26-counter-new-layout-reset-1600x960.png` | 双击两条分隔条复位后的布局 |
| `web/_dev/screenshots/16b-narrow-counter-900x700.png` | 900×700 窄窗降级（170/300 最小尺寸，无页面级溢出） |
| `web/_dev/screenshots/00/06/07/13/14/15/16/20–27…` | 其余套件的截图已按新布局覆盖（共 31 张） |

### 9.5 收尾核对

- `python tools/sync_web_assets.py` → 复制 `web/` 到 `src/wavebridge/web_assets/`（含新增 `hierarchy.js`、`layout.js`）；`python tools/sync_web_assets.py --check` → **in sync**。
- 无 console/pageerror：`tests/e2e_viewer.py` 主页面 0/0、UVM 页 0/0；`e2e_full.py` counter-main/sv/xz/uvm/fail 均 0 预期外错误（O 段注入 500/413 仅预期的资源错误）；回退页仅 1 条预期 404 资源错误。
- 后台服务：8765–8768 + 8770 保留运行（8770 由 viewer3 启动，供 lead 用）；临时 8781–8785 已停；临时脚本/截图只在 `%TEMP%`，仓库内未留临时大文件（`web/_dev/_runs/counter-gtkw/` 为既有 GTKWave 证据）。
- 交付截图/报告均在本节与 `docs/03-viewer.md` §3 引用。

### 9.6 已知限制（v0.2 新增，详见 `docs/03-viewer.md` §12）

- 未实现「波形标签列 ↔ 绘图区」第三根分隔条（可选需求，未做）；标签列宽仍 322/300/288px。
- `interface` 实例成员（`tb.dut.s.*`）、UVM package scope 在 `/api/hierarchy` 中没有实例节点 → 显示为合成 `scope`；其中信号多数没有 `src`，双击只 toast 不切源码（`tb.dut.s` 的 `src` 为空）。
- regex 回退时 `def` 位置精度下降；generate 实例仅依赖 pyslang 的 path 展开（示例未覆盖），无 `def` 的实例双击回退到子树内第一个有 `src` 的信号。
- `uvm_hello_pkg.sv` 仍无 token（后端索引覆盖，非本轮范围）；模块名闪烁用纯文本 `.tok-range`（不是 token）。
- 浏览器矩阵/HiDPI 同 v0.1（仅 Windows 11 + 系统 Chrome headless dpr=1；桌面壳 WebView2 由 lead 实测）。

## 10. v0.3 GUI 优化（2026-12-22，task-11 / viewer4）

> 用户新提 4 点：① 层级只显示设计实例（不显示信号 / VCD scope）；② 顶层应用菜单栏（文件 / 仿真 / 视图 / 帮助，桌面 API 动态可用）；③ 波形行只显示"信号名 + 光标处数值"，进制 / 有符号·无符号 / ASCII / 隐藏 / 移除全部进右键菜单；④ 时间显示单位切换（自动 / ps / ns / us / ms / s）。实现细节与 API 表见 [`docs/03-viewer.md`](../docs/03-viewer.md) §14。本轮只写 `web/**`、`tests/e2e_viewer.py`、`docs/03-viewer.md`、`docs/screenshots/**`。

### 10.1 改了什么

| 文件 | 改动 |
|---|---|
| `web/src/hierarchy.js` | 重写为**仅实例树**：只从 `/api/hierarchy.instances[]` 建节点；**不再渲染信号叶**（无 `.tree-sig`）、不再渲染 VCD 合成 scope（`tb.check` / `tb.dut.s` / `uvm_pkg` / `tb_top.unnamedblk1`）；generate 实例显示名取 path 相对父实例段（`genblk1.pcpi_mul`）；`signals` 仅用于 `＋` 添加该实例全部信号与子树计数（按 path 前缀）；搜索只按实例名 / 模块名 / path，计数 `N 实例 · M 信号` / `x / N 实例`，`Enter` 打开第一个自身匹配实例的模块定义；`＋` 常显（`.tree-scope-actions` 默认 opacity .42）；回退（404）用 `/api/signals` scope 去重生成 pseudo 实例（`data-fallback=1`、标签「仅实例」、提示条「仅实例（来自 scope 去重）」）；`flashPaths` 只高亮所属实例（`.is-linked`）；删除树内信号拖拽 payload；`toggle()` 重渲染后恢复键盘焦点。 |
| `web/src/menubar.js`（新） | 桌面式菜单栏 `createMenuBar({host, menus, canUseDesktop})`：`role=menubar`，下拉 + 一级子菜单（视图 → 时间单位），`←/→/↑/↓/Home/End/Enter/Space/Esc/Tab`、点击外部 / blur / resize 关闭，`aria-*`，hover 不劫持键盘；每次打开菜单时重新计算桌面项 `disabled`（`title="桌面版可用"`）。 |
| `web/src/util.js` | 时间显示单位：`TIME_UNITS`、`TIME_UNIT_LABEL`、`setTimeUnit/getTimeUnit/displayUnitName`、模块级 `displayUnit`；`fmtTime` 改为按 `t × tick_fs / unit_fs` 换算并按换算系数决定小数位、去尾零、极小值科学计数；`fmtFreq` 仍用真实秒。`auto` 与旧行为一致。 |
| `web/src/ui.js` | `showContextMenu` 支持 `{header}` 分组标题（`.ctx-header`）、`{checked:boolean}` 单选（`role=menuitemradio`、`aria-checked`、`.is-checked`、绿点）；键盘选择跳过 header、`checked` 项仍可点击（用于"设为全部信号默认进制"）。 |
| `web/src/wave.js` | 删除 `#radix-group` 引用与监听、`_syncRadixButtons` 实际逻辑（留空方法兼容）、行内 `.row-tools/.row-radix/.row-eye/.row-del/.row-grip/.row-kind` 与点击分支（`.row-val.is-error` 重试保留）；`_buildRowEl` = 颜色条 + 名称/范围/方向 + 低调 scope/位宽 + 数值；新增 `setRowRadix(id, radix)`、`hideAll()`、`showAll()`、`setTimeUnit(unit)`、`timeUnit` 状态与 `exportViewState/restoreViewState` 持久化；`RADIX_MENU_LABEL/ORDER`（UNSIGNED=无符号十进制、SIGNED=有符号十进制）；`_showRowMenu` 重写为 跳转源码声明 / 复制信号路径 / 进制·格式（行，单选）/ 跟随默认 / 设为全部信号默认进制（5 项）/ 上移 / 下移 / 隐藏·显示 / 移除 / 清除所有信号；`_onCanvasContext` 命中行 → 行菜单，空白 → 全部信号进制组 + 隐藏所有 / 显示所有 / 清除所有信号 / Fit / 缩放 / 游标操作；`_onRulerContext` 标签跟随显示单位。 |
| `web/app.js` | `callDesktop(name, ...args)`（等 `pywebviewready` ≤2s，Promise/同步返回值统一，异常转 `{ok:false,error}`，无 api → `{ok:false,error:'desktop-unavailable'}`）、`desktopFlag()`（`window.pywebview || window.__wavebridgeDesktop===true`）、`hasDesktopApi()`；`setupMenubar()` 定义 4 个菜单与全部动作；`runCurrent()` + `#sim-progress` 浮层（读 `window.__wbSimProgress`，450ms 轮询，回退 `api.sim_status()`）；`showSimEnv()`（`check_sim_tools` → `#env-modal`，兼容 `tools/backends`、布尔/对象）；`showAbout()`（`app_info` + 本地状态 → `#about-modal`）；`applyTimeUnit()` / `syncTimeUnitUI()` / `TIME_UNIT_OPTS`；启动时 `?tunit=` 优先于持久化 `timeUnit`；`setupDropZones` 只保留 `#wave-panel`（去掉 `#tree-panel`）；`Escape` 先关 menubar / 动态弹窗；`__wavebridge` 增加 `menubar`、`desktop`、`setTimeUnit`。 |
| `web/index.html` | 顶层 `<nav id="menubar" role="menubar">`；wave-head 删除 `#radix-group`，新增 `#time-unit-select`；层级搜索 placeholder / 底栏 / 空态 / 帮助/操作指南 / URL 参数全部更新（不再出现"双击层级中的信号"）；`#app-version` → `v0.3.0`；新增 `#sim-progress` 浮层；底栏加「右键 进制 / 隐藏 / 移除」。 |
| `web/style.css` | 菜单栏 / 下拉 / 子菜单 / 勾选 / 分组标题样式；`.ctx-header` / `.ctx-item.is-checked` / `.ctx-radio-dot`；`.time-unit` / `#time-unit-select`；`.tree-chevron.is-leaf`、`.tree-fallback-note`、`.tree-scope-actions` 常显；`#sim-progress` 与 `.info-rows`（环境/关于弹窗）；`.row-val` 最大宽 150px；`.menubar { z-index: 35 }`（修过一次：原 70 会压在日志抽屉/scrim 之上挡住 `#log-close`）。 |
| `tests/e2e_viewer.py` | 由 98 项扩到 **135 项**：新增菜单栏（结构/浏览器禁用/视图菜单/时间单位子菜单/键盘/点击外部/动态 `__wavebridgeDesktop` 启用 + 无 api 时 toast）、行内无按钮、右键进制（HEX→UNSIGNED 8、SIGNED -2@0xFE、UNSIGNED 254、ASCII '·'、全部信号 BIN→HEX、跟随默认）、画布空白右键（全部信号进制/隐藏所有/显示所有/清除/Fit/游标）、时间单位（auto/ps/ns/us/ms、`?tunit=ms`、`ns` 刷新持久化、ruler `fillText` 采集验证 ns 标签与 `C/Δ` flag、内部 tick 不变、频率不变）、帮助文案；原层级信号/搜索/拖拽断言改写为实例断言（`＋` 加 tb.dut 12 信号、has-added 绿点、Enter/←/→ 折叠展开、搜索 'counter' 2/3、'q_small' 空态、回退仅实例 4 个 + 仅实例标签、UVM 仅 3 实例）；布局/分隔条/canvas 对齐断言保留。 |
| `web/_dev/e2e_full.py` | 最小适配：新增 helper `ctx_click/open_row_menu/set_global_radix/set_row_radix/toggle_row_hidden/remove_row_menu/add_all_via_plus/row_radix/global_radix`；A08、B23–B29、B39、D04a–D26、E01–E04、G08/G22/G23、H01–H23、L06/L07/L11/L20、R01/R05/R06/R06a/R09–R12a、S08–S13/S18/S19/S23、X02/X12–X15、U06/U07 按新 UI 重写/替换；层次搜索按实例名/模块/path；SV/UVM 信号添加改走 `add_paths` 或 `＋`；`?signals=` 的 HEX 断言改查 `globalRadix` + 值格式。其余断言（boot/源码/波形/canvas/zoom/cursor/Δ/日志/UVM/GTKWave/持久化/响应式/分隔条等）保持原样。 |
| `web/_dev/_patch_*.py`、`_smoke_*.py`、`_shots_viewer4.py`、`_dbg_*.py` | 本轮开发用的补丁/冒烟/截图脚本（仅开发辅助，不参与运行；截图脚本可重拍 24/27）。 |

**未改**：`src/**`（后端 / `desktop.py`）、`tests/` 下除 `e2e_viewer.py` 外的文件、`README.md`、其他 `docs/**`、`examples/**`。`/api/hierarchy` 契约未动。

### 10.2 修复的问题（v0.3 开发中发现并修掉）

1. **菜单栏压住日志抽屉**：`#menubar` 初始 `z-index:70` 高于 `.drawer(50)`/`.scrim(40)`，打开日志后顶部关闭按钮点不到 → 改为 `z-index:35`（高于顶栏 30）。
2. **菜单键盘被 hover 劫持**：鼠标悬停重置 `active.index` 后按 `↓` 跳回第一项 → `moveIn()` 改为始终从当前聚焦的 `.mb-item` 续走。
3. **顶层按钮与菜单栏 keydown 双重处理**：Enter 在 `#mb-view` 上同时被按钮与 host 监听处理，第二次进入子菜单 → host 监听开头 `if (ev.defaultPrevented) return`。
4. **层级折叠后焦点丢失**：`render()` 重建行导致 `ArrowLeft` 折叠后焦点掉到 body、`ArrowRight` 无法展开 → `toggle()` 记录焦点在树内并在重渲染后把焦点还给同一 `data-path` 行。
5. **搜索时 `Enter` 打开的是祖先 `tb`**：原取第一个可见行（祖先 tb 为展示上下文而出现）→ 改为取第一个**自身匹配**的实例（`_matchesHead`），`u_small` → `tb.u_small` → `rtl/counter.v:7`。
6. **搜索计数多算祖先**：`x / N 实例` 原计可见根数 → `_computeVisible` 增加 `matched` 累计，只计自身匹配实例（`counter` → `2 / 3 实例`，`u_small` → `1 / 3 实例`）。
7. **`＋` 在测试里不可见**：`.tree-scope-actions` 原仅 hover/focus 显示、`.tree-scope-count` hover 时被隐藏 → 改为 `＋` 常显（opacity .42→1），计数始终显示；测试可直接点击/断言。
8. **画布右键命中行**：`_onCanvasContext` 原只有"显示/隐藏该行"一项，现按 `rowAtClientY` 转到完整行菜单；空白处才显示全部信号菜单。测试用 `#wave-scroll` 底部空白坐标（先确保该处无行）。
9. **生成块实例名不完整**：pyslang 的 `instances[].name` 对 `...u_core.genblk1.pcpi_mul` 只给 `pcpi_mul` → 前端用 path 相对父实例段显示 `genblk1.pcpi_mul`（第一次改动引用了不存在的变量 `path` 导致 8771 白屏，已用 `node.path` 修复并回归 8771：7 实例、0 console/pageerror）。
10. **UI 单选的勾选状态**：`ui.js::pick()` 最初对带 `action` 的 `checked` 项误拦截 → 只拦截无 `action` 的项；`D22` 用菜单项「跟随全部信号默认进制」清 `row.radix`，再验证全局默认跟随。
11. **`?tunit=ms` 期望值**：1ps×60000 = 0.00006 ms 的视图是 `0 ms – 0.000171 ms`（不是 0.171），断言按真实换算修正。
12. **回退模式测试**：v0.3 回退不再显示 `tb.check` 信号行，回退段断言改为「4 个 pseudo 实例（含 tb.check 作为仅实例节点）、0 信号行、全部标签 = 仅实例」；双击 `tb.dut` 仍打开 `rtl/counter.v:18 busy`。

### 10.3 测试结果（真实后端，Chrome headless dpr=1）

后端：8765 counter/demo、8766 sv_features/demo、8767 xz_demo/demo、8768 uvm_hello/wb-uvm-test、8770 uvm_hello/inject-bug（FAIL）、8771 picorv32_uvm PASS —— 均由 lead 以最新后端运行并保留，未停任何测试服务；未启动/替换桌面 exe。

**`tests/e2e_viewer.py`：135 / 135 PASS（exit 0）** — `tests/e2e_report.json`（`uvm_ran=true`，主页面与 UVM 页 console/pageerror 均 0；回退页仅 1 条预期 404 资源错误）。

```powershell
$env:PYTHONIOENCODING='utf-8'
python tests/e2e_viewer.py            # 2026-12-22 14:25 最后运行：135/135 PASS
```

**`web/_dev/e2e_full.py --suite all`：470 / 470 PASS（exit 0，178.3 s，0 skip）** — `web/_dev/e2e_full_report.json`（`generated_at: 2026-12-22 14:29:34`）：

| 套件 | 目标 | v0.3 通过 / 总数 | v0.2 基线 |
|---|---|---|---|
| counter | 8765 counter/demo | **360 / 360** | 365 |
| sv | 8766 sv_features/demo | **26 / 26** | 26 |
| xz | 8767 xz_demo/demo | **22 / 22** | 22 |
| uvm | 8768 uvm_hello/wb-uvm-test（PASS） | **28 / 28** | 28 |
| fail | 8770 uvm_hello/inject-bug（FAIL） | **34 / 34** | 34 |
| **合计** | | **470 / 470** | 475 |

> 与 v0.2 的 475 相比 **−5**：删掉/合并了依赖已删除 UI 的旧断言（层级信号行拖拽/双击添加、行内进制按钮循环、`#radix-group` 按钮 active 等），新增了右键菜单 / `＋` 整实例 / 实例搜索 / 全局默认进制 / 画布隐藏所有等 v0.3 断言；净变化 −5。counter 360 = 365 − 5。报告内 470 条全部 `ok:true`。

**8771 picorv32 独立核对**（`web/_dev/_shots_viewer4.py`）：`/api/hierarchy` 7 实例 → 树中 7 个 `.tree-scope-head`（`tb_top, u_soc, u_bus_tap, u_core, genblk1.pcpi_mul, genblk2.pcpi_div, vif`）、0 个 `.tree-sig`、`7 实例 · 574 信号`、console/pageerror 0；右键 `mem_addr` 行 17 项、`aria-label="波形行菜单"`。

**`python tools/sync_web_assets.py` / `--check`**：见 §10.5。

### 10.4 截图证据（v0.3 新增）

| 文件 | 内容 |
|---|---|
| `docs/screenshots/24-layout-picorv32-ctxmenu.png` | picorv32（8771）1600×960：实例树 7 实例；5 行波形（clk / mem_addr / mem_wdata / u_core.mem_addr / pcpi_timeout）；`u_core.mem_addr` 行右键菜单展开——分组 `进制 / 格式 · MEM_ADDR`（HEX 打勾、BIN、UNSIGNED（无符号十进制）、SIGNED（有符号十进制）、ASCII）、`设为全部信号默认进制`（5 项全部信号 → …）、上移 / 下移 / 隐藏信号 / 移除信号 / 清除所有信号；状态下 `C 10632300 ps / Δ 13163800 ps` |
| `docs/screenshots/25-timeunit-ns.png` | counter 1600×960：时间单位下拉 = `ns`；ruler `0 ns / 20 ns / … / 160 ns`；游标旗 `C 60 ns`、`Δ 100 ns`；状态栏 `游标 60 ns · Δ 40 ns · 1/Δ 25 MHz · 视图 0 ns – 171 ns · Fit`；列头 `@ 60 ns`；12 行波形（tb.dut 全部信号） |
| `docs/screenshots/26-menubar.png` | counter 1600×960 空态：`视图` 菜单展开 + `时间单位` 子菜单（自动（跟随 timescale）✓ / ps / ns / us / ms / s）；背景空态新文案「从右上方 源码 拖拽…左上方 层级 只显示设计实例…」；层级仅 3 实例 |
| `docs/screenshots/27-hierarchy-instances.png` | picorv32 8771 层级面板局部（414×352，层级加宽至 ~414px）：`tb_top → u_soc → u_bus_tap / u_core → genblk1.pcpi_mul / genblk2.pcpi_div` 与 `vif`，`7 实例 · 574 信号`，`＋` 常显，0 信号行，无 `uvm_pkg` / `unnamedblk1` / `check` |
| `docs/screenshots/01`–`09`、`20`–`23` | `tests/e2e_viewer.py` 按 v0.3 界面重拍（无 `#radix-group`/行内按钮；层级仅实例；帮助/空态/操作指南新文案；`09-reloaded` 含时间单位 `ns` 恢复） |

### 10.5 收尾核对

- `python tools/sync_web_assets.py` → 复制 `web/`（含新增 `src/menubar.js`、改写后的 `hierarchy.js`/`wave.js`/`util.js`/`ui.js`/`app.js`/`index.html`/`style.css`）到 `src/wavebridge/web_assets/`；`python tools/sync_web_assets.py --check` → **in sync**。
- 无 console/pageerror：`tests/e2e_viewer.py` 主页面 0/0、UVM 页 0/0；回退页仅 1 条预期 `/api/hierarchy` 404 资源错误；8771 独立访问 0/0；`e2e_full.py` 五套件 `check_clean` 均通过（O 段注入错误仅预期的资源错误）。
- 浏览器模式（无 `window.pywebview`）：文件 / 仿真菜单项 `disabled` + `title="桌面版可用"`；视图 / 帮助可用；动态设置 `window.__wavebridgeDesktop=true` 后菜单项即时启用，点击无 api 时 toast「该功能在桌面版中可用」。
- 后台服务：8765–8768、8770、8771 保留运行；未启动/替换桌面 exe（由 lead 重建并验证桌面 API）。
- 新截图/报告均在本节与 `docs/03-viewer.md` §14 引用；`web/_dev/` 下临时 `_patch_*.py` / `_smoke_*.py` / `_*.log` 为开发辅助，可保留或清理。

### 10.6 已知限制 / 未完成项（v0.3）

- **桌面壳成功路径未由本 agent 实测**：`open_run/open_wave_file/open_rtl_files/run_current/choose_and_run/sim_status/check_sim_tools/close_run/quit/app_info` 的 UI 接线与动态判断已完成，但真实弹窗/重载/进度注入需 lead 的 `desktop.py` + 新 exe 联调（本 agent 未启动/替换正在运行的桌面 exe）。`showSimEnv` 兼容 `tools/backends` 两种字段，若桌面壳返回结构不同则只显示已识别字段。
- 菜单快捷键（`Ctrl+O`、`F5` 等）只是标注，未绑定全局热键；可用的全局键仍为 `F` `L` `?` `/` `←/→` `Del`。
- 时间单位不做自动升降单位（`自动` = run timescale）；选 `s` 等大单位时 ruler 刻度只换算标签，不重算步长，可能出现相同显示值/科学计数；`fmtTime(..., {withUnit:false})` 也受显示单位影响。
- 右键菜单项较多（行菜单 17 项），640px 级矮窗可能贴底；无触屏长按替代。`复制信号路径` 依赖 clipboard 权限，失败仅 toast。
- `docs/screenshots/27` 为层级面板局部（加宽到 ~414px 以完整显示 `genblk1.pcpi_mul`）；`24` 为 1600×960 全页。
- 跨浏览器 / HiDPI 同 v0.1 未扩展；未在桌面壳 WebView2 内重跑 e2e。

## 11. v0.4 波形交互（2026-12-22，task-12 / viewer5）

用户对波形窗口的 6 点新要求：① 标签列可拖拽调宽；② 行高压缩；③ 滚轮=滚动 / Ctrl+滚轮=缩放 / Shift+滚轮=平移；④ 点击吸附最近跳变沿；⑤ 左键 A / 中键 B 双游标 + 读数条；⑥ 右键二级子菜单 + 多 bit 模拟波形。**详细设计见 `docs/03-viewer.md` §15**，这里只记测试与改动。

### 11.1 改了什么（只动允许范围）

| 文件 | 改动 |
|---|---|
| `web/index.html` | 新增 `#cursor-readout`（`.cur-a/.cur-b/.cur-delta/.cur-freq`）到 wave-head；`#split-labels`（`role=separator`、`aria-orientation=vertical`、`tabindex=0`、aria-valuemin 160 / max 640 / now 322）放进 `#wave-body`（`#wave-scroll` 之外）；状态栏新增 `游标 B`/`#sb-cursor-b`，`#sb-cursor` 只含 A；`.sb-hint` 改为「左键 A · 中键 B · 滚轮滚动 · Ctrl+滚轮缩放 · Shift+滚轮平移 · Alt+单击不吸附」；帮助弹窗/底栏/空态/`#app-version`（v0.4.0）文案更新；`?labels=` 帮助说明 |
| `web/style.css` | `--label-w` 变量（`.colh-label`/`#wave-labels` 不再写死 322/300/288，删除两处媒体查询宽度）；`.wave-label-split` 固定分隔条 + 悬停/拖动高亮 + col-resize 光标；行高收紧（`.row-name` 11.5px、`.row-l2` 9px、`.row-val` 11.5px/padding 1px 6px、`.wave-row` padding-right 6px、`.row-main` line-height 1.08/gap 0）；`.row-analog-badge`、`.wave-row.is-analog`、`.wave-row.is-snapped`；`.cursor-readout`；`.ctx-submenu`/`.ctx-arrow`/`.ctx-hint`/`.has-submenu` 及 `.ctx-item.is-open`；`.sb-b/.sb-a` 配色 |
| `web/src/layout.js` | `LAYOUT_DEFAULTS.labelW=322`、`LABEL_MIN=160`、`LABEL_MAX=640`、`LABEL_MAX_WINDOW_FRACTION=0.6`、`LABEL_PLOT_MIN=260`；`loadLayoutState/saveLayoutState` 读写 `labelW` + `?labels=` 覆盖；`apply()` 写 `--label-w`/`data-label-w`/ARIA；`startDrag('label')` 实时改宽并持久化；`dblclick` → `resetLabels()`；键盘 ←/→ ±16（Shift 32）/Home/End/Enter；`reset()` 一并复位 labelW；返回值新增 `resetLabels()`、`state/effective.labelW` |
| `web/src/ui.js` | `showContextMenu` 重写：`children` 子菜单（`.ctx-submenu`，嵌套任意层）、`aria-haspopup/expanded/controls`、`hint`/`cmd`/`title`、悬停开子菜单、兄弟项收起、视口右侧溢出翻左、上下夹取、点击外部/resize/blur/Tab 关闭整棵；键盘 ↑↓/Home/End/→/Enter/Space/←/Esc（逐级返回）；叶子点击执行 action 后整棵关闭；旧扁平 items 兼容；单例（开新菜单先 `__wbCtxClose` 旧树） |
| `web/src/wave.js` | `ROW_H_MULTI=36`/`ROW_H_SINGLE=26`/`SNAP_PX=6`/`SNAP_FLASH_MS=520`；`rowHeight` 36/26；`row.analog` + `setRowAnalog/toggleAnalog/setAllAnalog`、`_analogNumber/_fmtAnalogBound/_drawAnalogRow`、`_analogScales`；`_changeTicks/_nearestEdgeTick/_resolveSnap/_markSnap/_clearSnapFlash/_snapOrRaw` 吸附；`_onCanvasDown/Move/Up`、`_onRulerDown/Move/Up` 支持 button 1（中键 B，不参与平移）、Alt 不吸附、Shift+左键 B、左键 A；`_onWheel` 改语义（唯一 `#wave-body` 监听）；`_drawRuler` A/B 旗标（重叠错位/换行，`_secondFlagShift`）；`_updateStatus` 写 `#sb-cursor-b`/`cur-a..cur-freq`/`data-cursor-b`；`#value-cursor-label` → `@ A …`；`_showRowMenu/_onCanvasContext/_onRulerContext/_allSignalsMenuItems` 新菜单树；`exportRows/restoreRows` 带 `analog`；`exportViewState` 不变 + rows.analog |
| `web/app.js` | 仅 `about` 默认版本串 v0.4.0 |
| `tests/e2e_viewer.py` | 135 → **182** 项：旧进制断言改走子菜单；`@ A`/`A`/`B` 旗标；新增 labels 拖宽/持久化/双击/键盘/夹取、行高 36/26 对齐、滚轮三种语义、吸附（左/中/Alt/远/反馈/清除）、双游标与读数条、1-bit 模拟禁用、模拟开关/量程/持久化等 |
| `web/_dev/e2e_full.py` | 470 → **515** 项：counter 新增 V01–V36（36 项）；D 段菜单适配子菜单 + D05a/b/c/D24a–d 键盘子菜单；F 段 wheel 改 Ctrl/普通/Shift（F15a/F15b/F16/F16a）；`ctx_pick`/`ctx_hover_sub`/`wait_ready` 助手；xz 段 X18 行内命中 y 偏移由 48/34 改 36/26（阈值适配，未删测试） |
| 文档/截图 | `docs/03-viewer.md` §15；`docs/screenshots/24,31–34`；`docs/screenshots/01–09,20–22,25,26` 重新生成；`web/_dev/screenshots/*` 刷新 |

### 11.2 实现要点（关键算法）

- **吸附**：`SNAP_PX = 6` CSS px，阈值按像素 `|xOf(edge) − x| ≤ 6`（缩放自动换算 tick 容差）。数字行沿 = series 相邻值变化 tick（`_changeTicks` 按 series 引用 `WeakMap` 缓存）；模拟行沿 = 全部采样点 tick。点击行内只看该行；空白/标尺看所有非隐藏有 series 的可见行的并集，取像素最近。命中 → `tick = edge` 整数；否则 `tOf(x)`。`Alt` 关闭。反馈：toast `key=snap` 1500ms「已吸附到跳变沿：tb.dut.q = 0x08 @ 95000 ps」+ canvas 绿色竖线/三角 `_snapFlash{tick,rowId,until}`（520ms 淡出）+ `#wave-panel[data-snapped]` + `.wave-row.is-snapped` + `wave.lastSnap`。
- **模拟量程**：每帧 `draw()` 清空 `_analogScales`，按当前 view 采样：`t0` 当前值 + `(t0,t1]` 每个值变化点的新值 + `t1` 末值；x/z → `null` 断线。数值采样求 min/max：相等 → `±1`；否则 `lo=min−5%·(max−min)`、`hi=max+5%`；映射到 `yTop+3..yTop+h−3`（36px 行 → 30px）。signed 时按补码解释（hex/bin/dec/ascii 均无符号）。多行各自独立；行内左上 `max`、左下 `min`。
- **中键**：`pointerdown` button 1 `preventDefault()` + canvas/ruler 的 `mousedown`/`auxclick` 对 button 1 拦截（防自动滚动/粘贴）；`_pan.button===1` 时移动仅取消点击不平移；松手未移动 → `setCursor(snapOrRaw(x,rowId,alt),'b')`。读数条/状态栏/旗标数据同源（`_updateStatus`）。
- **菜单**：`showContextMenu` 子面板 append 到 body（fixed），父项 `mouseenter` / click / → / Enter 打开；`←`/Esc 逐级；`全部信号 ▸ 进制 ▸ HEX` 三级嵌套；同一时刻只存在一棵菜单树。
- **标签列**：`layout.js` 是唯一宽度来源（`--label-w`），`ResizeObserver` + `layout.notify()` 触发 `_updatePlotHeight()`/`scheduleDraw()` → canvas/ruler/`_plotW` 重算。

### 11.3 测试结果（真实后端，Chrome headless dpr=1，1600×960）

| 套件 | 命令 | 结果 | 说明 |
|---|---|---|---|
| `tests/e2e_viewer.py` | `python tests/e2e_viewer.py` | **182 / 182 PASS**（exit 0） | 原 135 + 47 新断言；报告 `tests/e2e_report.json` |
| `web/_dev/e2e_full.py --suite all` | 见 §3.1 | **515 / 515 PASS**（exit 0；0 skip） | counter **405/405**（原 365 + 40 新：V01–V36 36 项 + D05a/b/c、D24a–d 4 项）、sv **26/26**、xz **22/22**、uvm **28/28**、fail **34/34**；约 230 s；报告 `web/_dev/e2e_full_report.json`，日志 `web/_dev/_e2e_full_all.log` |
| 浏览器健康 | — | 主页面 / UVM 页 console 0、pageerror 0 | 回退页仅预期 `/api/hierarchy` 404；8771 独立探测（`_probe3_v04.py`）7 实例、574 信号、0 console/pageerror |
| 静态同步 | `python tools/sync_web_assets.py` → `--check` | 12 files in sync | 见 §11.5 |

**首轮全量发现并修掉的问题**：① 子菜单父项 `mouseenter` 在"已 active 但子面板被更深层覆盖"时直接 return，导致三级 `全部信号 ▸ 进制` 打不开 → 改为"已 active 且 `expandedIndex === i`"才早退；② `全部信号 ▸ 有符号/无符号` 的 dec/signed 误用 `all-radix-*` 命令 → 拆为 `all-sign-*` / `row-sign-*`；③ xz 段 X18 的 hover 命中 y 还按旧行高 48/34 写死 → 改 36/26（最小适配）。④ 首轮 counter 还暴露 V23 中键与 A 落在同一 tick（Δ=0）、V31 像素判据过严（紫色 q 行）→ 调整测试坐标与判据（非产品问题）。

### 11.4 截图证据（`docs/screenshots/`，1600×960，真实后端）

- `31-analog-waveform.png` —— 8771 picorv32：`cpu_state`(8b)/`reg_pc`(32b)/`mem_addr`(32b)/`mem_wdata`(32b) 四行模拟折线（状态机锯齿、PC 斜坡、总线脉冲、写数据三角），每行 `.row-analog-badge`「模拟」+ 行内 `max/min` 量程标注（`max 0x3d4/min 0x0`、`0x3d4/0x0`…）；clk/trap 1-bit 保持数字。
- `32-ctx-submenu.png` —— 8765 counter 6 行 + 行右键：一级 `进制 ▸`（当前展开）、`有符号 / 无符号 ▸`、`显示为模拟波形`、`全部信号 ▸`、上移/下移/隐藏/移除/清除；二级面板 `HEX（十六进制）✓ / BIN（二进制）/ ASCII` 右向展开；读数条 `A 60000 ps B 100000 ps Δ 40000 ps 1/Δ 25 MHz`。
- `33-cursors-ab.png` —— 8765：A 白旗 `A 60000 ps`、B 琥珀旗 `B 100000 ps`、Δ 带、读数条、状态栏（游标 A / 游标 B / Δ / 1/Δ）。
- `34-labels-resized.png` —— 8665：标签列拖宽到 402px（colhead/canvas/ruler 同步收缩 80px）。
- `24-layout-picorv32-ctxmenu.png` —— 重拍：8771 数字波形 + `mem_addr` 行右键 + `进制 ▸` 子菜单。
- `01–09`、`20–22`、`25`、`26` 由 `e2e_viewer.py` 重新生成（行高/菜单/读数条/A B 旗标）；`web/_dev/screenshots/*` 由 `e2e_full.py` 全量刷新（含新增 `27-counter-ab-cursors-1600x960.png`、`28-counter-analog-q-1600x960.png`）。
- 截图脚本：`web/_dev/_shots_v04.py`（可重跑）。

### 11.5 收尾核对

- `python tools/sync_web_assets.py` → 复制 12 个文件（index.html/app.js/style.css + src 9 个）；`--check` → `web_assets in sync (12 files)`。
- 后端 8765–8771 未停/未改；未触碰桌面 exe、`src/`、README、其他 docs、examples。
- 临时文件清理：`web/_dev/_probe*.py`、`_probe*.png`、`_tmp_*.json`、`_repair*.py`、`_rec_*.py` 为开发期探针，不参与交付（已删/可忽略）；`_shots_v04.py` 保留为截图脚本；`docs/screenshots/_v04_*.png` 已删。

### 11.6 已知限制 / 未做项（v0.4）

1. **游标旗/线不可拖拽**（v0.3 亦无）；移动靠点击 / ←→ / 右键 / `setCursor`。`nudgeCursor` 有 B 时动 B。
2. 模拟仅多 bit；1-bit 行禁用并带 hint；≥54 bit signed 用 BigInt→Number（极端值精度）、线性量程、无对数/固定量程。
3. 模拟量程随 view 每帧重算（缩放/平移后 max/min 变），无缓存；`too_many_changes` 行仍错误态。
4. 吸附 6px 内多沿等距取更早 tick；空白/标尺多行等距按行序；`setCursor`/`nudgeCursor`/右键不吸附。
5. 行高固定 36/26，无密度档位；非 100% 浏览器缩放未测。
6. 子菜单超高时不滚动；触屏无长按右键替代；`?labels=` 不写回偏好。
7. 桌面壳 28–30 截图与真实桌面联调由 lead 负责；`window.pywebview` 路径未在本轮改动。

## 12. v0.5 波形交互（2026-12-22，task-13 / viewer6）

用户 4 点新要求：① 拖拽信号按释放点插入到两行之间（插入指示线）；② 模拟波形行加高（默认 72px，可选 48/72/96/128）；③ 模拟波形 5 种风格（line / step / dots / line-dots / bars）；④ 每行独立时间偏移 Offset（仅显示）。实现细节见 `docs/03-viewer.md` §16；本节只记测试与证据。

### 12.1 自动化结果

| 套件 | 命令 | 结果 |
|---|---|---|
| 查看器 e2e | `python tests/e2e_viewer.py`（8765 counter + 8768 UVM） | **229 / 229 PASS**（v0.4 为 182；+47 项 V05 段）→ `tests/e2e_report.json` |
| 全量 e2e | `python web/_dev/e2e_full.py --suite all`（counter/sv/xz/uvm/fail） | **540 / 540 PASS**（counter 430 / sv 26 / xz 22 / uvm 28 / fail 34；v0.4 为 515；266.9 s）→ `web/_dev/e2e_full_report.json`、`web/_dev/_e2e_full_all.log` |
| 静态同步 | `python tools/sync_web_assets.py` → `--check` | 12 files in sync |

### 12.2 v0.5 新断言覆盖（e2e_viewer V05 段，47 项）

- **插入**：`insertIndexAtClientY` 几何（≤0→0；上半/下半/边界/末行下→rows.length/空白/空列表）；真实源码 token DragEvent 拖到 q/q_next 之间 → `_dropInsertIndex=2`、`drop-before q_next`、`#wave-panel.is-drop-insert`、canvas 插入线绿色像素 >300；drop 后新行位于 index 2（非末尾）且指示清理；第一行上半 → index 0；末行下半/空白 → 追加；标签列 drop 同样插入；dragleave 清除；多实例 token 中间落点 → 候选菜单 → 选中实例插入该位置；非拖拽追加；行重排仍走 `_computeDropTarget` 且不设 `_dropInsertIndex`。
- **模拟高度**：默认 72（DOM 72px、`rowHeight(row)=72`、`rowHeight(sig)=36`、`is-analog-line`、data 属性、`_analogScales.yTop/yBottom`、行顶=canvas 顶、命中、末行底=行高和）；48/96/128 逐档几何/命中/量程；菜单 `模拟显示 ▸ 高度 ▸`；切回数字 36 且 `analogH/analogMode` 保留；1-bit 行禁用。
- **模拟风格**：5 种 mode 的 `_analogScales.mode` 与像素签名（dots 明显少于 line、bars 最多、step≠line、line-dots≠line）；行 class `is-analog-<mode>`、`data-analog-mode`；菜单 `模拟显示 ▸ 样式 ▸` 5 个 radio；`全部信号 ▸ 全部模拟样式 / 全部模拟高度`。
- **Offset**：菜单项/header/步长 8550 ps（span/20）/半屏/重置；+1 步 → +8550、徽标、toast、`data-offset`、行值 = `valueAt(series, cursor−off)`；+8550 后行带像素签名显著变化；移位后沿位置点击吸附 → `lastSnap.tick = edge+8550`、`originalTick = edge`；悬停 tooltip 值/时间；弹窗 `-1 ns` → −1000 ticks、`0.5us` → +500000、无单位 100 → +100 ps、非法输入不关闭、Esc/取消/清零；刷新持久化（offset + analogMode + analogH）；模拟行 offset 时 `_analogScales.offset`；`全部重置偏移/全部左移一步/右移一步`。

### 12.3 适配的旧断言（最小）

- e2e_viewer：`v0.4 analog` 开启行高 36 → 72；`全部信号 ▸` 子菜单新增 v0.5 项（子菜单列表断言更新）。
- e2e_full：`V30` 模拟行高 36 → 72；`D20` 行右键一级菜单 12 → 14 项（新增 `模拟显示 ▸`、`时间偏移 (Offset) ▸`）；DnD 辅助落点为第一行中央 → 按新语义插入 index 1（B22 改为 `before[:1]+[rst_n]+before[1:]`）；`drop_raw` 增加 `where="bottom"`（空白底部 → 追加），B31/B34/B35 改为在底部投放以保持“追加”的原意。

### 12.4 截图证据（`docs/screenshots/`，1600×960，真实后端）

- `35-drop-insert.png` —— counter 8765：真实源码 token 拖到 q / q_next 之间，标签列 `drop-before` + canvas 绿色插入线 + 光带/端帽。
- `36-analog-modes.png` —— counter：q=step、q_next=dots、u_small.q=line-dots、load_value=bars 同屏；行内 max/min 文本、各自行色。
- `37-offset.png` —— counter：q 偏移 +6000 ps、u_small.q −5000 ps（徽标 + 波形移位），行右键 `时间偏移 (Offset) ▸` 子菜单展开（header/步长/半屏/自定义/重置）。
- `38-analog-height.png` —— counter：q=72 line、q_next=96 step、u_small.q=128 dots 高度对比。
- 截图脚本：`web/_dev/_shots_v05.py`（可重跑，同步写 `web/_dev/screenshots/`）。

### 12.5 已知限制 / 未做项（v0.5）

见 `docs/03-viewer.md` §16.6。要点：外部拖拽无自动滚动/ESC 取消；插入仅按 Y；模拟高度固定 4 档；Offset 仅显示、越界按首/末值、步长随当前视图跨度；行重排与外部拖拽由 dataTransfer MIME 区分；README / docs/11-desktop / 桌面 exe 由 lead 负责。

## 13. v0.6 源码按需打开 + 拖拽来源推断（2026-12-22，task-14 / v0.6.0）

**实测日期 2026-12-22；版本 v0.6.0；任务 task-14。** 功能/行为事实见 `docs/03-viewer.md` §17；本节只记测试范围、断言、数字、截图与适配中发现的点。改动只涉及 `web/**`（含 `web/_dev/**`）、`tests/e2e_viewer.py`、`tests/e2e_report.json`、`docs/03-viewer.md`、`docs/screenshots/**`、`web/_dev/TEST_REPORT.md`、版本号（`pyproject.toml`/`src/wavebridge/__init__.py`）；`src/wavebridge/web_assets/**` 由 `tools/sync_web_assets.py` 从 `web/` 同步；`/api/*`、后端逻辑、桌面壳源码未改（`dist/WaveBridge/WaveBridge.exe` v0.6.0 由 lead 重建/验证）。

### 13.1 测试范围

| 套件 | 命令 / 范围 | v0.6 结果 | 证据 |
|---|---|---|---|
| 查看器 e2e | `python tests/e2e_viewer.py`（8765 counter + 8768 UVM；Chrome headless，1600×960，`zh-CN`） | **243 / 243 PASS**（v0.5 为 229；按断言名 +19 / −5，净 +14） | `tests/e2e_report.json`（243 条全部 `ok:true`；`console_errors` / `page_errors` / `uvm_console_errors` / `uvm_page_errors` 均 `[]`；`uvm_ran:true`）；`web/_dev/_e2e_viewer_run.log` 末尾 `==== 243/243 checks passed ====` |
| 全量 e2e | `python web/_dev/e2e_full.py --suite all`（counter 8765 / sv 8766 / xz 8767 / uvm 8768 / fail 8770） | **546 / 546 PASS**（v0.5 为 540；按断言名 +33 / −27，净 +6） | `web/_dev/e2e_full_report.json`：`generated_at = 2026-12-22 17:59:42`、`elapsed_s = 281.3`、`selected=[counter,sv,xz,uvm,fail]`、`skipped=[]`、`failed=0`、`per_suite` = counter **436/436**、sv 26/26、xz 22/22、uvm 28/28、fail 34/34 |
| 静态同步 | `python tools/sync_web_assets.py --check` | `web_assets in sync (12 files)` | `web/` 与 `src/wavebridge/web_assets/**` 的 5 个改动文件（app.js / index.html / src/hierarchy.js / src/source.js / style.css）一致 |
| 版本 | `pyproject.toml`、`src/wavebridge/__init__.py`、`web/index.html #app-version`、关于弹窗默认值 | `0.6.0` / `v0.6.0` | `tests/e2e_viewer.py` 截图 39–41、`web/_dev/screenshots/*` 中页脚可见 `WaveBridge v0.6.0` |

**进度报告口径**：v0.6 相对 v0.5 的增量是「e2e_viewer 229 → 243（+14）」「e2e_full 540 → 546（+6，全部在 counter：430 → 436）」。counter 的 +6 是**按断言名**净值：新增 33 条、删去/替换 27 条（B 段按 v0.6 新语义重写：推断 / Alt 逃生口 / 上下文切换等）；不是简单「+6 条新断言」。

> **⚠ 日志证据不一致（写文档时发现，需 lead 处理）**：`web/_dev/_e2e_full_all.log` 目前仍是 **v0.5 的旧日志**——mtime 为 17:03:39（早于 v0.6 报告的 17:59:42），末尾是 `counter 430/430`、`TOTAL 540/540 checks passed ... 266.9s`，全文 0 处 `v0.6`，且 A15 仍是「default source tab is first file」、G13 仍是「opens the candidate chooser」的旧断言。v0.6 的 546 条目前只有 `web/_dev/e2e_full_report.json` 是新生成的（其 `results` 含 A15/A15a/A15b/B03/B05/... 等 v0.6 断言名与明细）。**请不要引用旧日志作为 v0.6 证据**；建议 lead 重跑一次 `--suite all` 并把 stdout 重定向覆盖 `web/_dev/_e2e_full_all.log`（命令见 §3.1）。同理 `_e2e_viewer_v05.log` 是 v0.5 历史日志，v0.6 的是 `_e2e_viewer_run.log`。

### 13.2 v0.6 新增 / 改写的断言类别

**`tests/e2e_viewer.py`（+19 / −5，净 +14）**

- **启动空态（3）**：0 个 `.source-tab`、0 个 `#code-view .code-line`、0 个 `.tok`、`openFiles=[]`、`activeFile=null` 且 `files=2`；`#code-empty` 可见（几何 >100×60）+ 标题 `尚未打开源码文件` + 副标题含「双击实例 / 模块徽标 / 点击波形行」+ 提示含「源文件 ▾ / 任意文件」；`#source-meta` 空、`#source-count='0 / 2'`、`#src-context.hidden=true`、`#btn-source-files` 存在且 `title='打开任意源文件（不自动打开全部）'`。
- **按需打开 + tab（1 + 原 3 条移位）**：双击 `tb.dut` 后才渲染 `counter.v`（原「source: code lines rendered / tokens rendered / port token text」三条改到此时断言）；恰好 1 个 tab（`rtl/counter.v`）+ 1 个 `.source-tab-close`、`1 / 2`、meta 填充、`openFiles=['rtl/counter.v']`。
- **来源实例上下文 chip（2）**：双击 `tb.dut` 后 `instancePath='tb.dut'`、`instanceByFile.get('rtl/counter.v')='tb.dut'`、chip 文本 `来源实例 tb.dut` + title 含「拖拽同名信号时优先取该实例的信号」；点 `tb.u_small` 的 `.hier-module` 后 `selectedPath='tb.u_small'`、`.is-selected`、chip `来源实例 tb.u_small`、`instanceByFile` 更新、tabs 仍只有 `counter.v`。
- **双击推断（3 + 1 前置）**：`q` 是 2-target port token；上下文 `tb.dut` 双击 `q` → 只加 `tb.dut.q`、无 `.candidate-menu`、toast 含 `按来源实例 tb.dut 推断` + `Alt+双击可改选`；切 `tb.u_small` 后双击同一个 `q` → 加 `tb.u_small.q`、无菜单、toast 含 `按来源实例 tb.u_small 推断`；此后 chip 仍 `来源实例 tb.u_small`、`selectedPath` 仍是 `tb.u_small`（单击 token 未改选中）。
- **Alt+双击逃生口（2）**：`keyboard.down("Alt")` + dblclick → 候选菜单 1 个、两项 `tb.dut.q` / `tb.u_small.q`（即 `41-alt-candidate.png`）；Esc 关闭、不加行（仍 2 行）。
- **拖拽推断（3）**：reload 后仍 0 tab（按需）；点 `tb.u_small` 徽标重开 `counter.v` 并设来源；真实 token dragstart 读回 payload：`inferred:true`、`ids=[tb.u_small.q id]`、`path='tb.u_small.q'`、`width=4`、`ctx='tb.u_small'`、`alternatives=[tb.dut.q id]`、无 `ask`；拖到 `tb.dut.q`/`tb.dut.q_next` 之间 → 指示 idx 2、无候选菜单、`tb.u_small.q` 插到 index 2（非追加）、toast 含 `Alt+拖拽可改选`；`tb.u_small` 实例头之后不会被误改。
- **Alt+拖拽逃生口（2）**：payload `ask:true` + `ids=[tb.dut.q, tb.u_small.q]`；落点打开候选菜单两项、保留 idx 2；选 `tb.u_small.q` → 插到 index 2、toast 为普通 `已添加 tb.u_small.q  [4 bit]`（无推断注记）；`02-candidate-menu.png` 在此重拍（Alt 路径）。
- **删/改的旧断言（5）**：旧「source: found token with waveform target」「drop: multi-instance candidate menu shown」「drag/dblclick add: waveform row added」→ 合并为「rows >= 2 by inferred double-clicks」；v0.5「多实例中间落点 → 候选菜单 → 选中插入」1 条 → 改成 v0.6 的拖拽推断 + Alt 拖拽两条路径（净增）。

**`web/_dev/e2e_full.py`（按名称 +33 / −27，净 +6；全部在 counter 套件）**

- **A 段（+3 新 / 改 1）**：`A15` 启动 0 tab / 0 code lines / 0 tokens / `openFiles=[]` / `activeFile=null` 且 `files` 仍等于 `/api/session` 的 2 个 path；`A15a` 空态占位可见 + 文案 + meta 空 + `0 / 2` + chip 隐藏 + `源文件 ▾`（含 title）+ `关闭全部` 存在；`A15b` 点 `源文件 ▾` 弹出 `src-file-rtl/counter.v`、`src-file-tb/tb.v` 两项、未打开时无勾选、仍 0 tab；`A16` 双击 `tb.dut` 后 1 个 tab、全部代码行（= `/api/code` 行数，>30）、chip `来源实例 tb.dut`、`1 / 2`。
- **B 段（重写，B01–B28b；这是本次数量变化的主体）**：
  - 普通拖拽多目标 `q`（`ctx=tb.dut`）：`B03` 断言 payload 为推断单 id（`inferred:true`、`ctx:'tb.dut'`、`alternatives:[tb.u_small.q]`、`path='tb.dut.q'`）；`B05` 无候选菜单、直接加 `tb.dut.q`；`B07` toast 带 `按来源实例 tb.dut 推断`；`B08` 拖放不改层级选中/chip；`B09` 第二次拖 → `已在波形中` 带推断注记、无菜单。
  - Alt+拖拽 `q`：`B10–B19` 候选菜单（标题 `q` / `2 个波形信号`、两项 `dut·q`/`u_small·q`、默认聚焦首项、无待选项时未加行、↑↓、Enter 选 `tb.u_small.q`、`has-added`、Esc 关闭且不加行、Esc 不误关日志抽屉）。
  - Alt+拖拽 `clk` 键盘 Enter 取 `tb.dut.clk`（`B20–B22`）；单击选中 `tb.u_small` 后**普通拖拽** `clk` → `tb.u_small.clk`（`B23`，按层级选中推断）；`has-added`（`B24`）；双击 `en`（ctx `tb.u_small`）→ `tb.u_small.en` 无菜单（`B25`）；Alt+双击 `rst_n` → 候选菜单（`B26`）、视口夹取（`B27`）、点选 `tb.dut.rst_n`（`B28`）；普通拖 `rst_n`（ctx `tb.u_small`）→ `tb.u_small.rst_n`（`B28a`）；普通拖 `load` 落在已有波形行下半 → 推断 `tb.dut.load` 且插到 index 1（不是行重排，`B28b`）。
  - 保留：`B01/B02/B04/B06`（多目标 token、MIME、dragover、drop target）、`B30` 之后 tb.v 单目标 token（改走 `open_source(page,'tb/tb.v')` 按需打开）。
  - 全文件共删去 27 个旧断言名：A15/A16（2）、B03/B05/B07–B24/B26/B28/B29（23）、G13/G14（2）——旧语义是「启动默认开第一个文件 / 普通拖拽与双击多目标必弹候选菜单」；新名称 +33 条：A15/A15a/A15b/A16（4）、B03/B05/B07–B26/B28/B28a/B28b + B23h/B24h（27）、G13/G14（2）；净 +6。
- **G 段（改 2）**：`G13` 由「双击多目标 → 弹候选菜单」改为「ctx `tb.dut` 下双击 `rst_n` → 直接得 `tb.dut.rst_n`、无菜单、不出现 `tb.u_small.rst_n`」；`G14` 由「Enter 在候选菜单选第一项」改为「toast 含 `按来源实例 tb.dut 推断`」。`G15/G16`（Ctrl+点击 `clk` 加全部 2 个、无菜单）不变。
- **P03（改 1）**：重连后原先断言 `#code-view .code-line` > 0；v0.6 改为 **`.code-line` 计数 = 0**（重连后源码面板为启动空态），同时保留 `#error-screen` 隐藏、`aria-busy=false`、3 个实例头。
- **reload 后重开源码**：8 处 `page.reload()` 后加 `open_all_sources(page)`（C10、L03、L20 与 S/X/UVM/fail 等后续要读 tab/源码的段落）；新增辅助 `open_source(page, path)`（已开 → 点 tab；未开 → `#btn-source-files` → `.ctx-item[data-cmd="src-file-<path>"]`，即真实「源文件 ▾」入口）、`open_source_via_badge(page, path)`（双击实例名）、`open_all_sources(page)`（循环 `source.showFile`，同 `源文件 ▾` 路径）；sv/xz/uvm/fail 四个套件在 `new_page()` 后各调用一次 `open_all_sources(page)`，使原有「全部 tabs」断言（如 S03 四个 SV tab）继续成立。
- **V37–V42（v0.5 拖拽插入段）**：未改文本仍通过；但 V37 选中的真实 token 是 `clk`（2 targets），v0.6 下 V38 的 payload 已是推断单 id（`inferred:true`），V40 的「若出现 candidate-menu 则点第一项」分支不再触发（`tb.dut.clk` 直接落入 index 2）。断言名/注释仍有旧措辞（「或 chooser」），属**测试文案未同步**而非失败。

### 13.3 截图证据（`docs/screenshots/`，1600×960，真实后端）

- `39-source-on-demand.png` —— 启动空态：源码面板 `尚未打开源码文件` 占位 + 两条引导 + `打开源文件 ▾` 按钮；无 tab、`0 / 2`、无 chip；左侧层级 `tb → dut / u_small`；下方波形空态。`tests/e2e_viewer.py` 在启动断言后、双击实例前截取；`e2e_full` 同名重拍为 `web/_dev/screenshots/39-source-on-demand-1600x960.png`。
- `40-source-context-infer.png` —— 上下文 `tb.u_small` 双击 `q`：toast `已添加 tb.u_small.q  [4 bit]（按来源实例 tb.u_small 推断；Alt+双击可改选）`；波形两行 `tb.dut.q`（8 bit）/ `tb.u_small.q`（4 bit）；源码 `rtl/counter.v`。**注意**：截图瞬间右上角推断 toast 盖住了 `#src-context` chip（chip 文本在 41 与 e2e 断言里可见），不是 chip 缺失。
- `41-alt-candidate.png` —— Alt+双击 `q` 的候选菜单（`dut · q / tb.dut.q · 8 bit`、`u_small · q / tb.u_small.q · 4 bit`）；标题栏可见 `源文件 ▾`、`关闭全部`、`来源实例 tb.u_small`、`1 / 2`；Esc 关闭后行数不变。
- `02-candidate-menu.png` —— **已改为 Alt 路径截图**：Alt+拖拽 `q` 落在 `tb.dut.q` 与 `tb.dut.q_next` 之间（落点索引 2）时弹出的候选菜单，3 行 `tb.clk` / `tb.dut.q` / `tb.dut.q_next`，chip `来源实例 tb.u_small`；不再是 v0.5 普通拖拽的候选菜单图。
- `web/_dev/screenshots/`：`39-source-on-demand-1600x960.png`、`01-counter-candidate-menu-1600x960.png`（Alt+拖拽 `q` 的候选菜单）、以及其余 00–38 由本轮 `e2e_full` 重拍/刷新。开发期探测脚本 `web/_dev/_smoke_v06.py` 与 `_smoke_boot.png` / `_smoke_altmenu.png` / `_smoke_filemenu.png` 为未纳入 243/546 计数的过程产物（可删）。

### 13.4 发现的问题与修复 / 适配（v0.6 开发中）

1. **tab 从 `<button>` 改成 `<div>`**（`source.js::renderTabs`）：原 tab 是 `<button>`，内部放关闭按钮 `<button>` 属非法嵌套且点击会冒泡切 tab；v0.6 改为 `div.source-tab[role=tab]` + 内嵌 `button.source-tab-close`，`#source-tabs` click 先判 `.source-tab-close` → `stopPropagation`/`preventDefault` → `closeFile`（`docs` §17.2 已如实写）。
2. **`openNode` 必须先选中实例**（`hierarchy.js`）：点 `.hier-module` 徽标不会触发实例行的单击选中路径，旧实现下「来源实例」上下文不会切到该实例；v0.6 在 `openNode` 开头 `selectInstance(node.path, false)`，双击/徽标两条路径都设 `selectedPath`（e2e_viewer 断言 `.is-selected` + `selectedPath` + chip）。
3. **单击 token 不能移动层级选中**（`hierarchy.js::flashPaths` 新增 `{select}`，`app.js::onTokenClick` 传 `select:false`）：v0.5 的 `flashPaths` 会把 `selectedPath` 改成第一个 owner，导致「单击 `q` 定位、再双击 `q`」时上下文被悄悄改掉；v0.6 只闪烁不改选中（e2e_viewer 有专门断言「token click 后 selectedPath 仍 tb.u_small」）。
4. **`?file=`/`?line=` 启动逻辑重写**（`app.js::boot`）：旧逻辑「无 `?file=` 也打开 `files[0]`、`?line=` 单独作用于第一个文件」取消；改为仅 `?file=` 精确/basename 匹配才打开，找不到给 warn toast 并保持空态（`?file=nope.v` 冒烟验证）。`?file=` 深链通过 `showFile` 打开但 `reveal` 不带 `path` → 不写 `instanceByFile`（避免把「无来源」误记为某实例）。
5. **候选菜单/列表高度**（`style.css` `.context-menu`）：`源文件 ▾` 会列出全部源文件，新增 `max-height:min(64vh,480px); overflow-y:auto; overscroll-behavior:contain`；候选菜单（`.candidate-menu`）沿用旧视口夹取（B27）。
6. **e2e_full 的 reload / 多套件适配**：源码不再自动打开后，所有依赖「tab/源码已渲染」的旧断言在 `reload()` 后或 `new_page()` 后先 `open_all_sources(page)`（8 处 reload + 4 个套件）；tb.v 相关（B30）改为 `open_source(page,'tb/tb.v')`；P03 改断言空态；A15 旧「默认 tab = 第一个文件」替换为 4 条空态/按需断言。
7. **e2e_viewer 选择器收紧**：旧 `.tok` 文本匹配 `q`（`has_text="q"`）易命中含 q 的其他 token/属性；v0.6 用 `#code-view .tok[data-text="q"]` 定位（`data-text` 是 v0.5 起 `renderEntry` 写的 dataset）；V05 段 DnD 辅助增加 `alt` 参数（dragstart 带 `altKey`），断言改为读 payload 内容（`inferred/ctx/alternatives/ask`）。
8. **文档与实现仍有的不一致（本次如实记录，未改代码/帮助文案）**：
   - 帮助弹窗（`web/index.html`）仍写「双击信号 token 添加（多实例时弹出选择）」，v0.6 实际是「默认推断、Alt+双击弹选择」；波形空态仍写「双击 / Ctrl+点击 token 直接添加」；多目标 token 的 `title` 仍带「（多实例可选）」；`app.js::addFromToken` 上方注释写「plain double-click / Enter → auto-pick」，实际 `Enter` 走单击高亮（不添加）。这些**只影响文案/注释**，e2e 未断言这些句子；本轮只允许写两个文档，未改 `web/` 代码。
   - `web/_dev/_e2e_full_all.log` 仍是 v0.5 旧日志（见 §13.1 的警告）；`_e2e_full` 的 V37–V42 名称仍带「or chooser」旧措辞。
   - `docs/03-viewer.md` §3/§4/§5/§7/§11/§16.1 的旧描述已在句首加「v0.6 已改，见 §17」注记，完整规则以 §17 为准。

### 13.5 收尾核对与未做项

- **已做**：`tests/e2e_viewer.py` 243/243、`web/_dev/e2e_full.py --suite all` 546/546（报告时间 17:59:42）、`tests/e2e_report.json` 与 `web/_dev/e2e_full_report.json` 已更新、`web/_dev/screenshots/` 与 `docs/screenshots/` 39–41 + 02 已更新、`tools/sync_web_assets.py --check` 同步。
- **待 lead**：① 重跑 `--suite all` 并覆盖 `web/_dev/_e2e_full_all.log`（当前为 v0.5 旧日志）；② 决定是否同步帮助弹窗/空态/title/注释文案（§13.4-8）；③ 桌面 `dist/WaveBridge/WaveBridge.exe` v0.6.0 的重建与验证；④ 可删 `_smoke_*.png` / `_smoke_v06.py` 过程产物。
- **未做**：未加单元/性能测试；未在几十个源文件规模下压测 `源文件 ▾` 菜单滚动；未对「同一模块多实例 + generate 分支」做超出 counter 的推断覆盖；暗色/窄屏（<1280）未对新增的空态占位/chip 做专门截图回归。

## 14. v0.7 波形与源码增强（2026-12-22，task-18 / v0.7.0）

**实测日期 2026-12-22；版本 v0.7.0；任务 task-18。** 行为/API 事实见 [docs/03-viewer.md §18](../../docs/03-viewer.md)；demo 事实见 [docs/12-demo-v07.md](../../docs/12-demo-v07.md)；本节只记测试范围、断言、数字、缺陷与适配。改动涉及 `web/**`（含 `web/_dev/**`、新增 `web/src/arraypanel.{js,css}`）、`tests/e2e_v07_wave.py`、`tests/e2e_v07_source.py` 及两份报告、`tests/e2e_viewer.py`、`tests/e2e_report.json`、`web/_dev/e2e_full.py`、`web/_dev/e2e_full_report.json`、`web/_dev/_e2e_full_all.log`、`src/wavebridge/{session,server,indexer_slang}.py`、`examples/{xz_demo,array_demo}/**`、`docs/screenshots/**`、`docs/03-viewer.md`、`docs/11-desktop.md`、`docs/12-demo-v07.md`、`web/_dev/TEST_REPORT.md`；`dist/WaveBridge/WaveBridge.exe` v0.7.0 由 lead 重建/验证；未 commit（由 lead 统一提交）。

### 14.1 测试范围与总数

| 套件 | 命令 / 范围 | v0.7 结果 | 证据 |
|---|---|---|---|
| 波形 / 逻辑 / 对比度 e2e（新） | `python tests/e2e_v07_wave.py`（8765 counter + xz 临时页；Chrome headless 1600×960，`zh-CN`） | **129 / 129 PASS**，**72.1 s**（0 failed、0 skipped） | `tests/e2e_v07_wave_report.json`：`generated_at=2026-12-22 21:37:40`、`elapsed_s=72.1`、`total=129`、`passed=129`、`failed=0`、`checks[129]` 全 `ok:true`；`console_errors=[]`、`known_pending_console=[]`、`page_errors=[]`、`xz_console_errors=[]`、`xz_page_errors=[]`；`contrast[44]`；`screenshots=[42-logic-dialog, 43-logic-result, 44-value-search, 45-contrast]`。日志 `web/_dev/_e2e_v07_wave.log` 末尾 `==== 129/129 checks passed ==== (72.1s)` |
| 源码编辑 / 代码追踪 e2e（新） | `python tests/e2e_v07_source.py`（私有临时后端 + 真实 8765 启动检查；真实 `rtl/counter.v` 临时副本） | **78 / 78 PASS** | `tests/e2e_v07_source_report.json`：`passed=78`、`total=78`、`results[78]` 全 `ok:true`（报告无 `elapsed_s`）；日志 `tests/_e2e_source_out.txt` 末尾 `==== 78/78 checks passed ====`；仅故意 mock 的 500 save/trace 产生 2 条 allowed console error，`pageerror=[]`；live 8765 启动无错 |
| 查看器 e2e（旧，按 v0.7 适配） | `python tests/e2e_viewer.py`（8765 counter + 8768 UVM） | **247 / 247 PASS**（v0.6 为 243，+4） | `tests/e2e_report.json`：`results` 247 条全 `ok:true`；`uvm_ran=true`；`console_errors=[]`、`page_errors=[]`、`uvm_console_errors=[]`、`uvm_page_errors=[]`；日志 `tests/_e2e_viewer_v07.log`。v0.6 → v0.7 改动见 §14.2 |
| 全量 e2e（旧，按 v0.7 适配） | `python web/_dev/e2e_full.py --suite all`（counter 8765 / sv 8766 / xz 8767 / uvm 8768 / fail 8770） | **550 / 550 PASS**，**285.9 s**（counter **440** / sv 26 / xz 22 / uvm 28 / fail 34；v0.6 为 546，counter +4） | `web/_dev/e2e_full_report.json`：`generated_at=2026-12-22 21:56:56`、`elapsed_s=285.9`、`selected=[counter,sv,xz,uvm,fail]`、`skipped=[]`、`failed=0`、`per_suite` 全满；`web/_dev/_e2e_full_all.log` 末尾 `TOTAL 550/550 checks passed, 0 failed, 0 suite(s) skipped, 285.9s`（**v0.7 已覆盖旧日志**，不是 v0.6 遗留的 v0.5 日志） |
| QA / 核心 | `pytest tests/qa`；`test_core + test_mcp` | **209 passed**；**26 passed** | 由 lead 运行/汇总（本轮未重跑） |
| 静态同步 | `python tools/sync_web_assets.py --check` | `web_assets in sync (14 files)` | `web/` 为唯一源；v0.6 为 12 个，v0.7 新增 `src/arraypanel.js`、`src/arraypanel.css` |
| 版本 | `pyproject.toml`、`src/wavebridge/__init__.py`、`web/index.html #app-version` | `0.7.0` / `0.7.0` / `v0.7.0` | `e2e_v07_wave` A06 断言 `v0.7.0`；`tests/e2e_v07_wave_report.json` 的 `contrast` 明细 `.bb-brand` 文本为 `WaveBridge v0.7.0` |

> **口径**：`e2e_viewer` 243 → 247（+4）、`e2e_full` 546 → 550（+4，全部在 counter 440）；`e2e_v07_wave` 129 与 `e2e_v07_source` 78 是**新增**套件，不计入 247/550。旧套件总数不降：v0.7 只把「双击添加」类断言改写为 trace 路径 + 新增 trace 断言，GTKWave 段替换为「已移除」断言，未删减覆盖。

### 14.2 `tests/e2e_v07_wave.py`：129 条断言分布与要点

报告 `checks` 的 name 以 `A01…L04` 编号（G08 有 6 条同名不同字面量、G 段合计 27 条）。分段：

| 段 | 条数 | 覆盖 |
|---|---|---|
| A 启动 / GTKWave / 版本 / 帮助 | 10 | boot `aria-busy=false`；`#btn-gtkwave` 不存在；topbar / 页面可见文本 / menubar / 帮助 均无 GTKWave；帮助含「逻辑运算」「搜索数值」；帮助 Esc 关闭；版本 `v0.7.0`；`#btn-logic` 在 `.wave-head` 内可见、label/ title；`#logic-modal` 等 |
| B 逻辑弹窗 | 21 | 工具条/行右键打开；说明列运算符与字面量；输入列表 = 5 个当前行（checkbox + 色点 + `q(tb.dut.q)` + `8 bit`）；默认不勾选 → hint + apply disabled；派生行不列出；取消/遮罩关闭；行右键顺序（`搜索数值…`/`基于此信号新建逻辑运算…` 在 `进制` 之前）；预选触发行/选中行；单信号别名 `q`；同名去重 `dut_q`/`u_small_q`；17 个运算符按钮 + title；按钮在光标处插入（`q`+`&`→`q&`；位置 1 插 `(`→`q( & en`）；未知信号/缺右括号/不完整/非法字符四类错误 → apply disabled；预览 `结果位宽：1 bit`；别名条两输入带路径 |
| C 求值与派生行 | 20 | 应用 → 行 +1、弹窗关；派生行 DOM（`data-expr=1`、`.row-expr-badge=逻辑`、`data-id=expr:N`、不在 `signalById`、在 `ids()/rowById`）；名称 `ƒ (q == 8'h04) && en`、scope `expr · 派生`、width 1；`row.expr` 元数据；toast `已添加派生波形：… [1 bit]`；series 从 `wave.start` 起、定宽 raw；8 个公式的实测序列（见 §14.7）；值列随游标 A；`q & 8'h0F` 8 bit 与 `00/04/08/0e`；值 pill `8'h08`；`~en`/`!en`/`q != 8'h00`/`q | 8'hF0`/`q > 8'h07`/`(q & 8'h0F) == 8'h08`；8 行 id `expr:1..8` 稳定；每行位宽（比较/逻辑 1 bit、位运算 max）；名称长度 ≤ 42 |
| D 派生行交互 | 7 | 隐藏/显示（series 不变）；隐藏输入不影响结果；8 bit 派生行可模拟（72px → 切回 36px）、1 bit 拒绝模拟；派生行右键（`新建逻辑运算` disabled + hint「派生信号不能作为输入」、`搜索数值` 可用、`跳转源码` disabled、模拟可用）；点派生行 → toast「派生信号没有源码位置」、不开 tab；拖拽重排；行高 1 bit 26px / 8 bit 36px |
| E 持久化 | 7 | localStorage 8 条派生行带 `expr{text,inputs[{id,alias,path}],width}` 且**无 series**；保留 id/colour/hidden/radix/analog/offset；reload 后 5 输入 + 8 派生 = 13 行、顺序原样；id `expr:1..8`；值仍正确（`0,1,1,0` 等）；DOM 8 个 badge、`row-val@0=0`、`#wave-row-count=13 行` |
| F 失效恢复 | 4 | 移除 `tb.en` → 3 个依赖行 `error='输入信号已移除…'`、`series=null`、`loading=false`；其余 5 行正常；3 行 `.has-error`、值列 `—`；加回 `tb.en` 自动恢复（无 error、series 重算） |
| G 数值搜索 | 27 | 行右键打开 `#search-modal`（标题「在 q 中搜索数值」、sub `tb.dut.q · 8 bit · 当前进制 HEX`）；预填 `8'h04` 自动搜到 55000；结果行（序号/时间/值）；Esc 关并清标记；`8'h08` → 1 处 95000；点击结果跳转（cursor A=95000、视图居中、当前项、`当前 1 / 1`）；`_searchMarks={ticks:[95000],index:0}`；6 种字面量（`0x08`/`8`/`8'b00001000`/`8'd8`/`0b1000`/`0o10`）均 1 处 95000；UNSIGNED `-1` → 超 8 bit 范围、`0x1FF` → 超范围、`zz` → 无法解析、`8'h7F` → 没有找到匹配（`is-empty`）；`8'h00` 2 处（0、125000）；下一处/上一处循环（0→125000→0→125000）；计数 `1 / 2 ↔ 2 / 2` 与 `marks.index`；× 关闭清标记；SIGNED 预填 `4`、`-1` 命中 115000（值 `-1`）并跳转；offset +5000 → 命中显示 100000 且跳转 cursor=100000；换行 `tb.en` 重置标题/预填 |
| H 对比度 | 5 | H01 主文字 ≥ 7:1（`.row-name`/`.row-val`/`.panel-title`/`.code-line .lc`/`.ctx-item`）；H02 次要 ≥ 4.5:1（row-scope/width/l2、panel-hint、tree-foot、source-meta、bottombar、status、syntax comment、tabs 等）；H02b 日志抽屉（`.log-text/.log-n/.log-meta/.chk`）；H03 帮助（正文/标题 ≥ 7、note/小标题 ≥ 4.5）；H04 逻辑弹窗（正文 ≥ 7、path/width/preview/hint ≥ 4.5）。报告 `contrast` 44 条为实测采样（含 `where=main/log/help/logic`、`selector/ratio/color/bg/fontSize/text`） |
| I 布局回归 | 3 | 1600×960：`scrollWidth==1600`、topbar/bottombar 无横向溢出；13 行 `.row-name/.row-val` 无溢出；wave panel 底 928 ≤ 960 |
| J 既有交互回归 | 9 | 时间单位 ns（`60 ns`、view、`wave.timeUnit=ns`）；左键设游标 A；Ctrl+滚轮缩放；Shift+滚轮平移；Fit；进制子菜单 HEX/BIN/ASCII；模拟切换 72↔36；HTML5 DragEvent 拖 `q_next` 加行（不依赖双击）；派生行不受新增无关信号影响 |
| K xz 派生 / 搜索 / 未知态 | 12 | xz_demo 载入 `tb.data_x`/`tb.tri_bus`；`~data_x`、`data_x & 8'h0F`、`data_x == 8'h5A` 未知态序列；游标 12000 值列 `8'ha5`/`1`；t=0 含 x 行 `.is-unknown`；搜 `x` 2 处（0/52000）并 next 跳转；搜 `8'hxx` 同 2 处；搜 `z` 在 `tb.tri_bus` 4 处（0/42000/72000/320000）；上一处从无选择跳最后一处（320000）；无 `eval`/`new Function` |
| L 控制台 / 截图 | 4 | 主页面无 pageerror；无意外 console error（`/api/arrays` 404 的已知 pending 记录为 0）；xz 页无意外 console error；42–45 截图写到 `docs/screenshots/` 且非空（203 312 / 217 225 / 236 072 / 226 184 B） |

### 14.3 `tests/e2e_v07_source.py`：78 条断言分布与要点

共 78 条：启动/入口 5、基线打开 6（含 49/50 截图保存）、编辑态 6（含 48 截图）、输入/脏标记/快捷键 4、保存成功链 7、reload 3、取消/Tab/Esc 6、失败保持与重试 3、行号变化 5、双击追踪基线 6、追踪键盘/添加/复制/跳转 10、rst_n 与 Enter/声明 5、跨文件 clk 4、空信号/loading/错误/遮罩/×/Alt 详情 7、控制台 2、live 8765 2。要点：

- **源码编辑**：boot 空态 + `#btn-source-edit` 无文件 disabled；保存/取消/未保存/editor 隐藏；双击 `tb.dut` 打开 `rtl/counter.v`（39 tokens / 59 个 `.code-line`）→ 编辑态（textarea 值 == `/api/code`、`#code-view` 隐藏、59 个 gutter 行号、`editing=true`、`dirty=false`、聚焦）→ 追加注释（dirty、`● 未保存`、`.is-dirty`、gutter 60）→ 输入 `f/l/?` 不触发 fit/log/help → 退格还原 → Ctrl+S 成功 toast `已保存 rtl/counter.v（59 行，1.6 KB）`、`.code-line` 恢复、39 tokens、chip/tab 保持、`editing=false` → 磁盘 + `/api/code` 含注释 → reload 后重开仍见 60 行与注释 → Tab 插 2 空格 → 「取消」/Esc 丢弃、磁盘不变、toast `已取消编辑`、textarea 复位、39 tokens → 500 失败保持编辑/脏标记/内容/焦点，磁盘无 `FAIL-ME`；重试成功 → 顶部 prepend 注释后保存（60 `.code-line`、39 tokens、`q` trace 26 处、声明 16→17）→ reload 后 61 行/39 tokens/首行注释。
- **代码追踪**：普通双击 `q` → 弹窗 `.is-open`、无候选菜单、不加行；title `代码追踪 · q`、sub 26 处 + 3 信号；26 行与 `/api/trace` 一致；首行 `rtl/counter.v:17`（插行后）声明 `port`、`当前`；3 信号按钮 `tb.dut.q`/`tb.u_small.q`/`tb.q` 8/4/8 bit + 声明链接；弹窗打开时 `f/l/?` 被吞；↑↓ active；点 `添加波形` tb.dut.q → 加 1 行、弹窗不关、按钮 `已在波形中`；不自动加其它实例；已加再点不变；「复制」不添加行；点信号行 tb.u_small.q 也加；点引用 `rtl/counter.v:32` → 关弹窗、active 32、token flash、`当前` 移到 use 行；Esc 关并归还焦点；`rst_n` 12 处、首行 13 声明、`当前` 13、无自动加行；加 `tb.dut.rst_n` + `tb.u_small.rst_n` 两行弹窗仍开；`↓` 到第 2 处 Enter → 跳 41 行；「声明」→ 跳 13 行；跨文件 `clk` 17 处、两处声明（`tb/tb.v:12`、`rtl/counter.v:12`）、`当前` 在双击的 `tb/tb.v:26`、首行 `tb/tb.v:12` 声明、3 信号、点 `rtl/counter.v:12` 切 tab 到 counter 并定位 12 行；空 signals 态（26 行仍在、0 个添加按钮）；loading 文案「正在追踪…」；500 错误态（内联 `代码追踪失败：…`、弹窗不关、不崩）；遮罩/× 关闭；Alt+双击仍弹候选菜单（不打开 trace）；无 pageerror、仅允许的 500 console error；live 8765 启动检查。

### 14.4 旧套件适配（v0.6 → v0.7）

**`tests/e2e_viewer.py`：243 → 247（+4 净增）**

- 把 v0.6「双击 `q` → 推断加 `tb.dut.q`」改写为：**双击 `q` → trace 弹窗**（`.is-open`、26 处、3 信号 `tb.dut.q/tb.u_small.q/tb.q`、`当前` 行 16 为声明、`rows==0`、无候选菜单）+ Esc 关闭不加行 → **新增 2 条**；在 trace 打开时重拍 `49-code-trace.png`。
- 原「推断」两条改为**拖拽**：`dnd_to_wave` 拖 `q`（ctx tb.dut）→ 只加 `tb.dut.q`、无菜单、toast 含 `按来源实例 tb.dut 推断` + `Alt+拖拽可改选`；选中 `tb.u_small` 后拖同一 `q` → 加 `tb.u_small.q`。
- **新增**：双击 `rst_n` → 弹窗列出 `tb.dut.rst_n` + `tb.u_small.rst_n`（+ `tb.rst_n` 按索引实际映射）；点 `添加波形` 两行 → 两行加入、弹窗不关、按钮文本 `已在波形中`（+1）；随后用调试钩子删掉这两行，保持后续夹具为 `[tb.dut.q, tb.u_small.q]`。
- Alt+双击候选菜单、Ctrl+点击加全部、拖拽落点等旧断言不变。

**`web/_dev/e2e_full.py`：546 → 550（+4；counter 436 → 440；sv/xz/uvm/fail 数量不变）**

- **B25 改写 + B25a/B25b 新增（+2）**：双击 `en`（ctx `tb.u_small`）→ trace 弹窗（11 处、3 信号 `tb.dut.en`/`tb.u_small.en`/`tb.en`、标题 `代码追踪 · en`、不加行、无候选菜单）；点 `添加波形` tb.u_small.en → 加行、弹窗仍开；Esc 关、行保留。
- **G11 改写 + G11b 新增（+1）**：双击单目标 `tb.load` → trace 弹窗列出 `tb.load`、不加行、无候选菜单；点添加 → 加 `tb.load`；Esc 关。
- **G13 改写 + G13a 新增（+1）**：双击 `rst_n` → 弹窗列出 `tb.dut.rst_n` + `tb.u_small.rst_n` + `tb.rst_n`、行不变、无候选菜单；Esc 后**拖拽** `rst_n`（ctx tb.dut）→ 推断 `tb.dut.rst_n`、无菜单、不出现 `tb.u_small.rst_n`；G14 保留（toast 含 `按来源实例 tb.dut 推断`）。原 G13/G14 两条「双击推断」被这两条取代（净 +1）。
- **D 段**：D20 一级菜单 **16 项**（v0.6 为 14；新增 `搜索数值…`、`基于此信号新建逻辑运算…`）；D21 必需标签加这两项；D24a 键盘改为 **↓×5** 到「进制」（原 ↓×3）。
- **J02**：帮助关键词改为 `["拖拽","Shift+单击","适应全部范围","?signals=","?file=","逻辑运算","搜索数值","Del","日志"]` 且 **`GTKWave` 必须不出现**。
- **K 段整体重写（不增条数，4 条）**：K01 `#btn-gtkwave` 不存在且顶栏无 GTKWave；K02 帮助无 GTKWave / `gtkw`；K03 菜单栏无 gtk 项；K04 无 gtkwave 进程。原「点 `#btn-gtkwave` → POST `/api/gtkwave`（`launch:true`、ids）→ stub toast → 不启动 gtkwave」4 条删除；**K 段之后对 run 副本的真实 `.gtkw` 生成**（后端 `/api/gtkwave` 保留）仍在并照常通过。
- **xz 套件（22 条）**：X02 改为 **21 信号**（`+ 12 metastable / tri_bit`；hierarchy 仍 `tb`、无 `.tree-sig`、`len(rows)==0`）；X04 `end == 340000`（原 122000）；X05 根 scope `+` → **21 行**（原 9）；X17 改为「t≈62000 仅 `tb.data_x` + `tb.tri_bit` 仍 `.is-unknown`，旧未知行已丢掉」；X18 因 21 行需先滚动 `tb.tri_bus` 进行视口再 hover（`scroll_into_view_if_needed` + `rb` 中心取 y），仍断言 tooltip `.is-unknown` + `(x/z)`。X01/X03/X06–X16 及 22 条总数不变。
- **`open_all_sources(page)` 等 v0.6 辅助保留**：v0.7 源码面板仍启动空态；sv/xz/uvm/fail 在 `new_page()` 后与 counter 各 `reload()` 后照旧先建 tab；v0.7 未改这些辅助。

### 14.5 编写 / 适配中发现的缺陷与处理

1. **pyslang `fromFile` 行号缓存 → 编辑后索引错/清零（已修）**：`indexer_slang.build_model()` 原先用 `SyntaxTree.fromFile(rel_norm)`；同进程内 pyslang 缓存旧 line map，编辑使行号变化（如顶部 prepend 一行）后 `tokens_by_file` 变 0 / 位置陈旧。**修复**：始终 `SyntaxTree.fromText(texts[rel_norm], rel_norm)`（`indexer_slang.py:46-52`；`fromFile` 分支移除）。验证：顶部插注释保存后仍 **39 tokens**、`q` trace 仍 **26 处**、声明行 **16 → 17**、reload 后 61 行/39 tokens 正确（`e2e_v07_source` 41–43）。
2. **`/api/arrays` 排序被写进注释（文档编写时发现，lead 已修）**：初版 `session.py:395` 把 `_dim_rank={2:0,3:1,1:2}` 与 `out.sort(...)` 写在同一个 `#` 注释行（注释里是字面量 `\n`，`ast.parse` 能过），排序未生效；8772 实测返回 `mem → cube → vec → mem2`（VCD 顺序）。**lead 已拆成 3 行代码**；修复后 live 8772 返回 `tb.mem(4×4) → tb.mem2(3×3) → tb.cube(2×3×2) → tb.vec(6)`（2D 最大优先 → 3D → 1D），8766 `tb.dut.history`、8771 `cpuregs` 仍各 1 组；`arraypanel.js` 默认第一组仍 `tb.mem`。**129 条 e2e 未断言 `/api/arrays` 顺序**（该接口由 lead 的临时端口脚本实测），后续可补一条顺序断言；`docs/12` §12.3.3 的表为修复前 VCD 顺序（组内容/形状/计数不变）。
3. **`#logic-hint` 优先级文案与解析器相反（文档编写时发现，lead 已修）**：初版写「比较…低于位运算、高于 `&&`」；实际 parser `|| → && → | → ^ → & → ==/!= → 关系 → 一元`，比较**高于**位运算（`q & 8'h0F == 8'h08` 解析为 `q & (8'h0F == 8'h08)`）。lead 已改为「由高到低：`! ~`（一元）→ 比较 → `&` → `^` → `|` → `&&` → `||`；建议加括号 `(q & 8'h0F) == 8'h08`」，与解析器一致；帮助弹窗未写优先级，无此问题。e2e 的 B/C 段公式全部带括号，未受旧文案影响。
4. **逻辑表达式不支持字符字面量 `'A'`（设计边界，非缺陷）**：`tokenizeLogic` 的 `'` 分支只认 `[N]'[sS]?[bBoOdDhH]digits`；`'A'` 报 `无法解析数字字面量（位置 1）`；`'A'`/`'AB'` 只在数值搜索 `parseSearchValue` 中支持（`e2e_v07_source`/`e2e_v07_wave` 未断言逻辑 `'A'`）。`#logic-modal` 说明/帮助/placeholder 均未列 `'A'`。文档按「逻辑不支持、搜索支持」写。
5. **`app.js::addFromToken` 上方注释仍为 v0.6 语义（仅注释，未改）**：`web/app.js:348-355` 仍写「plain double-click / Enter → auto-pick …」；实际普通双击走 `source.js` 的 `dblclick` → `traceToken`，`Enter` 走 `onTokenClick` 只高亮。帮助弹窗/源码面板 hint/波形空态标题已同步为 v0.7（`双击追踪出处`、`Alt+双击候选`），`docs/03` §17 旧描述在 §18 开头统一作废。
6. **`44-value-search.png` 截图为显示效果做了临时调整**：降低遮罩透明度并平移视图，使搜索结果列表与波形行内匹配标记同屏可见；非默认遮罩观感（默认遮罩更暗）。照片由 `e2e_v07_wave` L04 产出，未纳入断言细节。
7. **`49-code-trace.png` 被两个套件重拍**：`e2e_v07_source`（私有后端，顶部插行后 `rtl/counter.v:17` 声明、26 处、3 信号）与 `e2e_viewer.py`（8765 live，声明 16）都写同名文件；最终文件为 `e2e_viewer.py` 的版本（240 694 B；`e2e_v07_source` 报告记录的当时大小 229 813 B），两者都展示同一 q trace 弹窗（26 处 + 3 信号）。`50-code-trace-multi.png`（225 223 B）由 `e2e_v07_source` 拍（clk 17 处跨文件）。`42`–`45` 大小：203 312 / 217 225 / 236 072 / 226 184；`48`：227 068 B。
8. **`46-array-view.png`、`47-xz-metastable.png` 由 lead 补拍**（194 452 / 199 150 B），不来自 129/78 条（`e2e_v07_wave` L04 只校验 42–45），未自动断言；`30-desktop-*.png` 仍是 v0.6 桌面图，v0.7 exe 由 lead 重建，待重拍。
9. **日志状态**：`web/_dev/_e2e_full_all.log` 已在 v0.7 被覆盖（`TOTAL 550/550 … 285.9s`）；`tests/_e2e_source_out.txt`、`web/_dev/_e2e_v07_wave.log`、`tests/_e2e_viewer_v07.log` 为 v0.7 新日志；v0.6 的 `_e2e_full_all.log` 旧问题不再存在。`e2e_v07_source_report.json` 无 `elapsed_s`/`generated_at` 字段（只有 passed/total/results），耗时未记录。

### 14.6 数字核对（报告 vs 文档）

- `e2e_v07_wave_report.json`：`total=129`、`passed=129`、`failed=0`、`elapsed_s=72.1`、`generated_at=2026-12-22 21:37:40`、`checks` 长度 129 且全部 `ok`、`contrast` 长度 **44**、`console_errors/page_errors/xz_console_errors/xz_page_errors` 均 `[]`、`known_pending_console=[]`、`screenshots` 4 项。**与任务给出的「129/129，72.1s」一致。**
- `e2e_v07_source_report.json`：`passed=78`、`total=78`、`results` 长度 78 且全部 `ok`。**与「78/78」一致。**
- `tests/e2e_report.json`：`results` 长度 **247**、全部 `ok`、`uvm_ran=true`、4 个 error 数组均空。**与「247/247」一致（v0.6 243）。**
- `web/_dev/e2e_full_report.json`：`total=550`、`passed=550`、`failed=0`、`elapsed_s=285.9`、`generated_at=2026-12-22 21:56:56`、`per_suite`：counter 440/440、sv 26/26、xz 22/22、uvm 28/28、fail 34/34；`_e2e_full_all.log` 末尾 `TOTAL 550/550 checks passed, 0 failed, 0 suite(s) skipped, 285.9s`。**与「550/550（440/26/22/28/34）」一致。**
- `tests/qa` 209、`test_core + test_mcp` 26：由 lead 汇总，本轮未重跑，报告文件未核对（`tests/qa/_evidence/perf.json` 有 v0.7 变更）。

### 14.7 实测数据（断言内数值）

- counter（1 ps）`q` 序列：`0→00, 25000→01, 35000→02, 45000→03, 55000→04, 65000→05, 75000→06, 85000→07, 95000→08, 105000→fe, 115000→ff, 125000→00, 135000→01, 145000→02`。`(q == 8'h04) && en` → `[[0,'0'],[55000,'1'],[65000,'0']]`；`q & 8'h0F` → 0→`00000000`、55000→`00000100`、95000→`00001000`、110000→`00001110`；`~en` → 0→`1`、60000→`0`、151000→`1`；`q > 8'h07` → 60000→`0`、95000→`1`、115000→`1`、125000→`0`。
- xz_demo（1 ps）：`~data_x` → 0→`xxxxxxxx`、12000→`10100101`、52000→`xxxxxxxx`、92000→`00111100`；`data_x & 8'h0F` → 0→`xxxxxxxx`、12000→`00001010`、92000→`00000011`；`data_x == 8'h5A` → 0→`x`、12000→`1`、52000→`x`、92000→`0`；游标 12000 值列 `8'ha5`、`1`；搜索 `x` 2 处（0、52000）、`z` 4 处（0、42000、72000、320000）。
- `array_demo` `/api/arrays`：修复后 `tb.mem` 4×4 8b 16 → `tb.mem2` 3×3 8b 9 → `tb.cube` 2×3×2 4b 12 → `tb.vec` 6 8b 6，均 `complete=true`，`signal_count=62`；8766 `tb.dut.history` 1D 8×8b；8771 `tb_top.u_soc.u_core.cpuregs` 1D 32×32b；8765/8768/8770 `[]`。
- `#logic-hint` 现文案（`web/index.html:394`）：「优先级（由高到低）：`! ~`（一元）→ 比较 `== != > < >= <=` → `&` → `^` → `|` → `&&` → `||`。位运算与比较建议加括号，如 `(q & 8'h0F) == 8'h08`。」

### 14.8 截图证据

| 文件（`docs/screenshots/`） | 大小 (B) | 内容 / 来源 |
|---|---|---|
| `42-logic-dialog.png` | 203 312 | 逻辑对话框：已选 tb.dut.q + tb.en，公式 `(q == 8'h04) && en`，预览 1 bit（`e2e_v07_wave`） |
| `43-logic-result.png` | 217 225 | 8 条派生行 + 游标 60000 + toast（`e2e_v07_wave`） |
| `44-value-search.png` | 236 072 | 搜索弹窗结果列表 + 行内匹配标记（临时调低遮罩/平移；`e2e_v07_wave`） |
| `45-contrast.png` | 226 184 | 提亮后主界面 + 派生行（`e2e_v07_wave`） |
| `46-array-view.png` | 194 452 | 数组视图（lead 补拍；未纳入 129/78） |
| `47-xz-metastable.png` | 199 150 | xz_demo 亚稳态段（lead 补拍；未纳入 129/78） |
| `48-source-edit.png` | 227 068 | 编辑模式 textarea + gutter + 保存/取消/● 未保存（`e2e_v07_source`） |
| `49-code-trace.png` | 240 694 | 代码追踪 q 26 处 + 3 信号（最终为 `e2e_viewer.py` 重拍） |
| `50-code-trace-multi.png` | 225 223 | 跨文件 clk 追踪 17 处 + 两处声明（`e2e_v07_source`） |

`web/_dev/screenshots/`：v0.7 未新增 42–50 文件（`e2e_v07_wave` / `e2e_v07_source` 直接写 `docs/screenshots/`；`e2e_full` 仍刷新 00–38 旧图）；`01/26/39` 等由测试重拍；`12-xz-4state.png`、`13-xz-binary.png` 仍为旧时间轴（见 docs/12 §12.5）。开发期日志 `web/_dev/_e2e_v07_wave.log`、`tests/_e2e_source_out.txt`、`tests/_e2e_viewer_v07.log` 可留可删。

### 14.9 收尾核对与未做项

- **已做**：`tests/e2e_v07_wave.py` 129/129；`tests/e2e_v07_source.py` 78/78；`tests/e2e_viewer.py` 247/247；`e2e_full --suite all` 550/550（日志已覆盖为 v0.7）；四份报告 JSON 已更新；`tools/sync_web_assets.py --check` 14 文件同步；`docs/03-viewer.md` §18、`docs/11-desktop.md` §4.6、`web/_dev/TEST_REPORT.md` §14 已写；`pyslang fromText` 修复已验证；`/api/arrays` 排序、`#logic-hint` 优先级文案已由 lead 修复并按 live 实测写入。
- **待 lead**：① 重拍 `docs/screenshots/30-desktop-*.png` 为 v0.7 桌面图（`dist/WaveBridge/WaveBridge.exe` 已重建 v0.7.0）；② 可考虑在 e2e 补 `/api/arrays` 顺序断言与数组/图例（46/47）自动化；③ 可删开发期日志/中间产物；④ 统一提交（本轮不 commit）。
- **未做**：未加逻辑引擎/搜索解析器的独立单元测试（仅浏览器 e2e 间接覆盖）；未对百万 tick 派生、>500 匹配、几十个源文件/数百处 trace、保存 8 MB 上限做性能/边界压测（8 MB、NUL、realpath 越界只走代码审查与既有 `tests/qa`，未在 v0.7 e2e 里专门构造）；未对窄屏（<1280）新增弹窗/数组浮层/编辑态做截图回归；未测非 Chromium 浏览器；`tests/qa` 209 与 `test_core + test_mcp` 26 未重跑（由 lead 汇总）。

## 15. v0.8 按位展开（2026-12-22，task-19 / viewer9）

> **范围**：v0.8 新需求「波形界面双击某个波形左侧的字段，可以将其按 bit 展开，再次双击可以重新收起来，然后展开的波形也能单独进行 offset，logic 计算之类的处理，也能删除不想要显示的 bit」。
> **可写范围**：`web/src/wave.js`（主，+约 330 行）、`tests/e2e_v08_bits.py`（新建，128 条）、`tests/e2e_viewer.py`（1 行适配）、`web/_dev/e2e_full.py`（2 处适配）、`docs/03-viewer.md`（§19）、`docs/screenshots/`（51–53）、`web/index.html`（帮助弹窗 2 行）、`web/_dev/TEST_REPORT.md`（本节）。**未改** `web/style.css`（位行样式由 `wave.js::ensureBitRowStyles()` 注入 `<style id="wb-bit-row-style">`）、`web/app.js`、`web/src/{source,api,arraypanel}.*`、`src/**`、README、docs/11、docs/12。

### 15.1 实现摘要

- **位行引擎（`wave.js` 新增）**：`_canExpandBits` / `bitRowsOf` / `expandedBits` / `_bitChar` / `_bitSeries` / `_makeBitRow` / `_recomputeBitRows` / `_forgetRows` / `_dropBitsOf` / `_scheduleRowActivate` / `_cancelPendingActivate`；公开 `toggleRowBits(id)`、`expandRowBits(id)`、`collapseRowBits(id)`、`collapseAllBits()`。
- **交互**：`.row-name`/`.row-main` 双击 → 可展开多 bit 行（`width>1 && !isBit && !analog`，含多 bit 派生行、数组元素行）展开/折叠；位行双击折叠父行；1-bit 行、模拟行双击仍跳源码；双击 `.row-right` 数值区保持旧行为。单击可展开行延迟 `BIT_CLICK_DELAY_MS=230 ms` 再 `onRowActivate`，双击/取消/删行/清空会取消；1-bit / 模拟 / 位行单击、`Enter/Space`、行菜单跳转即时。
- **位行模型**：`id=<parentId>#b<k>`（k=位索引，0=LSB）、`sig={id,path:<parentPath>[k],name:<parentName>[k],width:1,msb:k,lsb:k,scope:parent.scope,direction:'bit',type:'bit',src:parent.sig.src||null}`、`color=父色`、`bitOf/bitIndex/isBit/parentRef`、`hidden:false`、`radix:null`、`analog:false`、`offset=展开时刻父 offset`（独立）、`series` 由 `_bitSeries` 从父 series 派生（只记变化，x/z 原样：整段 `x`/`z`、`/^x+$/`、`padStart(width,'0')`、`raw[width-1-k]`）。DOM：`.wave-row.is-bit-row` + `data-bit` / `data-bit-of` / `data-bit-parent-path`，26px 高（`rowHeight` 沿用 1-bit=26），`.row-scope`=`tb.dut · bit k`，`.row-width`=`1b`，无 `.row-range`；父行 `.has-bits` + `.row-bits-toggle`（▸/▾，`aria-expanded`）；位行 `padding-left:16px` 由注入样式提供。`wave.ids()`/`rowById()` 含位行，`signalById` 不含。
- **重算顺序**：`_afterRowsChanged` 开头 & `loadSeriesForRows` 末尾/早退分支：先 `_recomputeBitRows({quiet:true})` 再 `_recomputeDerivedRows`；`_queueLoad` 与 `loadSeriesForRows` 的 `need` 过滤 `r.isBit`（位行永不请求 API）；`restoreRows` 末尾通过 `_afterRowsChanged` 重算。
- **行操作**：offset/值列/画布/吸附/搜索全部走 `rowById` → 位行天然支持；`setRowOffset('2#b3',25000)` 仅位行生效，父/兄弟不变，`_nearestEdgeTick`/`_resolveSnap`/搜索 tick 均按 `tick-offset` 计算。隐藏：父行隐藏不影响位行；单 bit 隐藏独立。删除：`removeRow(parent)` 级联删除 `bitOf===parent` 的位行；`removeRow(bitId)` 只删该位且父 `bitsOpen` 仍 true；`clearRows` 全清。重排：位行可 `swapRows/moveRowTo`，父行移动不联动（折叠按 `bitOf` 删，与位置无关）。模拟：位行 `setRowAnalog` 拒绝；已展开父行切模拟时 `_dropBitsOf` 自动收位；模拟行不可展开（菜单 disabled）。  
- **逻辑**：`openLogicDialog` 候选 `rows.filter(r=>!r.expr)` → 位行为合法输入；`_assignLogicAliases.sanitize` 改为合并连续非法字符并去首尾 `_`：`q[7]`→`q_7`、`mem[0][0]`→`mem_0_0`、同名位 `dut_q_3`/`u_small_q_3`；普通别名（`q`/`en`/`dut_q`）不变。实测 `q_3 & en`、`~q_7` 正常；删位/折叠后依赖派生行 `输入信号已移除：…`，重新展开同 id 位行后自动恢复（`_recomputeDerivedRows` 按 id 命中）。
- **持久化**：`exportRows` 位行导出 `bitOf/bitIndex/isBit`（不导出 series），父行导出 `bitsOpen:true`；`restoreRows` 按 saved 顺序重建位行（父缺失/越界跳过；保留 color/hidden/radix/offset），`added` 含位行，`_queueLoad` 过滤 `isBit`；`bitsOpen` 只在确有位行时保留；`restoreViewState` 走 `restoreRows`。实测删除 `q[0]` 后刷新仍少该位（不复活），`q[3]` offset、`q[7]` hidden、派生行均恢复。
- **菜单**：父行（可展开）`展开为 N 位`/`折叠位`（`row-bits-expand`/`row-bits-collapse`，位于 `模拟显示 ▸` 之后、`时间偏移 ▸` 之前，一级 16→17 项）；1-bit/模拟行 disabled + hint（`1-bit 信号无需展开` / `模拟波形行不可展开`，label `展开为位`）；位行 `折叠到父信号（q）` + `移除该位`（`cmd` 仍 `remove-row`）；`全部信号 ▸` 新增 `全部折叠位`（`all-bits-collapse`）。
- **帮助**（`index.html`）：原「点击或双击波形行 → 跳到 RTL 声明处」拆成「点击波形行 → …（多 bit 行单击延迟约 0.23 秒…）」+「双击信号名：多 bit 信号按位展开 / 折叠（MSB → LSB，如 q[7]…q[0]）；1-bit / 模拟波形行双击仍跳 RTL 声明；位行可单独 offset / 进制 / 用于逻辑运算 / 搜索 / 隐藏 / 删除，删除父行会级联删除其位行」。

### 15.2 旧测试适配（仅 3 行）

| 文件 | 位置 | 旧断言 | 新断言 | 原因 |
|---|---|---|---|---|
| `tests/e2e_viewer.py` | ~L708 | `... .wave-row").first.locator("button").count() == 0` | `button:not(.row-bits-toggle)` | 可展开行 `.row-name` 前新增 ▸/▾ 按钮（v0.8 设计） |
| `web/_dev/e2e_full.py` | ~L923（D04a） | 同上 | 同上 | 同上 |
| `web/_dev/e2e_full.py` | D20 | 一级 16 项 | 一级 **17** 项（新增 `展开为 8 位`），标题同步 | 行菜单新增 `row-bits-expand` |

未改 `tests/e2e_v07_wave.py`（129/129 原样通过：单击延迟 230 ms 未影响其 600–1000 ms 等待；行右键菜单未断言项数）、未改 `tests/e2e_v07_source.py`（78/78）、未改 `tests/e2e_v08_bits.py` 之外的测试。

### 15.3 测试结果（实测 2026-12-22）

| 套件 | 结果 | 报告 / 日志 |
|---|---|---|
| `python tests/e2e_v08_bits.py`（新增） | **128 / 128 PASS**（78.5 s） | `tests/e2e_v08_bits_report.json`（`total=128, passed=128, failed=0`；`elapsed_s=78.5`；`page_errors=[] console_errors=[] known_pending_console=[] xz_page_errors=[] xz_console_errors=[]`；`screenshots=[51-bits-expanded.png, 52-bits-logic.png, 53-bits-xz.png]`） |
| `python tests/e2e_v07_wave.py`（未改） | **129 / 129 PASS**（72.9 s） | `tests/e2e_v07_wave_report.json` |
| `python tests/e2e_viewer.py`（1 行适配） | **247 / 247 PASS** | `tests/e2e_report.json` |
| `python web/_dev/e2e_full.py --suite all`（2 处适配） | **550 / 550 PASS**（284.9 s；counter 440 / sv 26 / xz 22 / uvm 28 / fail 34） | `web/_dev/e2e_full_report.json`、`web/_dev/_e2e_full_all.log` |
| `python tests/e2e_v07_source.py`（未改） | **78 / 78 PASS** | `tests/e2e_v07_source_report.json` |
| `python tools/sync_web_assets.py --check` | 由 lead 最后运行 | — |

**`e2e_v08_bits.py` 分组（128）**：A 启动/帮助/加信号 6；B 双击展开：行模型/DOM/顺序/不跳源码/toast 9；C 位值与 series 7；D 单击延迟/折叠/▸▾ 按钮/行菜单/模拟/1-bit/真实位行单击与 Enter 18；E 位行独立 offset 7；F 隐藏 3；G 逻辑输入与别名合法化 13；H 多 bit 派生父行 7；I 位行搜索 7；J 单删位/Del/折叠→error→恢复/重建重置 11；K 持久化 10；L 几何/全部折叠位/清空 7；M xz_demo 19；N 错误与截图 4。

### 15.4 关键实测值

- counter `tb.dut.q`（id `2`）展开 8 位 → 行 10（q + 8 bits + en）；`q[3]`=`[[0,'0'],[95000,'1'],[125000,'0']]`，`q[7]`/`q[4]`=`[[0,'0'],[105000,'1'],[125000,'0']]`，`q[0]` 13 段；t=95000 → `q[3]=1` 其余 0；105000（`8'hfe`）→ q[7..1]=1、q[0]=0；0 → 全 0；115000 → 全 1。
- offset：`q[3]` +25000 → 徽标 `+25000 ps`、父 `offset=0`；t=95000 读 70000→0、120000 读 95000→1、105000 读 80000→0（同刻父 `8'hfe`、q[2]=1）；`_nearestEdgeTick(q[3],120000)=95000`；`_resolveSnap` → tick 120000 / original 95000 / offset 25000 / valueText `1`；菜单右移一步 25000→33550。
- logic：`q[3]+en` → `q_3` / `en` → `expr:1 ƒ q_3 & en`（aliases `[q_3,en]`，paths `[tb.dut.q[3],tb.en]`，width 1；0→0, 60000→0, 95000→1, 110000→1, 130000→0）；`~q_7` → `expr:2`（0→1, 105000→0, 125000→1）；同名位 `dut_q_3`/`u_small_q_3`；删 q[5]/q[2] 不影响派生；折叠 → `输入信号已移除：q_3（tb.dut.q[3]）`；重展开 → `error=null` 值恢复。
- 持久化：11 行（q + q[7]..q[1] + en + expr:1 + expr:2）→ reload 后 11 行、7 个 `.is-bit-row`、`q[3]` offset 25000、`q[7]` hidden、`q[0]` 不复活、series 重算一致、派生恢复、reload 仅 1 个 `/api/wave/changes` 请求 `ids=2%2C*`（无 `#b`）。
- xz：`tb.meta_bus`（id `,`）4 位 → t=130000 `[3]=1,[2]=x,[1]=0,[0]=x`（`[2]/[0]` `.is-unknown`，父 `4'hx`）；`meta_bus[2]`=`[[0,'0'],[125000,'x'],[155000,'0'],[215000,'x'],[235000,'0']]`；`data_x` 8 位 5000 全 x、12000=`0,1,0,1,1,0,1,0`、92000=`1,1,0,0,0,0,1,1`；`tri_bus` 5000 全 z、22000=`1,0,1,0,0,1,0,1`、320000 全 z；`meta_bus_3 & meta_bus_2` → 0→0、130000→x、160000→0、220000→x；`meta_bus[2]` 搜 `x` → 2 处（125000、215000）。

### 15.5 截图（`docs/screenshots/`，1600×960）

| 文件 | 大小 (B) | 内容 / 来源 |
|---|---|---|
| `51-bits-expanded.png` | 188 114 | counter：q 展开 8 位、q[3] `+25000 ps` 徽标、q[7] 隐藏、en、`ƒ q_3 & en`、`ƒ ~q_7`；游标 120000（`e2e_v08_bits` H07） |
| `52-bits-logic.png` | 232 184 | 逻辑对话框：候选含 `q` 与 `q[7]…q[1]` 位行、`q[3]`+`en` 勾选、`= q_3`、公式 `q_3 & en`、预览 1 bit 示例 1（`e2e_v08_bits` G04） |
| `53-bits-xz.png` | 149 988 | xz_demo：`tb.meta_bus` 展开 4 位、视图 90000–180000、游标 130000 的 `1 x 0 x` 与 `.is-unknown`（`e2e_v08_bits` M19） |

### 15.6 已知限制与交给 lead 的事项

- **行为限制**（详见 `docs/03-viewer.md` §19.8）：折叠=删除位行 → 位级 `offset/hidden/radix/color` 不保留（重建继承父 offset、hidden 重置）；父子重排不联动、位行可拖走；仅一层、无位切片；派生父行位行无源码（toast）；真实位行跳源码指向父向量声明；`?signals=` 不恢复展开；x/z 父行值列仍 `4'hx`，只有位行逐位显示；未对 64/256 bit 或百万变化做压测；未在 8772 array_demo 上单独跑逐位断言；未加 `Shift+Enter`。
- **待 lead**：① `python tools/sync_web_assets.py`（本轮改了 `web/src/wave.js`、`web/index.html`；`web_assets/` 未动）；② 版本号 `0.7.0 → 0.8.0`（`pyproject.toml`、`src/wavebridge/__init__.py`、`web/index.html #app-version`），`e2e_v07_wave` A06 断言 `v0.7.0` —— 升级后该条需 lead 同步改为 `v0.8.0`（本轮未改该断言，故本轮 129/129 在未升版本时成立；v0.8 测试不断言版本号）；③ README / docs/11 / docs/12 由 lead 补；④ 桌面 exe 重建与 30-desktop 截图；⑤ `tests/qa` 与 `test_core + test_mcp` 未重跑（由 lead 汇总）。开发期日志：`tests/e2e_v08_bits_report.json`、`tests/e2e_v07_wave_report.json`、`tests/e2e_report.json`、`web/_dev/e2e_full_report.json`、`web/_dev/_e2e_full_all.log`。

---

## 16. v0.9 主题（界面配置：主色调主题，2026-12-22，task-20 / theme9）

> **范围**：用户需求「增加一个界面功能配置功能，主要是让用户能自己选择 GUI 主色调」。实现 6 套深色底预设（翠绿/青蓝/紫罗兰/琥珀/玫红/冰青）+ 任意 `#rrggbb` 自定义；顶栏调色板按钮 `#btn-theme` 与「界面配置」弹窗 `#theme-modal`（`theme.js` 自注入，不改 index.html 结构）；`style.css` 强调色变量化；`wave.js` 画布强调色读 CSS 变量并随 `wavebridge:theme` 重绘；`localStorage['wavebridge.theme.v1']` 持久化；`T` 快捷键；`window.__wavebridgeTheme` 调试钩子。

### 16.1 改动文件（仅本任务授权范围）

| 文件 | 状态 | 行数 / 规模 |
|---|---|---|
| `web/src/theme.js` | 新 | 617 行 / 28 254 B — 预设表、状态、持久化、变量写入、弹窗/按钮/帮助行注入、键盘、事件、调试钩子 |
| `web/src/theme.css` | 新 | 201 行 / 10 712 B — 弹窗、色块、取色器、错误条、预览、底部；全部用 `--accent*` 变量 |
| `web/style.css` | 改 | `git diff --numstat`：**+129 / −114**（99 处 `rgba(94,230,168,X)` → `rgba(var(--accent-rgb), X)`；39 处 `rgba(76,201,240,X)` → `rgba(var(--accent-2-rgb), X)`；`--blue→var(--accent-2)`；`:root` 新增 `--accent-rgb / --accent-2 / --accent-2-rgb / --accent-ink / --accent-soft / --accent-strong / --btn-*`；`.btn-primary` 走 `--btn-*`；`.tool-btn-logic`、`#btn-source-save`、`.trace-cur`、`.radix-switch button.is-active`、drop-target 提示、`tokFlash` 的深绿/浅绿改为 accent 变量或 `--accent-ink`） |
| `web/src/wave.js` | 改（仅强调色） | 净增约 27 行：`readThemeVar()`、`_accent/_accentRgb/_accent2Rgb` 按帧解析、`wavebridge:theme` 监听（构造/destroy）、12 处画布颜色 + 2 处注入样式；`PALETTE` / `X_COLOR` / `Z_COLOR` / 搜索黄 / 游标色 / 全部绘制与交互逻辑未动（同期 editor9 的数据追踪/位行改动保留，未回退） |
| `tests/e2e_v09_theme.py` | 新 | 770 行，55 条 checks |
| `tests/e2e_v09_theme_report.json` | 新（运行产物） | `total=55, passed=55, failed=0, elapsed_s=31.2` |
| `docs/03-viewer.md` | 追加 §20 | 20.1–20.12：文件/变量表/预设/自定义派生/入口交互/弹窗/wave.js/持久化与钩子/不动色/测试/截图/限制 |
| `web/_dev/TEST_REPORT.md` | 追加 §16 | 本节 |
| `docs/screenshots/54-theme-settings.png` | 新 | 239 072 B，1600×960 |
| `docs/screenshots/55-theme-violet.png` | 新 | 163 966 B，1600×960 |

**未改**：`web/index.html`、`web/app.js`（lead 加 `import('./src/theme.js')` + v0.9 帮助行）、`web/src/source.js`、`web/src/api.js`、`arraypanel.*`、`shell.*`、`src/**`、`README`、`docs/11`、`tests/` 其它文件（含 `e2e_v08_bits.py` / `e2e_v07_wave.py`）；未 commit。

### 16.2 实现要点

- **变量**：`:root` 默认 = 翠绿；`theme.js` 每次切换把 `--accent / --accent-rgb / --accent-2 / --accent-2-rgb / --accent-ink / --accent-soft / --accent-strong / --btn-*` 写到 `document.documentElement.style`，并设 `dataset.theme`。`--accent-rgb` 为 `r, g, b` 三元组，供 `rgba(var(--accent-rgb), α)`（style.css 99 处 + wave.js 注入样式/画布）。
- **6 预设**：`emerald #5ee6a8 / #4cc9f0`、`azure #4cc9f0 / #818cf8`、`violet #a78bfa / #c084fc`、`amber #fbbf24 / #4cc9f0`、`rose #fb7185 / #4cc9f0`、`ice #7dd3fc / #a78bfa`；各带深色 `onAccent`。**emerald 的 accent/accent2/ink/按钮渐变全部等于 v0.8 原字面量**（`#1f8f68/#146b4e/#2bb587/…`），默认外观零回归。
- **自定义**：`input[type=color]`（30 ms debounce 实时）+ hex 文本（`#rrggbb` 或裸 6 位；Enter/应用按钮）+ 校验（非法不应用、`role=alert` 报错、`.is-invalid`/`aria-invalid`）；`preset='custom'`、`accent2` 保持 `#4cc9f0`；`--accent-ink` 按对比度在 `#04150e`/`#f4f9ff` 中自动取；`--btn-*` 由 accent 向黑混合派生（非 emerald）。弹窗内实时显示 `对比度 x.x:1`（accent vs `#0d131b`），`<4.5` 标 `.is-low` 但仍允许应用（不限制用户选色）。
- **UI**：`#btn-theme` 注入 `.top-actions` 中 `#btn-help` 之前（15×15 调色板 SVG；实测子序列 `timescale-chip, btn-side, btn-log, btn-theme, btn-help`，与 lead 的 `#btn-side` 无冲突）；`#theme-modal`（`.modal.theme-modal`，`role=dialog aria-modal`，`aria-labelledby=theme-title`，`.theme-card` 600px）含：主色调 6 色块（`role=radiogroup` / `role=radio` / `aria-checked` / roving tabindex / 方向键切换 + `.is-active` + ✓）、自定义、预览（主按钮/PASS/链接/图标/进度条/3 行波形行）、恢复默认、说明。点击色块/取色/恢复立即生效并写 localStorage。关闭：×、遮罩、Esc、T、按钮 toggle、`__wavebridgeTheme.close()`；打开时焦点到当前项、关闭后回按钮；Tab 循环不逃逸。
- **键盘隔离**：`theme.js` 在 `document` capture 阶段处理 `T`（仅当无 modal/右键菜单/menubar、焦点非可编辑、无 ctrl/meta/alt、非 repeat；`app.js` 原无 `T` 绑定）与「弹窗打开时」的 Esc/T；弹窗内 bubble `stopPropagation`、弹窗外 `stopImmediatePropagation` → 弹窗打开时 `L` / `?` / `/` 不会在背后触发；输入框里按 `t` 不关弹窗，hex 输入框 Enter = 应用；关闭后 `?`、`L` 等旧快捷键正常。
- **`wave.js`**：`draw()` 开头每帧 3 次 `getComputedStyle` 解析（不按行/采样点调用）→ `this._accent/_accentRgb/_accent2Rgb`；linked 行底色、selected 行底色（accent-2）、吸附闪光线/三角/发光、拖拽插入线渐变/线/发光/端帽、注入 `.has-bits` 底色与 ▸ 颜色跟随主题；构造里 `document.addEventListener('wavebridge:theme', () => { this.scheduleDraw(); this.renderLabels?.(); })`，`destroy()` 移除。`theme.js` 切换时派发 `CustomEvent('wavebridge:theme', { detail:{preset,accent,accent2} })`。
- **持久化**：`localStorage['wavebridge.theme.v1'] = {preset, accent, accent2}`（`safeStorageGet/Set`）；模块顶层 `bootTheme()` 立即重放（首帧即主题，不闪绿）；`DOMContentLoaded` 后 `initThemeUI()` 注入 CSS/按钮/弹窗/帮助行。回读容错（坏数据回退 emerald / 有效 custom accent 恢复 custom）。
- **帮助行**：`theme.js` 检查 `#help-modal` 是否已含「界面配置」；lead 已在 `index.html` 写 v0.9 行 → 跳过，实测只出现 1 次。
- **调试钩子**：`window.__wavebridgeTheme = { current, set(id), setCustom(hex), reset(), presets(), open(), close(), toggle(), storageKey, eventName }`；未知 preset / 非法 hex 返回 `false` 且不改状态。

### 16.3 测试结果（实测 2026-12-22，Playwright headless，1600×960）

| 套件 | 结果 | 说明 |
|---|---|---|
| `python tests/e2e_v09_theme.py`（新增） | **55 / 55 PASS**（31.2 s） | 报告 `tests/e2e_v09_theme_report.json`：`page_errors=[]`、`console_errors=[]`、`known_console=[]`、`bad_asset_responses=[]`、`screenshots=['55-theme-violet.png','54-theme-settings.png']` |
| `python tests/e2e_v07_wave.py`（未改） | **129 / 129 PASS**（75.4 s） | 含 v0.7 H 组对比度 44 条全部通过 → 变量化未破坏文本可读性；其重拍的 42–45、48–50 已 `git checkout --` 恢复 HEAD；`tests/e2e_v07_wave_report.json` 被该次运行更新 |
| `python tests/e2e_v08_bits.py`（editor9/lead 适配 D 组后） | **128 / 128 PASS**（81.2 s） | 首轮在 D14 失败并超时（旧断言期望「1-bit 行双击仍跳源码」）；该套件 D 组适配 v0.9「双击 1-bit 行 = 跳转数据来源」新行为后复跑全过；重拍 51–53（可接受） |

**`e2e_v09_theme.py` 分组（55）**：A 入口/弹窗/键盘与隔离 14；B 6 预设 + 对比度读数 + 刷新持久化 8；C 自定义 8；D 恢复默认 + API 2；E 真实数据回归 11；F 截图 + 静态审计 + 幂等 + reset 9；G 错误 3。

**关键实测**：
- 默认：`--accent=#5ee6a8`、`--accent-rgb=94, 230, 168`、`--accent-2=#4cc9f0`、`--accent-ink=#04150e`、`dataset=emerald`、`preset=emerald`；`#btn-theme` `[1523, 41.5, 28, 28]`，紧邻 `#btn-help` 之前。
- 弹窗：`600×513.9 @ (500, 223)`，遮罩 `1600×960`，无滚动溢出；6 色块名 `翠绿/青蓝/紫罗兰/琥珀/玫红/冰青`；打开后焦点 = `.theme-swatch.is-active`；Esc/×/遮罩/T-toggle 关闭后 `hidden`、无 `.modal.is-open`、焦点回 `#btn-theme`；打开时 `L`/`?`/`/` 无效、Tab 循环、输入框 `t` 不关闭。
- 6 预设逐个：`--accent`/`--accent-rgb`/`--accent-2`/`--accent-2-rgb`/`--accent-ink`/`dataset`/active+aria-checked/localStorage 全匹配；`#btn-logic` 文字色 = accent（`rgb(...)`），对比度 emerald 10.43 / azure 8.69 / violet 6.32 / amber 9.93 / rose 6.45 / ice 9.86；切主题 `draw()` 计数 +1、`wave._accent` 同步。
- 6 预设 × 7 选择器对比度（`.panel-title` 13.39、`.row-scope` 6.69–6.96、`.row-val` 16.75、`.panel-hint` 7.55、`.source-meta` 7.68、`.tree-scope-name` 8.66、`#btn-logic` 6.32–10.43）**全部 ≥ 4.5**（最低 violet `#btn-logic` 6.32）。
- 自定义：`#ff7a45` → `#ff7a45`/`255, 122, 69`/`preset=custom`/无预设 active/`--accent-2=#4cc9f0`/ls 写入/`#btn-logic` `rgb(255, 122, 69)` 7.2:1；`#12`、`zzz` → 报错 `无效的颜色值：「…」。请输入 #rrggbb…` + `.is-invalid`/`aria-invalid=true`，主题与 ls 不变；裸 `00d4ff` → 规范 `#00d4ff` 并回填；`input[type=color]` 初值 = 当前 accent，`input` 事件 `#22c55e` → 30 ms 后生效、hex 同步、读数 8.2:1 非低；`#2b2b2b` → 1.3:1 `.is-low` 仍应用、`--accent-ink=#f4f9ff`；刷新后 custom 保持、弹窗回填、无 active。
- 恢复默认：`#5ee6a8`/emerald/`--btn-hi=#1f8f68`/`--btn-lo=#146b4e`/ls 更新；API `set('does-not-exist')=false`、`set('amber')`、`setCustom('#3b82f6')`、`setCustom('nope')=false`、`reset()`。
- 真实数据：加 `tb.dut.q` + `tb.en` → 2 行、值 `8'h00`/`0`；光标 60000；画布 `1249×348` 非背景像素抽样 > 300、颜色种类 > 8；单击 q 行名 → 源码 `counter.v:16` active + 行 `is-selected`；emerald `.tok.is-added` `rgba(94, 230, 168, 0.11)` → violet `rgba(167, 139, 250, 0.11)`；azure 选中行 inset shadow 与 active 行左边框 `rgb(129, 140, 248)`、选中底色 `rgba(129, 140, 248, 0.1)`；有数据切主题重绘 + `_accent=#4cc9f0`，光标/行/源码 active 不变；弹窗内切 amber 后行/光标/源码保持、`_accent=#fbbf24`、token 高亮 `rgba(251, 191, 36, 0.11)`；`scrollWidth==1600`；关闭后无遮罩残留；旧快捷键 `?`/`L` 正常。
- 静态审计：style.css 中 `rgba(94,230,168…)`=0、`rgba(76,201,240…)`=0；`#5ee6a8` 仅 1 处（`--accent` 定义）、`#4cc9f0` 仅 1 处（`--accent-2` 定义）；`rgba(var(--accent-rgb),…)`=105、`rgba(var(--accent-2-rgb),…)`=39；wave.js `PALETTE` 12 色顺序不变（`#ffd166,#5ee6a8,#4cc9f0,#c792ea,#ff8fb1,#ffa94d,#a3e635,#7aa2ff,#f78c6c,#5eead4,#e879f9,#facc15`）、`X_COLOR=#ff5d6c`、`Z_COLOR=#ff9f43`、搜索黄 `#ffd166` 在；`rgba(94/76…)` 字面量 0；注入位行样式用 `var(--accent-rgb)`/`var(--accent)`；`#btn-theme`/`#theme-modal`/`#wb-theme-css`/`#wb-bit-row-style` 各 1 个。
- 截图像素：54 与 55 均检出紫罗兰 `rgb(167, 139, 250)`（±26）像素（54 更多：色块+预览）。

### 16.4 截图（`docs/screenshots/`，1600×960，无 toast/菜单）

| 文件 | 大小 | 内容 |
|---|---|---|
| `54-theme-settings.png` | 239 072 B | 弹窗打开、紫罗兰已选：6 预设 + 自定义（取色器/hex/应用/对比度 6.9:1）+ 预览 + 恢复默认/说明；虚化背景是真实 counter（2 行 + 源码 + 游标 60000） |
| `55-theme-violet.png` | 163 966 B | 关闭弹窗后的整页紫罗兰：counter 两行波形（行色仍黄/绿）、游标 60000、源码 `counter.v` active 行 16（左边框紫粉）、选中行紫粉、`#btn-logic` 紫、tab/PASS 紫；无弹窗/菜单/toast |

### 16.5 缺陷、已知限制与交给 lead 的事项

- **回归首轮阻断（非主题，已由 editor9/lead 解决）**：`tests/e2e_v08_bits.py` 原 D14 期望「1-bit 行 `tb.en` 双击保持旧跳源码、无弹窗」；v0.9 `app.js::onRowActivate` 对 `from==='label-dblclick' && width===1` 改为 `traceFromRow(row)` 打开 `#trace-modal`（数据追踪需求），首轮 D14 断言失败，随后点击被 popup 拦截 30 s 超时（exit 2）。已上报 lead；D 组适配后复跑 **128/128 PASS**（81.2 s），故最终 v0.8 回归通过。本轮未改 `tests/e2e_v08_bits.py` / `app.js`。
- **联调发现**：`app.js` 初版 `import('./theme.js')` 路径错（app.js 位于 `/app.js`，相对解析 `/theme.js` → 404 被 catch 静默吞掉，主题模块不加载）；已告知 lead 改为 `./src/theme.js`，之后真实页面 55/55。
- **旧图**：v0.7 测试会重拍 `42–45`、`48–50`；首轮已 `git checkout --` 恢复 HEAD。其后 `48–50` 被其他成员/套件再次改写（非本任务）；`51–53` 由 v0.8 复跑重拍并保留（旧图不要求重拍，属可接受范围）。
- **限制**（详见 `docs/03-viewer.md` §20.12）：`index.html` 内联 SVG 品牌 logo/空态插图仍绿蓝；少量浅绿语义文字（`.uvm-chip.is-pass`、trace「已在波形」、`.tree-sig.is-added .tree-sig-name`、帮助 `<code>` 等）未变量化，非翠绿主题下仍偏绿；自定义时 `accent2` 固定青蓝（选中态不跟主色）；低对比自定义仅提示不阻止；无浅色/高对比度主题、无主题导入导出、无云同步；`color-mix` 仅 2 处装饰性 hover，主色/透明全部走 `rgba(var(--*-rgb), α)` 不依赖它；主题仅存本机 localStorage。
- **待 lead**：`python tools/sync_web_assets.py`（新增 `web/src/theme.{js,css}`、改 `web/style.css`/`web/src/wave.js`）；版本号 `v0.9.0`（`e2e_v07_wave` A06 版本断言已由 lead 适配为 129/129 通过）；README / docs/11 由 lead 写；桌面 WebView2 实机截图未拍（设计上同一 Chromium 内核生效）；`e2e_v07_source.py`、`e2e_viewer.py`、`web/_dev/e2e_full.py`、`test_core/test_mcp`、桌面 exe 由 lead 汇总。

## 17. v0.9 实时高亮与数据追踪（2026-12-22，task-21 / editor9）

> 写入范围：`web/src/source.js`（主）、新增 `web/src/editlive.js` / `web/src/editlive.css`、新增 `tests/e2e_v09_trace.py`、`docs/03-viewer.md` §21、本 §17、`docs/screenshots/56–59`（含额外 `57b`）。未改 `app.js` / `api.js` / `style.css` / `wave.js` / `index.html` / `src/**` / README / docs/11 / 旧 tests。未 commit。

### 17.1 交付文件（行数）

| 文件 | 行数 | 说明 |
|---|---|---|
| `web/src/source.js` | 2375（改前 1580） | + `import { fmtTime }` / `import { createEditHighlighter, EDIT_LIVE_MAX_LINES }` / `ensureSourceCss()`；构造参数 `getTraceContext` / `onTraceData`（可选，回退 v0.7）+ `_installTraceDebugHook`；构造字段 `getTraceContext/onTraceData/_lastTraceData/_traceTabsEl/_hl`；编辑：`_ensureHighlighter()`、`_onEditorInput`/`_syncEditorScroll`/`startEdit`/`_hideEditorDom` 接入 overlay；追踪：`traceToken(tok, span, opts)` 分支（Shift 强制旧、ctx 契约、tick=0 守卫）、`_traceOccurrenceFlow`（原 v0.7 流程原样迁入）、`_traceDataFlow`（请求→回退→宽结果合并→先跳转→单 toast / 多模态→`onTraceData`）、`traceDataAt`、`showTraceData`、`_traceTimescale/_fmtTraceTime/_fmtTraceValue/_bestOriginFor/_traceDataIsMulti`；模态：`_ensureTraceTabs/_hideTraceTabs/_setTraceTabActive/_switchTraceTab/_focusOccurrenceFor/_jumpToSrcEl/_activateTraceSrc/_buildTraceSrcCard/_renderTraceDataView`；`_onTraceKey` / `_onTraceFocusIn` / `_setTraceActive` 按 `.trace-src`/`.trace-occ` 分支；`_traceAddSignal` 兼容 `data.signals`；`closeTraceModal` 隐藏 tabs；`_bindTraceModal` tab/卡片/「在全部出处中查看」/双击卡片 事件。 |
| `web/src/editlive.js` | 175（新） | `EDIT_LIVE_MAX_LINES=3000`；`createEditHighlighter({wrap, textarea, highlight, maxLines})` → `{el, update, syncScroll, layout, destroy, degraded}`；DOM 构建全用 `createTextNode`/`textContent`；ResizeObserver + resize；>3000 行降级；按需注入 `editlive.css`。 |
| `web/src/editlive.css` | 332（新） | 编辑 overlay 样式（仅 `#code-editor-wrap.is-live`：透明字形/可见 caret/选区色/overlay 同字体同 padding/降级）+ 「信号追踪（数据）」视图全部 `.trace-tabs` / `.trace-src*` / `.trace-data-*` / `.trace-multi-note` / `.trace-cond*` 样式。 |
| `tests/e2e_v09_trace.py` | 1331（新） | 91 条断言；私有后端（temp counter + xz_demo，ephemeral 端口）；输出 `tests/e2e_v09_trace_report.json` 与 5 张截图。 |
| `docs/03-viewer.md` | 追加 `## 21.`（约 +180 行） | 数据感知追踪语义/契约/视图/API/差异/限制 + 实时高亮 + 测试数字 + 截图 56–59。 |
| `web/_dev/TEST_REPORT.md` | 追加 `## 17.` | 本文件。 |
| `docs/screenshots/56-edit-live-highlight.png` | 160 049 B | 编辑实时高亮（注释/数字/类型/关键字着色，光标在编辑区，未保存标记）。 |
| `docs/screenshots/57-trace-data-jump.png` | 158 300 B | counter 25000 双击 `q` → 跳 `rtl/counter.v:45`（行/token 闪烁）+ 底部信号追踪 badge 4。 |
| `docs/screenshots/57b-trace-data-sheet.png` | 166 604 B | 额外：底部「信号追踪」sheet 列出 4 候选（最佳 :45 / 候选 :42 / tb.u_small.q / tb.q 无来源）。 |
| `docs/screenshots/58-trace-data-modal.png` | 231 095 B | 「信号追踪（数据）」模态：2 tab、摘要、多源头提示、4 卡片（★ 最佳来源、条件/RHS/原因/按钮）、右列 3 信号。 |
| `docs/screenshots/59-trace-data-xz-or-fallback.png` | 187 959 B | xz_demo `parity` 无 best → 回退旧「全部出处」模态（`代码追踪 · parity`，1 条声明）。 |

### 17.2 关键实现决定

1. **只写约定内文件**：`index.html` 一字未改（tab 按钮与数据视图均由 `source.js` 在 `#trace-card` 内注入）；主题色值不硬编码（overlay 用 `style.css` 的 `.syn-*` 与 `var(--accent)`）。
2. **契约**：`getTraceContext(text)`（带 token 文本）返回 `{tick, signalPath, signalName}`；`source.js` 仅当 `tick != null && signalPath && signalName === text` 走数据追踪。`traceDataAt` 不受此限。构造参数名与 app.js 注入一致（`getTraceContext` / `onTraceData`），同时保留实例属性可覆盖（旧测试/调试可替换）。
3. **tick=0 守卫（重要）**：`e2e_v07_source.py` 的 E 段在加入并选中 `tb.dut.q`、波形游标仍为 0 时再次双击 `q` token，期望旧「全部出处」模态。数据语义上 t=0 的 `prev=null`（无前值 → 无"从哪来"；且 reset 分支与正常分支 RHS 都为 0、两者 match），因此 `trigger==='token'` 且 `transition.prev==null` → 旧视图。`traceDataAt` / 1-bit 行双击不受限。E13 固化。
4. **先 reveal 再弹模态**：`_jumpToLoc` 内部 `closeTraceModal()`，故 `_traceDataFlow` 先 `await _jumpToLoc(best…)`，再用 `_traceSeq === seq+1` 校验（没被新追踪抢占）后设 `_trace` 并（多源头且 `openModal!==false`）开模态。`_openTraceModal()` 记住的 `_traceLastFocus` 为当前焦点（此时在源码/模态卡片均可）。
5. **多源头**：`origins.length>1` 或「1 个 origin 但 >1 个带 origin 的 signal」。token 双击先窄请求（带选中行 `signal`）再宽请求（不带 `signal`）合并兄弟实例；`best` 与排序保持后端结果。单源头只 toast（含 file:line + stmt + RHS 原因）。
6. **best 高亮按 `origin_id`** 而非 file:line（否则 `tb.u_small.q:45` 会被误标 ★）；`data-origin-id` 同时写入 DOM。
7. **`openModal:false`**（lead 的 shell「追踪选中行」用）：多源头也不弹 `#trace-modal`，仍跳 best、仍 `onTraceData` 喂底部 sheet；lead 在 shell 里的 `if (res.multi && modal open) closeTraceModal()` 兜底保留，两者兼容（E15 实测 modalOpen=false、cards=0、sheet 有 4 候选、badge=4）。
8. **`showTraceData(data)`**：不请求、不跳转、不做宽合并；按传入 `signals` 渲染（单 origin 也显示），设置 `_trace={mode:'data',…}` 并开模态；E14 验证。`_lastTraceData` / `window.__wavebridgeTrace.lastData` 同步。
9. **编辑 overlay**：textarea 保持 z-index 2 在最上（原生输入/光标/选区/IME/撤销），字形透明；`<pre id="code-editor-hl">` z-index 1 在下，位置/尺寸按 textarea `offsetLeft/offsetTop/clientWidth/clientHeight` 同步；仅 `input` 时同步全量重分词（复用 `highlightRanges`，不导出不改签名）；滚动用 `pre.scrollTop/Left = ta.scrollTop/Left`（`overflow:hidden` 可程序滚动）；`Enter/input/paste/fill/Tab` 均触发；`_hideEditorDom` 统一 `destroy()`。
10. **安全**：overlay 与数据视图/occ 视图均不用未转义 `innerHTML`——overlay 用文本节点；卡片文本用 `el(..., {text})` / `textContent`；RHS 高亮按 `lastIndexOf(rhs)` 纯文本切片。

### 17.3 测试结果（实测 2026-12-22，本机）

| 套件 | 结果 | 耗时 | 报告 / 日志 |
|---|---|---|---|
| `python tests/e2e_v09_trace.py`（新增） | **91 / 91 PASS** | 38.2 s | `tests/e2e_v09_trace_report.json`（`total=91 passed=91 failed=0`；`page_errors=[] console_errors=[] xz_page_errors=[] xz_console_errors=[]`；`screenshots=[58,57,57b,56,59]`） |
| `python tests/e2e_v07_source.py`（未改，私有后端） | **78 / 78 PASS** | — | `tests/e2e_v07_source_report.json`（首次因 tick=0 在 E 段失败 59/60+1 FATAL；加 tick=0 守卫后 78/78，未改旧测试） |
| `python tests/e2e_v08_bits.py`（lead 已更新 A02/D14；live 8765/8767） | **128 / 128 PASS** | 81.9 s | 本 agent 实跑日志（`--shots`/`--report` 指向 temp，未覆盖仓库报告） |
| `python tests/e2e_v07_wave.py`（未改；live 8765/8767） | **129 / 129 PASS** | 75.1 s | 同上（temp 输出） |
| `e2e_viewer.py` / `e2e_full.py` | 未跑（lead 汇总） | — | — |

**`e2e_v09_trace.py` 分组（91）**：A 12（API 语义）；B 5（boot + ctx 契约）；C 16（token 双击 → 自动跳转 + 模态/摘要/4 卡片/唯一 ★/候选/分组/右列/截图 58）；D 9（键盘/点选/全部出处 tab 惰性加载 + 定位 + 切回/Enter/按钮/关闭无残留）；E 15（Esc 保留跳转 + badge + sheet + 截图 57/57b + Shift 强制旧 + tick=null + 名字不匹配 + 宽结果 + traceDataAt(tick:null) + 1-bit 行 `tb.en` + 游标 60000 无跳变 + tick=0 守卫 + showTraceData + shell 追踪选中行）；F 9（xz：meta_q 单源头 toast 无模态 / parity 无 best 回退旧视图 + 截图 59 / data_x 数据追踪 / 错误与截图）；I 24（编辑：结构/盒模型/透明+caret/文本一致/同色/str+macro+sys/输入中文注释+数字+类型/gutter+dirty/滚动/截图 56/显式 scroll/Tab/选区/XSS ×2/IME fill/3002 行降级/Esc/磁盘/Ctrl+S/新只读视图/磁盘与 API 一致/保存后追踪仍可用）。

说明：`e2e_v08_bits.py` 的 128 与 `e2e_v07_wave.py` 的 129 是在 live 8765/8767（lead 重启的 v0.9 后端）上实跑；为避免覆盖 lead 统一汇总用的报告与截图，显式传了 `--shots`/`--report` 到临时目录。

### 17.4 已知限制与交给 lead 的事项

- **限制**（详见 `docs/03-viewer.md` §21.4）：数据追踪仅覆盖简单过程/连续赋值 LHS 与 RHS 子集、`if/else` 条件；`case/for/generate/数组元素/多 driver` 无 origin；时钟沿用 tick-1 启发式；t=0 不自动跳；编辑高亮 >3000 行退化、整文件全量重绘、仅 Chromium 验证；`#trace-modal` 非严格 focus-trap；未跑 `e2e_viewer`/`e2e_full`/`tests/qa`/`test_core`/`test_mcp`。
- **与新 app.js/shell 的联调已通过**：`getTraceContext(text)` 带参调用；`traceContextFor` 回退同文件行；`onTraceData(data, meta)` 更新 `#dock-trace-badge`（=4）与 `#sheet-trace`；1-bit `tb.en` 行双击 → `tb/tb.v:88`、`信号追踪 · en`、2 origins（E11/E11a）；`traceDataAt({openModal:false})` 不弹模态（E15）。`tests/e2e_v07_source.py` 未改即 78/78。
- **未做/由 lead**：`web_assets` 同步（`python tools/sync_web_assets.py`）、版本号、README / docs/11、桌面 exe 重建、`e2e_viewer` / `e2e_full` 统一重跑、commit。
- 新增文件：`web/src/editlive.js`、`web/src/editlive.css`、`tests/e2e_v09_trace.py`、`tests/e2e_v09_trace_report.json`、`docs/screenshots/56-edit-live-highlight.png`、`57-trace-data-jump.png`、`57b-trace-data-sheet.png`、`58-trace-data-modal.png`、`59-trace-data-xz-or-fallback.png`。

---

## 18. v0.9 shell：底部 sheet / 可收起波形 dock / 右侧 PowerShell 终端侧栏（2026-12-22，lead / v0.9.0）

### 18.1 范围与数字
| 套件 | 结果 | 耗时 | 说明 |
|---|---|---|---|
| `tests/e2e_v09_shell.py`（新） | **74/74** | ~105 s | 真实 8765 + 8771；sheet / 收起 / 日志停靠 / 编译 / 信号追踪 sheet / 数据追踪 token 双击 / 终端侧栏 / 布局 / 持久化 |
| `tests/e2e_v09_theme.py`（theme9） | 55/55 | 31.0 s | §16 |
| `tests/e2e_v09_trace.py`（editor9） | 91/91 | 38.2 s | §17 |
| `tests/e2e_viewer.py` | 247/247 | ~200 s | 未改；浮层日志、`#btn-log`/`L`、GTKWave 移除等全部仍过 |
| `web/_dev/e2e_full.py --suite all` | **550/550** | 292.2 s | counter 440 / sv 26 / xz 22 / uvm 28 / fail 34；未改 |
| `tests/e2e_v07_wave.py` | 129/129 | 73.8 s | 仅 A06 版本号 → v0.9.0 |
| `tests/e2e_v07_source.py` | 78/78 | ~60 s | 未改（`tick=0` 守卫保证旧视图） |
| `tests/e2e_v08_bits.py` | 128/128 | 80.1 s | A02 帮助文案 + D14 适配 v0.9 1-bit 行双击=数据追踪 |
| `tests/qa` | 209 | 50.3 s | 未改 |
| `test_core + test_mcp` | 26 | 11.3 s | 未改 |

`sync_web_assets.py` → copied 20 files（新增 shell/editlive/theme 的 js+css）；`--check` in sync (20 files)。

### 18.2 新增/修改文件（shell 部分，lead）
- 新 `web/src/shell.js`（~900 行，`initShell()` 由 app.js 调用；自注入 `shell.css`）与 `web/src/shell.css`（~430 行）。
- `src/wavebridge/term.py`（新，~330 行，TermManager/TermSession，PowerShell line-mode + 新窗口）；`src/wavebridge/datatrace.py`（新，~700 行）；`session.py`（+`trace_data` / `compile_payload`，`import re`）、`server.py`（`/api/trace-data`、`/api/compile`、`/api/term/start|input|output|stop|window|list`，HEAD known sets）。
- `web/src/api.js`：`getCompile`、`traceData`、`termStart/termInput/termOutput/termStop/termWindow`。
- `web/app.js`：`import { initShell }`、动态 `import('./src/theme.js')`、`openLog({docked})`/`closeLog` 停靠支持、`traceContextFor(text)` + `onTraceData` + `traceFromRow`、`onRowActivate` 1-bit 行双击→`traceFromRow`、`window.__wavebridge` 新增 `toast`/`traceFromRow`/`traceCurrentRow`/`log{…}`、boot 末尾 `initShell`。
- `web/index.html`：顶栏 `#btn-side`；帮助新增 v0.9 小节 + 更新 v0.8 的 1-bit 双击文案；`#app-version` v0.9.0。
- `tests/e2e_v09_shell.py`（新，74 checks）、`tests/e2e_v09_shell_report.json`、`tests/e2e_v08_bits.py` D14/A02、`tests/e2e_v07_wave.py` A06、`tests/e2e_v07_source.py` 版本号、docs/03 §22、docs/11 §4.8、README、DESKTOP-README、07-testing、08-roadmap、screenshots 60–65。

### 18.3 缺陷与处理（v0.9 联调）
1. **theme import 路径**：最初 `import('./theme.js')` 相对 `/app.js` 解析成 `/theme.js` → 404 被 catch 吞 → `theme.js` 没加载（`#btn-theme` 不出现）。改为 `import('./src/theme.js')`；theme9 复测 55/55。
2. **shell trackSelectedRow 与 traceDataAt 的弹窗**：`追踪选中行` 走 `traceDataAt({openModal:false})`；早期 editor9 实现未消费 `openModal`，多源头时弹窗盖住 sheet 导致点击被拦截 → editor9 已按 `openModal:false` 直接不弹模态，shell 保留“多源头时若模态仍开着则 `closeTraceModal`”的兜底。
3. **1-bit 行双击语义冲突**：v0.9 一开始把行双击也接数据追踪 → `e2e_v08_bits.py` D14（断言旧跳声明）失败连锁超时（theme9 报告）。决定：**保留 v0.9 行为**（1-bit 行双击 = 数据追踪，符合用户“双击跳转到当前光标数据对应的来源”）；改写 D14（游标 25000 双击 `tb.en` → `tb/tb.v:88`、`信号追踪 · en`、2 origins、不展开位），A02 帮助文案同步；`e2e_v08_bits` 128/128。
4. **终端中文乱码**：PowerShell 子进程 stdin 按系统 ANSI 代码页（cp936）解码，而 python UTF-8 写入出现 `涓枃`。修：`term.py` 启动后设 `[Console]::OutputEncoding = UTF8` + stdout 按 UTF-8 增量解码；stdin 用 `GetACP()` 对应代码页（`cp936`）编码；同时不再把输入回显进输出流（侧栏自己 echo `PS>`）。HTTP 探针：`Write-Output "中文 test ok"; 1+1` → `中文 test ok\r\n2`。
5. **终端 ↑ 历史**：ArrayUp 方向实现反了（第一次按没反应）→ `histMove` 重写（hi=-1 表示不在浏览；↑ 取最新并向前，↓ 向后，越过末尾清空）。
6. **编译行 class 前缀**：`row.className = \`compile-line ${lvl}\`` 生成 `warn` 而非 `is-warn` → 改用 `levelClass(lvl)`；实测 34 条 `.is-warn`。
7. `#theme.js` 由动态 import → 若文件缺失仅 warn 不影响应用（但测试要求主题存在）。
8. 单屏切换：重建后 exe 首次按旧 `desktop.json`（副屏坐标）落到主屏 26,27 2508×1489 → lead `SetWindowPos` 到 70,40 2400×1425，重写 `desktop.json` = `{width:1600,height:950,x:47,y:27}`（logical）。

### 18.4 真实 exe（WebView2 CDP）实测（v0.9.0，2400×1425 窗口）
- 底栏 `v0.9.0`；`#dock-tabs` = 波形/日志/编译/信号追踪；`#btn-side`、`#btn-theme` 存在；`--accent` 默认 `#5ee6a8`。
- 加 `tb.dut.q`、游标 25000、选中行、打开 `rtl/counter.v` → 双击 `q` token → 源码自动跳到第 45 行（`q <= q_next;`），`信号追踪 · q` 模态 4 张候选卡，底部 `信号追踪` sheet 4 张卡 + `✓ 已自动跳转到最佳来源 rtl/counter.v:45 — RHS 求值 = 1`。
- 侧栏：启动 PowerShell → `Write-Output "exe-term-ok 中文"` 回显含中文；`Get-Location` → `…\examples\counter`；关闭侧栏 → hidden、term 仍 alive；重开同一会话。
- 主题：`#btn-theme` 打开，6 预设；选 violet → `--accent=#a78bfa`；`__wavebridgeTheme.reset()` → `#5ee6a8`；刷新/重启持久化（WebView2 用户数据）。
- 桌面截图：`docs/screenshots/30-desktop-picorv32.png`（更新为 v0.9 窗口：源码 45 行 + 信号追踪 sheet 4 候选 + 右侧 PowerShell 会话 + `v0.9.0`），另存 `65-desktop-v09.png` 同图。截图 30 文件名沿用历史名（实际 run = counter/demo）。
- 编辑实时高亮在 exe 上由同一 Chromium 内核 `web_assets` 提供（未单独 CDP 截图，Chromium e2e 56 已覆盖）；`src/wavebridge/term.py` 的「新窗口」在 exe 下未实弹（Chrome e2e 打桩验证 API 调用与 toast）。

### 18.5 未做 / 留给后续
- 侧栏宽度拖拽手柄；终端多标签/复制按钮/PTY；`/api/compile` 多文件 `texts` 内联；`#trace-modal` 的 focus-trap；`e2e_v09_shell` 里 `新窗口` 只打桩；`65-desktop-v09.png` 与 30 重复（可只留 30）。

---

## 19. v0.10：VS Code 风格 / 终端简化 / 无限实时高亮 / 只跳最优 / 菜单主题 / 限制清理（2026-12-23，v0.10.0）

### 19.1 数字
| 套件 | 结果 | 备注 |
|---|---|---|
| `tests/e2e_v10_style.py`（新，shell10） | **99/99**（50.8 s） | VS Code 风格客观检查 + 对比度 + 自动启动终端 + 5 张截图 66–70 |
| `tests/e2e_v09_trace.py`（edit10 重写） | **101/101**（29.6 s） | 无限高亮（4002/20002 行）+ 只跳最优不弹模态 + 信号追踪 sheet |
| `tests/e2e_v09_theme.py`（lead 改） | 59/59（33.1 s） | 菜单 视图→主色调 ▸ / 界面配置… / T；无 #btn-theme |
| `tests/e2e_v09_shell.py`（lead 改 C/G/F/H） | 77/77 | 底部日志 sheet（无 btn-log）、终端自动启动、F 段不弹模态 |
| `tests/e2e_v08_bits.py`（edit10 改 D14） | 128/128（80.1 s） | 1-bit 行双击→数据追踪（无模态，sheet 2 origins） |
| `tests/e2e_v07_wave.py`（lead 改 A06/H02b） | 129/129（72.8 s） | 版本 v0.10.0；日志对比度用 `#dock-tab-log` |
| `tests/e2e_v07_source.py` | 78/78 | 未改 |
| `tests/e2e_viewer.py`（lead 改 log/menubar） | 247/247 | 日志改底部 sheet；视图菜单两项子菜单（主色调/时间单位） |
| `web/_dev/e2e_full.py --suite all`（lead 改 I/S/U/F） | **551/551**（291.4 s） | counter 441（+I20：#btn-log 已移除）/ sv 26 / xz 22 / uvm 28 / fail 34 |
| `tests/qa`（lead 改 1 处） | 209 passed | XSS 日志测试改用 `#dock-tab-log` |
| `test_core + test_mcp` | 26 passed | 未改 |
`sync_web_assets` in sync (20 files)；版本 0.10.0（index.html / __init__.py / pyproject.toml）。

### 19.2 改动清单（lead）
- `web/app.js`：`toggleLogSheet()`（L / 视图→日志 = 切底部日志 sheet）；视图菜单 + `主色调 ▸`（6 预设 + 自定义颜色…）+ `界面配置…`(T)；Esc 关日志 sheet；`renderLog` 更新 `#dock-log-dot` + 旧 `#log-error-dot`；失败 run 自动开底 sheet；`traceFromRow` 保留；`__wavebridge` 增 `traceFromRow/traceCurrentRow/log`。
- `web/index.html`：删 `#btn-log`（含 `#log-error-dot`）；删 `#btn-theme`（由 theme.js 注入过）；帮助：L=切底部日志 sheet、视图菜单主题入口、v0.9 小节；`#app-version` v0.10.0。
- `web/src/theme.js`：`injectButton()` 不再创建 `#btn-theme`（仅当宿主已有按钮时绑定）；`injectModal` / `T` / `__wavebridgeTheme` 不变。
- `web/src/shell.js`：`updateTrace` 有候选时自动 `showSheet('trace')`（收起态先展开）；`updateLogBadge` 空实现（dot 由 renderLog 更新）；`showSheet('log')` 也写 `data-sheet="log"`（shell10）。
- `web/src/wave.js`：`searchSeries(..., limit=0)` 去掉 500 上限；`_renderSearchResults` 2000 行窗口 + 说明；`_updateSearchCount` `共 N 处匹配 · 当前 i / N`。
- `web/app.js`：`getLog({tail: 50000})`（原 800）。
- `web/src/arraypanel.js`：任意维（末两维为网格，其余为切片）。
- `src/wavebridge/session.py`：`compile_payload` 增 `texts`（全部 compile 日志全文）。
- `web/src/editlive.js` / `.css`、`source.js`：见 edit10（可见行窗口 + 增量渲染，去 3000 上限；`_traceDataFlow` 只跳 best 不弹模态、始终 onTraceData、多源头 toast；`data._tok` 供 sheet「全部出处…」）。
- `web/src/shell.js` / `shell.css` / `style.css` / `theme.css`：见 shell10（VS Code 风格大节 + 终端自动启动/极简；compile 全行；`c.texts[fname]`）。
- 测试适配：`e2e_v07_wave.py`（A06 v0.10.0、H02b `#dock-tab-log`）、`e2e_v08_bits.py`（D14/A02）、`e2e_v09_trace.py`（重写）、`e2e_v09_theme.py`（菜单入口）、`e2e_v09_shell.py`（A03/C/F 段/G 段/H04-05）、`e2e_viewer.py`（log、视图菜单两项子菜单、label max canvas 宽差容差）、`e2e_full.py`（I 段重写 + S21/22、U03/04/09/20、F03/04/27/28、A13）、`tests/qa/test_qa_perf_security.py`（日志打开方式）。
- 截图：66–70 新增；54–57b/59–61b/63/64/30 重拍；58 改名 `58-trace-sheet-candidates.png`；删除 62、65、旧 58。
- docs：README、docs/03 §23、docs/11 §4.9、DESKTOP-README、07/08。

### 19.3 缺陷与处理
1. **theme import 已稳**；`injectButton` 去掉后 e2e_v09_theme 多处 `#btn-theme` 断言改菜单/`__wavebridgeTheme`；帮助里「界面配置」出现 2 次（新帮助行 + theme.js 注入行）→ index 帮助文案改为不含「界面配置」→ A14 恢复 1。
2. **e2e_v09_shell** C11 因日志 sheet 盖住 `.wave-head` 不可点 → 改为直接 Esc；G 段按自动启动/重试条重写；J03 截图名改为 60/61/63/64（终端图归 68）。
3. **e2e_v07_wave** H02b 仍 `#btn-log` → `#dock-tab-log`；A06 版本号 → v0.10.0。
4. **e2e_viewer**：`labels keyboard` 断言 `canvas.w == 1600-30-640`（旧 chrome 30px）在 VS Code 风格下边框/滚动条变窄（canvas=949，640 时）→ 改为 `0 <= 1600-640-canvas <= 40`；视图菜单 `.has-sub` 现在有 2 个 → 明确 `has_text="时间单位"`；键盘 ↓×4 到时间单位。
5. **e2e_full**：`#btn-log` 全部改为 `#dock-tab-log`/L；U/F 的 overlay 关闭断言改为「hidden + 回 波形」；`#log-error-dot` → `#dock-log-dot`；I 段新增 I20（#btn-log 移除）；counter 441 条。
6. **QA** XSS 测试 `#btn-log` → `#dock-tab-log`。
7. **终端中文**（v0.9）：stdin ANSI 代码页 cp936 + stdout UTF-8（保留）；v0.10 终端加 in-flight 防重入与停止后丢弃在途结果（shell10）。
8. **`#term-stop`** 移到 header 且默认 hidden（运行中显示）→ G 段按此断言。

### 19.4 真实 exe（WebView2 CDP，v0.10.0，2518×1516 最大化单屏）
- 底栏 `v0.10.0`；`.app` 背景 `rgb(30,30,30)`；`#btn-log`/`#btn-theme` 不存在、`#btn-side` 存在；dock tabs 波形/日志/编译/信号追踪。
- 加 clk/q/en/q_next，游标 25000、选中 q、打开 `rtl/counter.v`、双击 `q` → 跳 45 行、`#trace-modal` hidden、`data-sheet=trace`、底部 4 张候选卡。
- `#btn-side` → 自动启动 PowerShell（`tee45c24d92`）；`Write-Output "exe-v10-ok 中文"` 回显正确；prompt `PS …\examples\counter>`。
- 视图菜单 → 主色调 ▸ → `翠绿/青蓝/紫罗兰/琥珀/玫红/冰青/自定义颜色…`；选青蓝 → `--accent=#4cc9f0`；reset 回 `#5ee6a8`。
- 截图：`docs/screenshots/30-desktop-picorv32.png`（v0.10 exe：VS Code 风格、源码 45 行、底部信号追踪 sheet 4 候选、右侧自动启动的 PowerShell 显示中文回显、状态栏 `v0.10.0`）。

### 19.5 未做 / 已知限制
- 逻辑表达式子集未扩展（`?:`/移位/归约等仍不支持；数据追踪求值器支持）。
- 终端：无 PTY（新窗口可替代）；刷新不挂接旧会话；无侧栏宽度拖拽。
- 编译/日志极大文件未压测；数组单元格固定 hex；侧栏单会话。
- 遗留：`tests/qa/_evidence/perf.json` 可能被 QA 刷新（时间数字）；`web/_dev/_e2e_full_all.log` 为本轮输出。
