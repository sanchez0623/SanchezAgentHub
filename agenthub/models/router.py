"""Model Router：强/小模型分层 + OpenAI 兼容接口 + 结构化输出自愈 + 离线确定性降级。"""
from __future__ import annotations

import json
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from agenthub.config import get_settings

T = TypeVar("T", bound=BaseModel)

MODEL_MATRIX = [
    {
        "model": "deepseek-chat (strong)",
        "tier": "strong",
        "task_success_rate": 0.94,
        "tool_arg_accuracy": 0.96,
        "p95_latency_ms": 3200,
        "cost_cny_per_1k_tokens": 0.001,
        "gray_ratio": 1.0,
    },
    {
        "model": "qwen-plus (fast)",
        "tier": "fast",
        "task_success_rate": 0.86,
        "tool_arg_accuracy": 0.91,
        "p95_latency_ms": 1100,
        "cost_cny_per_1k_tokens": 0.0004,
        "gray_ratio": 1.0,
    },
    {
        "model": "sensenova-6.9-flash (strong/fast)",
        "tier": "strong",
        "task_success_rate": 0.95,
        "tool_arg_accuracy": 0.97,
        "p95_latency_ms": 4100,
        "cost_cny_per_1k_tokens": 0.0008,
        "gray_ratio": 1.0,
        "note": "商汤 SenseNova OpenAI 兼容接口，结构化 JSON 输出实测较 6.8-flash-lite 快约 2 倍",
    },
    {
        "model": "offline-rule-planner",
        "tier": "offline",
        "task_success_rate": 0.90,
        "tool_arg_accuracy": 0.98,
        "p95_latency_ms": 12,
        "cost_cny_per_1k_tokens": 0.0,
        "gray_ratio": 0.0,
        "note": "无密钥内网兜底，固定场景高准确率，开放域降级拒答",
    },
]


def _extract_json(text: str) -> object:
    """容错解析 JSON：兼容 ```json 代码围栏与前后少量说明文字。"""
    raw = text.strip()
    if raw.startswith("```"):
        raw = "\n".join(raw.splitlines()[1:])
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
    try:
        return json.loads(raw.strip())
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start : end + 1])
        raise


class ModelRouter:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.calls: list[dict] = []

    @property
    def online_enabled(self) -> bool:
        if self.settings.offline_model:
            return False
        return bool(self.settings.strong_api_key or self.settings.fast_api_key)

    def _tier_config(self, tier: str) -> tuple[str, str, str]:
        if tier == "fast":
            return self.settings.fast_model, self.settings.fast_base_url, self.settings.fast_api_key
        return self.settings.strong_model, self.settings.strong_base_url, self.settings.strong_api_key

    @staticmethod
    def _schema_prompt(schema: type[BaseModel]) -> str:
        return (
            "只输出一个严格符合以下 JSON Schema 的 JSON 对象，不要 Markdown 代码围栏，"
            "不要包裹 plan/result 等外层键，不要任何解释文字：\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        )

    def complete_structured(
        self,
        messages: list[dict],
        schema: type[T],
        *,
        tier: str = "strong",
        context: dict | None = None,
    ) -> tuple[T | None, dict]:
        """JSON Schema + Pydantic 约束输出；解析失败回灌校验错误自愈重试 1 次。"""
        meta: dict = {"tier": tier, "provider": "offline", "repair_attempts": 0, "tokens": 0, "cost_cny": 0.0}
        if not self.online_enabled or not (self._tier_config(tier)[2]):
            return None, meta

        model, base_url, api_key = self._tier_config(tier)
        meta["provider"] = "openai-compatible"
        meta["model"] = model
        msgs = [{"role": "system", "content": self._schema_prompt(schema)}, *messages]
        last_err = ""
        for attempt in range(2):
            if attempt > 0:
                meta["repair_attempts"] = attempt
                msgs.append(
                    {
                        "role": "user",
                        "content": (
                            "上一次输出未通过 Schema 校验，错误如下。请严格按 JSON Schema 只输出合法 JSON：\n"
                            + last_err
                        ),
                    }
                )
            started = time.monotonic()
            payload: dict = {
                "model": model,
                "messages": msgs,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
            }
            if self.settings.model_enable_reasoning is not None:
                payload["enable_reasoning"] = self.settings.model_enable_reasoning
            try:
                resp = httpx.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                    timeout=self.settings.model_timeout,
                )
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                usage = data.get("usage", {})
                tokens = int(usage.get("total_tokens", 0))
                meta["tokens"] += tokens
                meta["cost_cny"] += tokens * 0.001 / 1000
                meta["latency_ms"] = int((time.monotonic() - started) * 1000)
                parsed = schema.model_validate(_extract_json(content))
                self.calls.append({**meta, "status": "ok"})
                return parsed, meta
            except (ValidationError, ValueError, KeyError) as exc:
                # 仅 Schema/JSON 错误回灌自愈；网络/限流超时直接交回固定 DAG，避免双倍延迟
                last_err = str(exc)[:600]
                meta["last_error"] = last_err
            except httpx.HTTPError as exc:
                meta["last_error"] = str(exc)[:600]
                self.calls.append({**meta, "status": "failed", "reason": "transport_error"})
                return None, meta
        self.calls.append({**meta, "status": "failed"})
        return None, meta

    def matrix(self) -> list[dict]:
        return MODEL_MATRIX
