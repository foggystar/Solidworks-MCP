# SolidWorks MCP

用自然语言操作 Windows 上的 SolidWorks，查看当前窗口、创建和修改原生参数化模型、审查装配配合或批量对比项目文件。

[在 Codex 中安装与更新](docs/codex-plugin.md) · [可见操作](docs/solidworks-vision.md) · [原生审查](references/native-review.md) · [MCP 服务配置](mcp-server/README.md)

## 在 Codex 中使用

准备 Windows、已授权的 SolidWorks、Git、uv 和支持插件的 Codex CLI。首次安装在开发仓库以外的目录执行以下命令。使用已有安装时按[更新步骤](docs/codex-plugin.md#从开发到更新)操作。

```powershell
codex plugin marketplace add https://github.com/foggystar/Solidworks-MCP.git --ref main
codex plugin add solidworks@foggystar
codex mcp get solidworks --json
```

打开模型，在新对话中试试以下指令。

> 使用 SolidWorks MCP，在现有窗口依次高亮主草图、主体和孔系，解释每一步的制造意图。只读，不保存。

> 用 SolidWorks MCP 检查装配体中的同心配合，区分孔轴与两孔共轴，列出还缺哪些公差信息。

> 用 SolidWorks MCP 切到后台，对比这两个零件的尺寸、方程式和特征依赖，列出改动可能影响的接口。

每次对话首次调用时询问是否启用可见操作，默认开启。后台模式会避开主动高亮和相机控制，普通建模命令仍可能改变窗口内容。操作模式和写入审批相互独立。一个本地 stdio 入口即可使用全部本地工具，避免重复注册独立视觉服务。

## 工具与范围

| 任务 | 入口 |
|---|---|
| 查看当前实例、视口、弹窗 | `sw_windows`、`sw_see`、`sw_dialogs` |
| 演示和追溯建模步骤 | `sw_show_feature`、`sw_sketch_inspect`、`sw_feature_dependencies` |
| 审查配合、比较文件、检查目录 | `sw_mate_inspect`、`sw_compare_models`、`sw_project_audit` |
| 修改同一文档前后对照 | `sw_baseline`、`sw_compare` |
| 原生建模、工程图、装配、量测与导出 | `solidworks_*` 和 [SolidWorks 专项技能](SUBSKILLS.md) |
| DXF 预览、中性格式、设计与制造检查、求解器接口 | 保留兼容的 `cadstudio_*` 工具名及 `.cadstudio.json` 中性文件格式，可独立运行 |

默认搜索模式通过 `sw_search_tools`、`sw_describe_tool` 和 `sw_call_tool` 查找和调用工具。当前本地完整模式有 87 个工具。HTTP 入口提供 72 个基础工具，窗口观察和本地文件审查仅由本地 stdio 服务提供。工具能力和测试范围见 [capabilities.yaml](capabilities.yaml)。

建模前先明确零件在现实中的制造方式，再规划特征和驱动关系。参考[参数化建模与验收](references/parametric-modeling.md)。截图可辅助定位和展示，关键尺寸、配合和重建结果需通过原生证据核验。

## 开发与验证

在本仓库根目录直接验证源码，不会替换 Codex 已安装的版本。

```powershell
uv sync --frozen --python 3.13
uv run --frozen python -X utf8 scripts/validate_skill.py
uv run --frozen python -X utf8 scripts/validate_mcp.py
uv run --frozen --with pytest python -X utf8 -m pytest -q tests
```

- [测试说明](tests/README.md)列出离线检查和需要 SolidWorks 的实机验证。
- [贡献指南](CONTRIBUTING.md)说明代码位置、提交范围和插件版本更新。
- [安全说明](SECURITY.md)介绍本地文件、网络和授权边界。请勿把私人模型、窗口截图或凭据提交到公开仓库。

## 来源与许可

本项目基于 [wzyn20051216/solidworks-automation-skill](https://github.com/wzyn20051216/solidworks-automation-skill) 开发，沿用 [MIT 许可证](LICENSE)。维护范围为 SolidWorks MCP、相关脚本和专项技能。旧版桌面工作台、安装程序和其他 CAD 软件的自动化适配已移除。
