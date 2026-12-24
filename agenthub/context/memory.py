"""Context / Memory：滚动摘要 + 关键槽位抽取 + 长期记忆，控制上下文不随轮数线性膨胀。"""
from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy.orm import Session

from agenthub.db.models import MessageRow, SessionRow

REGIONS = ["华南", "华东", "华北", "西南", "全国"]
METRICS = ["refund_rate", "order_volume", "complaint_rate", "fulfillment_sla", "gmv"]
METRIC_ALIASES = {
    "退款率": "refund_rate",
    "退货率": "refund_rate",
    "订单量": "order_volume",
    "投诉率": "complaint_rate",
    "履约时效": "fulfillment_sla",
    "GMV": "gmv",
}


def extract_slots(text: str) -> dict:
    slots: dict = {}
    for region in REGIONS:
        if region in text:
            slots["region"] = None if region == "全国" else region
            break
    if "上周" in text and "上上周" in text:
        slots["time_range"] = "last_week_vs_prior_week"
    elif "上上周" in text:
        slots["time_range"] = "prior_week"
    elif "上周" in text:
        slots["time_range"] = "last_week"
    elif "本周" in text or "这周" in text:
        slots["time_range"] = "current_week"
    for alias, metric in METRIC_ALIASES.items():
        if alias.lower() in text.lower():
            slots["metric"] = metric
            break
    if "退得" in text or "退货" in text:
        slots["metric"] = "refund_rate"
    if "SOP" in text.upper() or "知识库" in text or "规范" in text or "流程" in text:
        slots["need_kb"] = True
    if any(w in text for w in ("工单", "建单", "跟进", "处理一下", "处置一下")):
        slots["need_ticket"] = True
    if any(w in text for w in ("通知", "提醒", "负责人")):
        slots["need_notify"] = True
    return slots


class ContextManager:
    """滚动摘要保留最近 N 条原文 + 旧消息摘要；槽位跨轮继承。"""

    def __init__(self, keep_recent: int = 6) -> None:
        self.keep_recent = keep_recent
        self._long_term: dict[str, dict] = defaultdict(dict)

    def load(self, db: Session, session_id: str) -> dict:
        row = db.query(SessionRow).filter_by(session_id=session_id).first()
        if not row:
            return {"summary": "", "slots": {}, "recent": []}
        msgs = (
            db.query(MessageRow)
            .filter_by(session_id=session_id)
            .order_by(MessageRow.id.desc())
            .limit(self.keep_recent)
            .all()
        )
        return {
            "summary": row.summary or "",
            "slots": dict(row.slots_json or {}),
            "recent": [{"role": m.role, "content": m.content} for m in reversed(msgs)],
            "user_id": row.user_id,
        }

    def update(self, db: Session, session_id: str, new_slots: dict, user_text: str) -> dict:
        row = db.query(SessionRow).filter_by(session_id=session_id).first()
        if not row:
            return {}
        slots = dict(row.slots_json or {})
        slots.update({k: v for k, v in new_slots.items() if v is not None})
        row.slots_json = slots
        prev = row.summary or ""
        # 简单滚动摘要：保留旧摘要前 240 字 + 当前用户诉求（生产由小模型生成摘要）
        row.summary = (prev[:240] + " | " if prev else "") + re.sub(r"\s+", " ", user_text)[:160]
        db.commit()
        self._long_term[row.user_id].update(slots)
        return {"summary": row.summary, "slots": slots}

    def user_profile(self, user_id: str) -> dict:
        return dict(self._long_term.get(user_id, {}))
