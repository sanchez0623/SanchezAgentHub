"""RAG 在线链路：查询改写/多 query → BM25 + 向量混合召回 → RRF → rerank → 元数据过滤 → 阈值拒答。"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from agenthub.config import get_settings
from agenthub.db.models import KnowledgeChunk, KnowledgeDoc
from agenthub.gateway.auth import Principal
from agenthub.rag.embeddings import embed, tokenize
from agenthub.rag.ingest import rebuild_index
from agenthub.rag.providers import QueryEmbedder

STOPWORDS = {"的", "了", "和", "是", "在", "我", "帮", "个", "下", "看", "一", "请", "从", "找", "并", "并通知", "对应"}


@dataclass
class Citation:
    doc_id: str
    title: str
    chunk_id: str
    score: float
    source_uri: str
    snippet: str
    dept: str = "ALL"
    security_level: str = "L1"


@dataclass
class RetrievalResult:
    hits: list[Citation] = field(default_factory=list)
    refused: bool = False
    refuse_reason: str = ""
    strategy: str = "hybrid_rrf_rerank"
    recall_details: dict = field(default_factory=dict)


class BM25:
    def __init__(self, docs: list[tuple[str, list[str]]], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.docs = docs
        self.n = len(docs)
        self.avgdl = sum(len(toks) for _, toks in docs) / max(self.n, 1)
        self.df: Counter[str] = Counter()
        for _, toks in docs:
            for t in set(toks):
                self.df[t] += 1

    def score(self, query: list[str]) -> list[float]:
        out = []
        for _, toks in self.docs:
            tf = Counter(toks)
            dl = len(toks)
            s = 0.0
            for q in query:
                if q not in tf:
                    continue
                idf = math.log(1 + (self.n - self.df[q] + 0.5) / (self.df[q] + 0.5))
                s += idf * (tf[q] * (self.k1 + 1)) / (tf[q] + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(s)
        return out


def rewrite_query(query: str) -> list[str]:
    """多 query 扩展：保留原句 + 提取关键业务短语，提升专名召回。"""
    variants = [query]
    for kw in ("退款率", "SOP", "工单", "华南", "物流破损", "投诉率"):
        if kw in query:
            variants.append(kw)
    seen, out = set(), []
    for v in variants:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out[:4]


def _allowed(meta: dict, principal: Principal) -> bool:
    m = meta.get("metadata", meta)
    if m.get("security_level") not in principal.allowed_security_levels():
        return False
    dept = m.get("dept", "ALL")
    if dept not in ("ALL", principal.dept) and principal.role != "admin":
        return False
    from datetime import date

    today = date.today().isoformat()
    if m.get("effective_from") and m["effective_from"] > today:
        return False
    if m.get("effective_to") and m["effective_to"] < today:
        return False
    return True


class HybridRetriever:
    def __init__(self, *, vector_weight: float = 0.5, bm25_weight: float = 0.5, enable_rerank: bool = True) -> None:
        self.vector_weight = vector_weight
        self.bm25_weight = bm25_weight
        self.enable_rerank = enable_rerank

    def retrieve(
        self,
        db: Session,
        query: str,
        principal: Principal,
        *,
        kb_id: str | None = None,
        top_k: int = 5,
        threshold: float | None = None,
        enable_rag: bool = True,
        use_vector: bool = True,
        use_bm25: bool = True,
    ) -> RetrievalResult:
        if not enable_rag:
            return RetrievalResult(refused=True, refuse_reason="RAG 开关关闭", strategy="disabled")
        threshold = threshold if threshold is not None else get_settings().rag_score_threshold

        rebuild_index(db)
        rows = (
            db.query(KnowledgeChunk, KnowledgeDoc)
            .join(KnowledgeDoc, KnowledgeChunk.doc_id == KnowledgeDoc.doc_id)
            .filter(KnowledgeDoc.enabled.is_(True))
            .all()
        )
        candidates: list[tuple[KnowledgeChunk, KnowledgeDoc, dict]] = []
        for chunk, doc in rows:
            meta = {
                "doc_id": doc.doc_id,
                "title": doc.title,
                "dept": doc.dept,
                "security_level": doc.security_level,
                "effective_from": doc.effective_from,
                "effective_to": doc.effective_to,
                "source_uri": doc.source_uri,
                "kb_id": doc.kb_id,
                "chunk_idx": chunk.chunk_idx,
                "parent_idx": chunk.parent_idx,
            }
            if kb_id and doc.kb_id != kb_id:
                continue
            if not _allowed({"metadata": meta}, principal):
                continue
            candidates.append((chunk, doc, meta))

        if not candidates:
            return RetrievalResult(refused=True, refuse_reason="无权限范围内的知识文档", strategy="hybrid_rrf_rerank")

        queries = rewrite_query(query)
        corpus = [(f"{c.metadata_json.get('title', '')} {c.content}", tokenize(f"{c.metadata_json.get('title', '')} {c.content}")) for c, _, _ in candidates]
        bm25 = BM25(corpus) if use_bm25 else None

        # 多 query 融合得分；嵌入服务故障/维度错配时降级为纯 BM25（5.8.4 降级链）
        embedder = QueryEmbedder(db) if use_vector else None
        req_level = "L3" if principal.role == "admin" else "L1"
        bm25_scores = [0.0] * len(candidates)
        vec_scores = [0.0] * len(candidates)
        for q in queries:
            if bm25 is not None:
                # 保留 BM25 绝对分，不按单查询最大值归一化，避免弱相关文档被放大
                scores = bm25.score(tokenize(q))
                for i, s in enumerate(scores):
                    bm25_scores[i] += s
            if embedder is not None:
                try:
                    qv = embedder.embed([q], security_level=req_level)[0]
                except Exception:
                    vec_scores = [0.0] * len(candidates)
                    embedder = None
                    continue
                for i, (chunk, _, _) in enumerate(candidates):
                    vec = chunk.embedding_json or embed(chunk.content)
                    if len(vec) != len(qv):
                        continue  # 查询与文档向量维度不一致，拒绝静默错配打分
                    vec_scores[i] += max(0.0, sum(a * b for a, b in zip(qv, vec, strict=False)))

        nq = max(len(queries), 1)
        bm25_scores = [s / nq for s in bm25_scores]
        vec_scores = [s / nq for s in vec_scores]

        # RRF 融合（k=60）+ 加权分数归一化
        def rrf_rank(scores: list[float]) -> list[float]:
            order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
            ranks = [0.0] * len(scores)
            for r, idx in enumerate(order, 1):
                ranks[idx] = 1.0 / (60 + r)
            return ranks

        rrf_bm25, rrf_vec = rrf_rank(bm25_scores), rrf_rank(vec_scores)
        max_rrf = 1.0 / 61.0
        fused: list[tuple[float, int]] = []
        for i in range(len(candidates)):
            # 绝对标定：向量余弦 / 0.30、BM25 原始分 / 10，弱相关不会越过阈值
            vec_signal = min(max(vec_scores[i], 0.0) / 0.30, 1.0)
            bm25_signal = min(max(bm25_scores[i], 0.0) / 10.0, 1.0)
            relevance = (
                self.vector_weight * vec_signal + self.bm25_weight * bm25_signal
            ) / max(self.vector_weight + self.bm25_weight, 1e-6)
            rank_bonus = 0.12 * (
                self.vector_weight * (rrf_vec[i] / max_rrf)
                + self.bm25_weight * (rrf_bm25[i] / max_rrf)
            ) / max(self.vector_weight + self.bm25_weight, 1e-6)
            # 词汇接地校验：查询核心词在文档中的覆盖率，抑制无关查询的哈希碰撞误召回
            doc_text = (candidates[i][2]["title"] + " " + candidates[i][0].content).lower()
            coverage = self._lexical_coverage(query, doc_text)
            grounding = min(1.0, (coverage / 0.35) ** 2) if coverage < 0.35 else 1.0
            # 弱相关文档不允许靠 RRF 排名或 rerank 加分越过阈值
            gate = min(1.0, relevance * 3.0) * grounding
            score = (relevance * 0.85 + rank_bonus * gate) * grounding
            if self.enable_rerank:
                score += self._rerank_boost(query, candidates[i][0].content, candidates[i][2]["title"]) * gate
            fused.append((score, i))

        fused.sort(key=lambda x: x[0], reverse=True)
        hits: list[Citation] = []
        seen_docs: set[str] = set()
        for score, i in fused:
            if len(hits) >= top_k:
                break
            if score < threshold:
                continue
            chunk, doc, meta = candidates[i]
            if doc.doc_id in seen_docs:
                continue
            seen_docs.add(doc.doc_id)
            hits.append(
                Citation(
                    doc_id=doc.doc_id,
                    title=doc.title,
                    chunk_id=chunk.chunk_id,
                    score=round(min(score, 1.0), 4),
                    source_uri=doc.source_uri,
                    snippet=chunk.content[:220],
                    dept=str(meta["dept"]),
                    security_level=str(meta["security_level"]),
                )
            )
        if not hits:
            return RetrievalResult(
                refused=True,
                refuse_reason=f"检索最高分低于阈值 {threshold}，拒答避免幻觉",
                strategy="hybrid_rrf_rerank",
                recall_details={"top_score": round(fused[0][0], 4) if fused else 0.0},
            )
        return RetrievalResult(
            hits=hits,
            strategy="hybrid_rrf_rerank",
            recall_details={"candidates": len(candidates), "queries": queries, "top_score": hits[0].score},
        )

    @staticmethod
    def _lexical_coverage(query: str, doc_text: str) -> float:
        toks = [t for t in tokenize(query) if len(t) >= 2 and t not in STOPWORDS]
        if not toks:
            return 1.0
        return sum(1 for t in toks if t in doc_text) / len(toks)

    @staticmethod
    def _rerank_boost(query: str, content: str, title: str) -> float:
        """bge-reranker 的离线近似：标题/关键词精确命中加分。"""
        qtoks = set(tokenize(query)) - STOPWORDS
        text = title + " " + content
        matched = sum(1 for t in qtoks if t in text)
        return round(min(0.22, matched / max(len(qtoks), 1) * 0.22), 4)
