# FStudio_MCP

> **让 AI 直接帮你画繁易触摸屏（FStudio 3）界面。**

通过 MCP（Model Context Protocol）把 AI 客户端（Antigravity、Codex、Claude Code 等）接到本机安装的 **FStudio 3**，用大白话描述需求，就能自动建工程、画页面、绑寄存器、保存、后台编译并截图预览。

- **当前正式版**　[V1.1.0](https://github.com/TingRuazhang/FStudio_MCP/releases/tag/v1.1.0) · [下载技能与 MCP 源码一体包](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.1.0/Fstudio_skills.zip) · [SHA-256 校验值](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.1.0/SHA256SUMS.txt)
- **工具数量**　默认 116 个，日常绘图可选 31 个，离线文件操作可选 14 个
- **开源协议**：[MIT 许可证](LICENSE)（允许商用、修改和分发，须保留版权声明）

---

## 它能帮你做什么？

- **一呼看清工程现状**：`fstudio_session_overview` 一次查完工作区工程、宿主状态、屏幕型号、页面清单、活动页控件数，以及本地设备 ID、Modbus RTU 串口和 Modbus TCP 网口从站。
- **批量画界面 + 一步配完样式、地址与动作**：`fstudio_canvas_create_many` 一次创建 **1～80 个控件**（支持最多 30 套 `presets` 和控件短名），还能**一步配完**本地/Modbus RTU/TCP 地址、数值倍率、上下限、位/切页/加减开关，以及开关与指示灯（`SwitchTool` `IsIndicator=true`）的多状态标签文字（`switch_labels`/`switch_label_style`）、状态配色（`switch_colors`）与指示地址（`switch_indicator`）。
- **批量查、改、对齐、克隆、调层级与内联体检**：按名字前缀/类型筛选控件并顺带读属性及 `z_index`（`fstudio_canvas_snapshot` 支持 `audit: true, audit_overlaps: true` 内联布局体检）；一次改多达 **200 个属性**（`fstudio_model_apply_many` / `fstudio_model_set_many`）；一键**对齐/等距/等尺寸/平移**（`fstudio_canvas_layout`）；一键**原地平铺克隆**（`fstudio_canvas_duplicate`）；一键调层级（`fstudio_canvas_reorder`）；一键批量删（`fstudio_canvas_remove_many`）。
- **全套工程与外设配置**：一键配串口 Modbus RTU 主站与网口 Modbus TCP 从站（`fstudio_port_*`）、弹窗与页面背景/渐变设置（`fstudio_page_configure_popup` / `fstudio_page_set_background`）、多语言文本库（`fstudio_textlib_*`）、符号地址标签（`fstudio_label_*`）、C 宏脚本（`fstudio_macro_*`）、位/字报警库（`fstudio_alarm_*`），以及图片导入、多语言、用户权限、采样组、趋势绑定、定时器与数据传输。
- **长连接高速通信 + 一键保存编译 + 离线模拟**：客户端与宿主通过 Keep-Alive 命名管道通信；`fstudio_save_and_build` 一步完成保存、后台隔离编译并等到终态，通过后直接复用产物启动官方离线模拟器（`SimPlc`）截图验收。
- **配套实战技能包（`Fstudio_skills`）**：内置大白话操作指南、常用控件“拿来即改”JSON 配方，以及零配置自动查越界/重名/对齐/重叠的布局体检脚本 `check_layout.py`。

### 你可以这样直接吩咐 AI

> “帮我新建一个 F010 电机监控工程：放一个标题、运行状态灯、当前转速显示（绑定本地 LW100，保留 1 位小数）、启停按钮，保存后跑一次隔离编译并检查结果。”

> “看一下当前打开页面的所有控件，把 `card1.` 开头的一组卡片宽度统一改成 240，跑一遍布局体检确认没有越界或重叠，然后保存编译并在离线模拟器里截张图给我看。”

---

## 环境要求

- **操作系统**：Windows（需要 64 位 PowerShell 7 运行构建脚本）
- **Python**：3.11 及以上（纯标准库，**无需 `pip install` 任何第三方依赖**）
- **.NET 编译环境**：系统自带的 .NET Framework 4.x x86 编译器（`C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe`）
- **FStudio 3**：本机已合法安装的繁易 FStudio 3（当前验证版本为 `3.0.15685.0`）
- **AI 客户端**：支持 stdio MCP 的任意客户端（Antigravity、Codex、Claude Code 等）

> 本仓库只包含开源代码与文档，**不分发** FStudio 软件、厂商 DLL、型号模板或字体文件。

---

## 3 分钟快速上手

### 第 1 步：克隆并构建插件

建议放到**较短的目录**（如 `C:\MCP\FStudio_MCP`），因为 FStudio 原生限制工程目录总长不能超过 **90 个字符**。

```powershell
git clone https://github.com/TingRuazhang/FStudio_MCP.git C:\MCP\FStudio_MCP
cd C:\MCP\FStudio_MCP
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\build.ps1'
& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\install-visible-host.ps1'
```

如果你的 FStudio 没装在默认路径 `C:\Program Files (x86)\Flexem\FStudio 3.x`，构建时传入实际目录即可：

```powershell
.\build.ps1 -FStudioBin 'D:\FStudio\Bin'
.\install-visible-host.ps1 -FStudioRoot 'D:\FStudio'
```

插件会生成在仓库自己的 `artifacts\visible-addin\` 目录下，运行时通过 `-addindir:` 加载，**不会改动或污染 FStudio 安装目录**。

### 第 2 步：接入你的 AI 客户端

把下面的配置按实际路径改好，加进客户端的 MCP 配置文件里（也可直接参考 [mcp.example.json](mcp.example.json)）：

- **Antigravity**：编辑 `~/.gemini/config/mcp_config.json`
- **其他支持 `mcpServers` 的客户端**：在对应 JSON 配置中加入 `fstudio`

```json
{
  "mcpServers": {
    "fstudio": {
      "command": "python",
      "args": [
        "C:/MCP/FStudio_MCP/server.py",
        "--workspace",
        "C:/MCP/FStudio_MCP/projects",
        "--fstudio-bin",
        "C:/Program Files (x86)/Flexem/FStudio 3.x/Bin"
      ]
    }
  }
}
```

> **提示**：
> - `command` 推荐填 Python 解释器的完整绝对路径，避免不同终端找不到 `python`。
> - 如果自定义了 `--workspace`，请同步修改 `artifacts\visible-addin\host-settings.json` 里的 `workspace` 为同一路径，否则宿主会拒绝操作工作区之外的工程。

#### 按任务减少上下文占用

直接沿用原配置即可获得概览、快照、预设展开和文件读写优化。客户端每次会话需要加载整份工具清单时，可以在 `args` 数组末尾追加一组参数。

| 适用任务 | 追加的参数 | 工具数 | 工具清单大小 |
|---|---|---:|---:|
| 综合开发、串口和网口配置、报警、宏脚本 | 默认 `--tool-profile full` | 116 | 67,969 B |
| 原生建页、批量绘图、编辑、编译、预览 | `"--tool-profile", "canvas"` | 31 | 19,168 B |
| 模板、已关闭工程的文件编辑、结构校验 | `"--tool-profile", "offline"` | 14 | 7,729 B |

表中统计一次 `tools/list` 响应的 UTF-8 字节数，包含两位数请求 ID 和一个 LF。实际 token 数由客户端及模型决定。精简模式仅允许调用列出的工具。需要其他功能时恢复 `full` 并重连。

如果客户端只读取 `content[0].text`，还可追加 `"--result-format", "text"`，只传一份完整 JSON 文本。依赖 `structuredContent` 的客户端请保留默认 `both`。两种格式均可交给 `check_layout.py`。更多测量和复现步骤见 [性能测试说明](docs/performance.md)。

### 第 3 步：安装配套技能 `Fstudio_skills`（强烈推荐）

配套技能教 AI 怎么挑最省事的批量工具、怎么管公共页、怎么避开 FStudio 原生怪坑，并提供可直接套用的控件配方与布局体检脚本：

- **方式 A（已有仓库）**：直接把仓库里的 `skills\fstudio-skills` 复制到客户端技能目录：
  - Antigravity：`~/.gemini/config/skills/fstudio-skills`
  - Codex：`~/.codex/skills/fstudio-skills`
- **方式 B（一体包）**　前往 [V1.1.0 正式版](https://github.com/TingRuazhang/FStudio_MCP/releases/tag/v1.1.0) 下载 `Fstudio_skills.zip`（内含完整技能文档和 `mcp/` 源码），解压后按 [安装与接入说明](skills/fstudio-skills/references/bundled-mcp.md) 运行 `scripts\setup_mcp.ps1` 即可。

---

## 日常使用速览

配好之后，AI 推荐按这条最省步数的路线干活：

| 阶段 | 常用工具 | 一句话说明 |
| --- | --- | --- |
| **1. 开场摸底** | `fstudio_session_overview`、`fstudio_visible_start(wait_seconds=15)` | 一次看清工程/页面/串口状态；宿主没开就带 `wait_seconds` 一次等到就绪 |
| **2. 查控件与定位** | `fstudio_drawing_tools`、`fstudio_canvas_snapshot` | 查支持的控件短名与属性枚举；按名字前缀/类型找控件并顺带读出属性值 |
| **3. 批量画/改/删** | `fstudio_canvas_create_many`、`fstudio_model_apply_many`、`fstudio_model_set_many`、`fstudio_canvas_remove_many` | 批量新建支持短名、预设和内联地址/倍率/限值/开关动作；生僻控件走 `canvas_prepare` 试水 |
| **4. 布局体检** | `skills/fstudio-skills/scripts/check_layout.py` | `--auto-audit` 零配置查越界/未命名/重名/重叠，或用 `--plan` 精准查对齐和间距 |
| **5. 保存与编译** | `fstudio_save_and_build(wait_seconds=60)`（或 `fstudio_build_status`） | 一步保存并隔离编译，核实 `compiler_success=true` 和 `cleanup_complete=true` |
| **6. 离线预览截图** | `fstudio_simulate_compiled` → `fstudio_simulator_capture` → `fstudio_simulator_close` | 直接复用成功编译产物启动官方离线预览，截完图正常关窗与关闭辅助进程 |

> 常用控件的现成 JSON 模板见 [常用控件速查配方](skills/fstudio-skills/references/recipes.md)，更多排障与原生避坑见 [FStudio 避坑大全](skills/fstudio-skills/references/fstudio-native.md) 和 [报错排查指南](skills/fstudio-skills/references/call-troubleshooting.md)。

---

## 验证范围与已知限制

以下限制基于本机 **FStudio `3.0.15685.0`（F010 机型）** 实测结果：

- **绘图控件**：实测的 52 种原生绘图控件中，**42 种**通过创建、配置、保存、重开及隔离编译；其余 10 种存在原生限制：
  | 控件 | 当前限制 |
  | --- | --- |
  | `Camera`、`DataTransmission`、`Pipe`、`Slider`、`StopWatch`、`StreamingMedia`、`TimePiece`、`Timer` | 当前版本原生编译器直接报告不支持该图元类型 |
  | `WindowSelector` | 当前版本反序列化时会提前访问 `PagingAddress` 导致工程无法重开，MCP 已在创建前主动拦截保护工程 |
  | `WebCamera` | 16 位 / 32 位色深下均未通过原生编译 |
- **安全与边界**：
  - `fstudio_canvas_create_many` 只负责新建，遇到重名会拒绝，不会默默覆盖已有控件；静态文字控件要求非空白 `text`。
  - `fstudio_canvas_snapshot` 只读当前页顶层控件，不包含继承自公共页的内容，也不展开编组内部。
  - 本项目**不自动执行真机下载或现场 PLC 写入**；AI 生成的界面与寄存器绑定在投入真实设备前请务必人工复核并完成实机测试。
  - `fstudio_visible_run_command` 为已禁用的兼容入口，固定返回 `BACKGROUND_ONLY`。

---

## 升级与本地测试

### 升级步骤

拉取最新代码后，重新跑一遍构建脚本，并完成**两步生效**：
1. 在 AI 客户端里**重连 / 刷新 MCP**（加载新版 Python 服务与工具列表）。
2. 在 FStudio 里**保存工程、关闭旧窗口、再重新启动**（加载新版 `FStudioMcp.Visible.dll`；若旧进程占着 DLL，安装脚本会自动暂存待更新文件并在 `fstudio_session_overview` 提示 `pending_host_restart`）。

### 运行自动化回归测试

请在含 `tests/` 的 Git 克隆中构建当前插件，再运行下列命令。测试覆盖协议分发、管道超时与断线、预设展开、文件缓存、C# 模型访问、绘图与预览契约、布局体检及独立技能包解压，不会打开用户工程。

```powershell
python -m unittest discover -s tests -p 'test_*.py'
```

重新打包独立发布的技能压缩包（输出到 `artifacts\skill-delivery\Fstudio_skills.zip`）：

```powershell
python package-skill.py
```

---

## 目录结构

```text
FStudio_MCP/
├── server.py                     # MCP 协议入口、116 个工具注册与参数校验
├── canvas_spec.py                # 批量声明展开、短工具名补全与预设合并
├── visible_host.py               # Windows 命名管道宿主客户端与等待封装
├── isolated_*.py / build_snapshot.py / desktop_process.py  # 快照与后台隔离编译
├── src/                          # C# 宿主插件（VisibleHost / BatchDrawing / LiveModels / NativePages 等）与离线桥接源码
├── build.ps1 / install-visible-host.ps1  # 一键构建与本地插件部署脚本
├── skills/fstudio-skills/        # 配套通俗化技能文档、控件配方与 check_layout.py
├── package-skill.py              # 白名单打包 Fstudio_skills.zip
├── tests/                        # 自动化回归、C# 契约与性能对照脚本
├── docs/                         # 技术专题说明文档
└── mcp.example.json              # 客户端配置示例
```

---

## 版权与使用声明

Copyright (c) 2026 TingRuazhang and FStudio_MCP contributors.

本项目采用标准 [MIT 许可证](LICENSE)，允许使用、复制、修改、合并、发布、分发、再许可和售卖；须在软件副本或实质性部分中保留版权及许可声明。

**特别声明：FStudio 软件的版权归繁易公司所有。本项目的 MIT 许可证不适用于 FStudio 软件及其厂商 DLL、模板等资源，也不授予其使用、修改或分发权利；使用者须自行取得相应授权并遵守繁易公司的许可条款。**

本项目为独立开源项目，并非繁易官方产品，不代表繁易公司的认可或背书。软件按现状提供，AI 生成结果需自行审查，不保证直接适用于真实生产设备。
