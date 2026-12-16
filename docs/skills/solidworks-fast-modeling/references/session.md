# 快速执行与故障恢复

## 选连接

优先使用宿主已连接的 SolidWorks MCP。只有已知重复任务确实需要本地循环、测试独立版本或当前连接不可用时，才考虑另建 stdio 会话。使用受信任的已安装插件目录，遵守运行环境授权和插件审批。禁止借独立进程绕过工具限制或用户拒绝。不要同时用两个客户端驱动一个实例。

升级后若工具缺失或出现 win32gui 导入错误，比较 `solidworks_health_check` 的 plugin_version、server_path、python_executable 与目标版本，核对 `sw_windows` 能否返回。status=ok 不能证明服务已刷新。按需 probe_channels。旧进程与新版磁盘文件可能不一致，不随意重装依赖、杀进程或改配置。若 existing 附着失败且允许使用受控回退，按插件提示核对 PID 后用 auto + 同一 process_id，复查创建时间和文档。

## Python 本地连续执行

[fast_plan.py](../scripts/fast_plan.py) 使用 MCP Python SDK 的 `ClientSession`，通过搜索模式的 `sw_call_tool` 调用插件。在仓库或 Codex 插件根目录中，模块位于 `docs/skills/solidworks-fast-modeling/scripts/`。已有会话直接传给 `FastPlan`。只有受信任的插件目录已有 Windows `.venv` 时，才可用 `stdio(plugin_root)` 启动独立服务。它沿用当前进程的发现模式、审批和连接设置，无法继承宿主会话的授权或绑定。DSH 的虚拟环境可在包外，优先使用已注册的 MCP 入口。

以下函数供有已核实的 PID 和已保存目标文件时复用。将 skill 的 scripts 目录加入当前临时程序的导入路径。在同一个 session 中完成操作模式、窗口校验和绑定。若已完成，直接从 snapshot 开始。mode 传已知的选择，未知时传 None，按插件提示处理一次。下例只连接已打开的实例，默认只预检。首次检查画面和工程基线后再委托确定性操作。

```python
from fast_plan import FastPlan, Stopped, stdio

async def preview_existing(session, pid, path, config, title, plan, mode=None):
    sw = FastPlan(session, pid=pid, path=path, configuration=config)
    pref = await sw.call("sw_operation_mode", {"mode": mode} if mode else {})
    if pref.get("mode") not in ("visible", "background"):
        raise Stopped("mode", pref)
    windows = await sw.call("sw_windows", {})
    if pid not in [w["process_id"] for w in windows["windows"]]:
        raise Stopped("window", windows)
    conn = await sw.call("solidworks_connect", {"params": {"mode":"existing", "process_id":pid}})
    if conn.get("process_id") != pid:
        raise Stopped("instance", conn)
    seen = await sw.call("sw_see", {"process_id":pid, "expected_title":title, "scope":"window", "scale":0.25})
    if seen.get("process_id") != pid or seen.get("title") != title:
        raise Stopped("title", seen)
    m = await sw.snapshot()
    pre = await sw.run(m, plan)
    return sw, m, pre
```

如果捕获到 `Stopped` 且 `stage == "mode"`，按 `err.data["notice"]` 转达一次操作模式询问。已知用户选择时沿用该值。遇到尺寸截断，只取需要的字段，或在同一会话用 `await sw.snapshot(dimension_limit=1000)` 补读，上限为 2000。

在已核准的计划内，可以按以下方式复用前面审查过的范围。函数会再次预检并且只在数据完全相符时提交一次。已知规则的循环可直接写检查预检详情的同步函数，省去示例中的探索性预检。不要把 review 写成无条件放行。

```python
async def execute_reviewed(sw, snapshot, plan, reviewed):
    try:
        result = await sw.run(snapshot, plan, review=lambda p: p == reviewed)
    except Stopped as err:
        print(err.data)
        raise
    return result, sw.timings
```

- 使用 `async with stdio(plugin_root) as session` 时，上面两段调用都要在上下文内完成。不要以子进程退出代替文档清理。脚本不保存、不关闭文档、不自动重试。
- 只在目标和范围已经授权时传 review。预检返回 ready 只是一项技术条件。检查具体的前值、改动对象、外部引用、同名冲突、配合和对下游的影响。无法自动判定的项目交由 agent 检查。
- 正常改参在目标范围内执行。需要试探大小两端时用依赖隔离、能恢复的副本。例如单环总高按 7 → 6 → 8 → 7 mm 变化，每次都重新获取目标、根据独立公式计算体积，验证两个直径和同心关系不变，最后确认恢复。若失败先检查当前模型，勿在异常现场继续循环。
- 发生 isError 时 Stopped.data 保留结构化返回。传输中断、超时或取消也要立即终止本批，避免重复写入。检查现场更新戳和成功步骤后重新规划。
- timings 为工具往返毫秒。区分预检、执行、保存、重开和完整任务时间。若录视频，按主体、接口、重复结构和验收分组展示，不必逐线等候。
