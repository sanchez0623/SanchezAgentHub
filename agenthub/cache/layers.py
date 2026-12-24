"""三层缓存：会话/checkpoint 热态、工具结果幂等、语义缓存。Redis 可选，默认内存降级。"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from agenthub.config import get_settings

try:
    import redis as _redis
except ImportError:  # pragma: no cover
    _redis = None  # type: ignore[assignment]


class KVStore:
    def __init__(self, url: str = "") -> None:
        self._client = None
        self._mem: dict[str, tuple[Any, float | None]] = {}
        if url and _redis is not None:
            try:
                self._client = _redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
                self._client.ping()
            except Exception:
                self._client = None

    @property
    def backend(self) -> str:
        return "redis" if self._client is not None else "memory"

    def get(self, key: str) -> Any | None:
        if self._client is not None:
            try:
                raw = self._client.get(key)
                return json.loads(raw) if raw else None
            except Exception:
                pass
        item = self._mem.get(key)
        if not item:
            return None
        value, expires = item
        if expires is not None and time.time() > expires:
            self._mem.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        if self._client is not None:
            try:
                self._client.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ttl)
                return
            except Exception:
                pass
        self._mem[key] = (value, time.time() + ttl if ttl else None)

    def delete(self, key: str) -> None:
        if self._client is not None:
            try:
                self._client.delete(key)
            except Exception:
                pass
        self._mem.pop(key, None)


def args_hash(name: str, args: dict, scope: str = "") -> str:
    canonical = json.dumps({"name": name, "args": args, "scope": scope}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:24]


class CacheLayers:
    """三层缓存统一门面，附带命中率统计。"""

    def __init__(self, store: KVStore | None = None) -> None:
        self.store = store or KVStore(get_settings().redis_url)
        self.stats: dict[str, int] = {"tool_hit": 0, "tool_miss": 0, "semantic_hit": 0, "semantic_miss": 0}

    # L1 会话与 checkpoint 热态
    def put_checkpoint_hot(self, thread_id: str, state: dict, ttl: int = 3600) -> None:
        self.store.set(f"agenthub:ckpt:{thread_id}", state, ttl)

    def get_checkpoint_hot(self, thread_id: str) -> dict | None:
        return self.store.get(f"agenthub:ckpt:{thread_id}")

    # L2 工具结果幂等缓存（写操作仅缓存成功回执，避免重试产生重复工单）
    def get_tool_result(self, name: str, args: dict, scope: str = "") -> Any | None:
        key = f"agenthub:tool:{args_hash(name, args, scope)}"
        val = self.store.get(key)
        if val is not None:
            self.stats["tool_hit"] += 1
        else:
            self.stats["tool_miss"] += 1
        return val

    def put_tool_result(self, name: str, args: dict, value: Any, ttl: int = 600, scope: str = "") -> None:
        self.store.set(f"agenthub:tool:{args_hash(name, args, scope)}", value, ttl)

    # L3 语义缓存：相似度 > 0.95 且 TTL 内且未命中失效标签
    def get_semantic(self, query_vec: list[float], ttl: int = 1800) -> Any | None:
        entries = self.store.get("agenthub:semantic:index") or []
        now = time.time()
        for e in entries:
            if now - e["ts"] > e["ttl"]:
                continue
            sim = _cosine(query_vec, e["vec"])
            if sim > 0.95 and not self.store.get(f"agenthub:semantic:invalid:{e['tag']}"):
                self.stats["semantic_hit"] += 1
                return self.store.get(e["key"])
        self.stats["semantic_miss"] += 1
        return None

    def put_semantic(self, query_vec: list[float], value: Any, tag: str = "kb", ttl: int = 1800) -> None:
        import uuid

        key = f"agenthub:semantic:{uuid.uuid4().hex}"
        self.store.set(key, value, ttl)
        entries = self.store.get("agenthub:semantic:index") or []
        entries.append({"key": key, "vec": query_vec, "ts": time.time(), "ttl": ttl, "tag": tag})
        self.store.set("agenthub:semantic:index", entries[-200:])

    def invalidate(self, tag: str) -> None:
        self.store.set(f"agenthub:semantic:invalid:{tag}", True, ttl=86400)

    @property
    def semantic_hit_rate(self) -> float:
        total = self.stats["semantic_hit"] + self.stats["semantic_miss"]
        return round(self.stats["semantic_hit"] / total, 4) if total else 0.0

    @property
    def tool_hit_rate(self) -> float:
        total = self.stats["tool_hit"] + self.stats["tool_miss"]
        return round(self.stats["tool_hit"] / total, 4) if total else 0.0


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0
