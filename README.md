# SolidWorks MCP

让 DeepSeek Harness 或 Codex 在你已打开的 SolidWorks 窗口里查看模型、演示建模步骤、修改零件和检查装配。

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

## 在 DeepSeek Harness 中使用

在 Windows 上准备好 SolidWorks 和 uv。直接从 GitHub 安装还需要 Git。安装完依赖后重启 DeepSeek Harness（DSH），以下方法任选一种。

### 方法一　从 DSH 界面安装

1. 在 DSH 侧栏打开 **插件 → 添加插件**。
2. 复制下面这一行，粘贴到 **包名** 输入框，保留末尾的 `#dsh`。

```text
github:foggystar/Solidworks-MCP#dsh
```

3. **安装源** 选择 **npm 官方源**（`https://registry.npmjs.org/`）或可用的 npm 镜像。不要把 GitHub 仓库地址填到这里，否则其他插件也可能报 404。
4. 点击 **安装**，确认 **SolidWorks MCP** 已启用。若提示重启，请重启 DSH。

### 方法二　复制给 DSH 助手

```text
请在当前 DSH 配置中安装并启用 SolidWorks MCP。
先用 plugin_manager 检查 dsh-solidworks 是否已安装，避免重复安装。
如果尚未安装，请用下面的参数调用 plugin_manager。
{"action":"install_bundle","target":"github:foggystar/Solidworks-MCP#dsh","registry":"https://registry.npmjs.org/"}
完成后请报告插件版本、启用状态和是否需要重启。不要打开或修改模型。
```

### GitHub 直装失败时，从本地目录安装

将下面的命令复制到 PowerShell 中运行。成功后，复制最后输出的**文件夹绝对路径**，粘贴到 DSH 的 **插件 → 添加插件 → 包名**，点击 **安装**。

```powershell
$dir = Join-Path $HOME 'Solidworks-MCP-dsh'
git clone --depth 1 --branch dsh --single-branch https://github.com/foggystar/Solidworks-MCP.git "$dir"
if ($LASTEXITCODE -eq 0) { (Resolve-Path -LiteralPath $dir).Path }
```

也可以[下载 dsh 分支 ZIP](https://github.com/foggystar/Solidworks-MCP/archive/refs/heads/dsh.zip) 并解压，复制同时包含 [package.json](package.json) 和 [cordis.patch.yml](cordis.patch.yml) 的文件夹路径。安装后保留该目录。`dsh-solidworks` 是插件包名，仓库中没有同名文件。

### 验证安装

新建 DSH 对话，复制发送下面的请求。即使 SolidWorks 尚未打开，也可以先检查插件是否加载。

```text
请用 SolidWorks MCP 查询操作模式，再调用 sw_windows 列出当前窗口。不要启动新实例，不修改或保存文件。
```

需要 `.tgz` 安装包或遇到连接问题时，见[打包安装与连接排错](docs/deepseek-plugin.md)。

## 在 Codex 中使用

准备好 Windows、SolidWorks、Git、uv 和 Codex CLI，在 PowerShell 中安装一次。

```powershell
codex plugin marketplace add https://github.com/foggystar/Solidworks-MCP.git --ref main
codex plugin add solidworks@foggystar
```

打开模型，在 Codex 新对话中输入 **“使用 SolidWorks MCP”**，再接上表中的任一指令。每次对话首次使用时询问操作模式，默认可见。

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
