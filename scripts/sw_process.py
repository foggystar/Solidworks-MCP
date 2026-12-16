"""@brief 只读枚举 SolidWorks PID 与可识别版本；无需新增依赖或守护进程。"""
import ctypes
from ctypes import wintypes
import os


def _process_info(pid, *, image=False):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if image:
            kernel.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            return buffer.value
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            raise ctypes.WinError(ctypes.get_last_error())
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def process_created(pid):
    """Windows creation FILETIME. A recycled numeric PID must never inherit a session."""
    return _process_info(pid)


def process_image(pid):
    return _process_info(pid, image=True)


def solidworks_processes():
    """@brief 返回 PID→年份；枚举失败返回 None，避免猜测进程所有权。"""
    if os.name != "nt":
        return None

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = api.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return None
    result = {}
    entry = Entry()
    entry.dwSize = ctypes.sizeof(Entry)
    try:
        valid = api.Process32FirstW(snapshot, ctypes.byref(entry))
        if not valid:
            return None
        while valid:
            if entry.name.casefold() == "sldworks.exe":
                year = None
                try:
                    import win32api
                    version = win32api.GetFileVersionInfo(process_image(entry.pid), "\\")
                    major = version["FileVersionMS"] >> 16
                    year = major if 2000 <= major <= 2035 else major + 1992 if 18 <= major <= 43 else None
                except Exception:
                    pass
                result[int(entry.pid)] = year
            valid = api.Process32NextW(snapshot, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            return None  # A partial snapshot cannot establish that a target is unique.
    finally:
        api.CloseHandle(snapshot)
    return result
