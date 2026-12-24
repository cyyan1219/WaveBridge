# 如何新增一个界面语言

这个文件夹里每种语言一个 JSON 文件（UTF-8，无 BOM）：

| 文件 | 语言 |
|---|---|
| `zh-CN.json` | 简体中文（默认） |
| `en-US.json` | English |

**新增语种不需要改代码**：把 `en-US.json` 复制为例如 `ja-JP.json`，改 `code` / `name` / `nativeName`，
再把 `strings` 里每一项的中文键对应的值改成你的语言，重新打开（或刷新）WaveBridge，
在 **设置 → 语言** 里就能看到它。

```json
{
  "code": "ja-JP",
  "name": "日本語",
  "nativeName": "日本語",
  "strings": {
    "文件": "ファイル",
    "仿真": "シミュレーション",
    "设置": "設定",
    "运行仿真": "シミュレーション実行",
    "...": "其余键：左边是固定的中文原文（不要改），右边翻译成你的语言"
  }
}
```

- 左边的键是界面上的中文原文，**不要改**；只翻译右边的值。
- 没翻译的键会保留中文原文（不会报错），可以只翻一部分，之后再补。
- `name` 显示在菜单里，`nativeName` 作为菜单文字（都填你的语言名即可）。
- 文件名可以任意，但 `code` 要与文件名去掉 `.json` 后一致更规范（如 `ja-JP.json` → `"code": "ja-JP"`）。
- 保存后回到 **设置 → 语言** 选择它即可切换（界面会重新加载一次）。

## 语言文件夹在哪里？

软件会依次扫描以下位置（同 code 以后面的为准）：

1. 环境变量 `WAVEBRIDGE_LANGUAGE_DIR` 指定的目录；
2. exe 同级的 `language/`（本文件夹；免安装版就是这里）；
3. 源码仓库根目录的 `language/`（用 `python -m wavebridge` 从源码运行时）；
4. 用户目录 `~/.wavebridge/languages/`（推荐把你自己的 JSON 放这里，升级软件也不会丢）。

> 小提示：Windows 上 `%USERPROFILE%\.wavebridge\languages` 就是 `C:\Users\<你>\.wavebridge\languages`。
> 放进去后刷新查看器，**设置 → 语言** 的列表里就会出现新语言。
