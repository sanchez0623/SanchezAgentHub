"""四模式选择器：由评测 A/B 与任务结构决定，而非拍脑袋。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from agenthub.orchestrator.state import Mode


@dataclass(frozen=True)
class ModeDecision:
    mode: Mode
    reason: str
    max_steps: int
    budget_tokens: int


def select_mode(query: str, *, slots: dict | None = None, explicit: str | None = None) -> ModeDecision:
    if explicit in {"workflow", "plan_execute", "react", "supervisor"}:
        return ModeDecision(cast(Mode, explicit), f"请求体显式指定 orchestrationMode={explicit}", 12, 8000)

    q = query.lower()
    # 并行独立信息源 → Supervisor；绝不用在串行业务链路
    if any(w in q for w in ("多源调研", "对比调研", "同时查", "并行调研", "横向对比多家")):
        return ModeDecision("supervisor", "多个互不依赖的独立信息源，适合 Supervisor 并行汇总", 10, 6000)

    # 确定性高、要审计的重复流程 → Workflow 固定 DAG
    if any(w in q for w in ("对账", "工单处置", "状态流转", "按月归档", "固定流程")) and not any(
        w in q for w in ("SOP", "知识库", "上周")
    ):
        return ModeDecision("workflow", "步骤与顺序可预先枚举且强审计要求", 8, 4000)

    # 开放域探索、工具不确定 → ReAct（强约束 max_steps 与预算）
    if any(w in q for w in ("原因是什么", "为什么", "排查一下", "分析下可能", "不确定")) and not any(
        w in q for w in ("建个", "工单", "通知负责人")
    ):
        return ModeDecision("react", "开放域探索，工具路径不确定，设 max_steps=6 控制成本", 6, 5000)

    # 目标明确、步骤多、含写操作 → Plan-and-Execute（写操作段切 Workflow + 人审）
    slots = slots or {}
    has_multi = sum(bool(slots.get(k)) for k in ("need_kb", "need_ticket", "need_notify")) >= 2 or any(
        w in q for w in ("SOP", "工单", "通知")
    )
    if has_multi:
        return ModeDecision(
            "plan_execute",
            "目标明确、步骤多、含写操作 → Plan-and-Execute 为主，写操作段切入 Workflow + 人审",
            10,
            6000,
        )

    return ModeDecision("workflow", "单一确定性查询，固定 DAG 成本最低且可审计", 5, 2500)
