"""Checkpointer：MySQL/SQLite 持久化 + Redis 热缓存，支持进程重启后从断点恢复。"""
from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from agenthub.cache.layers import CacheLayers
from agenthub.db.models import WorkflowCheckpoint


class Checkpointer:
    def __init__(self, db: Session, cache: CacheLayers | None = None) -> None:
        self.db = db
        self.cache = cache or CacheLayers()

    def save(self, thread_id: str, state: Mapping[str, Any], *, parent_id: str | None = None) -> str:
        cp_id = uuid.uuid4().hex
        row = WorkflowCheckpoint(
            thread_id=thread_id,
            checkpoint_id=cp_id,
            parent_id=parent_id,
            state_json=json.loads(json.dumps(state, default=str)),
            node=state.get("node", ""),
            status=state.get("status", "running"),
        )
        self.db.add(row)
        self.db.commit()
        self.cache.put_checkpoint_hot(thread_id, dict(state))
        return cp_id

    def load_latest(self, thread_id: str) -> dict | None:
        row = (
            self.db.query(WorkflowCheckpoint)
            .filter_by(thread_id=thread_id)
            .order_by(WorkflowCheckpoint.id.desc())
            .first()
        )
        if row:
            return dict(row.state_json)
        return self.cache.get_checkpoint_hot(thread_id)

    def history(self, thread_id: str) -> list[dict]:
        rows = (
            self.db.query(WorkflowCheckpoint)
            .filter_by(thread_id=thread_id)
            .order_by(WorkflowCheckpoint.id.asc())
            .all()
        )
        return [
            {
                "checkpoint_id": r.checkpoint_id,
                "parent_id": r.parent_id,
                "node": r.node,
                "status": r.status,
                "created_at": str(r.created_at),
            }
            for r in rows
        ]
