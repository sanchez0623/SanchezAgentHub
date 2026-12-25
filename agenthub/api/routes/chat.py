"""聊天接口：SSE 六类事件流 + 会话/消息游标分页 + 断点恢复事件回放。"""
from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db, get_registry
from agenthub.cache.layers import CacheLayers
from agenthub.db.models import Approval, MessageRow, SessionRow
from agenthub.db.repository import audit, cursor_page
from agenthub.db.session import get_session
from agenthub.gateway.auth import Principal, get_current_principal
from agenthub.observability.telemetry import new_trace_id
from agenthub.orchestrator.events import sse
from agenthub.orchestrator.graph import AgentGraph, build_initial_state
from agenthub.tools.registry import ToolRegistry

router = APIRouter(prefix="/api/chat", tags=["chat"])

RESUMED_EVENTS: dict[str, list[tuple[str, dict]]] = {}


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None
    orchestrationMode: str | None = None
    enable_rag: bool = True


def _stream(
    db: Session,
    principal: Principal,
    cache: CacheLayers,
    registry: ToolRegistry,
    body: ChatRequest,
    trace_id: str,
) -> Generator[str, None, None]:
    try:
        state, decision = build_initial_state(
            db,
            principal,
            body.query,
            session_id=body.session_id,
            explicit_mode=body.orchestrationMode,
            trace_id=trace_id,
        )
        graph = AgentGraph(db, principal, cache, registry, enable_rag=body.enable_rag)
        for event, data in graph.run(state, decision):
            yield sse(event, data)
    except Exception as exc:
        yield sse("error", {"code": "ORCHESTRATION_ERROR", "message": str(exc)[:400], "trace_id": trace_id})
    finally:
        db.close()


@router.post("")
def chat(
    body: ChatRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    cache: CacheLayers = Depends(get_cache),
    registry: ToolRegistry = Depends(get_registry),
) -> StreamingResponse:
    principal.require("chat:use")
    db = get_session()
    trace_id = getattr(request.state, "trace_id", "") or new_trace_id()
    return StreamingResponse(
        _stream(db, principal, cache, registry, body, trace_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions")
def list_sessions(
    cursor: str | None = None,
    limit: int = 20,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    rows, next_cursor = cursor_page(
        db, SessionRow, limit=limit, cursor=cursor, user_id=principal.user_id,
        extra_filters=[SessionRow.status != "deleted"],
    )
    return {
        "items": [
            {
                "session_id": r.session_id,
                "title": r.title,
                "mode": r.mode,
                "status": r.status,
                "created_at": str(r.created_at),
                "updated_at": str(r.updated_at),
            }
            for r in rows
        ],
        "next_cursor": next_cursor,
    }


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: str,
    cursor: str | None = None,
    limit: int = 50,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(SessionRow).filter_by(session_id=session_id, user_id=principal.user_id).first()
    if not row or row.status == "deleted":
        raise HTTPException(404, "会话不存在或无权访问")
    # 消息游标按 id 升序返回，避免深 OFFSET
    q = db.query(MessageRow).filter(MessageRow.session_id == session_id)
    if cursor:
        try:
            q = q.filter(MessageRow.id > int(cursor))
        except ValueError:
            pass
    rows = q.order_by(MessageRow.id.asc()).limit(min(limit, 100)).all()
    return {
        "items": [
            {
                "id": r.id,
                "role": r.role,
                "content": r.content,
                "citations": r.citations_json,
                "trace_id": r.trace_id,
                "created_at": str(r.created_at),
            }
            for r in rows
        ],
        "next_cursor": str(rows[-1].id) if len(rows) >= min(limit, 100) else None,
    }


@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    """软删除会话：隐藏会话视图；关联待审审批联动撤回（不物理删除），已审记录与审计完整保留。"""
    principal.require("chat:use")
    row = db.query(SessionRow).filter_by(session_id=session_id, user_id=principal.user_id).first()
    if not row or row.status == "deleted":
        raise HTTPException(404, "会话不存在或无权访问")

    now = datetime.now(UTC).replace(tzinfo=None)
    pending_rows = (
        db.query(Approval)
        .filter_by(session_id=session_id, status="pending")
        .with_for_update()
        .all()
    )
    for ap in pending_rows:
        ap.status = "cancelled"
        ap.decision_by = principal.user_id
        ap.decision_note = "会话已删除，发起人撤回审批（未执行写操作）"
        ap.decided_at = now

    row.status = "deleted"
    db.commit()
    audit(
        db,
        action="chat.session.delete",
        user_id=principal.user_id,
        role=principal.role,
        resource=session_id,
        detail={
            "title": row.title,
            "withdrawn_approvals": len(pending_rows),
            "approval_ids": [ap.approval_id for ap in pending_rows],
        },
    )
    return {
        "session_id": session_id,
        "deleted": True,
        "withdrawn_approvals": len(pending_rows),
    }


@router.get("/resume/{thread_id}")
def resume_events(thread_id: str, principal: Principal = Depends(get_current_principal)) -> StreamingResponse:
    events = RESUMED_EVENTS.get(thread_id)
    if not events:
        raise HTTPException(404, "无可回放的恢复事件")
    return StreamingResponse(
        (sse(event, data) for event, data in events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )
