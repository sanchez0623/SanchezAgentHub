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


def _wait_doc(client, headers, doc_id, timeout=20.0):
    """轮询文档详情直到异步入库任务进入终态（embedded / failed）。"""
    import time

    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = client.get(f"/api/kb/docs/{doc_id}", headers=headers)
        if r.status_code == 200:
            last = r.json()
            if last["status"] in {"embedded", "failed"}:
                return last
        time.sleep(0.1)
    raise AssertionError(f"文档 {doc_id} 未在 {timeout}s 内完成解析，最后状态：{last}")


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


def _reset_ab_state(monkeypatch):
    import agenthub.api.routes.eval as eval_route

    monkeypatch.setattr(eval_route, "_AB_STATE", {"task_id": None, "status": "idle", "error": None})
    from agenthub.eval.runner import PROGRESS

    for k in list(PROGRESS):
        if isinstance(PROGRESS.get(k), dict) and PROGRESS[k].get("kind") == "ab":
            PROGRESS.pop(k, None)


def test_it11_eval_ab_async_background_reentrant_and_restore(client, monkeypatch):
    """A/B 接口后台异步执行：立即返回 taskId、运行中防重入 409、完成后/重启后均可恢复结果。"""
    import time

    import agenthub.api.routes.eval as eval_route
    from agenthub.db.models import EvalReport

    _reset_ab_state(monkeypatch)
    admin_h = _headers(client, "admin", "admin123")
    gate = __import__("threading").Event()
    calls: list[tuple[str, bool]] = []

    def fake_run_eval(db, *, run_name, mode, enable_rag, group_name=None, extra_config=None, on_progress=None, **_kw):
        calls.append((mode, enable_rag))
        if len(calls) == 1:
            assert gate.wait(timeout=5)
        if on_progress:
            on_progress(1, 2, "case-1")
            on_progress(2, 2, "case-2")
        score = 0.80 + len(calls) * 0.01
        summary = {
            "case_count": 2,
            "overall_score": round(score, 3),
            "p95_latency_ms": 120,
            "tool_arg_accuracy": 1.0,
            "config": {"mode": mode, "enable_rag": enable_rag, **(extra_config or {})},
        }
        row = EvalReport(run_name=run_name, config_json=summary["config"], summary_json=summary, details_json=[])
        db.add(row)
        db.commit()
        return {"reportId": row.report_id, "summary": summary}

    monkeypatch.setattr(eval_route, "run_eval", fake_run_eval)
    payload = {"modes": ["workflow", "react"], "enable_rag_options": [True, False]}
    started = time.monotonic()
    r = client.post("/api/eval/ab", headers=admin_h, json=payload)
    assert r.status_code == 202, r.text
    assert time.monotonic() - started < 1.5  # 不应同步阻塞整批评测
    task_id = r.json()["taskId"]
    assert r.json()["status"] == "running"

    dup = client.post("/api/eval/ab", headers=admin_h, json=payload)
    assert dup.status_code == 409
    assert "正在运行" in dup.json()["detail"]

    gate.set()
    deadline = time.monotonic() + 8
    status_body = None
    while time.monotonic() < deadline:
        status_body = client.get("/api/eval/ab/status", headers=admin_h).json()
        if status_body["status"] != "running":
            break
        time.sleep(0.05)
    assert status_body and status_body["status"] == "done", status_body
    assert status_body["done"] == 4 and status_body["total"] == 4
    assert len(status_body["combinations"]) == 4
    scores = [c["overall_score"] for c in status_body["combinations"]]
    assert scores == sorted(scores, reverse=True)
    assert status_body["best"]["overall_score"] == max(scores)

    # 通用进度接口同样可查 A/B taskId
    prog = client.get(f"/api/eval/progress/{task_id}", headers=admin_h).json()
    assert prog["status"] == "done"

    # 模拟进程重启（清空内存态），从 DB 的 ab_batch_id 恢复最近一次完整批次
    from agenthub.eval.runner import PROGRESS

    PROGRESS.clear()
    eval_route._AB_STATE.update({"task_id": None, "status": "idle", "error": None})
    restored = client.get("/api/eval/ab/status", headers=admin_h).json()
    assert restored["status"] == "done"
    assert restored["taskId"] == task_id
    assert len(restored["combinations"]) == 4


def test_it12_eval_ab_error_keeps_partial_and_releases_lock(client, monkeypatch):
    """单组异常不会卡死互斥锁：保留已完成组合结果，状态置 error 且允许再次发起。"""
    import time

    import agenthub.api.routes.eval as eval_route

    _reset_ab_state(monkeypatch)
    admin_h = _headers(client, "admin", "admin123")
    state = {"fail": True}

    def flaky_run_eval(db, *, run_name, mode, enable_rag, **_kw):
        if state["fail"] and mode != "workflow":
            raise RuntimeError("mock model outage")
        summary = {"case_count": 1, "overall_score": 0.9, "p95_latency_ms": 50, "tool_arg_accuracy": 1.0}
        return {"reportId": f"mock-{mode}-{enable_rag}", "summary": summary}

    monkeypatch.setattr(eval_route, "run_eval", flaky_run_eval)
    r = client.post("/api/eval/ab", headers=admin_h, json={"modes": ["workflow", "react"], "enable_rag_options": [True]})
    assert r.status_code == 202

    deadline = time.monotonic() + 5
    body = None
    while time.monotonic() < deadline:
        body = client.get("/api/eval/ab/status", headers=admin_h).json()
        if body["status"] != "running":
            break
        time.sleep(0.05)
    assert body and body["status"] == "error"
    assert "mock model outage" in body["error"]
    assert len(body["combinations"]) == 1  # workflow 组已完成并被保留

    state["fail"] = False
    retry = client.post("/api/eval/ab", headers=admin_h, json={"modes": ["workflow"], "enable_rag_options": [True]})
    assert retry.status_code == 202
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        body = client.get("/api/eval/ab/status", headers=admin_h).json()
        if body["status"] != "running":
            break
        time.sleep(0.05)
    assert body and body["status"] == "done"


def test_it13_kb_management_lifecycle(client):
    """知识库新建 → 上传 → 列表/分片 → 编辑重嵌 → 上下架 → 重嵌 → 删除全链路与权限边界。"""
    admin_h = _headers(client, "admin", "admin123")
    user_h = _headers(client)

    # 新建知识库（空库也可列出），重复创建 409，普通用户 403，非法 kb_id 422
    created = client.post(
        "/api/kb/databases", headers=admin_h,
        json={"kb_id": "ops-field", "name": "一线实战手册", "description": "门店一线处置规范"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["doc_count"] == 0
    assert client.post("/api/kb/databases", headers=admin_h, json={"kb_id": "ops-field", "name": "重复"}).status_code == 409
    assert client.post("/api/kb/databases", headers=user_h, json={"kb_id": "ops-hack", "name": "越权"}).status_code == 403
    assert client.post("/api/kb/databases", headers=admin_h, json={"kb_id": "bad id!", "name": "x"}).status_code == 422
    dbs = client.get("/api/kb/databases", headers=user_h).json()["items"]
    assert any(d["kb_id"] == "ops-field" and d["name"] == "一线实战手册" and d["doc_count"] == 0 for d in dbs)

    # 上传文档到新建知识库（含有效期）
    upload = client.post(
        "/api/kb/upload",
        headers=admin_h,
        files={"file": ("field-guide.md", "一线补货异常处置：当门店库存低于阈值时，由店长发起补货复核并通知区域仓配。".encode(), "text/markdown")},
        data={
            "kb_id": "ops-field", "title": "一线补货异常处置规范", "dept": "ALL", "security_level": "L1",
            "effective_from": "2026-01-01", "effective_to": "2099-12-31",
        },
    )
    assert upload.status_code == 202, upload.text
    doc_id = upload.json()["doc_id"]
    assert upload.json()["status"] == "pending"
    # 异步入库：轮询至 embedded 后分片/检索就绪
    finished = _wait_doc(client, admin_h, doc_id)
    assert finished["status"] == "embedded" and finished["chunk_count"] >= 1

    # 文档列表 / 详情 / 分片
    docs = client.get("/api/kb/docs", headers=admin_h, params={"kb_id": "ops-field"}).json()["items"]
    assert len(docs) == 1 and docs[0]["doc_id"] == doc_id
    assert docs[0]["chunk_count"] >= 1 and docs[0]["status"] == "embedded" and docs[0]["enabled"] is True
    assert docs[0]["effective_from"] == "2026-01-01"
    detail = client.get(f"/api/kb/docs/{doc_id}", headers=admin_h).json()
    assert "库存低于阈值" in detail["content"]
    chunks = client.get(f"/api/kb/docs/{doc_id}/chunks", headers=admin_h).json()
    assert chunks["chunk_count"] == len(chunks["items"]) >= 1
    assert chunks["items"][0]["chunk_idx"] == 0 and chunks["items"][0]["profile_id"] == "local-hash-256"

    # 写操作仅 Admin；普通用户可读 L1 文档列表；L3 文档对普通用户不可见不可读分片
    assert client.patch(f"/api/kb/docs/{doc_id}", headers=user_h, json={"title": "越权"}).status_code == 403
    assert client.post(f"/api/kb/docs/{doc_id}/reembed", headers=user_h).status_code == 403
    assert client.delete(f"/api/kb/docs/{doc_id}", headers=user_h).status_code == 403
    assert any(d["doc_id"] == doc_id for d in client.get("/api/kb/docs", headers=user_h, params={"kb_id": "ops-field"}).json()["items"])
    assert client.get("/api/kb/docs/sop-confidential-pricing/chunks", headers=user_h).status_code == 403
    assert not any(d["doc_id"] == "sop-confidential-pricing" for d in client.get("/api/kb/docs", headers=user_h).json()["items"])

    # 编辑标题与正文 → 自动重嵌，检索命中新内容
    patched = client.patch(
        f"/api/kb/docs/{doc_id}", headers=admin_h,
        json={"title": "一线补货异常处置规范 V2", "content": "一线补货异常处置 V2：门店库存低于阈值时先冻结促销，再发起补货复核。"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["reembedded"] is True and patched.json()["title"] == "一线补货异常处置规范 V2"
    assert _wait_doc(client, admin_h, doc_id)["status"] == "embedded"
    hits = client.post(
        "/api/kb/search", headers=admin_h,
        json={"query": "门店库存低于阈值冻结促销 补货复核", "kb_id": "ops-field", "top_k": 5},
    ).json()["hits"]
    assert any(h["doc_id"] == doc_id for h in hits)

    # 有效期校验
    bad_dates = client.patch(
        f"/api/kb/docs/{doc_id}", headers=admin_h,
        json={"effective_from": "2099-01-01", "effective_to": "2020-01-01"},
    )
    assert bad_dates.status_code == 400

    # 下架 → 列表可见但 enabled=False，检索不命中；重新上架恢复
    off = client.patch(f"/api/kb/docs/{doc_id}", headers=admin_h, json={"enabled": False})
    assert off.status_code == 200 and off.json()["enabled"] is False
    off_hits = client.post(
        "/api/kb/search", headers=admin_h,
        json={"query": "门店库存低于阈值冻结促销 补货复核", "kb_id": "ops-field", "top_k": 5},
    ).json()
    assert not any(h["doc_id"] == doc_id for h in off_hits["hits"])
    on = client.patch(f"/api/kb/docs/{doc_id}", headers=admin_h, json={"enabled": True})
    assert on.status_code == 200 and on.json()["enabled"] is True

    # 手动重新嵌入
    reembed = client.post(f"/api/kb/docs/{doc_id}/reembed", headers=admin_h)
    assert reembed.status_code == 202, reembed.text
    assert reembed.json()["status"] == "pending"
    assert _wait_doc(client, admin_h, doc_id)["status"] == "embedded"

    # 删除 → 文档/分片/检索全部清理，知识库计数归零
    deleted = client.delete(f"/api/kb/docs/{doc_id}", headers=admin_h)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert client.get(f"/api/kb/docs/{doc_id}", headers=admin_h).status_code == 404
    assert client.get("/api/kb/docs", headers=admin_h, params={"kb_id": "ops-field"}).json()["total"] == 0
    from agenthub.db.models import KnowledgeChunk
    from agenthub.db.session import get_session

    with get_session() as db:
        assert db.query(KnowledgeChunk).filter_by(doc_id=doc_id).count() == 0
    dbs2 = client.get("/api/kb/databases", headers=admin_h).json()["items"]
    assert any(d["kb_id"] == "ops-field" and d["doc_count"] == 0 and d["chunk_count"] == 0 for d in dbs2)


def test_it14_kb_batch_import_and_limits(client, monkeypatch):
    """批量导入：多文件部分失败独立报错、自动登记知识库；20MB 与单次 20 个上限生效、权限边界。"""
    import agenthub.api.routes.kb as kb_route

    admin_h = _headers(client, "admin", "admin123")
    user_h = _headers(client)
    assert kb_route.MAX_UPLOAD_BYTES == 20 * 1024 * 1024 and kb_route.MAX_BATCH_FILES == 20

    files = [
        ("files", ("batch-a.md", "批量导入 A：华东区履约超时处置，需在 2 小时内升级仓配接口人。".encode(), "text/markdown")),
        ("files", ("batch-b.txt", "批量导入 B：华北区客诉升级流程，需客服主管复核并回访。".encode(), "text/plain")),
        ("files", ("batch-empty.txt", b"   ", "text/plain")),
    ]
    resp = client.post(
        "/api/kb/upload/batch", headers=admin_h, files=files,
        data={"kb_id": "ops-batch", "dept": "ALL", "security_level": "L1", "effective_from": "2026-01-01", "effective_to": "2099-12-31"},
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert (body["total"], body["succeeded"], body["failed"]) == (3, 2, 1)
    by_name = {it["file_name"]: it for it in body["items"]}
    assert by_name["batch-a.md"]["ok"] and by_name["batch-a.md"]["status"] == "pending" and by_name["batch-a.md"]["chunks"] == 0
    assert by_name["batch-b.txt"]["ok"]
    assert not by_name["batch-empty.txt"]["ok"] and "文档内容为空" in by_name["batch-empty.txt"]["error"]
    # 异步入库：受理的文档全部完成嵌入后再校验分片与检索
    for item in body["items"]:
        if item["ok"]:
            assert _wait_doc(client, admin_h, item["doc_id"])["status"] == "embedded"

    docs = client.get("/api/kb/docs", headers=admin_h, params={"kb_id": "ops-batch"}).json()
    assert docs["total"] == 2 and {d["title"] for d in docs["items"]} == {"batch-a.md", "batch-b.txt"}
    assert all(d["effective_from"] == "2026-01-01" and d["chunk_count"] >= 1 for d in docs["items"])
    hits = client.post(
        "/api/kb/search", headers=admin_h,
        json={"query": "华东区履约超时处置 仓配接口人", "kb_id": "ops-batch", "top_k": 5},
    ).json()["hits"]
    assert any(h["title"] == "batch-a.md" for h in hits)
    dbs = client.get("/api/kb/databases", headers=admin_h).json()["items"]
    assert any(d["kb_id"] == "ops-batch" and d["doc_count"] == 2 for d in dbs)

    # 权限与请求级校验
    assert client.post(
        "/api/kb/upload/batch", headers=user_h, files=[("files", ("x.md", b"x", "text/markdown"))],
    ).status_code == 403
    bad_dates = client.post(
        "/api/kb/upload/batch", headers=admin_h, files=[("files", ("x.md", b"x", "text/markdown"))],
        data={"effective_from": "2099-01-01", "effective_to": "2020-01-01"},
    )
    assert bad_dates.status_code == 400

    # 超过单批数量上限 → 400
    monkeypatch.setattr(kb_route, "MAX_BATCH_FILES", 2)
    too_many = client.post(
        "/api/kb/upload/batch", headers=admin_h,
        files=[("files", (f"n{i}.md", f"文档{i}".encode(), "text/markdown")) for i in range(3)],
        data={"kb_id": "ops-batch"},
    )
    assert too_many.status_code == 400 and "单次最多导入 2 个文件" in too_many.json()["detail"]

    # 上限判断：单文件接口超限 413；批量里超限只影响自身，其余照常入库（缩小阈值验证同一逻辑）
    monkeypatch.setattr(kb_route, "MAX_UPLOAD_BYTES", 2 * 1024 * 1024)
    big = b"a" * (2 * 1024 * 1024 + 1)
    single = client.post(
        "/api/kb/upload", headers=admin_h,
        files={"file": ("too-big.txt", big, "text/plain")}, data={"kb_id": "ops-batch"},
    )
    assert single.status_code == 413 and "文档超过 2MB 限制" in single.json()["detail"]
    mixed = client.post(
        "/api/kb/upload/batch", headers=admin_h,
        files=[
            ("files", ("too-big.txt", big, "text/plain")),
            ("files", ("small-ok.md", "批量混合导入成功样例：西南区仓储盘点差异处理。".encode(), "text/markdown")),
        ],
        data={"kb_id": "ops-batch"},
    )
    assert mixed.status_code == 202, mixed.text
    mb = mixed.json()
    assert mb["succeeded"] == 1 and mb["failed"] == 1
    failed = next(it for it in mb["items"] if not it["ok"])
    assert failed["file_name"] == "too-big.txt" and "文档超过 2MB 限制" in failed["error"]
    ok = next(it for it in mb["items"] if it["ok"])
    assert ok["file_name"] == "small-ok.md" and ok["status"] == "pending"
    assert _wait_doc(client, admin_h, ok["doc_id"])["status"] == "embedded"
    assert client.get("/api/kb/docs", headers=admin_h, params={"kb_id": "ops-batch"}).json()["total"] == 3


def test_it15_nginx_allows_batch_upload_size():
    """网关须放行批量导入请求体（20 文件 × 20MB），不能沿用 nginx 默认 1m 导致 413。"""
    import re
    from pathlib import Path

    conf = (Path(__file__).resolve().parent.parent / "deploy" / "nginx.conf").read_text(encoding="utf-8")
    api_block = conf.split("location /api/", 1)[1].split("}", 1)[0]
    m = re.search(r"client_max_body_size\s+(\d+)m\s*;", api_block)
    assert m, "nginx /api/ location 缺少 client_max_body_size"
    assert int(m.group(1)) >= 20 * 20  # 单次最多 20 个文件 × 单文件 ≤ 20MB


def test_it17_pdf_parser_dependency_declared():
    """PDF 解析依赖（PyMuPDF / import fitz）须在运行依赖清单中声明，避免运行镜像缺包。"""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "PyMuPDF" in requirements
    assert "PyMuPDF" in pyproject
    kb_source = (root / "agenthub" / "api" / "routes" / "kb.py").read_text(encoding="utf-8")
    assert "import fitz" in kb_source


def test_it16_kb_async_ingest_recovery_and_guard(client, monkeypatch):
    """异步入库：pending→embedded；异常落 failed+error_message 可重嵌恢复；崩溃遗留 processing 启动补偿；进行中禁改。"""
    from agenthub.db.models import KnowledgeChunk, KnowledgeDoc
    from agenthub.db.session import get_session
    from agenthub.rag.ingest_jobs import recover_pending
    from agenthub.rag.providers import QueryEmbedder

    admin_h = _headers(client, "admin", "admin123")
    upload = client.post(
        "/api/kb/upload", headers=admin_h,
        files={"file": ("async-ok.md", "异步入库测试：西南区仓库盘点差异需在 24 小时内复核并归档。".encode(), "text/markdown")},
        data={"kb_id": "ops-sop"},
    )
    assert upload.status_code == 202, upload.text
    doc_id = upload.json()["doc_id"]
    assert upload.json()["status"] == "pending"
    done = _wait_doc(client, admin_h, doc_id)
    assert done["status"] == "embedded" and done["chunk_count"] >= 1 and done["error_message"] == ""

    # 嵌入异常 → 落 failed + error_message，不残留半成品分片
    original_embed = QueryEmbedder.embed

    def broken_embed(self, texts, **kwargs):
        raise RuntimeError("embed service down")

    monkeypatch.setattr(QueryEmbedder, "embed", broken_embed)
    failed_upload = client.post(
        "/api/kb/upload", headers=admin_h,
        files={"file": ("async-fail.md", "异步失败测试：该文档应因嵌入异常落为失败状态。".encode(), "text/markdown")},
        data={"kb_id": "ops-sop"},
    )
    assert failed_upload.status_code == 202, failed_upload.text
    failed_id = failed_upload.json()["doc_id"]
    failed = _wait_doc(client, admin_h, failed_id)
    assert failed["status"] == "failed" and "embed service down" in failed["error_message"]
    assert client.get(f"/api/kb/docs/{failed_id}/chunks", headers=admin_h).json()["chunk_count"] == 0

    # 恢复嵌入能力后手动重新嵌入（202 入队）→ 重试成功并清空 error_message
    monkeypatch.setattr(QueryEmbedder, "embed", original_embed)
    retry = client.post(f"/api/kb/docs/{failed_id}/reembed", headers=admin_h)
    assert retry.status_code == 202, retry.text
    assert retry.json()["status"] == "pending"
    retried = _wait_doc(client, admin_h, failed_id)
    assert retried["status"] == "embedded" and retried["chunk_count"] >= 1 and retried["error_message"] == ""

    # 崩溃恢复：遗留 processing 文档经 recover_pending 重置 pending 并重新入队直至 embedded
    with get_session() as db:
        crashed = KnowledgeDoc(
            kb_id="ops-sop", title="崩溃恢复测试",
            content="崩溃恢复测试文档：服务重启后应自动重新解析并进入已嵌入状态。",
            status="processing", error_message="",
        )
        db.add(crashed)
        db.commit()
        crashed_id = crashed.doc_id
        assert recover_pending(db) >= 1
    recovered = _wait_doc(client, admin_h, crashed_id)
    assert recovered["status"] == "embedded" and recovered["chunk_count"] >= 1

    # 进行中文档禁止编辑正文/标题与重复提交重嵌（409）；元数据上下架不受限
    with get_session() as db:
        row = db.get(KnowledgeDoc, doc_id)
        row.status = "processing"
        db.commit()
    assert client.patch(f"/api/kb/docs/{doc_id}", headers=admin_h, json={"content": "处理中不可改"}).status_code == 409
    assert client.post(f"/api/kb/docs/{doc_id}/reembed", headers=admin_h).status_code == 409
    assert client.patch(f"/api/kb/docs/{doc_id}", headers=admin_h, json={"enabled": False}).status_code == 200

    # 清理
    for did in (doc_id, failed_id, crashed_id):
        assert client.delete(f"/api/kb/docs/{did}", headers=admin_h).status_code == 200
    with get_session() as db:
        assert db.query(KnowledgeChunk).filter_by(doc_id=doc_id).count() == 0


def test_it18_eval_auto_approve_marks_approval_decided(db):
    """回归：评测 auto_approve 直接 resume 时审批单必须落 approved，不能残留 pending。"""
    from agenthub.db.models import EvalCase
    from agenthub.eval.runner import _run_one

    row = EvalCase(
        case_code="IT-18",
        name="IT-18 评测自动批准落库",
        group_name="G1",
        query="帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。",
        expected_mode="plan_execute",
        expected_tools_json=["query_metric", "compare_metric", "kb_search", "create_ticket", "notify"],
    )
    db.add(row)
    db.commit()

    actual, _ = _run_one(db, row, mode=None, enable_rag=True, auto_approve=True)
    assert not actual["error"], actual["answer"]

    db.expire_all()
    approvals = db.query(Approval).all()
    assert len(approvals) == 1, f"应只产生 1 条审批单，实际 {len(approvals)}"
    ap = approvals[0]
    assert ap.status == "approved", f"评测自动批准后审批单仍为 {ap.status}"
    assert ap.decision_by == "eval-admin" and ap.decided_at is not None
    assert db.query(Ticket).filter_by(session_id=ap.session_id).count() == 1
    assert db.query(Approval).filter_by(status="pending").count() == 0
