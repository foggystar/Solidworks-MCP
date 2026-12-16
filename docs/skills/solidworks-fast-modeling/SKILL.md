---
name: solidworks-fast-modeling
description: 通过 SolidWorks MCP 将连续建模、批量改参、草图拉伸和阵列、装配定位或 PCB 逐针验收组织成可预检的计划。适用于快速建模、改参回归和分组演示。纯设计讨论、只读讲解和插件源码开发无需启动 CAD。
---

# SolidWorks MCP 快速建模

按[参数化建模规范](../solidworks-parametric-modeling/SKILL.md)确定制造工序、驱动关系和保持量。把已确定的原生操作合成一批，遇到新的工程判断再停下来核对。保留必要的约束、重建和验收。连接、操作模式和只读边界遵循 [MCP 操作指南](../solidworks-mcp/SKILL.md)。

## 最短路径

1. **先定结果。** 用一行记录目标文件/配置、制造基准、要改的驱动量、不能变的接口、独立验收量。例如「底面不动，改变支撑高度，保持孔径和同心，验总高、体积及实体数」。修改已有件先找到原始驱动，不用末端补料掩盖上游错误。
2. **复用连接。** 首次按插件规则调用 `sw_operation_mode`，已知用户选择就沿用。调用 `sw_windows` 核对绑定，必要时 `solidworks_connect`。已有目标传 PID，禁止新开时用 `existing`。只有隔离测试等明确需要时新开实例。同一实例串行操作。首次确认窗口或目标变化用 `sw_see`，后续优先读取对象。可见演示按特征组展示，必要时用 `sw_show_feature`，后台不动相机。
3. **一次读够。** 单件用 `sw_model_snapshot`，请求本批需要的 fields 和 `detail=issues_only`。多文件先用 `sw_project_audit` 筛选。检查缺字段、截断和 errors，按需用 `sw_sketch_inspect` 或 `sw_feature_dependencies` 补查。只复用同一文件、实例、配置及更新戳下的证据。新件先确认单位与模板，按任务授权保存到未占用的目标路径，拿到完整 target 后再批处理。
4. **一次提交一组依赖。** 先在本地算好阵列、坐标系和期望值。用原生约束、种子、阵列、方程及计划内别名表达依赖。把无需再观察模型即可确定的步骤放在同一批。遇到必须回读新边面、需要设计决策、切换文档或高代价失败边界时再分批。不要逐笔截图、逐项另启服务或用并发写加速。
5. **预检后提交。** 使用当前快照原样返回的 target，独立核对 process_id、绝对路径、configuration、update_stamp。先传 `dry_run=true`。要求 ready，核对目标、操作顺序、原值、受影响对象和预检明细。仅提交已获授权的原计划，除 `dry_run=false` 和服务端返回的 `plan_digest` 外不得改动。确定性的检查可在同一程序内串行完成。预检无法证明几何会成功。
6. **优先用随批验收。** 检查 status、每步结果、verification.passed、重建、警告、尺寸和保持量。只有缺证据、需独立复核或保存重开时补调 `sw_verify_geometry`。变更后下一批使用新快照。计划不自动保存。交付按授权保存，核对关键量、重开结果和引用，不关闭用户未保存的文件。汇报实际文件相对路径，区分未验证项和临时件。

## 按任务选择工具

- **普通建模**优先使用当前已连接的 MCP。搜索模式用 `sw_search_tools` / `sw_describe_tool` 只查缺少的签名，`sw_call_tool` 执行。宿主在入口上添加的前缀不写入内部 `name`。完整模式直接调用。以运行中服务的 schema 为准。需要服务端审批时，按[批量建模指南](../../batch-modeling.md)在网关外层传 `document_target`。
- **原生零件和改参**用 `sw_execute_plan`。连续独立线性尺寸改动相邻排列以合并重建。先放种子再引用 `$alias`，同一已有草图的关系合在一个步骤。所有变量和绑定合并为末步 `set_equations`。已有方程只在明确要替换时使用 `replace=true`。详见[可执行零件计划与调度示例](references/part.md)。
- **装配和 PCB**用 `sw_place_components`，按同一装配根系成批定位，分开零件与装配计划。板材按精确名称和孔径限定扫描范围。详见[装配定位与逐针验收](references/assembly.md)。
- **连续改参、性能测试、旧服务失效**见[会话复用、回归及恢复](references/session.md)。需要本地 Python MCP 客户端时可复用 [fast_plan.py](scripts/fast_plan.py)，普通操作无需额外启服务。

## 出错就核对现场

- 读取 MCP 的 structuredContent 和 isError，即使 isError 为真也保留 steps、cleanup、skipped、stage。超时、取消、弹窗或不确定写入先核对 `sw_windows`、`sw_dialogs`，等服务空闲并重新快照。用户切换或编辑目标时暂停核对。
- `cleaned` 只说明失败步骤的跟踪对象已被清理。已成功步骤可能仍在，更新戳可能改变。逐项比对现场，只为缺少的动作重新预检。不要自动重放写入、覆盖原件或强行关闭窗口。
- 工具缺能力时明确缺口，再选择允许的原生单项操作。不要虚构接口、硬编码屏幕坐标、跳过权限控制，或为追求速度导入离散曲线替代可编辑特征。
