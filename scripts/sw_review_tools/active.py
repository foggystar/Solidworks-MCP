"""Bounded discovery and highlighting of active-model features."""
from time import monotonic, sleep

from ..sw_camera import check_active, temporary_selection, _check_deadline
from ..sw_inspection import configuration
from ..sw_live_preview import get_com_member as read
from .native import dependencies, find_feature, kind, mate_info, sketch_info


def show(sw, model, pid, feature, seconds, deadline):
    import win32con
    import win32gui
    import win32process
    from ..sw_live_preview import _hwnd
    from ..sw_vision import capture, pack_image

    check_active(sw, model)
    _check_deadline(deadline)
    title = read(model, "GetTitle")
    hwnd = _hwnd(read(sw, "Frame"), "GetHWnd")
    if win32process.GetWindowThreadProcessId(hwnd)[1] != pid or not win32gui.IsWindowVisible(hwnd):
        raise RuntimeError("未找到目标进程的可见主窗口")
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except (OSError, win32gui.error):
        pass
    check_active(sw, model)
    with temporary_selection(model) as mgr:
        if not read(feature, "Select2", False, 0):
            raise RuntimeError("无法高亮特征")
        read(model, "GraphicsRedraw2")
        finish = monotonic() + seconds
        while True:
            _check_deadline(deadline)
            check_active(sw, model)
            if read(mgr, "GetSelectedObjectCount2", -1) != 1:
                raise RuntimeError("选择发生变化，停止展示")
            if monotonic() >= finish:
                break
            sleep(min(.1, max(0, finish - monotonic())))
        meta, image = capture(pid, title, scope="window")
    read(model, "GraphicsRedraw2")
    meta.update(name=read(feature, "Name"), type=kind(feature), selection_restored=True,
                foreground=win32gui.GetForegroundWindow() == hwnd)
    return pack_image(meta, image)


def run_active(sw, model, pid, action, **options):
    check_active(sw, model)
    config, stamp = configuration(model), read(model, "GetUpdateStamp")
    if action == "mate":
        result = mate_info(model, **options)
    else:
        feature = find_feature(model, options.pop("feature_name"))
        if action == "show":
            result = show(sw, model, pid, feature, **options)
        elif action == "sketch":
            result = sketch_info(feature)
        else:
            result = dependencies(model, feature)
    check_active(sw, model)
    if config != configuration(model) or stamp != read(model, "GetUpdateStamp"):
        raise RuntimeError("读取期间模型或配置已改变，请重试")
    result.get("meta", result).update(configuration=config, title=read(model, "GetTitle"))
    return result
