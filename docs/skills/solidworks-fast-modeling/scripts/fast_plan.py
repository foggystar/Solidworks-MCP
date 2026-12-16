"""Thin async client for the SolidWorks MCP search gateway. Import only; no CAD work on import."""
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import os
import re
from pathlib import Path
from time import perf_counter


class Stopped(RuntimeError):
    """Preserve structured failure evidence, including steps and cleanup."""
    def __init__(self, stage, data):
        self.stage = stage
        self.data = data
        super().__init__(f"{stage}: {str(data)[:600]}")


def unpack(reply):
    value = getattr(reply, "structuredContent", None)
    if not value:
        value = next((item.text for item in reply.content if getattr(item, "type", "") == "text"), None)
    for _ in range(4):
        if isinstance(value, dict) and set(value) == {"result"}:
            value = value["result"]
        elif isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                break
        else:
            break
    if getattr(reply, "isError", False) or not isinstance(value, dict):
        raise Stopped("MCP", value)
    if value.get("status") in ("blocked", "busy", "error", "failed", "fail", "partial", "incomplete"):
        raise Stopped("tool", value)
    # The gateway appends a separate notice when the host cannot show its mode form.
    for item in reply.content:
        if getattr(item, "text", "").startswith("请向用户转达一次"):
            raise Stopped("mode", {**value, "notice": item.text})
    return value


class FastPlan:
    """One checked document per client. The caller first binds and observes the intended instance."""
    def __init__(self, session, *, pid, path, configuration):
        file = Path(path)
        if not file.is_absolute() or not configuration or type(pid) is not int or pid <= 0:
            raise ValueError("Expected absolute path, configuration and PID")
        self.session = session
        self.pid, self.path, self.configuration = pid, file, configuration
        self.timings = []

    async def call(self, name, arguments):
        start = perf_counter()
        try:
            request = {"name": name, "arguments": arguments}
            if name in ("sw_execute_plan", "sw_place_components"):
                target = arguments["params"]["target"]
                self.check_target(target)
                request["document_target"] = {key: target[key] for key in ("process_id", "path")}
            raw = await self.session.call_tool("sw_call_tool", request)
            return unpack(raw)
        finally:
            self.timings.append((name, round(1000 * (perf_counter() - start), 2)))

    def check_target(self, target):
        if (not isinstance(target, dict) or type(target.get("process_id")) is not int
                or target["process_id"] != self.pid or not isinstance(target.get("path"), str)
                or Path(target["path"]) != self.path
                or target.get("configuration") != self.configuration
                or type(target.get("update_stamp")) is not int):
            raise Stopped("target", target)

    def check_snapshot(self, data, fields=()):
        self.check_target(data.get("target"))
        report = data.get("report")
        if (data.get("status") != "ok" or not isinstance(report, dict)
                or report.get("configuration") != self.configuration
                or report.get("update_stamp") != data["target"]["update_stamp"]
                or not set(fields).issubset(report) or report.get("errors")
                or report.get("unavailable_fields") or report.get("dimensions_truncated")):
            raise Stopped("snapshot", data)

    async def snapshot(self, fields=("feature_health", "sketch_state", "dimensions"), *, dimension_limit=200):
        fields = list(fields)
        data = await self.call("sw_model_snapshot", {"params": {
            "process_id": self.pid, "fields": fields, "detail": "issues_only",
            "dimension_limit": dimension_limit}})
        self.check_snapshot(data, fields)
        return data

    async def run(self, snapshot, plan, *, review=None):
        """Without review, preview only. With review, commit once only on explicit True."""
        self.check_snapshot(snapshot)
        target = deepcopy(snapshot["target"])
        if {"target", "dry_run", "plan_digest"} & plan.keys():
            raise ValueError("Pass a fresh plan without target, dry_run or plan_digest")
        assembly = "placements" in plan
        if (assembly == ("steps" in plan) or not plan.get("placements" if assembly else "steps")
                or not plan.get("checks")):
            raise ValueError("Supply either steps or placements, plus task-specific checks")
        tool = "sw_place_components" if assembly else "sw_execute_plan"
        request = dict(deepcopy(plan), target=target)
        ops = ["place_components"] if assembly else [s["op"] for s in request["steps"]]
        pre = await self.call(tool, {"params": dict(request, dry_run=True)})
        digest = pre.get("plan_digest")
        if (pre.get("status") != "ready" or pre.get("dry_run") is not True
                or pre.get("target") != target or pre.get("operations") != ops
                or not isinstance(pre.get("preflight"), list) or len(pre["preflight"]) != len(ops)
                or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)):
            raise Stopped("preview", pre)
        if review is None:
            return pre
        if review(deepcopy(pre)) is not True:
            raise Stopped("scope", pre)
        result = await self.call(tool, {"params": dict(request, dry_run=False, plan_digest=digest)})
        if (result.get("status") != "ok" or result.get("plan_digest") != digest
                or not isinstance(result.get("verification"), dict)
                or result["verification"].get("passed") is not True
                or not isinstance(result.get("steps"), list) or len(result["steps"]) != len(ops)
                or any(not isinstance(row, dict) or row.get("op") != op or row.get("status") != "applied"
                       for row, op in zip(result["steps"], ops))):
            raise Stopped("verification", result)
        return result


@asynccontextmanager
async def stdio(plugin_root):
    """Optional trusted local server. No dependency installation, mode change or CAD launch here."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    root = Path(plugin_root).resolve(strict=True)
    exe = root / ".venv" / "Scripts" / "python.exe"
    server = root / "mcp-server" / "server.py"
    if not exe.is_file() or not server.is_file():
        raise FileNotFoundError("Check the installed SolidWorks MCP directory")
    # The SDK's default environment omits SolidWorks policy and connection settings.
    keys = ("SW_MCP_APPROVAL", "SW_MCP_APPROVAL_DIR", "SW_MCP_DISCOVERY", "SW_ATTACH_EXISTING_DISPATCH")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    cfg = StdioServerParameters(command=str(exe), cwd=str(root), env=env,
                               args=["-B", "-X", "utf8", str(server)])
    async with stdio_client(cfg) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        yield session
