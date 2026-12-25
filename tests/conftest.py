"""测试夹具：每个测试使用独立临时 SQLite 文件库，保证 session_scope 跨会话可见。"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ["AGENTHUB_OFFLINE_MODEL"] = "1"
os.environ["AGENTHUB_ENV"] = "test"
# 单测/集成测试保持离线确定性，不依赖外部嵌入服务
os.environ["AGENTHUB_EMBEDDING_PROVIDER"] = "local-hash"
os.environ["AGENTHUB_EMBEDDING_AUTO_ACTIVATE"] = "false"


def _fresh_db(tmp_path: Path) -> None:
    from agenthub.config import get_settings
    from agenthub.db.session import init_db

    db_url = f"sqlite:///{tmp_path / f'agenthub-{uuid.uuid4().hex}.db'}"
    os.environ["AGENTHUB_DATABASE_URL"] = db_url
    get_settings.cache_clear()
    import agenthub.db.session as db_session

    if db_session._engine is not None:
        db_session._engine.dispose()
    db_session._engine = None
    db_session._SessionFactory = None
    import agenthub.api.deps as api_deps

    api_deps._CACHE = None
    import agenthub.rag.embeddings as embeddings

    embeddings._STORE = None
    # 清理上一用例遗留的后台入库线程/队列，避免跨库污染
    from agenthub.rag.ingest_jobs import reset_jobs

    reset_jobs()
    init_db()
    from agenthub.api.deps import get_db
    from agenthub.eval.cases import ensure_preset_cases
    from agenthub.rag.ingest import ingest_all

    gen = get_db()
    session = next(gen)
    try:
        ingest_all(session)
        ensure_preset_cases(session)
    finally:
        gen.close()


@pytest.fixture
def db(tmp_path):
    _fresh_db(tmp_path)
    from agenthub.db.session import get_session

    session = get_session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(tmp_path):
    _fresh_db(tmp_path)
    from agenthub.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def user_principal():
    from agenthub.gateway.auth import Principal

    return Principal(
        user_id="test-user", role="user", dept="华南", display_name="测试用户",
        scopes=frozenset({"chat:use", "data:read", "kb:read", "ops:write", "ticket:read", "ticket:write"}),
    )


@pytest.fixture
def admin_principal():
    from agenthub.gateway.auth import Principal

    return Principal(
        user_id="test-admin", role="admin", dept="ALL", display_name="测试管理员",
        scopes=frozenset(
            {
                "chat:use", "data:read", "kb:read", "kb:write", "ops:write", "ticket:read",
                "ticket:write", "notify:send", "approval:decide", "audit:read", "eval:run", "mcp:use",
            }
        ),
    )
