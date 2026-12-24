"""编排层显式状态契约（Pydantic + TypedDict）。"""
from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

Mode = Literal["workflow", "plan_execute", "react", "supervisor"]


class PlanStep(BaseModel):
    idx: int
    tool: str
    purpose: str
    args: dict = Field(default_factory=dict)
    requires_approval: bool = False


class Plan(BaseModel):
    mode: Mode = "plan_execute"
    steps: list[PlanStep] = Field(default_factory=list)
    rationale: str = ""


class ErrorInfo(BaseModel):
    code: str
    message: str
    stage: str = ""
    fallback: str = ""


class ApprovalInfo(BaseModel):
    approval_id: str
    action: str
    tool_name: str
    args: dict
    reason: str


class AgentState(TypedDict, total=False):
    session_id: str
    thread_id: str
    trace_id: str
    user_id: str
    query: str
    mode: Mode
    plan: list[dict]
    step_idx: int
    slots: dict
    tool_results: dict[str, Any]
    retry_count: dict[str, int]
    approvals: list[dict]
    citations: list[dict]
    error: dict | None
    error_message: str
    approval_granted: bool
    pii_redacted: bool
    status: str
    final_answer: str
    node: str
