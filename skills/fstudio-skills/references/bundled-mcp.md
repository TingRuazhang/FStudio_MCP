# MCP 安装、配置与升级说明

技能文档和 MCP 服务可以分开装，也可以用 Release 一体包一起装。**千万别以为技能装好了、MCP 就自动连上了**——装完一定要按下面核实实际文件和客户端配置。

---

## 一、先确认你电脑上是什么安装方式

1. **独立仓库安装（推荐开发/直接克隆使用）**：
   - 仓库克隆在较短路径下，例如 `C:\MCP\FStudio_MCP_gh`（注意：FStudio 原生限制工程目录最长 **90 个字符**，路径越短越省心）。
   - 用 64 位 PowerShell 7 构建桥接程序与宿主插件：
     ```powershell
     & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\build.ps1'
     & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '.\install-visible-host.ps1'
     ```
   - 如果 FStudio 没装在默认目录 `C:\Program Files (x86)\Flexem\FStudio 3.x`，给上面两个脚本加上 `-FStudioBin` / `-FStudioRoot` 参数。
   - 插件生成在仓库自己的 `artifacts\visible-addin\` 里，**不会污染厂商安装目录**。

2. **Release 一体包安装（`Fstudio_skills.zip`）**：
   - 先检查 `<技能目录>\mcp\server.py` 是否存在（如果只有 `SKILL.md` 和 `references/`，说明只是纯文档技能，需配合独立 MCP 使用）。
   - 具备 `mcp/` 目录时，运行内置脚本一键构建并生成本地配置片段 `mcp\mcp.local.json`：
     ```powershell
     & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoLogo -NoProfile -File '<技能目录>\scripts\setup_mcp.ps1' -PythonExecutable '<Python3.11+完整路径>' -Workspace '<工程工作区>' -FStudioRoot 'C:\Program Files (x86)\Flexem\FStudio 3.x'
     ```

---

## 二、把 MCP 接到你的 AI 客户端

如果 `server.py --help` 中包含 `--tool-profile`，可按任务选择工具集。默认 `full` 提供全部 116 个工具。只做页面绘制、批量编辑、保存编译和预览时，可在下方 `args` 数组末尾追加 `"--tool-profile", "canvas"`，启用 31 个工具。只处理已关闭工程的文件时用 `"--tool-profile", "offline"`，启用 14 个工具。切换工具集后重连 MCP。

默认的 `both` 同时返回文本和结构化结果。仅消费 JSON 文本的客户端可追加 `"--result-format", "text"`。从新版一体包安装时也可直接给 `setup_mcp.ps1` 传 `-ToolProfile canvas -ResultFormat text`，生成对应的配置。

### Antigravity（全局配置）
- **MCP 配置文件**：`~/.gemini/config/mcp_config.json`（保留里面已有的其他 MCP，新增 `fstudio` 一项）：
  ```json
  {
    "mcpServers": {
      "fstudio": {
        "command": "C:\\Users\\<用户名>\\AppData\\Local\\Programs\\Python\\Python314\\python.exe",
        "args": [
          "C:\\MCP\\FStudio_MCP_gh\\server.py",
          "--workspace",
          "C:\\MCP\\FStudio_MCP_gh\\projects",
          "--fstudio-bin",
          "C:\\Program Files (x86)\\Flexem\\FStudio 3.x\\Bin"
        ]
      }
    }
  }
  ```
- **技能目录**：`~/.gemini/config/skills/fstudio-skills/`
- **重要**：客户端里的 `--workspace` 必须和 `artifacts\visible-addin\host-settings.json` 里的 `workspace` **完全一致**，否则宿主会报操作在工作区之外。

### Codex
- **MCP 配置**：`~/.codex/config.toml` 的 `[mcp_servers.fstudio]`
- **技能目录**：`~/.codex/skills/fstudio-skills/`

---

## 三、装完或升级后怎么确认真的生效了

升级后必须做**两步**，缺一不可：
1. **在 AI 客户端里重连/刷新 MCP**（让新的 Python `server.py` 生效）。
2. **保存工程 → 关掉旧 FStudio → 重新启动**（让新的 C# `FStudioMcp.Visible.dll` 生效；如果升级时旧 FStudio 没关，安装脚本会生成 `pending-update.json`，关掉旧 FStudio 后再跑一遍 `install-visible-host.ps1` 即可）。

连上后直接调一次 `fstudio_session_overview`，确认：
- `addin_installed: true` 且 `pending_host_restart: false`
- `host.version_match: true` 且 `host.workspace_match: true`
- `host.features` 里能看到新能力（如 `concurrent_pipe`、`drawing_remove_many`、`batch_extended_configs`）

> 版权提醒：本仓库和技能包采用 MIT 协议，只包含本项目源码和文档，不附带任何繁易 FStudio 软件、厂商 DLL、模板或字体。
