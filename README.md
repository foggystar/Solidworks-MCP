# SolidWorks MCP

让 DeepSeek Harness 或 Codex 在你已打开的 SolidWorks 窗口里查看模型、演示建模步骤、修改零件和检查装配。

[1.4.1 原生参数化建模示例](docs/native-plan.md)介绍全局变量、尺寸方程、草图几何关系和特征树命名。

[批量建模与验收指南](docs/batch-modeling.md)涵盖项目审查、批量改尺寸、装配坐标系对齐和按针号验收。支持先预检，执行后回读，不自动保存。

[1.3.3 COM 性能对照与复测方法](docs/com-performance.md)记录了 SolidWorks 2024 上的建模、装配和针孔验收耗时。

## 能做什么

| 功能 | 试着这样说 |
| --- | --- |
| 看懂模型 | 在当前窗口逐步高亮草图和特征，解释这个零件是怎么建出来的。只读，不保存。 |
| 参数化建模 | 按实际加工顺序建一个安装板，让板长和孔距可以独立调整。 |
| 修改零件 | 把支架加长 20 mm，保持安装孔位置不变，重建后复核孔距。 |
| 审查装配 | 检查这组同心配合，找出缺少公差信息的孔和轴。 |
| 对比版本 | 对比两个版本的尺寸和特征依赖，列出受影响的装配接口。 |

## 在 DeepSeek Harness 中使用

在 Windows 上安装 SolidWorks 和 uv。用 DSH 插件管理器安装本分支仓库根目录中的 `dsh-solidworks`，启用后新建对话，输入 **“使用 SolidWorks MCP，只读列出当前窗口，不保存文件。”**

插件会启动本地 MCP 服务并加载两个 Skill。已有同名 MCP 服务时只保留一个入口。详见[安装、打包和 SolidWorks 2024 连接排错](docs/deepseek-plugin.md)。

## 在 Codex 中使用

准备好 Windows、SolidWorks、Git、uv 和 Codex CLI，在 PowerShell 中安装一次。

```powershell
codex plugin marketplace add https://github.com/foggystar/Solidworks-MCP.git --ref main
codex plugin add solidworks@foggystar
```

打开模型，在 Codex 新对话中输入 **“使用 SolidWorks MCP”**，再接上表中的任一指令。每次对话首次使用时询问操作模式，默认可见。

插件自带 [MCP 操作指南](docs/skills/solidworks-mcp/SKILL.md) 和 [参数化建模 Skill](docs/skills/solidworks-parametric-modeling/SKILL.md)。也可以直接指定 `$solidworks-parametric-modeling`，按制造工序规划特征、驱动尺寸和验收步骤。

[更新与排错](docs/codex-plugin.md#从开发到更新) · [可见操作](docs/solidworks-vision.md) · [工具与配置](docs/mcp.md) · [安全说明](docs/security.md)

基于 [wzyn20051216/solidworks-automation-skill](https://github.com/wzyn20051216/solidworks-automation-skill) 开发，采用 [MIT 许可](LICENSE)。
