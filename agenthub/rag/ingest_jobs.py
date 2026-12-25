"""知识库入库任务队列：以 knowledge_doc.status 为持久状态，固定工作线程消费，失败可重试、重启可恢复。"""
from __future__ import annotations

import logging
import queue
import threading

from sqlalchemy import update
from sqlalchemy.orm import Session

from agenthub.db.models import KnowledgeDoc, utcnow
from agenthub.db.session import get_session
from agenthub.rag.ingest import ingest_doc

logger = logging.getLogger("agenthub.ingest_jobs")

WORKER_COUNT = 2
_QUEUE: queue.Queue[str | None] = queue.Queue()
_WORKERS: list[threading.Thread] = []
_LOCK = threading.Lock()
_STARTED = False


def start_workers(count: int = WORKER_COUNT) -> None:
    """幂等启动固定数量后台工作线程（守护线程，随进程退出）。"""
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        for i in range(count):
            thread = threading.Thread(target=_worker, name=f"kb-ingest-{i}", daemon=True)
            thread.start()
            _WORKERS.append(thread)
        _STARTED = True


def stop_workers(timeout: float = 5.0) -> None:
    """发送退出哨兵并等待工作线程收尾（测试/进程关闭用）。"""
    global _STARTED
    with _LOCK:
        if not _STARTED:
            return
        for _ in _WORKERS:
            _QUEUE.put(None)
        for thread in _WORKERS:
            thread.join(timeout=timeout)
        _WORKERS.clear()
        _STARTED = False


def reset_jobs(timeout: float = 5.0) -> None:
    """停止工作线程并清空待处理队列（测试夹具隔离用）。"""
    stop_workers(timeout=timeout)
    while True:
        try:
            _QUEUE.get_nowait()
            _QUEUE.task_done()
        except queue.Empty:
            break


def enqueue(doc_ids: list[str]) -> None:
    """文档需已落库且 status=pending；重复入队由领取时的原子状态校验去重。"""
    if not doc_ids:
        return
    start_workers()
    for doc_id in doc_ids:
        _QUEUE.put(doc_id)


def schedule_doc(db: Session, doc: KnowledgeDoc) -> None:
    """将文档置为 pending（清空失败原因）并加入后台入库队列。"""
    doc.status = "pending"
    doc.error_message = ""
    doc.updated_at = utcnow()
    db.commit()
    enqueue([doc.doc_id])


def recover_pending(db: Session) -> int:
    """启动恢复：把崩溃遗留的 processing 重置为 pending，并把全部 pending 重新入队。"""
    db.execute(
        update(KnowledgeDoc)
        .where(KnowledgeDoc.status == "processing")
        .values(status="pending", updated_at=utcnow())
    )
    db.commit()
    doc_ids = [row[0] for row in db.query(KnowledgeDoc.doc_id).filter_by(status="pending").all()]
    enqueue(doc_ids)
    return len(doc_ids)


def _claim(db: Session, doc_id: str) -> bool:
    """原子领取：仅 pending → processing 的单个任务成功，避免重复消费。"""
    result = db.execute(
        update(KnowledgeDoc)
        .where(KnowledgeDoc.doc_id == doc_id, KnowledgeDoc.status == "pending")
        .values(status="processing", error_message="", updated_at=utcnow())
    )
    db.commit()
    return int(getattr(result, "rowcount", 0) or 0) == 1


def _run_job(doc_id: str) -> None:
    db = get_session()
    try:
        if not _claim(db, doc_id):
            return
        doc = db.get(KnowledgeDoc, doc_id)
        if doc is None:
            return
        try:
            ingest_doc(db, doc, force=True)
        except Exception as exc:
            # ingest_doc 已落 failed + error_message；管理面可手动重新嵌入重试
            logger.warning("知识文档 %s 入库失败：%s", doc_id, exc)
            return
        from agenthub.api.deps import get_cache

        get_cache().invalidate("kb")
    except Exception:
        logger.exception("知识文档入库任务异常：%s", doc_id)
    finally:
        db.close()


def _worker() -> None:
    while True:
        doc_id = _QUEUE.get()
        try:
            if doc_id is None:
                return
            _run_job(doc_id)
        finally:
            _QUEUE.task_done()
