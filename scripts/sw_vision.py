"""Inspect a running SolidWorks session and dispatch explicit desktop controls."""
from __future__ import annotations

from .sw_process import solidworks_processes


def windows():
    """List visible SolidWorks top-level windows, including minimized ones."""
    import win32gui
    import win32process

    processes = solidworks_processes()
    if processes is None:
        raise RuntimeError("无法枚举 SolidWorks 进程")
    found = []

    def visit(hwnd, _):
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid in processes and win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if title:
                found.append(dict(process_id=pid, year=processes[pid], window_title=title,
                                  minimized=bool(win32gui.IsIconic(hwnd))))
        return True

    win32gui.EnumWindows(visit, None)
    return found


def _control_text(hwnd):
    # GetWindowText does not retrieve arbitrary cross-process control text.
    import ctypes
    from ctypes import wintypes

    buf = ctypes.create_unicode_buffer(1024)
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR,
                     wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    if send(hwnd, 0x000D, len(buf), buf, 2, 100, None):  # WM_GETTEXT, SMTO_ABORTIFHUNG
        return buf.value.strip()
    return ""


def dialogs(process_id=None):
    """No COM calls: modal dialogs can block the automation server."""
    import win32gui as gui
    import win32process

    processes = solidworks_processes()
    if processes is None or (process_id is not None and process_id not in processes):
        raise ValueError("无法确认 SolidWorks 进程")
    found = []

    def pid_of(hwnd):
        return win32process.GetWindowThreadProcessId(hwnd)[1]

    def visit(hwnd, _):
        pid = pid_of(hwnd)
        if pid not in processes or process_id not in (None, pid) or not gui.IsWindowVisible(hwnd):
            return True
        owner = gui.GetWindow(hwnd, 4)  # GW_OWNER
        blocking = bool(owner and pid_of(owner) == pid and not gui.IsWindowEnabled(owner))
        if gui.GetClassName(hwnd) != "#32770" and not blocking:
            return True
        title = gui.GetWindowText(hwnd)
        messages, buttons = [], []

        def inspect(child, _):
            if pid_of(child) == pid and gui.IsWindowVisible(child) and len(messages) + len(buttons) < 32:
                kind = gui.GetClassName(child).lower()
                if kind in ("static", "button"):
                    text = _control_text(child)
                    if text:
                        (buttons if kind == "button" else messages).append(text)
            return True

        gui.EnumChildWindows(hwnd, inspect, None)
        content = " ".join([title, *messages]).casefold()
        categories = {"mate": ("配合", "mate conflict", "mate error"), "rebuild": ("重建", "重构", "rebuild"),
                      "reference": ("找不到文件", "引用", "missing reference", "cannot locate"),
                      "error": ("错误", "失败", "error", "failed")}
        category = next((key for key, words in categories.items() if any(w in content for w in words)), "other")
        found.append(dict(process_id=pid, title=title, blocking=blocking, category=category,
                          messages=messages, buttons=buttons))
        return True

    gui.EnumWindows(visit, None)
    return found


def _attach(pid, *, passive=False):
    import pythoncom
    from win32com.client import Dispatch

    table = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    for entry in table:
        try:
            name = entry.GetDisplayName(context, None)
        except pythoncom.com_error:
            continue
        if name in (f"SolidWorks_PID_{pid}", f"!SolidWorks_PID_{pid}"):
            # Wrap a running IDispatch only. Dispatch with a ProgID could launch CAD.
            return Dispatch(table.GetObject(entry).QueryInterface(pythoncom.IID_IDispatch))
    from .sw_connect import attach_existing_by_pid
    return attach_existing_by_pid(pid, passive=passive)


def active_document(process_id=None, expected_title=None):
    from .sw_live_preview import get_com_member
    processes = solidworks_processes()
    if not processes:
        raise RuntimeError("未发现可用的 SolidWorks 进程")
    if process_id is None:
        if len(processes) != 1:
            raise ValueError("存在多个实例，请先用 sw_windows 查询并指定 process_id")
        process_id = next(iter(processes))
    if process_id not in processes:
        raise ValueError("process_id 不属于正在运行的 SolidWorks")
    sw = _attach(process_id)
    if int(get_com_member(sw, "GetProcessID")) != process_id:
        raise RuntimeError("SolidWorks PID 不匹配")
    model = get_com_member(sw, "ActiveDoc")
    if model is None:
        raise RuntimeError("该实例没有活动文档，请先打开目标文档")
    title = get_com_member(model, "GetTitle")
    if expected_title is not None and title != expected_title:
        raise ValueError("活动文档标题与 expected_title 不符，已取消截图")
    return sw, model, process_id, title


def capture(process_id=None, expected_title=None, scope="viewport", region=None, scale=1.0):
    """Crop using normalized coordinates in the original frame before downsampling."""
    from PIL import Image
    from .sw_live_preview import _capture_model_window, get_com_member

    if not 0 < scale <= 1:
        raise ValueError("scale 必须大于 0 且不超过 1")
    if region is not None:
        x0, y0, x1, y1 = region
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError("区域必须满足 0 ≤ left < right ≤ 1 且 0 ≤ top < bottom ≤ 1")
    sw, model, process_id, title = active_document(process_id, expected_title)
    from .sw_camera import view_key, frame_id

    key = None
    if scope == "viewport" and get_com_member(model, "GetType", default=None) in (1, 2):
        key = view_key(model, process_id)
    image = _capture_model_window(sw, model, process_id, scope=scope)
    if get_com_member(model, "GetTitle") != title:
        raise RuntimeError("截图期间文档标题发生变化")
    w, h = image.size
    box = (0, 0, w, h)
    extra = {}
    if region is not None:
        box = (round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("截图区域不足一个像素")
    if key:
        if view_key(model, process_id) != key:
            raise RuntimeError("捕获期间视图已改变，请重试")
        extra = dict(view_key=key, frame_id=frame_id(key, image, box))
    if region is not None:
        image = image.crop(box)
    if scale < 1:
        target = tuple(max(1, round(side * scale)) for side in image.size)
        image = image.resize(target, Image.Resampling.LANCZOS)
    return dict(process_id=process_id, title=title, scope=scope, source_size=(w, h),
                crop_box=box, size=image.size, **extra), image


def pack_image(meta, image, limit=4 * 1024 * 1024):
    import base64
    from .sw_live_preview import encode_frame

    png, size = encode_frame(image, limit)
    meta.update(size=size, auto_scaled=size != image.size)
    return {"meta": meta, "png": base64.b64encode(png).decode("ascii")}


def _request(request):
    if request["action"] == "windows":
        return {"windows": windows()}
    if request["action"] == "dialogs":
        return {"dialogs": dialogs(**request["options"])}
    action, options = request["action"], request["options"].copy()
    if action == "probe":
        from .sw_connect import get_com_member as read
        sw = _attach(options["process_id"], passive=True)
        return dict(process_id=int(read(sw, "GetProcessID")), revision=str(read(sw, "RevisionNumber")))
    if action == "capture":
        return pack_image(*capture(**options))
    if action in ("project", "compare_models"):
        from .sw_live_preview import get_com_member
        from .sw_review_tools.files import run_files
        pid = options.pop("process_id")
        if pid not in (solidworks_processes() or {}) or dialogs(pid):
            raise RuntimeError("请核对进程并先处理 SolidWorks 弹窗")
        sw = _attach(pid)
        if get_com_member(sw, "GetProcessID") != pid:
            raise RuntimeError("SolidWorks PID 不匹配")
        return run_files(sw, action, **options)
    from .sw_camera import pick, render_views, view_key
    from .sw_inspection import audit

    sw, model, pid, title = active_document(options.pop("process_id"), options.pop("expected_title"))
    if action in ("show", "mate", "dependencies", "sketch"):
        from .sw_review_tools.active import run_active
        from .sw_review_tools.native import native_reads
        if action == "show":
            return run_active(sw, model, pid, action, **options)
        with native_reads(sw):
            return run_active(sw, model, pid, action, **options)
    if action == "pick":
        return pick(sw, model, pid, **options)
    if action == "views":
        return render_views(sw, model, pid, **options)
    if action == "audit":
        return audit(sw, model, **options)
    if action == "snapshot":
        from .sw_live_preview import get_com_member

        stamp = get_com_member(model, "GetUpdateStamp")
        key = view_key(model, pid)
        report = audit(sw, model)
        frame = pack_image(*capture(pid, title))
        if stamp != get_com_member(model, "GetUpdateStamp"):
            raise RuntimeError("记录期间模型已经修改，请重新采集")
        if frame["meta"].get("view_key") != key:
            raise RuntimeError("记录期间文档或视角已改变")
        return {**frame, "audit": report}
    raise ValueError("未知操作")


if __name__ == "__main__":
    import json
    import os
    import sys
    from contextlib import redirect_stdout

    os.environ["SW_AUTO_INSTALL_DEPENDENCIES"] = "off"
    try:
        with redirect_stdout(sys.stderr):
            result = _request(json.load(sys.stdin))
    except Exception as exc:
        result = {"error": str(exc) or type(exc).__name__}
    print(json.dumps(result))
