"""工具参数与结果的结构化契约（Pydantic），先定 Schema 再写实现。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class QueryMetricArgs(BaseModel):
    metric: str = Field(default="refund_rate", description="指标名：refund_rate/order_volume/complaint_rate/fulfillment_sla/gmv")
    regions: list[str] | str | None = Field(default=None, description="区域；由 JWT dept 取交集注入，模型不可越权指定")
    time_range: Literal[
        "last_week_vs_prior_week", "last_week", "prior_week", "current_week", "last_two_weeks"
    ] = Field(default="last_week_vs_prior_week")
    row_limit: int = Field(default=100, ge=1, le=200)


class KbSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500, description="检索知识库的查询词")
    kb_id: str | None = Field(default=None, description="可选知识库 ID")
    top_k: int = Field(default=5, ge=1, le=10)


class CreateTicketArgs(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    description: str = Field(default="", max_length=4000)
    region: str = Field(default="华南")
    metric: str = Field(default="refund_rate")
    priority: Literal["P0", "P1", "P2", "P3"] = Field(default="P1")
    assignee: str = Field(default="")
    idempotency_key: str = Field(default="", max_length=128)


class NotifyArgs(BaseModel):
    recipient: str = Field(min_length=1, max_length=64, description="通知接收人（负责人账号或姓名）")
    channel: Literal["wecom", "email", "sms"] = Field(default="wecom")
    title: str = Field(default="", max_length=255)
    content: str = Field(default="", max_length=4000)


class GetCustomerArgs(BaseModel):
    regions: list[str] | str | None = Field(default=None)
    tier: str | None = Field(default=None)
    row_limit: int = Field(default=50, ge=1, le=200)


class CompareMetricArgs(BaseModel):
    current_value: float
    previous_value: float
    threshold_abs: float = Field(default=1.0, description="绝对涨幅阈值（百分点）")
    threshold_rel: float = Field(default=0.30, description="相对涨幅阈值")


class ToolInvocation(BaseModel):
    """模型只输出 {name, arguments} 意图，运行时才执行。"""

    name: str
    arguments: dict = Field(default_factory=dict)
