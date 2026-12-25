"""人审接口（Admin）：待审列表与决策，决策后从 MySQL checkpoint 恢复执行。"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db
from agenthub.api.routes.chat import RESUMED_EVENTS
from agenthub.cache.layers import CacheLayers
from agenthub.db.models import Approval
from agenthub.db.repository import audit
from agenthub.gateway.auth import Principal, require_admin
from agenthub.orchestrator.graph import AgentGraph

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


class DecideRequest(BaseModel):
    decision: str  # approve | reject
    note: str = ""


@router.get("")
def list_approvals(
    status: str = "pending",
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    rows = (
        db.query(Approval)
        .filter_by(status=status)
        .order_by(Approval.created_at.desc())
        .limit(100)
        .all()
    )
    return {
        "items": [
            {
                "approval_id": r.approval_id,
                "thread_id": r.thread_id,
                "session_id": r.session_id,
                "trace_id": r.trace_id,
                "action": r.action,
                "tool_name": r.tool_name,
                "args": r.args_json,
                "reason": r.reason,
                "status": r.status,
                "decision_by": r.decision_by,
                "decision_note": r.decision_note,
                "created_at": str(r.created_at),
            }
            for r in rows
        ]
    }


@router.post("/decide")
def decide(
    approval_id: str,
    body: DecideRequest,
    principal: Principal = Depends(require_admin),
    cache: CacheLayers = Depends(get_cache),
    db: Session = Depends(get_db),
) -> dict:
    if body.decision not in {"approve", "reject"}:
        raise HTTPException(400, "decision 必须为 approve 或 reject")
    row = db.query(Approval).filter_by(approval_id=approval_id).first()
    if not row:
        raise HTTPException(404, "审批单不存在")
    if row.status != "pending":
        raise HTTPException(409, "审批单已决策或已撤回，不可重复操作")
    row.status = "approved" if body.decision == "approve" else "rejected"
    row.decision_by = principal.user_id
    row.decision_note = body.note
    row.decided_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    audit(
        db,
        action="approval.decide",
        trace_id=row.trace_id,
        user_id=principal.user_id,
        role=principal.role,
        resource=approval_id,
        detail={"decision": body.decision, "note": body.note},
    )
    graph = AgentGraph(db, principal, cache)
    events = graph.resume_from_approval(row, decision=body.decision, note=body.note, decided_by=principal.user_id)
    RESUMED_EVENTS[row.thread_id] = events
    return {
        "approval_id": approval_id,
        "decision": row.status,
        "thread_id": row.thread_id,
        "session_id": row.session_id,
        "events": [
            {"event": ev, "data": data} for ev, data in events
        ],
    }
