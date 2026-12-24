"""指标看板与模型评测矩阵接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db
from agenthub.cache.layers import CacheLayers
from agenthub.db.repository import tool_stats
from agenthub.gateway.auth import Principal, get_current_principal
from agenthub.models.router import MODEL_MATRIX
from agenthub.observability.metrics import collect_overview

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


@router.get("/overview")
def overview(
    principal: Principal = Depends(get_current_principal),
    cache: CacheLayers = Depends(get_cache),
    db: Session = Depends(get_db),
) -> dict:
    data = collect_overview(db)
    data["semantic_cache_hit_rate"] = cache.semantic_hit_rate
    data["tool_idempotency_cache_hit_rate"] = cache.tool_hit_rate
    data["cache_backend"] = cache.store.backend
    data["tool_stats"] = tool_stats(db)
    return data


@router.get("/model-matrix")
def model_matrix(principal: Principal = Depends(get_current_principal)) -> dict:
    return {"items": MODEL_MATRIX}
