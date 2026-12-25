"""知识库接口：库列表/新建、上传解析、文档管理（列表/分片/编辑/重嵌/上下架/删除）、检索调试、召回评测与统计。"""
from __future__ import annotations

import re
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db
from agenthub.cache.layers import CacheLayers
from agenthub.db.models import KnowledgeBase, KnowledgeChunk, KnowledgeDoc, utcnow
from agenthub.gateway.auth import Principal, get_current_principal, require_admin
from agenthub.rag.ingest import ingest_all, remove_doc
from agenthub.rag.ingest_jobs import enqueue, schedule_doc
from agenthub.rag.retriever import HybridRetriever

router = APIRouter(prefix="/api/kb", tags=["knowledge"])

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SECURITY_LEVELS = {"L1", "L2", "L3"}
_EMBEDDING_MODEL_LABEL = "bge-m3 (本地确定性向量替身)"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BATCH_FILES = 20


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    kb_id: str | None = None
    top_k: int = 5
    enable_vector: bool = True
    enable_bm25: bool = True
    enable_rerank: bool = True
    threshold: float | None = None


class CreateDatabaseRequest(BaseModel):
    kb_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)


class UpdateDocRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    content: str | None = None
    dept: str | None = Field(default=None, max_length=64)
    security_level: str | None = None
    effective_from: str | None = None
    effective_to: str | None = None
    enabled: bool | None = None


def _iso(value) -> str:
    return value.isoformat() if value else ""


def _validate_effective(effective_from: str, effective_to: str) -> None:
    if not _DATE_RE.match(effective_from) or not _DATE_RE.match(effective_to):
        raise HTTPException(400, "有效期格式须为 YYYY-MM-DD")
    if effective_from > effective_to:
        raise HTTPException(400, "生效日期不能晚于失效日期")


def _can_read_doc(doc: KnowledgeDoc, principal: Principal) -> bool:
    if principal.role == "admin":
        return True
    if doc.security_level not in principal.allowed_security_levels():
        return False
    return doc.dept in ("ALL", principal.dept)


def _get_doc_or_404(db: Session, doc_id: str) -> KnowledgeDoc:
    doc = db.get(KnowledgeDoc, doc_id)
    if doc is None:
        raise HTTPException(404, f"文档不存在：{doc_id}")
    return doc


def _max_upload_label() -> str:
    return f"{MAX_UPLOAD_BYTES // (1024 * 1024)}MB"


def _extract_upload_text(raw: bytes, name: str) -> str:
    """解析上传文件为纯文本：PDF 走 PyMuPDF，其余按 UTF-8 文本读取。"""
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError(f"文档超过 {_max_upload_label()} 限制")
    if name.lower().endswith(".pdf"):
        try:
            try:
                import pymupdf as pdf_module
            except ImportError:  # 旧版 PyMuPDF 仅暴露 fitz 模块名
                import fitz as pdf_module  # type: ignore[no-redef]

            pdf = pdf_module.open(stream=raw, filetype="pdf")
            text = "\n".join(pdf.load_page(i).get_text() for i in range(pdf.page_count))
            pdf.close()
        except Exception as exc:
            raise ValueError(f"PDF 解析失败：{exc}") from exc
    else:
        text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        raise ValueError("文档内容为空")
    return text.strip()


def _doc_summary(doc: KnowledgeDoc, chunk_count: int) -> dict:
    return {
        "doc_id": doc.doc_id,
        "kb_id": doc.kb_id,
        "title": doc.title,
        "dept": doc.dept,
        "security_level": doc.security_level,
        "effective_from": doc.effective_from,
        "effective_to": doc.effective_to,
        "source_uri": doc.source_uri,
        "enabled": bool(doc.enabled),
        "status": doc.status or "embedded",
        "error_message": doc.error_message or "",
        "chunk_count": int(chunk_count),
        "created_at": _iso(doc.created_at),
        "updated_at": _iso(doc.updated_at or doc.created_at),
    }


@router.get("/databases")
def databases(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    bases = db.query(KnowledgeBase).order_by(KnowledgeBase.created_at).all()
    doc_rows = (
        db.query(KnowledgeDoc.kb_id, func.count(KnowledgeDoc.doc_id))
        .filter(KnowledgeDoc.enabled.is_(True))
        .group_by(KnowledgeDoc.kb_id)
        .all()
    )
    chunk_rows = (
        db.query(KnowledgeDoc.kb_id, func.count(KnowledgeChunk.chunk_id))
        .join(KnowledgeChunk, KnowledgeChunk.doc_id == KnowledgeDoc.doc_id)
        .filter(KnowledgeDoc.enabled.is_(True))
        .group_by(KnowledgeDoc.kb_id)
        .all()
    )
    doc_counts = {kb: int(cnt) for kb, cnt in doc_rows}
    chunk_counts = {kb: int(cnt) for kb, cnt in chunk_rows}

    items: list[dict] = []
    seen: set[str] = set()
    for base in bases:
        seen.add(base.kb_id)
        items.append(
            {
                "kb_id": base.kb_id,
                "name": base.name,
                "description": base.description,
                "doc_count": doc_counts.get(base.kb_id, 0),
                "chunk_count": chunk_counts.get(base.kb_id, 0),
                "embedding_model": _EMBEDDING_MODEL_LABEL,
            }
        )
    # 兼容历史数据：文档里出现但未登记元数据的 kb_id 也列出
    for kb in sorted(set(doc_counts) | set(chunk_counts)):
        if kb in seen:
            continue
        items.append(
            {
                "kb_id": kb,
                "name": kb,
                "description": "",
                "doc_count": doc_counts.get(kb, 0),
                "chunk_count": chunk_counts.get(kb, 0),
                "embedding_model": _EMBEDDING_MODEL_LABEL,
            }
        )
    return {"items": items}


@router.post("/databases", status_code=201)
def create_database(
    body: CreateDatabaseRequest,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    if db.get(KnowledgeBase, body.kb_id) is not None:
        raise HTTPException(409, f"知识库 {body.kb_id} 已存在")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "知识库名称不能为空")
    base = KnowledgeBase(kb_id=body.kb_id, name=name, description=body.description.strip())
    db.add(base)
    db.commit()
    return {
        "kb_id": base.kb_id,
        "name": base.name,
        "description": base.description,
        "doc_count": 0,
        "chunk_count": 0,
    }


@router.get("/docs")
def list_docs(
    kb_id: str | None = None,
    include_disabled: bool = True,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    query = db.query(KnowledgeDoc)
    if kb_id:
        query = query.filter(KnowledgeDoc.kb_id == kb_id)
    if not include_disabled:
        query = query.filter(KnowledgeDoc.enabled.is_(True))
    docs = query.order_by(KnowledgeDoc.updated_at.desc(), KnowledgeDoc.created_at.desc()).all()
    if principal.role != "admin":
        docs = [d for d in docs if _can_read_doc(d, principal)]

    doc_ids = [d.doc_id for d in docs]
    chunk_counts: dict[str, int] = {}
    if doc_ids:
        rows = (
            db.query(KnowledgeChunk.doc_id, func.count(KnowledgeChunk.chunk_id))
            .filter(KnowledgeChunk.doc_id.in_(doc_ids))
            .group_by(KnowledgeChunk.doc_id)
            .all()
        )
        chunk_counts = {doc_id: int(cnt) for doc_id, cnt in rows}
    items = [_doc_summary(d, chunk_counts.get(d.doc_id, 0)) for d in docs]
    return {"items": items, "total": len(items)}


@router.get("/docs/{doc_id}")
def get_doc(
    doc_id: str,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    doc = _get_doc_or_404(db, doc_id)
    if not _can_read_doc(doc, principal):
        raise HTTPException(403, "无权查看该文档")
    chunk_count = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).count()
    data = _doc_summary(doc, chunk_count)
    data["content"] = doc.content
    return data


@router.get("/docs/{doc_id}/chunks")
def list_doc_chunks(
    doc_id: str,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    doc = _get_doc_or_404(db, doc_id)
    if not _can_read_doc(doc, principal):
        raise HTTPException(403, "无权查看该文档分片")
    rows = (
        db.query(KnowledgeChunk)
        .filter_by(doc_id=doc.doc_id)
        .order_by(KnowledgeChunk.chunk_idx)
        .all()
    )
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "kb_id": doc.kb_id,
        "chunk_count": len(rows),
        "items": [
            {
                "chunk_id": r.chunk_id,
                "chunk_idx": r.chunk_idx,
                "parent_idx": r.parent_idx,
                "content": r.content,
                "profile_id": r.profile_id,
                "created_at": _iso(r.created_at),
            }
            for r in rows
        ],
    }


@router.patch("/docs/{doc_id}")
def update_doc(
    doc_id: str,
    body: UpdateDocRequest,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
    cache: CacheLayers = Depends(get_cache),
) -> dict:
    doc = _get_doc_or_404(db, doc_id)
    data = body.model_dump(exclude_unset=True)
    for required_field in ("title", "content", "dept", "security_level", "effective_from", "effective_to"):
        if required_field in data and data[required_field] is None:
            raise HTTPException(400, f"{required_field} 不能为空")

    if "title" in data:
        data["title"] = str(data["title"]).strip()
        if not data["title"]:
            raise HTTPException(400, "标题不能为空")
    if "content" in data:
        data["content"] = str(data["content"]).strip()
        if not data["content"]:
            raise HTTPException(400, "文档内容不能为空")
    if "dept" in data:
        data["dept"] = str(data["dept"]).strip()
        if not data["dept"]:
            raise HTTPException(400, "部门不能为空")
    if "security_level" in data and data["security_level"] not in _SECURITY_LEVELS:
        raise HTTPException(400, "security_level 仅支持 L1 / L2 / L3")
    if "effective_from" in data or "effective_to" in data:
        _validate_effective(
            data.get("effective_from", doc.effective_from),
            data.get("effective_to", doc.effective_to),
        )

    content_changed = "content" in data and data["content"] != doc.content
    title_changed = "title" in data and data["title"] != doc.title
    reembed = content_changed or title_changed
    if reembed and doc.status in {"pending", "processing"}:
        raise HTTPException(409, "文档正在解析或嵌入中，请等待完成后再编辑标题/正文")
    for field, value in data.items():
        if field == "enabled":
            if value is not None:
                doc.enabled = bool(value)
            continue
        setattr(doc, field, value)
    doc.updated_at = utcnow()

    if reembed:
        # 标题参与向量化文本，改动后与正文一样需要后台重嵌
        schedule_doc(db, doc)
        chunks = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).count()
    else:
        db.commit()
        chunks = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).count()
    cache.invalidate("kb")

    result = _doc_summary(doc, chunks)
    result["reembedded"] = reembed
    return result


@router.post("/docs/{doc_id}/reembed", status_code=202)
def reembed_doc(
    doc_id: str,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    doc = _get_doc_or_404(db, doc_id)
    if doc.status in {"pending", "processing"}:
        raise HTTPException(409, "文档正在解析或嵌入中，请稍后再试")
    schedule_doc(db, doc)
    return {"doc_id": doc.doc_id, "status": doc.status, "message": "已提交后台重新嵌入"}


@router.delete("/docs/{doc_id}")
def delete_doc(
    doc_id: str,
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
    cache: CacheLayers = Depends(get_cache),
) -> dict:
    doc = _get_doc_or_404(db, doc_id)
    chunks = remove_doc(db, doc)
    cache.invalidate("kb")
    return {"doc_id": doc_id, "deleted": True, "chunks": chunks}


@router.post("/upload", status_code=202)
async def upload(
    file: UploadFile = File(...),
    title: str = Form(""),
    kb_id: str = Form("ops-sop"),
    dept: str = Form("ALL"),
    security_level: str = Form("L1"),
    effective_from: str = Form("2020-01-01"),
    effective_to: str = Form("2099-12-31"),
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    raw = await file.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"文档超过 {_max_upload_label()} 限制")
    if security_level not in _SECURITY_LEVELS:
        raise HTTPException(400, "security_level 仅支持 L1 / L2 / L3")
    _validate_effective(effective_from, effective_to)
    name = file.filename or "upload.txt"
    try:
        text = _extract_upload_text(raw, name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if db.get(KnowledgeBase, kb_id) is None:
        # 显式上传到未登记的知识库时自动登记，列表中可见
        db.add(KnowledgeBase(kb_id=kb_id, name=kb_id, description="上传自动创建"))
    doc = KnowledgeDoc(
        kb_id=kb_id,
        title=title or name,
        content=text,
        dept=dept,
        security_level=security_level,
        effective_from=effective_from,
        effective_to=effective_to,
        source_uri=f"upload://{kb_id}/{name}",
        status="pending",
        error_message="",
    )
    db.add(doc)
    db.commit()
    enqueue([doc.doc_id])
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "status": "pending",
        "message": "已提交后台解析与嵌入",
    }


@router.post("/upload/batch", status_code=202)
async def upload_batch(
    files: list[UploadFile] = File(...),
    kb_id: str = Form("ops-sop"),
    dept: str = Form("ALL"),
    security_level: str = Form("L1"),
    effective_from: str = Form("2020-01-01"),
    effective_to: str = Form("2099-12-31"),
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    """批量导入：逐文件解析校验后建 pending 文档并统一入队后台嵌入，返回逐条受理明细。"""
    if not files:
        raise HTTPException(400, "请至少选择一个文件")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(400, f"单次最多导入 {MAX_BATCH_FILES} 个文件")
    if security_level not in _SECURITY_LEVELS:
        raise HTTPException(400, "security_level 仅支持 L1 / L2 / L3")
    _validate_effective(effective_from, effective_to)
    if db.get(KnowledgeBase, kb_id) is None:
        db.add(KnowledgeBase(kb_id=kb_id, name=kb_id, description="上传自动创建"))
        db.commit()

    items: list[dict] = []
    accepted = 0
    accepted_ids: list[str] = []
    for file in files:
        name = file.filename or "upload.txt"
        try:
            raw = await file.read()
            text = _extract_upload_text(raw, name)
            doc = KnowledgeDoc(
                kb_id=kb_id,
                title=name,
                content=text,
                dept=dept,
                security_level=security_level,
                effective_from=effective_from,
                effective_to=effective_to,
                source_uri=f"upload://{kb_id}/{name}",
                status="pending",
                error_message="",
            )
            db.add(doc)
            db.commit()
            accepted += 1
            accepted_ids.append(doc.doc_id)
            items.append(
                {
                    "file_name": name,
                    "ok": True,
                    "doc_id": doc.doc_id,
                    "title": doc.title,
                    "status": "pending",
                    "chunks": 0,
                }
            )
        except ValueError as exc:
            items.append({"file_name": name, "ok": False, "error": str(exc)})
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            items.append({"file_name": name, "ok": False, "error": f"受理失败：{exc}"})
    enqueue(accepted_ids)
    return {
        "total": len(items),
        "succeeded": accepted,
        "failed": len(items) - accepted,
        "items": items,
    }


@router.post("/search")
def search(
    body: SearchRequest,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    res = HybridRetriever(enable_rerank=body.enable_rerank).retrieve(
        db,
        body.query,
        principal,
        kb_id=body.kb_id,
        top_k=body.top_k,
        threshold=body.threshold,
        use_vector=body.enable_vector,
        use_bm25=body.enable_bm25,
    )
    return {
        "strategy": res.strategy,
        "refused": res.refused,
        "refuse_reason": res.refuse_reason,
        "recall_details": res.recall_details,
        "hits": [c.__dict__ for c in res.hits],
    }


class EvalKbRequest(BaseModel):
    queries: list[dict] = Field(default_factory=list)  # [{"query": "...", "expected_doc_id": "..."}]
    strategies: list[str] = Field(default_factory=lambda: ["vector", "hybrid", "hybrid_rerank"])


@router.post("/eval")
def eval_retrieval(
    body: EvalKbRequest,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    """对比 纯向量 / 混合 / 混合+rerank 的 Recall@5 与 MRR，作为 ADR 证据。"""
    queries = body.queries or [
        {"query": "华南区退款率异常上涨 SOP", "expected_doc_id": "sop-refund-surge-huanan"},
        {"query": "物流破损批量赔付流程", "expected_doc_id": "sop-logistics-damage"},
        {"query": "工单状态机和通知规范", "expected_doc_id": "sop-ticket-escalation"},
        {"query": "全区域退款率通用规范", "expected_doc_id": "sop-refund-general"},
        {"query": "量子纠缠实验验证", "expected_doc_id": "__none__"},
    ]
    results = {}
    for strat in body.strategies:
        r = HybridRetriever(
            enable_rerank=strat == "hybrid_rerank",
            vector_weight=1.0 if strat == "vector" else 0.0 if strat == "bm25" else 0.5,
            bm25_weight=0.0 if strat == "vector" else 1.0 if strat == "bm25" else 0.5,
        )
        recalls, mrrs, covered = [], [], 0
        for item in queries:
            hits = r.retrieve(db, item["query"], principal, top_k=5).hits
            expected = item.get("expected_doc_id", "__none__")
            rank = next((i + 1 for i, h in enumerate(hits) if h.doc_id == expected), None)
            recalls.append(1.0 if rank else 0.0)
            mrrs.append(1.0 / rank if rank else 0.0)
            covered += 1 if hits else 0
        n = len(queries)
        results[strat] = {
            "Recall@5": round(sum(recalls) / n, 3),
            "MRR": round(sum(mrrs) / n, 3),
            "citation_coverage": round(covered / n, 3),
        }
    return {"results": results, "query_count": len(queries)}


@router.get("/stats")
def stats(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    ingest_all(db)
    return {
        "doc_count": db.query(KnowledgeDoc).filter_by(enabled=True).count(),
        "chunk_count": db.query(KnowledgeChunk).count(),
        "kb_ids": [r[0] for r in db.query(KnowledgeDoc.kb_id).distinct().all()],
        "today": date.today().isoformat(),
    }
