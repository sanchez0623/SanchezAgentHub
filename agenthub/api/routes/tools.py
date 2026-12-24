"""工具元数据与受控调用接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db, get_registry
from agenthub.cache.layers import CacheLayers
from agenthub.gateway.auth import Principal, get_current_principal
from agenthub.observability.telemetry import new_trace_id
from agenthub.tools.registry import ToolContext, ToolRegistry

router = APIRouter(prefix="/api/tools", tags=["tools"])


class InvokeRequest(BaseModel):
    name: str
    arguments: dict = Field(default_factory=dict)
    session_id: str = ""


@router.get("")
def list_tools(
    principal: Principal = Depends(get_current_principal),
    registry: ToolRegistry = Depends(get_registry),
) -> dict:
    return {"items": registry.metadata(principal), "openai_specs": registry.openai_specs(principal)}


@router.post("/invoke")
def invoke_tool(
    body: InvokeRequest,
    principal: Principal = Depends(get_current_principal),
    registry: ToolRegistry = Depends(get_registry),
    cache: CacheLayers = Depends(get_cache),
    db: Session = Depends(get_db),
) -> dict:
    ctx = ToolContext(
        db=db,
        principal=principal,
        trace_id=new_trace_id(),
        session_id=body.session_id,
        cache=cache,
        approval_granted=(principal.role == "admin"),
    )
    return registry.execute(body.name, body.arguments, ctx)
