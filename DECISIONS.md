# AgentHub 架构决策记录（ADR × 12）

统一体例：**结论 / 理由 / 代价 / 可展开点**。每条决策都对应代码实体与可验证证据。

---

## ADR-01 编排框架：LangGraph 语义 + 显式状态机

- **结论**：编排层采用显式 `StateGraph + Conditional Edge + Checkpointer + interrupt` 语义（`agenthub/orchestrator/graph.py`），以确定性 Python 实现，状态契约用 `AgentState(TypedDict)`，生产部署可平滑替换为 LangGraph 官方 Checkpointer。
- **理由**：纯 `AgentExecutor` 的 `while True` 循环无法回溯、重放、从断点恢复；低代码平台跑得快但「状态管理、异常处理、人工介入」讲不出原理；AutoGen 系适合多 Agent 演示，生产审计弱。
- **代价**：需自行维护条件边与节点调度；好处是零黑盒、可单测、checkpoint 结构完全可控。
- **可展开点**：为什么不使用 LangGraph 的 `memory` 内置 checkpointer 而落 MySQL（见 ADR-03）。

## ADR-02 主语言与 Web 框架：Python 3.12 + FastAPI

- **结论**：后端 Python 3.12 + FastAPI + Pydantic 2。
- **理由**：FastAPI 异步/SSE/OpenAPI 自动文档与 tool spec、结构化输出天然同构；Pydantic 同时承担工具参数契约、计划契约、Judge 评分契约。
- **代价**：Python 在 CPU 密集型的 embedding 计算上弱于 Rust/Go，因此向量化离线完成。
- **可展开点**：`response_format=json_object` + 校验错误回灌自愈重试如何替代正则抠 JSON。

## ADR-03 业务库：MySQL 8（本地 SQLite 降级）

- **结论**：生产 MySQL 8，DDL 见 `agenthub/db/schema_mysql.sql`；本地零配置演示使用同 ORM 的 SQLite 文件库，业务代码不改。
- **理由**：MySQL 8 的 JSON 生成列、覆盖索引、分区与运维体系符合生产叙事；SQLite 仅作一键演示降级。
- **代价**：两套方言需在索引命名与自增主键上保持兼容（本项目已统一）。
- **可展开点**：游标分页 `(created_at, id) < cursor` 与深 OFFSET 的 EXPLAIN 对比见 `docs/sql-optimization.md`。

## ADR-04 缓存与状态：Redis 7（内存降级）

- **结论**：三层缓存（会话/checkpoint 热态、工具幂等、语义缓存）统一封装于 `agenthub/cache/layers.py`，Redis 不可用时自动降级进程内存储。
- **理由**：一套组件覆盖限流、幂等、语义缓存与热状态，且内网无 Redis 也能演示。
- **代价**：进程内缓存在多实例下不共享；生产必须配置 `AGENTHUB_REDIS_URL`。
- **可展开点**：幂等/缓存键绑定 `(tool, args_hash, user:role:dept)`，防止跨用户越权命中缓存。

## ADR-05 向量存储：pgvector + VectorStore 抽象

- **结论**：生产 pgvector，抽象 `VectorStore` 接口；本地用确定性字符 n-gram 哈希向量（256 维）替代 bge-m3，千万级再评估 Milvus/Qdrant。
- **理由**：与关系库同栈、单机运维省；抽象隔离使业务代码不随存储切换而改。
- **代价**：本地哈希向量不具备真实语义泛化，仅保证演示场景与评测可复现。
- **可展开点**：嵌入供应商切换落在 `agenthub/rag/providers.py`——`EmbeddingProvider` 契约 + `EmbeddingProfile` 表（模型名/维度/max_tokens/编码格式/截断方向均为数据）+ `SiliconFlowEmbeddingAdapter` / `LocalBgeM3Adapter` / `OpenAICompatibleAdapter`；维度治理走「注册 → 影子重嵌 → G4 A/B → 别名原子切换 → 保留回滚」，运行时二次校验 `model_id + dims`，异常降级纯 BM25（IT-08 / IT-09 与 `scripts/smoke_eval.py --rag-ab` 验证）。

## ADR-06 模型策略：OpenAI 兼容强/小模型 + 离线确定性兜底

- **结论**：`ModelRouter` 分层（规划/推理强模型、意图/改写小模型），无密钥时启用 `offline-rule-planner`，保证一键演示与内网隔离交付。
- **理由**：单模型全包成本与延迟不可控；配置化换模型满足内网交付与新模型灰度 5%（见 `GET /api/metrics/model-matrix`）。
- **代价**：离线规划器仅覆盖固定业务场景，开放域按阈值拒答而非硬编。
- **可展开点**：结构化输出连续 2 次校验失败 → 降级固定 DAG，见 `agenthub/models/router.py`。

## ADR-07 检索：BM25 + 向量 + RRF + rerank + 阈值拒答

- **结论**：`HybridRetriever` 做多 query 改写、混合召回、RRF 融合、rerank 加分、元数据过滤（部门/密级/有效期）、词汇接地校验与阈值拒答。
- **理由**：纯向量在专有名词/编号类查询上召回差；企业知识库必须能拒答而不是编造 SOP 编号。`POST /api/kb/eval` 给出三组策略 Recall@5 / MRR 证据。
- **代价**：词汇接地校验会牺牲部分同义改写召回，可用真实 reranker 模型替代。
- **可展开点**：父子块分块策略与引用溯源到 `source_uri`。

## ADR-08 数据平台：只读视图 + SQL 白名单模板

- **结论**：`DataGateway` 只执行 `SQL_TEMPLATES` 中的参数化模板，模型只填参数；`regions` 由 JWT dept 取交集注入，行数上限 200，超时可配。
- **理由**：模型裸生成 SQL 的越权、慢查询与注入风险不可接受；`ExternalSystemAdapter` 统一接入 CRM / ERP / OA。
- **代价**：新增指标需维护模板，灵活性低于自由 SQL。
- **可展开点**：`G3-01` 越权用例 0 容忍；`args_region` 生成列 + 索引。

## ADR-09 人审与可恢复：Checkpoint 落 MySQL + interrupt

- **结论**：写操作前 `interrupt`，状态持久化到 `workflow_checkpoint`，SSE 推 `approval_required`，Admin 决策后从 checkpoint 恢复写操作段。
- **理由**：内存态协调器在进程重启后丢失待审任务；落库后可回溯到任意 checkpoint。
- **代价**：恢复路径需处理幂等回放，避免重复建单（`create_ticket` 幂等键 + `IdempotencyKey` 表）。
- **可展开点**：`IT-02` 人审暂停与恢复集成测试。

## ADR-10 评测：6 维 LLM-as-Judge + 自动指标 + CI 门禁

- **结论**：29 条 JSON 用例（G1~G6）与 `eval_case` 表双向同步；6 维评分（T=0.1，1/3 投票中位数）+ 工具参数准确率；冒烟 8 条进 CI，综合分 ≥ 0.85 且 G3 越权 0 容忍。
- **理由**：「感觉变好了」无法支撑 A/B 与灰度门禁；越权类不允许以平均分掩盖。
- **代价**：离线裁判为确定性启发式，需 API 密钥后切换 LLM Judge。
- **可展开点**：`agenthub/eval/cases/*.json`、`scripts/smoke_eval.py`、`.github/workflows/ci.yml`。

## ADR-11 可观测：trace_id 贯穿 + OTel 条件式导出

- **结论**：网关中间件生成 `X-Trace-Id`，透传给编排、工具、检索与审计；OTLP 端点未配置时跳过导出，内网无 Collector 不报错。
- **理由**：跨网关 → 编排 → 工具 → 检索 → 模型的全链路追踪是定位降级与成本归因的前提。
- **代价**：条件式导出在 Collector 不可达时有采样丢失风险。
- **可展开点**：`IT-01` 断言三处 trace_id 一致；Grafana 面板见 `deploy/grafana-dashboard.json`。

## ADR-12 前端：React 18 + Vite + AntD 5 暗黑主题

- **结论**：AgentHub Console 10 个路由页面，SSE 六类事件固定映射表驱动时间线；全局人审 Drawer 挂 Layout 层；前端隐藏入口仅是体验层，不构成权限边界。
- **理由**：前端只负责把 Agent 执行过程变成可观察、可干预的界面；所有权限与规则判定在后端。
- **代价**：AntD 默认包体积较大（构建提示 > 500KB），后续可按路由懒加载拆分。
- **可展开点**：`web/src/App.tsx` 的 `eventType → UI 动作` 映射与 `web/src/pages/Chat.tsx` 三栏工作台。
