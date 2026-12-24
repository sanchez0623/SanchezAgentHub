"""分级异常处理：单步超时 → 指数退避重试 → 小模型重抽参数 → 降级固定 DAG → dead_letter + 告警。"""
from __future__ import annotations

import random
import time
from collections.abc import Callable

from agenthub.db.models import DeadLetter
from agenthub.db.session import session_scope


def retry_with_backoff(fn: Callable, *, max_retries: int = 2, base: float = 0.2) -> tuple[bool, object, int]:
    for attempt in range(max_retries + 1):
        try:
            return True, fn(), attempt
        except Exception as exc:
            if attempt >= max_retries:
                return False, exc, attempt
            time.sleep(min(base * (2**attempt), 1.5) + random.uniform(0, 0.1))
    return False, RuntimeError("unreachable"), max_retries


def write_dead_letter(*, trace_id: str, session_id: str, stage: str, err_code: str, payload: dict) -> None:
    with session_scope() as db:
        db.add(
            DeadLetter(
                trace_id=trace_id,
                session_id=session_id,
                stage=stage,
                err_code=err_code,
                payload_json=payload,
                resolved=False,
            )
        )
        db.commit()
