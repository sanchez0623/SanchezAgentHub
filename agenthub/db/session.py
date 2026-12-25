"""数据库引擎与会话工厂：本地 SQLite 零配置，生产 MySQL 8 通过环境变量切换。"""
from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from agenthub.config import get_settings
from agenthub.db.models import Base

_engine = None
_SessionFactory = None


def _make_engine():
    settings = get_settings()
    url = settings.database_url
    kwargs: dict = {"pool_pre_ping": True, "future": True}
    if url.startswith("sqlite"):
        get_settings().data_dir.mkdir(parents=True, exist_ok=True)
        kwargs["connect_args"] = {"check_same_thread": False}
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    else:
        engine = create_engine(url, pool_size=10, max_overflow=20, **kwargs)
    return engine


def get_engine():
    global _engine, _SessionFactory
    if _engine is None:
        _engine = _make_engine()
        _SessionFactory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def _ensure_legacy_columns(engine) -> None:
    """旧库平滑升级：补齐后续版本新增的列，避免已有 SQLite/MySQL 库升级失败。"""
    chunk_cols = {c["name"] for c in inspect(engine).get_columns("knowledge_chunk")}
    if "profile_id" not in chunk_cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE knowledge_chunk ADD COLUMN profile_id VARCHAR(64) DEFAULT 'local-hash-256'"))

    doc_cols = {c["name"] for c in inspect(engine).get_columns("knowledge_doc")}
    with engine.begin() as conn:
        if "status" not in doc_cols:
            conn.execute(text("ALTER TABLE knowledge_doc ADD COLUMN status VARCHAR(16) DEFAULT 'embedded'"))
        if "error_message" not in doc_cols:
            conn.execute(text("ALTER TABLE knowledge_doc ADD COLUMN error_message VARCHAR(512) DEFAULT ''"))
        if "updated_at" not in doc_cols:
            conn.execute(text("ALTER TABLE knowledge_doc ADD COLUMN updated_at DATETIME"))
            conn.execute(text("UPDATE knowledge_doc SET updated_at = created_at WHERE updated_at IS NULL"))


def init_db() -> None:
    """建表并注入演示种子数据（幂等）。"""
    from agenthub.db.seed import seed_all

    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_legacy_columns(engine)
    with get_session() as db:
        seed_all(db)


def get_session() -> Session:
    global _SessionFactory
    if _SessionFactory is None:
        get_engine()
    return _SessionFactory()  # type: ignore[misc]


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    db = get_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Generator[Session, None, None]:
    db = get_session()
    try:
        yield db
    finally:
        db.close()
