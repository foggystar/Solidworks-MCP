# 会话模式和原生审查

## 用一个入口完成一次对话

| 入口 | 可用范围 |
|---|---|
| `mcp-server/server.py`，本地 stdio | 推荐。72 个基础工具加下列 15 个工具，统一经过发现与审批网关。 |
| `mcp-server/vision.py` | 独立观察服务，10 个工具。含会话偏好、活动文档只读检查和图像对比。 |
| `mcp-server/vision.py --controls` | 独立服务全部 15 个工具。允许临时调整视图和选择、按路径读取文件、按需写 HTML。 |
| `server.py --transport streamable-http` | 保留原有 72 个基础工具。下列本地能力不通过 HTTP 提供。 |

**首次使用。** 每个本地对话的第一次工具调用会询问“是否使用可见操作模式？”。启动、列举工具和读取提示词不触发。支持 MCP elicitation 表单的客户端默认勾选，取消或跳过保持可见。若客户端不支持表单，首次结果末尾包含一次转问提示，助手应向用户转达并沿用默认值。如果第一条指令已明确选择模式，直接设置该值，不重复询问。

- `sw_operation_mode()` 查看偏好。只有用户明确要求切换时才传 `mode="visible"` 或 `mode="background"`。该设置不替代审批，不做持久化，不改变进行中的调用。
- 可见时优先复用已有实例。演示时对关键步骤调用 `sw_show_feature`，文件审查依次展示可切换的模型。仅读取尺寸、关系和截图不会自动旋转视图。
- 后台时不主动切换已打开文件，临时打开新文件时在该实例中暂时关闭对应文档类型的显示，打开后恢复。阻止 `sw_show_feature`、`sw_views`、`sw_pick`。仍可显式读取截图。已有 SolidWorks 窗口不会被隐藏，普通建模命令仍可能改变当前 CAD 画面，后台模式不能隔离已打开的桌面。
- 使用一个连接对应一次对话。复用同一连接的宿主可在每个请求的 `_meta.conversationId` 或 `_meta.threadId` 传相同的对话标识。没有标识时按 MCP 会话隔离。重连会丢失服务内存，助手应从对话恢复已知选择。独立进程不会共享偏好或截图。

## 先看清当前目标

用 `sw_windows` 确定进程，再用 `sw_see` 获取屏幕图像和准确的 `title`。多实例时按 PID 区分。出现弹窗用 `sw_dialogs`，不代替用户确认。用 `sw_parametric_audit` 查草图名、约束与特征状态。活动文档类工具的 `expected_title` 原样使用本次返回的标题，不能由文件名猜测。

可见模式下 `sw_pick` 通过当前帧归一化坐标定位特征，`sw_views` 临时切换视角并恢复。用 `sw_baseline` 与 `sw_compare` 比较同一对话、文档、配置、视角下的修改。要比较不同文件的原生参数，使用下表中的 `sw_compare_models`。

## 六项原生工具

前四项都需要 `process_id` 和 `expected_title`。后两项需要 `process_id` 和本地绝对路径。下表的名称可直接用于 `sw_describe_tool`，完整模式或独立服务可以直接调用。

| 工具 | 额外输入 | 结果与注意事项 |
|---|---|---|
| `sw_show_feature` | `feature_name`，可选 `seconds`，默认 2 秒，范围 0–15 | 在目标主窗口高亮一个特征或草图并返回整窗 PNG。核对 `foreground` 与 `selection_restored`。展示多个步骤时逐个调用。 |
| `sw_sketch_inspect` | `sketch_name` | 返回几何类型数量、构造几何数、关系分类、Fix、显示尺寸、父项以及块实例的名称、倍率、位置和角度。未知类型保留编号。 |
| `sw_feature_dependencies` | `feature_name` | 返回直接父项、子项、尺寸和拉伸终止条件。圆角父项仅表示依赖线索。外部引用计数属于整个文档，不等于外部文件数量。 |
| `sw_mate_inspect` | 可选 `mate_name`、`component_name`，同时给出时取交集 | 列出本级配合、实例、被引用特征和圆柱面直径。未解析或无法读取的字段可能为空。两孔同心不能直接推出孔轴间隙。 |
| `sw_compare_models` | `left`、`right` | 同类文件，顺序为旧、新。返回配置、单位、同名特征、显示尺寸、方程式、块倍率、终止条件等变动。重命名会表现为删除和新增，尺寸编号相同也应复核几何用途。 |
| `sw_project_audit` | `directory`，可选 `recursive`、`offset`、`limit`、`save_report` | 按路径排序，默认递归，每页 20 件，最大 100 件。用 `next_offset` 翻页直到为空。仅在用户要求时开 `save_report`，在所选目录新建当前页可搜索的 `solidworks-review-*.html`，不会覆盖旧文件。 |

项目审查的 `total` 是目录中符合条件的文件总数。`page_summary` 只汇总当前页的文件状态、草图数和需复核的草图数。工程图的跨文件与目录审查只比较或列出图纸名称。

尺寸的 `unit` 区分 mm、deg、标量和未转换的系统值。`driven_state` 为 1 时是从动，2 为驱动，0 为未知。返回值不能单独证明参数回归、运动或干涉合格。

### 默认发现模式调用示例

以下是传给 `sw_call_tool` 的对象，替换进程号、标题、名称和路径。设置模式时应先有用户的明确指令。

```json
{"name":"sw_operation_mode","arguments":{"mode":"background"}}
```

```json
{"name":"sw_sketch_inspect","arguments":{"process_id":12345,"expected_title":"支架.SLDPRT","sketch_name":"草图1"}}
```

```json
{"name":"sw_compare_models","arguments":{"process_id":12345,"left":"D:/CAD/v1/座板.SLDPRT","right":"D:/CAD/v2/座板.SLDPRT"}}
```

```json
{"name":"sw_project_audit","arguments":{"process_id":12345,"directory":"D:/CAD/项目","limit":10,"offset":0}}
```

## 文件与窗口边界

- 接受本地原生 SLDPRT、SLDASM、SLDDRW。跳过锁文件、隐藏目录、常见备份目录和目录链接。已打开且未修改的文档直接复用，不关闭用户文档。同名异路径冲突先报告，不强行替换。引用解析受当前桌面会话影响。
- 临时打开只读文档，不执行保存或强制重建。检查到切换、未保存状态或弹窗时先核对现场。运行批量任务期间尽量不要同时手动开档。超时允许后台完成清理，勿立即重发并行命令。
- 只在可信客户端、可信本地项目上运行。截图、文件路径、方程式和模型信息会交给调用客户端。生成的报告也可能包含模型信息，分享前请自行核对。

## 维护位置

| 范围 | 文件 |
|---|---|
| 会话与首次提问 | `mcp-server/operation_mode.py` |
| 工具注册、主入口、执行策略 | `mcp-server/vision.py`、`server.py`、`policy.py` |
| 原生读取、展示、批量文件管理 | `scripts/sw_review_tools/native.py`、`active.py`、`files.py` |
| 视口与相机、同文档对比 | `scripts/sw_vision.py`、`sw_camera.py`、`sw_compare.py` |
| 验证 | `scripts/validate_mcp.py`、`tests/test_review_session.py`、`tests/test_native_review_tools.py`、`tests/solidworks_vision_live.py` |

### 实机复测

先打开已保存的零件，退出编辑状态，使用 `sw_see` 返回的 PID 和标题替换示例。加 `--controls` 会临时高亮指定特征并测试相机恢复。此时请勿操作窗口。

```powershell
.\.venv\Scripts\python.exe -X utf8 tests/solidworks_vision_live.py --pid 12345 --title '支架.SLDPRT' --sketch '草图1' --feature '凸台-拉伸1' --controls
```

检查装配体时用 `--mate '同心1'` 替代零件的草图和特征参数。启用 `--controls` 后可加 `--models 'D:/CAD/甲.SLDPRT' 'D:/CAD/乙.SLDPRT'` 或 `--project 'D:/CAD/项目'`。测试仅检查项目的前两个文件，不生成 HTML。
