"""AgentHub MCP：以 MCP 协议向外部 Agent 与 IDE 暴露受控工具集。"""
from __future__ import annotations

from typing import Any

from agenthub.tools.registry import ToolContext, ToolRegistry


class MCPServer:
    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def handle(self, payload: dict, ctx: ToolContext) -> dict[str, Any]:
        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params") or {}
        try:
            result: Any
            if method == "initialize":
                result = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "AgentHub MCP", "version": "1.1.0"},
                }
            elif method == "tools/list":
                result = {"tools": self.registry.openai_specs(ctx.principal)}
            elif method == "tools/call":
                name = params.get("name", "")
                arguments = params.get("arguments") or {}
                res = self.registry.execute(name, arguments, ctx)
                result = {
                    "content": [{"type": "text", "text": str(res["result"])}],
                    "isError": res["status"] != "ok",
                    "structuredContent": res,
                }
            elif method == "ping":
                result = {}
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"未知方法：{method}"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)[:300]}}
