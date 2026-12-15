"""Normalize MCP tool results before returning them to the client."""
from __future__ import annotations

from typing import Any, Mapping


def normalize_tool_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
    """@brief 校验显式执行事实；保留历史结果字段，不将失败标记渲染成成功。
    @param raw 既有工具或 Handler 的结构化结果。
    @return 兼容原字段的结果；失败时附加稳定错误码和失败字段。
    """
    payload = dict(raw)
    flags = ["success", "saved", "exported", "rebuild_ok"]
    if payload.get("dry_run") is not True:
        flags.extend(("feature_created", "motor_feature_created", "component_added", "mate_created"))
    failed = [name for name in flags if payload.get(name) is False]
    uncertain = [name for name in flags if name in payload and payload[name] is not None and not isinstance(payload[name], bool)]
    uncertain.extend(name for name in ("feature_created", "rebuild_ok") if name in payload and payload[name] is None)
    if payload.get("output_path") and "saved" in payload and payload["saved"] is None:
        uncertain.append("saved")
    if failed:
        payload.update(status="error", success=False,
                       error_code=payload.get("error_code") or "TOOL_OPERATION_FAILED",
                       failed_fields=failed)
        payload.setdefault("message", "必要执行步骤失败: " + ", ".join(failed))
    elif uncertain:
        payload.update(status="blocked", success=False, error_code="TOOL_RESULT_UNVERIFIED", unverified_fields=uncertain)
    return payload
