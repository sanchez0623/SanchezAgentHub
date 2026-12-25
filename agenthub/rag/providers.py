"""可插拔嵌入 Provider 与维度治理（设计文档 5.8 节）。

RAG Pipeline 只依赖 EmbeddingProvider.embed_texts() 契约，不依赖厂商 SDK：
- 模型名、维度、最大 token、编码格式、截断方向均为数据（EmbeddingProfile 表），不是常量；
- 切换走「注册 profile → 影子重嵌 → A/B 评测 → 别名原子切换 → 保留回滚」五步；
- 运行时二次校验 model_id + dims，错配直接拒绝查询，避免召回静默劣化。
"""
from __future__ import annotations

import asyncio
import base64
import json
from abc import ABC, abstractmethod
from typing import Any

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.config import get_settings
from agenthub.db.models import EmbeddingProfileRow
from agenthub.rag.embeddings import DIM, embed


class EmbeddingProfile(BaseModel):
    profile_id: str
    provider: str
    model_id: str
    dims: int = Field(gt=0)
    max_tokens: int = Field(default=8192, gt=0)
    encoding_format: str = "float"
    truncation_direction: str = "right"
    status: str = "active"  # active | shadow | deprecated
    collection: str = "ops-sop"


DEFAULT_PROFILE = EmbeddingProfile(
    profile_id="local-hash-256",
    provider="local-hash",
    model_id="offline-hash-ngram",
    dims=DIM,
    max_tokens=8192,
    encoding_format="float",
    truncation_direction="right",
    status="active",
    collection="ops-sop",
)


class EmbeddingProvider(ABC):
    """所有嵌入供应商的统一契约：批量文本 → 同维向量列表。"""

    def __init__(
        self,
        profile: EmbeddingProfile,
        *,
        api_key: str = "",
        base_url: str = "",
        timeout: float = 20.0,
    ) -> None:
        self._profile = profile
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self._last_usage: dict[str, Any] = {}

    @property
    def profile(self) -> EmbeddingProfile:
        return self._profile

    @property
    def last_usage(self) -> dict[str, Any]:
        return self._last_usage

    @abstractmethod
    async def embed_texts(self, texts: list[str], *, trace_id: str = "") -> list[list[float]]: ...


class LocalHashProvider(EmbeddingProvider):
    """零依赖确定性本地向量，作为离线兜底与演示默认 profile。"""

    async def embed_texts(self, texts: list[str], *, trace_id: str = "") -> list[list[float]]:
        self._last_usage = {"prompt_tokens": 0, "total_tokens": 0, "provider": "local-hash"}
        return [embed(t, dim=self.profile.dims) for t in texts]


class OpenAICompatibleAdapter(EmbeddingProvider):
    """任意 OpenAI 兼容 POST /embeddings 实现。

    覆盖：批量切批、float/base64 解码、Qwen3 dimensions、truncation_direction、
    user 追踪与 X-Trace-Id 注入、429/5xx 指数退避重试、维度契约校验。
    """

    async def embed_texts(self, texts: list[str], *, trace_id: str = "") -> list[list[float]]:
        if not texts:
            return []
        out: list[list[float]] = []
        batch_size = 8
        for start in range(0, len(texts), batch_size):
            out.extend(await self._request_batch(texts[start : start + batch_size], trace_id=trace_id))
        return out

    async def _request_batch(self, batch: list[str], *, trace_id: str) -> list[list[float]]:
        payload: dict[str, Any] = {
            "model": self.profile.model_id,
            "input": batch,
            "encoding_format": "float",
            "truncation_direction": self.profile.truncation_direction,
        }
        if "qwen3" in self.profile.model_id.lower():
            # dimensions 仅 Qwen3 系列可调，必须与 pgvector 列维度一致
            payload["dimensions"] = self.profile.dims
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "X-Trace-Id": trace_id,
        }
        async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
            for attempt in range(3):
                try:
                    resp = await client.post("/embeddings", json=payload, headers=headers)
                    if resp.status_code in (429, 500, 502, 503, 504):
                        raise httpx.HTTPStatusError(
                            f"嵌入服务暂不可用：{resp.status_code}", request=resp.request, response=resp
                        )
                    resp.raise_for_status()
                    body = resp.json()
                    ordered = sorted(body.get("data", []), key=lambda x: x.get("index", 0))
                    vecs = [self._decode(x["embedding"]) for x in ordered]
                    self._validate_vecs(vecs)
                    self._last_usage = body.get("usage", {})
                    self._last_usage["provider"] = self.profile.provider
                    return vecs
                except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.TransportError):
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.2 * (2**attempt))
        return []

    def _decode(self, raw: Any) -> list[float]:
        if isinstance(raw, str):
            raw = json.loads(base64.b64decode(raw).decode("utf-8"))
        return [float(x) for x in raw]

    def _validate_vecs(self, vecs: list[list[float]]) -> None:
        for v in vecs:
            if len(v) != self.profile.dims:
                raise ValueError(
                    f"嵌入维度不匹配：profile={self.profile.profile_id} 期望 {self.profile.dims}，实际 {len(v)}"
                )


class SiliconFlowEmbeddingAdapter(OpenAICompatibleAdapter):
    """SiliconFlow OpenAI 兼容嵌入接口：公开/非敏文档通道。"""

    def __init__(self, profile: EmbeddingProfile, *, api_key: str = "", base_url: str = "") -> None:
        settings = get_settings()
        super().__init__(
            profile,
            api_key=api_key or settings.embedding_api_key,
            base_url=base_url or settings.embedding_base_url,
        )


class LocalBgeM3Adapter(OpenAICompatibleAdapter):
    """本地 Ollama / vLLM bge-m3 通道：内部/机密文档不出域。"""

    def __init__(self, profile: EmbeddingProfile, *, api_key: str = "", base_url: str = "") -> None:
        super().__init__(profile, api_key=api_key or "local", base_url=base_url or "http://127.0.0.1:11434/v1")


def embedding_profile_from_settings() -> EmbeddingProfile:
    """从 AGENTHUB_EMBEDDING_* 生成 profile 契约（模型/维度/截断策略是数据）。"""
    s = get_settings()
    provider = s.embedding_provider
    profile_id = (
        DEFAULT_PROFILE.profile_id
        if provider == "local-hash"
        else f"{provider}-{s.embedding_model.replace('/', '-').lower()}-{s.embedding_dims}"
    )
    return EmbeddingProfile(
        profile_id=profile_id,
        provider=provider,
        model_id=s.embedding_model if provider != "local-hash" else DEFAULT_PROFILE.model_id,
        dims=s.embedding_dims,
        max_tokens=s.embedding_max_tokens,
        encoding_format=s.embedding_encoding_format,
        truncation_direction=s.embedding_truncation_direction,
        status="active" if provider == "local-hash" else "shadow",
        collection=s.embedding_collection,
    )


def build_provider(
    profile: EmbeddingProfile,
    *,
    api_key: str = "",
    base_url: str = "",
) -> EmbeddingProvider:
    """按 profile.provider 工厂化构建，业务代码不感知厂商。"""
    if profile.provider == "local-hash":
        return LocalHashProvider(profile)
    if profile.provider == "siliconflow":
        return SiliconFlowEmbeddingAdapter(profile, api_key=api_key, base_url=base_url)
    if profile.provider == "local-bge-m3":
        return LocalBgeM3Adapter(profile, api_key=api_key, base_url=base_url)
    return OpenAICompatibleAdapter(profile, api_key=api_key, base_url=base_url)


class EmbeddingProfileRegistry:
    """EmbeddingProfile 表治理：注册、维度校验、影子重嵌状态、别名原子切换、运行时校验。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        # 首次启动时落默认 profile，保证后续别名切换有可回滚的基线行
        if db.get(EmbeddingProfileRow, DEFAULT_PROFILE.profile_id) is None:
            self.register(DEFAULT_PROFILE)

    def register(self, profile: EmbeddingProfile, *, pgvector_dims: int | None = None) -> EmbeddingProfileRow:
        if pgvector_dims is not None and profile.dims != pgvector_dims:
            raise ValueError(f"维度与 pgvector 列不一致：profile={profile.dims}, pgvector={pgvector_dims}")
        row = self.db.get(EmbeddingProfileRow, profile.profile_id)
        if row is None:
            row = EmbeddingProfileRow(profile_id=profile.profile_id)
            self.db.add(row)
        row.provider = profile.provider
        row.model_id = profile.model_id
        row.dims = profile.dims
        row.max_tokens = profile.max_tokens
        row.encoding_format = profile.encoding_format
        row.truncation_direction = profile.truncation_direction
        row.status = profile.status
        row.collection = profile.collection
        self.db.commit()
        return row

    def shadow(self, profile_id: str, *, collection: str = "ops-sop") -> EmbeddingProfileRow:
        """影子重嵌态：新 profile 不参与在线查询，待 A/B 评测通过后再切别名。"""
        row = self.db.get(EmbeddingProfileRow, profile_id)
        if not row:
            raise ValueError(f"未注册 profile：{profile_id}")
        row.status = "shadow"
        row.collection = collection
        self.db.commit()
        return row

    def alias_switch(
        self,
        collection: str,
        profile_id: str,
        *,
        expected_model_id: str = "",
        expected_dims: int = 0,
    ) -> EmbeddingProfileRow:
        """别名原子切换：旧 active 置 deprecated，目标置 active；返回旧 profile 供回滚。"""
        target = self.db.get(EmbeddingProfileRow, profile_id)
        if not target or target.collection != collection:
            raise ValueError(f"目标 profile 不可用：{profile_id}")
        # status=deprecated 的旧 profile 保留观察周期，允许回滚时重新切回别名
        if expected_model_id and target.model_id != expected_model_id:
            raise ValueError(f"model_id 校验失败：{target.model_id} != {expected_model_id}")
        if expected_dims and target.dims != expected_dims:
            raise ValueError(f"dims 校验失败：{target.dims} != {expected_dims}")
        for old in self.db.query(EmbeddingProfileRow).filter_by(collection=collection, status="active").all():
            if old.profile_id != profile_id:
                old.status = "deprecated"  # 保留数据与一个观察周期，回滚即改别名
        target.status = "active"
        self.db.commit()
        return target

    def ensure_from_settings(self) -> EmbeddingProfile:
        """启动时把配置的 profile 注册为影子态；只有显式别名切换才会影响在线查询。"""
        profile = embedding_profile_from_settings()
        if self.db.get(EmbeddingProfileRow, profile.profile_id) is None:
            self.register(profile)
        if profile.provider != "local-hash" and get_settings().embedding_auto_activate:
            self.alias_switch(profile.collection, profile.profile_id)
            profile = profile.model_copy(update={"status": "active"})
        return profile

    def resolve(self, collection: str = "ops-sop") -> EmbeddingProfile:
        row = (
            self.db.query(EmbeddingProfileRow)
            .filter_by(collection=collection, status="active")
            .order_by(EmbeddingProfileRow.created_at.desc())
            .first()
        )
        if row is None:
            return DEFAULT_PROFILE
        return EmbeddingProfile(
            profile_id=row.profile_id,
            provider=row.provider,
            model_id=row.model_id,
            dims=row.dims,
            max_tokens=row.max_tokens,
            encoding_format=row.encoding_format,
            truncation_direction=row.truncation_direction,
            status=row.status,
            collection=row.collection,
        )


class QueryEmbedder:
    """在线/离线统一向量化入口：按别名反查 profile，运行时二次校验，失败抛异常交给降级链。"""

    def __init__(self, db: Session, *, trace_id: str = "") -> None:
        self.db = db
        self.trace_id = trace_id
        self.registry = EmbeddingProfileRegistry(db)
        self._last_usage: dict[str, Any] = {}

    @property
    def last_usage(self) -> dict[str, Any]:
        """最后一次调用的 usage，汇入成本看板。"""
        return self._last_usage

    def embed(
        self,
        texts: list[str],
        *,
        collection: str = "ops-sop",
        security_level: str = "L1",
        profile_id: str | None = None,
    ) -> list[list[float]]:
        row = self.db.get(EmbeddingProfileRow, profile_id) if profile_id else None
        profile = (
            EmbeddingProfile(
                profile_id=row.profile_id,
                provider=row.provider,
                model_id=row.model_id,
                dims=row.dims,
                max_tokens=row.max_tokens,
                encoding_format=row.encoding_format,
                truncation_direction=row.truncation_direction,
                status=row.status,
                collection=row.collection,
            )
            if row
            else self.registry.resolve(collection)
        )
        # 密级路由：内部/机密文档不出域，不混用第三方 profile 的索引
        if security_level in {"L2", "L3"} and profile.provider not in {"local-hash", "local-bge-m3"}:
            local = self.registry.resolve("sensitive-local")
            if local.profile_id == DEFAULT_PROFILE.profile_id:
                local = DEFAULT_PROFILE
            profile = local
        self.assert_runtime_match(profile)
        provider = build_provider(profile)
        coro_factory = lambda: provider.embed_texts(texts, trace_id=self.trace_id)  # noqa: E731
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            vecs = asyncio.run(coro_factory())
        else:
            # 在 async 路由 / lifespan 中同步调用时，放到无事件循环的工作线程内执行 asyncio.run
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                vecs = pool.submit(lambda: asyncio.run(coro_factory())).result()
        self._last_usage = provider.last_usage
        return vecs

    def assert_runtime_match(self, profile: EmbeddingProfile) -> None:
        row = self.db.get(EmbeddingProfileRow, profile.profile_id)
        if row and (row.model_id != profile.model_id or row.dims != profile.dims):
            raise ValueError(f"嵌入 profile 运行时校验失败：model_id/dims 不一致（{profile.profile_id}）")
