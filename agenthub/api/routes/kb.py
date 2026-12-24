"""知识库接口：库列表、上传解析、检索调试、召回评测与统计。"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.db.models import KnowledgeChunk, KnowledgeDoc
from agenthub.gateway.auth import Principal, get_current_principal, require_admin
from agenthub.rag.ingest import ingest_all, ingest_doc
from agenthub.rag.retriever import HybridRetriever

router = APIRouter(prefix="/api/kb", tags=["knowledge"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    kb_id: str | None = None
    top_k: int = 5
    enable_vector: bool = True
    enable_bm25: bool = True
    enable_rerank: bool = True
    threshold: float | None = None


@router.get("/databases")
def databases(
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    ingest_all(db)
    rows = (
        db.query(KnowledgeDoc.kb_id, func.count(KnowledgeDoc.doc_id))
        .filter(KnowledgeDoc.enabled.is_(True))
        .group_by(KnowledgeDoc.kb_id)
        .all()
    )
    return {
        "items": [
            {
                "kb_id": kb,
                "doc_count": int(cnt),
                "chunk_count": int(db.query(KnowledgeChunk).filter_by(kb_id=kb).count()),
                "embedding_model": "bge-m3 (本地确定性向量替身)",
            }
            for kb, cnt in rows
        ]
    }


@router.post("/upload")
async def upload(
    file: UploadFile = File(...),
    title: str = Form(""),
    kb_id: str = Form("ops-sop"),
    dept: str = Form("ALL"),
    security_level: str = Form("L1"),
    principal: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(413, "文档超过 2MB 限制")
    name = file.filename or "upload.txt"
    if name.lower().endswith(".pdf"):
        try:
            import fitz

            text = "\n".join(page.get_text() for page in fitz.open(stream=raw, filetype="pdf"))
        except Exception as exc:
            raise HTTPException(400, f"PDF 解析失败：{exc}") from exc
    else:
        text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        raise HTTPException(400, "文档内容为空")
    doc = KnowledgeDoc(
        kb_id=kb_id,
        title=title or name,
        content=text.strip(),
        dept=dept,
        security_level=security_level,
        effective_from="2020-01-01",
        effective_to="2099-12-31",
        source_uri=f"upload://{kb_id}/{name}",
    )
    db.add(doc)
    db.commit()
    chunks = ingest_doc(db, doc, force=True)
    return {"doc_id": doc.doc_id, "title": doc.title, "chunks": chunks}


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
