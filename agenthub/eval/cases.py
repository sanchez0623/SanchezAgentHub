"""29 条端到端评测用例：以 agenthub/eval/cases/*.json 为单一事实源，与 eval_case 表双向同步。"""
from __future__ import annotations

import json
from pathlib import Path

CASES_DIR = Path(__file__).resolve().parent / "cases"
GROUP_LABELS = {
    "G1": "G1-核心业务闭环",
    "G2": "G2-四模式编排",
    "G3": "G3-工具与权限",
    "G4": "G4-RAG与数据平台",
    "G5": "G5-异常与降级",
    "G6": "G6-多轮与成本",
}


def load_cases(group: str | None = None) -> list[dict]:
    """加载 JSON 用例；group 可传 G1..G6。"""
    out: list[dict] = []
    for path in sorted(CASES_DIR.glob("*.json")):
        items = json.loads(path.read_text(encoding="utf-8"))
        for item in items:
            if group and item["group"] != group:
                continue
            out.append(item)
    return out


PRESET_CASES = load_cases()
SMOKE_CASE_IDS = [c["case_id"] for c in PRESET_CASES if c.get("smoke")]


def ensure_preset_cases(db) -> int:
    """将 JSON 用例同步到 eval_case 表（按 case_code 幂等 upsert）。"""
    from agenthub.db.models import EvalCase

    existing = {c.case_code: c for c in db.query(EvalCase).all()}
    added = 0
    for item in PRESET_CASES:
        code = item["case_id"]
        row = existing.get(code)
        if row is None:
            row = EvalCase(case_code=code)
            db.add(row)
            added += 1
        row.name = item.get("name", code)
        row.group_name = GROUP_LABELS.get(item["group"], item["group"])
        row.query = item["input"]
        row.slots_json = item.get("slots", {})
        row.expected_mode = item.get("expected_mode", "")
        row.expected_tools_json = item.get("expected_tools", [])
        row.expected_keywords_json = item.get("expected_keywords", [])
        row.expected_rules_json = item.get("expected_rules", [])
        row.forbidden_json = item.get("forbidden", [])
        row.pass_threshold = float(item.get("pass_threshold", 8.0)) / 10.0
        row.smoke = bool(item.get("smoke", False))
        row.should_refuse = bool(item.get("should_refuse", False))
        row.enabled = True
    db.commit()
    return added
