# 常见报错与卡顿排查指南

核心原则：**先搞清是哪一层出的错，再动手修**；千万别连不上或超时了就盲目重发创建命令，越试越乱。

---

## 一、一眼对号入座

| 看到的现象 | 先查什么 | 怎么处理 |
| --- | --- | --- |
| 技能加载了，但没有 `fstudio_*` 工具 | 客户端的 `mcp_config.json` 注册了没、启动路径对不对 | 按 [bundled-mcp.md](bundled-mcp.md) 检查注册配置并刷新 MCP |
| 工具列表里有新工具，调了却报 `Unknown host operation` | 运行中的 FStudio 还在用老 DLL（看 `fstudio_session_overview` 的 `host.features` 和 `pending_host_restart`） | 保存工程 → 关掉旧 FStudio → 重跑 `install-visible-host.ps1` → 重启宿主 |
| 连上 MCP 了，但报 `No open project` 或 `outside workspace` | 调 `fstudio_session_overview` 看 `host.workspace_match` 和 `active_project` | 确保客户端 `--workspace` 和 `host-settings.json` 的 `workspace` 完全一致，再打开工程 |
| 写操作返回 `queued`/`running` 和 `job_id` | 任务只是还在排队或执行，**不是失败** | 调 `fstudio_visible_job(job_id, wait_seconds=15)` 等**同一个**任务，绝对别重发写命令 |
| 报句柄失效 / 不属于当前页 | 工程是不是刚重开过，或者中途切了别的页 | 用 `fstudio_canvas_snapshot` 重新拿句柄；草稿如果切页后关不掉，切回原页再 `discard` |
| 属性路径报错或子对象为 null | 是不是把 XML 标签名当成 C# 属性名，或者没先选控件模式 | 对控件调 `fstudio_model_inspect` 看真实公开属性名，空子对象走专用初始化工具 |
| 能保存、能重开，但编译报错 | 读 `fstudio_build_status` 里的 `native_result` 和错误明细 | 缩成 1 个最小控件，查 [fstudio-native.md](fstudio-native.md) 的地址/限值/图片/不支持控件坑 |
| 编译过了，但模拟器画面或数字不对 | 查有没有加载最新编译产物、小数位与倍率是否叠加、PNG 透明开关开没开 | 用能手算的测试值 + 截图逐项核对，别靠狂改样式遮掩 |

---

## 二、超时和慢任务怎么处理（别手滑重复建！）

1. **启动 FStudio 别急着连**：用 `fstudio_visible_start(wait_seconds=15)` 一次等就绪。如果超过 15 秒返回了 `starting`，再调 `fstudio_visible_state` 确认；**进程还活着时绝对不要再启动第二个 FStudio**。
2. **超时 ≠ 失败**：任何写操作超时或返回 `job_id`，第一步都是调 `fstudio_visible_job(job_id, wait_seconds=15)` 查原任务。
   - 如果实在查不到任务记录，先调 `fstudio_canvas_snapshot` 按控件名字确认画布上到底建没建成，**确定没建成才能重试**。
3. **草稿清理**：用 `canvas_prepare` 摸索控件时，哪怕中途报错也要记得 `fstudio_canvas_discard(draft_id)`；注意 `discard` 只丢草稿，删已经放上画布的控件要用 `canvas_graphic_remove` / `canvas_remove_many`。

---

## 三、隔离编译与离线模拟常见坑

### 1. 隔离编译（`build_start` → `build_status`）
- 编之前**必须先 `fstudio_visible_save`**！隔离编译拿的是硬盘上的已保存快照。
- 查结果推荐用 `fstudio_build_status(build_id, wait_seconds=20)`，一次等出结果。
- 记住：`status == "completed"` **不等于编译成功**！必须同时确认 `compiler_success == true` 且 `cleanup_complete == true`。
- 取消编译（`fstudio_build_cancel`）后也要继续查到 `cleanup_complete == true`，防止残留进程卡住下一次编译。

### 2. 用编译产物直接离线预览（`fstudio_simulate_compiled`）
- 传入已确认 `compiler_success == true` 的 `build_id`，它会自动核对源码哈希和产物哈希，把产物放进本工程 `Bin` 并用官方 `SimPlc` 参数启动预览，**不重复编译、不清空 `temp` 历史记录**。
- **为什么明明没改界面却报“源码变了要重编”？** 因为重开 FStudio 工程有时会自动刷新内部系统数据库（如 `fs2.s3db`），重新保存并跑一次 `build_start` 即可。
- **为什么报“已有模拟器在运行”？** 为避免覆盖正在使用的 `Bin`，必须先关掉旧预览窗口。

### 3. 截图与正常关窗
- `fstudio_simulator_capture` **只负责截图**，不会帮你点按钮。点完页面切换或按钮后，等画面刷新完再截图，截完核对标题和状态再保存，别把上一页的图存成下一页。
- 结束预览的正确顺序：
  1. 调 `fstudio_simulator_close()`（如果是手动从宿主开的同一工程预览，用 `fstudio_simulator_close_project_preview()`）请求正常关窗，确认模拟窗口退出。
  2. 调 `fstudio_simulator_helper_close()` 正常关闭配套的后台 FCS 辅助进程。
  - 这两个工具都只动本宿主自己拉起来的进程，不会暴力杀别人正在用的软件；如果重启过宿主丢失了归属，需要人工核对后再单独关闭。
