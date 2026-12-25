"""显式状态机（StateGraph + Conditional Edge + Checkpointer + interrupt）。

节点与条件边：
  plan → [dispatch by step.tool]
    query_metric → compare_metric → (conditional: 未异常 → finalize / 异常 → 继续)
    kb_search → (conditional: 拒答 → finalize / 命中 → citation + 继续)
    create_ticket → interrupt(approval_required) + checkpoint → [decide] → 恢复执行
    notify → finalize
"""
from __future__ import annotations

import json
from collections.abc import Generator
from typing import cast

from sqlalchemy.orm import Session

from agenthub.cache.layers import CacheLayers
from agenthub.context.memory import ContextManager, extract_slots
from agenthub.db.models import Approval, SessionRow, utcnow
from agenthub.db.repository import append_message
from agenthub.gateway.auth import Principal
from agenthub.guardrails.guards import Guardrails
from agenthub.models.router import ModelRouter
from agenthub.observability.telemetry import get_trace_id, new_trace_id
from agenthub.orchestrator.checkpointer import Checkpointer
from agenthub.orchestrator.events import orch_event
from agenthub.orchestrator.fallback import write_dead_letter
from agenthub.orchestrator.modes import ModeDecision, select_mode
from agenthub.orchestrator.state import AgentState, Plan
from agenthub.tools.registry import ToolContext, ToolRegistry
from agenthub.tools.registry import registry as default_registry
from agenthub.tools.specs import ToolInvocation

Event = tuple[str, dict]

DOMAIN_KEYWORDS = (
    "华南", "华东", "华北", "西南", "退款", "订单", "投诉", "履约", "GMV", "gmv",
    "SOP", "sop", "规范", "流程", "工单", "通知", "客户", "指标", "上周", "上上周",
    "对账", "排查", "调研", "金额", "负责人",
)


def _emit(event_type: str, trace_id: str, **payload) -> Event:
    et, data = orch_event(event_type, **payload)
    return "orchestration_event", {"eventType": et, "trace_id": trace_id, **data}


class AgentGraph:
    """显式图的运行时；LangGraph 的 StateGraph 语义以确定性代码落地，便于单测与持久化。"""

    def __init__(
        self,
        db: Session,
        principal: Principal,
        cache: CacheLayers | None = None,
        registry: ToolRegistry | None = None,
        enable_rag: bool = True,
    ) -> None:
        self.db = db
        self.principal = principal
        self.cache = cache or CacheLayers()
        self.registry = registry or default_registry
        self.enable_rag = enable_rag
        self.cp = Checkpointer(db, self.cache)
        self.ctx_mgr = ContextManager()
        self.router = ModelRouter()
        self.guards = Guardrails()

    def _tool_ctx(self, state: AgentState, *, approval_granted: bool = False) -> ToolContext:
        return ToolContext(
            db=self.db,
            principal=self.principal,
            trace_id=state["trace_id"],
            session_id=state["session_id"],
            cache=self.cache,
            approval_granted=approval_granted,
        )

    def _invoke(self, state: AgentState, name: str, args: dict, *, approval_granted: bool = False) -> Generator[Event, None, None]:
        yield _emit("tool_call", state["trace_id"], name=name, arguments=args, idx=state.get("step_idx", 0))
        res = self.registry.execute(name, args, self._tool_ctx(state, approval_granted=approval_granted))
        state["tool_results"][name] = res
        state["retry_count"][name] = max(state["retry_count"].get(name, 0), int(res.get("retry_cnt", 0)))
        yield _emit(
            "tool_result",
            state["trace_id"],
            name=name,
            status=res["status"],
            latency_ms=res["latency_ms"],
            err_code=res["err_code"],
            result=res["result"],
        )

    @staticmethod
    def _intent(state: AgentState) -> str:
        q = state["query"]
        slots = state["slots"]
        if not any(k.lower() in q.lower() for k in DOMAIN_KEYWORDS):
            return "out_of_domain"
        if "客户" in q and not any(w in q for w in ("退款率", "工单", "SOP", "sop")):
            return "customer"
        if slots.get("need_ticket") or slots.get("need_notify"):
            return "full_chain"
        if "对账" in q or "排查" in q or "调研" in q:
            return "explore"
        if slots.get("need_kb") or any(w in q for w in ("SOP", "sop", "规范", "知识库", "流程")):
            return "kb_only"
        if slots.get("metric") or slots.get("region") or any(
            w in q for w in ("上周", "指标", "退款", "订单", "投诉", "履约", "GMV", "gmv")
        ):
            return "metric"
        return "kb_only"

    @staticmethod
    def _validate_model_plan(
        parsed: Plan | None,
        intent: str,
        tool_names: list[str],
        enable_rag: bool,
    ) -> list[dict] | None:
        """在线模型计划必须落在意图白名单内；权限/参数/审批标记由运行时强制归一。"""
        if not parsed or not parsed.steps:
            return None
        allowed: dict[str, set[str]] = {
            "out_of_domain": {"kb_search"},
            "kb_only": {"kb_search"},
            "customer": {"get_customer"},
            "explore": {"query_metric", "compare_metric", "kb_search"},
            "metric": {"query_metric", "compare_metric"},
            "full_chain": {"query_metric", "compare_metric", "kb_search", "create_ticket", "notify"},
        }
        allowed_tools = set(allowed.get(intent, set()))
        if not enable_rag:
            allowed_tools.discard("kb_search")
        required: dict[str, set[str]] = {
            "out_of_domain": {"kb_search"},
            "kb_only": {"kb_search"},
            "customer": {"get_customer"},
            "explore": {"query_metric", "kb_search"},
            "metric": {"query_metric"},
            "full_chain": {"query_metric", "compare_metric", "create_ticket", "notify"},
        }
        required_tools = set(required.get(intent, set()))
        if enable_rag and intent == "full_chain":
            required_tools.add("kb_search")
        tools = [s.tool for s in parsed.steps]
        if any(t not in tool_names or t not in allowed_tools for t in tools):
            return None
        if len(set(tools)) != len(tools) or not required_tools.issubset(set(tools)):
            return None  # 不允许遗漏业务闭环步骤（如 notify）或重复调用
        return [
            {
                "idx": i,
                "tool": s.tool,
                "purpose": s.purpose or s.tool,
                "args": {},
                "requires_approval": s.tool in {"create_ticket", "notify"},
            }
            for i, s in enumerate(parsed.steps, 1)
        ]

    def _plan(self, state: AgentState, decision: ModeDecision) -> tuple[list[dict], str]:
        """结构化计划 + 自愈重试；失败降级按意图生成的固定 DAG 并写 fallback 事件。"""
        # 规划阶段给模型全量工具目录；写操作实际执行仍受 RBAC + 人审（Admin 审批后恢复）约束
        tool_names = [t["function"]["name"] for t in self.registry.openai_specs()]
        intent = self._intent(state)
        # Workflow 模式按定义即确定性固定 DAG，不调用 LLM；其余模式才走在线结构化规划
        if self.router.online_enabled and decision.mode != "workflow":
            required_tools = {
                "out_of_domain": ["kb_search"],
                "kb_only": ["kb_search"],
                "customer": ["get_customer"],
                "explore": ["query_metric", "kb_search"],
                "metric": ["query_metric", "compare_metric"] if ("对比" in state["query"] or "比" in state["query"]) else ["query_metric"],
                "full_chain": [
                    t for t in ("query_metric", "compare_metric", "kb_search", "create_ticket", "notify")
                    if self.enable_rag or t != "kb_search"
                ],
            }.get(intent, [])
            prompt = {
                "tools": tool_names,
                "required_tools": required_tools,
                "query": state["query"],
                "slots": state["slots"],
                "conventions": {
                    "args": "所有步骤的 args 一律输出空对象 {}，由运行时依据 Schema 与权限填充",
                    "requires_approval": "create_ticket 与 notify 必须为 true，其余读工具为 false",
                    "order": "先 query_metric → compare_metric → kb_search → create_ticket → notify",
                    "forbidden": "禁止生成 SQL、禁止做业务规则判定、禁止决定权限、禁止编造人名或 SOP 编号",
                },
            }
            parsed, _ = self.router.complete_structured(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是 AgentHub 编排规划器，只输出符合给定 JSON Schema 的计划对象。"
                            "steps 必须非空，tool 只能取自 tools 列表，且必须完整覆盖 required_tools 中的全部工具，"
                            "不可遗漏（尤其 notify / compare_metric）、不可重复；mode 取 workflow/plan_execute/react/supervisor。"
                        ),
                    },
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
                Plan,
                tier="strong",
            )
            model_steps = self._validate_model_plan(parsed, intent, tool_names, self.enable_rag)
            if model_steps:
                return model_steps, "model"

        q = state["query"]
        steps: list[dict] = []
        if intent == "out_of_domain":
            steps = [{"idx": 1, "tool": "kb_search", "purpose": "检索企业知识库确认是否有相关依据", "args": {}, "requires_approval": False}]
        elif intent == "customer":
            steps = [{"idx": 1, "tool": "get_customer", "purpose": "按行列级权限查询客户只读视图", "args": {}, "requires_approval": False}]
        elif intent == "explore":
            steps = [
                {"idx": 1, "tool": "query_metric", "purpose": "拉取相关指标用于排查", "args": {}, "requires_approval": False},
                {"idx": 2, "tool": "kb_search", "purpose": "检索处置规范", "args": {}, "requires_approval": False},
            ]
        elif intent == "kb_only":
            steps = [{"idx": 1, "tool": "kb_search", "purpose": "混合检索知识库 SOP/规范", "args": {}, "requires_approval": False}]
        elif intent == "metric":
            steps = [{"idx": 1, "tool": "query_metric", "purpose": "查询只读视图指标", "args": {}, "requires_approval": False}]
            if "上上周" in q or "对比" in q or "比" in q:
                steps.append({"idx": 2, "tool": "compare_metric", "purpose": "确定性业务规则比对", "args": {}, "requires_approval": False})
        else:  # full_chain
            steps = [
                {"idx": 1, "tool": "query_metric", "purpose": "查询上周华南区退款率与上上周对比数据", "args": {}, "requires_approval": False},
                {"idx": 2, "tool": "compare_metric", "purpose": "确定性业务规则判定是否异常", "args": {}, "requires_approval": False},
            ]
            if self.enable_rag:
                steps.append({"idx": 3, "tool": "kb_search", "purpose": "混合检索对应 SOP 并带引用", "args": {}, "requires_approval": False})
            steps.append({"idx": 4, "tool": "create_ticket", "purpose": "建跟进工单（人审 + 幂等）", "args": {}, "requires_approval": True})
            steps.append({"idx": 5, "tool": "notify", "purpose": "通知负责人（人审放行）", "args": {}, "requires_approval": True})
        if not self.enable_rag:
            steps = [s for s in steps if s["tool"] != "kb_search"]
            for i, s in enumerate(steps, 1):
                s["idx"] = i
        return steps, "fixed_dag"

    def _step_args(self, tool: str, state: AgentState, pending: dict | None = None) -> dict:
        slots, q = state["slots"], state["query"]
        if tool == "query_metric":
            return {
                "metric": slots.get("metric", "refund_rate"),
                "regions": slots.get("region", "华南"),
                "time_range": slots.get("time_range", "last_week_vs_prior_week"),
                "row_limit": 100,
            }
        if tool == "compare_metric":
            rows = state["tool_results"].get("query_metric", {}).get("result", {}).get("rows", [])
            region = slots.get("region", "华南")
            series = sorted([r for r in rows if r.get("region") == region], key=lambda r: r["period"])
            if not series:
                series = sorted(rows, key=lambda r: r["period"])
            if len(series) < 2:
                return {"current_value": 0, "previous_value": 0}
            return {"current_value": series[-1]["metric_value"], "previous_value": series[-2]["metric_value"]}
        if tool == "kb_search":
            return {"query": q, "top_k": 5}
        if tool == "get_customer":
            return {"regions": slots.get("region"), "row_limit": 200}
        if tool in {"create_ticket", "notify"} and pending:
            return pending
        return {}

    def run(self, state: AgentState, decision: ModeDecision) -> Generator[Event, None, None]:
        tid = state["trace_id"]
        yield "session", {
            "session_id": state["session_id"], "trace_id": tid,
            "user_id": self.principal.user_id, "mode": decision.mode,
        }
        yield "orchestration_start", {
            "mode": decision.mode, "rationale": decision.reason,
            "max_steps": decision.max_steps, "budget_tokens": decision.budget_tokens, "trace_id": tid,
        }

        state["node"] = "plan"
        state["status"] = "running"
        steps, plan_source = self._plan(state, decision)
        state["plan"] = steps
        if plan_source != "model":
            yield _emit("fallback", tid, reason="结构化计划由确定性固定 DAG 生成（离线/降级模式）", target="fixed_dag")
        yield _emit("plan", tid, mode=decision.mode, steps=steps, source=plan_source)
        self.cp.save(state["thread_id"], state, parent_id=None)

        intent = self._intent(state)
        for step in steps:
            tool = step["tool"]
            idx = step["idx"]
            state["step_idx"] = idx
            state["node"] = tool

            # 写操作段切入 Workflow + 人审（interrupt + checkpoint），先于工具执行
            if tool == "create_ticket":
                yield _emit("handoff", tid, from_mode=decision.mode, to_mode="workflow", reason="写操作段切入 Workflow + 人审")
                approval = self._create_approval(state)
                state["mode"] = "workflow"
                state["node"] = "interrupt_approval"
                state["status"] = "waiting_approval"
                self.cp.save(state["thread_id"], state)
                self.db.commit()
                yield _emit(
                    "approval_required", tid,
                    approval_id=approval.approval_id,
                    action="create_ticket_and_notify",
                    tool_name="create_ticket",
                    args=approval.args_json["create_ticket"],
                    reason=approval.reason,
                    thread_id=state["thread_id"],
                    checkpoint_saved=True,
                )
                return  # interrupt：等待 /api/approvals/decide 从 checkpoint 恢复

            yield _emit("step_start", tid, idx=idx, purpose=step.get("purpose", tool))
            args = self._step_args(tool, state)
            yield from self._invoke(state, tool, args)
            res = state["tool_results"].get(tool, {})

            if res.get("status") != "ok":
                err_code = res.get("err_code", "TOOL_FAILED")
                state["error"] = {"code": err_code, "message": "工具执行失败，终止写操作"}
                state["status"] = "failed"
                write_dead_letter(
                    trace_id=tid, session_id=state["session_id"], stage=tool,
                    err_code=err_code, payload={"args": args, "result": res},
                )
                yield _emit("fallback", tid, reason=f"工具 {tool} 失败（{err_code}），终止写操作并落入死信", dead_letter=True)
                yield "error", {"code": err_code, "message": f"工具 {tool} 执行失败，已终止写操作", "trace_id": tid}
                state["error_message"] = f"执行中止：{err_code}，{res.get('result', {}).get('message', '工具执行失败')}；已终止写操作并记录死信。"
                yield from self._finalize(state, self._compose_final(state))
                return

            result = res["result"]
            if tool == "query_metric" and result.get("row_count", 0) == 0:
                state["error"] = {"code": "INSUFFICIENT_DATA", "message": "数据不可用或超出授权范围"}
                state["status"] = "failed"
                yield _emit("fallback", tid, reason="指标数据为空或越权，终止写操作", dead_letter=True)
                yield "error", {"code": "INSUFFICIENT_DATA", "message": "数据不可用或超出授权范围，已终止写操作", "trace_id": tid}
                state["error_message"] = "指标数据为空或超出行列级授权范围，已终止写操作。"
                yield from self._finalize(state, self._compose_final(state))
                return

            if tool == "compare_metric":
                yield _emit("step_result", tid, idx=idx, value=result)
                if intent == "full_chain" and not result.get("is_anomaly"):
                    yield _emit("fallback", tid, reason="业务规则判定未触发异常，跳过 SOP 检索与写操作", branch="no_anomaly")
                    final = self._compose_final(state)
                    yield from self._finalize(state, final)
                    return
                continue

            if tool == "kb_search":
                citations = result.get("citations", [])
                if result.get("refused") or not citations:
                    state["citations"] = []
                    yield _emit("step_result", tid, idx=idx, value={"refused": True, "reason": result.get("refuse_reason", "")})
                    yield _emit("fallback", tid, reason="知识库未找到有效依据，拒答并跳过后续写操作", branch="refusal")
                    final = self._compose_final(state)
                    yield from self._finalize(state, final)
                    return
                state["citations"] = citations
                for i, c in enumerate(citations, 1):
                    yield _emit(
                        "citation", tid, index=i, doc_id=c["doc_id"],
                        title=c["title"], score=c["score"], source_uri=c["source_uri"],
                    )
                yield _emit("step_result", tid, idx=idx, value={"hit_count": len(citations), "top_title": citations[0]["title"]})
                continue

            yield _emit("step_result", tid, idx=idx, value=result)

        # 无写操作的 DAG 在此收尾
        final = self._compose_final(state)
        yield from self._finalize(state, final)

    def _create_approval(self, state: AgentState, *, based_on_first: bool = False) -> Approval:
        from apps.ops_sentry.rules import pick_owner

        tid = state["trace_id"]
        region = state["slots"].get("region", "华南")
        rows = state["tool_results"].get("query_metric", {}).get("result", {}).get("rows", [])
        series = sorted([r for r in rows if r.get("region") == region], key=lambda r: r["period"])
        prior, current = (series[-2], series[-1]) if len(series) >= 2 else ({}, {})
        cmp_res = state["tool_results"].get("compare_metric", {}).get("result", {})
        citations = state.get("citations", [])
        owner = pick_owner(region, citations)
        idem_key = f"ops-sentry:{state['session_id']}:{region}:{current.get('period', 'manual')}"
        title = f"【运营哨兵】{region}区退款率异常跟进（{current.get('period', '')}）"
        desc = (
            f"{current.get('period', '')} 退款率 {current.get('metric_value', '')}{current.get('unit', '')}，"
            f"{prior.get('period', '')} 为 {prior.get('metric_value', '')}{prior.get('unit', '')}；"
            f"{cmp_res.get('reason', '')}。依据 SOP：{citations[0]['title'] if citations else '人工指定'}"
        )
        create_args = {
            "title": title,
            "description": desc,
            "region": region,
            "metric": state["slots"].get("metric", "refund_rate"),
            "priority": "P1",
            "assignee": owner,
            "idempotency_key": idem_key,
        }
        notify_args = {"recipient": owner, "channel": "wecom", "title": title, "content": desc}
        approval = Approval(
            thread_id=state["thread_id"],
            session_id=state["session_id"],
            trace_id=tid,
            action="create_ticket_and_notify",
            tool_name="create_ticket",
            args_json={"create_ticket": create_args, "notify": notify_args},
            reason="写操作（建跟进工单 + 外发通知负责人）命中人审策略，需 Admin 审批后从 checkpoint 恢复",
            status="pending",
        )
        self.db.add(approval)
        state["approvals"].append({"approval_id": approval.approval_id, "action": approval.action, "status": "pending"})
        return approval

    def _decide_approval(self, approval: Approval, *, decision: str, note: str, decided_by: str) -> None:
        """审批单落终态（幂等）：HTTP 路由已落库时跳过，评测等直接 resume 的调用方由此兜底。"""
        if approval.status != "pending":
            return
        approval.status = "approved" if decision == "approve" else "rejected"
        approval.decision_by = decided_by
        approval.decision_note = note
        approval.decided_at = utcnow()
        self.db.commit()

    def resume_from_approval(
        self,
        approval: Approval,
        *,
        decision: str,
        note: str = "",
        decided_by: str = "",
    ) -> list[Event]:
        """人审后从 MySQL checkpoint 恢复：批准则执行写操作段，驳回则终止并留痕。"""
        state: AgentState = cast(AgentState, self.cp.load_latest(approval.thread_id))
        if not state:
            return [("error", {"code": "CHECKPOINT_MISSING", "message": "checkpoint 丢失，无法恢复"})]
        # 决策落库：无论调用方是 HTTP 路由还是评测运行器，审批单都不能停留在 pending
        self._decide_approval(approval, decision=decision, note=note, decided_by=decided_by)
        tid = state["trace_id"]
        events: list[Event] = []
        events.append(
            _emit("approval_result", tid, approval_id=approval.approval_id, decision=decision,
                  decided_by=decided_by, note=note)
        )
        if decision != "approve":
            state["status"] = "rejected"
            state["error"] = {"code": "APPROVAL_REJECTED", "message": note or "人审驳回，写操作未执行"}
            state["error_message"] = (
                f"人审已驳回，写操作未执行（未创建工单、未发送通知）。审批意见：{note}"
                if note else "人审已驳回，写操作未执行（未创建工单、未发送通知）。"
            )
            self.cp.save(state["thread_id"], state)
            events.append(_emit("fallback", tid, reason="人审驳回，未执行建单与通知", dead_letter=False))
            events.extend(self._finalize(state, self._compose_final(state), status="rejected"))
            return events

        args = approval.args_json or {}
        state["approval_granted"] = True
        state["status"] = "running"
        for idx, (tool, targs) in enumerate(
            [("create_ticket", args.get("create_ticket", {})), ("notify", args.get("notify", {}))], start=4
        ):
            state["step_idx"] = idx
            state["node"] = tool
            events.append(_emit("step_start", tid, idx=idx, purpose=f"执行 {tool}（已获人审授权）"))
            events.extend(list(self._invoke(state, tool, targs, approval_granted=True)))
            res = state["tool_results"].get(tool, {})
            if res.get("status") != "ok":
                state["status"] = "failed"
                err_code = res.get("err_code", "WRITE_FAILED")
                write_dead_letter(
                    trace_id=tid, session_id=state["session_id"], stage=tool,
                    err_code=err_code, payload=targs,
                )
                state["error"] = {"code": err_code, "message": f"{tool} 执行失败"}
                state["error_message"] = (
                    f"写操作 {tool} 执行失败（错误码 {err_code}），已写入死信队列并终止后续写操作，"
                    "未完成的工单/通知不会编造结果，请联系管理员排查后重试。"
                )
                events.append(_emit("fallback", tid, reason=f"{tool} 失败，落入死信并终止", dead_letter=True))
                events.extend(self._finalize(state, self._compose_final(state), status="failed"))
                return events
            events.append(_emit("step_result", tid, idx=idx, value=res["result"]))

        final = self._compose_final(state)
        events.extend(self._finalize(state, final))
        return events

    def _compose_final(self, state: AgentState) -> str:
        """基于真实工具结果拼装终稿，绝不编造数字；带 [1] 引用。"""
        results = state["tool_results"]
        citations = state.get("citations", [])
        region = state["slots"].get("region", "华南")
        lines: list[str] = []
        if state.get("error_message"):
            lines.append(str(state["error_message"]))
        approval_done = bool(state.get("approval_granted"))
        if approval_done or state.get("status") == "waiting_approval":
            lines.append("写操作经 Admin 人审审批放行（从 checkpoint 恢复执行）。")

        if "query_metric" in results:
            m = results["query_metric"]["result"]
            rows = m.get("rows", [])
            series = sorted([r for r in rows if r.get("region") == region], key=lambda r: r["period"])
            if not series:
                series = sorted(rows, key=lambda r: r["period"])
            if len(series) >= 2:
                prior, current = series[-2], series[-1]
                lines.append(
                    f"指标核对：{current.get('region', region)}区 {current['period']} "
                    f"{current['metric']} 为 {current['metric_value']}{current.get('unit', '')}，"
                    f"{prior['period']} 为 {prior['metric_value']}{prior.get('unit', '')}。"
                )
            elif series:
                r = series[0]
                lines.append(
                    f"指标核对：{r.get('region', region)}区 {r['period']} {r['metric']} 为 "
                    f"{r['metric_value']}{r.get('unit', '')}（只读视图 {m.get('template_id')}，"
                    f"row_limit={m.get('row_limit')}，授权区域 {','.join(m.get('allowed_regions', []))}）。"
                )
            else:
                lines.append("指标核对：数据不可用或超出授权范围（行列级权限已拦截），已终止写操作。")

        if "compare_metric" in results:
            cmp_res = results["compare_metric"]["result"]
            lines.append(
                f"规则判定（确定性纯函数，非 LLM）：{'触发异常' if cmp_res.get('is_anomaly') else '未触发异常'}，"
                f"{cmp_res.get('reason', '')}。"
            )
            if not cmp_res.get("is_anomaly"):
                lines.append("因此未检索 SOP、未建工单、未通知负责人。")

        if "kb_search" in results:
            kb = results["kb_search"]["result"]
            if kb.get("refused") or not citations:
                lines.append(
                    f"知识库检索：{kb.get('refuse_reason', '未找到 SOP')}，按阈值拒答，未硬编内容、未执行写操作。"
                )
            else:
                lines.append(
                    f"SOP 检索：命中《{citations[0]['title']}》[1]，共 {len(citations)} 条带引用依据"
                    f"（策略 {kb.get('strategy')}）。"
                )

        if "get_customer" in results:
            c = results["get_customer"]["result"]
            lines.append(
                f"客户视图：返回 {c.get('row_count')} 条记录（row_limit={c.get('row_limit')}，"
                f"授权区域 {','.join(c.get('allowed_regions', []))}）。"
            )

        if "create_ticket" in results and results["create_ticket"].get("status") == "ok":
            t = results["create_ticket"]["result"]
            lines.append(
                f"跟进工单：{t.get('ticket_id')}（状态 {t.get('status')}，优先级 {t.get('priority')}，"
                f"负责人 {t.get('assignee')}，幂等键保护）。"
            )
        if "notify" in results and results["notify"].get("status") == "ok":
            n = results["notify"]["result"]
            lines.append(
                f"通知负责人：{n.get('recipient')} 已通过 {n.get('channel')} 通知，回执 {n.get('receipt')}。"
            )
        if citations and "create_ticket" in results:
            lines.append("依据 SOP[1] 建议在 24 小时内完成原因分布排查与根因初判。")
        if state.get("pii_redacted"):
            lines.append("输入中的 PII 已按 Guardrails 规则脱敏为 [MOBILE]。")
        return "\n".join(lines) if lines else "未找到可执行的确定依据，已拒答。"

    def _finalize(self, state: AgentState, final: str, status: str = "done") -> Generator[Event, None, None]:
        tid = state["trace_id"]
        citations = state.get("citations", [])
        guard = self.guards.check_output(final, citations)
        if not guard.passed:
            yield _emit("fallback", tid, reason=f"输出守卫拦截：{guard.detail}", dead_letter=True)
            final = f"输出被安全守卫拦截（{guard.code}），请人工复核。"
        state["final_answer"] = final
        state["status"] = status
        state["node"] = "finalize"
        self.cp.save(state["thread_id"], state)
        append_message(self.db, state["session_id"], "assistant", final, citations=citations, trace_id=tid)
        for i in range(0, len(final), 80):
            yield "token", {"text": final[i : i + 80], "trace_id": tid}
        yield "done", {
            "status": status, "trace_id": tid, "session_id": state["session_id"],
            "thread_id": state["thread_id"], "citations": citations, "mode": state["mode"],
        }

    def validate_tool_intent(self, invocation: ToolInvocation) -> ToolInvocation:
        """模型输出工具意图后的运行时二次 Schema 校验。"""
        return ToolInvocation.model_validate(invocation.model_dump())


def build_initial_state(
    db: Session,
    principal: Principal,
    query: str,
    *,
    session_id: str | None = None,
    explicit_mode: str | None = None,
    trace_id: str | None = None,
) -> tuple[AgentState, ModeDecision]:
    guard = Guardrails().check_input(query)
    if not guard.passed:
        raise ValueError(f"输入安全拦截：{guard.code} {guard.detail}")
    clean_query = guard.redacted or query
    pii_redacted = guard.code == "PII_REDACTED"
    if session_id:
        row = db.query(SessionRow).filter_by(session_id=session_id, user_id=principal.user_id).first()
        if not row or row.status == "deleted":
            raise ValueError("会话不存在或无权访问")
    else:
        row = SessionRow(
            user_id=principal.user_id,
            mode=explicit_mode or "plan_execute",
            status="active",
            title=clean_query[:80],
        )
        db.add(row)
        db.commit()
    ctx_mgr = ContextManager()
    history = ctx_mgr.load(db, row.session_id)
    slots = {**history.get("slots", {}), **extract_slots(clean_query)}
    # 含建单/通知诉求时默认按两期对比，避免因只抽到「上周」而跳过规则判定
    if slots.get("need_ticket") or slots.get("need_notify"):
        if slots.get("time_range") == "last_week":
            slots["time_range"] = "last_week_vs_prior_week"
    ctx_mgr.update(db, row.session_id, slots, clean_query)
    append_message(db, row.session_id, "user", clean_query, trace_id=trace_id or "")
    decision = select_mode(clean_query, slots=slots, explicit=explicit_mode)
    row.mode = decision.mode
    db.commit()
    state: AgentState = {
        "session_id": row.session_id,
        "thread_id": row.session_id,
        "trace_id": trace_id or get_trace_id() or new_trace_id(),
        "user_id": principal.user_id,
        "query": clean_query,
        "pii_redacted": pii_redacted,
        "mode": decision.mode,
        "plan": [],
        "step_idx": 0,
        "slots": slots,
        "tool_results": {},
        "retry_count": {},
        "approvals": [],
        "citations": [],
        "error": None,
        "status": "running",
        "final_answer": "",
        "node": "init",
    }
    return state, decision
