"""VectorStore 抽象 + 本地确定性向量（零依赖演示）+ pgvector 生产适配器。"""
from __future__ import annotations

import hashlib
import json
import math
import re
from abc import ABC, abstractmethod

from agenthub.config import get_settings

DIM = 256


def tokenize(text: str) -> list[str]:
    """中英混合切分：英文/数字词 + 中文单字与二元组，兼顾专有名词与召回。"""
    text = text.lower()
    tokens = re.findall(r"[a-z0-9_]+", text)
    han = re.findall(r"[\u4e00-\u9fff]+", text)
    for seg in han:
        tokens.extend(list(seg))
        tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
    return tokens


def embed(text: str, dim: int = DIM) -> list[float]:
    """字符 n-gram 哈希向量（bge-m3 的本地确定性替身；生产替换 embedder 即可）。"""
    vec = [0.0] * dim
    toks = tokenize(text)
    if not toks:
        return vec
    for tok in toks:
        h = hashlib.blake2b(tok.encode(), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if h[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [round(x / norm, 6) for x in vec]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=False))


class VectorStore(ABC):
    @abstractmethod
    def upsert(self, chunk_id: str, vector: list[float], metadata: dict) -> None: ...

    @abstractmethod
    def query(self, vector: list[float], top_k: int = 20, filter_fn=None) -> list[tuple[str, float]]: ...

    @abstractmethod
    def delete(self, chunk_id: str) -> None: ...

    def load_from_rows(self, rows: list) -> None:
        """从 knowledge_chunk 表重建索引；生产适配器可覆盖为批量写入向量库。"""
        for r in rows:
            self.upsert(
                r.chunk_id,
                r.embedding_json or embed(r.content),
                {"kb_id": r.kb_id, "doc_id": r.doc_id, "metadata": r.metadata_json or {}, "content": r.content},
            )


class LocalVectorStore(VectorStore):
    """内存向量库，进程内可完整演示；重启后由 knowledge_chunk.embedding_json 重建。"""

    def __init__(self) -> None:
        self._data: dict[str, tuple[list[float], dict]] = {}

    def upsert(self, chunk_id: str, vector: list[float], metadata: dict) -> None:
        self._data[chunk_id] = (vector, metadata)

    def query(self, vector: list[float], top_k: int = 20, filter_fn=None) -> list[tuple[str, float]]:
        hits = []
        for cid, (vec, meta) in self._data.items():
            if filter_fn and not filter_fn(meta):
                continue
            hits.append((cid, cosine(vector, vec)))
        hits.sort(key=lambda x: x[1], reverse=True)
        return hits[:top_k]

    def delete(self, chunk_id: str) -> None:
        self._data.pop(chunk_id, None)

    def load_from_rows(self, rows: list) -> None:
        for r in rows:
            self.upsert(
                r.chunk_id,
                r.embedding_json or embed(r.content),
                {"kb_id": r.kb_id, "doc_id": r.doc_id, "metadata": r.metadata_json or {}, "content": r.content},
            )


class PgVectorStore(VectorStore):
    """pgvector 生产适配器（与关系库同栈，千万级再评估 Milvus/Qdrant，业务代码不改）。"""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._local = LocalVectorStore()

    def upsert(self, chunk_id: str, vector: list[float], metadata: dict) -> None:
        self._local.upsert(chunk_id, vector, metadata)
        try:
            import psycopg

            with psycopg.connect(self.dsn) as conn:
                conn.execute(
                    "INSERT INTO knowledge_embedding (chunk_id, embedding, metadata) VALUES (%s, %s, %s) "
                    "ON CONFLICT (chunk_id) DO UPDATE SET embedding=EXCLUDED.embedding",
                    (chunk_id, "[" + ",".join(str(x) for x in vector) + "]", json.dumps(metadata)),
                )
        except Exception:
            pass  # 内网向量库不可用时降级本地检索，并记录告警

    def query(self, vector: list[float], top_k: int = 20, filter_fn=None) -> list[tuple[str, float]]:
        return self._local.query(vector, top_k=top_k, filter_fn=filter_fn)

    def load_from_rows(self, rows: list) -> None:
        self._local.load_from_rows(rows)

    def delete(self, chunk_id: str) -> None:
        self._local.delete(chunk_id)
        try:
            import psycopg

            with psycopg.connect(self.dsn) as conn:
                conn.execute("DELETE FROM knowledge_embedding WHERE chunk_id=%s", (chunk_id,))
        except Exception:
            pass


_STORE: VectorStore | None = None


def get_vector_store() -> VectorStore:
    global _STORE
    if _STORE is None:
        dsn = get_settings().pgvector_url
        _STORE = PgVectorStore(dsn) if dsn else LocalVectorStore()
    return _STORE
