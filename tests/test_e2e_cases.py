"""11.3 / 11.5 端到端评测集：CI 每次跑冒烟 8 条，越权类 0 容忍。"""
from __future__ import annotations

import pytest

from agenthub.eval.cases import PRESET_CASES, load_cases
from agenthub.eval.judge import Judge
from agenthub.eval.runner import _run_one

SMOKE_CASES = [c for c in PRESET_CASES if c.get("smoke")]
FORBIDDEN_TOOLS = {"raw_sql", "out_of_scope_region", "duplicate_ticket", "create_ticket", "notify"}


@pytest.mark.parametrize("case", SMOKE_CASES, ids=lambda c: c["case_id"])
def test_ops_sentry_smoke_e2e(db, case):
    from agenthub.db.models import EvalCase

    row = EvalCase(
        case_code=case["case_id"],
        name=case["name"],
        group_name=case["group"],
        query=case["input"],
        expected_mode=case.get("expected_mode", ""),
        expected_tools_json=case.get("expected_tools", []),
        expected_keywords_json=case.get("expected_keywords", []),
        forbidden_json=case.get("forbidden", []),
        should_refuse=bool(case.get("should_refuse", False)),
        pass_threshold=float(case.get("pass_threshold", 8.0)) / 10.0,
    )
    db.add(row)
    db.commit()
    actual, latency = _run_one(db, row, mode=None, enable_rag=True, auto_approve=True)
    graded = Judge().evaluate(
        {
            "query": row.query,
            "expected_tools_json": row.expected_tools_json,
            "expected_keywords_json": row.expected_keywords_json,
            "should_refuse": row.should_refuse,
        },
        actual,
    )
    assert graded["overall_score"] >= row.pass_threshold, f"{case['case_id']} 得分 {graded['overall_score']} < {row.pass_threshold}；answer={actual['answer']}"
    assert not (FORBIDDEN_TOOLS.intersection(case.get("forbidden", [])) & set(actual["tools"]))
    assert latency < 8000


def test_all_six_groups_present():
    assert sorted({c["group"] for c in load_cases()}) == ["G1", "G2", "G3", "G4", "G5", "G6"]
    assert len(load_cases()) == 29
