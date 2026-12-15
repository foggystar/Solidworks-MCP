# 让助手看见当前 SolidWorks 画面

在 Windows 10/11 上用与 SolidWorks 相同的桌面会话和权限运行。已有环境可直接使用。新克隆在仓库根目录执行 `uv sync --frozen`。以下 PowerShell 命令从仓库根目录运行。

## 免注册查看

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -X utf8 mcp-server/vision.py --list-windows
```

从输出中找到目标窗口的 `process_id`。将下面的示例 PID 换成该值。多实例时必须指定进程。输出文件必须是新路径，父目录须已存在。

```powershell
$swProcess = 12345
$file = Join-Path $PWD ("ai_team/sw-" + [guid]::NewGuid() + ".png")
& $python -X utf8 mcp-server/vision.py --process-id $swProcess --scope window --output $file
if ($LASTEXITCODE -eq 0) { $file }
```

用图片查看工具打开新文件。只看文档区用 `--scope viewport`。要放大右上四分之一，可加 `--region 0.5 0 1 0.5`。连续查看同一文档时，加 `--expected-title '上次返回的 title'`。

## 本地 MCP

视觉服务与建模服务独立运行。使用 stdio 客户端，将启动命令设为仓库内 `.venv\Scripts\python.exe` 的绝对路径，参数为 `-X`、`utf8`、`mcp-server\vision.py` 的绝对路径。无需配置工作目录，也无需开启 HTTP。可选的 Codex 持久注册命令会修改用户的 MCP 配置：

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$vision = (Resolve-Path .\mcp-server\vision.py).Path
codex mcp add solidworks-vision -- $python -X utf8 $vision
```

在支持 MCP 图片的客户端中，直接调用以下工具。无需经过建模服务的 `sw_call_tool`。

| 工具 | 用途 |
| --- | --- |
| `sw_windows()` | 返回可见窗口标题、年份、PID、最小化状态。一个进程可对应多个标题。 |
| `sw_see(process_id=12345)` | 返回活动文档的模型视口，可能包括停靠的特征树与视图工具栏。 |
| `sw_see(process_id=12345, scope="window")` | 查看整个主窗口，包括工具栏、侧栏和状态栏，不包含独立弹窗。 |
| `sw_see(process_id=12345, expected_title="装配体2.SLDASM", region=[0.5,0,1,0.5])` | 仅在活动标题精确匹配时查看右上区域。 |

每次请求都重新测量当前窗口的物理尺寸，默认按原始分辨率返回 PNG。捕获期间发现窗口尺寸变化时丢弃该帧并重试一次。若持续缩放，等待窗口稳定后再次调用。

坐标从左上角开始，向右、向下递增。每次 `region` 都相对于当前范围的完整源图。先按比例裁切，再按可选的 `scale` 缩小，例如 `scale=0.5` 或命令行 `--scale 0.5` 将宽高各减半。`source_size`、`crop_box`、`size` 分别标识源图尺寸、源图裁切框和输出尺寸。窗口布局变更后重新观察全图，不要复用上一帧的像素位置。

## 参数化审查与前后对比

在支持 MCP Prompts 的客户端选择 `solidworks_parametric_review`。它与本仓库 Skill 共用[原生建模与验收规范](../references/parametric-modeling.md)。客户端未显示提示词时可直接读取这份文件。提示词需主动选用，工具不会假设已经执行了规范中的每一步。

默认的本地服务提供六个工具。除窗口列表和截图外，按任务选用下列操作：

| 工具 | 参数与结果 |
| --- | --- |
| `sw_dialogs` | 可用 `process_id` 过滤。只读取可见标准对话框和阻塞窗口的标题、静态文本及按钮。分类是中英文关键词推断。自绘控件可能没有文字，不读取编辑框或自动点确认。 |
| `sw_parametric_audit` | 传 `process_id`、`expected_title`。可选 `component_name` 指定装配中的已解析零件。报告限定到本次读取的配置，特征名与方程式属于模型数据。 |
| `sw_baseline` | 修改前传进程号和文档标题，返回原图和 `baseline_id`。仅保留当前 stdio 进程内最近一次，覆盖或退出后失效。 |
| `sw_compare` | 修改后传 `baseline_id`，可选字符串数组 `required`、`forbidden` 核对精确特征名。返回当前图、黑白变化掩码和原生变化摘要。 |

比较前保持同一进程、文档、配置、视角和窗口布局。掩码中任一 RGB 通道差异大于 8 的像素为白色。`changed_region` 为变化包围框，`changed_fraction` 是变化像素占比。若两帧因传输上限而分辨率不同，在较小尺寸上比对并标记 `resampled`。树展开、高亮、渲染噪点也可能产生差异。对比不保证检出被遮挡的几何变化。装配体顶层对比不能替代逐件复查。

## 可选的临时视图控制

将 `--controls` 作为启动参数追加到 `vision.py` 后即可同时提供以下两个工具。不要同时为相同实例启动两个控制服务。可用下列命令代替上面的只读注册命令：

```powershell
codex mcp add solidworks-vision -- $python -X utf8 $vision --controls
```

1. **从图查原生特征**。用 `sw_see` 获取 `viewport` 图。将结果的 `process_id`、`title`（作为 `expected_title`）、`frame_id`、`crop_box` 原样传入 `sw_pick`。另传点在返回图中的相对位置 `x`、`y`，取值从 0 到小于 1。工具从视图变换反算射线，返回命中的面所对应的特征与组件。请选择可见的实体面，避开控件、边界、透明件和孔中心。画面变了就重新截图。仅支持非剖视的正交视图。
2. **临时观察**。向 `sw_views` 传 `process_id`、`expected_title`、`names`，例如 `["front","right","isometric","current"]`。一次最多六张，每个 `current` 都从调用前的相机开始。可选 `pitch` 和 `yaw` 为转角（度），`focus` 为准确组件名，`plane` 为文档中真实基准面名称，`offset_mm` 为剖切偏移，`reverse` 反转方向。可传 `scale` 缩图。观察结束后移除本次临时剖视并校验相机。

这些工具会短暂改变 UI，请保持 CAD 空闲。不要在编辑草图、编辑装配内零件、已有剖视或挂起命令时使用。切换文档、CAD 崩溃或进程被强制结束可能影响恢复。超时后先用 `sw_dialogs` 查看弹窗，再确认相机、选择集和剖视状态。

## 验证

安装 pytest 后可运行 `python -m pytest -q tests/test_sw_vision.py tests/test_sw_inspection.py`。真机脚本 `tests/solidworks_vision_live.py` 使用已打开的文档。先给出 `--pid` 和 `--title`，需要测试临时相机和点选时加 `--controls` 及实际的 `--point X Y`。可选 `--plane`、`--offset`、`--component`。脚本不创建、重建或保存模型。

## 边界和排错

- 仅连接已运行实例，不创建、保存或关闭文档。默认模式不切前台，不旋转相机。按 PID、活动文档 COM 身份和窗口归属复核。标题不能唯一标识同名文件，不能用截图授权写操作。
- 图像来自 SolidWorks 窗口自身。最小化、空白画面、外部进程子窗口、活动文档切换或超时会返回错误。检查窗口是否已还原、弹窗是否阻塞、当前实例是否已打开文档。某些显卡驱动可能无法完整绘制三维区域。不要用截图推断精确尺寸。
- 基础截图、窗口和弹窗等待读取最多 10 秒，原生审查、对比采集与控制最多等待 60 秒。控制操作超时后允许后台清理，期间继续占用 COM 锁。弹窗检查可以单独运行。PNG 超限时按比例缩小（普通截图 4 MiB，多视图共享 4 MiB，CAD Studio 预览 3 MiB）。`auto_scaled` 表示是否因超限而缩图。需要原始细节时，用 `region` 从源图单独截取。
- MCP 模式不保存截图。窗口标题、图像和文档信息会交给调用客户端及其所用模型。主窗口可能显示其他文档的信息。按需选择范围，勿在不可信客户端启用。
