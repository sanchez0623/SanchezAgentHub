# AgentHub · 企业内部智能体平台（v1.1.5）

> 企业级 Agent 运行时（编排 + 工具 + 权限 + 评测）+ 首个业务闭环「运营哨兵 OpsSentry」。

AgentHub 把一句模糊的业务需求拆成可验证、可回溯、可人工干预的确定性执行链路：

> **「帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。」**

```
query_metric → compare_metric → kb_search → citation
                                        ↓
                          handoff → approval_required（interrupt + checkpoint）
                                        ↓ Admin 审批后从 checkpoint 恢复
                          create_ticket → notify → token → done
```

**核心工程原则**：LLM 只做抽取、规划、生成；业务规则判定、SQL、权限校验、状态流转、幂等与重试全部由确定性代码负责。

---

## 1. 功能与架构

| 层 | 组件 | 落点 |
|---|---|---|
| L1 网关 | JWT / RBAC / 行列级权限 / X-Trace-Id / 滑动窗口限流 / 审计切面 | `agenthub/gateway/` |
| L2 编排 | 显式状态机 `AgentState(TypedDict)`、四模式选择器、条件边、Checkpoint + HITL、分级降级与死信 | `agenthub/orchestrator/` |
| L3 能力 | Tool Registry + MCP、结构化输出自愈、RAG 混合检索、Data Gateway、三层缓存、Guardrails、Context、Model/Embedding Router | `agenthub/tools/`、`agenthub/rag/`、`agenthub/data_gateway/`、`agenthub/cache/`、`agenthub/guardrails/`、`agenthub/context/`、`agenthub/models/` |
| 数据层 | MySQL 8 / SQLite 双兼容、只读视图、SQL 白名单模板、游标分页、覆盖索引、按月分区 | `agenthub/db/` |
| 业务闭环 | 运营哨兵 OpsSentry（场景配置、Prompt 版本库、确定性规则） | `apps/ops_sentry/` |
| 评测与可观测 | 6 维 Judge、29 条 G1~G6 用例、8 条冒烟集、OTel 条件式导出、SLO 指标聚合 | `agenthub/eval/`、`agenthub/observability/` |
| Console | React 18 + Vite + AntD 5 暗黑主题，10 个路由页面，三栏 Chat 工作台与全局人审浮层 | `web/src/` |

**四模式编排**：`workflow`（固定 DAG）/ `plan_execute`（结构化计划）/ `react`（开放域探索）/ `supervisor`（多源并行），由 `agenthub/orchestrator/modes.py::select_mode` 选择；Workflow 模式不走 LLM，其余模式支持在线结构化规划并受意图白名单与必需工具完整性校验。

**SSE 六类事件契约**：`session / orchestration_start / orchestration_event / token / done / error`；`orchestration_event.eventType` 覆盖 `plan / step_start / step_result / tool_call / tool_result / approval_required / approval_result / handoff / fallback / citation / error`。

---

## 2. 快速开始

### 2.1 本地零依赖演示（无 Docker / 无外部密钥）

```bash
python -m pip install -r requirements.txt
python -m uvicorn agenthub.main:app --host 127.0.0.1 --port 8003 --reload
# 另开终端
cd web && npm install && npm run dev   # http://127.0.0.1:5176
```

默认 SQLite 文件库 `data/agenthub.db`、内存缓存与离线确定性规划/向量，一键跑通主链路。

演示账号：

| 账号 | 密码 | 角色 | 权限 |
|---|---|---|---|
| `zhangwei` | `agenthub123` | User · 华南 | 仅本科室/区域，写操作须转人审 |
| `admin` | `admin123` | Admin · ALL | 审批、工单流转、审计、评测运行、知识库上传 |

### 2.2 一键 Compose（含生产组件）

```bash
cp .env.example .env
# 在 .env 中设置强随机 JWT Secret、数据库密码与模型/嵌入密钥
docker compose up -d --build
```

服务与端口：`agenthub-api` 8003、`agenthub-web` 8080、`mysql:8`、`redis:7`、`pgvector`、`otel-collector`、`prometheus` 9090、`grafana` 3000（登录 `admin / agenthub-grafana`）；数据落 `agenthub_*` 命名卷持久化。指标链路：API span → Collector `spanmetrics` → Prometheus 抓取 → Grafana 看板，产生登录/聊天/工具调用流量后约 1 分钟出数。详细编排见 `deploy/` 与 `docs/deployment.md`。

---

## 3. 模型与嵌入供应商（只改配置，不改业务代码）

所有模型调用走 OpenAI 兼容协议，由 `ModelRouter` 与 `EmbeddingProvider` 抽象隔离厂商差异：

```env
# 推理模型（示例：商汤 SenseNova，base_url 填到 /v1）
AGENTHUB_OFFLINE_MODEL=0
AGENTHUB_STRONG_MODEL=sensenova-6.9-flash
AGENTHUB_STRONG_BASE_URL=https://token.sensenova.cn/v1
AGENTHUB_STRONG_API_KEY=<你的 Token>
AGENTHUB_FAST_MODEL=sensenova-6.9-flash
AGENTHUB_FAST_BASE_URL=https://token.sensenova.cn/v1
AGENTHUB_FAST_API_KEY=<你的 Token>
AGENTHUB_MODEL_TIMEOUT=25
AGENTHUB_MODEL_ENABLE_REASONING=false

# 嵌入供应商（示例：硅基流动 BAAI/bge-m3，1024 维）
AGENTHUB_EMBEDDING_PROVIDER=siliconflow
AGENTHUB_EMBEDDING_API_KEY=<你的 Token>
AGENTHUB_EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
AGENTHUB_EMBEDDING_MODEL=BAAI/bge-m3
AGENTHUB_EMBEDDING_DIMS=1024
AGENTHUB_EMBEDDING_AUTO_ACTIVATE=false
```

嵌入模型切换遵循五步维度治理（注册 profile → 影子重嵌 → G4 A/B → 别名原子切换 → 保留回滚），运维命令：

```bash
python scripts/switch_embedding.py probe      # 连通性与维度校验
python scripts/switch_embedding.py ab         # 影子 A/B（Recall@5 / MRR）
python scripts/switch_embedding.py switch     # 切别名 + 全量重嵌 + G4 门禁 + 回滚备份
python scripts/switch_embedding.py rollback   # 观察期内一键回滚
```

密钥只存本地 `.env`（已 gitignore），仓库仅保留 `.env.example` 脱敏模板。

---

## 4. 接口契约

| 分类 | 方法 / 路径 |
|---|---|
| 认证 | `POST /api/auth/login`、`GET /api/auth/me` |
| 聊天 | `POST /api/chat`（SSE）、`GET /api/chat/sessions`、`GET /api/chat/sessions/{id}/messages`、`GET /api/chat/resume/{thread_id}` |
| 工具 | `GET /api/tools`、`POST /api/tools/invoke` |
| 人审 | `GET /api/approvals`、`POST /api/approvals/decide`（Admin） |
| 工单 | `GET/POST /api/tickets`、`PUT /api/tickets/{id}/status` |
| 审计 | `GET /api/audit`、`GET /api/audit/tool-calls`（Admin） |
| 知识库 | `/api/kb/databases`（GET 列表 / POST 新建库）、`/docs`（列表 / 详情 / `/chunks` 分片）、`/docs/{id}`（PATCH 编辑·上下架 / DELETE 删除）、`/docs/{id}/reembed`（重新嵌入 202）、`/upload`（单文件 ≤ 20MB，202 异步）、`/upload/batch`（批量受理 ≤ 20 个/次，202 异步）、`/search`、`/eval`、`/stats` |
| 评测 | `/api/eval/cases`、`/run`、`/progress/{taskId}`、`/reports`、`/export`、`/ab` |
| 指标 | `GET /api/metrics/overview`、`GET /api/metrics/model-matrix` |
| 客户 / MCP | `GET /api/customers`、`POST /mcp`（JSON-RPC 2.0：`initialize / tools/list / tools/call / ping`） |

OpenAPI 文档：启动后访问 `http://127.0.0.1:8003/docs`。

---

## 5. 测试与 CI 门禁

```bash
python -m ruff check .                 # 代码规范
python -m mypy agenthub apps scripts   # 类型检查
python -m pytest -q                    # 单元 + 集成 + 冒烟（43 passed）
python scripts/smoke_eval.py           # 8 条冒烟集，综合分 ≥ 0.85，G3 越权零容忍
python scripts/smoke_eval.py --full    # 发版前 29 条 × 4 模式 A/B
python scripts/smoke_eval.py --rag-ab  # 换嵌入/检索供应商时的 G4 组专项
(cd web && npm run build)              # tsc --noEmit + vite build
docker compose config -q               # 编排校验
```

`.github/workflows/ci.yml` 在每次 push / PR 并行执行 `backend-quality`、`frontend-quality`、`eval-gate`、`container-build` 四组门禁；评测门禁把「评测体系」从展示功能变成交付门禁。单测与 CI 固定离线确定性模式（`local-hash` + 离线规划器），不依赖外部密钥。

---

## 6. 目录结构

```text
agenthub/                # 平台核心包
  api/routes/            # FastAPI 接口
  cache/ context/ data_gateway/ db/ gateway/ guardrails/
  models/ observability/ orchestrator/ rag/ eval/ tools/
apps/ops_sentry/         # 运营哨兵业务闭环（规则 / Prompt / 场景配置）
web/                     # AgentHub Console（React + Vite + AntD）
deploy/                  # Dockerfile / nginx / OTel / Grafana 编排配置
docs/                    # 部署与换模型指南、SQL 优化
scripts/                 # 冒烟评测门禁、嵌入供应商切换工具
tests/                   # 单元 / 集成 / 端到端评测
agenthub/eval/cases/     # G1~G6 29 条 JSON 评测用例（单一事实源）
DECISIONS.md             # 12 条 ADR（结论 / 理由 / 代价 / 可展开点）
```

---

## 7. 文档索引

- 架构设计蓝图：`AgentHub企业Agent平台架构设计.md`
- 架构决策记录：`DECISIONS.md`
- 内网部署与换模型指南：`docs/deployment.md`
- SQL 优化与 EXPLAIN 对比：`docs/sql-optimization.md`

---

## 8. 版本

**v1.1.5** — 修复评测自动批准后审批单残留 `pending`：`auto_approve` 路径直接调用 `resume_from_approval`，写操作（建跟进工单 + 通知负责人）已执行但 `approval.status` 未落终态，导致「人审待办」堆积一批其实已执行完的幽灵审批、工单与审批状态不一致；现将决策落库下沉到 `AgentGraph.resume_from_approval`（幂等，HTTP 路由与评测运行器共用），任意调用方都不会再让审批单停留在 `pending`。新增 IT-18 覆盖评测自动批准后的审批状态、决策人与工单归属。

**v1.1.4** — 修复 PDF 上传报「PDF 解析失败：No module named 'fitz'」：`requirements.txt` 与 `pyproject.toml` 补充声明 `PyMuPDF>=1.24` 并重建 API 镜像（此前运行镜像未安装 PyMuPDF，PDF 文档全部无法解析入库）；新增 IT-17 依赖声明回归，防止依赖清单再次漏项。

**v1.1.3** — 知识库入库改为可恢复异步任务 + 前端并发上传：新增 `agenthub/rag/ingest_jobs.py` 入库队列（2 个工作线程，DB 状态为源：`pending → processing → embedded / failed` + `error_message`，原子领取防重复，失败可重新嵌入重试；启动时把崩溃遗留的 `processing` 重置 `pending` 并重新入队恢复；完成后触发语义缓存 `kb` 失效）；`/upload`、`/upload/batch`、`/docs/{id}/reembed` 改为 202 受理入队，`PATCH` 标题/正文改动也入队重嵌（进行中文档返回 409）；Console 批量导入改为逐文件 3 路并发调单文件接口并显示上传进度，文档状态每 2 秒自动轮询、终态汇总提示、失败原因悬停可见，进行中文档禁用编辑/重嵌。新增 IT-16 覆盖异步入库、失败落库与重试恢复、崩溃恢复与 409 保护。

**v1.1.2** — 修复经 8080 网关上传/批量导入 >1MB 即返回 413 的问题：`deploy/nginx.conf` 的 `/api/` location 补充 `client_max_body_size 420m`（覆盖 20 文件 × 20MB + multipart 余量，原 nginx 默认 1m 导致 20MB 放宽形同虚设）与 `client_body_timeout 300s`；前端批量导入对无 JSON 体的 413 给出可读提示；新增网关配置回归测试 IT-15。

**v1.1.1** — 知识库支持批量导入并放宽文件上限：新增 `POST /api/kb/upload/batch`（Admin，单次最多 20 个文件，逐文件独立解析入库，单篇失败不影响其余，返回逐条成功/失败明细），单文件上限由 2MB 放宽到 20MB（单文件与批量一致）；Console 知识库页上传区改为多选/多文件拖拽（不自动上传）→「开始导入（N 个）」按钮 → 展示批量结果与失败原因明细；密级/默认有效期由批量请求统一传入，可在文档「编辑」中逐篇调整。

**v1.1.0** — 知识库管理补齐「新建 + 更新」：新增 `knowledge_base` 实体与 `POST /api/kb/databases` 新建知识库；新增文档管理接口 `GET /api/kb/docs`（列表）、`GET /docs/{id}`（详情）、`GET /docs/{id}/chunks`（分片）、`PATCH /docs/{id}`（编辑标题/正文/部门/密级/有效期/上下架，标题或正文改动自动重嵌）、`POST /docs/{id}/reembed`（重新嵌入）、`DELETE /docs/{id}`（删除文档+分片+向量）；`upload` 支持有效期并自动登记知识库；写操作统一触发语义缓存 `kb` 标签失效；`knowledge_doc` 增 `status` / `updated_at` 字段（旧库启动自动补列）；Console 知识库页改为真实文档表格 + 行操作（查看分片抽屉、编辑弹窗、重新嵌入、上下架、删除）与新建知识库弹窗，非 Admin 只读。

**v1.0.3** — 修复评测中心「四模式 A/B 对比」同步串行跑 8 组评测触发 Nginx 300s 读超时（HTTP 504）的问题：`/api/eval/ab` 改为后台线程异步执行（独立 DB 会话），新增互斥防重入锁（运行中重复提交返回 409）与 `GET /api/eval/ab/status` 进度/结果接口；前端改为轮询进度并实时展示已完成组合，刷新页面可恢复进行中任务或从 MySQL `ab_batch_id` 回显最近批次。

**v1.0.2** — 支持会话软删除（前端删除入口、归属校验与审计留痕）；审批驳回与写操作执行失败分支补充终稿落库与流式下发（此前仅落库于批准成功分支导致无下文）；删除会话联动撤回关联待审审批单（`cancelled` 状态，防孤儿待审单被误批准，已审记录永久保留），修复跨会话审批恢复回放串写。

**v1.0.1** — 修复人审批准 422（前端补传 query 参数 `approval_id`）与审批恢复事件回放链路（按 `thread_id` 拉取并携带 Bearer Token），审批列表补充 `decision_by` / `decision_note` 返回字段。

**v1.0.0** — 全栈实现完成：L1 网关 + L2 显式状态机与四模式 + L3 八个可复用能力组件 + 运营哨兵闭环 + 29 条评测与 CI 门禁 + 10 页面 Console + Compose 一键部署 + 12 条 ADR。
