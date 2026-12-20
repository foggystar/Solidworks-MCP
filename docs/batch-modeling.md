# 批量建模与装配验收

使用[快速建模 Skill](skills/solidworks-fast-modeling/SKILL.md)组织连续操作。[原生草图、特征命名与方程式](native-plan.md)包含新建轮廓、补充几何关系和全局变量联动的完整步骤。

## 试用顺序

先在隔离副本上试用，检查外部引用是否仍指向原件。模型无需保存结果即可验收。批处理会修改内存中的文档，不提供事务回滚。新建拉伸失败时，查看本步骤的 [cleanup 清理记录](native-plan.md#失败后如何检查)。

1. 在新会话查询 `sw_operation_mode`，用 `sw_windows` 和 `sw_see` 核对现场。更新后可用 `solidworks_health_check` 的 `checks.plugin_version` 核对当前服务版本。需要诊断时传 `probe_channels=true` 和现有 PID。保持 `start_solidworks=false`，三个被动探针都不通过 ProgID 创建实例。主探针查询标准活动对象，视觉探针在子进程中查 PID 和版本活动对象，原生探针实际加载 C# 桥并核对 PID。
2. `sw_model_snapshot` 一次取回指定证据和 `target`。未落盘文件只返回报告。写入需要本机已保存的活动零件或装配、正确的配置与更新戳、空选择集，并退出草图和关联编辑。准备好计划后再发给服务。
3. 用 `sw_execute_plan` 或 `sw_place_components` 预检。默认 `dry_run=true`，`ready` 仅说明前置条件通过。核对目标、修改范围、位姿和各步骤。按用户授权原样提交计划，仅改 `dry_run=false` 并附上 `plan_digest`。摘要绑定计划和预检证据，审批仍由原网关执行。严格模式按 `sw_describe_tool` 的要求在 `sw_call_tool` 外层另传 `document_target`，其中仅含相同的 `process_id` 和 `path`。
4. 按[写入和验收状态](native-plan.md)分别检查 `execution`、`rebuild` 和 `verification`。`applied_with_warnings` 表示已执行且仍有核验项待确认，超差会返回 `failed`。遇到超时、部分完成或 `uncertain`，先看现场和更新后的快照，检查是否留在草图状态。不要自动重试整批。方程解绑和删除需单独预检，计划不支持保存、删除特征、更改配合或解除固定。
5. 独立复查用 `sw_verify_geometry`，传最新的 `target` 和 `checks`。验收不强制重建。若配置或文档已变，重新取快照。

被动探针的 `unavailable` 表示通过常规入口未找到目标。用 [solidworks_connect 选择实例](mcp.md#选择-solidworks-实例)后，三条通道均可复用该会话的连接。再次探测时核对 `checks.channels.source=session`。干涉和装配计划指定的 PID 必须与会话一致。

## 干涉检查与文档状态

直接检查活动装配体即可，无需另开只读副本，也不会主动保存或清除保存标记。运行前请清空选择集。独立工具 `solidworks_interference_check` 会清除选择，批量验收要求选择集为空。干涉检测可能触发保存提示，按有副作用的操作处理。若任务要求原件完全不受影响，请使用隔离副本。项目目录审查仍按原规则临时只读打开。

| 检测方式 | 独立工具参数 | 批量计划或 `sw_verify_geometry` 的 `checks` |
|---|---|---|
| 标准检测，按需修改选项并恢复 | `{"mode":"standard"}`（默认） | `{"interference":true}` |
| 沿用当前设置，不写入检测选项 | `{"mode":"current_settings"}` | `{"interference":true,"interference_mode":"current_settings"}` |

结果中的 `options` 为实际使用的选项，`changed_options` 列出本次调整的选项。对比两次检查时请核对这些选项。查看 `document_state.before`、`after`、`save_flag_changed` 和 `update_stamp_changed`，未知值为 `null`。即使没有写入任何选项，SolidWorks 仍可能改变保存标记。批量结果位于 `verification.assembly.interference`。

## 读取示例

以下 JSON 均为发现入口 `sw_call_tool` 的参数。完整模式直接取 `arguments`。将示例 PID、路径、实例、配置、戳、尺寸和容差换成实际值。

```json
{
  "name": "sw_model_snapshot",
  "arguments": {"params": {
    "process_id": 1234,
    "fields": ["feature_health", "sketch_state", "dimensions", "bounds_mm", "mass_g", "volume_mm3"],
    "dimension_limit": 200,
    "detail": "issues_only"
  }}
}
```

项目目录用 `sw_project_audit`，其参数直接放在 `arguments`，无需 `params`。原有的目录、分页和临时只读打开规则保持不变。两个工具共用采集器，`detail=full` 展开选中的特征与草图明细。显示尺寸按名称和所属特征去重。检查 `dimensions_truncated`、`unavailable_fields`、`errors` 和材料标记。包围盒是近似值。未分配材料时不要用质量推定工程合格。

## 零件计划

```json
{
  "name": "sw_execute_plan",
  "arguments": {"params": {
    "target": {"process_id": 1234, "path": "D:/Work/Plate.SLDPRT", "configuration": "Default", "update_stamp": 17},
    "dry_run": true,
    "steps": [
      {"op": "update_dimension", "name": "D1@Sketch1", "value_mm": 60},
      {"op": "sketch_and_extrude", "alias": "boss", "plane_name": "Front Plane", "shape": "circle", "radius_mm": 3, "depth_mm": 6},
      {"op": "pattern", "alias": "row", "feature_name": "$boss", "count": 3, "spacing_mm": 15, "direction": "x"}
    ],
    "checks": {"body_count": 1, "fully_defined": true}
  }}
}
```

每批 1–128 步，只处理当前配置。连续线性改尺寸合并重建，重建后逐一核对。轮廓支持圆、矩形、角点矩形、槽、正多边形以及自定义直线和圆组合，默认要求完全定义。若明确允许欠定义，可设置步骤 `fully_define=false`。阵列引用已有特征名或前一步的 `$alias`，圆周阵列需要现有命名轴。别名只在本计划中有效。

独立验收可用 `checks.dimensions` 按 `name`、`value_mm`、`tolerance_mm` 复查线性尺寸，可同时传 `volume_mm3` 和 `volume_tolerance_mm3` 核对体积。特征错误、未知健康状态、未完成重建和检查异常不会被当作通过。

## 装配定位

```json
{
  "name": "sw_place_components",
  "arguments": {"params": {
    "target": {"process_id": 1234, "path": "D:/Work/PCB.SLDASM", "configuration": "Default", "update_stamp": 38},
    "dry_run": true,
    "geometry_scope": {
      "body_names": ["PCB_Substrate"],
      "expected_hole_diameters_mm": [1.0],
      "diameter_tolerance_mm": 0.05
    },
    "timeout_seconds": 90,
    "placements": [
      {"instance": "J1-1", "source_frame": "Pin1_Seat", "target": {"instance": "PCB-1", "frame": "J1_Footprint"}},
      {"path": "D:/Work/J2.SLDPRT", "alias": "J2", "root_pose": {
        "rotation": [[0,-1,0],[1,0,0],[0,0,1]], "translation_mm": [35,28,0]
      }, "fix": true}
    ],
    "checks": {
      "interference": true,
      "interfaces": [{
        "instance": "$J2", "board_instance": "PCB-1",
        "position_mm": 0.05, "angle_deg": 0.5, "seat_tolerance_mm": 0.1,
        "pins": [
          {"pin": "1", "hole": "J2.1", "seat_mm": [0,0,0], "axis": [0,0,-1],
           "hole_mm": [35,28,0], "insertion_axis": [0,0,-1], "diameter_mm": 1.0},
          {"pin": "2", "hole": "J2.2", "seat_mm": [2.54,0,0], "axis": [0,0,-1],
           "hole_mm": [35,30.54,0], "insertion_axis": [0,0,-1], "diameter_mm": 1.0}
        ]
      }]
    }
  }}
}
```

示例假设 PCB 坐标系与装配根系重合。新组件通过 [AddComponents3](https://help.solidworks.com/2018/english/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.IAssemblyDoc~AddComponents3.html) 一次插入。已有组件须是顶层、已解析、未固定且无配合的实例。按精确名称选取，拒绝移动同批的定位基准。需要核对全部顶层实例的漂移，因此请先解析轻量化、压缩和柔性结构，必要时改用副本。支持 `sw_execute_plan` 的单个 `place_components` 步骤，不能与零件步骤混排。

- **矩阵约定**　列向量 `p_root = R p_local + t_mm`，默认单位旋转、零平移，拒绝缩放和反射。只在 COM 边界转换成米和 [SolidWorks 的 16 项格式](https://help.solidworks.com/2024/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.imathutility~createtransform.html)。预检用原点和单位轴验证正反方向。重建后回读相对装配根系的 [Transform2](https://help.solidworks.com/2025/English/api/sldworksapi/SolidWorks.interop.sldworks~SolidWorks.interop.sldworks.IComponent2~Transform2.html)。位姿回读默认误差为 0.001 mm 和 0.001°，可按任务设置。
- **坐标系对齐**　`source_frame` 和 `target.frame` 可传已有组件中的坐标系名称，或显式的局部位姿。新组件的源坐标系须用显式位姿。目标组件位姿乘目标局部系、安装偏置 `offset` 和源局部系的逆，得到待装组件的根系位姿。
- **针孔证据**　调用方提供带编号的针脚局部基准点和有向轴线，以及 PCB 局部孔中心、安装面法向和公差。工具读取实际组件位姿和板上 B-Rep 孔组，逐一核对针脚对应、径向偏差、方向和座面距离。无唯一匹配、同孔重复分配、超差均不通过。用真实设计数据覆盖所有需要验证的针脚。单针不足以判定绕轴旋转。针脚基准和安装面来自输入，工具不会从任意 STEP 自动识别 Pin 1，也不证明孔贯通或电气正确。
- **人工复核**　干涉检查可能包含设计过盈或漏掉压缩件。查看配合问题、实际固定状态与非目标组件漂移。未明确要求时不固定已有组件。

## 大型 PCB 针孔验收

从 1.3.2 起，`sw_verify_geometry`、`sw_place_components` 和 `sw_execute_plan` 的 `params.geometry_scope` 限定 `checks.interfaces` 的板件孔位采集。它和 `target`、`checks` 同级，不影响干涉、装配姿态、体积或实体总数检查。单独检查当前零件时，`solidworks_inspect_hole_features` 接受相同的参数。

1. 在板件的实体文件夹核对基材的实际名称。上例的 `PCB_Substrate` 是占位名。按 `body_names` 精确匹配后才读取面，缺失或重名会导致验收失败。多个板件若名称不同，应分别验收。省略该字段会遍历所有实体。
2. 已知镀孔直径时可传 `expected_hole_diameters_mm`。筛选公差默认 ±0.05 mm，独立于接口验收公差。仅按直径筛选仍需判断每个面的类型。复合孔审查应包含全部相关孔径或省略孔径筛选，避免遗漏同轴孔段。省略整个 `geometry_scope` 保留全量扫描。
3. 同次调用的多个连接器共用同一板件实例的孔组。查看 `verification.assembly.board_measurements` 中各板件的实体总数、参与测量的实体数、面数、孔组数和耗时。零件检查返回 `measurements.scope`。包围盒始终覆盖整个零件。

孔位读取期间使用 [CommandInProgress](https://help.solidworks.com/2024/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ISldWorks~CommandInProgress.html) 减少连续 COM 读取间的更新，结束或取消后恢复原值。

### 超时与取消

四个工具的 `params.timeout_seconds` 限制整次执行，默认 180 秒，可设置 1–210 秒。超时返回 `SW_GEOMETRY_TIMEOUT`。收到 MCP 取消通知时，服务在后续检查点停止。若客户端只停止等待，服务端的执行时限仍然有效。等待期间可用 `sw_windows` 和 `sw_dialogs` 核对现场。

已经进入的 COM 调用需等待它返回。操作锁在清理完毕后释放。写入计划超时不会自动回滚，先重新读取模型和更新戳，再决定是否需要重新预检。对于首次装配，建议单独完成定位，再调用 `sw_verify_geometry` 复查针孔。
