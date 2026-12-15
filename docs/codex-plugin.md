# 在 Codex 使用 SolidWorks MCP

## 安装一次

在 Windows 上准备 SolidWorks、Git、uv 以及支持 `codex plugin` 的 Codex CLI。让 Codex 与 SolidWorks 在同一桌面会话、相同权限下运行。首次启动时 uv 将按 `uv.lock` 准备 Python 3.13 和依赖。只安装可信的 Git 版本，插件能操作本机 CAD 和文件。

从开发仓库以外的目录运行以下命令。已注册同名源码 MCP 或独立视觉服务时，先检查配置并选择一个入口，避免重复询问或并行操作。

```powershell
codex plugin marketplace add https://github.com/foggystar/Solidworks-MCP.git --ref main
codex plugin add solidworks@foggystar
codex mcp get solidworks --json
```

使用已配置的 GitHub SSH 密钥时，第一条也可用 `codex plugin marketplace add git@github.com:foggystar/Solidworks-MCP.git --ref main`。选择一种即可。核对 `enabled` 和 `transport.cwd`，后者应指向 Codex 的插件缓存。新建对话使用插件。已有对话若未刷新工具，重新加载 Codex 客户端即可，无需退出 SolidWorks。

## 告诉 Agent 要做什么

- “使用 SolidWorks MCP，在当前已打开的窗口演示活动零件的建模步骤。只读，不保存。”
- “使用 SolidWorks MCP，检查当前装配体的同心配合，列出参与的孔轴、实际直径和缺失的公差证据。”
- “用 SolidWorks MCP 切换到后台，对比这两个文件的驱动尺寸和特征依赖，保持原件不变。”

从插件 1.2.0 起，安装一次即可使用两个 Skill。

- [`$solidworks-mcp`](../skills/solidworks-mcp/SKILL.md) 负责连接已有窗口、选择工具和展示操作。首次使用默认可见，详情见[对话偏好与原生审查](../references/native-review.md)。
- [`$solidworks-parametric-modeling`](../skills/solidworks-parametric-modeling/SKILL.md) 负责规划制造工序、建立参数驱动关系并核验改型。可单独讨论方案，也可结合 MCP 检查实际模型。打印补偿示例仅供估算，优先采用项目实测数据。

例如，“使用 $solidworks-parametric-modeling 和 SolidWorks MCP，只读检查当前弯管。解释加长直段时应修改哪个参数，以及如何保持壁厚和端孔位置。”

## 从开发到更新

1. 在开发仓库中修改代码，发布前递增 `.codex-plugin/plugin.json` 的 `version`。插件与 Python 包可分别维护版本。保持插件名与市场名稳定。
2. 在仓库根目录直接验证工作区源码。协议检查不会启动 CAD。涉及桌面控制的变更另按[实机复测](../references/native-review.md#实机复测)验证。

   ```powershell
   uv run --frozen --python 3.13 python -X utf8 scripts/validate_mcp.py
   uv run --frozen --python 3.13 --with pytest python -X utf8 -m pytest -q tests/test_review_session.py tests/test_native_review_tools.py tests/test_sw_vision.py tests/test_mcp_discovery.py
   ```
3. 检查 `git status` 和 `git diff --cached`。只提交需要公开的代码、文档和测试，推送到 `origin/main`。本地模型、截图、凭据和未公开的个人配置留在本机。
4. 推送成功后，在开发仓库以外的目录执行更新。先刷新 Git 来源，再安装其中的插件版本，最后检查启用状态和工作目录。

```powershell
codex plugin marketplace upgrade foggystar
codex plugin add solidworks@foggystar
codex plugin list --marketplace foggystar --json
codex mcp get solidworks --json
```

更新从已推送的 Git 内容获取。Codex 按插件缓存中的 `.mcp.json` 运行服务，`cwd` 为插件根目录。请在开发仓库维护代码，缓存可能在更新时被替换。不要把包含未提交文件的开发目录直接作为本地插件市场安装。
