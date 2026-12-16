---
name: solidworks-mcp
description: 用户要通过 SolidWorks MCP 观察已有窗口、演示建模步骤、检查原生模型或在 SolidWorks 中执行建模时使用。纯设计讨论和仓库开发无需启动 CAD。
---

# 使用 SolidWorks MCP

使用本插件的 `solidworks` 服务。默认只显示 `sw_search_tools`、`sw_describe_tool`、`sw_call_tool`。按任务检索并核对参数，完整模式可直接调用对应工具。按顺序执行桌面操作。

1. 首次调用查询 `sw_operation_mode`。若用户已明确选择模式，直接设置该值。服务器优先用表单询问，默认可见。仅收到转问提示且本对话还没问过时，在聊天中转问一次。切换模式须有用户明确指令，重连恢复已知选择。模式不改变审批。
2. 用 `sw_windows` 定位现有进程，`sw_see` 核对当前窗口。后续传相同 PID 和返回的原始标题，写入前核对文件、配置和实例。窗口变化后重新观察，使用相对坐标。用户开始编辑或切换目标时暂停核对。
3. 展示步骤时在可见模式下用 `sw_show_feature` 高亮重要特征。后台跳过高亮和相机控制。只读审查时保护原件，不强制重建、改参、改配合、保存或切换用户的配置。
4. 新建、修改或审查原生模型时，按[参数化建模规范](../solidworks-parametric-modeling/SKILL.md)先思考零件的实际制造过程，找到原生参数和依赖关系。按用户要求的范围修改，核对改动及保持量。分别报告已验证内容、问题与未验证项。

查询模式的默认入口参数为 `{"name":"sw_operation_mode","arguments":{}}`。查看[工具与参数示例](../../native-review.md)和[原生建模与验收](../../parametric-modeling.md)。

## 先取证，再按计划批量操作

- 优先用 `sw_project_audit` 的 `fields` 一次读齐项目所需的特征、草图、尺寸、包围盒、质量和体积。单个活动模型用 `sw_model_snapshot`。复用同一配置和更新戳的结果，按异常项补查。精确孔轴用 `solidworks_inspect_hole_features`。
- 写入前先算好尺寸、坐标系、依赖和验收条件。已保存零件的连续改尺寸、草图拉伸和阵列用 `sw_execute_plan`。装配定位用 `sw_place_components`。传快照返回的 `target`，预检后核对影响范围，按用户授权提交原计划及 `plan_digest`。仅在展示关键节点、目标变化或需要新画面时重新截图。
- 核查执行结果里的重建与验收证据。独立复查用 `sw_verify_geometry`。连接器要核对 Pin 1、针序、安装方向和座面。不得用无干涉替代针孔检查。查看[参数示例和限制](../../batch-modeling.md)。
- 连接异常时用 `solidworks_health_check` 的 `probe_channels=true` 分辨故障。执行超时或部分完成时先检查现场，禁止盲目重放。工具不可用时按需改用已有单项工具，避免自行改插件配置。
