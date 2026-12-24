"""运营哨兵 OpsSentry 场景配置：首个跑在 AgentHub 上的业务闭环。"""
from __future__ import annotations

SCENARIO = {
    "app_id": "ops_sentry",
    "name": "运营哨兵 OpsSentry",
    "anchor_query": "帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。",
    "default_mode": "plan_execute",
    "write_segment_mode": "workflow",
    "mode_rationale": "目标明确、步骤多、含写操作 → Plan-and-Execute 为主，写操作段切入 Workflow + 人审",
    "rule_thresholds": {"threshold_abs": 1.0, "threshold_rel": 0.30},
    "slo": {"p95_latency_ms": 8000, "task_success_rate": 0.90, "citation_coverage": 0.95},
}
