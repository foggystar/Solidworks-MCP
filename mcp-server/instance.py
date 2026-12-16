"""Connection policy for one MCP conversation. COM imports stay lazy for offline discovery."""
from contextlib import contextmanager
import os

from document_identity import bound_process_id
from operation_mode import preference, visible


def current():
    state = preference()
    return state.binding if state is not None else None


def connection_pending():
    state = preference()
    return state is not None and state.connection_pending


def selected():
    if connection_pending():
        from scripts.sw_connect import SolidWorksConnectionError
        raise SolidWorksConnectionError("SW_SELECTION_REQUIRED", "verify",
                                        "上次连接未成功。请用 sw_windows 核对目标并显式调用 solidworks_connect")
    return current()


def connect(*, mode="auto", process_id=None, version=None, wait_seconds=5, visible_flag=True,
            explicit=False, reconnect=False, return_metadata=False):
    from scripts.sw_binding import Binding
    from scripts.sw_connect import SolidWorksConnectionError, connect_solidworks, get_com_member as read
    state = preference()
    previous = current() if explicit else selected()
    if explicit and state is not None:
        # A failed switch must not silently route later tools back to the old document.
        state.connection_pending = True
    approved = bound_process_id()
    if approved is not None:
        if process_id not in (None, approved) or mode == "isolated":
            raise SolidWorksConnectionError("SW_TARGET_CONFLICT", "verify", "请求与已批准文档的进程不一致")
        process_id = approved
    if mode == "isolated" and process_id is not None:
        raise ValueError("isolated 模式不接受既有 PID")
    if reconnect and not explicit:
        raise ValueError("Only solidworks_connect may replace a binding")
    reuse = previous is not None and not reconnect
    if reuse and explicit:
        if process_id is not None and previous.pid != process_id:
            reuse = False
        if mode == "isolated" and previous.info["mode"] != "isolated":
            reuse = False
    if reuse:
        if version is not None and previous.info["actual_version"] != version:
            raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "verify", "会话已绑定其他版本，请显式重新连接")
        sw = previous.application(process_id)
        doc = read(sw, "ActiveDoc")
        info = dict(previous.info, reused=True)
    else:
        # A read must not implicitly opt in to constructor fallback. Explicit auto
        # may use it for a uniquely identified instance unless the host disables it.
        setting = os.environ.get("SW_ATTACH_EXISTING_DISPATCH")
        allow_dispatch = (setting == "1" or (setting is None and explicit and mode == "auto"))
        sw, doc, metadata = connect_solidworks(
            version=version, process_id=process_id, wait_seconds=wait_seconds,
            visible=visible_flag and visible(), mode="existing" if approved else mode,
            allow_dispatch=allow_dispatch, return_metadata=True)
        if state is not None:
            binding = Binding(sw, metadata)
            state.binding = binding
            state.baseline = None
            if previous is not None:
                previous.release()
        info = dict(metadata, reused=False)
    if explicit and state is not None:
        state.connection_pending = False
    return (sw, doc, info) if return_metadata else (sw, doc)


@contextmanager
def vision_reference(action, options):
    """Called in the vision worker's thread, under the shared CAD slot."""
    binding = None if action in {"windows", "dialogs"} else selected()
    if binding is None:
        yield None
        return
    from scripts.sw_binding import pythoncom, worker_reference
    from scripts.sw_com import command_batch
    pythoncom.CoInitialize()
    sw = None
    try:
        sw = binding.application(options.get("process_id"))
        options["process_id"] = binding.pid
        with worker_reference(sw, binding.info) as ref:
            # These children have a hard subprocess timeout. The parent must
            # own restoration even when a worker is terminated during a scan.
            with command_batch(sw if action in {"audit", "snapshot"} else None):
                yield ref
    finally:
        del sw
        pythoncom.CoUninitialize()
