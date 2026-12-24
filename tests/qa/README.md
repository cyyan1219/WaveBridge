# WaveBridge 独立 QA 测试套件（`tests/qa/`）

> 本目录由独立 QA 编写（不是实现作者），只验证外部可见行为；不修改 `src/`、`web/`、`examples/`、已有
> `tests/test_core.py` / `tests/test_mcp.py` / `tests/e2e_viewer.py`。
> 结果与缺陷清单见 [`docs/_research/qa-report.md`](../../docs/_research/qa-report.md)，
> 测试策略/覆盖矩阵/实测数据见 [`docs/07-testing.md`](../../docs/07-testing.md)。

## 如何运行

```powershell
# 在仓库根目录
$env:PYTHONPATH = "D:\dsh\verilog仿真器\src"   # 或你的仓库路径\src
python -m pytest tests/qa -q
```

- Python 3.14 / Windows 11 上全量约 **93 秒**（209 个用例）；全部用例只写 `pytest` 临时目录，
  不会改动仓库里的 `examples/*/runs` 或 `docs/screenshots`。
- 单独跑某个文件：`python -m pytest tests/qa/test_qa_vcd.py -q`。
- 浏览器 XSS 用例（`test_qa_perf_security.py::test_viewer_renders_malicious_...`）需要本机
  Chrome/Edge（Playwright 驱动）；找不到浏览器时自动 `skip`，其余用例不受影响。
- `golden` 基线依赖：Icarus Verilog 12.0（`D:\program\iverilog\bin`，`adapters.find_tool` 自动发现）、
  `pyslang`、`mcp`、`playwright`；GTKWave 的 `fst2vcd`/`vcd2fst` 若缺失，相关 FST 用例会失败（本机已装）。
- 回归示例（`test_examples_regression_runs`）会把 `examples/{counter,sv_features,xz_demo}` 复制到
  `tmp_path` 再跑，不会在 `examples/` 里留下新 run。
- 本目录的 `_evidence/` 保存了 QA 运行证据：`perf.json`（性能数字）、`pytest-qa.txt`（最终一次全量输出）、
  `counter.json` / `sv_features.json` / `xz_demo.json` / `uvm_hello.json`（示例 `--json` 输出）。

## 文件布局

| 文件 | 关注点 | 用例数 |
|---|---|---:|
| `conftest.py` / `qa_helpers.py` | 共享 fixtures：临时项目/run 构造、HTTP 客户端、临时 viewer server | – |
| `test_qa_vcd.py` | VCD 解析：同时间戳多值、`$dumpoff/$dumpon/$dumpall/$comment`、多行 header、别名 id、generate scope、空/损坏文件、`max_changes`、非零起始、时间戳回退、>2^31 时间、real/string、timescale、关键字 id / 转义标识符、超宽总线 | 29 |
| `test_qa_wave.py` | `WaveData`：`changes_in` carried-in 边界、`value_at` 边界、`sample` 空/重复/无序/负时间、`edges` 1-bit/多 bit/x/z、`stats` transitions 窗口边界、`resolve` 歧义、`search`/scope/自然排序、`changed_signals` | 37 |
| `test_qa_http.py` | HTTP API：session/signals、changes 的 ids/window/`max` 精确边界、value/stats/edges 参数、`POST /api/wave/sample` 各类坏 body、log tail/grep/errors_only、code/source-index、静态白名单与路径穿越、HEAD/405、gtkwave、reload、并发 reload 竞态与多服务器隔离 | 44 |
| `test_qa_logparse.py` | 日志解析：plain/UVM verdict、汇总缺失/畸形/带行尾注释、summary 与消息计数不一致、零计数提示误报、错误/警告行分类、长行截断、UTF-8 | 50 |
| `test_qa_run_cli.py` | run/config/CLI：不存在项目/空项目/缺源文件/坏 JSON/坏字段/未知 backend/未知 top/编译错误/超时；`run.json` 契约与 BOM；FST 真魔数；run_id 冲突；defines/include_dirs；通配 sources；`list/info/log/src/wave` 坏参数与缺 run 的退出码 | 23 |
| `test_qa_indexer.py` | 索引：regex 回退与 pyslang 的 targets 一致性（counter）、parameter/task 形参不误标、非 ASCII 行字符列、CRLF/tab 位置、单/多实例映射、生成块限制、`/api/source-index` 契约 | 11 |
| `test_qa_mcp.py` | 官方 stdio MCP 客户端：tools/list schema、未知 run、无波形/坏波形 run、缺 signal、`get_log` tail、`find_first` 校验、`dump_wave_table` 边界、`get_edges`/`search_log` 边界、`compare_runs`、`run_project` 错误、`launch_viewer` 复用 | 13 |
| `test_qa_perf_security.py` | 性能冒烟（~5 万条存量变化、50 信号，解析/查询/HTTP 计时写到 `_evidence/perf.json`）+ Playwright XSS 回归（恶意注释/信号名/日志行必须按文本渲染） | 2 |

## 约定

- 已知未修的缺陷用 `@pytest.mark.xfail(reason="QA-xx: ...", strict=False)` 标注，**不纳入 pass 断言**；
  当前套件 **0 xfail / 0 skip**（首轮发现的缺陷均已由 lead 修复并经 QA 复核，见 `qa-report.md`）。
- 依赖可选组件的用例用 `pytest.importorskip` / 条件 `skip`，不因缺浏览器/包而 fail。
- 测试优先断言“用户可观察结果”（HTTP 状态/JSON/退出码/渲染文本），不测私有函数；对实现细节
  （如 token 具体数量）只在契约或回归保护需要时断言，并在注释里写明原因。
- 新增缺陷请先写最小复现，再在 `docs/_research/qa-report.md` 登记 `QA-xx` 编号并修复测试断言。
