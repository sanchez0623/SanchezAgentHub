# AgentHub 内网部署与换模型指南

## 1. 一键 Compose（含生产组件）

```bash
cp .env.example .env
# 在 .env 中设置强随机 AGENTHUB_JWT_SECRET、数据库密码、模型 API Key
docker compose up -d --build
```

启动服务：`agenthub-api`(8003)、`agenthub-web`(8080)、`mysql:8`、`redis:7`、`pgvector`、`otel-collector`、`prometheus`(9090)、`grafana`(3000)。数据落 `agenthub_*` 命名卷持久化。

镜像构建文件集中在 `deploy/`：`Dockerfile.api`（多阶段、非 root、生产 DB 驱动）、`Dockerfile.web` + `nginx.conf`（静态资源 + `/api/`、`/mcp` 同源反代，关闭 SSE 缓冲）、`otel-collector.yaml`（OTLP gRPC/HTTP trace → `spanmetrics` connector 聚合为 Prometheus 指标 → `:8889` 导出）、`prometheus.yml`（每 5s 抓取 Collector `:8889`）、`grafana-dashboard.json` + `grafana-provisioning.yaml` + `grafana-datasource.yaml`（数据源 `agenthub-otel` 指向 `prometheus:9090`，自动挂载 SLO 看板）。`agenthub-web` 与 `agenthub-api` 同源后，前端不再依赖 Vite 代理。

**可观测数据链路**：API 请求由 FastAPI 内置 OTel 埋点产生 `SERVER` span（如 `POST /api/chat`），工具调用由 Tool Registry 产生 `tool.*` span → OTLP gRPC 发往 Collector → `spanmetrics` 聚合为 `traces_span_metrics_calls_total` / `traces_span_metrics_duration_milliseconds_bucket` → Prometheus 抓取 → Grafana 看板查询。登录 Grafana（`admin / agenthub-grafana`，可用 `.env` 的 `GRAFANA_PASSWORD` 覆盖）后需**产生业务流量**（登录、聊天、工具调用）约 1 分钟后看板才有数据。

### CI 门禁（每次 push / PR）

`.github/workflows/ci.yml` 并行执行四组门禁：`pytest + ruff + mypy`、`tsc --noEmit + vite build`、`python scripts/smoke_eval.py`（8 条冒烟集，综合分 ≥ 0.85、G3 越权零容忍、禁止行为零命中）、`docker compose config -q + 两个镜像构建`。本地可复现：

```bash
python scripts/smoke_eval.py          # 8 条冒烟集（PR 门禁）
python scripts/smoke_eval.py --full   # 发版前 29 条 × 4 模式 A/B，任一维度下降 > 0.5 阻断
python scripts/smoke_eval.py --rag-ab # 换嵌入/检索供应商时的 G4 组 + 召回策略 A/B
```

报告 Markdown/JSON 归档到 `eval_reports/`，并作为 CI Artifact 上传；`--full` 与 `--rag-ab` 归为发版/供应商切换专项，不进入常规 PR 门禁。

## 2. 本地零依赖演示（无 Docker / 无外部密钥）

```bash
python -m pip install -r requirements.txt
python -m uvicorn agenthub.main:app --host 127.0.0.1 --port 8003 --reload
# 另开终端
cd web && npm install && npm run dev   # http://127.0.0.1:5176
```

默认 SQLite 文件库 `data/agenthub.db`、内存缓存与确定性离线规划器，一键跑通演示需求。演示账号：`zhangwei / agenthub123`（User·华南）、`admin / admin123`（Admin·全区域）。

## 3. 换模型（只改配置，不改业务代码）

所有模型调用经 `agenthub/models/router.py` 的 `ModelRouter`，走 OpenAI 兼容 `/chat/completions` 协议：

```env
AGENTHUB_OFFLINE_MODEL=0
AGENTHUB_STRONG_MODEL=hunyuan-pro
AGENTHUB_STRONG_BASE_URL=https://hunyuan.tencentcloudapi.com/v1
AGENTHUB_STRONG_API_KEY=<内网网关密钥>
AGENTHUB_FAST_MODEL=hunyuan-lite
AGENTHUB_FAST_BASE_URL=https://hunyuan.tencentcloudapi.com/v1
AGENTHUB_FAST_API_KEY=<内网网关密钥>
```

商汤 SenseNova 实测示例（密钥仅写本地 `.env`）：

```env
AGENTHUB_OFFLINE_MODEL=0
AGENTHUB_STRONG_MODEL=sensenova-6.9-flash
AGENTHUB_STRONG_BASE_URL=https://token.sensenova.cn/v1
AGENTHUB_STRONG_API_KEY=<商汤 Token>
AGENTHUB_FAST_MODEL=sensenova-6.9-flash
AGENTHUB_FAST_BASE_URL=https://token.sensenova.cn/v1
AGENTHUB_FAST_API_KEY=<商汤 Token>
AGENTHUB_MODEL_TIMEOUT=25
AGENTHUB_MODEL_ENABLE_REASONING=false
```

`base_url` 填到 `/v1` 即可（Router 自动拼 `/chat/completions`）；Router 自动注入目标 Pydantic Schema 并在解析时兼容代码围栏，实测 `sensenova-6.9-flash` 可稳定输出符合 `Plan` 契约的 5 步计划（较 `6.8-flash-lite` 约快 2 倍）。内网离线部署可把 `*_BASE_URL` 指向本地 vLLM / Ollama OpenAI 兼容端点。切换前先跑 `POST /api/eval/run` 做回归对比，再按 5% 内部用户灰度；`GET /api/metrics/model-matrix` 记录各候选模型的成功率、参数准确率、P95 与成本。

## 4. 接入公司数据平台与 SSO

- 数据平台：`agenthub/data_gateway/adapter.py` 继承 `ExternalSystemAdapter` 实现只读连接；在 `templates.py` 增加白名单模板，AgentHub 侧账号仅授予 `SELECT` 权限。
- SSO：将 `agenthub/gateway/auth.py` 的 `DEMO_USERS` 替换为 OIDC/JWT 验签；`Principal` 的 `role / dept / scopes` 由身份_provider 注入，网关与工具双层 RBAC 不变。
- 向量库：配置 `AGENTHUB_PGVECTOR_URL` 后 `PgVectorStore` 生效，并在数据库中建 `knowledge_embedding` 表；业务代码不改。
- 嵌入供应商：`agenthub/rag/providers.py` 的 `EmbeddingProfileRegistry` 管理 `embedding_profile` 表，模型/维度/截断策略均为配置数据（`AGENTHUB_EMBEDDING_*`）。L2/L3 密级分片自动路由到本地 provider，不出域。
  以硅基流动 `BAAI/bge-m3`（1024 维）为例，密钥只写本地 `.env`，五步切换一条命令链完成：

  ```bash
  # .env：AGENTHUB_EMBEDDING_PROVIDER=siliconflow / AGENTHUB_EMBEDDING_API_KEY=<真实Key>
  #       AGENTHUB_EMBEDDING_MODEL=BAAI/bge-m3 / AGENTHUB_EMBEDDING_DIMS=1024 / AUTO_ACTIVATE=false
  python scripts/switch_embedding.py probe    # 1. 连通性与实际维度校验（401/维度错配即失败）
  python scripts/switch_embedding.py ab       # 2. 影子重嵌 + G4 召回 A/B（Recall@5 / MRR）
  python scripts/switch_embedding.py switch   # 3-5. 别名原子切换 + 全量重嵌 + G4 门禁；自动落回滚备份
  python scripts/switch_embedding.py rollback # 观察期内一键回滚向量与别名
  ```

  备份与 A/B 报告落 `eval_reports/embedding-backup-*.json`、`eval_reports/embedding-ab.json`，不含密钥；旧 profile 置 `deprecated` 保留观察周期。

## 5. 安全与运维清单

- 密钥只走环境变量 / 容器 secret，仓库仅保留 `.env.example` 脱敏模板；JWT Secret 强随机，泄露即轮换。
- 敏感接口（人审、工单流转、审计、评测运行、知识库上传）限 Admin，后端强制校验 scope。
- `tool_call_log` 按月分区/转储对象存储；审计与评测读走从库（后续读写分离）。
- 告警：死信率、P95 > 8s、人审超时、单任务成本突增；人工兜底 SOP 由 ApprovalsPage 承接。
