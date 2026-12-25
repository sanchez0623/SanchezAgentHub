"""评测接口：运行、进度、报告、导出、用例管理与 A/B 对比（后台异步执行）。"""
from __future__ import annotations

import logging
import threading
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.db.models import EvalCase, EvalReport
from agenthub.db.session import get_session
from agenthub.eval.cases import ensure_preset_cases
from agenthub.eval.runner import PROGRESS, export_report, run_eval
from agenthub.gateway.auth import Principal, require_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/eval", tags=["eval"])

AB_ALLOWED_MODES = ("workflow", "plan_execute", "react", "supervisor")

# 进程内 A/B 任务状态与互斥锁：防止重复提交整批长跑任务
_AB_LOCK = threading.Lock()
_AB_STATE: dict = {"task_id": None, "status": "idle", "error": None}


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
    modes: list[str] = Field(
        default_factory=lambda: ["workflow", "plan_execute", "react", "supervisor"], min_length=1
    )
    enable_rag_options: list[bool] = Field(default_factory=lambda: [True, False], min_length=1)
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


def _sort_combos(combos: list[dict]) -> list[dict]:
    return sorted(combos, key=lambda x: x.get("overall_score") or 0.0, reverse=True)


def _execute_ab(
    task_id: str,
    modes: list[str],
    rag_options: list[bool],
    group_name: str | None,
) -> None:
    """后台线程执行完整 A/B 批次：独立 DB 会话，逐组落库并实时更新进度。"""
    pairs = [(mode, rag) for mode in modes for rag in rag_options]
    combos: list[dict] = []
    db: Session | None = None
    try:
        db = get_session()
        ensure_preset_cases(db)
        q = db.query(EvalCase).filter_by(enabled=True)
        if group_name:
            q = q.filter(EvalCase.group_name.like(f"{group_name}%"))
        case_total = q.count()

        for mode, rag in pairs:
            PROGRESS[task_id].update(
                {"current_mode": mode, "current_rag": rag, "case_done": 0, "case_total": case_total}
            )

            def _on_progress(done: int, total: int, _case_name: str) -> None:
                PROGRESS[task_id].update({"case_done": done, "case_total": total})

            res = run_eval(
                db,
                run_name=f"A/B mode={mode} rag={rag}",
                mode=mode,
                enable_rag=rag,
                group_name=group_name,
                extra_config={"ab_batch_id": task_id},
                on_progress=_on_progress,
            )
            combos.append(
                {
                    "mode": mode,
                    "enable_rag": rag,
                    "overall_score": res["summary"]["overall_score"],
                    "p95_latency_ms": res["summary"]["p95_latency_ms"],
                    "tool_arg_accuracy": res["summary"]["tool_arg_accuracy"],
                    "case_count": res["summary"].get("case_count"),
                    "report_id": res["reportId"],
                }
            )
            ranked = _sort_combos(combos)
            PROGRESS[task_id].update(
                {"done": len(combos), "combinations": ranked, "best": ranked[0] if ranked else None}
            )

        ranked = _sort_combos(combos)
        PROGRESS[task_id].update({"status": "done", "done": len(pairs), "combinations": ranked, "best": ranked[0] if ranked else None})
        with _AB_LOCK:
            _AB_STATE.update({"status": "done", "error": None})
    except Exception as exc:  # noqa: BLE001
        logger.exception("A/B 对比后台任务失败 task_id=%s", task_id)
        if db is not None:
            db.rollback()
        ranked = _sort_combos(combos)
        # 保留已完成的组合结果，已落库的单组报告也不会丢失
        PROGRESS[task_id].update(
            {"status": "error", "error": str(exc)[:500], "combinations": ranked, "best": ranked[0] if ranked else None}
        )
        with _AB_LOCK:
            _AB_STATE.update({"status": "error", "error": str(exc)[:500]})
    finally:
        if db is not None:
            db.close()


def _latest_ab_from_db(db: Session) -> tuple[str | None, list[dict]]:
    """进程重启后从已落库的单组报告中恢复最近一个批次（按 ab_batch_id 归组）。"""
    rows = (
        db.query(EvalReport)
        .filter(EvalReport.run_name.like("A/B mode=%"))
        .order_by(EvalReport.created_at.desc())
        .limit(200)
        .all()
    )
    batch_id = next((r.config_json.get("ab_batch_id") for r in rows if r.config_json.get("ab_batch_id")), None)
    if not batch_id:
        return None, []
    combos = [
        {
            "mode": r.config_json.get("mode"),
            "enable_rag": r.config_json.get("enable_rag"),
            "overall_score": r.summary_json.get("overall_score"),
            "p95_latency_ms": r.summary_json.get("p95_latency_ms"),
            "tool_arg_accuracy": r.summary_json.get("tool_arg_accuracy"),
            "case_count": r.summary_json.get("case_count"),
            "report_id": r.report_id,
        }
        for r in rows
        if r.config_json.get("ab_batch_id") == batch_id
    ]
    return batch_id, _sort_combos(combos)


@router.post("/ab", status_code=202)
def ab_compare(
    body: ABRequest,
    principal: Principal = Depends(require_admin),
) -> dict:
    """提交四模式 A/B + RAG 开关对比到后台线程，立即返回 taskId 供前端轮询。"""
    invalid = [m for m in body.modes if m not in AB_ALLOWED_MODES]
    if invalid:
        raise HTTPException(400, f"不支持的编排模式：{', '.join(invalid)}")

    with _AB_LOCK:
        if _AB_STATE["status"] == "running":
            raise HTTPException(409, "已有四模式 A/B 对比任务正在运行中，请等待完成或刷新页面查看实时进度")
        task_id = str(uuid.uuid4())
        pairs = [(m, rag) for m in body.modes for rag in body.enable_rag_options]
        PROGRESS[task_id] = {
            "taskId": task_id,
            "kind": "ab",
            "status": "running",
            "done": 0,
            "total": len(pairs),
            "case_done": 0,
            "case_total": 0,
            "current_mode": pairs[0][0],
            "current_rag": pairs[0][1],
            "combinations": [],
            "best": None,
            "error": None,
        }
        _AB_STATE.update({"task_id": task_id, "status": "running", "error": None})

    t = threading.Thread(
        target=_execute_ab,
        args=(task_id, body.modes, body.enable_rag_options, body.group_name),
        name=f"eval-ab-{task_id[:8]}",
        daemon=True,
    )
    t.start()
    return {"taskId": task_id, "status": "running", "total": len(pairs)}


@router.get("/ab/status")
def ab_status(
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """查询 A/B 运行进度与结果；无进程内任务（如重启后）时从数据库恢复最近批次。"""
    with _AB_LOCK:
        task_id = _AB_STATE["task_id"]
        state_status = _AB_STATE["status"]

    if task_id and task_id in PROGRESS:
        prog = PROGRESS[task_id]
        combos = prog.get("combinations") or []
        return {
            "taskId": task_id,
            "status": prog.get("status", state_status),
            "done": prog.get("done", 0),
            "total": prog.get("total", 0),
            "progress": dict(prog),
            "combinations": combos,
            "best": prog.get("best") or (combos[0] if combos else None),
            "error": prog.get("error"),
        }

    batch_id, combos = _latest_ab_from_db(db)
    return {
        "taskId": batch_id,
        "status": "done" if combos else "idle",
        "done": len(combos),
        "total": len(combos),
        "progress": None,
        "combinations": combos,
        "best": combos[0] if combos else None,
        "error": None,
    }
