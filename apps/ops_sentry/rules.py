"""确定性业务规则：LLM 只抽参数，规则判定绝不交给模型。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RuleDecision:
    is_anomaly: bool
    delta_abs: float
    delta_rel: float
    reason: str
    threshold_abs: float
    threshold_rel: float


def compare_refund_rate(
    current_value: float,
    previous_value: float,
    *,
    threshold_abs: float = 1.0,
    threshold_rel: float = 0.30,
) -> RuleDecision:
    """异常判定：绝对涨幅 ≥ 1.0 个百分点 且 相对涨幅 ≥ 30%（纯函数，空值安全）。"""
    if current_value is None or previous_value is None:  # pragma: no cover - 类型已约束
        return RuleDecision(False, 0.0, 0.0, "指标为空，不触发异常", threshold_abs, threshold_rel)
    delta_abs = round(current_value - previous_value, 4)
    delta_rel = round(delta_abs / previous_value, 4) if previous_value else 0.0
    is_anomaly = delta_abs >= threshold_abs and delta_rel >= threshold_rel
    reason = (
        f"环比上升 {delta_abs:.2f} 个百分点（相对 +{delta_rel * 100:.1f}%），"
        f"同时超过绝对阈值 {threshold_abs}pp 与相对阈值 {threshold_rel * 100:.0f}%"
        if is_anomaly
        else f"环比变化 {delta_abs:+.2f} 个百分点，未同时触发绝对与相对阈值"
    )
    return RuleDecision(is_anomaly, delta_abs, delta_rel, reason, threshold_abs, threshold_rel)


def pick_owner(region: str, docs: list[dict] | None = None) -> str:
    """从 SOP 或区域映射确定负责人，避免 LLM 编造人名。"""
    mapping = {"华南": "陈晓琳", "华东": "王敏", "华北": "赵磊", "西南": "周婷"}
    if docs:
        for d in docs:
            text = d.get("content", "")
            if "责任人：" in text:
                tail = text.split("责任人：", 1)[1].split("；", 1)[0].strip()
                if tail:
                    return tail
    return mapping.get(region, "运营值班负责人")
