"""嵌入供应商五步切换工具（设计文档 5.8.3 节）。

流程：注册 profile → 影子重嵌 → 影子 A/B（Recall@5 / MRR）→ 别名原子切换 → 保留回滚备份。
所有密钥只从 AGENTHUB_EMBEDDING_API_KEY 读取，不落代码与报告。

用法：
    python scripts/switch_embedding.py probe      # 探测供应商连通性与实际维度
    python scripts/switch_embedding.py ab         # 新 profile 影子 A/B，不改在线别名
    python scripts/switch_embedding.py switch     # A/B 通过后切别名 + 全量重嵌 + G4 门禁
    python scripts/switch_embedding.py rollback   # 从最近备份恢复向量与别名
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REPORTS = ROOT / "eval_reports"
QUERIES = [
    {"query": "华南区退款率异常上涨 SOP", "expected_doc_id": "sop-refund-surge-huanan"},
    {"query": "物流破损批量赔付流程", "expected_doc_id": "sop-logistics-damage"},
    {"query": "工单状态机和通知规范", "expected_doc_id": "sop-ticket-escalation"},
    {"query": "全区域退款率通用规范", "expected_doc_id": "sop-refund-general"},
    {"query": "量子纠缠实验验证", "expected_doc_id": "__none__"},
]
REGRESSION_LIMIT = 0.5


def _session():
    from agenthub.db.session import get_session, init_db
    from agenthub.eval.cases import ensure_preset_cases
    from agenthub.rag.ingest import ingest_all
    from agenthub.rag.providers import EmbeddingProfileRegistry

    init_db()
    db = get_session()
    EmbeddingProfileRegistry(db).ensure_from_settings()
    ingest_all(db)
    ensure_preset_cases(db)
    return db


def _chunks(db):
    from agenthub.db.models import KnowledgeChunk, KnowledgeDoc

    return (
        db.query(KnowledgeChunk, KnowledgeDoc)
        .join(KnowledgeDoc, KnowledgeChunk.doc_id == KnowledgeDoc.doc_id)
        .filter(KnowledgeDoc.enabled.is_(True))
        .all()
    )


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = sum(x * x for x in a) ** 0.5 or 1.0
    nb = sum(x * x for x in b) ** 0.5 or 1.0
    return dot / (na * nb)


def _ab_metrics(db, target_profile_id: str) -> tuple[dict, dict]:
    """用同一组 G4 查询，对比当前 active profile 与目标 profile 的纯向量召回。"""
    from agenthub.rag.providers import EmbeddingProfileRegistry, QueryEmbedder

    reg = EmbeddingProfileRegistry(db)
    base_profile = reg.resolve()
    target_row = db.get(__import__("agenthub.db.models", fromlist=["EmbeddingProfileRow"]).EmbeddingProfileRow, target_profile_id)
    if not target_row:
        raise SystemExit(f"未注册目标 profile：{target_profile_id}，请先运行 probe")

    rows = _chunks(db)
    texts = [f"{doc.title} {chunk.content}" for chunk, doc in rows]
    embedder = QueryEmbedder(db)
    results = {}
    for label, pid in (("active", base_profile.profile_id), ("shadow", target_profile_id)):
        q_vecs = [embedder.embed([item["query"]], profile_id=pid)[0] for item in QUERIES]
        c_vecs = embedder.embed(texts, profile_id=pid)
        # 批量切批调用会按顺序返回，逐条兜底保证对齐
        if len(c_vecs) != len(texts):
            c_vecs = [embedder.embed([t], profile_id=pid)[0] for t in texts]
        recalls, mrrs = [], []
        for qi, item in enumerate(QUERIES):
            scored = sorted(
                ((_cosine(q_vecs[qi], vec), chunk.doc_id) for vec, (chunk, _) in zip(c_vecs, rows, strict=False)),
                key=lambda x: x[0],
                reverse=True,
            )
            top_doc_ids = [doc_id for _, doc_id in scored[:5]]
            rank = next((i + 1 for i, d in enumerate(top_doc_ids) if d == item["expected_doc_id"]), None)
            recalls.append(1.0 if rank else 0.0)
            mrrs.append(1.0 / rank if rank else 0.0)
        n = len(QUERIES)
        results[label] = {
            "profile_id": pid,
            "Recall@5": round(sum(recalls) / n, 3),
            "MRR": round(sum(mrrs) / n, 3),
        }
    return results, {"active": base_profile, "shadow": target_row}


def cmd_probe() -> int:
    from agenthub.rag.providers import (
        EmbeddingProfileRegistry,
        QueryEmbedder,
        embedding_profile_from_settings,
    )

    expected = embedding_profile_from_settings()
    db = _session()
    reg = EmbeddingProfileRegistry(db)
    reg.register(expected)
    print(f"目标 profile：{expected.profile_id} model={expected.model_id} dims={expected.dims}")
    t0 = time.monotonic()
    try:
        vecs = QueryEmbedder(db).embed(["AgentHub 嵌入接口连通性探测"], profile_id=expected.profile_id)
    except Exception as exc:
        print(f"[PROBE FAIL] {type(exc).__name__}: {exc}")
        print("请检查 AGENTHUB_EMBEDDING_API_KEY 是否有效、模型名与账户额度；当前在线别名未改变。")
        return 1
    dims = len(vecs[0])
    print(f"[PROBE OK] 实际维度={dims} 用时={int((time.monotonic() - t0) * 1000)}ms")
    if dims != expected.dims:
        print(f"[维度不匹配] 配置 {expected.dims} vs 实际 {dims}，请修正 AGENTHUB_EMBEDDING_DIMS 后重建 collection。")
        return 1
    return 0


def cmd_ab() -> int:
    from agenthub.rag.providers import embedding_profile_from_settings

    db = _session()
    target = embedding_profile_from_settings()
    results, _ = _ab_metrics(db, target.profile_id)
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "embedding-ab.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== G4 影子 A/B（纯向量 Recall@5 / MRR）===")
    for label, m in results.items():
        print(f"  {label:<7} profile={m['profile_id']:<36} Recall@5={m['Recall@5']}  MRR={m['MRR']}")
    for dim in ("Recall@5", "MRR"):
        drop = results["active"][dim] - results["shadow"][dim]
        if drop > REGRESSION_LIMIT:
            print(f"[AB BLOCK] 影子 {dim} 下降 {drop:.3f} > {REGRESSION_LIMIT}，禁止切换")
            return 1
    print("[AB PASS] 影子评测未触发维度回归阻断")
    return 0


def cmd_switch() -> int:
    from agenthub.db.models import KnowledgeChunk
    from agenthub.eval.runner import run_eval
    from agenthub.rag.ingest import ingest_all
    from agenthub.rag.providers import EmbeddingProfileRegistry, embedding_profile_from_settings

    db = _session()
    target = embedding_profile_from_settings()
    if cmd_probe() != 0:
        return 1
    if cmd_ab() != 0:
        return 1

    reg = EmbeddingProfileRegistry(db)
    old = reg.resolve()
    REPORTS.mkdir(parents=True, exist_ok=True)
    backup = REPORTS / f"embedding-backup-{int(time.time())}.json"
    backup.write_text(
        json.dumps(
            {
                "profile_id": old.profile_id,
                "chunks": [
                    {"chunk_id": r.chunk_id, "profile_id": r.profile_id, "embedding_json": r.embedding_json}
                    for r in db.query(KnowledgeChunk).all()
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"回滚备份已写入：{backup}")

    reg.alias_switch(target.collection, target.profile_id)
    ingest_all(db, force=True)
    gate = run_eval(db, run_name=f"post-embed-switch-{target.profile_id}", group_name="G4")
    print(f"切换后 G4 门禁：score={gate['summary']['overall_score']} gate={gate['summary']['gate_passed']}")
    if not gate["summary"]["gate_passed"]:
        print("[SWITCH FAILED] 切换后 G4 门禁未通过，自动回滚……")
        cmd_rollback(backup)
        return 1
    print(f"[SWITCH OK] 在线别名已切至 {target.profile_id}；旧 profile 保留 deprecated 供回滚")
    return 0


def cmd_rollback(backup: Path | None = None) -> int:
    from agenthub.db.models import KnowledgeChunk
    from agenthub.rag.ingest import rebuild_index
    from agenthub.rag.providers import EmbeddingProfileRegistry

    if backup is None:
        candidates = sorted(REPORTS.glob("embedding-backup-*.json"), reverse=True)
        if not candidates:
            raise SystemExit("未找到回滚备份文件")
        backup = candidates[0]
    data = json.loads(backup.read_text(encoding="utf-8"))
    db = _session()
    reg = EmbeddingProfileRegistry(db)
    for item in data["chunks"]:
        row = db.get(KnowledgeChunk, item["chunk_id"])
        if row:
            row.embedding_json = item["embedding_json"]
            row.profile_id = item["profile_id"]
    db.commit()
    reg.alias_switch("ops-sop", data["profile_id"])
    rebuild_index(db)
    print(f"[ROLLBACK OK] 已恢复 {data['profile_id']} 与 {len(data['chunks'])} 条分片向量")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentHub 嵌入供应商五步切换")
    parser.add_argument("command", choices=["probe", "ab", "switch", "rollback"])
    args = parser.parse_args()
    return {
        "probe": cmd_probe,
        "ab": cmd_ab,
        "switch": cmd_switch,
        "rollback": cmd_rollback,
    }[args.command]()


if __name__ == "__main__":
    raise SystemExit(main())
