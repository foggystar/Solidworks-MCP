# 单件从快照到验收

## 直接复用当前 MCP

搜索网关的格式为 `sw_call_tool({name, arguments})`。`sw_model_snapshot`、`sw_execute_plan`、`sw_place_components`、`sw_verify_geometry` 的参数在 `arguments.params`。窗口、草图检查等按各自 schema 传参。下面的示例还在预检和提交时向网关传递文档路径与 PID，保留服务端审批检查。

在支持 JavaScript 工具编排的宿主中，将已发现的网关函数作为 gateway 传入。下例把预检和提交串在一个执行单元内。expected 来自已确认的工程目标，不能只复制当前活动窗口。review 必须独立检查本次预检详情。没有 review 时只预检。失败时保留完整错误返回，勿捕获后自动重试。

```js
async function runBatch(gateway, expected, snapshot, plan, review) {
  const {target, report} = snapshot
  if (snapshot.status !== "ok" || !target || !Number.isInteger(target.update_stamp) ||
      !report || report.errors?.length || report.unavailable_fields?.length || report.dimensions_truncated ||
      report.update_stamp !== target.update_stamp || report.configuration !== target.configuration ||
      !["process_id", "path", "configuration"].every(k => expected[k] && expected[k] === target[k]))
    throw Error("核对目标或重新读取快照")
  if (["target", "dry_run", "plan_digest"].some(k => k in plan) ||
      Boolean(plan.steps) === Boolean(plan.placements) || !(plan.steps ?? plan.placements)?.length ||
      !Object.keys(plan.checks || {}).length)
    throw Error("核对计划和验收条件")
  const name = plan.placements ? "sw_place_components" : "sw_execute_plan"
  const operations = plan.placements ? ["place_components"] : plan.steps.map(x => x.op)
  const body = JSON.stringify({...plan, target})
  async function send(flags) {
    const params = {...JSON.parse(body), ...flags}
    const {process_id, path} = params.target
    const r = await gateway({name, arguments:{params}, document_target:{process_id, path}})
    let d = r.structuredContent ?? r.content?.find(x => x.type === "text")?.text
    for (let i=0; i<4; i++) {
      if (typeof d === "string") {
        try { d = JSON.parse(d) } catch { break }
      } else if (d && Object.keys(d).length === 1 && "result" in d) d = d.result
      else break
    }
    if (r.isError || !d || typeof d !== "object") throw d ?? r
    return d
  }
  const p = await send({dry_run:true})
  const digest = p.plan_digest
  if (p.status !== "ready" || p.dry_run !== true || !/^[a-f0-9]{64}$/.test(digest) ||
      !Object.keys(target).every(k => p.target?.[k] === target[k]) ||
      JSON.stringify(p.operations) !== JSON.stringify(operations) ||
      p.preflight?.length !== operations.length) throw p
  if (!review) return p
  if (await review(p) !== true) throw p
  const d = await send({dry_run:false, plan_digest:digest})
  if (d.status !== "ok" || d.verification?.passed !== true || d.plan_digest !== digest ||
      d.steps?.length !== operations.length ||
      d.steps.some((s,i) => s.status !== "applied" || s.op !== operations[i])) throw d
  return d
}
```

先核对快照所需字段齐全、无截断或未处理异常。成功后按需输出每步耗时和异常摘要，保留完整结果供复核。已验收的数据不再逐项调用工具查询。

## 可复用的同心截面试件

仅用于空白、已保存、可写的毫米零件。例中先拉伸 4 mm，再让方程驱动到 7 mm，便于验证绑定生效。生产件按实际结构调整，螺柱盲孔不能照搬这个通孔截面。下列 JSON 为 plan 本身，不含 target 和预检参数。

```json
{
  "steps": [
    {
      "op": "sketch_and_extrude", "alias": "boss", "shape": "profile",
      "feature_name": "螺柱主体", "sketch_name": "螺柱同心截面",
      "depth_mm": 4, "fully_define": true,
      "profile": {
        "entities": [
          {"kind":"circle","id":"outer","center_mm":[0,0],"radius_mm":2.5},
          {"kind":"circle","id":"inner","center_mm":[0,0],"radius_mm":1.05}
        ],
        "relations":[{"kind":"concentric","entities":["outer","inner"]}]
      }
    },
    {
      "op":"set_equations",
      "variables":[{"name":"底板厚度","value_mm":2},{"name":"支撑高度","value_mm":5}],
      "bindings":[{"dimension":"$boss.depth","expression":"\"底板厚度\" + \"支撑高度\""}]
    }
  ],
  "checks":{"body_count":1,"fully_defined":true,"volume_mm3":113.19943729,"volume_tolerance_mm3":0.001}
}
```

- 期望体积由 π(D²−d²)H/4 独立求出。体积不能区分偏心，另用 `sw_sketch_inspect` 检查一个同心关系、两个直径、fully 和 fix_count=0，检查原点定位和真实直径。验收尺寸公差是数值比较阈值，不等于制造公差。
- 首次未知预检结构先只读预检结果。核对种子和名称、实体与关系数量、方程旧值、变量名、绑定对象、预期值及受影响项。新增方程要求确实没有旧值。任何超出目标范围的变化都停下。
- 1.4.1 的 profile 圆支持真实同心坐标。保持显式 concentric，不用偏移后遗留坐标尺寸。自动完全定义后仍要审查冗余、驱动方向、尺寸排布和约束语义。
- 实际改型优先改上游变量。单配置毫米示例中把“支撑高度”改为 6 时，末步可写 `{"op":"set_equations","variables":[{"name":"支撑高度","value_mm":6,"replace":true}]}`，保留原绑定，按 8 mm 总高重算 checks。不同批次禁用旧别名。
- 非方程控制的线性尺寸可用 `{"op":"update_dimension","name":"D1@已核实特征","value_mm":8}`。同批不重复改同一尺寸。已有草图关系先读实际对象名，按草图分组。
- 重复特征优先原生阵列。例如同一批的种子后可加 `{"op":"pattern","alias":"row","feature_name":"$boss","pattern_name":"螺柱等距阵列","count":3,"spacing_mm":15,"direction":"x"}`。先核对种子与基体、是否合并、末端位置及复制范围，重新推导实体数和体积。上面的单环 checks 不适用于阵列。
