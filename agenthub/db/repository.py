"""游标分页与常用仓储操作：禁止深 OFFSET，统一走 (created_at, id) 游标。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import and_, desc, func, or_, text
from sqlalchemy.orm import Session

from agenthub.db.models import AuditLog, MessageRow, ToolCallLog


def cursor_page(
    db: Session,
    model: Any,
    *,
    limit: int = 20,
    cursor: str | None = None,
    user_id: str | None = None,
    extra_filters: list | None = None,
) -> tuple[list, str | None]:
    """游标格式：'<created_at_iso>|<id>'；按 created_at DESC, id DESC 稳定排序。"""
    limit = max(1, min(limit, 100))
    pk_col = getattr(model, "id", None) or model.__mapper__.primary_key[0]
    clauses: list = []
    if user_id is not None and hasattr(model, "user_id"):
        clauses.append(model.user_id == user_id)
    for c in extra_filters or []:
        clauses.append(c)
    if cursor:
        try:
            ts_str, pk_str = cursor.split("|", 1)
            ts = datetime.fromisoformat(ts_str)
            # (created_at, pk) < (ts, pk_str) 字典序游标条件，避免深 OFFSET
            if isinstance(getattr(pk_col.type, "python_type", int), int):
                pk: Any = int(pk_str)
            else:
                pk = pk_str
            clauses.append(or_(model.created_at < ts, and_(model.created_at == ts, pk_col < pk)))
        except (ValueError, AttributeError):
            pass
    q = db.query(model)
    if clauses:
        q = q.filter(*clauses)
    rows = q.order_by(desc(model.created_at), desc(pk_col)).limit(limit + 1).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = f"{last.created_at.isoformat()}|{getattr(last, pk_col.key)}"
    return page, next_cursor


def append_message(
    db: Session,
    session_id: str,
    role: str,
    content: str,
    *,
    citations: list | None = None,
    trace_id: str = "",
) -> None:
    db.add(
        MessageRow(
            session_id=session_id,
            role=role,
            content=content,
            citations_json=citations or [],
            trace_id=trace_id,
        )
    )
    db.commit()


def log_tool_call(
    db: Session,
    *,
    trace_id: str,
    session_id: str,
    tool_name: str,
    args: dict,
    result: dict,
    status: str,
    err_code: str | None = None,
    latency_ms: int = 0,
    retry_cnt: int = 0,
    caller: str = "",
) -> None:
    db.add(
        ToolCallLog(
            trace_id=trace_id,
            session_id=session_id,
            tool_name=tool_name,
            args_json=args,
            result_json=result,
            status=status,
            err_code=err_code,
            latency_ms=latency_ms,
            retry_cnt=retry_cnt,
            caller=caller,
        )
    )
    db.commit()


def audit(
    db: Session,
    *,
    action: str,
    trace_id: str = "",
    user_id: str = "",
    role: str = "",
    resource: str = "",
    detail: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            trace_id=trace_id,
            user_id=user_id,
            role=role,
            action=action,
            resource=resource,
            detail_json=detail or {},
        )
    )
    db.commit()


def tool_stats(db: Session) -> list[dict]:
    """命中 (tool_name, status, created_at) 覆盖索引的分组统计。"""
    rows = (
        db.query(
            ToolCallLog.tool_name,
            ToolCallLog.status,
            func.count(ToolCallLog.id).label("cnt"),
            func.avg(ToolCallLog.latency_ms).label("avg_ms"),
        )
        .group_by(ToolCallLog.tool_name, ToolCallLog.status)
        .all()
    )
    return [
        {"tool_name": r[0], "status": r[1], "count": int(r[2]), "avg_latency_ms": round(float(r[3] or 0), 1)}
        for r in rows
    ]


def explain_query(db: Session, stmt: Any) -> list[str]:
    """返回执行计划摘要，用于 EXPLAIN 前后对比（SQLite 为 QUERY PLAN）。"""
    compiled = stmt.statement.compile(db.bind, compile_kwargs={"literal_binds": True})
    prefix = "EXPLAIN QUERY PLAN " if db.get_bind().dialect.name == "sqlite" else "EXPLAIN "
    return [str(row[0]) for row in db.execute(text(prefix + str(compiled))).all()]
