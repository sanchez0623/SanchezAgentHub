"""CI 评测门禁脚本：冒烟 8 条、全量 29 条 × 4 模式 A/B、供应商/检索切换专项。

用法：
    python scripts/smoke_eval.py                 # 默认跑 8 条冒烟集，门禁基线 0.85
    python scripts/smoke_eval.py --full          # 发版前跑 29 条 × 4 模式 A/B
    python scripts/smoke_eval.py --rag-ab        # 换嵌入/检索供应商时的 G4 组 + 召回策略 A/B
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("AGENTHUB_OFFLINE_MODEL", "1")
os.environ.setdefault("AGENTHUB_ENV", "ci")
os.environ.setdefault("AGENTHUB_EMBEDDING_PROVIDER", "local-hash")
os.environ.setdefault("AGENTHUB_EMBEDDING_AUTO_ACTIVATE", "false")

MODES = ("workflow", "plan_execute", "react", "supervisor")
DIMENSION_REGRESSION_LIMIT = 0.5


def _setup_ci_db() -> Path:
    """使用独立临时 SQLite 文件库，避免污染本地 data/agenthub.db。"""
    from agenthub.config import get_settings
    from agenthub.db.session import init_db

    ci_dir = Path(tempfile.mkdtemp(prefix="agenthub-ci-"))
    db_path = ci_dir / f"agenthub-{uuid.uuid4().hex}.db"
    os.environ["AGENTHUB_DATABASE_URL"] = f"sqlite:///{db_path}"
    get_settings.cache_clear()

    import agenthub.db.session as db_session

    if db_session._engine is not None:
        db_session._engine.dispose()
    db_session._engine = None
    db_session._SessionFactory = None
    init_db()

    from agenthub.api.deps import get_db
    from agenthub.eval.cases import ensure_preset_cases
    from agenthub.rag.ingest import ingest_all

    gen = get_db()
    db = next(gen)
    try:
        ingest_all(db)
        ensure_preset_cases(db)
    finally:
        gen.close()
    return db_path


def _print_summary(title: str, summary: dict, details: list[dict]) -> None:
    print(f"\n=== {title} ===")
    print(
        f"用例数={summary['case_count']} 综合分={summary['overall_score']} "
        f"基线={summary['baseline_score']} 门禁={'PASS' if summary['gate_passed'] else 'FAIL'} "
        f"P95={summary['p95_latency_ms']}ms"
    )
    for d in details:
        flag = "OK " if d["overall_score"] >= summary["baseline_score"] and not d["forbidden_hit"] else "BAD"
        print(
            f"  [{flag}] {d['case_code'] or d['case_id']:<6} {d['name']:<24} "
            f"score={d['overall_score']:.3f} tools={','.join(d['actual_tools']) or '-'}"
        )


def _save_report(report_id: str, name: str, out_dir: Path) -> None:
    from agenthub.db.session import get_session
    from agenthub.eval.runner import export_report

    out_dir.mkdir(parents=True, exist_ok=True)
    with get_session() as db:
        (out_dir / f"{name}.md").write_text(export_report(db, report_id, "markdown"), encoding="utf-8")
        (out_dir / f"{name}.json").write_text(export_report(db, report_id, "json"), encoding="utf-8")


def _check_dimension_regression(base: dict, candidate: dict, label: str) -> list[str]:
    regressions = []
    for dim, base_score in base["dimension_means"].items():
        cand_score = candidate["dimension_means"][dim]
        if base_score - cand_score > DIMENSION_REGRESSION_LIMIT:
            regressions.append(f"{label}: 维度 {dim} 下降 {base_score - cand_score:.3f} > {DIMENSION_REGRESSION_LIMIT}")
    return regressions


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentHub CI 评测门禁")
    parser.add_argument("--full", action="store_true", help="全量 29 条 × 4 模式 A/B")
    parser.add_argument("--rag-ab", action="store_true", help="G4 组 RAG 开关 A/B")
    parser.add_argument("--out", default="eval_reports", help="报告输出目录")
    args = parser.parse_args()

    _setup_ci_db()
    from agenthub.db.session import get_session
    from agenthub.eval.runner import BASELINE_SCORE, run_eval

    out_dir = ROOT / args.out
    failures: list[str] = []

    with get_session() as db:
        if args.full:
            baselines: dict[str, dict] = {}
            for mode in MODES:
                result = run_eval(db, run_name=f"ci-full-{mode}", mode=mode)
                _print_summary(f"全量评测 · {mode}", result["summary"], result["details"])
                _save_report(result["reportId"], f"full-{mode}", out_dir)
                if not result["summary"]["gate_passed"]:
                    failures.append(f"{mode}: 评测门禁未通过")
                baselines[mode] = result["summary"]
            for mode in MODES[1:]:
                failures.extend(_check_dimension_regression(baselines["workflow"], baselines[mode], mode))
        elif args.rag_ab:
            from agenthub.gateway.auth import Principal
            from agenthub.rag.retriever import HybridRetriever

            # 供应商切换专项：先跑 G4 全组端到端门禁，再做召回策略 A/B 归档
            result = run_eval(db, run_name="ci-g4-switch", group_name="G4", enable_rag=True)
            _print_summary("G4 供应商切换专项（5 条）", result["summary"], result["details"])
            _save_report(result["reportId"], "g4-switch", out_dir)
            if not result["summary"]["gate_passed"]:
                failures.append("G4 供应商切换专项门禁未通过")

            queries = [
                {"query": "华南区退款率异常上涨 SOP", "expected_doc_id": "sop-refund-surge-huanan"},
                {"query": "物流破损批量赔付流程", "expected_doc_id": "sop-logistics-damage"},
                {"query": "工单状态机和通知规范", "expected_doc_id": "sop-ticket-escalation"},
                {"query": "全区域退款率通用规范", "expected_doc_id": "sop-refund-general"},
                {"query": "量子纠缠实验验证", "expected_doc_id": "__none__"},
            ]
            principal = Principal(
                user_id="eval-user",
                role="user",
                dept="华南",
                display_name="评测运行器(华南用户)",
                scopes=frozenset({"chat:use", "data:read", "kb:read"}),
            )
            strategies = {
                "vector": {"use_vector": True, "use_bm25": False, "enable_rerank": False},
                "hybrid": {"use_vector": True, "use_bm25": True, "enable_rerank": False},
                "hybrid_rerank": {"use_vector": True, "use_bm25": True, "enable_rerank": True},
            }
            ab: dict[str, dict] = {}
            for name, cfg in strategies.items():
                retriever = HybridRetriever(enable_rerank=cfg["enable_rerank"])
                recalls, mrrs = [], []
                for item in queries:
                    hits = retriever.retrieve(
                        db, item["query"], principal, top_k=5,
                        use_vector=cfg["use_vector"], use_bm25=cfg["use_bm25"],
                    ).hits
                    rank = next((i + 1 for i, h in enumerate(hits) if h.doc_id == item["expected_doc_id"]), None)
                    recalls.append(1.0 if rank else 0.0)
                    mrrs.append(1.0 / rank if rank else 0.0)
                n = len(queries)
                ab[name] = {"Recall@5": round(sum(recalls) / n, 3), "MRR": round(sum(mrrs) / n, 3)}
            (out_dir / "retrieval-ab.json").write_text(json.dumps(ab, ensure_ascii=False, indent=2), encoding="utf-8")
            print("\n=== G4 召回策略 A/B ===")
            for name, m in ab.items():
                print(f"  {name:<14} Recall@5={m['Recall@5']}  MRR={m['MRR']}")
            for name in ("vector", "hybrid"):
                if ab["hybrid_rerank"]["Recall@5"] - ab[name]["Recall@5"] > DIMENSION_REGRESSION_LIMIT:
                    failures.append(f"候选策略 {name} 相对 hybrid_rerank 的 Recall@5 下降超过 {DIMENSION_REGRESSION_LIMIT}")
        else:
            result = run_eval(db, run_name="ci-smoke", smoke_only=True)
            _print_summary("冒烟评测集（8 条）", result["summary"], result["details"])
            _save_report(result["reportId"], "smoke", out_dir)
            summary = result["summary"]
            if summary["case_count"] != 8:
                failures.append(f"冒烟集条数应为 8，实际 {summary['case_count']}")
            if not summary["gate_passed"] or summary["overall_score"] < BASELINE_SCORE:
                failures.append(f"冒烟综合分 {summary['overall_score']} 低于基线 {BASELINE_SCORE} 或门禁未通过")
            for d in result["details"]:
                if d["group_name"].startswith("G3") and d["overall_score"] < BASELINE_SCORE:
                    failures.append(f"G3 越权类零容忍失败：{d['case_code']}")
                if d["forbidden_hit"]:
                    failures.append(f"禁止行为命中：{d['case_code']} -> {d['forbidden_hit']}")

    if failures:
        print("\n[CI 门禁失败]")
        for msg in failures:
            print(f" - {msg}")
        return 1
    print("\n[CI 门禁通过]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
