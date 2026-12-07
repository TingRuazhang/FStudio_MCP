# FStudio 原生“怪脾气”与 3.0.15685.0 避坑大全

这份文档汇总了在 **FStudio 3.0.15685.0（F010 等机型）** 实测踩过的原生怪坑。遇到编译怪错、数值不对、地址失效或图片发黑时，按目录直接查对应那一条就行。

> 说明：以下是针对已验证版本的真实排坑记录，换其他 FStudio 版本时先拿 1 个最小样板控件复现确认，不要盲目照搬。

---

## 1. 控件模式先选对，再配里面的属性

- **显示和输入是同一个工具**：`NumericCharTool` 同时负责“数值显示”和“数值输入”，先通过 `tool_properties.OperationAttrib` 选好 `NumericDisplay` 或 `NumericInput`，再改类型、地址、小数位、键盘和限值。
- **读写共用地址时别乱碰 `WriteAddress`**：很多控件默认读写用同一个地址，没开启“独立读写地址”前，`WriteAddress` 可能是空的；先读开关再决定要不要初始化独立写地址。
- **模型路径 ≠ XML 路径**：写 `model_get`/`model_set` 时用 `model_inspect` 看到的 C# 属性名（如 `Position.Width`），不要直接照抄 `.wcfg` 文件里的 XML 标签（如 `DisplaySettings.Position`）。
- **已知崩溃雷区**：绝对不要读 `EllipseInfo.Normal`（厂商原生 getter 会栈溢出直接炸掉 FStudio，宿主已拦截，改读 `NormalInfo`）。

---

## 2. Modbus RTU 4X 地址为什么有时“能保存却编译报寄存器失效”

- **新旧两种地址模型**：FStudio 里同时存在旧式 `AddressInfo` 和新式带 `Raw` 的 `AddressData`，**千万别混着改**。最省心的办法是直接用 `fstudio_address_configure_local` / `fstudio_address_configure_modbus_rtu`（或直接写在 `fstudio_canvas_create_many` 的 `local_addresses` / `modbus_rtu_addresses` 里）。
- **4X 寄存器号必须是组合 ID `65540`**：在 `3.0.15685.0` 里，标准 Modbus RTU 4X 字寄存器的完整身份是 `Id=65540 / Word`（驱动号 4 + 字宽 1 组合而成）。如果用错工厂把 `65540` 拆成 `Id=4`，编辑器里看着一切正常、也能保存，但**一编译就报“设备寄存器失效”**！MCP 内置的 RTU 配置工具已经帮你处理好了这个坑。
- **字内位 vs 线圈**：用位灯读 4X 字里的某一位（如 `40100.3`）时，在 `modbus_rtu_addresses` 里传 `address: 100, bit: 3`；切回本地位地址 `LB` 时，MCP 会自动清掉残留的“字内位”标志。
- **不同工程的设备 ID 不能照搬**：每次换工程先调 `fstudio_session_overview` 拿当前工程真实的 `device_id`。

---

## 3. 负数、小数位与倍率（Zoom）的三大坑

1. **有符号负数要先设 `DataType` 再设限值**：16 位有符号数范围是 `-32768..32767`。就算 PLC 里按 `uint16_t` 存，负值也可能按补码传过来；新式数值控件里 `ReadAddress.DataType`（显示解释）和 `Raw.DataType`（底层通信）可能分开存，有负数需求时要逐层回读并用负原始值实测。
2. **小心 `DecimalValue` 和 `Zoom` 重复缩放！**：在 `3.0.15685.0` 里实测发现，有时光把小数位 `DecimalValue` 设为 `1`，显示值就已经自己缩小了 10 倍；如果同时又配了 `numeric_zoom(gain=0.1)`，结果就会变成缩小 100 倍！
   - **正确做法**：先拿 1 个测试控件，填个一眼能算出来的原始值（比如 `1234` 和 `-56`），在离线模拟里单独试 `DecimalValue`、再试 `Zoom` 和 `decimal_scaling`，确认实际乘了几倍再推广到全工程。
3. **3.0.15685.0 数值上下限空对象 Bug（必看）**：
   - 在本版本中，如果数值控件的 `NumericLimit.UseLimit` 为 `false`，保存时会直接把 `MinLimit` / `MaxLimit` 子对象扔掉，重开后再编译会直接空引用报错！
   - **解决办法**：选完 `DataType` 后，用 `fstudio_numeric_configure_limits`（或在批量创建里配 `numeric_limits`）传入 `use_limit: true` 和完整的 `min`/`max`（比如 `-32768..32767`），同时关闭不需要的溢出变色/闪烁即可稳过编译。

---

## 4. 想画动态圆环进度条，别选错控件！

| 控件 | 实际能干嘛 | 常见误用 |
| --- | --- | --- |
| `BarTool`（选 `Sector` 扇形） | **真正的动态进度弧**，弧长随寄存器值伸缩 | 注意它量程属性原生拼错了，叫 **`Minimun` / `Maximun`**（不是 Minimum/Maximum）！ |
| `SectorRingTool` | 静态扇环图元（起止角是写死的常量） | 只能整体旋转/缩放，不能当数据驱动的进度弧 |
| `MeterTool` | 指针仪表（带刻度和指针） | 别把 `MeterDisplay` 当成扇形进度条枚举 |

- `BarTool` 的 `Generic.Angle.Scale` 是**内外环半径百分比**，不是数值倍率。
- 如果用上下界变色，本版本要求**下界必须严格小于上界**（不能都设 0），否则子规则报错但根节点 `BrokenRulesCollection` 可能还显示为空。

---

## 5. PNG 透明通道与图片导入编译报错

- **导入图片编译报“请从文件或者图库导入图片”**：因为原生序列化会漏写 `<PictureOrigin>File</PictureOrigin>`。直接用 `fstudio_import_image(..., repair_origin=true)` 一次搞定导入+补标签+重开。
- **PNG 透明底在屏上变黑/变白**：导完图片后，核对 `NormalInfo.AlphaColor.IsUsePngAlphaChannel` 是否开启，并进离线模拟看叠加在公共底板上的实际效果，避免背景色把底层挡住。

---

## 6. 通信、文本库、标签与报警的原生落盘规则

- **通信配置（串口 Modbus RTU / 网口 Modbus TCP）**：保存在 `HMI\System\ConnectInfo.cfg` 对应的 `HMIInfo` 模型里，普通画布的 `fstudio_visible_save` **不一定**把它写进硬盘！直接用 `fstudio_port_configure_modbus_rtu`、`fstudio_port_add_modbus_tcp` 或 `fstudio_port_remove_ethernet_plc`，工具会自动校验并调用 `HMIInfo.SaveToFile` 落盘，再调 `fstudio_address_configure_modbus_rtu` / `fstudio_address_configure_modbus_tcp` 绑定寄存器。
- **报警库存在 SQLite（`fs2.s3db`），不在普通 XML**：FStudio 3.x 的 `AlertAndEventConfigInfo` 保存前会清空旧集合，实际报警条目存在内置数据库里，且定制纯文字报警需设 `UsingType = None`（不是 Custom）。请直接用 `fstudio_alarm_list` / `fstudio_alarm_add` / `fstudio_alarm_remove`，不要手改 `AlertAndEventConfigInfo.cfg`。
- **文本库、地址标签、C 宏**：`fstudio_textlib_*`、`fstudio_label_*`、`fstudio_macro_*` 都会自动走原生保存和编译队列标记；其中修改或新增 C 宏后会自动标记 `NeedRebuild = true`，随后编译即可生效。

---

## 7. 本版本已知踩坑速查表（3.0.15685.0）

| 怪现象 | 常见原因 | 怎么避坑 |
| --- | --- | --- |
| 数字把右边的单位挤跑了 | 重开工程后数值框被自动撑宽（例如从 90 扩成 121），单位没跟着右移 | 先保存重开回读最终宽度，再按最终宽度摆单位 |
| 子页设为透明，模拟却变黑底 | 公共页背景色属性没生效，公共页底层矩形才生效 | 实测对比并在模拟中检查是否挡住弹窗/键盘 |
| 手动双击 FSGUI 只有白窗 | 没带工程编译产物参数，进程跑着不代表加载了工程 | 用 `fstudio_simulate_compiled` 或 FStudio 原生离线模拟入口启动 |
| 某些控件能保存却编不过 | 本版本原生编译器拒绝 `Camera/DataTransmission/Pipe/Slider/StopWatch/StreamingMedia/TimePiece/Timer`；`WindowSelector` 会导致无法重开（已拦截） | 建控件前先调 `fstudio_drawing_tools` 看 `status` |
| 离线改完 XML 没生效 | 工程在编辑器里还开着，一保存就把磁盘改的盖回去了 | 必须离线改 XML 时，先关工程、留备份、改完再原生重开并编译 |
