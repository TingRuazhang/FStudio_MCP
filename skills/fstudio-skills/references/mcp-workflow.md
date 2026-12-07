# 高效驱动 FStudio MCP 实操手册

这份手册讲清楚：**怎么用最少的调用把屏画完、改准、查清**，以及怎么用 `check_layout.py` 自动揪出越界、重叠和对齐毛病。

---

## 一、优先走最快通道（以及旧版本怎么降级）

连上后先调 `fstudio_session_overview` 看一眼 `host.features`，确认当前宿主已加载最新插件。如果遇到老版本宿主少了某个新工具，按下面替换，别硬调不存在的接口：

| 缺少哪个新功能 | 老版本替代做法 |
| --- | --- |
| `fstudio_session_overview` | 依次调 `visible_state` → `pages_list` → `canvas_snapshot` |
| `fstudio_canvas_snapshot` | `canvas_state` 取 `graphics` 句柄 → `model_get` 分页读成员 → `model_get_many` 读 `Comment`/`UniqueId`/`Position` |
| `fstudio_canvas_create_many` | 单个控件走 `canvas_prepare` → `model_set_many` → `canvas_commit` |
| `fstudio_canvas_remove_many` | 逐个调 `fstudio_canvas_graphic_remove` |
| `fstudio_model_apply_many` | 展开成一次 `fstudio_model_set_many`（总计不超过 100 项） |
| `wait_seconds` 参数 | 用 `fstudio_visible_job` / `fstudio_build_status` 查同一个 ID 直到终态 |

> 升级提醒：Python 代码更新后要重连 MCP，C# 插件更新后要**先保存工程、关掉旧 FStudio、再重启**；如果 `session_overview` 显示 `pending_host_restart: true`，说明旧 FStudio 占着 DLL 没放手，重开宿主再运行安装脚本即可生效。

---

## 二、管好共享画布：别让多人/多任务互相打架

同一个 FStudio 进程里，**当前打开的工程、当前页、未提交的草稿都是共用的**：
- 切页、建草稿、改控件、保存、重开这一串动作，必须由**一个任务连续做完**，不要和其他修改画布的任务交错运行。
- 只读查资料（查 `catalog`、读离线 XML、跑 `check_layout.py`）可以随便并行。
- 传 `page_uuid` 是为了**防改错页**（像一把安全锁），它**不会**自动帮你切页；切页请显式调 `fstudio_page_open` 或 `fstudio_public_page_open`。
- 重开工程后，旧 `$ref` 句柄全部作废，直接调 `fstudio_canvas_snapshot` 按名字重新取。

---

## 三、接手旧页面 / 局部修改：4 步搞定

1. **找控件并顺带看值 + 内联布局体检**：调 `fstudio_canvas_snapshot`，带上 `page_uuid` 防错页，可用 `names`、`name_prefix`（如 `"card1."`）或 `types` 精准筛选，传 `members`（最多 10 个点路径）带出属性值；加上 **`audit: true, audit_overlaps: true`** 还能顺便把越界、未命名、重名、非包含型局部重叠一起查完！
   - 如果返回里有 `missing_names` 或 `duplicate_names`，先弄清为什么少名字/重名，**不要盲目挑第一个改**。
2. **补读其余字段**：快照里已经有名字、UUID、类型、坐标、`z_index` 和宽高，不用再重复读；要看其他属性，打包进 1 次 `fstudio_model_get_many`（最多 **200** 项）。
3. **打包修改、对齐、克隆或删除**：
   - 多个控件设**同样的值**（比如统一背景色）→ `fstudio_model_apply_many`（展开总数 <= **200**）。
   - 多个控件设**不同的值** → `fstudio_model_set_many`（<= **200** 项）。
   - 对齐/等距分布/等宽等高/整体平移 → **`fstudio_canvas_layout`**（1 个事务搞定）。
   - 相同控件原地平铺多份 → **`fstudio_canvas_duplicate`**（1 个事务深拷贝 1～20 份）。
   - 调整谁挡住谁 → **`fstudio_canvas_reorder`**（置顶/置底/上移/下移）。
   - 清掉一批旧控件 → `fstudio_canvas_remove_many`（<= 100 个，1 个撤销步）。
4. **保存并验证**：快速操作走长连接复用命名管道并在宿主内短等 1.5 秒，绝大多数调完一次就返回 `completed`。做完一页直接调 **`fstudio_save_and_build(wait_seconds=30)`** 一步完成保存+隔离编译。

> 易混提醒：编辑器模型里的路径是 `Position.Width`，**不是** XML 里的 `DisplaySettings.Position`。不确定属性名时，对着对象调一次 `fstudio_model_inspect` 看真实公开属性。

---

## 四、批量创建控件（`fstudio_canvas_create_many`）省心用法

- **容量上限**：单批 **1～80** 个控件、最多 **30** 个 `presets`；单个控件最多 60 个 `properties`、8 个本地地址、8 个 RTU 地址、8 个 TCP 地址；全批展开最多 **3,000** 个属性。
- **工具名可简写**：直接写 `"StaticTextTool"`、`"NumericCharTool"`、`"RectangleTool"`、`"SwitchTool"`（注意：**状态指示灯也是 `SwitchTool` 设 `tool_properties.IsIndicator=true`**，没有单独的 `BitLampTool`），不用背长命名空间。
- **合并规则**：`presets` 里放共用样式和模式（别把上一工程的 UUID 或未经核对的设备地址写进通用预设）；控件自身写的字段会覆盖预设里的同名字段，坐标 `x/y/width/height` 和唯一 `name` 必须每个控件自己写。
- **一站式内联配置**：不用建完控件再一个个调配置工具，下面这些都能在批量创建时（或预设里）**一次写进去**：
  - `local_addresses`：本地位/字寄存器
  - `modbus_rtu_addresses`：已启用串口的 Modbus RTU 4X 地址（位地址加 `bit: 0..15`）
  - `modbus_tcp_addresses`：已添加网口 Modbus_TCP 从站的 4X 地址（位地址加 `bit: 0..15`）
  - `numeric_zoom`：数值倍率/偏移（`NumericCharTool`）
  - `numeric_limits`：数值上下限常量，`use_limit: true`（`NumericCharTool`）
  - `bit_switch` / `window_switch` / `word_switch` / `switch_action`：位按钮、切页弹窗按钮、写字/加减按钮或其余原生开关动作（`SwitchTool`，四选一）
  - **`switch_labels` / `switch_label_style` / `switch_colors` / `switch_indicator`**：一步配好开关/指示灯各状态的显示文字、字体配色、状态填充/边框色与位/字指示寄存器（`SwitchTool`）
- **调层级不重画**：先用 `fstudio_canvas_snapshot` 看各控件 `z_index`，再调 `fstudio_canvas_reorder`（`to_top` / `to_bottom` / `forward` / `backward`）调前后遮挡。
- **静态文字注意**：`text` / `text_style` 仅用于 `StaticTextTool`，且 `text` 不能为空白；其他按钮/指示灯的标题要走各自真实模型属性。
- **盯紧 `bounds_adjusted`**：FStudio 会按字号、字库和数字位数自动撑大控件，返回 `bounds_adjusted: true` 时一定要看 `actual_bounds`，别让撑大的文字把旁边单位挤歪；保存重开后再回读一次确认最终尺寸。

> 完整 JSON 模板直接抄 [recipes.md](recipes.md)。

---

## 五、公共页与业务页怎么分工

画多页工程前，先列一张简单分工表（心里有数就行）：
- **公共页**（`fstudio_public_page_open`）：放全局底色、顶栏、导航按钮、系统时间。
- **业务页**：只放这一页自己的工艺图、参数表、曲线和按钮，**绝不重复画公共栏**。
- **快照注意**：`fstudio_canvas_snapshot` 只看“当前这一页自己顶层的控件”，不包含继承来的公共页内容，也不展开编组内部。所以不能只看子页快照没菜单就以为公共菜单丢了——要**进离线模拟切页看合在一起的效果**。

---

## 六、用 `check_layout.py` 自动查越界、重叠和对齐

脚本完全只读，不连宿主、不改工程。支持把 `fstudio_canvas_snapshot` 的输出 JSON（不管是原始快照还是 MCP 的 `{status, result}` 包装）直接存盘来查。

### 用法 1：零配置一键体检（`--auto-audit`）

不用手写计划文件，马上查出：**超出屏幕边界、未命名控件、重名控件**：
```powershell
python <skill-dir>/scripts/check_layout.py --snapshot <task-dir>/snapshot.json --auto-audit
```
想顺便把页面上所有互相重叠的控件也列出来，加上 `--check-overlaps` 即可（注意底板矩形和上面文字的重叠会一并提示，适合用来排查非预期的文字撞车）。

### 用法 2：按布局计划精准验收（`--plan`）

把本页要检查的预期写进 `layout-plan.json`（下面每项都是可选的，需要啥写啥）：

```json
{
  "page_uuid": "填快照里真实的页面 UUID",
  "tolerance": 1,
  "check_bounds": true,
  "expected": [
    {"name": "settings.target", "bounds": {"x": 240, "y": 120, "width": 180, "height": 56}},
    {"name": "settings.caption", "type": "Flexem.Studio.Components.Graphicses.StaticTextInfo"}
  ],
  "forbidden_names": ["shared.background", "shared.header", "shared.navigation"],
  "align": [
    {"edge": "center_y", "names": ["settings.caption", "settings.target"]},
    {"edge": "left", "names": ["settings.caption", "settings.caption2"]}
  ],
  "gaps": [
    {"axis": "x", "before": "settings.caption", "after": "settings.target", "min": 12, "max": 24}
  ],
  "no_overlap": [
    ["settings.caption", "settings.target", "settings.unit"]
  ],
  "same_size": [
    {"dimension": "both", "names": ["card1.bg", "card2.bg", "card3.bg"]}
  ]
}
```

运行命令（如果一页超过 100 个控件有分页，把每一页都用 `--snapshot` 传进去，直到 `next_offset: null`）：
```powershell
python <skill-dir>/scripts/check_layout.py --snapshot page-0.json --snapshot page-100.json --plan layout-plan.json
```

规则说明：
- `check_bounds: true`：自动查所有控件是否超出页面 `0..width` / `0..height`。
- `align.edge`：支持 `left`、`right`、`top`、`bottom`、**`center_x`**、**`center_y`**。
- `gaps`：`axis` 填 `x` 或 `y`，检查 `after` 起点减去 `before` 末端是否 >= `min`（可选同时限制 <= `max`）。
- `no_overlap`：声明同一组里不能打架重叠的控件名单（也支持写 `{"names": [...], "min_gap": 4}` 要求留最小缝隙），不会误报背景卡片和文字的正常叠放。
- `same_size`：检查一组控件是否等宽（`width`）、等高（`height`）或宽高全等（`both`）。
- 退出码：`0` = 全部通过，`1` = 查出问题（JSON 里带 `issue_counts` 分类汇总），`2` = 输入文件残缺或格式错误。

> 提醒：`check_layout.py` 只看顶层矩形框数据，看不到编组内部、字有没有缺字、透明边有没有毛刺——最终交付仍需结合离线模拟截图确认。
