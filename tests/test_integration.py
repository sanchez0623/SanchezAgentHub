"""11.2 集成测试用例 IT-01 ~ IT-10。"""
from __future__ import annotations

import json

import pytest

from agenthub.db.models import Approval, EmbeddingProfileRow, KnowledgeDoc, Ticket, ToolCallLog
from agenthub.rag.ingest import ingest_doc


def _headers(client, username="zhangwei", password="agenthub123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _sse_events(resp):
    return [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]


def test_it01_trace_id_consistent(client, user_principal):
    """网关 → 编排 → 工具全链路：trace_id 在 SSE、tool_call_log、审计一致。"""
    h = _headers(client)
    resp = client.post("/api/chat", headers=h, json={"query": "上周华南区退款率是多少？"})
    events = _sse_events(resp)
    trace = next(e["trace_id"] for e in events if e.get("eventType") == "tool_call")
    from agenthub.db.session import get_session

    with get_session() as db:
        assert db.query(ToolCallLog).filter_by(trace_id=trace).count() >= 1
        audit = db.query(__import__("agenthub.db.models", fromlist=["AuditLog"]).AuditLog).filter_by(trace_id=trace)
        assert audit.count() >= 1


def test_it02_hitl_pause_and_resume(client, user_principal, admin_principal):
    """人审暂停与恢复：approval_required → decide → 从 checkpoint 恢复。"""
    h = _headers(client)
    admin_h = _headers(client, "admin", "admin123")
    resp = client.post("/api/chat", headers=h, json={"query": "帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。"})
    events = _sse_events(resp)
    ap = next(e for e in events if e.get("eventType") == "approval_required")
    from agenthub.db.session import get_session

    with get_session() as db:
        assert db.query(Approval).filter_by(approval_id=ap["approval_id"], status="pending").count() == 1
        before_tickets = db.query(Ticket).count()

    decided = client.post(
        "/api/approvals/decide",
        params={"approval_id": ap["approval_id"]},
        headers=admin_h,
        json={"decision": "approve", "note": "同意处置"},
    )
    assert decided.status_code == 200
    ev_types = [e["data"].get("eventType") for e in decided.json()["events"]]
    assert "approval_result" in ev_types and "done" in [e["event"] for e in decided.json()["events"]]
    with get_session() as db:
        assert db.query(Ticket).count() == before_tickets + 1
        assert db.query(Approval).filter_by(approval_id=ap["approval_id"], status="approved").count() == 1


def test_it03_rag_ingest_to_retrieval(db, admin_principal):
    """上传 → 解析 → 嵌入 → 检索：分片、向量维度与引用可回溯。"""
    doc = KnowledgeDoc(
        kb_id="ops-sop", title="IT-03 专项测试规范", dept="ALL", security_level="L1",
        content="IT-03 专项场景：当测试标记出现时，需要触发专项回归流程并通知测试负责人。依据文档 it03://source。",
        source_uri="it03://source",
    )
    db.add(doc)
    db.commit()
    chunks = ingest_doc(db, doc, force=True)
    assert chunks >= 1
    from agenthub.db.models import KnowledgeChunk

    row = db.query(KnowledgeChunk).filter_by(doc_id=doc.doc_id).first()
    assert len(row.embedding_json) == 256
    from agenthub.rag.retriever import HybridRetriever

    res = HybridRetriever().retrieve(db, "IT-03 专项测试规范 回归流程", admin_principal)
    assert any(h.doc_id == doc.doc_id and h.source_uri == "it03://source" for h in res.hits)


def test_it04_ticket_state_machine_and_idempotency(client):
    admin_h = _headers(client, "admin", "admin123")
    body = {"title": "IT-04 幂等工单", "idempotency_key": "it04-idem-1"}
    r1 = client.post("/api/tickets", headers=admin_h, json=body).json()
    r2 = client.post("/api/tickets", headers=admin_h, json=body).json()
    assert r1["ticket_id"] == r2["ticket_id"] and r2.get("replay")
    bad = client.put(f"/api/tickets/{r1['ticket_id']}/status", headers=admin_h, json={"status": "Done"})
    assert bad.status_code == 400
    ok = client.put(f"/api/tickets/{r1['ticket_id']}/status", headers=admin_h, json={"status": "Processing"})
    assert ok.status_code == 200


def test_it05_sse_contract(client):
    """六类事件契约齐全、顺序正确、done 后不再有 token。"""
    h = _headers(client)
    resp = client.post("/api/chat", headers=h, json={"query": "上周华南区退款率是多少？"})
    events = [line[7:].strip() for line in resp.text.splitlines() if line.startswith("event: ")]
    assert set(events) <= {"session", "orchestration_start", "orchestration_event", "token", "done", "error"}
    assert events[0] == "session" and events[-1] == "done"
    assert "token" in events and "orchestration_event" in events
    assert events.index("orchestration_event") < events.index("token") < events.index("done")


def test_it06_report_export_consistency(client):
    admin_h = _headers(client, "admin", "admin123")
    r = client.post("/api/eval/run", headers=admin_h, json={"run_name": "it06", "case_ids": ["G1-01"]})
    rid = r.json()["reportId"]
    md = client.get("/api/eval/export", headers=admin_h, params={"report_id": rid, "fmt": "markdown"}).text
    js = client.get("/api/eval/export", headers=admin_h, params={"report_id": rid, "fmt": "json"}).json()
    assert str(js["summary"]["overall_score"]) in md
    assert js["summary"]["dimension_means"]["accuracy"] == r.json()["summary"]["dimension_means"]["accuracy"]


def test_it07_model_switch_via_config(client, monkeypatch):
    """换模型只改配置，不改业务代码；离线结果不回归。"""
    from agenthub.models.router import ModelRouter

    monkeypatch.setenv("AGENTHUB_STRONG_MODEL", "hunyuan-pro")
    monkeypatch.setenv("AGENTHUB_OFFLINE_MODEL", "1")
    from agenthub.config import get_settings

    get_settings.cache_clear()
    router = ModelRouter()
    assert router.complete_structured([{"role": "user", "content": "hi"}], __import__("agenthub.orchestrator.state", fromlist=["Plan"]).Plan)[0] is None
    h = _headers(client)
    r = client.post("/api/chat", headers=h, json={"query": "上周华南区退款率是多少？"})
    assert "6.82" in r.text


def test_it08_embedding_provider_contract_and_adapter(db):
    """IT-08：EmbeddingProvider 契约、批量切批、base64、X-Trace-Id、429 退避与维度校验。"""
    import asyncio
    import base64
    import json

    import httpx

    from agenthub.rag.providers import EmbeddingProfile, LocalHashProvider, OpenAICompatibleAdapter

    profile = EmbeddingProfile(
        profile_id="qwen3-1024", provider="siliconflow", model_id="Qwen/Qwen3-Embedding-0.6B",
        dims=1024, max_tokens=32768, encoding_format="base64", truncation_direction="left",
    )
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append({"headers": dict(request.headers), "payload": payload})
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        vecs = [
            {"index": i, "embedding": base64.b64encode(json.dumps([0.1] * 1024).encode()).decode()}
            for i in range(len(payload["input"]))
        ]
        return httpx.Response(200, json={"data": vecs, "usage": {"prompt_tokens": 12, "total_tokens": 12}})

    adapter = OpenAICompatibleAdapter(profile, api_key="test-key", base_url="https://api.example.com/v1", timeout=2)
    adapter._last_usage = {}
    original_client = httpx.AsyncClient

    def mocked_client(*args, **kwargs):
        kwargs.pop("transport", None)
        return original_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    httpx.AsyncClient = mocked_client
    try:
        vecs = asyncio.run(adapter.embed_texts([f"文本{i}" for i in range(10)], trace_id="trace-it08"))
    finally:
        httpx.AsyncClient = original_client
    assert len(vecs) == 10
    assert all(len(v) == 1024 for v in vecs)
    assert len(calls) == 3  # 1 次 429 重试 + 8 条一批 + 2 条一批
    assert calls[0]["headers"]["x-trace-id"] == "trace-it08"
    assert calls[0]["payload"]["dimensions"] == 1024
    assert calls[0]["payload"]["truncation_direction"] == "left"
    assert adapter.last_usage["prompt_tokens"] == 12

    local = LocalHashProvider(EmbeddingProfile(profile_id="local-hash-256", provider="local-hash", model_id="offline-hash-ngram", dims=256))
    assert len(asyncio.run(local.embed_texts(["华南退款 SOP"]))[0]) == 256


def test_it09_embedding_profile_alias_switch_and_rollback(db):
    """IT-09：profile 注册/影子/别名原子切换/运行时校验/G4 回归与回滚。"""
    from agenthub.eval.runner import run_eval
    from agenthub.rag.providers import EmbeddingProfile, EmbeddingProfileRegistry, QueryEmbedder

    reg = EmbeddingProfileRegistry(db)
    base = reg.resolve()
    assert base.profile_id == "local-hash-256"

    new_profile = EmbeddingProfile(
        profile_id="local-hash-256-v2", provider="local-hash", model_id="offline-hash-ngram-v2",
        dims=256, status="shadow", collection="ops-sop",
    )
    try:
        reg.register(new_profile, pgvector_dims=256)
        reg.shadow(new_profile.profile_id)
        with pytest.raises(ValueError, match="维度与 pgvector 列不一致"):
            reg.register(new_profile.model_copy(update={"dims": 512}), pgvector_dims=256)
        with pytest.raises(ValueError, match="dims 校验失败"):
            reg.alias_switch("ops-sop", new_profile.profile_id, expected_dims=1024)

        reg.alias_switch("ops-sop", new_profile.profile_id, expected_model_id="offline-hash-ngram-v2", expected_dims=256)
        assert reg.resolve().profile_id == "local-hash-256-v2"
        assert db.get(EmbeddingProfileRow, base.profile_id).status == "deprecated"
        with pytest.raises(ValueError, match="运行时校验失败"):
            QueryEmbedder(db).assert_runtime_match(base.model_copy(update={"model_id": "wrong-model"}))

        g4 = run_eval(db, run_name="it09-shadow-g4", group_name="G4")
        assert g4["summary"]["gate_passed"]
    finally:
        # 回滚到旧别名，观察周期保留新 profile 不删
        reg.alias_switch("ops-sop", base.profile_id)
        assert reg.resolve().profile_id == "local-hash-256"


def test_it10_eval_group_prefix_and_empty_filter(db):
    """按 G1..G6 前缀筛选用例；空筛选不除零且门禁不通过。"""
    from agenthub.eval.runner import run_eval

    g4 = run_eval(db, run_name="it10-g4", group_name="G4")
    assert g4["summary"]["case_count"] == 5
    assert g4["summary"]["gate_passed"]

    empty = run_eval(db, run_name="it10-empty", group_name="G9")
    assert empty["summary"]["case_count"] == 0
    assert not empty["summary"]["gate_passed"]
    assert empty["summary"]["overall_score"] == 0.0
