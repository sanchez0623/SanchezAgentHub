"""工单接口：状态机 Pending → Processing → Done，仅 Admin 可强制改状态。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.db.models import Ticket
from agenthub.db.repository import audit, cursor_page
from agenthub.gateway.auth import Principal, get_current_principal, require_admin
from agenthub.tools.builtin import TICKET_TRANSITIONS

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


class TicketCreate(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    description: str = ""
    region: str = "华南"
    metric: str = "refund_rate"
    priority: str = "P2"
    assignee: str = ""
    idempotency_key: str = ""


class StatusUpdate(BaseModel):
    status: str


@router.get("")
def list_tickets(
    cursor: str | None = None,
    limit: int = 20,
    status: str | None = None,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    filters = []
    if status:
        filters.append(Ticket.status == status)
    rows, next_cursor = cursor_page(db, Ticket, limit=limit, cursor=cursor, extra_filters=filters)
    return {
        "items": [
            {
                "ticket_id": r.ticket_id,
                "title": r.title,
                "description": r.description,
                "region": r.region,
                "metric": r.metric,
                "priority": r.priority,
                "assignee": r.assignee,
                "status": r.status,
                "created_by": r.created_by,
                "created_at": str(r.created_at),
            }
            for r in rows
        ],
        "next_cursor": next_cursor,
    }


@router.post("")
def create_ticket(
    body: TicketCreate,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    if body.idempotency_key:
        existing = db.query(Ticket).filter_by(idempotency_key=body.idempotency_key).first()
        if existing:
            return {"ticket_id": existing.ticket_id, "status": existing.status, "replay": True}
    row = Ticket(**body.model_dump(), status="Pending", created_by=principal.user_id)
    db.add(row)
    db.commit()
    return {"ticket_id": row.ticket_id, "status": row.status}


@router.put("/{ticket_id}/status")
def update_status(
    ticket_id: str,
    body: StatusUpdate,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    row = db.query(Ticket).filter_by(ticket_id=ticket_id).first()
    if not row:
        raise HTTPException(404, "工单不存在")
    allowed = TICKET_TRANSITIONS.get(row.status, set())
    if body.status not in allowed:
        raise HTTPException(400, f"非法状态流转：{row.status} → {body.status}，允许：{sorted(allowed)}")
    old = row.status
    row.status = body.status
    db.commit()
    audit(db, action="ticket.status", user_id=principal.user_id, role=principal.role, resource=ticket_id,
          detail={"from": old, "to": body.status})
    return {"ticket_id": ticket_id, "status": row.status}
