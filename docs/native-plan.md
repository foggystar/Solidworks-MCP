# 原生草图、特征命名与方程式

三项能力共用 `sw_execute_plan`。用 `sw_model_snapshot` 读取已保存零件的 `target`，按[批量计划流程](batch-modeling.md)先预检，核对名称、目标和尺寸，再提交原计划与 `plan_digest`。以下数组填入 `params.steps`。执行不会自动保存。失败后查看 `steps` 和实际特征树，部分写入不会自动回滚。

## 建一个由壁厚驱动的定位柱

```json
[
  {
    "op": "sketch_and_extrude", "alias": "boss",
    "feature_name": "定位柱", "sketch_name": "定位柱截面",
    "shape": "circle", "center_x_mm": 34, "center_y_mm": 7,
    "radius_mm": 2, "depth_mm": 5
  },
  {
    "op": "set_equations",
    "variables": [
      {"name": "壁厚", "value_mm": 4},
      {"name": "凸出量", "value_mm": 1}
    ],
    "bindings": [
      {"dimension": "$boss.depth", "expression": "\"壁厚\" * 2 + \"凸出量\""}
    ]
  }
]
```

拉伸先建成 5 mm。方程求解后深度为 9 mm。查看方程步骤的 `result.equations[].actual_mm` 和 `verified`。创建步骤的数值反映绑定前的几何。

- `alias` 只在当前计划内有效。拉伸的 `feature_name`、`sketch_name` 会写入 [SolidWorks 原生特征树](https://help.solidworks.com/2024/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IFeature~Name.html)，省略则由 SolidWorks 命名。单项工具 `solidworks_sketch_and_extrude` 也支持这两个字段。名称必须唯一，避免使用 `@`、引号和路径字符。
- 阵列的 `feature_name` 仍表示种子，例如 `$boss`。用 `pattern_name` 命名新阵列。
- `$boss.depth` 只引用本计划内较早创建的拉伸。服务按显示尺寸的真实归属排除吸收草图的尺寸，无法唯一确定深度时停止。已有零件用 `solidworks_list_dimensions` 返回的准确名称，如 `D1@定位柱`。

## 修改已有全局变量

重新取快照并预检下面的步骤。壁厚改为 6 mm 后，定位柱深度应为 13 mm。检查 `result.dependents` 中的绑定前数值、预期值和实际值。

```json
[
  {
    "op": "set_equations",
    "variables": [{"name": "壁厚", "value_mm": 6, "replace": true}]
  }
]
```

把所有变量与绑定合并为计划最后一个 `set_equations` 步骤。创建用默认值，更新已有变量或替换已有尺寸方程时逐项设置 `replace=true`。目标存在性不符、直接改尺寸与方程绑定冲突、变量缺失或预计长度非正时停止。修改已有驱动前先核对预检列出的原表达式和关联尺寸。

这一版采用 [IEquationMgr.Add2](https://help.solidworks.com/2013/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IEquationMgr~Add2.html) 和 [Equation 索引属性](https://help.solidworks.com/2024/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IEquationMgr~Equation.html)。支持单配置、长度单位为毫米、未链接外部方程文件且禁用方程数为零的零件。变量名可用中文，长度变量以毫米数值赋值。线性尺寸表达式支持双引号包围的变量、变量乘数字、加减和带 `mm` 的数值项，例如 `"壁厚" * 2 + "间隙" - 0.2mm`。不接受任意函数、脚本、角度或其他尺寸作右值。

## 1.4.5 方程状态与验收

`sw_model_snapshot` 的 `report.globals` 列出方程表中读到的全部声明。`global_states` 分别列出启用、禁用、压缩、冲突和未知的变量。SolidWorks 2024 SP3.1 上，动态 COM、显式属性读取和 C# Interop 都可能把 [Disabled](https://help.solidworks.com/2023/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IEquationMgr~Disabled.html) 返回为首行假、后续行全真。只有逐行符合此模式、[禁用总数](https://help.solidworks.com/2022/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IEquationMgr~GetDisabledEquationCount.html) 为零且压缩状态可读时，才按总数和当前配置压缩状态分类。保留 `raw_disabled` 和 `SW_DISABLED_INDEX_ECHO` 警告。总数非零时，实际禁用行可能不在枚举结果中。

标记冲突时，查看 `equation_review` 的 `verified` 与 `issues`。独立核验支持别名、派生变量、括号、四则运算、毫米和无单位数值，可对照原生长度、角度和数量。遇到不支持的函数会给出行号、名称、表达式及原因，其他独立分支继续核验。新建绑定仍限线性尺寸，支持 `0.5 * "键距"` 和 `"键距" * 0.5`。

执行后先检查 `execution`、`rebuild` 和 `steps`。即使验收报错，**已写入的步骤也不能重放**。重新取快照，按当前现场决定后续操作。

| 返回状态 | 含义 |
| --- | --- |
| `ok` | 请求的验收通过 |
| `applied_with_warnings` | 已执行，仍有未完成的核验或历史问题 |
| `failed` | 执行后发现尺寸、几何或其他验收项不符 |
| `error` | 查看 `stage` 和步骤证据，确认是否已有部分写入 |

`verification.issues` 用 `existing`、`new`、`resolved` 区分执行前后问题。指定的尺寸、实体数和体积等硬性要求始终按最终实测值判断。

## 显式解绑和精简

先用 `sw_model_snapshot`，在 `params.fields` 中加入 `"equation_dependencies"` 和 `"volume_mm3"`。查看 `report.equation_dependencies.rows` 中的 `dependencies`、`used_by` 和 `reference_count`。这些引用只覆盖本地方程表。另行核对工程图和其他文档，获得重构授权后再执行。

下面的 `params.steps` 保留当前尺寸数值并删除已无引用的变量。用快照的 `target` 和 `dry_run=true` 预检，核对原表达式和保留值，再传相同目标、原步骤、`plan_digest` 和 `dry_run=false`。

```json
[
  {
    "op": "simplify_equations",
    "actions": [
      {"op": "unbind_dimension", "name": "D3@USB_C_插头包络"},
      {"op": "delete_global", "name": "USB_C窗口宽"}
    ]
  }
]
```

- `unbind_dimension` 和 `delete_equation` 仅解除指定尺寸的方程，重建后核对其驱动状态与数值。`delete_global` 只删除已无引用的变量。
- `inline_global` 要求全表仅引用一次。先把原表达式加括号写入引用方并回读，成功后才删除变量。
- 每个动作可单独作为唯一计划步骤，也可用 `simplify_equations` 按顺序明确列出最多 256 个动作。仅支持已保存的单配置毫米零件。设计表、外部引用、禁用或压缩行、注释行和无法独立核验的表达式会阻止精简。
- 工具比较方程表、草图约束状态、实体数和体积。默认优先使用能回显等级的 `native_3`，否则使用 `maximum`。没有自动保存或事务回滚，先在副本验证。

## 草图计时和回滚栏

以下每项各自作为零件计划的唯一步骤，均需先预检。

- `{"op":"benchmark_sketch","sketch_name":"定位柱截面","repeats":3}` 实际进入并退出草图 1 至 20 次，返回 `samples_ms`、`median_ms` 和保存标记。可能使文档变脏，建议在副本上比较同一草图。
- `{"op":"rollback_feature_tree","position":"before","feature_name":"定位柱"}` 将回滚栏移到该特征之前，也可用 `after`。用新快照和 `{"op":"rollback_feature_tree","position":"end"}` 返回树末端。移动回滚栏不会撤销此前的写入。

## 创建或补充草图关系

下面的双柱示例有意保留自由度，以便在下一步演示对已有草图添加对称关系。正式建模时优先保留批量拉伸的默认 `fully_define=true`。检查 `sketch_flags`、约束状态和驱动尺寸。

```json
[
  {
    "op": "sketch_and_extrude", "alias": "posts", "shape": "profile",
    "sketch_name": "双柱截面", "feature_name": "双柱主体",
    "depth_mm": 5, "fully_define": false,
    "profile": {
      "entities": [
        {"id": "a", "kind": "circle", "center_mm": [-10, 0], "radius_mm": 3},
        {"id": "b", "kind": "circle", "center_mm": [10, 1], "radius_mm": 3.5},
        {"id": "guide", "kind": "line", "start_mm": [0, -10], "end_mm": [3, 10], "construction": true}
      ],
      "relations": [
        {"kind": "equal", "entities": ["a", "b"]},
        {"kind": "vertical", "entities": ["guide"]}
      ]
    }
  }
]
```

新轮廓用 `id` 引用直线和圆。已有二维草图使用 `sw_sketch_inspect` 返回的 `entities[].name` 或前一计划的 `result.relations.entities`。名称受界面语言和创建顺序影响，下面的名称须按实际结果替换。重新获取快照，将同一已有草图的关系放在一个 `sketch_relations` 步骤中。

```json
[
  {
    "op": "sketch_relations", "sketch_name": "双柱截面",
    "relations": [
      {"kind": "symmetric", "entities": ["圆弧1.center", "圆弧2.center", "直线1"]}
    ]
  }
]
```

| 关系 | 对象 |
| --- | --- |
| `horizontal`、`vertical` | 一条直线 |
| `parallel`、`perpendicular`、`collinear` | 两条直线 |
| `equal` | 两条直线或两个圆 |
| `concentric`、`tangent` | 两个圆，相切也支持直线与圆 |
| `coincident`、`midpoint` | 重合需至少一个点，中点需一点和一直线 |
| `symmetric` | 两个同类对象，最后给出对称构造线 |

直线端点用 `.start`、`.end`，圆心用 `.center`。通过 [ISketchRelationManager.AddRelation](https://help.solidworks.com/2020/english/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.ISketchRelationManager~AddRelation.html) 创建原生关系。已自动推断的相同关系记入 `retained`，实际新增的记入 `added`。重建后比对关系类型、实体标识和约束状态。预检能验证引用和部分几何条件，最终是否可解由 SolidWorks 判断。

## 1.4.1 小直径同心圆

下面的套筒外径 5 mm、内径 2.1 mm，两个圆心都在原点，拉伸深度 7 mm。输入使用半径，草图验收读取直径。

```json
[
  {
    "op": "sketch_and_extrude", "alias": "sleeve", "shape": "profile",
    "feature_name": "套筒", "sketch_name": "环形截面", "depth_mm": 7, "fully_define": true,
    "profile": {
      "entities": [
        {"kind": "circle", "id": "outer", "center_mm": [0, 0], "radius_mm": 2.5},
        {"kind": "circle", "id": "inner", "center_mm": [0, 0], "radius_mm": 1.05}
      ],
      "relations": [{"kind": "concentric", "entities": ["outer", "inner"]}]
    }
  }
]
```

创建 `profile` 的每个圆时临时使用 [ISketchManager.AddToDB](https://help.solidworks.com/2024/English/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.ISketchManager~AddToDB.html) 避免自动捕捉。在创建下一条线、加关系和求解前恢复原值。需要保持的同心、相切等关系应显式声明。直线保留原来的推断方式。保存重开后实测草图完全定义，包含一个同心关系、两个直径尺寸和零个固定关系。单实体体积为 113.199437 mm³。

### 失败后如何检查

`sketch_and_extrude` 或单项 `solidworks_sketch_and_extrude` 在创建过程中失败时，服务只尝试清理本步新建的草图和拉伸。按 [IFeature.GetID](https://help.solidworks.com/2023/English/api/sldworksapi/SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.IFeature~GetID.html) 核对对象、当前配置、特征树末端、子依赖和唯一选择，使用 [DeleteSelection2](https://help.solidworks.com/2024/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.imodeldocextension~deleteselection2.html) 逐项删除，禁止级联。已完成的步骤、已有草图、方程式和最终验收不在清理范围内。单项工具显式要求完全定义时，求解失败也会停止。

查看批量返回的 `steps[i].cleanup` 或单项返回的 `cleanup`。原错误保持可见，清理不会保存文件、清除保存标记或自动重试。

| `cleanup.status` | 含义 |
| --- | --- |
| `cleaned` | 已移除记录中的对象，重建并核对特征树末端 |
| `already_absent` | SolidWorks 已自行丢弃空草图 |
| `skipped` | 无法确认安全删除条件，查看 `reason` 并检查现场 |
| `incomplete` | 部分移除或重建核验失败，检查 `removed` 和 `reason` |

即使清理成功，更新戳也可能变化。再次提交前读取新快照并重新预检。若客户端已超时，先等清理结束再核对现场。

## 实机回归

在有 SolidWorks 2024 的 Windows 机器上，关闭其他实例后执行下列命令。脚本仅在独立实例和临时零件上运行。

```powershell
.venv\Scripts\python.exe tests/benchmark_com.py --run --only parametric --samples 2
.venv\Scripts\python.exe tests/benchmark_com.py --run --only profile --samples 2
```

套筒测试每轮保存重开后，再对有实体的零件注入四种失败，验证原有特征 ID、直径、体积、完全定义状态和宿主选项。

参数化测试两轮均通过。每轮分别验证双柱的相等、垂直和圆心对称关系，保存重开后将变量从 4 mm 改为 6 mm，深度从 9 mm 联动到 13 mm。再替换双柱的方程、创建独立的完全定义定位柱并绑定第二个深度。第二次保存重开后，两处深度分别为 14 mm 和 6.5 mm。
