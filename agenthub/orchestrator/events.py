"""SSE 六类事件契约：session / orchestration_start / orchestration_event / token / done / error。"""
from __future__ import annotations

import json
from typing import Any

EVENT_TYPES = {
    "session",
    "orchestration_start",
    "orchestration_event",
    "token",
    "done",
    "error",
}

ORCHESTRATION_EVENT_TYPES = {
    "plan",
    "step_start",
    "step_result",
    "tool_call",
    "tool_result",
    "approval_required",
    "approval_result",
    "handoff",
    "fallback",
    "citation",
    "error",
}


def sse(event: str, data: dict[str, Any]) -> str:
    if event not in EVENT_TYPES:
        raise ValueError(f"非法 SSE 事件类型：{event}")
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def orch_event(event_type: str, **payload: Any) -> tuple[str, dict]:
    if event_type not in ORCHESTRATION_EVENT_TYPES:
        raise ValueError(f"非法编排事件类型：{event_type}")
    return event_type, payload
