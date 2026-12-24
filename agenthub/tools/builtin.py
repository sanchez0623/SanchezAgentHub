"""内置工具集：内部服务 / 第三方 API / 本地函数三种来源对 Agent 完全同构。"""
from __future__ import annotations

from agenthub.data_gateway.gateway import DataGateway
from agenthub.db.models import NotificationLog, Ticket
from agenthub.rag.retriever import HybridRetriever
from agenthub.tools.registry import ToolContext, tool
from agenthub.tools.specs import (
    CompareMetricArgs,
    CreateTicketArgs,
    GetCustomerArgs,
    KbSearchArgs,
    NotifyArgs,
    QueryMetricArgs,
)

TICKET_TRANSITIONS: dict[str, set[str]] = {
    "Pending": {"Processing"},
    "Processing": {"Done"},
    "Done": set(),
}


@tool(
    name="query_metric",
    description="查询公司数据平台只读视图的运营指标（退款率/订单量/投诉率/履约时效/GMV）。"
    "当用户询问某区域某周期指标时使用；禁止用于写入。区域由 JWT dept 自动取交集。",
    scopes=["data:read"],
    timeout=3.0,
    idempotent=True,
    source="internal",
)
def query_metric(args: QueryMetricArgs, ctx: ToolContext) -> dict:
    gw = DataGateway(ctx.db)
    return gw.query_metric(
        ctx.principal,
        metric=args.metric,
        regions=args.regions,
        time_range=args.time_range,
        row_limit=args.row_limit,
    )


@tool(
    name="kb_search",
    description="按业务问题检索企业知识库 SOP，返回带引用与相似度分数的片段。"
    "低于阈值时拒答；当用户要求找 SOP/规范/处置流程时使用。",
    scopes=["kb:read"],
    timeout=4.0,
    idempotent=True,
    source="internal",
)
def kb_search(args: KbSearchArgs, ctx: ToolContext) -> dict:
    res = HybridRetriever().retrieve(
        ctx.db,
        args.query,
        ctx.principal,
        kb_id=args.kb_id,
        top_k=args.top_k,
    )
    return {
        "strategy": res.strategy,
        "refused": res.refused,
        "refuse_reason": res.refuse_reason,
        "recall_details": res.recall_details,
        "citations": [c.__dict__ for c in res.hits],
    }


@tool(
    name="create_ticket",
    description="创建运营跟进工单（状态机 Pending→Processing→Done）。"
    "仅在指标异常确认或用户显式要求建单时调用，写操作必须经人工审批，携带幂等键。",
    scopes=["ops:write"],
    timeout=3.0,
    idempotent=True,
    source="internal",
    requires_approval=True,
    risk="high",
)
def create_ticket(args: CreateTicketArgs, ctx: ToolContext) -> dict:
    idem = args.idempotency_key or ""
    if idem:
        existing = ctx.db.query(Ticket).filter_by(idempotency_key=idem).first()
        if existing:
            return {"ticket_id": existing.ticket_id, "status": existing.status, "replay": True}
    row = Ticket(
        title=args.title,
        description=args.description,
        region=args.region,
        metric=args.metric,
        priority=args.priority,
        assignee=args.assignee,
        status="Pending",
        idempotency_key=idem,
        created_by=ctx.principal.user_id,
        session_id=ctx.session_id,
        trace_id=ctx.trace_id,
    )
    ctx.db.add(row)
    ctx.db.commit()
    return {
        "ticket_id": row.ticket_id,
        "status": row.status,
        "title": row.title,
        "priority": row.priority,
        "assignee": row.assignee,
        "region": row.region,
    }


@tool(
    name="notify",
    description="向负责人发送企业微信/邮件/短信通知。外发类动作强制人审，默认企业微信渠道。",
    scopes=["notify:send"],
    timeout=3.0,
    idempotent=True,
    source="internal",
    requires_approval=True,
    risk="high",
)
def notify(args: NotifyArgs, ctx: ToolContext) -> dict:
    receipt = f"WCOM-{int(__import__('time').time() * 1000)}-{args.recipient}"
    row = NotificationLog(
        session_id=ctx.session_id,
        trace_id=ctx.trace_id,
        recipient=args.recipient,
        channel=args.channel,
        title=args.title,
        content=args.content,
        status="sent",
        receipt=receipt,
    )
    ctx.db.add(row)
    ctx.db.commit()
    return {"status": "sent", "recipient": args.recipient, "channel": args.channel, "receipt": receipt}


@tool(
    name="get_customer",
    description="按区域查询客户只读视图，用于客户列表与归属人核对；受行列级权限约束。",
    scopes=["data:read"],
    timeout=3.0,
    idempotent=True,
    source="internal",
)
def get_customer(args: GetCustomerArgs, ctx: ToolContext) -> dict:
    gw = DataGateway(ctx.db)
    res = gw.query_customers(ctx.principal, regions=args.regions, row_limit=args.row_limit)
    if args.tier:
        res["rows"] = [r for r in res["rows"] if r["tier"] == args.tier]
        res["row_count"] = len(res["rows"])
    return res


@tool(
    name="compare_metric",
    description="确定性业务规则：比较两期指标是否超阈值（纯函数，不交给 LLM 判定）。",
    scopes=["chat:use"],
    timeout=1.0,
    idempotent=True,
    source="local",
)
def compare_metric(args: CompareMetricArgs, ctx: ToolContext) -> dict:
    from apps.ops_sentry.rules import compare_refund_rate

    decision = compare_refund_rate(
        args.current_value,
        args.previous_value,
        threshold_abs=args.threshold_abs,
        threshold_rel=args.threshold_rel,
    )
    return decision.__dict__


def ensure_registered() -> None:
    """导入即完成注册。"""
    return None
