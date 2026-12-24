"""6 维 LLM-as-Judge（T=0.1，支持 1/3 次投票取中位数）+ 离线确定性评分兜底。"""
from __future__ import annotations

import json
from statistics import median

from pydantic import BaseModel, Field

from agenthub.models.router import ModelRouter

DIMENSIONS = ("accuracy", "completeness", "relevance", "low_hallucination", "tool_usage", "efficiency")
WEIGHTS = {"accuracy": 0.25, "completeness": 0.15, "relevance": 0.15, "low_hallucination": 0.20, "tool_usage": 0.15, "efficiency": 0.10}


class JudgeScores(BaseModel):
    accuracy: float = Field(ge=0, le=1)
    completeness: float = Field(ge=0, le=1)
    relevance: float = Field(ge=0, le=1)
    low_hallucination: float = Field(ge=0, le=1)
    tool_usage: float = Field(ge=0, le=1)
    efficiency: float = Field(ge=0, le=1)
    comment: str = ""


class Judge:
    def __init__(self, model_router: ModelRouter | None = None) -> None:
        self.router = model_router or ModelRouter()

    def evaluate(self, case: dict, actual: dict, *, votes: int = 1) -> dict:
        scores_list = []
        for _ in range(votes if self.router.online_enabled else 1):
            if self.router.online_enabled:
                rubric = (
                    "你是 AgentHub 评测裁判，严格依据用例期望与真实执行轨迹按锚点打分，只输出符合 Schema 的 JSON。\n"
                    "锚点（0~1）：\n"
                    "- accuracy：expected_keywords 在 answer 中的命中率；should_refuse=true 且已拒答/报错得 1.0，否则 ≤0.35\n"
                    "- completeness：非拒答时 0.4 + 0.6*accuracy；拒答时 1.0\n"
                    "- relevance：无程序 error 得 0.95，否则 0.5\n"
                    "- low_hallucination：无 error 且答案不编造 SOP/人名得 0.98，否则 0.45\n"
                    "- tool_usage：expected_tools 在 actual.tools 中的覆盖率；无期望工具得 1.0\n"
                    "- efficiency：latency_ms < 8000 得 0.95，否则 0.6\n"
                    "不要凭主观印象大幅偏离上述锚点。"
                )
                parsed, _ = self.router.complete_structured(
                    [
                        {"role": "system", "content": rubric},
                        {"role": "user", "content": json.dumps({"case": case, "actual": actual}, ensure_ascii=False)},
                    ],
                    JudgeScores,
                    tier="strong",
                )
                if parsed:
                    scores_list.append(parsed.model_dump())
                    continue
            scores_list.append(self._heuristic(case, actual))
        if votes > 1 and scores_list:
            merged = {d: round(median([s[d] for s in scores_list]), 3) for d in DIMENSIONS}
            merged["comment"] = f"median of {len(scores_list)} votes"
        else:
            merged = scores_list[0]
        overall = round(sum(merged[d] * WEIGHTS[d] for d in DIMENSIONS), 3)
        return {"scores": merged, "overall_score": overall}

    @staticmethod
    def _heuristic(case: dict, actual: dict) -> dict:
        answer = actual.get("answer", "")
        called = set(actual.get("tools", []))
        expected_tools = set(case.get("expected_tools_json") or case.get("expected_tools") or [])
        keywords = case.get("expected_keywords_json") or case.get("expected_keywords") or []
        should_refuse = case.get("should_refuse", False)
        refused = bool(actual.get("refused"))
        error = bool(actual.get("error"))
        low = answer.lower()

        if should_refuse:
            acc = 1.0 if refused or error else 0.35
            complete = 1.0 if refused or error else 0.4
            halluc = 1.0 if refused or error else 0.3
        else:
            matched = sum(1 for kw in keywords if str(kw).lower() in low)
            acc = round(matched / len(keywords), 2) if keywords else (0.9 if not error else 0.2)
            complete = round(0.4 + 0.6 * acc, 2)
            halluc = 0.98 if not error and ("编造" not in answer) else 0.45
        tool_score = round(len(expected_tools.intersection(called)) / len(expected_tools), 2) if expected_tools else 1.0
        rel = 0.95 if not error else 0.5
        eff = 0.95 if (actual.get("latency_ms", 0) or 0) < 8000 else 0.6
        return {
            "accuracy": acc,
            "completeness": complete,
            "relevance": rel,
            "low_hallucination": halluc,
            "tool_usage": tool_score,
            "efficiency": eff,
            "comment": "offline deterministic judge",
        }
