# 参与 SolidWorks MCP 开发

| 目录 | 内容 |
|---|---|
| `mcp-server/` | MCP 注册、工具发现、授权、文档身份和传输 |
| `scripts/` | SolidWorks API、原生审查与独立计算工具 |
| `scripts/core/` | 共享数据结构、Schema、执行状态与证据 |
| `dotnet/` | 可选 SolidWorks 进程内加载项 |
| `skills/`、`subskills/`、`references/` | Codex 调用指南、专项技能、工程参考 |
| `tests/`、`examples/` | 自动回归、实机脚本与示例 |

## 修改与验证

1. 在本地开发仓库修改源码。不要直接修改 Codex 的安装缓存。新增工具时同时维护 `mcp-server/policy.py`、发现关键词和 `scripts/validate_mcp.py`。明确工具的副作用以及可用的传输方式。
2. 在仓库根目录执行以下命令验证源码。涉及窗口、特征、装配或生成工程图的改动，另用测试模型做[实机核验](tests/README.md)。注明版本、配置、实际结果和未覆盖项。保持 SolidWorks 操作串行。

   ```powershell
   uv sync --frozen --python 3.13
   uv run --frozen python -X utf8 scripts/validate_skill.py
   uv run --frozen python -X utf8 scripts/validate_mcp.py
   uv run --frozen --with pytest python -X utf8 -m pytest -q tests
   ```

3. 发布插件时递增 `.codex-plugin/plugin.json` 的版本号。检查 `git diff --cached` 和 `git diff --cached --check`，避免提交临时模型、截图、授权数据与本地路径。
4. 将确认过的提交推送至维护仓库。按 [Codex 插件更新](docs/codex-plugin.md#从开发到更新) 刷新 Git 来源，核对当前启用版本后在新会话使用。

## 其他客户端

MCPB 构建从 Git 索引筛选运行文件，新增模块须先加入 Git。按 [MCPB 打包说明](mcp-server/README.md#windows-mcpb-扩展) 构建并回读验证。修改 Node 安装器时运行 `node --test tests/test_install_safety.cjs`。
