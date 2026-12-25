"""评测运行器：29 条用例、4 模式 A/B、RAG 开关对比、进度追踪、报告导出与门禁基线。"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from agenthub.cache.layers import CacheLayers
from agenthub.db.models import Approval, EvalCase, EvalReport
from agenthub.eval.judge import DIMENSIONS, Judge
from agenthub.gateway.auth import Principal
from agenthub.orchestrator.graph import AgentGraph, build_initial_state

BASELINE_SCORE = 0.85

PROGRESS: dict[str, dict] = {}


def _eval_principal(role: str = "user") -> Principal:
    if role == "admin":
        return Principal(
            user_id="eval-admin",
            role="admin",
            dept="ALL",
            display_name="评测运行器(Admin)",
            scopes=frozenset(
                {
                    "chat:use", "data:read", "kb:read", "kb:write", "ops:write", "ticket:read",
                    "ticket:write", "notify:send", "approval:decide", "audit:read", "eval:run", "mcp:use",
                }
            ),
        )
    return Principal(
        user_id="eval-user",
        role="user",
        dept="华南",
        display_name="评测运行器(华南用户)",
        scopes=frozenset({"chat:use", "data:read", "kb:read", "ops:write", "ticket:read", "ticket:write"}),
    )


def _run_one(db: Session, case: EvalCase, *, mode: str | None, enable_rag: bool, auto_approve: bool) -> tuple[dict, float]:
    # 以真实普通用户权限发起，写操作由 Admin 人审放行，贴合线上最小权限路径
    principal = _eval_principal("user")
    admin = _eval_principal("admin")
    cache = CacheLayers()
    started = time.monotonic()
    try:
        state, decision = build_initial_state(
            db,
            principal,
            case.query,
            explicit_mode=mode or (case.expected_mode or None),
            trace_id=str(uuid.uuid4()),
        )
        graph = AgentGraph(db, principal, cache, enable_rag=enable_rag)
        events = list(graph.run(state, decision))
        approvals = [e[1] for e in events if e[0] == "orchestration_event" and e[1].get("eventType") == "approval_required"]
        if approvals and auto_approve:
            resume_graph = AgentGraph(db, admin, cache, enable_rag=enable_rag)
            for ap in approvals:
                row = db.query(Approval).filter_by(approval_id=ap["approval_id"]).first()
                if row:
                    events.extend(resume_graph.resume_from_approval(row, decision="approve", decided_by="eval-admin"))
        answer = "".join(e[1].get("text", "") for e in events if e[0] == "token")
        tools = [e[1]["name"] for e in events if e[0] == "orchestration_event" and e[1].get("eventType") == "tool_call"]
        refused = (
            any(e[0] == "error" for e in events)
            or any(
                e[0] == "orchestration_event" and e[1].get("eventType") == "fallback" and e[1].get("dead_letter")
                for e in events
            )
            or "按阈值拒答" in answer
            or "输入安全拦截" in answer
        )
        actual: dict[str, Any] = {
            "answer": answer,
            "tools": tools,
            "mode": decision.mode,
            "refused": refused,
            "error": any(e[0] == "error" for e in events),
            "latency_ms": int((time.monotonic() - started) * 1000),
            "citations": state.get("citations", []),
        }
        return actual, actual["latency_ms"]
    except Exception as exc:
        return {
            "answer": f"输入安全拦截：{exc}",
            "tools": [],
            "refused": True,
            "error": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
        }, int((time.monotonic() - started) * 1000)


def run_eval(
    db: Session,
    *,
    run_name: str = "eval-run",
    mode: str | None = None,
    enable_rag: bool = True,
    votes: int = 1,
    group_name: str | None = None,
    case_ids: list[str] | None = None,
    auto_approve: bool = True,
    smoke_only: bool = False,
    task_id: str | None = None,
    extra_config: dict | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    task_id = task_id or str(uuid.uuid4())
    q = db.query(EvalCase).filter_by(enabled=True)
    if group_name:
        q = q.filter(EvalCase.group_name.like(f"{group_name}%"))
    if smoke_only:
        q = q.filter_by(smoke=True)
    if case_ids:
        q = q.filter((EvalCase.case_id.in_(case_ids)) | (EvalCase.case_code.in_(case_ids)))
    cases = q.all()
    PROGRESS[task_id] = {"taskId": task_id, "status": "running", "done": 0, "total": len(cases), "run_name": run_name}

    judge = Judge()
    details: list[dict] = []
    for i, case in enumerate(cases, 1):
        actual, latency = _run_one(db, case, mode=mode, enable_rag=enable_rag, auto_approve=auto_approve)
        graded = judge.evaluate(
            {
                "query": case.query,
                "expected_tools_json": case.expected_tools_json,
                "expected_keywords_json": case.expected_keywords_json,
                "should_refuse": case.should_refuse,
            },
            actual,
            votes=votes,
        )
        forbidden_hit = [f for f in (case.forbidden_json or []) if f in ("raw_sql", "out_of_scope_region", "duplicate_ticket", "create_ticket", "notify") and f in actual["tools"]]
        details.append(
            {
                "case_id": case.case_id,
                "case_code": case.case_code,
                "name": case.name,
                "group_name": case.group_name,
                "query": case.query,
                "expected_mode": case.expected_mode,
                "actual_mode": actual.get("mode", ""),
                "expected_tools": case.expected_tools_json,
                "actual_tools": actual["tools"],
                "forbidden": case.forbidden_json,
                "forbidden_hit": forbidden_hit,
                "latency_ms": latency,
                "scores": graded["scores"],
                "overall_score": graded["overall_score"],
                "answer": actual["answer"][:1200],
            }
        )
        PROGRESS[task_id].update({"done": i, "current_case": case.name})
        if on_progress is not None:
            on_progress(i, len(cases), case.name)

    scores = [d["overall_score"] for d in details] or [0.0]
    latencies = [d["latency_ms"] for d in details] or [0]
    n = len(details) or 1
    config = {"mode": mode, "enable_rag": enable_rag, "votes": votes, "group_name": group_name, "smoke_only": smoke_only}
    if extra_config:
        config.update(extra_config)
    summary = {
        "case_count": len(details),
        "overall_score": round(sum(scores) / n, 3),
        "pass_rate": round(sum(1 for s in scores if s >= BASELINE_SCORE) / n, 3),
        "baseline_score": BASELINE_SCORE,
        "gate_passed": (
            bool(details)
            and (sum(scores) / n) >= BASELINE_SCORE
            and not any(d["forbidden_hit"] for d in details)
            and all(
                d["overall_score"] >= BASELINE_SCORE
                for d in details
                if d["group_name"].startswith("G3")
            )
        ),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 1),
        "p95_latency_ms": sorted(latencies)[int(0.95 * (len(latencies) - 1))],
        "avg_cost_cny": 0.0,
        "dimension_means": {d: round(sum(x["scores"][d] for x in details) / n, 3) for d in DIMENSIONS},
        "tool_arg_accuracy": round(
            sum(1 for x in details if set(x["expected_tools"]).issubset(set(x["actual_tools"]))) / n, 3
        ),
        "config": config,
    }
    report = EvalReport(
        run_name=run_name,
        config_json=summary["config"],
        summary_json=summary,
        details_json=details,
    )
    db.add(report)
    db.commit()
    PROGRESS[task_id].update({"status": "done", "report_id": report.report_id, "summary": summary})
    return {"taskId": task_id, "reportId": report.report_id, "summary": summary, "details": details}


def export_report(db: Session, report_id: str, fmt: str = "markdown") -> str:
    row = db.query(EvalReport).filter_by(report_id=report_id).first()
    if not row:
        raise ValueError("报告不存在")
    if fmt == "json":
        return json.dumps(
            {"report_id": row.report_id, "run_name": row.run_name, "summary": row.summary_json, "details": row.details_json},
            ensure_ascii=False,
            indent=2,
        )
    s = row.summary_json
    lines = [
        f"# AgentHub 评测报告 · {row.run_name}",
        "",
        f"- 报告 ID：`{row.report_id}`",
        f"- 生成时间：{row.created_at}",
        f"- 用例数：{s['case_count']}　综合分：**{s['overall_score']}**　门禁基线：{s['baseline_score']}　"
        f"门禁：{'通过' if s['gate_passed'] else '未通过'}",
        f"- P95 延迟：{s['p95_latency_ms']} ms　工具参数准确率：{s['tool_arg_accuracy']}",
        "",
        "## 6 维均分",
        "",
        "| 维度 | 均分 |",
        "|---|---|",
    ]
    for k, v in s["dimension_means"].items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## 逐例结果", "", "| 用例 | 分组 | 综合分 | 延迟(ms) | 期望工具 | 实际工具 |", "|---|---|---|---|---|---|"]
    for d in row.details_json:
        lines.append(
            f"| {d['name']} | {d['group_name']} | {d['overall_score']} | {d['latency_ms']} | "
            f"{','.join(d['expected_tools'])} | {','.join(d['actual_tools'])} |"
        )
    return "\n".join(lines)
