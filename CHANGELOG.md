# 更新日志

## V1.0.0 rc

首个面向日常使用的候选发布版（Git tag：`v1.0.0-rc`，API 版本：`1.0.0-rc`），共注册 **88 个唯一 MCP 工具**，配套全面通俗化重写的 `Fstudio_skills` 实战技能包。

### 核心特性与优化

- **并发命名管道与非阻塞等待**：C# 宿主（`src/VisibleHost.cs`）采用并发管道监听 + 线程池分发，消除单管道重建间隙；默认短等窗口 1500 ms（任务完成立即唤醒），大多数写操作首次调用即可直接返回结果，显著减少额外轮询。
- **服务端等待 `wait_seconds`**：`fstudio_visible_start`、`fstudio_visible_job` 与 `fstudio_build_status` 支持传入 `wait_seconds`（0..30），由服务端本地轮询至就绪/终态。
- **按需懒加载与上下文瘦身**：离线 DTO 桥接 `NativeBridge` 改为按需启动，不再常驻空跑 `FStudioBridge.exe`；88 个工具描述统一精简为直白高信号中文，描述字符减少 75.7%，参数校验报错直接给出合法枚举值与数值区间。
- **新增高频工具**：
  - `fstudio_session_overview`：单次汇总工作区工程、90 字符路径检查、宿主状态/版本/特性、当前打开工程型号/色深、本地与 Modbus RTU 串口设备、页面列表与活动页控件数。
  - `fstudio_drawing_tools`：查询可用原生绘图工具短名、`tool_properties` 枚举与本版本编译验证状态。
  - `fstudio_canvas_remove_many`：单原生撤销事务原子批量删除 1..100 个控件，带 `page_uuid` 防误删。
- **批量创建与快照增强**：
  - `fstudio_canvas_create_many` / `fstudio_canvas_prepare` 支持控件短名自动补全（如 `StaticTextTool`、`NumericCharTool`、`SwitchTool`）。
  - 批量声明与预设支持一步内联配置 `modbus_rtu_addresses`、`numeric_zoom`、`numeric_limits`、`bit_switch`、`switch_action`。
  - `fstudio_canvas_snapshot` 支持 `name_prefix`/`types` 过滤，以及 `members`（最多 10 个点路径）顺带回读属性值。
- **离线预览与稳定性修复**：
  - 支持复用已核实源码/产物哈希的隔离编译结果启动官方离线预览（`fstudio_simulate_compiled`）、截图与归属核实的正常关窗。
  - 修复 `page_configure_switch_action` 动作句柄作用域丢失与撤销事务缺失、`fstudio_sampling_list` 只读标记遗漏及 `fstudio_import_image(repair_origin=true)` 保存前竞态问题。
- **通俗化 `Fstudio_skills` 与布局体检脚本**：
  - 全套技能文档改写为直白实操表述，新增常用控件“拿来即改”配方 [recipes.md](skills/fstudio-skills/references/recipes.md)。
  - 升级 [check_layout.py](skills/fstudio-skills/scripts/check_layout.py)，支持 `--auto-audit` 零配置体检、越界检测、`center_x`/`center_y` 居中对齐、间距上限 `max`、`no_overlap`、`same_size` 及 MCP 包装结果自动解包。

### 验证与下载

- 通过全部 **40/40** 项离线与契约回归测试（含 55 项 C# 绘图契约、15 项编译所有权检查、26 项真实 C# 模型访问场景、独立 ZIP 解压导入验证及真实 stdio 握手测试）。
- 完整技能与源码发布包：[Fstudio_skills.zip](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.0.0-rc/Fstudio_skills.zip)（附 `SHA256SUMS.txt`）。
