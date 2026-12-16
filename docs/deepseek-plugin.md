# 在 DeepSeek Harness 中使用 SolidWorks MCP

此分支提供 Windows 插件包 `dsh-solidworks`。已用 DSH Desktop 0.3.0-rc.2 的运行时验证，版本范围见 [package.json](../package.json)。插件使用 DSH 内置的 MCP 客户端和文件系统 Skill 提供器，共用仓库内的 Python 代码。

## 安装

1. 安装 SolidWorks 和 uv，在 PowerShell 运行 `uv --version`。确保启动 DSH 的用户也能找到 uv。安装 uv 后完全退出再启动 DSH，让它读取新的 PATH。
2. 把本分支放在稳定的普通用户目录。检查同一配置中是否已有名为 `solidworks` 的 MCP 服务，避免重复注册。同一时间只用一个客户端操作 CAD。
3. 在 DSH 的插件管理器添加本地插件，选择含 `package.json` 和 `cordis.patch.yml` 的仓库根目录并启用。也可以让具备插件管理工具的 DSH 助手使用 `plugin_manager` 的 `install_bundle`，将 `target` 设为该目录的绝对路径。只选一种安装方式。
4. 在新对话中试用下方的只读检查。若安装结果提示需要重启，先重启 DSH。首次启动 uv 会按 `uv.lock` 准备 Python 3.13 和依赖，缓存未命中时需要联网。

本地目录安装会链接源码。切换分支或移动目录可能令插件失效。需要固定版本时，可在仓库根目录用 npm 打包，再用已安装的 DSH CLI 安装到目标配置。下面以 `desktop` 为例，按实际配置名选择，保留安装用的压缩包。

```powershell
New-Item -ItemType Directory -Force release-output | Out-Null
$file = npm pack --ignore-scripts --silent --pack-destination release-output
$bundle = (Resolve-Path (Join-Path release-output $file)).Path
dsh plugin --profile desktop add "$bundle"
```

## 验证

在 SolidWorks 中打开一个可供检查的模型，向 DSH 发送下面的请求。

> 使用 SolidWorks MCP，只读列出窗口，核对当前文档并查看视口。不修改、不重建、不保存。

默认应能找到 `mcp__solidworks__sw_search_tools`、`mcp__solidworks__sw_describe_tool` 和 `mcp__solidworks__sw_call_tool`，以及 `solidworks-mcp` 和 `solidworks-parametric-modeling` 两个 Skill。用最后一个工具入口依次传入以下参数，将示例 PID 换成第二步的结果。

```jsonl
{"name":"sw_operation_mode","arguments":{}}
{"name":"sw_windows","arguments":{}}
{"name":"sw_see","arguments":{"process_id":12345}}
```

首次调用可能返回一次可见模式询问。多个对话共用 MCP 连接且未传对话标识时，模式与对比基线可能共享。开始新任务时重新核对模式、PID、文档和配置。同一时间只进行一个 SolidWorks 任务。

服务沿用[任务授权与可选逐次审批](mcp.md#任务授权和可选逐次审批)。默认搜索模式信任客户端已获得任务授权，服务端不会逐次确认写操作。文档信息及截图可进入对话和模型上下文，使用前请确认可以分享。

## 连接和截图排错

- **没有工具**。检查插件是否启用、uv 是否可用、服务名是否重复。启动超时为 120 秒，单次调用为 240 秒。虚拟环境位于 DSH 主目录的 `cache/dsh-solidworks/<插件版本>`，与仓库的 `.venv` 分开。
- **能列出窗口，无法连接 COM**。确认 DSH、Python 和 SolidWorks 在同一桌面会话且进程完整性级别相同。避免把插件或 DSH 缓存放入继承低完整性标签的目录。
- **SolidWorks 2024 缺少 ROT 条目**。当目标版本只有一个实例，并已确认本机的 Dispatch 能附着该实例时，可在 DSH 的 `solidworks-mcp` 配置中将 `env.SW_ATTACH_EXISTING_DISPATCH` 设为字符串 `"1"`，保留已有环境项并重载。也可在启动 DSH 前为该进程设置同名环境变量。恢复默认时改为 `"0"`。该回退可能启动新实例，身份校验只能阻止继续操作。详见[连接逻辑](solidworks-vision.md#能列出窗口但无法连接)。
- **返回尺寸却看不到图片**。检查模型是否支持图像输入、DSH 是否启用了附件。只有文本时可用 `sw_parametric_audit` 等工具检查原生数据。

## 更新与移除

更新前结束 CAD 任务。链接源码的安装可在 `dsh` 分支更新后重启 DSH。分发新压缩包时递增插件版本，重新打包并在目标配置中更新。禁用或卸载时在插件管理器操作整个 `dsh-solidworks`，同时移除工具和 Skill 注册。卸载不会清除模型或 uv 缓存。

## 开发者测试

在 Windows 上准备 Node.js、pnpm、uv 和本地安装的 DSH。第一个参数是安装了 `@deepseek-ai/dsh` 的项目清单，同目录应有 `node_modules/@deepseek-ai/dsh/lib/bin.js`。第二个参数是上面生成的压缩包或插件目录。在仓库根目录运行以下命令。

```powershell
node tests/dsh-smoke.mjs 'C:\path\to\dsh-runtime\package.json' "$bundle"
```

测试在临时配置中执行安装、加载中英文元数据、读取两个 Skill、验证三个入口、查询操作模式并卸载。首次运行 uv 可能需要下载依赖。测试无需打开 SolidWorks，也不调用在线模型。
