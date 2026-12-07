# 常用控件速查配方（拿来即改）

下面都是实测通过的最小可用 JSON 写法，直接套到 `fstudio_canvas_create_many` 里就能用。
记住三件事：
1. `tool` 可以直接写**短名**（如 `StaticTextTool`、`NumericCharTool`、`SwitchTool`），MCP 会自动补全命名空间。
2. 例子里的地址和 `device_id` 都是占位演示，正式干活前先调 `fstudio_session_overview` 拿到本工程真实的串口 `device_id`，按点表替换。
3. 画完记得看返回里的 `bounds_adjusted`（有没有被 FStudio 自动撑大），确认没问题后调 `fstudio_visible_save` 保存。

---

## 1. 卡片背景 + 标题文字（用 `presets` 省代码）

```json
{
  "presets": {
    "card": {
      "tool": "RectangleTool",
      "properties": [
        {"member": "NormalInfo.Fill.UseFill", "value": true},
        {"member": "NormalInfo.Fill.BackgroundFillColor", "value": "#FF1E293B"},
        {"member": "NormalInfo.BorderStyle.IsLineUsed", "value": true},
        {"member": "NormalInfo.BorderStyle.LineColor", "value": "#FF334155"}
      ]
    },
    "label": {
      "tool": "StaticTextTool",
      "text_style": {"font_size": 18, "color": "#FFE2E8F0", "bold": false}
    }
  },
  "widgets": [
    {"name": "motor.card", "preset": "card", "x": 20, "y": 80, "width": 360, "height": 180},
    {"name": "motor.title", "preset": "label", "text": "1# 电机运行监控", "text_style": {"font_size": 22, "bold": true}, "x": 36, "y": 96, "width": 220, "height": 34},
    {"name": "motor.rpm_label", "preset": "label", "text": "当前转速 (RPM)", "x": 36, "y": 148, "width": 160, "height": 32}
  ]
}
```
> 坑点提醒：`StaticTextTool` 批量新建时 `text` **不能为空或纯空格**，否则会被提前拒绝（避免编出能保存但编译报错的空文字控件）。

---

## 2. 本地寄存器数值显示 & 数值输入（一次配完模式、地址和限值）

```json
{
  "presets": {
    "num_display": {
      "tool": "NumericCharTool",
      "tool_properties": {"OperationAttrib": "NumericDisplay"},
      "properties": [
        {"member": "NormalData.IntegerValue", "value": 4},
        {"member": "NormalData.DecimalValue", "value": 1}
      ],
      "numeric_limits": {"min": 0, "max": 9999, "use_limit": true}
    },
    "num_input": {
      "tool": "NumericCharTool",
      "tool_properties": {"OperationAttrib": "NumericInput"},
      "properties": [
        {"member": "NormalData.IntegerValue", "value": 4},
        {"member": "NormalData.DecimalValue", "value": 1}
      ],
      "numeric_limits": {"min": 0, "max": 3000, "use_limit": true}
    }
  },
  "widgets": [
    {
      "name": "motor.rpm_val", "preset": "num_display",
      "x": 210, "y": 144, "width": 140, "height": 40,
      "local_addresses": [{"member": "NormalData.ReadAddress", "address": 100}]
    },
    {
      "name": "motor.set_rpm", "preset": "num_input",
      "x": 210, "y": 196, "width": 140, "height": 40,
      "local_addresses": [{"member": "NormalData.ReadAddress", "address": 102}]
    }
  ]
}
```
> 坑点提醒：在 FStudio `3.0.15685.0` 里，数值控件建议始终带上 `numeric_limits` 且 `use_limit: true`，防止原生保存时丢掉上下限子对象导致编译崩溃。

---

## 3. Modbus RTU 4X 数值显示（含负数 Int16、倍率 Zoom、限值，一步到位！）

以前要调 4～6 个工具，现在在 `fstudio_canvas_create_many` 里**一次配完**：

```json
{
  "presets": {
    "rtu_temp": {
      "tool": "NumericCharTool",
      "tool_properties": {"OperationAttrib": "NumericDisplay"},
      "properties": [
        {"member": "NormalData.DataType", "value": "Int16"},
        {"member": "NormalData.ReadAddress.DataType", "value": "Int16"},
        {"member": "NormalData.IntegerValue", "value": 4},
        {"member": "NormalData.DecimalValue", "value": 1}
      ],
      "numeric_zoom": {"gain": 0.1, "offset": 0, "decimal_scaling": false},
      "numeric_limits": {"min": -32768, "max": 32767, "use_limit": true}
    }
  },
  "widgets": [
    {
      "name": "tank1.temp", "preset": "rtu_temp",
      "x": 120, "y": 160, "width": 140, "height": 40,
      "modbus_rtu_addresses": [
        {
          "member": "NormalData.ReadAddress",
          "device_id": "这里填 session_overview 查到的串口 device_id",
          "station": 1,
          "address": 101
        }
      ]
    }
  ]
}
```
> 注意：
> - `address` 是 4X 的 **1 基字地址**（1..65536），例如 40101 填 `101`。
> - 改了 `DecimalValue` 又配了 `numeric_zoom` 时，**一定要在离线模拟里用已知原始值测一下**，避免小数位和倍率重复缩放！

---

## 4. 状态指示灯（FStudio 原生用 `SwitchTool` 设 `IsIndicator=true`）

> 提醒：在 FStudio `3.0.15685.0` 里**没有独立的 `BitLampTool` / `WordLampTool`**，位指示灯与字指示灯都是把 `SwitchTool` 的 `tool_properties.IsIndicator` 设为 `true`，再配 `switch_indicator`、`switch_labels` 和 `switch_colors` 即可！

```json
{
  "widgets": [
    {
      "name": "motor.run_lamp",
      "tool": "SwitchTool",
      "tool_properties": {"IsIndicator": true},
      "x": 40, "y": 210, "width": 96, "height": 36,
      "switch_indicator": {"address": 10, "mode": "Bit"},
      "switch_labels": ["停止", "运行"],
      "switch_label_style": {"font_size": 14, "color": "#FFFFFFFF", "bold": true},
      "switch_colors": ["#FF475569", "#FF16A34A"]
    },
    {
      "name": "alarm.high_lamp",
      "tool": "SwitchTool",
      "tool_properties": {"IsIndicator": true},
      "x": 150, "y": 210, "width": 96, "height": 36,
      "switch_indicator": {
        "address": 200, "mode": "Bit",
        "device_id": "这里填本工程串口或网口 device_id",
        "station": 1, "bit": 3
      },
      "switch_labels": ["正常", "报警"],
      "switch_colors": [{"fill": "#FF334155", "border": "#FF64748B"}, {"fill": "#FFDC2626", "border": "#FFFCA5A5"}]
    }
  ]
}
```

---

## 5. 带文字与配色的按钮 & 切页/写字按钮（`SwitchTool` 一步到位）

```json
{
  "widgets": [
    {
      "name": "motor.btn_start",
      "tool": "SwitchTool",
      "x": 420, "y": 120, "width": 120, "height": 48,
      "bit_switch": {"action": "On", "address": 100},
      "switch_labels": ["启动", "运行中"],
      "switch_label_style": {"font_size": 16, "color": "#FFFFFFFF", "bold": true},
      "switch_colors": ["#FF2563EB", "#FF16A34A"]
    },
    {
      "name": "nav.to_settings",
      "tool": "SwitchTool",
      "x": 640, "y": 420, "width": 140, "height": 48,
      "window_switch": {"oper_type": "Switch", "window_uuid": "这里填 pages_list 查到的目标页面 UUID"},
      "switch_labels": "参数设置",
      "switch_colors": ["#FF334155"]
    },
    {
      "name": "recipe.step_up",
      "tool": "SwitchTool",
      "x": 560, "y": 120, "width": 100, "height": 44,
      "word_switch": {"mode": "Add", "address": 100, "value": 1, "min_value": 0, "max_value": 100, "loop": "ForwardLoop"},
      "switch_labels": "+1"
    }
  ]
}
```
> 说明：`window_switch` 支持 `Switch`/`Popup`/`Close`/`Return`/`BackHome` 等；`word_switch` 支持 `Constant`/`Add`/`Subtract`。已建好的按钮想改字/颜色/指示灯地址，可用 `fstudio_canvas_configure_switch_appearance`。

---

## 6. 导入透明 PNG 设备图（一步防编译报错）

1. 先建一个空 `StaticPictureTool`（批量或 `canvas_prepare` 都行），拿到它的 `$ref`。
2. 调 `fstudio_import_image(ref="...", file="D:/assets/pump.png", repair_origin=true)`。
   - 会自动校验图片格式和 8 MiB 限制、复制到工程 `HMI/Lib/ImportImage`、写入图片数据，并自动保存、补上 `<PictureOrigin>File</PictureOrigin>` 后重开工程，避免编译报“请从文件或者图库导入图片”。
3. 重开后记得用 `canvas_snapshot` 重新取句柄，并检查 `NormalInfo.AlphaColor.IsUsePngAlphaChannel` 是否为 `true`（需要透明底时）。

---

## 7. 查、改、删、编、模拟一条龙（最省轮次组合拳）

```text
1. 查一整个模块的控件并顺带看数值配置：
   fstudio_canvas_snapshot(
     name_prefix="motor.",
     types=["NumericCharInfo", "StaticTextInfo"],
     members=["NormalData.IntegerValue", "NormalData.DecimalValue"]
   )

2. 把 5 个卡片一起改成同样宽度：
   fstudio_model_apply_many(
     refs=[ref1, ref2, ref3, ref4, ref5],
     properties=[{"member": "Position.Width", "value": 240}]
   )

3. 批量清掉不要的旧控件（1 个撤销步）：
   fstudio_canvas_remove_many(page_uuid="...", refs=[old1, old2, old3])

4. **对齐、等距、原地克隆、改底色 + 一键保存编译 + 离线模拟**：
   - 水平等距排开 4 个按钮（留 12 px 间距）：`fstudio_canvas_layout(refs=[r1,r2,r3,r4], layout_op="distribute_h", gap=12)`
   - 把做好的 1 组监控卡纵向下拉克隆 4 份：`fstudio_canvas_duplicate(ref=card_ref, count=4, dx=0, dy=90, name_prefix="row_")`
   - 给当前页设深蓝底色：`fstudio_page_set_background(uuid="...", fill_mode="SolidColor", background_color="#FF0F172A")`
   - 回读顺带做体检：`fstudio_canvas_snapshot(audit=true, audit_overlaps=true)`
   - **一步保存并隔离编译**：`res = fstudio_save_and_build(wait_seconds=30)`
   -> 确认 `res.status == "completed"` 且 `res.compiler_success == true`
   -> `fstudio_simulate_compiled(build_id=res.build_id)`
   -> 等待画面刷新 -> `fstudio_simulator_capture(file="preview.png")`
   -> 用完正常关窗：`fstudio_simulator_close()` -> `fstudio_simulator_helper_close()`
```

---

## 8. 通信口配置 + Modbus TCP 4X 绑定

```text
1. 先看当前有哪些串口和网口 PLC：
   fstudio_port_list()

2. 启用 COM1 为 Modbus RTU 主站（9600, 8N1, RS485两线）：
   fstudio_port_configure_modbus_rtu(
     port_name="COM1", enabled=true, baud=9600,
     data_bits=8, stop_bits=1, parity="None", work_mode="RS485_2",
     default_station=1, alias="PLC1"
   )

3. 新增一台网口 Modbus_TCP 从站，拿返回的 ethernet_plc.device_id：
   fstudio_port_add_modbus_tcp(ip="192.168.1.200", port=502, default_station=1, alias="TCP_PLC")

4. 批量建控件直接绑 Modbus TCP 地址（或在已建控件上调 fstudio_address_configure_modbus_tcp）：
   {"modbus_tcp_addresses": [{"member": "NormalData.ReadAddress", "device_id": "<tcp_device_id>", "station": 1, "address": 40001 的偏移即 1}]}
```

---

## 9. 弹窗页、控件层级、文本库、标签、C 宏与报警

```text
1. 建一个居中的弹窗页，并用按钮弹出/关闭它：
   pop = fstudio_page_create(name="参数弹窗", width=480, height=320, is_popup=true, popup_position="Center", show_title_bar=true, show_close_button=true)
   -> 按钮用 window_switch: {"oper_type": "Popup", "window_uuid": pop.page.uuid}
   -> 弹窗内放关闭按钮：window_switch: {"oper_type": "Close"}

2. 调整控件遮挡顺序（比如把遮住文字的底板放到底层）：
   fstudio_canvas_reorder(ref="<底板$ref>", action="to_bottom")

3. 文本库新增多状态条目：
   fstudio_textlib_add(name="设备状态文本", statuses=["停止", "运行中", "故障报警"])

4. 新增符号地址标签：
   fstudio_label_add(name="主电机转速", address_type="Word", address=100, data_type="UInt16")

5. 新增一段 C 宏脚本：
   fstudio_macro_add(name="calc_speed", macro_type="CommonMacro", source_code="void main()\n{\n    int v = GetWordVal(LW, 100);\n    SetWordVal(LW, 102, v * 10);\n}\n")

6. 新增一条位报警和一条字上限报警：
   fstudio_alarm_add(text="急停按钮被按下", address_type="Bit", address=10, trigger_on=true, urgency="HIGH_LEVEL", buzzer=true)
   fstudio_alarm_add(text="炉温过高", address_type="Word", address=200, comparator="Greater", threshold=120, urgency="NORMAL_LEVEL")
```
