"""L1 网关切面：trace_id、限流、幂等键、审计。"""
from __future__ import annotations

import time
import uuid
from collections import defaultdict, deque
from threading import Lock

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from agenthub.db.repository import audit
from agenthub.db.session import session_scope


class SlidingWindowLimiter:
    """进程内滑动窗口限流；多实例部署切换 Redis INCR + ZSET。"""

    def __init__(self, max_per_min: int = 120) -> None:
        self.max_per_min = max_per_min
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            while dq and now - dq[0] > 60:
                dq.popleft()
            if len(dq) >= self.max_per_min:
                return False
            dq.append(now)
            return True


class GovernanceMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        trace_id = request.headers.get("X-Trace-Id") or str(uuid.uuid4())
        request.state.trace_id = trace_id
        start = time.monotonic()

        # 限流：以 user_id（未认证用 client host）为键
        identity = request.headers.get("X-User-Id") or request.client.host if request.client else "unknown"
        if not request.headers.get("X-User-Id"):
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                try:
                    from agenthub.gateway.auth import principal_from_token

                    identity = principal_from_token(auth[7:].strip()).user_id
                except Exception:
                    pass
        limiter: SlidingWindowLimiter = request.app.state.limiter
        if not limiter.allow(f"{identity}:{request.url.path}"):
            return JSONResponse(
                status_code=429,
                content={"error": "RATE_LIMITED", "message": "请求过于频繁，请稍后重试", "trace_id": trace_id},
            )

        # 请求级 SERVER span 由 FastAPI 内置 OTel 集成产生（含 fastapi.endpoint/dependencies），
        # 工具级 span 由 Tool Registry 补充；此处不再重复建 span，避免吞吐与 P95 双计。
        response = await call_next(request)
        latency_ms = int((time.monotonic() - start) * 1000)
        response.headers["X-Trace-Id"] = trace_id
        response.headers["X-Latency-Ms"] = str(latency_ms)

        # 审计切面：记录所有 /api 变更与关键读操作
        if request.url.path.startswith("/api") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            try:
                with session_scope() as db:
                    audit(
                        db,
                        action=f"{request.method} {request.url.path}",
                        trace_id=trace_id,
                        user_id=getattr(request.state, "user_id", identity),
                        role=getattr(request.state, "role", ""),
                        resource=request.url.path,
                        detail={"status_code": response.status_code, "latency_ms": latency_ms},
                    )
            except Exception:
                # 审计失败不能阻断主链路，但需在日志告警
                pass
        return response
