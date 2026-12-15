# 更新日志

## V1.1.0 正式版

Git 标签为 `v1.1.0`，Python 服务与原生宿主的 API 版本均为 `1.1.0`。[下载技能与 MCP 源码一体包](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.1.0/Fstudio_skills.zip) · [SHA-256 校验值](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.1.0/SHA256SUMS.txt)

- 保留 116 个工具和现有调用方式。新增 `--tool-profile canvas`、`--tool-profile offline` 与可选的 `--result-format text`，配套安装脚本也支持这些参数。
- 新宿主把页面和画布摘要合并到同一次 UI 调度，旧宿主继续分步读取。快照按需读取位置，重叠检测保留原始报告顺序。预设合并、模板枚举、离线 DTO 查询与同名控件更新减少重复工作。
- 管道超时后隔离旧线程与连接，已发出的写请求在应答丢失时不重发。保存返回工程路径时直接使用，隔离编译优先消费首次终态，并遵守工具声明的等待时长。
- 详见 [性能测试说明](docs/performance.md)。从旧版本升级时请重新运行 `build.ps1` 和 `install-visible-host.ps1`，重连 MCP 并重启宿主。

## V1.1.0 RC

面向日常工程开发的正式候选发布版（Git tag：`v1.1.0-rc`，API 版本：`1.1.0-rc`），共注册 **116 个唯一 MCP 工具**，完成全部 116 个工具真机实战全通与事务/容错加固，配套全面通俗化的 `Fstudio_skills` 实战技能包。

### 核心特性与优化

- **Keep-Alive 命名管道与反射热路径缓存**：C# 宿主（`src/VisibleHost.cs`）启用线程局部 `JavaScriptSerializer`、持久管道循环监听，并对 `CallNative`/`PageStatic`/`IoC.Resolve`/编译正则及 `ComponentId` `O(N)` 编号分配做全路径缓存；Python 客户端（[visible_host.py](visible_host.py)）复用单工作线程持久连接（仅对幂等只读操作安全重连），连续调用实测平均延迟约 1 ms。
- **Schema 瘦身与 `fstudio_save_and_build`**：`tools/list` 全量 116 工具紧凑至 ~68 KB；新增 `fstudio_save_and_build` 一步完成保存+隔离编译等待，配合 `fstudio_visible_start`/`fstudio_visible_job`/`fstudio_build_status` 的 `wait_seconds` 参数大幅减少回合数。
- **高产能编辑与布局工具**：
  - `fstudio_canvas_create_many` 上限提升至单批 **80 控件 / 30 预设 / 3,000 展开属性**（80 个带动作与配色开关单批实测约 11.7 秒完成），支持内联 `switch_labels`、`switch_label_style`、`switch_colors`、`switch_indicator`，以及 `fstudio_canvas_configure_switch_appearance`；`fstudio_model_get_many`/`fstudio_model_set_many`/`fstudio_model_apply_many` 上限提升至 **200 项**。
  - 新增 `fstudio_canvas_layout`（单事务对齐/居中/等距分布/等尺寸/平移）、`fstudio_canvas_duplicate`（单事务原地深拷贝 1..20 份）及 `fstudio_page_set_background`（纯色/渐变背景）。
  - `fstudio_canvas_snapshot` 新增内联 `audit`/`audit_overlaps`，一次回读顺带揪出越界、未命名、重名和局部重叠。
  - 修复离线 `fstudio_drawing_tools` 基线列表为真实 `3.0.15685.0` 工具集（以 `SwitchTool` + `IsIndicator=true` 承担指示灯）。
- **按需懒加载与上下文瘦身**：离线 DTO 桥接 `NativeBridge` 改为按需启动，不再常驻空跑 `FStudioBridge.exe`；工具描述统一精简为直白高信号中文，参数校验报错直接给出合法枚举值与数值区间。
- **新增高频与全子系统工具**：
  - `fstudio_session_overview`、`fstudio_drawing_tools`、`fstudio_canvas_remove_many`（原子批量删除 1..100 控件）、`fstudio_canvas_reorder`（`ZIndex` 前后层级调整）、`fstudio_page_configure_popup`（弹窗设置）。
  - 开关与通信全打通：`fstudio_canvas_configure_window_switch`、`fstudio_canvas_configure_word_switch`、`fstudio_port_*`（串口 Modbus RTU 主站 + 网口 Modbus TCP 从站）、`fstudio_address_configure_modbus_tcp`。
  - 工程子系统全覆盖：`fstudio_textlib_*`、`fstudio_label_*`、`fstudio_macro_*` 与基于内置 SQLite (`fs2.s3db`) 的 `fstudio_alarm_*`。
- **全量 116 工具实战验证与 12 项运行/视觉缺陷修复**：
  - 覆盖真实 `FStudio.exe 3.0.15685.0`、隔离编译与 `FCS.exe`/`FSGUI.exe` 离线仿真全链路（80 控件单次批量创建实测 ~11.7 秒、Keep-Alive 管道平均延迟 ~1 ms）。
  - 修复 Modbus TCP 默认打包参数导致 `FSGUI.exe` 崩溃、`PrintWindow` Alpha=0 截图全黑、WPF 控件删除残影、`SwitchTool` 多语言标签遮蔽与静态图库无法改色、窗口开关枚举与有符号数值类型溢出、`AddressInfo.DataType` 安全异常等 12 个实测问题。
- **6 项事务与容错加固**：
  - `SaveXmlConfigWithRollback` 独立执行磁盘字节恢复与内存 `rollbackModel()` 并聚合异常、`port_configure_modbus_rtu` 保留既有调优参数、`ConfigureNumericLimits` 按 `Flexem.Studio.Hmi.DataType` 校验原生上下限、混合批量删除分项清理 `DesignItem` 与注册表、按填充/边框需求逐态核验 `CanChangeFillColor`/`CanChangeBorderColor`、开关外观配置前置校验并以 `committed` 标记保护后置 UI 刷新。
- **通俗化 `Fstudio_skills` 与布局体检脚本**：
  - 全套技能文档改写为直白实操表述，新增常用控件“拿来即改”配方 [recipes.md](skills/fstudio-skills/references/recipes.md)。
  - 升级 [check_layout.py](skills/fstudio-skills/scripts/check_layout.py)，支持 `--auto-audit` 零配置体检、越界检测、`center_x`/`center_y` 居中对齐、间距上限 `max`、`no_overlap`、`same_size` 及 MCP 包装结果自动解包。

### 验证与下载

- 通过全部 **116/116** MCP 工具实机端到端测试及 **57/57** 项自动化回归测试（含 55 项 C# 绘图契约、15 项编译所有权检查、26 项真实 C# 模型访问场景、独立 ZIP 解压导入验证及真实 stdio 握手测试）。
- 完整技能与源码发布包：[Fstudio_skills.zip](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.1.0-rc/Fstudio_skills.zip)（附 `SHA256SUMS.txt`）。
