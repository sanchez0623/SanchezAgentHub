"""FastAPI 依赖注入统一入口。"""
from __future__ import annotations

from agenthub.cache.layers import CacheLayers
from agenthub.db.session import get_db
from agenthub.gateway.auth import Principal, get_current_principal
from agenthub.tools import builtin  # noqa: F401  确保工具注册
from agenthub.tools.registry import ToolRegistry
from agenthub.tools.registry import registry as tool_registry

_CACHE: CacheLayers | None = None


def get_cache() -> CacheLayers:
    global _CACHE
    if _CACHE is None:
        _CACHE = CacheLayers()
    return _CACHE


def get_registry() -> ToolRegistry:
    return tool_registry


__all__ = ["get_db", "get_current_principal", "get_cache", "get_registry", "Principal"]
