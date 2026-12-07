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
        {"member": "NormalInfo.BackColor", "value": "#FF1E293B"},
        {"member": "NormalInfo.BorderColor", "value": "#FF334155"}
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

## 4. 状态指示灯（本地 LB / Modbus RTU 4X 字内位）

```json
{
  "widgets": [
    {
      "name": "motor.run_lamp",
      "tool": "BitLampTool",
      "x": 40, "y": 210, "width": 32, "height": 32,
      "local_addresses": [{"member": "NormalInfo.ReadAddress", "address": 10}]
    },
    {
      "name": "alarm.high_lamp",
      "tool": "BitLampTool",
      "x": 90, "y": 210, "width": 32, "height": 32,
      "modbus_rtu_addresses": [
        {
          "member": "NormalInfo.ReadAddress",
          "device_id": "这里填本工程串口 device_id",
          "station": 1,
          "address": 200,
          "bit": 3
        }
      ]
    }
  ]
}
```
> 提醒：具体指示灯的地址属性路径（如 `NormalInfo.ReadAddress` 或其他字段名）若遇到不同版本差异，先用 `canvas_prepare` + `model_inspect` 确认一眼再批量铺。

---

## 5. 位操作按钮 & 切页按钮（`SwitchTool` 一步初始化动作）

```json
{
  "widgets": [
    {
      "name": "motor.btn_start",
      "tool": "SwitchTool",
      "x": 420, "y": 120, "width": 120, "height": 48,
      "bit_switch": {"action": "On", "address": 100}
    },
    {
      "name": "motor.btn_toggle",
      "tool": "SwitchTool",
      "x": 420, "y": 180, "width": 120, "height": 48,
      "bit_switch": {"action": "Switch", "address": 101}
    },
    {
      "name": "nav.to_settings",
      "tool": "SwitchTool",
      "x": 640, "y": 420, "width": 140, "height": 48,
      "switch_action": {"action_type": "WindowOper"}
    }
  ]
}
```
> 切页按钮建好后，再读取它的 `SwitchSettings.ActionList` 第 0 项（或单独调 `fstudio_canvas_configure_switch_action` 拿到带作用域的 `action.$ref`），把目标页面 UUID 写进去即可。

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

4. 保存 -> 隔离编译 -> 等编译结果 -> 离线模拟 -> 截图：
   fstudio_visible_save()
   -> build = fstudio_build_start()
   -> res = fstudio_build_status(build_id=build.build_id, wait_seconds=20)
   -> 确认 res.status == "completed" 且 res.compiler_success == true
   -> fstudio_simulate_compiled(build_id=build.build_id)
   -> 等待画面刷新 -> fstudio_simulator_capture(file="preview.png")
   -> 用完正常关窗：fstudio_simulator_close() -> fstudio_simulator_helper_close()
```
