---
name: fstudio-skills
description: 用 FStudio MCP 又快又稳地制作、还原和修改繁易触摸屏（FStudio 3）界面：一呼看清工程状态、用短工具名和预设批量建控件、配 Modbus/本地地址与限值倍率、管好公共页，以及跑布局检查与离线模拟验收。
---

# FStudio 触摸屏开发实战指南

这份技能帮你用 FStudio MCP **又快、又稳、少踩坑**地做出能编译、能运行、好维护的繁易触摸屏工程。适用于各种型号、分辨率和行业，不绑死任何固定模板或寄存器号。

> 注意：光加载这份技能不代表 MCP 已经装好或连上。如果没有看到 `fstudio_*` 工具，或版本对不上，先看 [references/bundled-mcp.md](references/bundled-mcp.md)。

## 一、动手前先搞清要干哪一种活

- **新建工程**：先看清控制逻辑和屏幕型号，拿**最有代表性的 1 页**走完“画界面 → 保存 → 重开 → 编译 → 离线模拟”全流程，确认没坑再批量铺开其他页面。
- **照设计稿 / 原型还原**：原型决定“长什么样”，点表决定“连哪个地址、怎么换算”，控制程序决定“按钮干啥、状态怎么亮”。三者打架时**直接标出来问用户**，别私自改设计。
- **改旧工程 / 修 Bug**：先复现用户说的那个问题，只动出问题的控件、公共页或配置，**不要顺手把整个工程推倒重做**。
- **只要界面原型**：做好界面和演示交互就行，不要擅自加 PLC 写操作、下载到真机或投运控制。

## 二、30 秒标准开工流程（最省步数）

先看当前连接提供的工具。使用 `offline` 工具集时，先调用 `fstudio_health`，修改文件前关闭目标工程，完成后用 `fstudio_validate_project` 复查。使用 `canvas` 工具集时，优先批量读取和修改。需要端口、报警或宏等完整功能时，请按[接入说明](references/bundled-mcp.md)切回 `full`。

使用原生宿主时按以下顺序操作。若概览带有 `job_id` 且仍在排队或执行，用 `fstudio_visible_job` 续查，避免重复提交。

1. **一眼看清现状**：先调 `fstudio_session_overview`。一次就能拿到：FStudio 启没启、插件版本对不对、工作区有哪些工程、当前开了哪个工程、屏幕型号/色深、页面列表、活动页控件数，以及本地设备 ID 和已启用的 Modbus RTU 串口 `device_id`。
2. **启动宿主与打开工程**：
   - 宿主没启动：调 `fstudio_visible_start(wait_seconds=15)`，服务端自动等到就绪再返回，不用自己循环猜。
   - 没开工程：调 `fstudio_visible_open_project` 或 `fstudio_visible_create_project`（注意工程目录总长不能超过 90 字符）。
3. **查可用控件名**：不记得工具名或枚举值时，调 `fstudio_drawing_tools(query="...")`，直接看短名（如 `NumericCharTool`）、支持的属性枚举和本版本是否能过编译。
4. **看当前页已有控件**：调 `fstudio_canvas_snapshot`（可传 `name_prefix`、`types` 过滤，还能传 `members` 顺带把最多 10 个属性值一起读出来）。
5. **集中放临时文件**：截图、临时脚本、检查结果统一放进一个任务临时文件夹，别把杂物丢进工程源码目录。

## 三、怎么选最省事的 MCP 工具

常见操作尽量走批量接口，别一个控件一个属性地慢慢点：

| 你要做什么 | 首选工具 | 省事要点 |
| --- | --- | --- |
| 开场摸底（工程/设备/页面/状态） | `fstudio_session_overview` | 1 次调用顶原来 4～5 次查询 |
| 查有哪些控件、能不能过编译 | `fstudio_drawing_tools` | 直接返回短名、`tool_properties` 枚举和避坑状态 |
| 找已有控件 + 顺手布局体检 | `fstudio_canvas_snapshot` | 支持 `names`/`name_prefix`/`types` 和 `members` 读值，加上 **`audit: true, audit_overlaps: true`** 一次把越界、未命名、重名、局部重叠全查出来 |
| 一次读多个控件的已知属性 | `fstudio_model_get_many` | 一次最多读 **200** 项，支持 `Position.Width` 这种点路径 |
| 批量新建一批常见控件 | `fstudio_canvas_create_many` | 1 次建 **1～80** 个（最多 30 套 `presets`）；支持短名，还能**一次顺带配好**开关/指示灯的标签字、多态颜色、指示地址、本地/RTU/TCP 地址、倍率、限值和切页/加减动作 |
| 开关/指示灯补配文字和颜色 | `fstudio_canvas_configure_switch_appearance` | 一步给按钮/指示灯写多状态文字（`labels`+字号颜色对齐）、各状态填充/边框色（`colors`）和状态灯地址（`indicator`） |
| 批量对齐 / 等距分布 / 等大小 / 平移 | `fstudio_canvas_layout` | 1 个事务搞定 `align_*`、`center_h/v`、`distribute_h/v`、`same_width/height/size` 和 `offset` |
| 原地复制出一排同类控件 | `fstudio_canvas_duplicate` | 把配好的 1 个控件带样式和属性直接复制 **1～20 份**按 `dx`/`dy` 等距排开 |
| 给多个控件设**一样**的属性（如统一宽高/颜色） | `fstudio_model_apply_many` | 展开最多 **200** 项，1 个事务改完，失败自动回滚 |
| 给多个控件设**不同**的坐标或参数 | `fstudio_model_set_many` | 1 次最多改 **200** 项，打包提交 |
| 一次删掉一批控件 | `fstudio_canvas_remove_many` | 1 个撤销事务删 1～100 个，带 `page_uuid` 防误删 |
| 摸索生僻/特殊控件 | `fstudio_canvas_prepare` → 配属性 → `fstudio_canvas_commit` | 先拿 1 个试水，不用了记得 `fstudio_canvas_discard` 丢弃 |
| 调控件遮挡/前后层级 | `fstudio_canvas_reorder` | 一键置顶(`to_top`)、置底(`to_bottom`)、上移(`forward`)、下移(`backward`)，支持原生撤销 |
| 配弹窗或换页面底色/渐变 | `fstudio_page_configure_popup` / `fstudio_page_set_background` | 把 Basic 页设成弹窗，或直接改页面纯色/渐变底色 |
| 配串口 Modbus RTU / 网口 TCP | `fstudio_port_configure_modbus_rtu` / `fstudio_port_add_modbus_tcp` | 先用 `fstudio_port_list` 查端口，一键配好主站/从站并保存，拿 `device_id` 直接绑 4X |
| 管文本库 / 标签 / C宏 / 报警 | `fstudio_textlib_*` / `fstudio_label_*` / `fstudio_macro_*` / `fstudio_alarm_*` | 增删改查一步保存：多语言状态文字、符号地址标签、C 宏代码、位/字报警 |
| **一键保存并隔离编译** | **`fstudio_save_and_build(wait_seconds=30)`** | 1 次调用自动完成：保存工程 → 启动隔离编译 → 等到出结果，省掉三步往返 |
| 等慢任务出结果 | `fstudio_visible_job(job_id, wait_seconds=15)` | 查同一个 `job_id`，绝不重发写操作 |

> 提示：如果连的是旧版宿主没有某个新工具，看 [references/mcp-workflow.md](references/mcp-workflow.md) 里的降级替代方案。

## 四、做屏必须守住的 6 条铁律

1. **公共的东西只画一次**：底色、顶栏、导航栏、时间放进**公共页**（`fstudio_public_page_open`），业务页只画本页专属内容，绝不在每页里复制粘贴菜单。
2. **动态数据必须用原生控件**：标题、单位、实时数值、参数输入、状态灯、趋势图都用原生控件；只有复杂设备插画才导透明 PNG。**绝不把动态数字画死在图片里**。
3. **批量新建不是覆盖更新**：`fstudio_canvas_create_many` 遇到同名控件会直接拒绝。接手旧页面先用 `canvas_snapshot` 按稳定名字找出来，已有就改，没有才建，重名先排查。
4. **先保存，再重开/编译**：隔离编译读的是硬盘上已保存的文件，没保存的画布改动不会进编译产物；文字和数值控件在原生规则下可能会自动撑大尺寸（留意 `bounds_adjusted: true`），保存重开后还要再看一眼实际尺寸。
5. **实事求是汇报进度**：**已保存 ≠ 已编译 ≠ 离线模拟通过 ≠ 接真 PLC 正常**。做到哪一层就汇报哪一层，没测过的明确写“未验证”，绝不为了像原型而伪造通信正常或报警解除。
6. **守住安全边界**：没经过用户明确同意，不做真机下载、不写现场 PLC、不擅自删除用户工程或覆盖其他客户端正在改的页面。

## 五、按需查资料（不要一次全读，用到哪本翻哪本）

| 当前遇到什么事 | 去读这份资料 |
| --- | --- |
| 想直接抄常用控件和配置的 JSON 写法（文字/数值/RTU/TCP/切页/字开关/弹窗/文本库/标签/宏/报警/层级） | [references/recipes.md](references/recipes.md) |
| 想看批量操作细节、预设怎么合并、怎么用 `check_layout.py` 自动查对齐和越界 | [references/mcp-workflow.md](references/mcp-workflow.md) |
| 照设计稿画屏：公共页怎么分、字体单位怎么留白、透明 PNG 和状态灯怎么选 | [references/design-and-components.md](references/design-and-components.md) |
| 踩到 FStudio 怪坑：Modbus 4X 地址 65540、负数补码、小数位重复缩放、限值空对象、扇形进度、PNG 透明开关、串口保存 | [references/fstudio-native.md](references/fstudio-native.md) |
| 调工具报错、超时、宿主没加载新版 DLL、编译失败、离线模拟窗口关不掉 | [references/call-troubleshooting.md](references/call-troubleshooting.md) |
| 交付前怎么做分层验收、视觉比对怎么看、验收表怎么填 | [references/acceptance.md](references/acceptance.md) |
| 需要安装、构建、升级 MCP 或配置 Antigravity / Codex 客户端 | [references/bundled-mcp.md](references/bundled-mcp.md) |

## 六、高效做屏小窍门

- **先查一次，记下来复用**：同一工程的页面 UUID、串口 `device_id`、配色字号预设在任务里记好，不要每画一页就重新摸一遍。
- **同类控件先试 1 个再铺 30 个**：尤其是带公式、限值、RTU 地址或图片的控件，先拿 1 个跑通保存+重开+编译，确认没坑再批量铺开。
- **同样的错别硬重试**：连续报一样的错就立刻停手，缩成 1 个最小控件定位到底是参数错、属性错、编译错还是模拟错。
- **改视觉按优先级来**：先修“内容错/漏” → 再修“遮挡/层级” → 再修“位置/大小” → 最后调“字体/对齐/细节”。改完顺手看一眼旁边控件有没有被挤到。
