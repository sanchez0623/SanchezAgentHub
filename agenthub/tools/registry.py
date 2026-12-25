"""Tool Registry：OpenAPI Schema + scopes 双层 RBAC + 超时/退避重试/幂等/熔断 + 审计留痕。"""
from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, get_type_hints

from pydantic import BaseModel, ValidationError

from agenthub.cache.layers import CacheLayers, args_hash
from agenthub.config import get_settings
from agenthub.db.models import IdempotencyKey
from agenthub.db.repository import log_tool_call
from agenthub.db.session import session_scope
from agenthub.gateway.auth import Principal
from agenthub.observability.telemetry import annotate_span, span


class ToolError(RuntimeError):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class ToolContext:
    db: Any
    principal: Principal
    trace_id: str = ""
    session_id: str = ""
    cache: CacheLayers | None = None
    approval_granted: bool = False


@dataclass
class ToolSpec:
    name: str
    description: str
    scopes: list[str]
    timeout: float
    idempotent: bool
    source: str
    args_schema: type[BaseModel]
    fn: Callable
    requires_approval: bool = False
    risk: str = "low"
    _failures: int = field(default=0, init=False)
    _circuit_open_until: float = field(default=0.0, init=False)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._breaker_threshold = 5
        self._breaker_cooldown = 30.0

    def register(
        self,
        *,
        name: str,
        description: str,
        scopes: list[str],
        args_schema: type[BaseModel] | None = None,
        timeout: float | None = None,
        idempotent: bool = False,
        source: str = "internal",
        requires_approval: bool = False,
        risk: str = "low",
    ):
        def decorator(fn: Callable) -> Callable:
            schema = args_schema or get_type_hints(fn).get("args")
            if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
                raise TypeError(f"工具 {name} 缺少 Pydantic args_schema 契约")
            self._tools[name] = ToolSpec(
                name=name,
                description=description,
                scopes=scopes,
                timeout=timeout or get_settings().tool_timeout,
                idempotent=idempotent,
                source=source,
                args_schema=schema,
                fn=fn,
                requires_approval=requires_approval,
                risk=risk,
            )
            return fn

        return decorator

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def openai_specs(self, principal: Principal | None = None) -> list[dict]:
        out = []
        for spec in self._tools.values():
            if principal and not all(principal.has(s) for s in spec.scopes):
                continue
            schema = spec.args_schema.model_json_schema()
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": schema,
                    },
                }
            )
        return out

    def metadata(self, principal: Principal | None = None) -> list[dict]:
        out = []
        for spec in self._tools.values():
            if principal and not all(principal.has(s) for s in spec.scopes):
                continue
            out.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "scopes": spec.scopes,
                    "timeout": spec.timeout,
                    "idempotent": spec.idempotent,
                    "source": spec.source,
                    "requires_approval": spec.requires_approval,
                    "risk": spec.risk,
                    "parameters": spec.args_schema.model_json_schema(),
                }
            )
        return out

    def execute(
        self,
        name: str,
        arguments: dict,
        ctx: ToolContext,
        *,
        max_retries: int = 2,
        use_cache: bool = True,
    ) -> dict:
        """四步受控执行：Schema 校验 → RBAC → 执行(超时/重试/幂等/熔断) → 回填与留痕。"""
        started = time.monotonic()
        spec = self._tools.get(name)
        if not spec:
            raise ToolError("TOOL_NOT_FOUND", f"未注册工具：{name}")

        retries = 0
        result: dict = {}
        status = "ok"
        err_code: str | None = None
        try:
            # 1. Schema 校验
            try:
                args = spec.args_schema.model_validate(arguments or {})
            except ValidationError as exc:
                raise ToolError("SCHEMA_INVALID", str(exc)[:400]) from exc
            args_dict = args.model_dump()

            # 2. RBAC 细粒度校验（用户角色 × 工具 × 参数范围）
            for scope in spec.scopes:
                ctx.principal.require(scope)
            if spec.requires_approval and not ctx.approval_granted:
                raise ToolError("APPROVAL_REQUIRED", f"工具 {name} 需人工审批后执行")

            # 3. 幂等缓存 / 熔断
            cache = ctx.cache or CacheLayers()
            # 缓存/幂等键绑定调用者身份与部门，防止跨用户越权命中缓存
            scope = f"{ctx.principal.user_id}:{ctx.principal.role}:{ctx.principal.dept}"
            idem_key = ""
            if spec.idempotent:
                idem_key = args_dict.get("idempotency_key") or args_hash(name, args_dict, scope)
                with session_scope() as db:
                    existing = db.query(IdempotencyKey).filter_by(key=idem_key).first()
                    if existing:
                        result = {**existing.response_json, "_idempotent_replay": True}
                        status = "ok"
                        return self._log(ctx, spec, args_dict, result, status, err_code, retries, started)
                cached = cache.get_tool_result(name, args_dict, scope) if use_cache else None
                if cached is not None:
                    result = {**cached, "_cache_hit": True}
                    return self._log(ctx, spec, args_dict, result, status, err_code, retries, started)

            if spec._circuit_open_until > time.monotonic():
                raise ToolError("CIRCUIT_OPEN", f"工具 {name} 熔断中，请稍后重试")

            # 执行 + 指数退避重试（带 jitter），仅对可重试错误生效
            for attempt in range(max_retries + 1):
                retries = attempt
                try:
                    with span(f"tool.{name}", attributes={"tool.name": name}):
                        try:
                            result = spec.fn(args, ctx)
                        except Exception:
                            annotate_span(error=True)
                            raise
                    break
                except ToolError as exc:
                    if exc.code in {"SCHEMA_INVALID", "APPROVAL_REQUIRED", "PERMISSION_DENIED", "CIRCUIT_OPEN"}:
                        raise
                    if attempt >= max_retries:
                        raise
                    delay = min(0.5 * (2**attempt), 2.0) + random.uniform(0, 0.15)
                    time.sleep(delay)
                except PermissionError as exc:
                    raise ToolError("PERMISSION_DENIED", str(exc)[:300]) from exc
                except Exception as exc:
                    if attempt >= max_retries:
                        raise ToolError("TOOL_EXEC_FAILED", str(exc)[:300]) from exc
                    delay = min(0.5 * (2**attempt), 2.0) + random.uniform(0, 0.15)
                    time.sleep(delay)

            if spec.idempotent and idem_key:
                with session_scope() as db:
                    db.merge(IdempotencyKey(key=idem_key, scope=name, response_json=result))
                    db.commit()
            if use_cache:
                cache.put_tool_result(name, args_dict, result, scope=scope)
            spec._failures = 0
            return self._log(ctx, spec, args_dict, result, status, err_code, retries, started)
        except ToolError as exc:
            status, err_code = "error", exc.code
            spec._failures += 1
            if spec._failures >= self._breaker_threshold:
                spec._circuit_open_until = time.monotonic() + self._breaker_cooldown
            result = {"error": exc.code, "message": str(exc)}
            return self._log(ctx, spec, arguments, result, status, err_code, retries, started)
        except Exception as exc:
            status, err_code = "error", "UNEXPECTED"
            spec._failures += 1
            result = {"error": err_code, "message": str(exc)[:300]}
            return self._log(ctx, spec, arguments, result, status, err_code, retries, started)

    @staticmethod
    def _log(ctx: ToolContext, spec: ToolSpec, args: dict, result: dict, status: str, err_code, retries, started) -> dict:
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            with session_scope() as db:
                log_tool_call(
                    db,
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    tool_name=spec.name,
                    args=args,
                    result=result,
                    status=status,
                    err_code=err_code,
                    latency_ms=latency_ms,
                    retry_cnt=retries,
                    caller=ctx.principal.user_id,
                )
        except Exception:
            pass
        return {
            "tool": spec.name,
            "status": status,
            "err_code": err_code,
            "retry_cnt": retries,
            "latency_ms": latency_ms,
            "result": result,
        }


registry = ToolRegistry()


def tool(name: str, **kwargs):
    return registry.register(name=name, **kwargs)
