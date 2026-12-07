# 更新日志

## V1.0.0 rc — 并发管道提速、一站式批量能力与通俗化技能包

版本号升级为 `1.0.0-rc`（Git tag：`v1.0.0-rc`），当前注册 **88 个唯一 MCP 工具**，重点优化 AI 调用轮次、冷启动资源占用、工具描述体积以及 `fstudio-skills` 的可读性与实用性。

### 性能与交互效率优化

- **并发命名管道与非阻塞等待**：`src/VisibleHost.cs` 改为 `NamedPipeServerStream.MaxAllowedServerInstances` 并发监听 + 线程池处理，消除单管道重建间隙；`PipeSecurity` 仅启动构造一次，日志写入加锁，任务缓存上限 500 条防止长期运行内存增长；管道工作线程默认等待窗口由 40 ms 提升至 1500 ms（任务完成立即 `Monitor.PulseAll` 唤醒），绝大多数批量画布操作在首次调用即直接返回终态。
- **服务端等待参数 `wait_seconds`**：`fstudio_visible_start`、`fstudio_visible_job` 与 `fstudio_build_status` 新增可选 `wait_seconds`（0..30），由服务端本地轮询至就绪/终态，避免 AI 客户端多轮空转。
- **按需懒加载离线桥接与缓存**：`NativeBridge` 仅在调用离线 DTO 工具时按需启动 `FStudioBridge.exe`，不再在 MCP 启动时常驻空跑进程；`visible_host.py` 缓存 Win32 `kernel32` 句柄与 `endpoint.json`（按 mtime/size 自动失效）。
- **工具描述精简与自解释校验**：88 个工具描述统一压缩为高信号中文（描述字符减少 75.7%，`tools/list` 总体积净减 10,673 字符）；`validate()` 参数报错直接给出合法枚举值、数值区间与允许字段。

### 新增工具与批量能力增强

- **`fstudio_session_overview`**（只读）：单次汇总工作区工程列表（含 90 字符路径校验）、插件状态、宿主版本/特性、当前打开工程的型号/色深/本地设备 ID/已启用 Modbus RTU 串口、页面摘要和活动页控件数。
- **`fstudio_drawing_tools`**（只读）：查询可用原生绘图工具短名、公开标量 `tool_properties`（含枚举值）及本版本编译支持状态；宿主未启动时自动返回已验证常用基线表。
- **`fstudio_canvas_remove_many`**：在一个原生撤销事务中原子删除当前页 1..100 个已提交控件，支持 `page_uuid` 守卫与全量预检。
- **`fstudio_canvas_create_many` & `fstudio_canvas_prepare` 增强**：支持短工具名自动补全（如 `StaticTextTool`、`NumericCharTool`、`SwitchTool`）；批量创建与预设支持一步内联配置 `modbus_rtu_addresses`、`numeric_zoom`、`numeric_limits`、`bit_switch`、`switch_action`。
- **`fstudio_canvas_snapshot` 增强**：支持可选 `name_prefix`、`types` 筛选，以及 `members`（最多 10 个点路径）顺带回读属性值。

### 问题修复

- 修复 `page_configure_switch_action` 返回动作句柄未绑定页面/草稿作用域（导致无法继续用 `model_set_many` 修改）的问题，并补齐原生撤销事务。
- 修复 `fstudio_sampling_list` 误标 `readOnlyHint=False` 且未列入宿主 `IsReadOnly` 的问题。
- 修复 `fstudio_import_image(repair_origin=true)` 未等待图片写入任务完成就直接触发 `save_project` 的竞态缺陷。
- 修正 `fstudio_capabilities` 中过时的离线模拟状态描述。

### 通俗化 Fstudio_skills 与布局审计升级

- 全面重写 `SKILL.md` 及全部 6 份参考文档，改用直白通俗、操作导向的表达，保留全部 FStudio `3.0.15685.0` 原生避坑细节。
- 新增常用控件拿来即改配方 [recipes.md](skills/fstudio-skills/references/recipes.md)。
- 升级 [check_layout.py](skills/fstudio-skills/scripts/check_layout.py)：新增 `--auto-audit` 零配置体检（含可选 `--check-overlaps`），计划模式新增 `check_bounds`、`center_x`/`center_y` 居中对齐、间距上限 `max`、`no_overlap`、`same_size`、分类统计 `issue_counts` 以及 MCP 包装结果自动解包。

### 验证与下载包

- 离线统一回归共 **40 项**全部通过、无跳过（含新增 `tests/test_optimizations.py`、55 项 C# 绘图契约、15 项编译所有权检查、26 项真实 C# 模型访问场景及独立 ZIP 解压验证），x86 `FStudioMcp.Visible.dll` 新筛选/投影/扩展预检及真实 stdio 端到端握手通过。
- 完整技能包：[Fstudio_skills.zip](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v1.0.0-rc/Fstudio_skills.zip)（附 `SHA256SUMS.txt`）。

## v2026.10.14 — 原生地址、数值配置与离线预览

修复字内位地址转换与有符号数值配置，补齐不依赖具体页面的离线预览和技能排障说明。当前注册85个唯一工具，完整参数以`tools/list`为准；新增能力不表示全部接口完成现场联机验收。

- 本地地址初始化现在允许直接 RTU 字内位地址转回 LB：先关闭 `UseByteReference` / `UseWordRegisterAsBit`，再写原生本地工厂提供的设备和寄存器身份，最后恢复原数据类型。原生规则刷新后重新取得 `Raw` 回读，避免残留模式和旧子模型引用造成误判；启用的标签、配方及高级引用模式明确拒绝。
- 数值倍率的 `gain` 与 `offset` 接受正负有限数，不再误用非负坐标范围；几何参数范围保持原约束。数值限值和倍率继续通过完整原生 DTO 初始化，不访问设备。
- 提供已启用标准Modbus RTU端口的直接4X地址绑定，保留数据类型并使用完整原生寄存器身份；公共页打开与原生开关动作初始化采用专用入口，不绕过普通页面作用域保护。
- `fstudio_simulate_compiled` 复用当前已保存工程的成功隔离编译归档。启动前核对当前完整源码清单和归档输出哈希，打开工程引起的原生数据库变化也要求重新编译，不扩大忽略项。复制前拒绝 `Bin` 根及内部重解析点，先核对全部目标路径再写入。
- 归档离线模拟保留 FCS/FSGUI 的实际进程句柄。后台关闭依据独立 GUI 句柄判断，不依赖可能被其他模拟请求更新的截图身份；启动失败只向本次拥有的窗口发送 `WM_CLOSE`。仅报告关闭请求或已核实退出，不强制终止进程。
- 普通离线模拟不依赖公共页、菜单或按钮名称；启动前拒绝既有FCS/FSGUI。提供原生编辑器渲染和所属模拟器客户区截图，明确两者的验收范围。项目专用常量注入、固定菜单导航和消音逻辑不进入通用发行包。
- 所有预览入口先经过原有编译所有权保护，归档安装预检也受保护；仅画布导出和已有模拟器截图列为只读。服务及宿主API版本统一为0.5.0，宿主返回通用能力声明，便于核对实际加载的DLL。
- 技能补充真实安装包核实、宿主版本与工具schema核对、starting状态续查、超时接续、数值符号/缩放、动态圆环、PNG透明通道及端口配置保存。指导源与完整Release包分别说明，不再假定加载技能即已安装MCP。
- 更新 MCP 分发回归：核对注册工具名称及唯一性，移除旧版工具数量的硬编码。新增归档模拟回归覆盖源码变化、输出篡改、工程不匹配、既有模拟器、重解析点、复制失败和记录保留。

公开源码本轮独立回归为 **27 项**，全部通过、无跳过，其中包含真实 C# 模型访问的 26 个场景、绘图契约的 55 个检查、真实DLL反射的15项预览/编译保护检查，以及完整技能包白名单和独立解压入口检查。完整 x86 宿主 DLL、原生桥构建及Python语法检查通过。工具注册测试核对完整名称与唯一性，明确不包含产品专用接口。

生成输出按本次清单覆盖，保留未列出的历史 `Bin` 文件与全部 `temp` 记录。中途 I/O 失败会阻止模拟启动，但未实现整个 `Bin` 的事务回滚，可用同一成功归档重试。这些测试未启动用户宿主、修改用户画布或访问 PLC；实际工程编译、离线模拟和现场通信应分别保留验收记录。

完整包：[Fstudio_skills.zip](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v2026.10.14/Fstudio_skills.zip)。下载包包含技能与MCP源码、MIT许可证和本机构建配置脚本，不包含厂商资源、用户工程、截图或工作区配置。保存工程后更新源码并重建宿主，刷新原有客户端连接；完整包升级方式见[内置MCP说明](skills/fstudio-skills/references/bundled-mcp.md)。详情与验证边界见[原生调用可靠性](docs/native-reliability.md)。

## v2026.10.12 — 批量生成提速与兼容性完善

本次更新优化已有批量流程的原生创建、模型访问和任务结果处理。`canvas_snapshot`、`model_get_many`、`model_apply_many` 和 `canvas_create_many` 已在 v2026.09.12 发布；本次工具总数仍为 73。

### 生成与调用改进

- 减少常用绘图控件创建时的重复初始化和属性元数据查找，继续使用原生插入、保存和编译通路。
- 完善同类控件编号分配，覆盖旧草稿与批量创建交错提交；整批创建仍对应一次原生撤销/重做。
- 宿主首次等待约 40 ms，使短任务可直接返回终态；客户端优先消费结果，继续使用 5、10、20、40、50 ms 的只读轮询退避，不重发写操作。
- 批量写入预检中间对象、别名重复与父子替换冲突，每项执行前重新解析路径；路径失效或失败时回滚，并明确报告清理不完整。

### 保留的调用约定与有意收紧

- 快照筛选名称最长 512 字符，每次最多 100 个名称、每页最多 100 项；`duplicate_names` 保持 `{name,count}` 数组，`duplicate_name_count` 为重名名称数量。只读快照允许检查其他当前页面，批量创建仍限非保留 Basic 页面。
- `model_get_many` 默认只返回复杂对象或集合的句柄；显式传 `index` 或 `offset` 才读取集合项或分页，不增加无关响应内容。
- 静态文字沿用项目语言项初始化和统一赋值的行为；显式 `text_style` 使用 Graphic 字库，省略时沿用原生字体。`text_scope: all_initialized_languages` 描述初始化范围，不是自动翻译。
- 批量创建静态文字现在要求非空白 `text`，可从预设继承，以便在原生创建前发现空内容。工具属性和模型属性值只接受 JSON 标量；需要分步填写或复杂对象配置时，使用 `canvas_prepare` 与原有模型接口。
- 服务脚本与宿主 DLL 需要一起更新。安装脚本保留已有工作区配置；旧宿主不会热加载 DLL，锁定时保留待更新副本。

### 性能与验证记录

发布准备前以更早逐项流程提交 `3a03219` 为基线，在同一环境串行测试，每轮创建 24 个矩形并读取布局，共 3 轮：

| 操作 | 旧逐项流程均值 | 本轮测量版本均值 | 每轮逻辑操作数 |
| --- | --- | --- | --- |
| 创建 24 个矩形 | 763.82 ms | 262.69 ms | 48 → 1 |
| 回读名称、UUID 和边界 | 2081.67 ms | 18.84 ms | 170 → 1 |

本地创建约快 2.91 倍。**这不是相对于 v2026.09.12 批量接口的提速结果。** 计时包含任务等待和测试轮询，不含 AI 推理、网络、编译或硬件运行，并会随系统负载波动。

发布前完整重建宿主，16 项统一回归全部通过，其中真实 C# 模型访问覆盖 26 个场景，绘图契约检查覆盖 55 个场景，完整 ZIP 分发检查 2 项；技能包从独立目录解压后可运行内置服务的 `--help`。原生测量版本完成保存重开、编号唯一、整批撤销/重做、空文字拒绝、文字和数值输入的画布检查及原生编译。详细范围见 [本轮验证记录](docs/batch-generation.md#本轮验证记录)，不据此声明所有 73 个接口或全部硬件状态已完成同等验收。

最终真实宿主兼容验证再次通过：默认 F010 工程的两个语言项均按请求初始化文字及 Graphic 字库，保存重开、整批撤销/重做、旧草稿交错创建和原生编译成功。该测试确认本次多语言兼容修正，不重算上面的旧逐项性能样本。

完整技能包已从独立目录解压，成功构建原生桥接与宿主 DLL，并通过真实 stdio MCP 初始化、73 个工具发现及原生 DLL 健康检查；未连接用户宿主或修改全局客户端配置。

公开测试脚本 `tests/native_generation.py` 的 `--baseline-ref` 默认固定为 `3a03219`，报告记录完整提交号，不再随当前 `HEAD` 改变。原生报告、渲染图和测试工程保留在维护者本机，不包含在源码或技能下载包中。

### 完整包与升级

继续提供 [Fstudio_skills.zip](https://github.com/TingRuazhang/FStudio_MCP/releases/download/v2026.10.12/Fstudio_skills.zip)：以技能为根目录，内置对应版本 `mcp/` 源码及本机构建配置脚本。源码和技能包均不包含厂商 DLL、还原源码、测试工程、工作区配置或厂商许可证文件；保留本项目 MIT 许可证。

1. 保存工程，正常退出加载旧插件的 FStudio，并停止客户端中的 MCP 服务。
2. 仓库安装方式：更新源码后依次运行 `build.ps1` 与 `install-visible-host.ps1`；自定义 FStudio 安装路径继续沿用原参数。
3. 完整技能包方式：更新技能与 `mcp/` 源码，保留工作区工程和必要配置，按 [内置 MCP 接入说明](skills/fstudio-skills/references/bundled-mcp.md) 重新运行 `scripts/setup_mcp.ps1`，传入原工作区。
4. 更新客户端原有连接并重新启动 MCP 服务与 FStudio。不要创建重复连接；工程重开后重新获取模型句柄。旧 DLL 被占用时，退出旧宿主后重新运行安装脚本。

完整参数见 [批量生成与回读](docs/batch-generation.md)；历史功能、性能样本与升级说明保留如下。

## v2026.09.12 — MCP 批量制作与 Fstudio_skills

本次更新减少了制作 HMI 时逐个查找控件、逐层读取模型和逐项提交属性的调用，并把原型还原、公共页面所有权和布局验收方法整理为可复用技能。

### 新增 MCP 接口

| 接口 | 解决的问题 | 使用范围 |
| --- | --- | --- |
| `fstudio_canvas_snapshot` | 一次获取当前页身份、控件名称、UUID、会话句柄及实际边界，减少逐控件查询 | 支持名称筛选、分页、重名/缺失诊断和活动页 UUID 校验；只包含当前页顶层控件 |
| `fstudio_model_get_many` | 一次读取多个模型的已知深层属性，减少获取中间对象的往返 | 每批最多 100 项、点分隔路径最多 16 段 |
| `fstudio_model_apply_many` | 多个控件统一设置宽度、颜色或对齐坐标等共用属性 | 同页或同草稿作用域，展开后最多 100 个属性修改 |
| `fstudio_canvas_create_many` | 将创建草稿、属性配置和插入合成一次任务 | 每批 1–30 控件，支持最多 20 个共用预设、原生静态文字和本地地址初始化 |

### 原有流程改进

- `model_get` 和 `model_set_many` 支持从根模型按点分隔路径访问属性，例如 `Position.Width`，无需为每一层先获取句柄。
- 批量修改增加路径、类型、作用域、别名重复、父子替换冲突及值类型装箱写入检查；保留原生事务和失败回滚机制。
- 批量绘图使用一个原生撤销组，返回请求边界、实际边界和 `bounds_adjusted`。字体或最小尺寸造成扩宽时可据此修正单位与邻接控件布局。
- 绘图失败时清理本批草稿并核对页面成员；清理未完成会明确报告。创建名称必须唯一，重复请求不会覆盖已有控件。
- 只读任务等待从固定 100 ms 改为 5、10、20、40、50 ms 退避；等待超时保留原 `job_id`，不重新提交写操作。
- 更新 MCP 初始化提示和使用说明，让 AI 优先快照定位、批量处理，并在陌生控件上先验证单个实例。

### 配套 Fstudio_skills

新增可分发的 `skills/fstudio-skills`，包括技能入口、按需参考、AI 调用提示和只读布局检查脚本：

- 根据实际工艺、点表及原型拆解页面，使用原生文字、输入与状态控件。
- 明确背景、顶栏、导航和业务内容的唯一所有者，避免子页重复制作公共部分。
- 按任务选择快照、批量读取、共用属性、差异修改或批量创建；旧版缺少接口时使用兼容流程。
- `check_layout.py` 检查声明的尺寸、对齐、间距和公共组件禁入名单，拒绝分页未取完整、混页或重复 UUID 的输入。
- 按结构、保存重开、编译、模拟和硬件分别验收，并记录可继续使用的稳定名称、预设和版本信息。

Release 的 `Fstudio_skills.zip` 以 **技能为根目录，内置 `mcp/` 完整源码**。`scripts/setup_mcp.ps1` 在本机构建内置 MCP，并生成匹配实际路径的客户端配置片段；它不会自动注册全局连接或启动 FStudio。维护者可用 `python package-skill.py` 生成同样结构的包，仓库现有 MCP 目录结构保持不变。

### 本地性能样本

| 工作量 | 原调用次数 → 新调用次数 | 原中位耗时 → 新中位耗时 | 样本 |
| --- | --- | --- | --- |
| 25 个控件的 100 项位置属性读取 | 100 → 1 | 101.4 ms → 7.8 ms | 七轮交替测试 |
| 创建 10 个矩形，各配置一个圆角开关属性 | 30 → 1 | 1,180.7 ms → 83.6 ms | 最后一轮三组交替测试 |

测试环境为本机 Windows、FStudio `3.0.15685.0` 和 F010 工程副本，通过真实 stdio MCP 与原生宿主执行。计时不含 AI 思考、网络、编译或硬件运行；轮询不计为业务调用，结果不代表整套 HMI 制作的固定提速倍数。

### 验证与边界

- 26 项功能相关 Python 测试、2 项完整包检查及 22 项模型属性行为检查通过，技能格式、引用链接和分发包一致性检查通过。
- 已从完整 ZIP 解压的独立副本构建原生桥接和宿主 DLL，验证生成的工作区/解释器配置，并执行打包后 MCP 的真实 stdio 初始化、工具发现和原生 DLL 健康检查；未启动用户宿主或修改全局客户端配置。
- 五种混合控件完成创建、配置、保存重开及原生编译：矩形、静态文字、数值显示、数值输入和椭圆。已核对输入模式、本地地址、独立 UUID 和实际边界。
- 快照完成筛选、分页、重名诊断、错误活动页拒绝及重开后身份一致性检查；四种非法绘图批次未留下半成品，正式工程未被改写。
- 快照不合成公共页面，也不展开组合图元内部；布局脚本只检查声明的几何关系。它们不能替代截图、触摸键盘、跨页状态和 PLC 通信验收。
- 本次更新不扩大全部控件模式的支持结论，原生编译器的既有限制仍适用。源码发布排除测试工程、过程脚本、编译产物及厂商资源。

### 如何升级

1. 保存工程，正常退出加载旧插件的 FStudio，并停止客户端中的 MCP 服务。
2. 在仓库目录更新并重新构建：

   ```powershell
   git pull --ff-only
   & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\build.ps1'
   & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\install-visible-host.ps1'
   ```

3. 自定义 FStudio 安装目录时，沿用安装说明中的 `-FStudioBin` / `-FStudioRoot` 参数。将 `skills/fstudio-skills` 更新到 AI 的技能目录；Codex 的默认目录为 `~/.codex/skills/fstudio-skills`。
4. 重新启动 MCP 服务和加载插件的 FStudio，确认新工具可用。工程重开后重新获取模型句柄。

服务脚本与宿主 DLL 必须一起更新；旧宿主不会热加载新 DLL。遇到 DLL 占用时，安装器会暂存更新，保存并正常重启后再加载。

使用完整技能包时，按包内 `references/bundled-mcp.md` 运行 `scripts/setup_mcp.ps1`。更新源码时保留工作区工程，不删除整个已使用的技能目录；接入客户端时更新原连接，避免创建两个同名 MCP。

详细用法见 [高效模型操作](https://github.com/TingRuazhang/FStudio_MCP/blob/v2026.09.12/docs/efficient-model-workflow.md) 与 [Fstudio_skills](https://github.com/TingRuazhang/FStudio_MCP/tree/v2026.09.12/skills/fstudio-skills)。许可证保持标准 MIT；FStudio 软件及相关厂商资源的版权归繁易公司及相应权利人所有。
