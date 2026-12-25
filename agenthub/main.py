"""AgentHub FastAPI 网关入口：L1 治理 + L2 编排 + L3 能力层 API。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from agenthub.api.routes import (
    approvals,
    audit,
    auth,
    chat,
    customers,
    eval,
    kb,
    mcp,
    metrics,
    tickets,
    tools,
)
from agenthub.config import get_settings
from agenthub.db.session import init_db
from agenthub.eval.cases import ensure_preset_cases
from agenthub.gateway.middleware import GovernanceMiddleware, SlidingWindowLimiter
from agenthub.observability.telemetry import init_telemetry
from agenthub.rag.ingest import ingest_all


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio

    from agenthub.rag.ingest_jobs import recover_pending, start_workers, stop_workers

    def _bootstrap() -> None:
        from agenthub.db.session import get_session
        from agenthub.rag.providers import EmbeddingProfileRegistry

        init_db()
        with get_session() as db:
            EmbeddingProfileRegistry(db).ensure_from_settings()
            ingest_all(db)
            ensure_preset_cases(db)
            # 可恢复异步入库：启动工作线程并恢复上次崩溃遗留的 pending/processing 文档
            start_workers()
            recover_pending(db)

    init_telemetry()
    await asyncio.to_thread(_bootstrap)
    try:
        yield
    finally:
        stop_workers()


app = FastAPI(
    title="AgentHub · 企业内部智能体平台",
    version="1.1.3",
    description="企业级 Agent 运行时（编排 + 工具 + 权限 + 评测）+ 运营哨兵 OpsSentry 业务闭环",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GovernanceMiddleware)
app.state.limiter = SlidingWindowLimiter(get_settings().rate_limit_per_min)

for router in (
    auth.router,
    chat.router,
    tools.router,
    approvals.router,
    tickets.router,
    audit.router,
    kb.router,
    eval.router,
    metrics.router,
    customers.router,
    mcp.router,
):
    app.include_router(router)


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok", "service": "agenthub-api", "version": "1.1.3"}


@app.get("/api/scenario", tags=["system"])
def scenario() -> dict:
    from apps.ops_sentry.config import SCENARIO

    return SCENARIO


# 生产构建后由 agenthub-web 同源托管前端静态资源
_web_dist = Path(__file__).resolve().parent.parent / "web" / "dist"
if _web_dist.exists():
    app.mount("/assets", StaticFiles(directory=str(_web_dist / "assets")), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        candidate = _web_dist / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(_web_dist / "index.html"))
