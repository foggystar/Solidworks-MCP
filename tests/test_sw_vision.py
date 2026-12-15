"""Offline checks for the local, read-only screenshot tools."""
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def offline_com(monkeypatch, sw_connect):
    # Do not trigger sw_connect's dependency installer on non-Windows CI.
    monkeypatch.setitem(sys.modules, "scripts.sw_connect", sw_connect)


def test_2024_uses_legacy_handles_and_rechecks_active_document(monkeypatch):
    from scripts import sw_live_preview as preview

    class LegacyView:
        @property
        def GetViewHWndx64(self):
            raise RuntimeError("无法读只写属性")

        def GetViewHWnd(self):
            return 22

    model = SimpleNamespace(ActiveView=LegacyView())
    sw = SimpleNamespace(ActiveDoc=model, Frame=SimpleNamespace(GetHWnd=lambda: 11))
    gui = SimpleNamespace(IsWindowVisible=lambda h: True, IsIconic=lambda h: False,
                          IsChild=lambda a, b: (a, b) == (11, 22), EnumChildWindows=lambda *args: None)
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(GetWindowThreadProcessId=lambda h: (4, 99)))
    monkeypatch.setattr(preview, "_same_document", lambda a, b: a is b)
    monkeypatch.setattr(preview, "_render_window", lambda handle, **kwargs: handle)
    assert preview._capture_model_window(sw, model, 99) == 22
    assert preview._capture_model_window(sw, model, 99, scope="window") == 11

    with monkeypatch.context() as patch:
        patch.setattr(gui, "IsIconic", lambda hwnd: True)
        with pytest.raises(RuntimeError, match="不可用"):
            preview._capture_model_window(sw, model, 99)
    with monkeypatch.context() as patch:
        patch.setattr(gui, "EnumChildWindows", lambda hwnd, callback, arg: callback(33, arg))
        patch.setattr(sys.modules["win32process"], "GetWindowThreadProcessId",
                      lambda hwnd: (4, 100 if hwnd == 33 else 99))
        with pytest.raises(RuntimeError, match="其他进程"):
            preview._capture_model_window(sw, model, 99, scope="window")

    def switch_document(*args, **kwargs):
        sw.ActiveDoc = object()
        return 22

    monkeypatch.setattr(preview, "_render_window", switch_document)
    with pytest.raises(RuntimeError, match="活动文档"):
        preview._capture_model_window(sw, model, 99)


def test_capture_requires_unambiguous_target_and_returns_native_crop(monkeypatch):
    from PIL import Image
    from scripts import sw_vision as vision
    from scripts import sw_live_preview

    monkeypatch.setattr(vision, "solidworks_processes", lambda: {99: 2024, 100: 2024})
    model = SimpleNamespace(GetTitle=lambda: "装配体.SLDASM")
    app = SimpleNamespace(ActiveDoc=model, GetProcessID=lambda: 99)
    monkeypatch.setattr(vision, "_attach", lambda pid: app)
    frame = Image.new("RGB", (2000, 1000), "blue")
    frame.paste("red", (1000, 0, 2000, 1000))
    monkeypatch.setattr(sw_live_preview, "_capture_model_window", lambda *a, **kw: frame.copy())
    with pytest.raises(ValueError, match="process_id"):
        vision.capture()
    with pytest.raises(ValueError, match="标题"):
        vision.capture(process_id=99, expected_title="other")
    with pytest.raises(RuntimeError, match="PID"):
        vision.capture(process_id=100)
    with pytest.raises(ValueError, match="区域"):
        vision.capture(process_id=99, region=(0.9, 0, 0.5, 1))
    assert vision.capture(process_id=99)[1].size == frame.size
    meta, image = vision.capture(process_id=99, region=(0.5, 0, 1, 1), scale=0.6)
    assert image.size == (600, 600)
    assert image.getpixel((0, 0)) == (255, 0, 0)
    assert meta["title"] == "装配体.SLDASM"
    assert meta["source_size"] == (2000, 1000)
    assert meta["crop_box"] == (1000, 0, 2000, 1000)
    frame = Image.new("RGB", (1240, 840))
    meta, image = vision.capture(process_id=99, region=(0.5, 0, 1, 1))
    assert meta["crop_box"] == (620, 0, 1240, 840)
    assert image.size == (620, 840)


def test_large_frames_fit_studio_and_mcp_without_fixed_pixel_sizes(tmp_path, monkeypatch):
    import base64
    import io
    import random
    from PIL import Image
    from scripts import sw_live_preview as preview, sw_vision as vision

    # Reproducible, poorly compressible pixels exceed both consumers' PNG budgets.
    size = (1600, 960)
    frame = Image.frombytes("RGB", size, random.Random(7).randbytes(3 * size[0] * size[1]))
    path = tmp_path / "frame.png"
    model = object()
    monkeypatch.setattr(preview, "_capture_model_window", lambda *a: frame)
    token = preview._target.set((path, None, model, 42))
    try:
        preview.preview_checkpoint(model)
    finally:
        preview._target.reset(token)
    assert path.stat().st_size <= 3 * 1024 * 1024
    with Image.open(path) as rendered:
        assert rendered.width < size[0]
        rendered.verify()

    monkeypatch.setattr(vision, "capture", lambda: ({"source_size": size, "size": size}, frame))
    result = vision._request({"action": "capture", "options": {}})
    png = base64.b64decode(result["png"])
    assert len(png) <= 4 * 1024 * 1024
    with Image.open(io.BytesIO(png)) as rendered:
        assert rendered.size == result["meta"]["size"]
        assert result["meta"]["source_size"] == size
        assert result["meta"]["auto_scaled"] is True
        assert abs(rendered.width / rendered.height - size[0] / size[1]) < 0.005
    frame = Image.new("RGB", size, "white")
    result = vision._request({"action": "capture", "options": {}})
    assert result["meta"]["size"] == size
    assert result["meta"]["auto_scaled"] is False


def test_resize_during_print_discards_stale_frame(monkeypatch):
    from contextlib import nullcontext
    from scripts import sw_live_preview as preview

    monkeypatch.setattr(preview, "_physical_pixels", nullcontext)
    sizes = iter([(800, 600), (1212, 760), (1212, 760), (1212, 760)])
    monkeypatch.setattr(preview, "_window_size", lambda hwnd: next(sizes))
    monkeypatch.setattr(preview, "_render_pixels", lambda hwnd, size: size)
    assert preview._render_window(22) == (1212, 760)
    sizes = iter([(800, 600), (810, 650), (820, 700), (830, 710)])
    with pytest.raises(RuntimeError, match="缩放"):
        preview._render_window(22)


def test_mcp_keeps_serving_while_cad_is_busy(monkeypatch):
    import asyncio
    from pathlib import Path
    import threading
    from mcp.server.fastmcp.exceptions import ToolError

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    started, release = threading.Event(), threading.Event()

    def blocked_worker(*args, **kwargs):
        started.set()
        if not release.wait(timeout=2):
            raise AssertionError("worker blocked the MCP loop")
        return SimpleNamespace(returncode=0, stdout='{"windows":[]}')

    monkeypatch.setattr(vision.subprocess, "run", blocked_worker)

    async def check():
        first = asyncio.create_task(vision.mcp.call_tool("sw_windows", {}))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            assert not first.done()
            with pytest.raises(ToolError, match="仍在进行"):
                await vision.mcp.call_tool("sw_windows", {})
        finally:
            release.set()
            await first

    asyncio.run(check())


def test_mcp_image_is_not_serialized_as_text(monkeypatch):
    import asyncio
    import base64
    import io
    from pathlib import Path
    from PIL import Image
    from mcp.types import CallToolResult

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    png = io.BytesIO()
    Image.new("RGB", (10, 20), "blue").save(png, "PNG")

    def worker(action, **options):
        assert action == "capture"
        assert options["scope"] == "window"
        return {"meta": {"title": "装配体.SLDASM"}, "png": base64.b64encode(png.getvalue()).decode()}

    monkeypatch.setattr(vision, "_worker", worker)
    tools = asyncio.run(vision.mcp.list_tools())
    assert {t.name for t in tools} == {"sw_see", "sw_windows", "sw_dialogs", "sw_parametric_audit",
                                        "sw_baseline", "sw_compare", "sw_operation_mode", "sw_sketch_inspect",
                                        "sw_mate_inspect", "sw_feature_dependencies"}
    region = next(t for t in tools if t.name == "sw_see").inputSchema["properties"]["region"]["anyOf"][0]
    assert region["items"]["type"] == "number" and region["minItems"] == region["maxItems"] == 4
    assert all(t.annotations.readOnlyHint for t in tools)
    result = asyncio.run(vision.mcp.call_tool("sw_see", {"scope": "window"}))
    assert isinstance(result, CallToolResult)
    assert result.structuredContent["title"] == "装配体.SLDASM"
    assert result.content[1].mimeType == "image/png"
    assert base64.b64decode(result.content[1].data) == png.getvalue()


@pytest.mark.parametrize("arguments, expected", [
    ({}, None), ({"expected_title": None}, None), ({"expected_title": "null"}, "null"),
])
def test_mcp_preserves_expected_title(monkeypatch, arguments, expected):
    import asyncio
    from pathlib import Path
    from unittest.mock import Mock

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    worker = Mock(return_value={"meta": {}, "png": ""})
    monkeypatch.setattr(vision, "_worker", worker)
    asyncio.run(vision.mcp.call_tool("sw_see", arguments))
    assert worker.call_args.kwargs["expected_title"] == expected


def test_render_thread_restores_dpi_context_after_failure(monkeypatch):
    import ctypes
    from scripts import sw_live_preview as preview

    calls = []

    def set_dpi(context):
        calls.append(context)
        return 17

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        user32=SimpleNamespace(SetThreadDpiAwarenessContext=set_dpi)), raising=False)
    with pytest.raises(RuntimeError, match="render failed"):
        with preview._physical_pixels():
            assert calls == [-4]
            assert set_dpi.argtypes == [ctypes.c_void_p]
            raise RuntimeError("render failed")
    assert calls == [-4, 17]


def test_cli_saves_only_on_request_and_never_overwrites(tmp_path, monkeypatch):
    import base64
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    def worker(action, **options):
        assert options["process_id"] == 99
        assert options["scope"] == "window"
        return {"meta": {"title": "demo"}, "png": base64.b64encode(b"image").decode()}

    monkeypatch.setattr(vision, "_worker", worker)
    output = tmp_path / "current.png"
    args = ["--output", str(output), "--process-id", "99", "--scope", "window"]
    vision.main(args)
    assert output.read_bytes() == b"image"
    output.write_bytes(b"keep")
    with pytest.raises(SystemExit) as exc:
        vision.main(args)
    assert exc.value.code != 0
    assert output.read_bytes() == b"keep"


def test_cli_and_mcp_reject_invalid_scale_before_capture(monkeypatch):
    import asyncio
    from pathlib import Path
    from mcp.server.fastmcp.exceptions import ToolError

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    monkeypatch.setattr(vision, "_worker", lambda *a, **kw: pytest.fail("unexpected capture"))
    with pytest.raises(ToolError):
        asyncio.run(vision.mcp.call_tool("sw_see", {"scale": 1.5}))
    with pytest.raises(SystemExit):
        vision.main(["--output", "demo.png", "--scale", "0"])
