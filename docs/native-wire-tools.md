# 原生圆截面路径与机械导入（pilot）

这些工具使用本机 SOLIDWORKS PIA，不执行调用方代码。每次操作都要求保存的目标文档完整路径和宿主 MCP 选定的 PID；通过宿主操作锁串行化。不运行新的 SOLIDWORKS 实例。原生子进程优先使用 PID 命名的 ROT 条目；对于只注册标准活动对象的 2026 实例，回退后仍必须核对相同 PID，拒绝连接其他实例。

- `solidworks_inspect_native_geometry`：读取实体名称、体积、包围盒和组件变换。
- `solidworks_build_round_sweeps`：在空的已保存零件中建立圆截面原生扫描。路径是 2 点直线或 3–6 点 Bezier；JSON 数值经验证后转换为方程，不接受任意表达式。可建立独立矩形拉伸。先 `dry_run=true`。要求毫米单位，检查路径实测长度、矩形包围盒和重建。不会自动保存。
- `solidworks_import_step_part`：导入到新的多实体 SLDPRT；恢复全局导入选项，拒绝覆盖，返回每个实体供审查。原始目标文档不保存。
- `solidworks_replace_component_preserving_transform`：只支持唯一的固定实例；保持变换和其他组件引用，不保存。
- `solidworks_exclude_reviewed_bodies`：按已审查的精确实体名称建立 DeleteBody 特征，保留原始导入历史，不保存。

## 规格

```json
{"sweeps":[{"name":"Wire1","control_points_mm":[[0,0,0],[0,3,0],[3,5,0],[5,5,0]],"diameter_mm":0.9,"color":[1,0,0]}],"boxes":[]}
```

失败可能留下未保存的部分特征，必须审查，不能盲目重试。不会覆盖或删除既有特征。模型仅提供几何，不证明线束工艺、压接适配、绝缘性能、拉脱力或原生 SOLIDWORKS Routing 许可证。

结果中的 `save_requested` 表示本次操作是否请求保存。检查、预演、扫描、替换和实体排除不会返回表示保存失败的 `saved=false`；STEP 导入成功保存后返回 `save_requested=true, saved=true`。真正的保存失败仍返回执行错误，人工复核要求保留。

MCP 与原生子进程使用 UTF-8 标准输入传递 JSON，请求上限为 1 MiB；64 条高精度路径和中文路径不会占用 Windows 命令行长度。短请求的 `-InputBase64` 调用保留兼容。

## 宿主版本门禁

原生 wire 工具依赖版本相关的 PIA 与宿主行为。执行前会用当前连接的 `RevisionNumber` 解析年份，并与 `capabilities.yaml` 的 `verified_versions.solidworks`（2024、2026）比对；不在列表内的版本（例如未来或未验证的 2027）直接返回结构化 `blocked`，不会启动 PowerShell 子进程：

```json
{
  "status": "blocked",
  "error_code": "SW_HOST_VERSION_UNVERIFIED",
  "capability_id": "native_round_sweeps",
  "host_version": 2027,
  "host_revision": "35.0.0",
  "verified_versions": [2024, 2026],
  "retryable": false,
  "manual_review_required": true
}
```

版本读取失败时不阻断既有流程。未验证版本只能人工审查后再尝试；不要通过修改 `capabilities.yaml` 绕过门禁。

验证：输入拒绝测试不启动 CAD；真实 SOLIDWORKS 版本和操作证据应单独记录。当前能力为 pilot，发布前需几何与视觉复核。
