"""Offline coverage, never launch CAD or install COM dependencies."""
import sys
from types import SimpleNamespace as Obj

import pytest


@pytest.fixture(autouse=True)
def offline_com(monkeypatch, sw_connect):
    monkeypatch.setitem(sys.modules, "scripts.sw_connect", sw_connect)


def test_dialogs_own_process_no_edits(monkeypatch):
    from scripts import sw_vision as vision

    monkeypatch.setattr(vision, "solidworks_processes", lambda: {12: 2024})
    gui = Obj(EnumWindows=lambda cb, arg: [cb(i, arg) for i in (1, 2)],
              EnumChildWindows=lambda hwnd, cb, arg: [cb(i, arg) for i in (3, 4, 5)],
              GetClassName=lambda hwnd: {1: "#32770", 2: "#32770", 3: "Static", 4: "Edit", 5: "Button"}[hwnd],
              GetWindowText=lambda hwnd: {1: "SOLIDWORKS", 3: "配合冲突", 5: "取消"}[hwnd],
              IsWindowVisible=lambda hwnd: True, IsWindowEnabled=lambda hwnd: hwnd != 9,
              GetWindow=lambda hwnd, flag: 9)
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    monkeypatch.setattr(vision, "_control_text", gui.GetWindowText)
    monkeypatch.setitem(sys.modules, "win32process", Obj(GetWindowThreadProcessId=lambda h: (7, 22 if h == 2 else 12)))
    result = vision.dialogs(12)
    assert len(result) == 1
    assert result[0]["blocking"] and result[0]["category"] == "mate"
    assert result[0]["messages"] == ["配合冲突"]
    assert result[0]["buttons"] == ["取消"]


def test_snapshot_refuses_edits_during_capture(monkeypatch):
    from scripts import sw_vision as vision, sw_camera, sw_inspection
    from PIL import Image

    stamps = iter([1, 2])
    model = Obj(GetUpdateStamp=lambda: next(stamps))
    monkeypatch.setattr(vision, "active_document", lambda *args: (object(), model, 3, "part"))
    monkeypatch.setattr(sw_camera, "view_key", lambda *args: "same")
    monkeypatch.setattr(sw_inspection, "audit", lambda *args: {})
    monkeypatch.setattr(vision, "capture", lambda *args: ({"view_key": "same"}, Image.new("RGB", (10, 10))))
    with pytest.raises(RuntimeError, match="模型"):
        vision._request({"action": "snapshot", "options": {"process_id": 3, "expected_title": "part"}})


def test_control_timeout_preserves_restoration_path(monkeypatch):
    import asyncio
    import threading
    from pathlib import Path
    from mcp.server.fastmcp.exceptions import ToolError
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    done = threading.Event()
    def slow_run(*args, **kwargs):
        if kwargs["timeout"] == 10:
            return Obj(returncode=0, stdout='{"dialogs":[]}')
        assert kwargs["timeout"] is None
        done.wait(1)
        return Obj(returncode=0, stdout="{}")

    monkeypatch.setattr(vision.subprocess, "run", slow_run)
    async def check():
        try:
            with pytest.raises(ToolError, match="恢复"):
                await vision._control("views", timeout=0.08)
            assert vision._slot.locked()
            assert await vision.sw_dialogs() == {"dialogs": []}
        finally:
            done.set()
    asyncio.run(check())
    assert not vision._slot.locked()


def test_modeling_prompt_exposes_skill_without_user_profile(monkeypatch):
    import asyncio
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import vision

    prompt = asyncio.run(vision.mcp.get_prompt("solidworks_parametric_review", {}))
    text = prompt.messages[0].content.text
    for phrase in ("sw_parametric_audit", "pending_checks", "sw_compare", "MMGS", "ForceRebuild3"):
        assert phrase in text


def test_fully_defined_by_fix_does_not_pass_or_claim_delivery():
    from scripts.sw_inspection import audit_model
    sketch = Obj(GetConstrainedStatus=3, RelationManager=Obj(GetRelations=lambda mode: [Obj(GetRelationType=17)]))
    feature = Obj(Name="MainProfile", GetTypeName2="ProfileFeature", GetSpecificFeature2=sketch)
    rows = ['"wall"=2mm', '"D1@Base"="wall"']
    model = Obj(GetTitle="part", GetUserPreferenceIntegerValue=lambda key: 5, Extension=Obj(NeedsRebuild2=0),
                GetEquationMgr=Obj(GetCount=2, Equation=rows.__getitem__, GlobalVariable=lambda i: not i,
                                   Disabled=lambda i: False))
    report = audit_model(model, [(feature, 0)], lambda f: {"health_status": "healthy"})
    assert report["status"] == "review"
    assert report["sketches"][0]["fix_count"] == 1
    assert report["delivery_verified"] is False
    assert "force_rebuild" in report["pending_checks"]


def test_camera_restored_even_if_render_fails(monkeypatch):
    from scripts import sw_camera
    class Camera:
        Orientation3 = "original"
        Translation3 = "offset"
        zoom = 2

        @property
        def Scale2(self):
            return self.zoom

        @Scale2.setter
        def Scale2(self, zoom):
            self.zoom = zoom
            self.Translation3 = "rescaled"

    view = Camera()
    model = Obj(ActiveView=view, GraphicsRedraw2=lambda: None)
    with pytest.raises(RuntimeError, match="capture failed"):
        with sw_camera.saved_camera(model):
            view.Scale2 = 5
            view.Orientation3 = "new"
            view.Translation3 = "shifted"
            raise RuntimeError("capture failed")
    assert (view.Orientation3, view.Translation3, view.Scale2) == ("original", "offset", 2)


def test_pick_uses_current_pixels_and_restores_selection_on_miss():
    from scripts.sw_camera import ray_from_screen, temporary_selection
    matrix = [1, 0, 0, 0, -1, 0, 0, 0, -1, 500, 300, 0, 1000, 0, 0, 0]
    start, direction = ray_from_screen(matrix, (750, 200), (-1, -1, -1, 1, 1, 1))
    assert direction == (0, 0, -1)
    assert start[0] == pytest.approx(0.25) and start[1] == pytest.approx(0.1) and start[2] > 1
    calls = []
    mgr = Obj(SuspendSelectionList=lambda: calls.append("suspend"),
              ResumeSelectionList2=lambda append: calls.append(append), GetSelectedObjectCount2=lambda mark: 0)
    with pytest.raises(ValueError):
        with temporary_selection(Obj(SelectionManager=mgr)):
            raise ValueError("miss")
    assert calls == ["suspend", False]


def test_compare_native_and_visual_evidence_requires_same_camera():
    import base64
    import io
    from PIL import Image
    from scripts.sw_compare import compare

    def frame(name, color):
        image = Image.new("RGB", (100, 50))
        image.paste(color, (25, 0, 75, 25))
        raw = io.BytesIO()
        image.save(raw, "PNG")
        return {"meta": {"view_key": "abc", "size": [100, 50]}, "png": base64.b64encode(raw.getvalue()).decode(),
                "audit": {"features": [{"name": name, "type": "Boss", "health": "healthy"}],
                          "equations": [], "sketches": [], "needs_rebuild": 0}}
    first, second = frame("Old", "black"), frame("New", "white")
    diff = compare(first, second, ["New"], ["Old"])
    assert diff["meta"]["changed_fraction"] == 0.25
    assert diff["meta"]["changed_region"] == [0.25, 0, 0.75, 0.5]
    assert diff["meta"]["added"] == ["New"] and not diff["meta"]["unmet"]
    assert compare(first, first, ["New"], [])["meta"]["unmet"]
    smaller = io.BytesIO()
    Image.new("RGB", (80, 40)).save(smaller, "PNG")
    second["png"] = base64.b64encode(smaller.getvalue()).decode()
    result = compare(first, second, [], [])
    assert result["meta"]["resampled"] and result["meta"]["added"] == ["New"]
    second["meta"]["view_key"] = "changed"
    with pytest.raises(ValueError, match="视角"):
        compare(first, second, [], [])


def test_audit_flags_sketch_rebuild_and_unused_parameters():
    from scripts.sw_inspection import audit_model
    features = [Obj(Name="草图1", GetTypeName2="ProfileFeature",
                    GetSpecificFeature2=Obj(GetConstrainedStatus=2, RelationManager=Obj(GetRelations=lambda mode: []))),
                Obj(Name="Outer wall", GetTypeName2="Boss")]
    rows = ['"wall"=2mm', '"orphan"=5mm', '"D1@Outer wall"="wall"']
    model = Obj(GetTitle="demo", GetType=1, GetUnits=(0,), Extension=Obj(NeedsRebuild2=1),
                GetEquationMgr=Obj(GetCount=3, Equation=rows.__getitem__, GlobalVariable=lambda i: i < 2,
                                   Disabled=lambda i: False))
    result = audit_model(model, [(f, 0) for f in features],
                         lambda f: dict(health_status="warning" if f.Name == "Outer wall" else "healthy"))
    assert result["sketches"][0]["state"] == "under"
    assert result["unused_globals"] == ["orphan"]
    assert result["default_names"] == ["草图1"]
    assert result["needs_rebuild"] == 1 and result["status"] == "review"
    assert result["feature_issues"][0]["name"] == "Outer wall"


def test_current_frames_start_from_original_camera_after_named_and_repeated_views(monkeypatch):
    from PIL import Image
    from scripts import sw_camera, sw_live_preview

    class Camera:
        Orientation3 = "original"
        Scale2 = 2
        Translation3 = "offset"

        def RotateAboutCenter(self, pitch, yaw):
            self.Orientation3 += "+rotation"

    view = Camera()
    captures = []

    def show_named(name, view_id):
        view.Orientation3 = "front"

    def zoom_to_fit():
        view.Scale2, view.Translation3 = 5, "center"

    def state(model, pid):
        return view.Orientation3, view.Scale2, view.Translation3

    def capture(sw, model, pid):
        captures.append(state(model, pid))
        return Image.new("RGB", (8, 8))

    model = Obj(ActiveView=view, GraphicsRedraw2=lambda: None,
                ShowNamedView2=show_named, ViewZoomtofit2=zoom_to_fit)
    monkeypatch.setitem(sys.modules, "scripts.sw_review", Obj(STANDARD_VIEWS={"front": 1}))
    monkeypatch.setattr(sw_camera, "check_active", lambda sw, model: None)
    monkeypatch.setattr(sw_camera, "view_key", state)
    monkeypatch.setattr(sw_live_preview, "_capture_model_window", capture)
    sw_camera.render_views(None, model, 1, ["front", "current", "current"], yaw=15)
    assert captures == [("front+rotation", 5, "center"),
                        ("original+rotation", 2, "offset"),
                        ("original+rotation", 2, "offset")]
    assert state(model, 1) == ("original", 2, "offset")
