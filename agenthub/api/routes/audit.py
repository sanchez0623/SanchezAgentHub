"""审计接口（Admin）：游标分页 + trace_id 追踪。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.db.models import AuditLog, ToolCallLog
from agenthub.db.repository import cursor_page
from agenthub.gateway.auth import Principal, require_admin

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(
    cursor: str | None = None,
    limit: int = 20,
    trace_id: str | None = None,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    filters = [AuditLog.trace_id == trace_id] if trace_id else []
    rows, next_cursor = cursor_page(db, AuditLog, limit=limit, cursor=cursor, extra_filters=filters)
    return {
        "items": [
            {
                "id": r.id,
                "trace_id": r.trace_id,
                "user_id": r.user_id,
                "role": r.role,
                "action": r.action,
                "resource": r.resource,
                "detail": r.detail_json,
                "created_at": str(r.created_at),
            }
            for r in rows
        ],
        "next_cursor": next_cursor,
    }


@router.get("/tool-calls")
def tool_calls(
    trace_id: str | None = None,
    limit: int = 50,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    q = db.query(ToolCallLog)
    if trace_id:
        q = q.filter_by(trace_id=trace_id)
    rows = q.order_by(ToolCallLog.id.desc()).limit(min(limit, 200)).all()
    return {
        "items": [
            {
                "id": r.id,
                "trace_id": r.trace_id,
                "session_id": r.session_id,
                "tool_name": r.tool_name,
                "args": r.args_json,
                "result": r.result_json,
                "status": r.status,
                "err_code": r.err_code,
                "latency_ms": r.latency_ms,
                "retry_cnt": r.retry_cnt,
                "created_at": str(r.created_at),
            }
            for r in rows
        ]
    }
