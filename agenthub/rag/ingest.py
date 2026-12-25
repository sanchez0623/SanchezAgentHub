"""离线入库：解析 → 父子语义分块 → 向量化 → 写 pgvector/本地向量 + MySQL 元数据。"""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from agenthub.db.models import KnowledgeChunk, KnowledgeDoc
from agenthub.rag.embeddings import get_vector_store
from agenthub.rag.providers import QueryEmbedder
from agenthub.rag.splitter import split_parent_child


def ingest_doc(db: Session, doc: KnowledgeDoc, *, force: bool = False) -> int:
    existing = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).count()
    if existing and not force:
        rebuild_index(db)
        return existing

    if force:
        for row in db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).all():
            get_vector_store().delete(row.chunk_id)
            db.delete(row)
        db.flush()

    chunks = split_parent_child(doc.content)
    today = date.today().isoformat()
    meta = {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "dept": doc.dept,
        "security_level": doc.security_level,
        "effective_from": doc.effective_from,
        "effective_to": doc.effective_to,
        "source_uri": doc.source_uri,
        "kb_id": doc.kb_id,
        "ingested_at": today,
    }
    embedder = QueryEmbedder(db)
    profile_id = embedder.registry.resolve().profile_id
    doc_id = doc.doc_id
    try:
        for c in chunks:
            vec = embedder.embed([doc.title + " " + c.content], security_level=doc.security_level)[0]
            row = KnowledgeChunk(
                doc_id=doc.doc_id,
                kb_id=doc.kb_id,
                chunk_idx=c.chunk_idx,
                parent_idx=c.parent_idx,
                content=c.content,
                metadata_json={**meta, "parent_idx": c.parent_idx},
                embedding_json=vec,
                profile_id=profile_id,
            )
            db.add(row)
            db.flush()
            get_vector_store().upsert(
                row.chunk_id,
                vec,
                {"kb_id": doc.kb_id, "doc_id": doc.doc_id, "metadata": row.metadata_json, "content": c.content},
            )
    except Exception as exc:
        # 半成品分片不落库；文档标记 failed + 原因，供管理面展示与重新嵌入重试
        message = str(exc).strip()[:500] or exc.__class__.__name__
        db.rollback()
        fresh = db.get(KnowledgeDoc, doc_id)
        if fresh is not None:
            fresh.status = "failed"
            fresh.error_message = message
            db.commit()
        raise
    doc.status = "embedded"
    doc.error_message = ""
    db.commit()
    return len(chunks)


def remove_doc(db: Session, doc: KnowledgeDoc) -> int:
    """删除文档及其全部分片与向量索引，返回删除的分片数。"""
    rows = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).all()
    store = get_vector_store()
    for row in rows:
        store.delete(row.chunk_id)
        db.delete(row)
    db.delete(doc)
    db.commit()
    return len(rows)


def rebuild_index(db: Session) -> int:
    rows = db.query(KnowledgeChunk).all()
    get_vector_store().load_from_rows(rows)
    return len(rows)


def ingest_all(db: Session, *, force: bool = False) -> int:
    """同步补齐尚未分块的历史/种子文档；进行中（pending/processing）文档由异步入库队列负责。"""
    total = 0
    for doc in db.query(KnowledgeDoc).filter_by(enabled=True).all():
        if doc.status in {"pending", "processing"}:
            continue
        total += ingest_doc(db, doc, force=force)
    return total
