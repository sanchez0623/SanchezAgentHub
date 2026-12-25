"""OpenTelemetry 条件式导出：内网无 Collector 不报错，trace_id 贯穿全链路。"""
from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from agenthub.config import get_settings

logger = logging.getLogger("agenthub.telemetry")
trace_id_var: ContextVar[str] = ContextVar("agenthub_trace_id", default="")
span_var: ContextVar[str | None] = ContextVar("agenthub_span", default=None)

_initialized = False


def init_telemetry() -> bool:
    global _initialized
    if _initialized:
        return True
    settings = get_settings()
    if not settings.otlp_endpoint:
        logger.info("OTLP endpoint 未配置，跳过导出（条件式 OTel）")
        _initialized = True
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": "agenthub-api"}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otlp_endpoint, insecure=True)))
        trace.set_tracer_provider(provider)
        _initialized = True
        return True
    except Exception as exc:  # pragma: no cover - 依赖缺失或内网不可达时降级
        logger.warning("OTel 初始化失败，降级为本地 trace_id：%s", exc)
        _initialized = True
        return False


def new_trace_id() -> str:
    tid = str(uuid.uuid4())
    trace_id_var.set(tid)
    return tid


def get_trace_id() -> str:
    return trace_id_var.get()


def annotate_span(*, error: bool = False, **attributes) -> None:
    """为当前活动 span 补充属性 / 标记错误；OTel 未启用或未初始化时静默忽略。"""
    try:
        from opentelemetry import trace
        from opentelemetry.trace import Status, StatusCode

        current = trace.get_current_span()
        for key, value in attributes.items():
            if value is not None:
                current.set_attribute(key, value)
        if error:
            current.set_status(Status(StatusCode.ERROR))
    except Exception:  # pragma: no cover - 依赖缺失时不影响主链路
        return


@contextmanager
def span(name: str, *, trace_id: str = "", attributes: dict | None = None):
    """统一 span 包装：OTel 可用时上报，同时记录本地结构化日志。"""
    tid = trace_id or get_trace_id() or new_trace_id()
    token = trace_id_var.set(tid)
    settings = get_settings()
    started = None
    if settings.otlp_endpoint:
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("agenthub")
            started = tracer.start_as_current_span(name, attributes=attributes or {})
            started.__enter__()
        except Exception:
            started = None
    logger.info("span=%s trace_id=%s attrs=%s", name, tid, attributes or {})
    try:
        yield tid
    finally:
        if started is not None:
            started.__exit__(None, None, None)  # type: ignore[arg-type]
        trace_id_var.reset(token)
