# SolidWorks MCP

让 Codex 在你已打开的 SolidWorks 窗口里查看模型、演示建模步骤、修改零件和检查装配。

1.4.5 将写入、重建和验收分开报告，支持[派生方程核验、批量解绑与精简、草图计时和回滚栏](docs/native-plan.md)。[文档目标与测量精度](docs/mcp.md#保存和关闭文档)说明怎样锁定单个文件和复测体积。

1.4.4 更新了[参数化建模 Skill](docs/skills/solidworks-parametric-modeling/SKILL.md)，说明何时使用全局变量、如何安排圆角与倒角，以及怎样核验装配配合和改参后的组件位置。已安装插件的用户可直接查看[更新命令](#更新-codex-插件)。

1.4.2 新增[快速建模 Skill](docs/skills/solidworks-fast-modeling/SKILL.md)。将连续改参、草图拉伸、阵列或装配定位合成一批操作，先预检，再按授权执行并核对结果。[原生建模示例](docs/native-plan.md)介绍全局变量、尺寸方程、草图关系和特征树命名。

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

## 在 Codex 中使用

准备好 Windows、SolidWorks、Git、uv 和 Codex CLI，在 PowerShell 中安装一次。

```powershell
codex plugin marketplace add https://github.com/foggystar/Solidworks-MCP.git --ref main
codex plugin add solidworks@foggystar
```

打开模型，在 Codex 新对话中输入 **“使用 SolidWorks MCP”**，再接上表中的任一指令。每次对话首次使用时询问操作模式，默认可见。

### 更新 Codex 插件

**通过插件市场安装的用户**可在 PowerShell 中运行以下命令，刷新市场并查看已安装版本。

```powershell
codex plugin marketplace upgrade foggystar
codex plugin list --marketplace foggystar --json
```

如果刷新成功后 `installed` 中的版本仍低于目标版本，再运行 `codex plugin add solidworks@foggystar`。

**已克隆本仓库的用户**也可以在仓库根目录直接运行[更新脚本](scripts/update_codex_plugin.ps1)，无需再执行上面的命令。

```powershell
.\scripts\update_codex_plugin.ps1
```

脚本按插件市场跟踪的分支（如 `main` 或 `dev`）检查远端版本，只有版本号升高时才更新。本地未推送的改动和同版本的 Skill 修改都会跳过。

更新后在 Codex 中**新建对话**加载新版。若 Windows 提示 `failed to back up plugin cache entry`，先结束使用该插件的会话，再从独立的 PowerShell 窗口重试。

## 选择建模 Skill

| 任务 | 随插件提供的 Skill |
| --- | --- |
| 连接窗口、演示步骤、查看现有模型 | [`$solidworks-mcp`](docs/skills/solidworks-mcp/SKILL.md) |
| 按制造工序规划特征、基准和驱动关系 | [`$solidworks-parametric-modeling`](docs/skills/solidworks-parametric-modeling/SKILL.md) |
| 批量改参、连续建模、装配定位与 PCB 逐针验收 | [`$solidworks-fast-modeling`](docs/skills/solidworks-fast-modeling/SKILL.md) |

在 SolidWorks 中打开已保存的测试零件，按实际参数名和尺寸调整下面的请求。

```text
使用 $solidworks-fast-modeling，把当前零件的“支撑高度”从 5 mm 改为 6 mm。
保持底板厚度和孔径不变。先核对文件、配置和原值，预检并列出验收条件，暂不写入或保存。
```

参考[同心截面与方程驱动](docs/skills/solidworks-fast-modeling/references/part.md)、[装配与 PCB 验收](docs/skills/solidworks-fast-modeling/references/assembly.md)和[改参回归与错误恢复](docs/skills/solidworks-fast-modeling/references/session.md)。

[更新与排错](docs/codex-plugin.md#从开发到更新) · [可见操作](docs/solidworks-vision.md) · [工具与配置](docs/mcp.md) · [安全说明](docs/security.md)

基于 [wzyn20051216/solidworks-automation-skill](https://github.com/wzyn20051216/solidworks-automation-skill) 开发，采用 [MIT 许可](LICENSE)。
