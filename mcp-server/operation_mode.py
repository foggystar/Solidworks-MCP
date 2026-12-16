"""A preference belongs to a live MCP session, never to the machine or a CAD process."""
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import threading
from typing import Any, Literal
from weakref import WeakKeyDictionary

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ClientCapabilities, ElicitationCapability, TextContent
from pydantic import BaseModel, Field

QUESTION = "是否使用可见操作模式？默认使用，优先在已有 SolidWorks 窗口展示操作。关闭后不主动展示。仅本次对话有效，随时可改。"
INSTRUCTIONS = ("首次使用时先调用 sw_operation_mode 查询模式，服务端优先用表单询问，默认可见。"
                "仅收到“请向用户转达一次”提示且本对话尚未询问时才在聊天中提问。"
                "若已知用户的明确选择，直接传入该模式，重连也无需重复询问。"
                "仅用户明确要求时切换模式，模式不代表操作授权。")


class Choice(BaseModel):
    visible: bool = Field(default=True, title="使用可见操作模式")


@dataclass
class Preference:
    visible: bool = True
    asked: bool = False
    baseline: tuple | None = None
    connection_pending: bool = False
    binding: Any = None  # Per-conversation COM reference. Never share a raw proxy across threads.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_current = ContextVar("solidworks_preference", default=None)
cad_slot = threading.Lock()


def preference():
    return _current.get()


def visible():
    state = preference()
    return state is None or state.visible


async def sw_operation_mode(mode: Literal["status", "visible", "background"] = "status") -> dict[str, Any]:
    """查看本对话操作模式。仅在用户明确选择时传 visible（可见）或 background（不展示）。不改变审批。"""
    state = preference()
    if state is None:
        raise ToolError("需要 MCP 会话")
    async with state.lock:
        if mode != "status":
            state.visible = mode == "visible"
            state.asked = True
        return {"mode": "visible" if state.visible else "background", "scope": "conversation"}


async def ask_once(state, context):
    async with state.lock:
        if state.asked:
            return False
        try:
            if context.session.check_client_capability(ClientCapabilities(
                    elicitation=ElicitationCapability(form=None))):
                result = await context.elicit(message=QUESTION, schema=Choice)
                if result.action == "accept":
                    state.visible = result.data.visible
                state.asked = True
                return False
        except Exception:
            # Some hosts advertise elicitation but cannot render forms.
            pass
        state.asked = True
        return True


def _notice(result):
    extra = TextContent(type="text", text="请向用户转达一次：" + QUESTION +
                        " 如用户选择关闭，调用 sw_operation_mode(mode='background')。")
    if isinstance(result, CallToolResult):
        return result.model_copy(update={"content": [*result.content, extra]})
    if isinstance(result, tuple):
        return [*result[0], extra], result[1]
    if isinstance(result, dict):
        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False)), extra], result
    return [*result, extra]


class SessionMCP(FastMCP):
    """Ask on the first tool request, never during initialization or enumeration."""
    def __init__(self, *args, **kwargs):
        self._preferences = WeakKeyDictionary()
        self.interactive = True
        super().__init__(*args, **kwargs)

    def state_for(self, context):
        # One transport per chat is typical. Multiplexing hosts can supply request _meta.
        meta = context.request_context.meta
        chat = getattr(meta, "conversationId", None) or getattr(meta, "threadId", None)
        if not isinstance(chat, str) or len(chat) > 256:
            chat = None
        states = self._preferences.setdefault(context.session, {})
        if chat not in states:
            states[chat] = Preference()
        return states[chat]

    async def call_tool(self, name, arguments):
        context = self.get_context()
        try:
            context.session
        except ValueError:  # Direct SDK calls in CLI and offline tests have no transport.
            return await super().call_tool(name, arguments)
        state = self.state_for(context)
        token = _current.set(state)
        try:
            target = arguments.get("name") if name == "sw_call_tool" else name
            params = (arguments.get("arguments") or {}) if name == "sw_call_tool" else arguments
            setting = (target == "sw_operation_mode" and isinstance(params, dict)
                       and params.get("mode") in ("visible", "background"))
            notify = self.interactive and not setting and await ask_once(state, context)
            try:
                if not state.visible and target in {"sw_views", "sw_pick", "sw_show_feature"}:
                    raise ToolError("后台模式不改变相机或选择集。可读取原生信息，或由用户明确切换到可见模式。")
                # Async CAD workers own this slot until their COM cleanup finishes, even
                # if the MCP request has already been cancelled.
                modeling = isinstance(target, str) and (
                    (target.startswith(("solidworks_", "cadstudio_", "design_spec_"))
                     and target != "solidworks_inspect_hole_features")
                    or target == "sw_model_snapshot")
                if modeling and not cad_slot.acquire(blocking=False):
                    raise ToolError("SolidWorks 操作仍在进行，请稍后重试")
                try:
                    result = await super().call_tool(name, arguments)
                finally:
                    if modeling:
                        cad_slot.release()
            except Exception as exc:
                if notify:
                    return _notice(CallToolResult(isError=True, content=[TextContent(type="text", text=str(exc))]))
                raise
            return _notice(result) if notify else result
        finally:
            _current.reset(token)
