"""COM transport for a single verified SolidWorks process.

A GIT cookie stays inside the MCP process. A child gets a marshaled local IDispatch
through its private stdin pipe. No pointer or serialized COM data is exposed
to the tool caller. No document objects are cached.
"""
from contextlib import contextmanager
import base64
import weakref

from .sw_connect import (SolidWorksConnectionError, creation_time, get_com_member as read,
                         get_sw_version, pythoncom, win32com_client)


def _git():
    return pythoncom.CoCreateInstance(pythoncom.CLSID_StdGlobalInterfaceTable, None,
                                      pythoncom.CLSCTX_INPROC_SERVER, pythoncom.IID_IGlobalInterfaceTable)


def _revoke(cookie):
    pythoncom.CoInitialize()
    try:
        _git().RevokeInterfaceFromGlobal(cookie)
    finally:
        pythoncom.CoUninitialize()


def check_process(identity, requested_pid=None):
    pid = identity["process_id"]
    if requested_pid is not None and requested_pid != pid:
        raise SolidWorksConnectionError("SW_SESSION_PID_MISMATCH", "verify",
                                        f"会话绑定 PID {pid}，请求 PID {requested_pid}。请先显式切换连接")
    if str(creation_time(pid)) != identity["created_filetime"]:
        raise SolidWorksConnectionError("SW_PROCESS_REPLACED", "verify", "PID 已被复用，请重新选择实例")


def verify_application(sw, identity):
    check_process(identity)
    if (int(read(sw, "GetProcessID")) != identity["process_id"]
            or get_sw_version(sw)["year"] != identity["actual_version"]):
        raise SolidWorksConnectionError("SW_SESSION_IDENTITY_MISMATCH", "verify", "COM 对象与已绑定进程不一致")
    return sw


class Binding:
    def __init__(self, sw, metadata):
        self.info = dict(metadata)
        verify_application(sw, self.info)
        self.cookie = _git().RegisterInterfaceInGlobal(sw._oleobj_, pythoncom.IID_IDispatch)
        self.release = weakref.finalize(self, _revoke, self.cookie)
        # COM handles are released by Windows at process shutdown.
        self.release.atexit = False

    @property
    def pid(self):
        return self.info["process_id"]

    def application(self, requested_pid=None):
        check_process(self.info, requested_pid)
        try:
            proxy = _git().GetInterfaceFromGlobal(self.cookie, pythoncom.IID_IDispatch)
            return verify_application(win32com_client.Dispatch(proxy), self.info)
        except SolidWorksConnectionError:
            raise
        except Exception as exc:
            raise SolidWorksConnectionError("SW_SESSION_DISCONNECTED", "attach",
                                            f"已绑定的 PID {self.pid} 无响应，请核对现场后显式重新连接") from exc


# Only accept a local OBJREF_STANDARD with IID_IDispatch and no network bindings.
# The object reference comes from the MCP parent, never from tool arguments.
_LOCAL_DISPATCH = bytes.fromhex("4d454f57010000000004020000000000c000000000000046")


def _validate_reference(data):
    if len(data) != 68 or not data.startswith(_LOCAL_DISPATCH) or data[64:] != bytes(4):
        raise ValueError("Expected a local standard COM IDispatch reference")


@contextmanager
def worker_reference(sw, identity):
    """Share a proxy with trusted child processes for the duration of this call only."""
    verify_application(sw, identity)
    stream = pythoncom.CreateStreamOnHGlobal()
    pythoncom.CoMarshalInterface(stream, pythoncom.IID_IDispatch, sw._oleobj_,
                                 pythoncom.MSHCTX_LOCAL, pythoncom.MSHLFLAGS_TABLESTRONG)
    try:
        size = stream.Seek(0, 1)
        stream.Seek(0, 0)
        data = stream.Read(size)
        _validate_reference(data)
        yield dict(process_id=identity["process_id"], created_filetime=identity["created_filetime"],
                   actual_version=identity["actual_version"], local_dispatch=base64.b64encode(data).decode("ascii"))
    finally:
        stream.Seek(0, 0)
        pythoncom.CoReleaseMarshalData(stream)


def from_worker_reference(reference, pid):
    check_process(reference, pid)
    data = base64.b64decode(reference["local_dispatch"], validate=True)
    _validate_reference(data)
    stream = pythoncom.CreateStreamOnHGlobal()
    stream.Write(data)
    stream.Seek(0, 0)
    proxy = pythoncom.CoUnmarshalInterface(stream, pythoncom.IID_IDispatch)
    return verify_application(win32com_client.Dispatch(proxy), reference)
