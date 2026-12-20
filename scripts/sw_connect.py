"""
SolidWorks 连接工具
提供连接到 SolidWorks 实例的各种方法
"""
import glob
import os
import subprocess
import tempfile
import time
from pathlib import Path
try:
    from .sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings
except ImportError:
    from sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings

try:
    from .sw_preflight import ensure_solidworks_installed, import_com_dependencies
except ImportError:
    from sw_preflight import ensure_solidworks_installed, import_com_dependencies

pythoncom, win32com_client, VARIANT = import_com_dependencies()
try:
    from .sw_process import process_created, process_image, solidworks_processes
except ImportError:
    from sw_process import process_created, process_image, solidworks_processes


DOC_TYPE_MAP = {
    "part": 1,
    "prt": 1,
    "sldprt": 1,
    "assembly": 2,
    "asm": 2,
    "sldasm": 2,
    "drawing": 3,
    "drw": 3,
    "slddrw": 3,
}

DOC_TYPE_LABELS = {
    "part": "零件",
    "assembly": "装配体",
    "drawing": "工程图",
}

DEFAULT_TEMPLATE_PREFS = {
    "part": 8,       # swUserPreferenceStringValue_e.swDefaultTemplatePart
    "assembly": 9,   # swUserPreferenceStringValue_e.swDefaultTemplateAssembly
    "drawing": 10,   # swUserPreferenceStringValue_e.swDefaultTemplateDrawing
}

SW_ALWAYS_USE_DEFAULT_TEMPLATES = 111


class SolidWorksConnectionError(RuntimeError):
    """带阶段和错误码的 SolidWorks 连接错误。"""

    def __init__(self, code, stage, message):
        self.code = code
        self.stage = stage
        super().__init__(f"[{code}] {stage}: {message}")


class _LaunchGuard:
    """跨进程启动互斥；Windows 使用命名 Mutex，其它平台使用独占锁文件。"""

    def __init__(self, name="CADStudio.SolidWorks.Launch"):
        self.name = name
        self.handle = None
        self.path = Path(tempfile.gettempdir()) / "cad-studio-solidworks-launch.lock"
        self._owns_file = False

    def __enter__(self):
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            from ctypes import wintypes
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self.handle = kernel32.CreateMutexW(None, False, self.name)
            if not self.handle:
                raise SolidWorksConnectionError("SW_MUTEX", "locking", "无法创建 SolidWorks 启动互斥锁")
            wait_result = kernel32.WaitForSingleObject(self.handle, 15000)
            if wait_result not in (0, 0x80):
                kernel32.CloseHandle(self.handle)
                self.handle = None
                raise SolidWorksConnectionError("SW_MUTEX_TIMEOUT", "locking", "等待其它启动任务超时")
            return self

        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            self._owns_file = True
        except FileExistsError as exc:
            try:
                stale_pid = int(self.path.read_text(encoding="ascii").strip())
                os.kill(stale_pid, 0)
            except (ProcessLookupError, ValueError):
                self.path.unlink(missing_ok=True)
                return self.__enter__()
            raise SolidWorksConnectionError("SW_MUTEX_BUSY", "locking", "已有 SolidWorks 启动任务") from exc
        return self

    def __exit__(self, *_):
        if os.name == "nt" and self.handle:
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(self.handle)
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None
        elif self._owns_file:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._owns_file = False


_MEMBER_UNSET = object()
_DISPATCH_TYPES = (win32com_client.dynamic.CDispatch, win32com_client.DispatchBaseClass)


def get_com_member(obj, attr_name, *args, default=_MEMBER_UNSET):
    """
    兼容 pywin32 中“同一成员在不同环境下可能是属性也可能是方法”的情况。

    参数:
        obj: COM 对象
        attr_name: 成员名称
        *args: 当成员可调用时传入的参数
        default: 当成员不存在时返回的值；未提供则按旧行为抛出 AttributeError

    返回:
        成员值或调用结果；成员缺失且提供了 default 时返回 default
    """
    try:
        member = getattr(obj, attr_name)
    except AttributeError:
        if default is not _MEMBER_UNSET:
            return default
        raise
    if args:
        return member(*args)
    # A COM object returned by a property can itself be callable. Calling it
    # would issue a second RPC to DISPID_VALUE, not invoke the original member.
    if isinstance(member, _DISPATCH_TYPES):
        return member
    try:
        return member() if callable(member) else member
    except Exception as exc:
        message = str(exc)
        if "-2147352573" in message or "找不到成员" in message or "Member not found" in message:
            return member
        raise


def safe_get_com_member(obj, attr_name, *args):
    """
    读取 COM 成员，兼容 pywin32 中伪可调用属性。

    保留该别名便于其它模块表达“安全读取”的意图；核心逻辑统一在 get_com_member。
    """
    return get_com_member(obj, attr_name, *args)


def create_empty_dispatch_variant():
    """创建可传给 COM 接口的空 Dispatch 参数。"""
    return VARIANT(pythoncom.VT_DISPATCH, None)


def normalize_doc_type(doc_type):
    """
    规范化文档类型名称。

    参数:
        doc_type: "part"、"assembly"、"drawing" 或常见缩写/扩展名

    返回:
        (name, enum_value) 元组
    """
    key = str(doc_type).strip().lower().lstrip(".")
    enum_value = DOC_TYPE_MAP.get(key)
    if enum_value is None:
        raise ValueError(f"未知文档类型: {doc_type}")

    name_map = {1: "part", 2: "assembly", 3: "drawing"}
    return name_map[enum_value], enum_value


def _expand_path(file_path):
    """展开用户目录和环境变量，并返回绝对路径。"""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(file_path)))


def _ensure_parent_dir(file_path):
    """确保输出文件的父目录存在。"""
    parent = os.path.dirname(_expand_path(file_path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def _prog_id_for_version(version):
    """返回 SolidWorks 年份对应的 ProgID。"""
    if version is None:
        return "SldWorks.Application"
    try:
        year = int(version)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"SolidWorks 版本必须是年份，例如 2024: {version}") from exc
    if year < 2010 or year > 2035:
        raise ValueError(f"不支持的 SolidWorks 版本年份: {year}")
    return f"SldWorks.Application.{(year - 2000) + 8}"


def _read_active_document(sw):
    """读取活动文档，兼容 COM 属性/方法差异。"""
    try:
        return get_com_member(sw, "ActiveDoc", default=None)
    except Exception:
        return None


def _wait_until_ready(sw, timeout_seconds):
    """等待 COM 服务器可读，避免固定 sleep 导致 UI 假死。"""
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    last_error = None
    while time.monotonic() < deadline:
        try:
            get_com_member(sw, "RevisionNumber")
            return
        except Exception as exc:
            last_error = exc
            time.sleep(0.1)
    raise SolidWorksConnectionError(
        "SW_START_TIMEOUT", "ready", f"SolidWorks 启动超时（{timeout_seconds:.1f}s）: {last_error or 'COM 未就绪'}"
    )


def close_owned_solidworks(sw, started_by_cad_studio, expected_pid=None):
    """只退出由当前自动化会话启动的 SolidWorks 实例。"""
    if not started_by_cad_studio:
        return False
    if expected_pid is not None:
        try:
            if int(get_com_member(sw, "GetProcessID")) != int(expected_pid):
                return False
        except Exception:
            return False
    for member_name in ("ExitApp", "Quit"):
        try:
            member = getattr(sw, member_name)
            member() if callable(member) else None
            return True
        except Exception:
            continue
    return False


def _attach_existing_with_pid_check(before, requested_version):
    """仅用于明确启用的构造器附着回退，不取得未知进程的退出所有权。"""
    if not before or any(year is None for year in before.values()):
        raise SolidWorksConnectionError("SW_FALLBACK_IDENTITY_UNKNOWN", "attach", "既有实例版本不明，拒绝附着回退")
    candidates = {pid: year for pid, year in before.items()
                  if requested_version is None or year == int(requested_version)}
    if len(candidates) != 1:
        raise SolidWorksConnectionError("SW_FALLBACK_AMBIGUOUS", "attach", "目标版本实例不唯一，拒绝附着回退")
    expected_pid, expected_year = next(iter(candidates.items()))
    candidate = win32com_client.Dispatch(_prog_id_for_version(expected_year))
    actual_pid = int(get_com_member(candidate, "GetProcessID"))
    if actual_pid != expected_pid:
        raise SolidWorksConnectionError("SW_FALLBACK_PID_MISMATCH", "attach", "构造器未返回目标既有实例；停止操作且不退出身份不符的进程，请检查实例清单")
    if get_sw_version(candidate)["year"] != expected_year:
        raise SolidWorksConnectionError("SW_FALLBACK_VERSION_MISMATCH", "attach", "附着实例版本不符，停止操作")
    after = solidworks_processes()
    if after != before:
        raise SolidWorksConnectionError("SW_FALLBACK_PROCESS_CHANGED", "attach", "附着前后CAD实例清单变化，停止操作")
    return candidate


def _pid_object(pid):
    table = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    for entry in table:
        try:
            name = entry.GetDisplayName(context, None)
        except pythoncom.com_error:
            continue
        if name in (f"SolidWorks_PID_{pid}", f"!SolidWorks_PID_{pid}"):
            return win32com_client.Dispatch(table.GetObject(entry).QueryInterface(pythoncom.IID_IDispatch))
    return None


def _resolve_existing(before, pid, allow_dispatch):
    year = (before or {}).get(pid)
    if year is None:
        raise SolidWorksConnectionError("SW_FALLBACK_IDENTITY_UNKNOWN", "attach",
                                        f"无法确认目标 PID {pid} 的运行状态或版本")
    app = _pid_object(pid)
    method = "pid_rot"
    if app is None:
        for progid in (_prog_id_for_version(year), _prog_id_for_version(None)):
            try:
                app = win32com_client.GetActiveObject(progid)
                method = "active_object"
                break
            except pythoncom.com_error as exc:
                if exc.hresult != -2147221021:  # MK_E_UNAVAILABLE only
                    raise
        if app is None:
            if allow_dispatch:
                return _attach_existing_with_pid_check(before, year), "guarded_dispatch"
            raise SolidWorksConnectionError(
                "SW_INSTANCE_NOT_READY", "attach",
                f"ROT 和活动对象均未找到 PID {pid}。请检查桌面会话与权限，"
                "或用 solidworks_connect(mode=auto, process_id=目标PID) 尝试受控回退。")
    if int(get_com_member(app, "GetProcessID")) != pid or get_sw_version(app)["year"] != year:
        raise SolidWorksConnectionError("SW_ACTIVE_OBJECT_MISMATCH", "attach",
                                        "活动对象与目标 PID 或版本不符，已停止操作")
    return app, method


def attach_existing_by_pid(pid, *, passive=False):
    """Unbound legacy readers only allow constructor fallback with explicit opt-in."""
    with _LaunchGuard():
        allow = not passive and os.environ.get("SW_ATTACH_EXISTING_DISPATCH") == "1"
        return _resolve_existing(solidworks_processes(), pid, allow)[0]


def select_process(before, mode, version=None, process_id=None):
    """None means a new activation is allowed. Never guess across existing instances."""
    if mode not in ("auto", "existing", "isolated"):
        raise ValueError("Invalid connection mode")
    if before is None:
        raise SolidWorksConnectionError("SW_PROCESS_STATE_UNAVAILABLE", "attach", "无法读取 CAD 进程清单")
    if mode == "isolated":
        if process_id is not None:
            raise ValueError("isolated 不能指定既有 PID")
        return None
    if process_id is not None:
        if before.get(process_id) is None:
            raise SolidWorksConnectionError("SW_PID_UNAVAILABLE", "attach", f"目标 PID {process_id} 不可用")
        if version is not None and before[process_id] != version:
            raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "attach", "目标 PID 与指定版本不符")
        return process_id
    if None in before.values():
        raise SolidWorksConnectionError("SW_FALLBACK_IDENTITY_UNKNOWN", "attach", "存在版本未知的进程，请指定可核验 PID")
    matches = [pid for pid, year in before.items() if version is None or year == version]
    if len(matches) > 1:
        raise SolidWorksConnectionError("SW_AMBIGUOUS_INSTANCE", "attach",
                                        f"存在多个匹配实例 {matches}，用 sw_windows 核对后指定 process_id")
    if not matches and mode == "existing":
        raise SolidWorksConnectionError("SW_NO_INSTANCE", "attach", "没有匹配的正在运行的 SolidWorks 实例")
    return matches[0] if matches else None


def creation_time(pid):
    try:
        return process_created(pid)
    except OSError as exc:
        raise SolidWorksConnectionError("SW_PID_UNAVAILABLE", "verify",
                                        f"无法验证进程 {pid} 的创建时间，请重新选择实例") from exc


def _launch_by_image(before, old_pid, year, wait_seconds, visible):
    """An isolated activation returned an old process. Start its exact installed binary once."""
    if before.get(old_pid) != year or solidworks_processes() != before:
        raise SolidWorksConnectionError("SW_LAUNCH_AMBIGUOUS", "launch", "实例清单发生变化，停止二次启动")
    image = Path(process_image(old_pid)).resolve(strict=True)
    if image.name.lower() != "sldworks.exe" or not image.is_file() or str(image).startswith("\\\\"):
        raise SolidWorksConnectionError("SW_INVALID_IMAGE", "launch", "无法核对本机 SolidWorks 可执行文件")
    startup = subprocess.STARTUPINFO()
    if not visible:
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    process = subprocess.Popen([str(image)], cwd=image.parent, startupinfo=startup,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started = creation_time(process.pid)
    deadline = time.monotonic() + wait_seconds
    while True:
        if process.poll() is not None or creation_time(process.pid) != started:
            raise SolidWorksConnectionError("SW_ISOLATED_EXITED", "attach", f"新进程 {process.pid} 已退出")
        try:
            app, _ = _resolve_existing({process.pid: year}, process.pid, allow_dispatch=False)
            return app, process.pid, started
        except SolidWorksConnectionError as exc:
            if exc.code not in {"SW_ACTIVE_OBJECT_MISMATCH", "SW_INSTANCE_NOT_READY"}:
                raise
        if time.monotonic() >= deadline:
            raise SolidWorksConnectionError("SW_ISOLATED_TIMEOUT", "attach",
                f"新 PID {process.pid} 尚未提供可核验的 COM 对象，请检查窗口并按该 PID 重连，不要重复启动")
        time.sleep(.25)


def connect_solidworks(version=None, wait_seconds=5, visible=True, return_metadata=False, *,
                       mode="auto", process_id=None, allow_dispatch=None):
    """Select a verified existing process, or create and verify a distinct local COM server.

    Explicit MCP auto connections opt into the guarded fallback. Non-interactive legacy calls
    retain the environment setting. Existing never activates by ProgID, even with opt-in.
    """
    ensure_solidworks_installed()
    version = int(version) if version is not None else None
    prog_id = _prog_id_for_version(version)
    if allow_dispatch is None:
        allow_dispatch = os.environ.get("SW_ATTACH_EXISTING_DISPATCH") == "1"

    with _LaunchGuard():
        before = solidworks_processes()
        pid = select_process(before, mode, version, process_id)
        launched = pid is None
        if launched:
            # DispatchEx skips pywin32's initial GetActiveObject. A COM class factory
            # can still return an existing process, so validate before touching its UI.
            try:
                sw = win32com_client.DispatchEx(prog_id, clsctx=pythoncom.CLSCTX_LOCAL_SERVER)
            except Exception as exc:
                raise SolidWorksConnectionError("SW_LAUNCH_FAILED", "launch", f"无法启动 {prog_id}: {exc}") from exc
            _wait_until_ready(sw, wait_seconds)
            pid = int(get_com_member(sw, "GetProcessID"))
            if pid in before and mode == "isolated" and wait_seconds > 0:
                year = get_sw_version(sw)["year"]
                if version is not None and version != year:
                    raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "launch", "启动目标版本不符")
                sw, pid, started = _launch_by_image(before, pid, year, wait_seconds, visible)
                method = "process_pid"
            elif pid <= 0 or pid in before:
                raise SolidWorksConnectionError("SW_NEW_PROCESS_REQUIRED", "verify",
                                                 f"COM 返回已有或无效 PID {pid}，未取得独立实例，未更改或关闭窗口")
            else:
                started = creation_time(pid)
                method = "dispatch_ex"
        else:
            started = creation_time(pid)
            sw, method = _resolve_existing(before, pid, mode == "auto" and allow_dispatch)

        actual = get_sw_version(sw)
        after = solidworks_processes()
        if (after is None or after.get(pid) != actual["year"] or
                int(get_com_member(sw, "GetProcessID")) != pid or creation_time(pid) != started):
            raise SolidWorksConnectionError("SW_PROCESS_CHANGED", "verify", "进程 PID、创建时间或版本不一致")
        if version is not None and actual["year"] != version:
            raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "verify", "SolidWorks 年份不匹配")
        if launched:
            if set(after).difference(before) != {pid}:
                raise SolidWorksConnectionError("SW_LAUNCH_AMBIGUOUS", "verify", "启动时出现多个新进程，停止操作")
            sw.Visible = bool(visible)
        model = get_com_member(sw, "ActiveDoc")

    metadata = dict(prog_id=prog_id, requested_version=version, started_by_cad_studio=launched,
                    actual_version=actual["year"], actual_revision=actual["revision"], process_id=pid,
                    created_filetime=str(started), mode=mode, method=method)
    return (sw, model, metadata) if return_metadata else (sw, model)


def get_sw_version(sw):
    """获取 SolidWorks 版本信息。"""
    rev = get_com_member(sw, "RevisionNumber")
    major = int(rev.split(".")[0])
    year = major - 8 + 2000
    return {"revision": rev, "year": year, "major": major}


def find_template(sw, doc_type="part"):
    """
    自动查找 SolidWorks 文档模板。

    参数:
        sw: SolidWorks 应用对象
        doc_type: "part" | "assembly" | "drawing"

    返回:
        模板文件路径字符串
    """
    doc_type, _ = normalize_doc_type(doc_type)

    type_map = {
        "part": (sw.GetUserPreferenceStringValue(DEFAULT_TEMPLATE_PREFS["part"]), "*.prtdot"),
        "assembly": (sw.GetUserPreferenceStringValue(DEFAULT_TEMPLATE_PREFS["assembly"]), "*.asmdot"),
        "drawing": (sw.GetUserPreferenceStringValue(DEFAULT_TEMPLATE_PREFS["drawing"]), "*.drwdot"),
    }

    default_path, pattern = type_map.get(doc_type, type_map["part"])
    if default_path:
        for candidate_root in str(default_path).split(";"):
            candidate_root = _expand_path(candidate_root.strip().strip('"'))
            if not candidate_root:
                continue

            if os.path.isfile(candidate_root):
                return candidate_root

            if os.path.isdir(candidate_root):
                matches = glob.glob(os.path.join(candidate_root, pattern))
                if matches:
                    return matches[0]

    search_dirs = [
        r"C:\ProgramData\SolidWorks\SOLIDWORKS *\templates",
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\chinese-simplified",
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\lang\english",
    ]
    for search_dir in search_dirs:
        matches = glob.glob(os.path.join(os.path.expandvars(search_dir), pattern))
        if matches:
            return matches[0]

    raise FileNotFoundError(f"无法找到 {doc_type} 模板文件，请手动指定路径")


def ensure_default_templates(sw):
    """
    @brief 配置默认模板并关闭新建文件模板选择提示。
    @param sw SolidWorks 应用对象。
    @return 字典，包含已确认的默认模板路径。
    """
    templates = {}
    for doc_type, preference in DEFAULT_TEMPLATE_PREFS.items():
        template_path = find_template(sw, doc_type)
        templates[doc_type] = template_path
        current_path = str(sw.GetUserPreferenceStringValue(preference) or "")
        if _expand_path(current_path) != _expand_path(template_path):
            sw.SetUserPreferenceStringValue(preference, template_path)
    try:
        sw.SetUserPreferenceToggle(SW_ALWAYS_USE_DEFAULT_TEMPLATES, True)
    except Exception as exc:
        print(f"提示: 无法设置始终使用默认模板: {exc}")
    return templates


def snapshot_open_documents(sw, *, strict=False):
    """
    快照当前已打开的文档标题集合。

    ISldWorks.GetDocuments 返回当前会话全部打开文档；部分版本在无文档时返回
    None 而非空数组。标题是判定"新建结果"的稳定标识，因为 NewDocument 成功后
    新文档尚未保存，GetPathName 为空字符串，无法用路径区分。
    """
    titles = set()
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception as error:
        if strict:
            raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "无法读取打开文档清单，已阻止新建") from error
        return titles
    for document in documents or ():
        try:
            titles.add(str(get_com_member(document, "GetTitle")))
        except Exception as error:
            if strict:
                raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "无法确认已有文档身份，已阻止新建") from error
            continue
    return titles


def document_budget():
    """@brief 读取会话文档预算；默认 8 个顶层文档。"""
    try:
        return max(1, int(os.environ.get("SW_MAX_DOCUMENTS", "8")))
    except (TypeError, ValueError):
        return 8


def _normalized_path(value):
    try:
        text = str(value or "").strip()
    except Exception:
        return ""
    return os.path.normcase(os.path.abspath(text)) if text else ""


def _collect_component_paths(assembly, collected):
    """@brief 递归收集装配体引用的全部组件路径，用于区分顶层文档。"""
    try:
        components = get_com_member(assembly, "GetComponents", False) or ()
    except Exception:
        return
    for component in components:
        try:
            collected.add(_normalized_path(get_com_member(component, "GetPathName")))
            child = get_com_member(component, "GetModelDoc2")
            if child is not None and int(get_com_member(child, "GetType")) == 2:
                _collect_component_paths(child, collected)
        except Exception:
            continue


def top_level_documents(sw):
    """
    @brief 返回用户真正打开的顶层文档，排除装配体组件。

    组件随装配体加载，把它们计入预算会阻止正常的多零件工程；预算只应约束
    用户显式打开的顶层项目文档。
    """
    documents = list(get_com_member(sw, "GetDocuments") or ())
    component_paths = set()
    for document in documents:
        try:
            if int(get_com_member(document, "GetType")) == 2:
                _collect_component_paths(document, component_paths)
        except Exception:
            continue
    top_level = []
    for document in documents:
        path = _normalized_path(get_com_member(document, "GetPathName"))
        if path and path in component_paths:
            continue
        top_level.append(document)
    return top_level


def count_top_level_documents(sw):
    """@brief 顶层文档数量；读取失败时回退为全部文档数量。"""
    try:
        return len(top_level_documents(sw))
    except Exception:
        try:
            return len(get_com_member(sw, "GetDocuments") or ())
        except Exception:
            return 0


def _find_new_document(sw, preexisting_titles):
    """
    在新建文档后定位真正的新文档。

    只返回标题不在 preexisting_titles 中的文档。绝不回退到裸 ActiveDoc：
    当 NewDocument 失败或返回 None 时，ActiveDoc 可能是用户先前打开的另一个
    文档，把它当作新建结果会让后续所有特征静默画到错误的文档上。
    """
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception:
        return None
    for document in documents or ():
        try:
            title = str(get_com_member(document, "GetTitle"))
        except Exception:
            continue
        if title and title not in preexisting_titles:
            return document
    return None


def new_document(sw, doc_type="part", template_path=None, *, max_documents=None):
    """
    创建新文档。

    参数:
        sw: SolidWorks 应用对象
        doc_type: "part" | "assembly" | "drawing"
        template_path: 模板路径，None 则自动查找

    返回:
        新建的 IModelDoc2 对象

    异常:
        RuntimeError: 无法创建文档。此前的实现会在 NewDocument 返回 None 时
            盲取 sw.ActiveDoc，可能把用户已打开的文档误判为新建结果；现在改为
            按文档标题差集定位，定位不到就显式报错。
    """
    doc_type, _ = normalize_doc_type(doc_type)
    if not template_path:
        template_path = find_template(sw, doc_type)
    else:
        template_path = _expand_path(template_path)

    preexisting_titles = snapshot_open_documents(sw, strict=True)
    budget = int(max_documents if max_documents is not None else document_budget())
    if budget < 1 or count_top_level_documents(sw) >= budget:
        raise SolidWorksConnectionError("SW_DOCUMENT_BUDGET", "new_document", f"顶层文档数已达预算 {budget}；请保存并关闭本轮文档（装配体组件不计入预算）")

    model = sw.NewDocument(template_path, 0, 0, 0)
    if model is not None:
        # 正常路径：NewDocument 直接返回文档。仍需确认它确实是新文档，
        # 避免个别版本返回陈旧引用。
        try:
            if str(get_com_member(model, "GetTitle")) in preexisting_titles:
                model = None
        except Exception:
            pass

    if model is None:
        # 退化路径：NewDocument 返回 None 时，按标题差集轮询新文档。
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            model = _find_new_document(sw, preexisting_titles)
            if model is not None:
                break
            time.sleep(0.25)

    if model is None:
        raise RuntimeError(
            f"创建{DOC_TYPE_LABELS.get(doc_type, doc_type)}文档失败：SolidWorks 未返回新文档。"
            f"请确认模板可用（{template_path}）且未弹出模态对话框阻塞自动化。"
        )

    print(f"已创建新{DOC_TYPE_LABELS.get(doc_type, doc_type)}文档")
    return model


def open_document(sw, file_path, read_only=False, silent=False, raise_on_error=False, *, diagnostics=None):
    """
    打开已有文档。

    参数:
        sw: SolidWorks 应用对象
        file_path: 文件完整路径
        read_only: 是否以只读模式打开
        silent: 是否静默打开
        raise_on_error: 打开失败时是否抛出异常

    返回:
        IModelDoc2 对象
    """
    file_path = _expand_path(file_path)
    if not os.path.exists(file_path):
        message = f"文件不存在: {file_path}"
        if raise_on_error:
            raise FileNotFoundError(message)
        print(message)
        return None

    # 装配体会把组件文档加载到当前会话；再次 OpenDoc6 可能返回
    # swFileWithSameTitleAlreadyOpen。复用同一路径对象也能保留文档所有权。
    try:
        existing_model = sw.GetOpenDocumentByName(file_path)
    except Exception:
        existing_model = None
    if existing_model is not None:
        if diagnostics is not None:
            diagnostics.update(reused=True, warnings=None, errors=None)
        print(f"已复用打开文档: {file_path}")
        return existing_model

    ext = os.path.splitext(file_path)[1].lower()
    if ext in {".sldprt", ".sldasm", ".slddrw"}:
        budget = document_budget()
        if count_top_level_documents(sw) >= budget:
            raise SolidWorksConnectionError(
                "SW_DOCUMENT_BUDGET",
                "open_document",
                f"顶层文档数已达预算 {budget}；请先关闭不再使用的项目（装配体组件不计入预算）",
            )
    foreign_exts = {".step", ".stp", ".igs", ".iges"}
    type_map = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}

    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    options = 2 if read_only else 0  # swOpenDocOptions_ReadOnly = 2
    if silent:
        options |= 1  # swOpenDocOptions_Silent = 1

    if ext in foreign_exts:
        if read_only:
            print("提示: LoadFile4 导入外来 CAD 文件时不支持 read_only，已忽略该参数")
        if silent:
            print("提示: LoadFile4 导入外来 CAD 文件时不支持 OpenDoc6 silent 选项，已忽略该参数")
        ensure_default_templates(sw)
        import_data = sw.GetImportFileData(file_path)
        if import_data is None:
            message = f"获取导入数据失败: {file_path}"
            if raise_on_error:
                raise RuntimeError(message)
            print(message)
            return None
        # 非 DXF/DWG、非 Pro/E 外来文件应传 "r"，表示导入为新的 SolidWorks 文档；
        # 空字符串会在部分 SW2024 环境中弹出模板选择对话框并阻塞自动化。
        try:
            model = sw.LoadFile4(file_path, "r", import_data, errors)
        except TypeError:
            # SW2026 的 makepy 强类型代理会对 LoadFile4 的 [out] long
            # 再执行 int(VARIANT)，与 OpenDoc6 的已知问题相同。动态代理
            # 可以正确保留 by-ref 错误码，同时继续复用已取得的导入选项。
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.LoadFile4(file_path, "r", import_data, errors)
        warnings.value = 0
    else:
        doc_type = type_map.get(ext, 1)
        try:
            model = sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        except TypeError:
            # SW2024 的 makepy 强类型代理可能对 [out] long 再做 int(VARIANT)，
            # 动态代理会把显式 by-ref VARIANT 正确传给原生 OpenDoc6。
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        if isinstance(model, (tuple, list)):
            values = list(model)
            model = values[0] if values else None
            if len(values) > 1 and values[1] is not None:
                errors.value = int(values[1])
            if len(values) > 2 and values[2] is not None:
                warnings.value = int(values[2])
    if model:
        if diagnostics is not None:
            diagnostics.update(reused=False, errors=errors.value, warnings=warnings.value,
                               warning_labels=classify_sw_file_load_warnings(warnings.value),
                               needs_regen=bool(warnings.value & 32))
        print(f"已打开: {file_path}")
    else:
        message = f"打开失败, 错误码: {errors.value} ({classify_sw_file_load_errors(errors.value)}), 警告码: {warnings.value} ({classify_sw_file_load_warnings(warnings.value)})"
        if raise_on_error:
            raise SolidWorksDocumentOpenError(message, errors.value, warnings.value)
        print(message)
    return model


def save_document(model, file_path=None):
    """
    保存文档。

    参数:
        model: IModelDoc2 对象
        file_path: 另存为路径，None 则保存到当前位置

    返回:
        bool 成功/失败
    """
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

    if file_path:
        file_path = _expand_path(file_path)
        _ensure_parent_dir(file_path)
        success = model.Extension.SaveAs(
            file_path, 0, 1, create_empty_dispatch_variant(), errors, warnings
        )
    else:
        success = model.Save3(1, errors, warnings)

    # makepy returns (retval, Errors, Warnings). Even (False, ...) is truthy.
    if isinstance(success, tuple):
        if len(success) != 3:
            return False
        success, error_code, _ = success
        if error_code != 0:
            return False
    return success in (True, -1) and errors.value == 0


def mm(value):
    """毫米转米（SolidWorks API 单位）。"""
    return value / 1000.0


def deg(value):
    """角度转弧度。"""
    import math
    return value * math.pi / 180.0
