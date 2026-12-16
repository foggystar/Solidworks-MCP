"""Bounded, temporary native view operations. Model lengths are in metres."""
from contextlib import contextmanager
from hashlib import sha256
from itertools import product
from math import dist, radians
from time import monotonic

from .sw_inspection import component, configuration
from .sw_live_preview import _hwnd, _same_document, get_com_member as read


def matrix(view):
    return tuple(read(read(view, "Transform"), "ArrayData"))


def view_key(model, pid):
    view = read(model, "ActiveView")
    identity = (pid, read(model, "GetTitle"), read(model, "GetPathName"), configuration(model),
                _hwnd(view, "GetViewHWnd"), tuple(round(v, 8) for v in matrix(view)),
                tuple(read(view, "GetVisibleBox")), bool(read(view, "HasPerspective")))
    return sha256(repr(identity).encode()).hexdigest()


def frame_id(key, image, box):
    # Bind picks to the original viewport, even for downsampled or cropped responses.
    digest = sha256(repr((key, image.size, tuple(box))).encode())
    digest.update(image.tobytes())
    return digest.hexdigest()


def ray_from_screen(transform, point, bounds):
    # IModelView.Transform maps metres into view pixels. Invert the orthogonal
    # rotation/scale, then start the ray strictly in front of the bounding box.
    if not transform[12] or len(bounds) != 6:
        raise ValueError("无效的视图变换或模型包围盒")
    x, y = ((point[i] - transform[9+i]) / transform[12] for i in range(2))
    direction = tuple(transform[3*i+2] for i in range(3))
    near = min(sum(p * n for p, n in zip(corner, direction))
               for corner in product(*zip(bounds[:3], bounds[3:])))
    near -= max(0.001, dist(bounds[:3], bounds[3:]) * 0.01)
    origin = tuple(x * transform[3*i] + y * transform[3*i+1] + near * direction[i] for i in range(3))
    return origin, direction


@contextmanager
def temporary_selection(model):
    mgr = read(model, "SelectionManager")
    count = read(mgr, "GetSelectedObjectCount2", -1)
    read(mgr, "SuspendSelectionList")
    try:
        if read(mgr, "GetSelectedObjectCount2", -1):
            raise RuntimeError("无法隔离当前选择集")
        yield mgr
    finally:
        read(mgr, "ResumeSelectionList2", False)
        if read(mgr, "GetSelectedObjectCount2", -1) != count:
            raise RuntimeError("原选择集数量发生变化，请检查界面")


def check_assembly_edit_target(model):
    # In SW2024 the root component can be non-null even when editing the assembly.
    target = read(model, "GetEditTarget")
    if target is None or not _same_document(model, target):
        raise ValueError("请先退出装配体内的零件编辑状态")


def check_active(sw, model):
    if not _same_document(read(sw, "ActiveDoc"), model):
        raise RuntimeError("当前文档已切换")
    if read(model, "GetType") not in (1, 2) or read(model, "GetActiveSketch2") is not None:
        raise ValueError("仅支持不在草图编辑状态的零件和装配体")
    if read(model, "GetType") == 2:
        check_assembly_edit_target(model)


def _check_deadline(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("视图操作已超过等待期限")


def pick(sw, model, pid, token, crop_box, x, y, deadline=None):
    from .sw_live_preview import _capture_model_window

    check_active(sw, model)
    view = read(model, "ActiveView")
    if read(view, "HasPerspective") or read(read(model, "ModelViewManager"), "GetSectionViewData", "") is not None:
        raise ValueError("点选定位仅支持未剖切的正交视图")
    key = view_key(model, pid)
    image = _capture_model_window(sw, model, pid)
    if token != frame_id(key, image, crop_box) or view_key(model, pid) != key:
        raise ValueError("视图、模型或画面已变化，请重新调用 sw_see")
    l, t, r, b = crop_box
    if not (0 <= l < r <= image.width and 0 <= t < b <= image.height and 0 <= x < 1 and 0 <= y < 1):
        raise ValueError("点或区域越界")
    point = (l + x * (r-l), t + y * (b-t))
    assembly = read(model, "GetType") == 2
    bounds = read(model, "GetBox", 0) if assembly else read(model, "GetPartBox", True)
    start, direction = ray_from_screen(matrix(view), point, bounds)
    _check_deadline(deadline)
    with temporary_selection(model) as mgr:
        hit = read(read(model, "Extension"), "SelectByRay", *start, *direction, 0.0, 2, False, 0, 0)
        if not hit or read(mgr, "GetSelectedObjectCount2", -1) != 1:
            return {"hit": False, "reason": "射线未命中实体面；请避开空洞、边界和工具栏"}
        face = read(mgr, "GetSelectedObject6", 1, -1)
        feature = read(face, "GetFeature")
        item = read(mgr, "GetSelectedObjectsComponent4", 1, -1) if assembly else None
        result = dict(hit=True, component=read(item, "Name2") if item is not None else None,
                      feature=read(feature, "Name") if feature is not None else None,
                      feature_type=read(feature, "GetTypeName2") if feature is not None else None)
    check_active(sw, model)
    if view_key(model, pid) != key:
        raise RuntimeError("定位期间视图已改变")
    return result


@contextmanager
def saved_camera(model):
    view = read(model, "ActiveView")
    original = (read(view, "Orientation3"), read(view, "Scale2"), read(view, "Translation3"))

    def restore():
        # Scale2 also rescales the translation in SolidWorks 2024.
        view.Orientation3, view.Scale2, view.Translation3 = original

    try:
        yield view, restore
    finally:
        restore()
        read(model, "GraphicsRedraw2")


@contextmanager
def section(model, plane_name, offset_mm, reverse):
    if not plane_name:
        yield
        return
    from .sw_assembly import iter_feature_tree

    manager = read(model, "ModelViewManager")
    if read(manager, "GetSectionViewData", "") is not None:
        raise ValueError("已有剖视，请先退出以免覆盖")
    plane = next((f for f, _ in iter_feature_tree(model, False)
                  if read(f, "GetTypeName2") == "RefPlane" and read(f, "Name") == plane_name), None)
    if plane is None:
        raise ValueError("请使用特征树中的准确基准面名称")
    settings = read(manager, "CreateSectionViewData")
    settings.FirstPlane = read(plane, "GetSpecificFeature2")
    settings.FirstOffset = offset_mm / 1000.0
    settings.FirstReverseDirection = reverse
    settings.ShowSectionCap = True
    settings.Redraw = True
    if not read(manager, "CreateSectionView", settings):
        raise RuntimeError("SolidWorks 未能创建剖视")
    try:
        yield
    finally:
        if not read(manager, "RemoveSectionView"):
            raise RuntimeError("未能移除临时剖视，请检查当前视图")


def render_views(sw, model, pid, names, yaw=0, pitch=0, focus=None, plane=None,
                 offset_mm=0, reverse=False, scale=1, deadline=None):
    from .sw_connect import create_empty_dispatch_variant
    from .sw_live_preview import _capture_model_window
    from .sw_review import STANDARD_VIEWS
    from .sw_vision import pack_image
    from PIL import Image

    check_active(sw, model)
    if not names or len(names) > 6 or any(n not in (*STANDARD_VIEWS, "current") for n in names):
        raise ValueError("需要一至六个标准视图或 current")
    item = component(model, focus) if focus else None
    key = view_key(model, pid)
    frames = []
    _check_deadline(deadline)
    with saved_camera(model) as (view, restore), section(model, plane, offset_mm, reverse):
        for name in names:
            check_active(sw, model)
            _check_deadline(deadline)
            if name == "current":
                restore()
            else:
                read(model, "ShowNamedView2", "", STANDARD_VIEWS[name])
            if yaw or pitch:
                read(view, "RotateAboutCenter", radians(pitch), radians(yaw))
            if item is not None:
                with temporary_selection(model):
                    if not read(item, "Select4", False, create_empty_dispatch_variant(), False):
                        raise RuntimeError("组件无法选中")
                    read(model, "ViewZoomToSelection")
            elif name != "current":
                read(model, "ViewZoomtofit2")
            read(model, "GraphicsRedraw2")
            image = _capture_model_window(sw, model, pid)
            meta = dict(view=name, source_size=image.size, focus=focus, plane=plane)
            if scale < 1:
                image = image.resize(tuple(max(1, round(n * scale)) for n in image.size), Image.Resampling.LANCZOS)
            frames.append(pack_image(meta, image, (4 * 1024 * 1024) // len(names)))
    check_active(sw, model)
    if view_key(model, pid) != key:
        raise RuntimeError("相机恢复校验失败，请检查活动视图")
    return dict(frames=frames, restored=True)
