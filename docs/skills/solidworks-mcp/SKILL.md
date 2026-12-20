---
name: solidworks-mcp
description: 用户要通过 SolidWorks MCP 观察已有窗口、演示建模步骤、检查原生模型或在 SolidWorks 中执行建模时使用。纯设计讨论和仓库开发无需启动 CAD。
---

# 使用 SolidWorks MCP

使用本插件的 `solidworks` 服务。默认只显示 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool`。按任务检索并核对参数，完整模式可直接调用对应工具。按顺序执行桌面操作。

1. 首次调用查询 `sw_operation_mode`。若用户已明确选择模式，直接设置该值。服务器优先用表单询问，默认可见。仅收到转问提示且本对话还没问过时，在聊天中转问一次。切换模式须有用户明确指令，重连恢复已知选择。模式不改变审批。
2. 用 `sw_windows` 核对窗口和会话绑定。未绑定时调用 `solidworks_connect`，日常操作用 `auto`，已有目标明确传 `process_id`。禁止新开时用 `existing`。用户要求独立实例时用 `isolated`，不传 PID。后续复用绑定，用 `sw_see` 核对已打开的模型。原样传 PID 和标题，写入前核对文件、配置和实例。窗口变化后重新观察。用户开始编辑、目标变化或实例丢失时暂停核对，不盲目重启或自动切换。
3. 展示步骤时在可见模式下用 `sw_show_feature` 高亮重要特征。后台跳过高亮和相机控制。只读审查时保护原件，不强制重建、改参、改配合、保存或切换用户的配置。
4. 新建、修改或审查原生模型时，按[参数化建模规范](../solidworks-parametric-modeling/SKILL.md)先思考零件的实际制造过程，找到原生参数和依赖关系。按用户要求的范围修改，核对改动及保持量。分别报告已验证内容、问题与未验证项。

查询模式的默认入口参数为 `{"name":"sw_operation_mode","arguments":{}}`。查看[工具与参数示例](../../native-review.md)和[原生建模与验收](../../parametric-modeling.md)。

## 先取证，再按计划批量操作

- 对连续建模、批量改参、装配定位或改参回归，使用[快速建模 Skill](../solidworks-fast-modeling/SKILL.md)组织快照、预检和验收。复用已核实的会话、操作模式和目标。只读讲解无需启动批处理。
- 优先用 `sw_project_audit` 的 `fields` 一次读齐项目所需的特征、草图、尺寸、包围盒、质量和体积。单个活动模型用 `sw_model_snapshot`。复用同一配置和更新戳的结果，按异常项补查。精确孔轴用 `solidworks_inspect_hole_features`。
- 写入前先算好尺寸、坐标系、依赖和验收条件。已保存零件的连续改尺寸、草图拉伸和阵列用 `sw_execute_plan`。装配定位用 `sw_place_components`。传快照返回的 `target`，预检后核对影响范围，按用户授权提交原计划及 `plan_digest`。仅在展示关键节点、目标变化或需要新画面时重新截图。
- 核查执行结果里的重建与验收证据。独立复查用 `sw_verify_geometry`。连接器要核对 Pin 1、针序、安装方向和座面。不得用无干涉替代针孔检查。查看[参数示例和限制](../../batch-modeling.md)。
- 使用[原生建模计划](../../native-plan.md)时，用 `feature_name` 和 `sketch_name` 命名新拉伸和草图，`alias` 只供计划引用。新轮廓用 `shape=profile` 和 `profile.relations`，已有草图先用 `sw_sketch_inspect` 核实对象名称，再用 `sketch_relations`。单配置毫米零件将全局变量和尺寸绑定合并至最后一步 `set_equations`，核对尺寸实际值与方程警告。不要自动替换已有方程。
- 若 `execution.status=success` 或已有完成步骤，即使返回 `applied_with_warnings`、`failed` 或验收异常，也不要重放写入。检查 `rebuild`、`verification.issues` 和最新快照。
- 用户授权精简已有方程后，先查 `equation_dependencies` 和跨文件引用，在副本预检 `simplify_equations`，逐项核对保留尺寸、驱动状态、草图状态和同精度体积。
- 同心圆可直接使用真实圆心与半径，在 `profile.relations` 显式声明 `concentric`。建模失败先查 `cleanup` 与现场，已完成步骤仍然有效，重新读取更新戳。快照里的 `globals` 包括全部声明，核对 `global_states` 和 `equation_warnings` 后判断驱动状态。
- 大型 PCB 先核对基材实体名，在 `params.geometry_scope.body_names` 指定准确名称，孔径已知时补充 `expected_hole_diameters_mm`。同板连接器合并到一次 `checks.interfaces`，分别填写座面偏移。检查 `board_measurements` 与逐针结果。超时或取消后用 `sw_windows` 核对实例，等待清理，写入前重新读取快照。
- 干涉检查直接使用当前装配体，默认按标准选项检测。用户要求沿用当前设置时用 `current_settings`。报告保存标记变化，不主动保存或清除标记。严格保护原件的审查请用隔离副本或跳过干涉并说明。
- 连接异常时用 `solidworks_health_check` 的 `probe_channels=true` 区分被动查找与已绑定通道。多个同版本实例须按 PID 选定，详见[连接策略](../../mcp.md#选择-solidworks-实例)。执行超时或部分完成时先检查现场，禁止盲目重放。工具不可用时按需改用已有单项工具，避免自行改插件配置。
