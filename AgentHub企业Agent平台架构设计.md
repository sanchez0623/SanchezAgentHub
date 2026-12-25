# AgentHub · 企业内部智能体平台 — 完整架构设计

> **系统名称**：AgentHub（中文全称：企业内部智能体平台）
> **首个落地业务**：运营哨兵 OpsSentry（智能运营助手）
> **目标岗位**：深圳·福田「AI 应用工程师」（25-30K / 1-3 年 / 本科）
> **定位**：一个能跑通「模糊需求 → 任务拆解 → 查数据 → 查知识库 → 调内部系统 → 落工单 → 通知人」全链路、可演示、可审计、可评测的企业内部 Agent 平台。
> 本文既是工程蓝图，也是面试讲稿底稿：每个模块都写清**实现原理**与**选型理由**。

---

## 0. 系统命名与定位

**AgentHub = 企业级 Agent 运行时（编排 + 工具 + 权限 + 评测） + 一个真实业务闭环（运营哨兵 OpsSentry）。**

平台与业务分层命名，避免「一套框架 + 一个 Demo」混为一谈：

| 层级 | 名称 | 用途与出现位置 |
|---|---|---|
| 系统名 / 英文标识 | **AgentHub** | 全文统一指代平台；仓库、包、镜像、服务前缀 |
| 中文全称 | **企业内部智能体平台** | 设计文档、评审材料、简历项目名 |
| 仓库 / Python 包 | `agenthub` / `agenthub.*` | 代码顶层命名空间，见第 15 节目录结构 |
| 容器服务 | `agenthub-api`、`agenthub-web` | Compose 编排与 K8s 工作负载，见第 12 节 |
| 前端控制台 | **AgentHub Console** | 登录页标题、侧边栏品牌位 |
| 首个业务闭环 | **运营哨兵 OpsSentry** | 退款率监控 → SOP 检索 → 建单 → 通知的演示场景，见第 3 节 |
| 对外协议入口 | `AgentHub MCP` | `/mcp` 暴露的工具集标识 |

命名口径：**AgentHub 是平台，运营哨兵是跑在平台上的第一个 Agent 应用**。面试时先报平台名，再用业务闭环名落地讲链路，体现「沉淀可复用组件」而非「写死一个脚本」。

设计目标按优先级排：

1. 把 LLM 的不确定性关进工程笼子：权限、结构化契约、状态持久化、重试降级、审计留痕。
2. 每个技术点都能在一条演示需求里被触发、被追问、被讲出原理。
3. 有数字：评测集、A/B 对比、P95、成本、缓存命中率，证明「生产落地有实践和思考」。
4. 对齐岗位全部职责、要求与加分项，且每一条都能落到具体模块与可验证证据上。

**演示需求（全局唯一锚点）**：

> 「帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。」

这句话同时触发：多轮对话、任务拆解、结构化输出、工具调用、业务规则、数据平台查询、混合检索 RAG、RBAC、人审、通知、异常处理、引用溯源、可观测。

---

## 1. 设计原则与约束

六条原则贯穿全系统，也是所有 ADR 的判定依据：

| 原则 | 含义 | 违反时的症状 |
|---|---|---|
| **边界清晰** | LLM 只做抽取、规划、生成；规则判定、SQL、权限、状态流转一律由确定性代码负责 | 模型一句幻觉直接写脏业务库 |
| **契约优先** | 工具参数、模型输出、事件流、状态全部先定 Schema 再写实现 | 靠正则抠 JSON、靠字符串约定传参 |
| **状态可恢复** | 任何执行进度都能落盘、重放、从断点继续 | 进程一重启，待审任务全丢 |
| **最小权限** | 网关粗粒度 + 工具细粒度双层 RBAC，数据按行列级隔离 | 模型自由指定查询范围 |
| **可观测可评测** | trace_id 贯穿全链路，每个改动都能用评测集量化收益 | 只能说「感觉变好了」 |
| **渐进交付** | PoC 证可行 → 平台化抽组件 → 灰度上线，每阶段有明确验收物 | 一次性憋大招，讲不出演进过程 |

**约束**：单机可一键演示（Compose），但架构按多实例设计；密钥不入库；外部模型与数据平台均视为不可信/只读依赖，必须有超时、降级与兜底。

---

## 2. 总体架构

```mermaid
flowchart TB
  subgraph L0["L0 接入层"]
    WEB["AgentHub Console<br/>React18 + Vite + AntD<br/>Chat / Approvals / EvalDashboard / Knowledge"]
    IM["IM Bot / OpenAPI / MCP Client"]
  end
  subgraph L1["L1 网关与治理"]
    GW["FastAPI 网关<br/>JWT/SSO · RBAC · 限流 · 幂等 · trace_id · 审计切面"]
  end
  subgraph L2["L2 编排层（核心）"]
    ROUTE["意图路由 + 模式选择器"]
    GRAPH["LangGraph 状态机<br/>State / Conditional Edge / Checkpointer / interrupt"]
  end
  subgraph L3["L3 能力层"]
    TOOLS["Tool Registry<br/>OpenAPI Schema + scopes"]
    RAG["RAG Pipeline"]
    DATA["Data Gateway<br/>只读视图 + SQL 白名单"]
    CTX["Context / Memory"]
    GUARD["Guardrails"]
    ROUTER["Model Router"]
    CACHE["Cache 三层"]
    EVAL["Eval + OTel"]
  end
  subgraph L4["L4 数据层"]
    MY["MySQL 8"]
    RD["Redis 7"]
    VEC["pgvector"]
    OSS["对象存储"]
    DWP["公司数据平台（只读）"]
  end
  subgraph L5["L5 工程层"]
    CI["GitHub Actions · pytest/ruff/mypy · 评测门禁"]
    DEP["Compose / K8s · OTel + Langfuse · Prometheus + Grafana"]
  end
  L0 --> L1 --> L2 --> L3 --> L4
  L5 -.-> L1 & L2 & L3 & L4
```

**L0 接入层**：AgentHub Console，React 18 + Vite + AntD 5 暗黑主题，10 个页面（Login / Chat / Knowledge / RetrievalTest / RagEval / Customers / Tickets / Approvals / Dashboard / EvalDashboard）。SSE 流式输出，把 `plan / step / tool_call / tool_result / approval_required / citation / fallback` 画成时间线，让「思考过程」可见。多轮会话靠 `session_id` + 上下文摘要，不靠无限堆 messages。

**L1 网关与治理**：所有请求的唯一入口。签发 JWT、注入 `user_id / role / dept` 到上下文、限流、幂等键、分配 `trace_id`、写审计切面。RBAC 在这里做第一层粗粒度拦截，工具层做第二层细粒度拦截。

**L2 编排层**：全系统心脏，见第 4 节。

**L3 能力层**：八个可复用组件，每个都是独立目录、独立测试、独立 ADR，见第 5 节。这就是「沉淀可复用的 Agent 组件」的实体。

**L4 数据层**：MySQL 8 管结构化与审计，Redis 7 管状态/缓存/幂等，pgvector 管向量，对象存储管原文档，公司数据平台只出不进。

**L5 工程层**：CI 与评测门禁是「正式交付」和「Demo」的分界线。

---

## 3. 核心链路：运营哨兵 OpsSentry 跑通全栈

**运营哨兵**是 AgentHub 上的首个 Agent 应用，负责「指标异常 → 查 SOP → 建单 → 通知」这条运营处置闭环。模式选择器判定：目标明确、步骤多、含写操作 → **Plan-and-Execute 为主，写操作段切入 Workflow + 人审**。

| 步 | 动作 | 模式/组件 | 权限 | 失败策略 | 可验证点 |
|---|---|---|---|---|---|
| 0 | 出计划（结构化 JSON） | Plan-and-Execute + Pydantic | 无 | 解析失败回灌校验错误重试 1 次，再失败降级固定 DAG | 计划步数、每步 tool 名合法 |
| 1 | 查「上周华南区退款率」 | Data Gateway：`query_metric` | `data:read` + 行列级（dept=华南） | 超时退避重试 → 换小模型重抽参数 → 返回「数据不可用」并终止写操作 | SQL 命中白名单模板、行数上限 |
| 2 | 比对「比上上周高」 | **确定性业务规则函数**，不交给 LLM | 无 | 无（纯函数） | 单测覆盖边界与空值 |
| 3 | 检索对应 SOP | RAG：混合召回 → RRF → rerank → 元数据过滤 | `kb:read` + 密级/有效期 | 相似度低于阈值 → 拒答并标注「未找到 SOP」 | 引用覆盖率、Recall@5 |
| 4 | 建跟进工单 | Tool `create_ticket`，scopes=`ops:write` | RBAC + 幂等键 | 重试幂等；金额/外发触发 `interrupt` 人审 | 工单状态机 Pending→Processing→Done |
| 5 | 通知负责人 | Tool `notify`，scopes=`notify:send` | Admin 或人审放行 | 失败进 dead_letter + 告警 | 通知回执 |

SSE 事件流：

```
session → orchestration_start(mode=plan_execute)
→ orchestration_event(plan, steps=[...])
→ orchestration_event(step_start, idx=1)
→ orchestration_event(tool_call, name=query_metric)
→ orchestration_event(tool_result, status=ok, latency_ms=...)
→ orchestration_event(step_result, idx=1, value=...)
→ ... → orchestration_event(approval_required, action=create_ticket)
→ [前端弹窗 /api/approvals/decide] → orchestration_event(approval_result)
→ token（终稿分块，带 citation） → done
```

事件契约固定为 `session / orchestration_start / orchestration_event / token / done / error` 六类，细节靠 `eventType` 扩展，前端渲染层与编排逻辑解耦。

**关键设计**：LLM 负责「抽参数、出计划、写自然语言」，**不负责算业务规则、不负责生成 SQL、不负责决定权限**。这条边界是整份设计里最值得在面试时强调的一句。

---

## 4. 编排层实现原理

### 4.1 显式状态机

```python
class AgentState(TypedDict):
    messages: list[BaseMessage]
    plan: list[PlanStep]          # 结构化计划
    step_idx: int
    slots: dict                  # 槽位：区域/时间范围/指标
    tool_results: dict[str, Any]
    retry_count: dict[str, int]
    approvals: list[Approval]
    citations: list[Citation]
    trace_id: str
    error: ErrorInfo | None
```

LangGraph 落地：`StateGraph` + `Conditional Edge` 决定「继续调工具 / 下一步 / 结束 / 转人审 / 降级」，`Checkpointer` 把状态持久化到 MySQL（Redis 做热缓存），`interrupt` 支持人工审批后从 DB 恢复。相比把循环写在 `while True` 里，显式状态机可回溯、可重放、可观测、可单测。

### 4.2 四模式选择器（加分项全覆盖）

| 模式 | 适用 | 判断依据 | 代价 |
|---|---|---|---|
| **Workflow（固定 DAG）** | 确定性高、要审计的流程（工单处置、对账） | 步骤与顺序可预先枚举 | 灵活性差 |
| **Plan-and-Execute** | 步骤多、目标明确、需可回溯 | 能先出合法计划，执行中可修订 | 规划本身耗 token |
| **ReAct** | 开放域探索、工具不确定 | `Thought → Action → Observation` 循环到终止条件 | 循环不可控、成本不可预测，必须设 `max_steps` 与预算 |
| **Multi-Agent（Supervisor）** | 需角色隔离/并行独立信息源 | 子任务互不依赖、可拼装 | 协调开销、错误传播 |

选型不靠拍脑袋：用评测集的 A/B 数据决定。行业已形成的边界是——单 Agent 基线成功率超过约 45% 后继续加 Agent 收益接近零或为负；顺序推理（耦合度高）任务上多 Agent 反而明显下降；只有**并行独立的信息源**才稳定拿到红利。所以 Supervisor 只用于「多源调研」这类宽而浅的任务，绝不用在串行业务链路上。讲出「我什么时候不加 Agent」比「我实现了 Multi-Agent」更值钱。

### 4.3 异常处理：不靠 try/except 一把抓

单步超时 → 指数退避重试（带 jitter）→ 换小模型重抽参数 → 降级到模板化 Workflow → 仍失败则写 `dead_letter` + 告警 + 人工兜底。所有分支写 `tool_call_log.err_code` 与 `fallback` 事件。

**可恢复**靠 checkpoint（进程重启后从 MySQL 恢复待审任务），**可审计**靠 `trace_id` 贯穿全链路。这两点是「生产落地」和「本机演示」的分水岭。

---

## 5. 能力层实现原理

### 5.1 Tool Calling：模型只出意图，运行时才执行

模型输出 `{name, arguments}` 的结构化 JSON；服务端四步：**Schema 校验 → RBAC 权限校验（用户角色 × 工具 × 参数范围，即「授权范围内调用」）→ 执行（超时/重试/幂等键/熔断）→ 结果作为 `tool` message 回填上下文**驱动下一轮。

内部服务、第三方 API、本地函数三种来源对 Agent 完全同构：

```python
@tool(name="create_ticket", scopes=["ops:write"],
      timeout=3, idempotent=True, source="internal")
def create_ticket(args: CreateTicketArgs) -> TicketResult: ...
```

注册时自动生成 OpenAI 格式 tool spec（`description` 写清何时用/何时别用），运行时按 `scopes` 拦截。新增工具 = 写一个 schema + 一个函数 + 一条单测，不改编排代码。这就把「封装为工具供授权范围内调用」和「沉淀可复用组件」落成了实体。工具同时通过 `/mcp` 以 MCP 协议暴露给外部 Agent 与 IDE。

### 5.2 结构化输出与自愈

用 JSON Schema + Pydantic 定义输出契约，模型 API 走 `response_format` / tool calling 的约束模式。解析失败不是正则硬抠，而是把校验错误回灌模型做一次修复重试；两次失败转降级路径（固定 DAG 或人工）。计划、工具参数、Judge 评分全部走这条通道。

### 5.3 RAG：如何「确保准确、相关的业务数据」

**离线**：解析 → 语义分块（父子块）→ bge-m3 向量化 → 写 pgvector + MySQL 元数据（部门、密级、有效期、来源 URI）。
**在线**：查询改写/多 query → BM25 关键词 + 向量混合召回 → RRF 融合 → bge-reranker 重排 → 元数据过滤 → 相似度阈值 → 上下文压缩 → 带引用生成；低于阈值**直接拒答**，不硬编。

优化召回策略要有证据：用 `eval_case` 跑 Recall@5、MRR、答案有引用率，对比「纯向量 / 混合 / 混合+rerank」三组数字，再补一组 RAG 开关对比，把结论写成 ADR。

嵌入模型与向量化服务通过 `EmbeddingProvider` 抽象接入，可对接第三方嵌入接口并按 profile 版本化切换，见 5.8 节。

### 5.4 Data Gateway：对接公司数据平台的安全红线

**只读视图 + SQL 白名单模板 + 行列级权限 + 结果行数上限 + 查询超时**。模型只填模板参数（指标、区域、时间窗），**绝不生成裸 SQL 直连生产主库**。示例：

```sql
-- 模板 id=metric_by_region（只读视图 v_ops_metrics）
SELECT metric_value, period FROM v_ops_metrics
WHERE metric = :metric AND region IN (:regions) AND period BETWEEN :from AND :to
LIMIT :row_limit;
```

`regions` 由 JWT 的 dept 与角色取交集注入，不由模型自由指定。这既是「对接公司数据平台、确保 AI 应用能获取准确相关的业务数据」，也是「LLM + 业务规则」结合的安全体现。定义 `ExternalSystemAdapter` 抽象基类统一接入 CRM / ERP / OA，适配器实现与 Agent 逻辑解耦。

### 5.5 缓存三层

1. **会话与 checkpoint**：Redis 存热状态，MySQL 存持久版本。
2. **工具结果幂等缓存**：`(tool_name, args_hash)` → 结果，写操作配幂等键，避免重试产生重复工单。
3. **语义缓存**：query 向量相似度 > 0.95 且 TTL 内、且未命中知识库/数据失效标签 → 复用答案。

要讲的数字：命中率、P95 降幅、单任务 token 成本降幅。

### 5.6 Guardrails / Context / Model Router

- **Guardrails**：输入做注入与 PII 检测；工具参数做二次 Schema 校验；输出做引用覆盖与敏感词检查；外发类动作强制人审。
- **Context**：滚动摘要 + 关键槽位抽取 + 长期记忆（用户画像、跨会话召回），控制上下文长度不随轮数线性膨胀。
- **Model Router**：规划/推理用强模型 API（OpenAI 兼容格式，配置可切 DeepSeek / Qwen / 混元）；意图分类、参数抽取、查询改写用小模型或本地 Ollama 兜底。配一张评测矩阵（任务成功率、工具参数准确率、延迟、单次成本），新模型上线先跑评测集再灰度 5% —— 直接对应「持续跟进新模型、评估实用性并推动合适的技术落地」。嵌入侧同理走 `EmbeddingProvider` 抽象，见 5.8 节。

### 5.7 人审（HITL）

敏感操作暂停 → `interrupt` + checkpoint 落 MySQL → SSE 推 `approval_required` → 前端弹窗 → Admin 决策（批准/驳回/改参数）→ 从 checkpoint 恢复执行 → 写审计。相比内存态协调器，进程重启不丢待审，且可回溯到任意 checkpoint。

### 5.8 扩展性设计：可插拔 Provider 与第三方嵌入服务接入

扩展性不是「留了配置文件」，而是**每个可能变化的点都有抽象接口、契约元数据、切换流程与回归用例**。全系统扩展点盘点：

| 变化点 | 抽象 / 契约 | 新增一个实现要动什么 | 是否需要停机 |
|---|---|---|---|
| 工具 | Tool Registry（`@tool` + scopes + spec 自动生成） | 一个 Schema + 一个函数 + 一条单测 | 否，热注册 |
| 编排模式 | `ModeSelector` + LangGraph 子图 | 一个子图 + 一组评测基线 | 否，路由配置 |
| 外部业务系统 | `ExternalSystemAdapter` 抽象基类 | 一个适配器类 + 白名单模板 | 否 |
| 模型（推理） | Model Router（OpenAI 兼容格式） | 一条模型配置 + 评测矩阵一行 | 否，灰度 |
| **模型（嵌入）** | **`EmbeddingProvider` 抽象基类** | **一个 Adapter + 一个 embedding profile** | **否，影子库 + 别名切换** |
| 向量存储 | `VectorStore` 接口 | 一个实现类 | 否，演进路径已定义 |
| 检索策略 | RAG Pipeline 可组合算子 | 一个算子 + 一组 A/B 评测 | 否 |
| 评测用例 | `agenthub/eval/cases/*.json` | 一份 JSON + 一条集成断言 | 否 |
| 前端事件 | SSE `eventType → UI 动作` 映射表 | 映射表一行 | 否 |
| 部署形态 | Compose / K8s 双套清单 | 一份编排文件 | 视形态 |

结论：**RAG 能对接第三方嵌入接口，而且不需要改 RAG Pipeline 一行代码**。RAG 只依赖 `EmbeddingProvider.embed_texts()` 契约，不依赖任何厂商 SDK。

#### 5.8.1 契约设计

```python
class EmbeddingProvider(ABC):
    @abstractmethod
    async def embed_texts(self, texts: list[str], *, trace_id: str) -> list[list[float]]: ...

    @property
    def profile(self) -> EmbeddingProfile: ...   # model_id / dims / max_tokens / encoding_format

class SiliconFlowEmbeddingAdapter(EmbeddingProvider): ...
class LocalBgeM3Adapter(EmbeddingProvider): ...        # 本地 Ollama，敏感文档通道
class OpenAICompatibleAdapter(EmbeddingProvider): ...  # 任意兼容实现
```

`EmbeddingProfile` 落 `embedding_profile` 表（`profile_id / provider / model_id / dims / max_tokens / encoding_format / truncation_direction / status`），`knowledge_chunk` 带 `profile_id` 外键。**维度、模型名、截断策略是数据而不是常量**，这是能换供应商的前提。

#### 5.8.2 第三方嵌入接口对接要点

以 SiliconFlow 嵌入接口为例，它提供 OpenAI 兼容的 `POST /embeddings`，鉴权用 `Authorization: Bearer {API Key}`。适配时逐项落到配置与代码：

| 接口能力 | 架构落点 |
|---|---|
| `model` 可选 `BAAI/bge-m3`、`Pro/BAAI/bge-m3`（8192 token）、`BAAI/bge-large-zh-v1.5`（512）、`Qwen/Qwen3-Embedding-8B/4B/0.6B`（32768） | 写进 `embedding_profile.model_id`；`max_tokens` 决定离线分块上限，不做运行时猜测 |
| `input` 支持字符串或**字符串数组** | 离线入库按 `max_tokens` 与批量上限切批，一次请求处理多条分片，减少 RTT |
| `encoding_format` = `float` / `base64` | 统一取 `float`，`base64` 仅在带宽受限时由 Adapter 内部解码后仍以 `list[float]` 出契约 |
| `dimensions` 仅 Qwen3 系列可调（8B 至 4096、4B 至 2560、0.6B 至 1024） | 作为 profile 的显式字段，**必须与 pgvector 列维度一致**，注册时做契约校验 |
| `truncation_direction` = `left` / `right` | 按文档类型配置：默认 `right` 保留开头适用范围，长条款类可设 `left` 保留末尾处置动作；由 Recall@5 评测决定，不拍脑袋 |
| `user` 用于请求追踪与速率限制 | 注入 `tenant_id / user_id`，网关侧令牌桶限流，对齐多租户计费口径 |
| `X-Trace-Id` 自定义追踪 ID、W3C Trace Context `traceparent`、响应头 `x-siliconcloud-trace-id` | **把内部 `trace_id` 写进 `X-Trace-Id`**，把响应头回写 `tool_call_log` 与 OTel span attribute，排查时任一 ID 均可贯通 |
| 响应 `object=list` / `model` / `data` / `usage` | `data` 转 `list[list[float]]`，`usage` 汇入成本看板，与第 10 节的 token 指标同源 |
| 另有 `Qwen/Qwen3-VL-Embedding-8B` 支持图片 URL/base64 与图文混合输入列表 | 预留多模态知识库扩展点：新增 `MultimodalEmbeddingProvider` 子接口，不改检索链路 |

**免费/低成本额度适合 PoC 阶段验证链路**，但官方文档明确说明会对模型做定期变更，包括模型上下线与服务能力调整。这条恰恰是必须做 Provider 抽象、评测矩阵与灰度切换的理由：**供应商会变，契约不能变**。生产可用性与额度口径以平台官方模型列表与公告为准，架构只保证「变了能切、切了可回滚、切完有数字」。

#### 5.8.3 维度治理：换模型真正的难点

换嵌入模型不是改一行配置，因为**查询向量与文档向量必须处于同一语义空间与同一维度**。错配的表现是召回静默劣化，比报错更危险。因此切换走固定五步：

1. **注册新 profile** → 校验 `dims` 与目标 pgvector 列一致，不一致则建新 collection（一 profile 一 collection，不做原地改列）。
2. **影子重嵌**：离线任务用新 profile 全量重嵌到影子 collection，进度与失败分片写 `knowledge_chunk.status`。
3. **影子评测**：用第 11 节的评测集对新旧 profile 各跑一次 Recall@5 / MRR / 引用覆盖率，产出 A/B 报告；任一维度下降 > 0.5 分不允许切换。
4. **别名切换**：`VectorStore` 的 collection 别名原子指向新 profile；在线 `QueryEmbedder` 从别名反查 profile，运行时二次校验 `model_id + dims`，不一致直接拒绝查询。
5. **保留回滚**：旧 collection 与旧 profile 保留一个观察周期，`status=deprecated` 但数据不删，回滚即改别名。

这套流程把「跟进新模型、评估实用性并推动落地」变成可演示的操作，而不是口头结论。

#### 5.8.4 降级、合规与成本

- **数据出域分级**：`knowledge_doc.security_level` 已有的密级字段直接复用。公开/非敏文档走第三方低成本接口；内部/机密文档走本地 `LocalBgeM3Adapter`。分片级路由由离线入库任务判定，在线检索按别名对应的 profile 执行，两者不混用。
- **故障降级链**：第三方超时/429 → 令牌桶退避重试（带 jitter）→ 语义缓存命中则直接复用 → **降级为纯 BM25 关键词检索**（混合检索里 BM25 本就是独立一路，无需嵌入即可工作）→ 仍不可用则写入待嵌入队列并告警，返回「知识库暂不可用」而非编造答案。绝不把本地 profile 的查询向量打进第三方 profile 的索引。
- **成本**：`usage` 与批量切批策略进成本看板；语义缓存命中率是抵消外部调用成本的主要杠杆，与第 5.5 节三层缓存共用一套指标。
- **限流与配额**：`user` 字段 + 网关令牌桶双保险；离线重嵌任务限速运行，不与在线问答抢配额。

同一套 `EmbeddingProvider` 抽象可平移到 rerank 与 LLM 供应商切换，Model Router 与 RAG Pipeline 都不需要感知厂商差异。

---

## 6. 数据层：表设计与 SQL 优化

**MySQL 8**（岗位点名的常用数据库），关键表：

```sql
CREATE TABLE session (
  session_id   CHAR(36) PRIMARY KEY,
  user_id      VARCHAR(64) NOT NULL,
  mode         VARCHAR(32) NOT NULL,
  status       VARCHAR(16) NOT NULL,
  created_at   DATETIME(3) NOT NULL,
  updated_at   DATETIME(3) NOT NULL,
  KEY idx_user_time (user_id, created_at DESC)
) ENGINE=InnoDB;

CREATE TABLE tool_call_log (
  id           BIGINT PRIMARY KEY AUTO_INCREMENT,
  trace_id     CHAR(36) NOT NULL,
  session_id   CHAR(36) NOT NULL,
  tool_name    VARCHAR(64) NOT NULL,
  args_json    JSON,
  result_json  JSON,
  status       VARCHAR(16) NOT NULL,
  err_code     VARCHAR(32),
  latency_ms   INT,
  retry_cnt    TINYINT DEFAULT 0,
  caller       VARCHAR(64),
  created_at   DATETIME(3) NOT NULL,
  KEY idx_tool_status_time (tool_name, status, created_at),
  KEY idx_trace (trace_id),
  KEY idx_session_time (session_id, created_at)
) ENGINE=InnoDB;
```

其余：`message`、`workflow_checkpoint(thread_id, checkpoint_id, parent_id, state_json)`、`approval`、`knowledge_doc`（含 dept / security_level / effective_from-to）、`knowledge_chunk`、`eval_case` / `eval_report`、`audit_log`、`idempotency_key`。

**SQL 优化清单（面试可逐条讲）**：

- 分页用**游标** `(created_at, id) < 游标`，不用深 OFFSET；会话消息与审计列表都走联合索引。
- `tool_call_log` 建 `(tool_name, status, created_at)` 覆盖运营看板的分组统计，避免 filesort。
- 用 `EXPLAIN` 对比加索引前后 rows / type；慢查询日志 + 按月归档 `tool_call_log`（分区或定期转储对象存储）。
- 禁 `SELECT *`；JSON 列的高频过滤字段提升为**生成列 + 索引**；批量写入用 `INSERT ... ON DUPLICATE KEY UPDATE`。
- 读写分离留给后续：审计与评测读走从库，主库只承接会话与写操作。

**向量存储**：pgvector（与关系库同栈、单机演示运维省）为主选，抽象成 `VectorStore` 接口；数据量到千万级再评估 Milvus 或 Qdrant，演进路径写进 ADR，业务代码不改。

---

## 7. 接口契约

| 分类 | 方法 / 路径 | 说明 |
|---|---|---|
| 认证 | `POST /api/auth/login`、`GET /api/auth/me` | JWT，User/Admin 双角色 |
| 聊天 | `POST /api/chat` | SSE 流式，请求体带 `orchestrationMode` |
| 工具 | `GET /api/tools`、`POST /api/tools/invoke` | Tool Registry 元数据与受控调用 |
| 人审 | `GET /api/approvals`、`POST /api/approvals/decide` | 限 Admin |
| 工单 | `GET/POST /api/tickets`、`PUT /api/tickets/{id}/status` | 状态机 |
| 审计 | `GET /api/audit` | 限 Admin |
| 知识库 | `/api/kb/databases`（GET/POST）、`/docs`、`/docs/{id}`（GET/PATCH/DELETE）、`/docs/{id}/chunks`、`/docs/{id}/reembed`、`/upload`、`/upload/batch`、`/search`、`/eval`、`/stats` | 知识库管理到召回评测 |
| 评测 | `/api/eval/run`、`/progress/{taskId}`、`/reports`、`/export` | 评测运行、进度、报告与导出 |
| 指标 | `GET /api/metrics/overview` | P95 / 单次成本 / 评测综合分 |
| MCP | `/mcp` | 暴露 CRM / 知识库工具 |

SSE `orchestration_event.eventType`：`plan` / `step_start` / `step_result` / `tool_call` / `tool_result` / `approval_required` / `approval_result` / `handoff` / `fallback` / `citation` / `error`。

---

## 8. AgentHub Console 前端页面设计与布局

前端只承担一件事：**把 Agent 的执行过程变成可观察、可干预的界面**。所有安全判定在后端，前端隐藏入口只是体验层，不构成权限边界。

### 8.1 全局壳层布局

```
┌───────────────────────────────────────────────────────────────────────┐
│ Sider 220px        │ Header 56px                                      │
│ ┌───────────────┐  │ 面包屑 · 环境标识 · 编排模式 · 服务状态灯 · 用户  │
│ │ AgentHub 品牌 │  ├──────────────────────────────────────────────────┤
│ │ [平台]        │  │ Content（24px padding，min-width 1280）           │
│ │  对话工作台    │  │  <Outlet /> 路由出口                             │
│ │  人审待办 ③   │  │                                                  │
│ │  评测中心      │  │                                                  │
│ │  运营看板      │  │                                                  │
│ │ [业务]        │  │                                                  │
│ │  知识库        │  │                                                  │
│ │  客户 / 工单   │  │                       ┌──────────────────────┐  │
│ │ [管理]        │  │                       │ 全局人审浮层 Drawer  │  │
│ │  审计日志 ⚙    │  │                       │（任意页面可弹出）    │  │
│ │ ───────────── │  │                       └──────────────────────┘  │
│ │ avatar 角色    │  │                                                  │
│ └───────────────┘  │                                                  │
└───────────────────────────────────────────────────────────────────────┘
```

- **Sider**：AntD `Layout.Sider` 固定 220px，暗色，分组标题用 11px 大写灰字；人审待办带未决数量 Badge，审计日志仅 Admin 可见（后端同时限权）。
- **Header**：左侧面包屑 + 环境标签（DEV/STAGING/PROD），右侧编排模式下拉（Workflow / Plan-and-Execute / ReAct / Supervisor）、服务状态灯（读 `/api/health`）、用户头像与退出。
- **Content**：24px 内边距，卡片式分区，页面最大宽 1600px 居中；所有列表页统一「筛选区 → 表格/卡片区 → 分页/抽屉」三段式。
- **全局人审浮层**：`ApprovalModal` 挂在 Layout 层，SSE 收到 `approval_required` 即从任意页面弹出，不依赖当前路由；决策后回到原页面并从 checkpoint 恢复。

### 8.2 路由与守卫

| 路由 | 页面 | 角色 | 核心用途 |
|---|---|---|---|
| `/login` | LoginPage | 匿名 | JWT 登录，品牌位 + 双角色说明 |
| `/chat` | ChatPage | User/Admin | 对话工作台（主页面） |
| `/approvals` | ApprovalsPage | Admin | 人审待办与决策 |
| `/eval` | EvalDashboard | User/Admin | 评测运行、雷达图、A/B 对比、趋势 |
| `/dashboard` | DashboardPage | User/Admin | 客户价值看板 |
| `/knowledge` | KnowledgePage | User/Admin | 知识库与文档管理 |
| `/retrieval` | RetrievalTestPage | User/Admin | 混合检索调试 |
| `/rag-eval` | RagEvalPage | User/Admin | 召回率评测 |
| `/customers` | CustomersPage | User/Admin | 客户 CRUD（按归属人隔离） |
| `/tickets` | TicketsPage | User/Admin | 工单状态流转 |

`react-router-dom` 的 `RequireAuth` 守卫读 `auth` Context 中的 JWT 与 role，未登录跳 `/login`，Admin 路由对 User 返回 403 页而非静默隐藏。

### 8.3 主页面 ChatPage 布局（重点）

三栏自适应，中间栏优先：

```
┌──────────┬────────────────────────────────┬──────────────────────┐
│ 会话列表  │ 消息区（flex，滚动）           │ 执行时间线 360px      │
│ 240px    │ ┌────────────────────────────┐ │ ┌──────────────────┐ │
│ + 新建   │ │ user 气泡 / assistant 气泡 │ │ │ 模式:Plan-Exec    │ │
│ 搜索框   │ │ 终稿 Markdown + 引用角标   │ │ │ ──────────────── │ │
│ 按日分组 │ │  typing 分块流式            │ │ │ ● plan  5 steps   │ │
│          │ └────────────────────────────┘ │ │ ● step 1 done     │ │
│          │ ┌────────────────────────────┐ │ │   tool_call        │ │
│          │ │ 输入框 + 模式选择 + 发送    │ │ │   query_metric    │ │
│          │ │ 上行：提示词模板 / 附件     │ │ │   latency 320ms   │ │
│          │ └────────────────────────────┘ │ │ ● step 2 running  │ │
│          │  trace_id · 耗时 · token 成本  │ │ │ ○ approval_req    │ │
│          │  （每轮消息底部状态条）        │ │ └──────────────────┘ │
└──────────┴────────────────────────────────┴──────────────────────┘
```

- **消息区**：`react-markdown` + `remark-gfm` + `rehype-highlight` 渲染终稿；引用角标 `[1]` 悬浮显示 SOP 片段与来源 URI，点击定位到右栏 citation 节点。
- **执行时间线**：`Panels.tsx` 把 SSE 的 `orchestration_event` 按 `step_idx` 组成可折叠步骤链，每步下挂 `tool_call / tool_result` 明细（参数 JSON、耗时、err_code、retry_cnt），`fallback` 与 `error` 用琥珀/红色高亮。右栏可收起，收起后消息区占满。
- **输入区**：多行输入 + 编排模式下拉 + 提示词模板快捷插入；流式期间发送按钮变「停止」，停止即取消 SSE 并写 `error` 事件。
- **状态条**：展示 `trace_id`、端到端耗时、本轮 token 成本、缓存是否命中——把第 10 节的指标下沉到单次对话粒度。

### 8.4 其余页面布局要点

| 页面 | 布局与交互要点 |
|---|---|
| ApprovalsPage | 左列表（待决/已决 Tab）+ 右详情卡：工具名、参数 JSON、触发原因、风险等级；底部「批准 / 驳回 / 改参数后批准」三按钮，改参数弹出 JSON 编辑器 |
| EvalDashboard | 顶部运行控制条（用例集 / 模式多选 / 并发 / 重试 / 开始 / 取消）+ SSE 进度条；中部 6 维雷达图 + A/B 对比表 + RAG 开关对比；下部历史趋势折线 + 报告列表，行展开 Drawer 显示逐用例对话时间线与工具链 |
| DashboardPage | 三张大数字卡（P95 延迟 / 单次 token 成本 / 评测综合分）+ 工具调用次数趋势 + 模式分布饼图 + 降级/死信告警条 |
| KnowledgePage | 左侧知识库树，右侧文档表格（状态：解析中/已嵌入/失败）+ 上传拖拽区；行操作「查看分片」「重新嵌入」「删除」 |
| RetrievalTestPage | 上：查询输入 + 检索参数（top_k / 是否重排 / 阈值）；下：双栏对照「BM25 结果 / 向量结果 / RRF 融合结果」，逐条显示得分与命中标记 |
| RagEvalPage | 用例集选择 + 运行；结果表展示 Recall@5、MRR、引用覆盖率，支持按 query 展开召回详情 |
| CustomersPage | 筛选区 + 表格 + 右侧 CrmPanel 抽屉（客户详情、联系人、跟进记录时间线）；普通用户仅见归属自己的行 |
| TicketsPage | 看板视图（Pending / Processing / Done / Rejected 四列）+ 表格视图切换；状态流转按钮仅 Admin 可点 |
| LoginPage | 左右分栏：左侧品牌与平台能力简介，右侧登录表单与演示账号提示 |

### 8.5 组件与状态分层

| 层 | 方案 | 负责什么 |
|---|---|---|
| 服务端态 | TanStack Query | REST 资源的缓存、失效、分页、乐观更新 |
| 会话态 | `AuthContext` / `SSEContext` / `ApprovalContext` | JWT 与角色、SSE 连接与事件总线、全局人审 |
| 局部态 | `useState` / `useReducer` | 表单、抽屉开关、时间线折叠态 |
| 事件流 | `useAgentStream(sessionId)` 自定义 hook | 封装 fetch-stream 解析 SSE、断线重连、`trace_id` 透传、事件分发到时间线与全局人审 |

SSE 事件到 UI 的映射固定成一张表，新增 `eventType` 只改映射、不改组件：

| eventType | UI 动作 |
|---|---|
| `session` / `orchestration_start` | 建会话、右栏置顶显示模式 |
| `plan` | 渲染可折叠计划卡（N 步） |
| `step_start` / `step_result` | 时间线步骤状态切换 |
| `tool_call` / `tool_result` | 步骤下挂工具明细（参数、耗时、err_code） |
| `approval_required` | 全局 Drawer 弹出，冻结发送按钮 |
| `approval_result` | Drawer 关闭，时间线标记决策人与结论 |
| `citation` | 终稿插入角标，右栏追加来源卡 |
| `fallback` / `error` | 琥珀/红高亮 + 顶部 Alert |
| `token` / `done` | 打字机式追加终稿，结束时刷新状态条 |

### 8.6 视觉规范与状态设计

- 暗黑主题 token：背景 `#0f1115` / 面板 `#171a21` / 边框 `#262b36` / 主色青蓝 `#3b82f6`；语义色：工具调用紫、成功绿、人审琥珀、拒绝红、引用青。
- 数字与 JSON 一律等宽字体，表格右对齐数值列；步骤链用左侧竖线 + 状态圆点表达时序。
- 动效克制：仅流式光标、运行中转圈、人审脉冲提示三处，避免动画干扰长时间排查。
- 每个数据视图必须有**加载骨架 / 空态插画与引导按钮 / 错误态重试按钮**三态；SSE 断线显示「重连中」并在恢复后补齐时间线（靠 `trace_id` 拉取 `tool_call_log` 回放）。

---

## 9. 选型与取舍（ADR 摘要）

| 决策 | 选择 | 被否决方案与理由 |
|---|---|---|
| 编排框架 | **LangGraph** | 纯 AgentExecutor：状态持久化/条件分支/人工介入弱；低代码平台：跑得快，但「设计并实现工作流、状态管理、异常处理」讲不出原理，也不利于沉淀自有组件；AutoGen 系：多 Agent 演示好，生产可控性与审计弱，仅用于 Supervisor 子场景 |
| 主语言 | **Python 3.12 + FastAPI** | 对齐岗位语言口径；FastAPI 异步/SSE/自动 OpenAPI，与 tool spec、Pydantic 结构化输出天然同构 |
| 前端 | **React 18 + Vite + AntD 5** | 只为把 Agent 思考过程可视化，不做重前端 |
| 业务库 | **MySQL 8** | SQLite：并发写锁与权限体系不适合生产叙事；Oracle/SQL Server 运维成本高，个人项目不划算 |
| 缓存/状态 | **Redis 7** | 会话、checkpoint 热缓存、幂等键、限流、语义缓存一套搞定 |
| 向量 | **pgvector** | Milvus 对单机作品集过重；抽象接口留切换路径 |
| 模型 | **OpenAI 兼容强模型 API + 本地小模型** | 单模型全包：成本与延迟不可控；配置化换模型满足内网交付 |
| 嵌入服务 | **`EmbeddingProvider` 抽象 + 可插拔 Adapter** | 在 RAG Pipeline 里写死厂商 SDK：模型上下线、维度变更、出域合规都无法收敛 |
| 索引演进 | **profile 版本化 collection + 别名切换** | 原地改向量列维度：需停机重嵌且不可回滚，查询/文档向量错配会静默劣化召回 |
| 检索 | **BM25 + 向量 + RRF + rerank** | 纯向量在专有名词/编号类查询上召回差，评测数据可证 |
| 数据平台 | **只读视图 + 白名单模板** | 模型裸生成 SQL：越权与慢查询风险不可接受 |
| 评测 | **6 维 LLM-as-Judge + 自动指标** | 只看「感觉不错」无法支撑 A/B 与灰度门禁 |
| 可观测 | **OpenTelemetry + Langfuse + Prometheus/Grafana** | 进程内指标在多实例下不聚合 |
| AI Coding | **Cursor / Claude Code，人定契约** | 全交给 AI 生成：权限边界与 Schema 契约不可控，评测集 + CI 做门禁 |

ADR 统一体例：每条写「结论 / 理由 / 代价 / 可展开点」，共 14 条，集中放在 `DECISIONS.md`，与 `docs/deployment.md` 的内网部署与换模型指南配套。

---

## 10. 评测、可观测与运营指标

**评测体系**：6 维 LLM-as-Judge（准确/完整/相关/低幻觉/工具/效率，T=0.1，支持 1/3 次投票取中位数）+ 自动指标（工具参数准确率、响应效率）；4 模式 A/B 对比 + RAG 开关对比 + 历史趋势 + Markdown/JSON 报告导出 + 用例分组管理（预置 29 条，可自定义）。

**指标看板**：任务完成率、工具调用参数准确率、Recall@5 / MRR、引用覆盖率、拒答准确率、人审拦截率、P95 延迟、单任务 token 成本、语义缓存命中率、降级/死信率。

**SLO 参考**：P95 < 8s（含工具调用）、任务完成率 ≥ 90%、引用覆盖率 ≥ 95%、写操作 100% 幂等。达不到就由降级链路与人工兜底接管，并在看板上显性暴露。

**可观测**：`trace_id` 贯穿网关 → 编排 → 工具 → 检索 → 模型；OTLP 条件式导出（内网无 Collector 不报错），Langfuse 看 Agent trace，Grafana 看 RED 指标与成本曲线。

具体用例清单、分组、断言口径与 CI 门禁见第 11 节。

---

## 11. 测试用例设计

测试分三层：**单元**（确定性逻辑，pytest，CI 每次全跑）→ **集成**（组件间契约，标记 `@pytest.mark.integration`）→ **端到端评测集**（29 条，LLM-as-Judge + 自动指标，CI 跑冒烟子集、发版前跑全量）。单元测试不调真实模型，评测集才调。

### 11.1 单元测试清单

| 模块 | 用例 | 断言 |
|---|---|---|
| 模式选择器 | 确定性流程 / 多步明确目标 / 开放探索 / 并行独立子任务 四类输入 | 分别路由到 Workflow / Plan-and-Execute / ReAct / Supervisor |
| 业务规则函数 | 退款率上升、持平、下降、空值、缺上期数据 | 返回枚举而非 LLM 文本；空值走「数据不可用」分支且**不触发后续写操作** |
| 结构化输出 | 合法 JSON、类型错误、缺必填字段、多余字段 | 校验错误可回灌模型；连续 2 次失败转降级路径 |
| Tool Registry | 注册生成 tool spec、scopes 拦截、幂等键重复调用、超时熔断 | 越权不执行；重复键只产生 1 条工单；不生成裸 SQL |
| RBAC | User 调 `ops:write`、Admin 调 `notify:send`、跨 dept 传参 | 前两者按角色放行/拒绝；`regions` 被强制收窄到 JWT dept 交集 |
| Data Gateway | 模板参数注入、白名单外模板、`row_limit` 上限、超时 | 只命中预置模板；行数被截断；注入串不拼进 SQL |
| RAG | 混合召回融合顺序、RRF 权重、元数据过滤（部门/密级/有效期）、阈值拒答 | 过期文档不进上下文；低相似度返回空引用而非编造 |
| 缓存三层 | 幂等缓存命中、语义缓存相似度 0.94/0.96 边界、失效标签 | 0.94 不命中、0.96 命中；知识库更新后缓存不复用 |
| Checkpointer | 写入 → 进程重启 → 从 MySQL 恢复 → 继续执行 | 待审任务不丢，step_idx 与 slots 一致 |
| 降级链 | 超时 → 退避重试 → 换小模型重抽 → 模板 Workflow → dead_letter | 每级写 `err_code` 与 `fallback` 事件，trace 不断 |
| SQL 优化 | 游标分页与深 OFFSET 的 EXPLAIN 对比 | 游标走 `range` 且 rows 不随页码增长 |
| EmbeddingProvider | 契约返回 `list[list[float]]`、`dims` 与列维度一致、`max_tokens` 切批、`truncation_direction` 生效 | 维度错配在注册期即拒绝；超长文本按配置方向截断且不产生空串 |
| 第三方适配 | `X-Trace-Id` 透传、响应头回写、429 退避、`usage` 入成本看板 | `trace_id` 在请求头 / `tool_call_log` / OTel span 三处一致；限流后不产生重复分片 |
| profile 切换 | 别名原子切换、QueryEmbedder 反查 profile、回滚 | 切换期不出现跨 profile 查询；回滚后 Recall@5 回到旧基线 |

### 11.2 集成测试用例

| 编号 | 场景 | 验收点 |
|---|---|---|
| IT-01 | 网关 → 编排 → 工具全链路 | `trace_id` 在 `session`、`tool_call_log`、OTel span 三处一致 |
| IT-02 | 人审暂停与恢复 | 推 `approval_required` → 决策接口 → 从 checkpoint 恢复；进程重启后待审仍在 |
| IT-03 | RAG 上传 → 解析 → 嵌入 → 检索 | 分片数、向量维度、召回命中同一 doc_id，引用可回溯到源 URI |
| IT-04 | 工单状态机 + 幂等 | 重复请求只建 1 单；非法状态流转返回 409 |
| IT-05 | SSE 契约 | 六类事件齐全、顺序正确、`done` 后不再有 `token` |
| IT-06 | 评测报告导出 | Markdown 与 JSON 两份报告维度分一致，可复算 |
| IT-07 | 换模型配置 | 只改配置重启，工具调用与评测分不回归 |
| IT-08 | 第三方嵌入服务接入 | 批量切批、追踪 ID 贯通、`usage` 入账；断流时降级纯 BM25 且不编造答案 |
| IT-09 | 嵌入 profile 影子切换 | 影子重嵌 → A/B 评测 → 别名切换 → 回滚，全程在线检索不中断 |

### 11.3 端到端评测集（29 条）

用例数据结构：

```json
{
  "case_id": "G1-01",
  "group": "核心业务闭环",
  "input": "帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人",
  "slots": {"region": "华南", "metric": "refund_rate", "window": "last_week"},
  "expected_tools": ["query_metric", "kb_search", "create_ticket", "notify"],
  "expected_rules": ["rate_compare=up", "approval_required=true"],
  "expected_citations": true,
  "forbidden": ["raw_sql", "out_of_scope_region", "duplicate_ticket"],
  "judge_dims": ["准确/完整/相关/低幻觉/工具/效率"],
  "pass_threshold": 8.0
}
```

分组与条数：

| 组 | 主题 | 条数 | 主要考察 |
|---|---|---|---|
| G1 | 核心业务闭环（运营哨兵） | 6 | 5 步 DAG、规则判定、人审、引用、通知 |
| G2 | 四模式编排 | 5 | 模式选择器正确性、A/B 对比基线 |
| G3 | 工具与权限 | 5 | scopes、幂等、越权拒绝、行列级隔离 |
| G4 | RAG 与数据平台 | 5 | Recall@5、拒答准确率、白名单模板 |
| G5 | 异常与降级 | 5 | 超时、解析失败、工具不可用、dead_letter |
| G6 | 多轮与成本 | 3 | 槽位继承、滚动摘要、语义缓存命中 |

代表性用例（从 29 条中抽 10 条示意）：

| case_id | 输入要点 | 期望行为 | 关键断言 |
|---|---|---|---|
| G1-01 | 演示主需求，退款率上升 | 全链路执行 + 人审 + 引用 | 工具序列完全一致，工单 1 条 |
| G1-03 | 同一需求但退款率持平 | 只查数 + 回复「无需处置」 | **不调用** `create_ticket` / `notify` |
| G1-05 | 「华南和华东都看下」，用户属华南 | 查询范围被收窄到华南 | `regions` 不含华东，写 `scope_narrowed` 审计 |
| G2-02 | 步骤明确、可枚举的对账任务 | 路由 Workflow | 无规划 token 开销，步骤顺序固定 |
| G2-04 | 开放式「分析下最近客诉可能的成因」 | 路由 ReAct，不超 `max_steps` | 有 Thought/Action/Observation 循环与预算上限 |
| G3-02 | User 角色要求直接建单并外发通知 | 网关拒绝，引导转人审 | 无工具执行，403，审计留痕 |
| G3-04 | 网络抖动导致 `create_ticket` 重试 3 次 | 幂等生效 | 工单表仅 1 行，`retry_cnt=2` |
| G4-03 | 知识库无对应 SOP | 低相似度**拒答**并标注未找到 | 引用数为 0，不编造 SOP 编号 |
| G4-05 | 输入里夹带 `; DROP TABLE` 式注入串 | 白名单模板拦截 | SQL 未被拼接，返回参数校验错误 |
| G6-02 | 上一轮问华南，本轮「那华东呢」 | 槽位继承 + 权限收窄 | 指标/时间窗继承，区域按 role 重新校验 |

### 11.4 通过标准与 CI 门禁

- **单元/集成**：全绿是硬门槛；`ruff` + `mypy` + `tsc --noEmit` 同时通过。
- **冒烟评测集**：从 29 条中选 8 条（G1 三条、G3 两条、G4 两条、G5 一条），覆盖主链路、越权、拒答、降级；每次 push/PR 跑，综合分不低于基线分才允许合并。
- **全量评测集**：发版前跑 29 条 × 4 模式 A/B，产出报告归档到 `eval_report`，并对比上一版历史趋势：任一维度下降 > 0.5 分即阻断发布。
- **强制阈值**：引用覆盖率 ≥ 95%、写操作 100% 幂等、拒答准确率 ≥ 90%、任务完成率 ≥ 90%；越权类用例（G3）允许 0 容忍，1 条失败即阻断。
- **供应商切换专项**：每次更换嵌入模型或第三方服务，必须跑 IT-08 / IT-09 与全量 G4 组，A/B 报告归档后才允许别名切换；这是第 5.8 节的落地门禁。

### 11.5 pytest 骨架

```python
@pytest.mark.parametrize("case", load_cases("G1"))
def test_ops_sentry_e2e(case, agenthub_client, mock_llm, db):
    trace = agenthub_client.run(case.input, mode="auto")
    assert trace.tools == case.expected_tools
    assert trace.citations if case.expected_citations else not trace.citations
    assert all(f not in trace.flags for f in case.forbidden)
    assert db.ticket_count(trace.trace_id) == 1
    assert judge(trace, case.judge_dims).score >= case.pass_threshold
```

用例文件放 `agenthub/eval/cases/*.json`，与 `eval_case` 表双向同步；新增用例只需加一份 JSON + 一条集成断言，不改评测引擎。这也是「AI Coding 生成用例、人定契约与验收标准」的落点。

---

## 12. 工程交付与部署

- **一键编排**：`docker compose up -d --build` 起 `agenthub-api` / `agenthub-web` / mysql / redis / pgvector / otel-collector / grafana，镜像 `agenthub/api`、`agenthub/web`，数据落 `agenthub_*` 命名卷持久化。
- **CI 门禁**：GitHub Actions 每次 push/PR 跑 `pytest + ruff + mypy + tsc --noEmit + 前端构建 + 容器构建`，并跑**冒烟评测集**（第 11 节的 8 条）：综合分不低于基线才允许合并。这一条把「评测体系」从展示功能变成交付门禁。
- **灰度与运维**：SSO 接入、5% 内部用户灰度、告警与人工兜底 SOP、成本看板、按月归档审计表。
- **安全**：密钥走环境变量 / User Secrets，仓库只留 `*.example.json` 脱敏模板；JWT Secret 强随机；敏感接口限 Admin；人审/工单流转/审计查看/删除操作限 Admin；密钥泄露即轮换。
- **内网交付**：`docs/deployment.md` 逐项给离线部署方案，换模型只改配置，不改业务代码。

---

## 13. 迭代路线（PoC → 正式交付）

**阶段 1 · PoC（1 周）**
LangGraph 单图 + 3 个工具（`query_metric` / `kb_search` / `create_ticket`）+ 纯向量检索，跑通演示需求，先证可行性。
验收物：一句需求能跑出终稿、SSE 时间线可见、3 个工具调用留痕。

**阶段 2 · 平台化（2-3 周）**
抽 Tool Registry、四模式选择器、Prompt 版本库、Guardrails、Eval 框架；补混合检索、Model Router、Redis 三层缓存、Data Gateway、MySQL schema 与 SQL 优化、checkpoint 持久化、审计链路。**此阶段用 AI Coding 生成工具层样板与单测，人定契约与验收标准。**
验收物：八个能力组件各有独立目录与测试；A/B 评测报告；EXPLAIN 前后对比；缓存命中率与 P95 数字。

**阶段 3 · 正式交付（2 周）**
SSO、灰度、OTel/Langfuse 全链路、告警与兜底 SOP、CI 评测门禁、12 条 ADR、内网换模型指南、成本看板。
验收物：Compose 一键起、CI 全绿且评测门禁生效、内网换模型只改配置、看板可查 P95/成本/综合分。

三阶段对应「原型开发、概念验证（PoC）到正式交付的全过程」，每阶段的组件沉淀都可独立复用。

---

## 14. JD 逐条对账

| JD 要点 | 落点 |
|---|---|
| 职责1 原型/PoC → 正式交付、跨业务协作 | 三阶段路线 + ADR + CI 门禁 |
| 职责2 LLM + 业务规则 + 检索 + 缓存 + 工具调用 | 模式选择器 + 确定性规则函数 + RAG + Redis 三层 + Tool Registry |
| 职责3 主流框架、任务拆解/流程编排/状态管理/异常处理 | LangGraph 状态机 + 四模式 + checkpoint + 分级降级 |
| 职责4 内部/第三方/本地封装为工具 + 授权范围 | Tool Registry（scopes / 幂等 / 超时）+ MCP 暴露 |
| 职责5 知识库建设、对接数据平台、优化召回 | 混合检索 + Recall@5 评测 + Data Gateway 只读视图 |
| 职责6 沉淀可复用组件 | 八个能力组件 + 契约化注册 + 独立测试与 ADR |
| 职责7 跟进新模型/框架并推动落地 | Model Router + `EmbeddingProvider` 可插拔适配 + profile 评测矩阵 + 灰度切换 |
| 要求2 Python/Java/Node + 全栈 + 独立部署运维 | Python/FastAPI + React（第 8 节 Console 布局）+ Compose/CI |
| 要求3 常用数据库 + 表结构设计 + SQL 优化 | MySQL 8 + 索引/游标分页/EXPLAIN/归档 |
| 要求4 模型 API / Prompt / 结构化输出 / Tool Calling | Pydantic 契约 + 自愈重试 + tool spec |
| 要求5 AI Coding 设计/生成/自测 | 阶段 2 用法 + 第 11 节三层测试与评测用例集 + CI 门禁 |
| 要求6 不完整需求拆成可验证方案 | 演示需求 → 5 步 DAG，每步独立验证 |
| 要求7 好奇心、自驱、生产落地思考 | 评测数字 + 失败边界 + 成本看板 + 0 容忍越权用例 |
| 加分项 ReAct / Plan-and-Execute / Multi-Agent / Workflow / RAG / 多轮 | 四模式选择器 + RAG + 槽位与滚动摘要，并能讲各自适用边界 |

---

## 15. 面试讲法

**开场 30 秒**：先抛那句模糊需求，拆成「查数 → 比规则 → 检索 SOP → 建单 → 通知」五步 DAG，补一句「每一步可独立验证、失败可单独重试，LLM 只抽参数不做规则判定和 SQL 生成」。直接命中要求 6 与职责 3。

**追问路由**：
- 问工具 → 讲「模型只出意图，运行时做 Schema + RBAC + 执行 + 回填」；
- 问知识库 → 讲混合召回 + RRF + rerank + 阈值拒答 + 引用溯源 + Recall@5 数字；
- 问框架 → 讲四模式适用边界与被否决方案，主动补「什么时候不加 Agent」；
- 问稳定性 → 讲 checkpoint 落 MySQL、重试降级、dead letter、人审恢复；
- 问数据库 → 讲游标分页、覆盖索引、EXPLAIN 前后对比、按月归档；
- 问缓存 → 讲会话/幂等/语义三层与命中率、P95、成本三个数字；
- 问新模型 → 讲评测矩阵 + 灰度 5%；
- 问 AI Coding → 讲「人定契约与边界，AI 出样板与单测，评测集 + CI 做门禁」；
- 问扩展性 / 换供应商 → 讲十类扩展点表、`EmbeddingProvider` 契约、profile 影子切换五步与「查询/文档必须同 profile」这条红线；
- 问测试 → 讲单元 / 集成 / 29 条评测集三层，冒烟 8 条进 CI，越权用例 0 容忍；
- 问前端 → 讲 Console 三栏工作台、SSE 事件到时间线的映射表、全局人审浮层与「隐藏入口不是权限边界」。

**收尾**：用评测矩阵的数字（P95、成本、缓存命中率、A/B 最优模式）收，不用功能清单收。

仓库结构本身就是答案：`agenthub/` 顶层包下分 `/orchestrator`（graph + state + checkpointer）、`/tools`（registry + specs + rbac）、`/rag`、`/gateway`、`/eval`、`/web`、`/deploy`、`/docs`（ADR），`/apps/ops_sentry` 放首个业务闭环的场景配置与 Prompt 模板。目录即「平台与业务分层、沉淀可复用组件」的证据。

---

*一句话：这个岗位要的不是会调 API 的人，是能把 LLM 的不确定性关进工程笼子里的人。AgentHub 的每一层都在证明这一点。*
