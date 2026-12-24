"""评测接口：运行、进度、报告、导出、用例管理与 A/B 对比。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.db.models import EvalCase, EvalReport
from agenthub.eval.cases import ensure_preset_cases
from agenthub.eval.runner import PROGRESS, export_report, run_eval
from agenthub.gateway.auth import Principal, require_admin

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalRunRequest(BaseModel):
    run_name: str = "manual-run"
    mode: str | None = None
    enable_rag: bool = True
    votes: int = 1
    group_name: str | None = None
    case_ids: list[str] | None = None
    auto_approve: bool = True
    smoke_only: bool = False


class ABRequest(BaseModel):
    modes: list[str] = Field(default_factory=lambda: ["workflow", "plan_execute", "react", "supervisor"])
    enable_rag_options: list[bool] = Field(default_factory=lambda: [True, False])
    group_name: str | None = None


@router.get("/cases")
def list_cases(
    group_name: str | None = None,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    ensure_preset_cases(db)
    q = db.query(EvalCase).filter_by(enabled=True)
    if group_name:
        q = q.filter_by(group_name=group_name)
    rows = q.all()
    return {
        "items": [
            {
                "case_id": r.case_id,
                "case_code": r.case_code,
                "name": r.name,
                "group_name": r.group_name,
                "query": r.query,
                "expected_mode": r.expected_mode,
                "expected_tools": r.expected_tools_json,
                "expected_keywords": r.expected_keywords_json,
                "expected_rules": r.expected_rules_json,
                "forbidden": r.forbidden_json,
                "pass_threshold": r.pass_threshold,
                "smoke": r.smoke,
                "should_refuse": r.should_refuse,
            }
            for r in rows
        ],
        "groups": sorted({r.group_name for r in rows}),
    }


@router.post("/run")
def api_run(
    body: EvalRunRequest,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    ensure_preset_cases(db)
    return run_eval(
        db,
        run_name=body.run_name,
        mode=body.mode,
        enable_rag=body.enable_rag,
        votes=body.votes,
        group_name=body.group_name,
        case_ids=body.case_ids,
        auto_approve=body.auto_approve,
        smoke_only=body.smoke_only,
    )


@router.get("/progress/{task_id}")
def progress(task_id: str, principal: Principal = Depends(require_admin)) -> dict:
    return PROGRESS.get(task_id, {"taskId": task_id, "status": "not_found"})


@router.get("/reports")
def reports(
    limit: int = 20,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.query(EvalReport).order_by(EvalReport.created_at.desc()).limit(min(limit, 100)).all()
    return {
        "items": [
            {
                "report_id": r.report_id,
                "run_name": r.run_name,
                "summary": r.summary_json,
                "config": r.config_json,
                "created_at": str(r.created_at),
            }
            for r in rows
        ]
    }


@router.get("/export")
def export_report_api(
    report_id: str,
    fmt: str = "markdown",
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PlainTextResponse:
    try:
        text = export_report(db, report_id, fmt)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    media = "text/markdown; charset=utf-8" if fmt == "markdown" else "application/json; charset=utf-8"
    return PlainTextResponse(text, media_type=media)


@router.post("/ab")
def ab_compare(
    body: ABRequest,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """四模式 A/B + RAG 开关对比；评测集决定选型而非拍脑袋。"""
    ensure_preset_cases(db)
    combos = []
    for mode in body.modes:
        for rag in body.enable_rag_options:
            res = run_eval(
                db,
                run_name=f"A/B mode={mode} rag={rag}",
                mode=mode,
                enable_rag=rag,
                group_name=body.group_name,
            )
            combos.append(
                {
                    "mode": mode,
                    "enable_rag": rag,
                    "overall_score": res["summary"]["overall_score"],
                    "p95_latency_ms": res["summary"]["p95_latency_ms"],
                    "tool_arg_accuracy": res["summary"]["tool_arg_accuracy"],
                    "report_id": res["reportId"],
                }
            )
    combos.sort(key=lambda x: x["overall_score"], reverse=True)
    return {"combinations": combos, "best": combos[0] if combos else None}
