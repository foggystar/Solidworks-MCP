"""Opt-in local SolidWorks vision tools. Deliberately separate from the HTTP server."""
import argparse
import asyncio
import base64
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid
from typing import Annotated, Any, Literal

from operation_mode import INSTRUCTIONS, SessionMCP, cad_slot, preference, sw_operation_mode, visible
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field, GetPydanticSchema


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
mcp = SessionMCP("SolidWorks Vision", instructions=INSTRUCTIONS)
_Pid = Annotated[int, Field(gt=0)]
_READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
_slot = cad_slot
_dialog_slot = threading.Lock()
_Coordinate = Annotated[float, Field(ge=0, le=1)]


@mcp.prompt()
def solidworks_parametric_review() -> str:
    """按原生建模规范进行 SolidWorks 参数化审查，区分只读证据与交付验收。"""
    return (ROOT / "docs" / "parametric-modeling.md").read_text(encoding="utf-8")


def _worker(action, **options):
    # COM may stall before PrintWindow, e.g. while a modal dialog is open.
    # OS window enumeration needs no COM and remains available during a scan.
    slot = _dialog_slot if action in {"windows", "dialogs"} else _slot
    if not slot.acquire(blocking=False):
        raise ToolError("上一次 SolidWorks 观察仍在进行，请稍后重试")
    try:
        timeout = 10 if action in ("capture", "windows", "dialogs", "probe") else 60
        if action in ("views", "pick", "show", "project", "compare_models", "mate", "dependencies", "sketch"):
            timeout = None  # The caller times out independently. Never kill a restoration handler.
        from instance import vision_reference
        with vision_reference(action, options) as reference:
            process = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "scripts.sw_vision"],
                cwd=ROOT, timeout=timeout,
                input=json.dumps({"action": action, "options": options, "binding": reference}),
                capture_output=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        if process.returncode:
            raise ToolError("SolidWorks 截图子进程异常退出")
        result = json.loads(process.stdout)
        if "error" in result:
            raise ToolError(result["error"])
        return result
    except subprocess.TimeoutExpired as exc:
        raise ToolError("SolidWorks 响应超时，请检查弹窗、当前视角、剖视和选择状态") from exc
    finally:
        slot.release()


async def _control(action, timeout=60, **options):
    if action in ("views", "pick", "show") and not visible():
        raise ToolError("后台模式不改变相机或选择集")
    # Cancellation of to_thread stops waiting, not the worker. It retains the slot
    # until COM returns and all temporary view/selection changes have unwound.
    try:
        if action in ("views", "pick", "show", "project", "compare_models"):
            options["deadline"] = time.monotonic() + timeout
        return await asyncio.wait_for(asyncio.to_thread(_worker, action, **options), timeout)
    except asyncio.TimeoutError as exc:
        raise ToolError("视图操作超时，尚未确认恢复。请用 sw_dialogs 检查阻塞，勿并发修改模型。") from exc


@mcp.tool(annotations=_READ)
async def sw_windows() -> dict:
    """列出正在运行的 SolidWorks 可见窗口标题、版本、process_id 和最小化状态。不会启动或激活窗口。"""
    from instance import connection_pending, current
    result = await asyncio.to_thread(_worker, "windows")
    if connection_pending():
        result["connection_pending"] = True
    binding = current()
    if binding is not None:
        result["session"] = {"process_id": binding.pid, "mode": binding.info["mode"],
                             "created_filetime": binding.info["created_filetime"]}
    return result


@mcp.tool(annotations=_READ)
async def sw_see(
    process_id: Annotated[int, Field(gt=0)] | None = None,
    # FastMCP JSON-decodes "null" unless it sees str. Keep real null valid in Pydantic.
    expected_title: Annotated[str, GetPydanticSchema(lambda _, handler: handler(str | None))] = None,
    scope: Literal["viewport", "window"] = "viewport",
    region: Annotated[list[_Coordinate], Field(min_length=4, max_length=4)] | None = None,
    scale: Annotated[float, Field(gt=0, le=1)] = 1.0,
) -> CallToolResult:
    """看当前 SolidWorks 文档，返回 PNG 和尺寸。多实例先用 sw_windows 选 process_id。

    viewport 查看活动文档区（可包含停靠的特征树），window 查看主窗口（可能有其他文档信息，不含独立弹窗）。
    expected_title 精确匹配上次返回的 title。region 是相对完整源图的 [左,上,右,下]，
    左上角为 [0,0]，右下角为 [1,1]。默认保留原图，scale 可按比例缩小；超出传输限制时
    auto_scaled 为 true，按需用 region 查看原图细节。不移动相机、不保存文件。
    """
    result = await asyncio.to_thread(
        _worker, "capture", process_id=process_id, expected_title=expected_title,
        scope=scope, region=region, scale=scale,
    )
    return _image_result(result["meta"], [result])


def _image_result(meta, frames):
    content = [TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]
    content.extend(ImageContent(type="image", data=f["png"], mimeType="image/png") for f in frames)
    return CallToolResult(content=content, structuredContent=meta)


@mcp.tool(annotations=_READ)
async def sw_dialogs(process_id: _Pid | None = None) -> dict:
    """识别当前 SolidWorks 的阻塞弹窗、错误和按钮。只读静态文字，不点击、不读取输入框。"""
    return await asyncio.to_thread(_worker, "dialogs", process_id=process_id)


@mcp.tool(annotations=_READ)
async def sw_parametric_audit(process_id: _Pid, expected_title: str, component_name: str = "") -> dict:
    """按活动文档 title 审查单位、草图约束与 Fix、全局变量引用、特征命名和重建状态。
    可选 component_name 必须与装配体返回的组件名完全一致。不执行重建或保存，不能单独证明交付合格。
    """
    return await asyncio.to_thread(_worker, "audit", process_id=process_id,
                                   expected_title=expected_title, component_name=component_name or None)


# Offline calls without a session use this fallback. MCP baselines are per conversation.
_baseline = None


@mcp.tool(annotations=_READ)
async def sw_baseline(process_id: _Pid, expected_title: str) -> CallToolResult:
    """记录修改前的活动模型、参数和视口。当前对话只保留最新一次，返回 baseline_id。"""
    global _baseline
    frame = await asyncio.to_thread(_worker, "snapshot", process_id=process_id, expected_title=expected_title)
    key = uuid.uuid4().hex
    if preference() is not None:
        preference().baseline = (key, frame)
    else:
        _baseline = (key, frame)
    return _image_result({**frame["meta"], "baseline_id": key,
                          "audit_status": frame["audit"]["status"]}, [frame])


@mcp.tool(annotations=_READ)
async def sw_compare(baseline_id: str, required: list[str] | None = None,
                     forbidden: list[str] | None = None) -> CallToolResult:
    """比较同一视角的当前模型和 sw_baseline，依次返回当前图、差异掩码和特征/参数变化。
    required 和 forbidden 分别为必须存在和不应存在的精确特征名，检查结果在 unmet。
    """
    from scripts.sw_compare import compare

    saved = preference().baseline if preference() is not None else _baseline
    if not saved or saved[0] != baseline_id:
        raise ToolError("基准不存在或已过期，请先调用 sw_baseline")
    before = saved[1]
    after = await asyncio.to_thread(_worker, "snapshot", process_id=before["meta"]["process_id"],
                                    expected_title=before["meta"]["title"])
    diff = await asyncio.to_thread(compare, before, after, required or [], forbidden or [])
    return _image_result(diff["meta"], [after, diff])


async def sw_pick(process_id: _Pid, expected_title: str, frame_id: str,
                  crop_box: Annotated[list[int], Field(min_length=4, max_length=4)],
                  x: _Coordinate, y: _Coordinate) -> dict:
    """将 sw_see 的 viewport 图中一点定位到原生实体面、特征及组件。原样传回 frame_id 和 crop_box。
    x、y 为返回图片相对坐标 [0,1)，从左上角起。只选实体表面，勿点击树、工具栏、空洞。
    临时切换选择集后恢复，若画面已变请重新截图。仅限未剖切正交视图。
    """
    return await _control("pick", process_id=process_id, expected_title=expected_title,
                          token=frame_id, crop_box=crop_box, x=x, y=y)


async def sw_views(
    process_id: _Pid, expected_title: str,
    names: Annotated[list[Literal["current", "front", "back", "left", "right", "top", "bottom",
                                  "isometric", "trimetric", "dimetric"]], Field(min_length=1, max_length=6)],
    yaw: Annotated[float, Field(ge=-360, le=360)] = 0,
    pitch: Annotated[float, Field(ge=-360, le=360)] = 0,
    focus: str = "", plane: str = "", offset_mm: Annotated[float, Field(allow_inf_nan=False)] = 0,
    reverse: bool = False, scale: Annotated[float, Field(gt=0, le=1)] = 1.0,
) -> CallToolResult:
    """临时切换活动模型视图并返回有序图片，最后恢复相机。观察期间请勿操作 CAD。
    yaw/pitch 单位度。focus 为组件准确名称。plane 为基准面准确名称，用于临时剖视，偏移单位毫米。
    """
    result = await _control("views", process_id=process_id, expected_title=expected_title,
                            names=names, yaw=yaw, pitch=pitch, focus=focus, plane=plane,
                            offset_mm=offset_mm, reverse=reverse, scale=scale)
    frames = result["frames"]
    return _image_result({"restored": result["restored"], "views": [f["meta"] for f in frames]}, frames)


@mcp.tool(annotations=_READ)
async def sw_sketch_inspect(process_id: _Pid, expected_title: str, sketch_name: str) -> dict[str, Any]:
    """检查草图的几何类型、构造线、约束、Fix、显示尺寸及草图块名称、倍率、位置和角度。"""
    return await _control("sketch", process_id=process_id,
                          expected_title=expected_title, feature_name=sketch_name)


@mcp.tool(annotations=_READ)
async def sw_feature_dependencies(process_id: _Pid, expected_title: str, feature_name: str) -> dict[str, Any]:
    """追踪特征直接父子引用、拉伸终止条件、尺寸、修饰特征依赖和文档外部引用计数。"""
    return await _control("dependencies", process_id=process_id,
                          expected_title=expected_title, feature_name=feature_name)


@mcp.tool(annotations=_READ)
async def sw_mate_inspect(process_id: _Pid, expected_title: str, mate_name: str = "",
                          component_name: str = "") -> dict[str, Any]:
    """检查装配配合的实例、原生特征和圆柱面直径。可按本级配合名或组件实例名筛选。"""
    return await _control("mate", process_id=process_id, expected_title=expected_title,
                          mate_name=mate_name, component_name=component_name)


async def sw_show_feature(process_id: _Pid, expected_title: str, feature_name: str,
                          seconds: Annotated[float, Field(ge=0, le=15)] = 2) -> CallToolResult:
    """在已有窗口临时高亮原生特征或草图，返回窗口截图并恢复选择集。仅限可见模式。"""
    result = await _control("show", process_id=process_id, expected_title=expected_title,
                            feature_name=feature_name, seconds=seconds)
    return _image_result(result["meta"], [result])


async def sw_compare_models(process_id: _Pid, left: str, right: str) -> dict[str, Any]:
    """跨文件比较两个本地绝对路径的同类模型，含尺寸、特征、方程、草图、终止条件与块倍率。
    工程图仅比较图纸名。复用已打开文档，其余临时只读打开。"""
    return await _control("compare_models", process_id=process_id, left=left, right=right, visible=visible())


async def sw_project_audit(process_id: _Pid, directory: str, recursive: bool = True,
                           offset: Annotated[int, Field(ge=0)] = 0,
                           limit: Annotated[int, Field(ge=1, le=100)] = 20,
                           save_report: bool = False,
                           fields: list[Literal["feature_health", "sketch_state", "dimensions",
                                                "bounds_mm", "mass_g", "volume_mm3", "equation_dependencies"]] | None = None,
                           mass_accuracy: Literal["default", "maximum", "native_3"] = "default",
                           detail: Literal["issues_only", "full"] = "issues_only",
                           dimension_limit: Annotated[int, Field(ge=1, le=2000)] = 200) -> dict[str, Any]:
    """分页批量审查本地项目目录，fields 可一次读取特征、草图、尺寸、包围盒、体积和质量。临时只读打开模型，按 next_offset 继续。
    仅用户明确要求保存时使用 save_report，在项目目录新建本页可搜索 HTML。"""
    return await _control("project", timeout=180, process_id=process_id, directory=directory,
                          recursive=recursive, offset=offset, limit=limit, save_report=save_report, fields=fields,
                          detail=detail, dimension_limit=dimension_limit, mass_accuracy=mass_accuracy,
                          visible=visible())


_READ_TOOLS = (sw_windows, sw_see, sw_dialogs, sw_parametric_audit, sw_baseline, sw_compare,
               sw_sketch_inspect, sw_feature_dependencies, sw_mate_inspect, sw_operation_mode)
_CONTROLS = (sw_views, sw_pick, sw_show_feature, sw_compare_models, sw_project_audit)
mcp.add_tool(sw_operation_mode, annotations=_READ)


def enable_controls(server=mcp):
    for fn in _CONTROLS:
        server.add_tool(fn, annotations={**_READ, "readOnlyHint": False})


def register_local(server):
    """Only called by the local stdio entry point. Retain the modeling server's policy gate."""
    for fn in _READ_TOOLS:
        server.add_tool(fn, annotations=_READ)
    enable_controls(server)
    server.prompt()(solidworks_parametric_review)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv == ["--controls"]:
        if argv:
            enable_controls()
        mcp.run(transport="stdio")
        return

    parser = argparse.ArgumentParser(description="无参数启动只读 MCP，--controls 启用视图和文件审查工具，或单次截图。")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list-windows", action="store_true")
    action.add_argument("--output", type=Path, help="新 PNG 文件，不覆盖已有文件")
    parser.add_argument("--process-id", type=int)
    parser.add_argument("--expected-title")
    parser.add_argument("--scope", choices=["viewport", "window"], default="viewport")
    parser.add_argument("--region", type=float, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    parser.add_argument("--scale", type=float, default=1.0, help="按当前画面比例缩小，默认保持原始分辨率")
    args = parser.parse_args(argv)
    try:
        if args.list_windows:
            print(json.dumps(asyncio.run(sw_windows()), ensure_ascii=False))
            return
        if args.output.suffix.lower() != ".png" or args.output.exists():
            parser.error("请指定尚不存在的 .png 文件")
        if not 0 < args.scale <= 1:
            parser.error("scale 必须大于 0 且不超过 1")
        result = asyncio.run(sw_see(args.process_id, args.expected_title, args.scope, args.region, args.scale))
        with args.output.open("xb") as file:
            file.write(base64.b64decode(result.content[1].data, validate=True))
        print(result.content[0].text)
    except (OSError, ToolError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    main()
