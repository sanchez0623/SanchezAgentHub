"""AgentHub MCP 入口：JSON-RPC 2.0 over HTTP。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agenthub.api.deps import get_cache, get_db, get_registry
from agenthub.cache.layers import CacheLayers
from agenthub.gateway.auth import Principal, get_current_principal
from agenthub.observability.telemetry import new_trace_id
from agenthub.tools.mcp import MCPServer
from agenthub.tools.registry import ToolContext, ToolRegistry

router = APIRouter(tags=["mcp"])


class MCPRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str
    params: dict = Field(default_factory=dict)


@router.post("/mcp")
def mcp_endpoint(
    body: MCPRequest,
    principal: Principal = Depends(get_current_principal),
    registry: ToolRegistry = Depends(get_registry),
    cache: CacheLayers = Depends(get_cache),
    db: Session = Depends(get_db),
) -> dict:
    principal.require("mcp:use")
    ctx = ToolContext(db=db, principal=principal, trace_id=new_trace_id(), cache=cache)
    return MCPServer(registry).handle(body.model_dump(), ctx)
