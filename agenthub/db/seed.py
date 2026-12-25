"""演示种子数据：全部相对当前 ISO 周生成，保证「上周 / 上上周」永远有数。"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from agenthub.db.models import Customer, KnowledgeBase, KnowledgeDoc, MetricSnapshot


def iso_week_offset(now: date, weeks_ago: int) -> str:
    d = now - timedelta(weeks=weeks_ago)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def seed_all(db: Session) -> None:
    today = date.today()
    w0, w1, w2, w3 = (iso_week_offset(today, i) for i in (0, 1, 2, 3))

    # 只读视图 v_ops_metrics 演示数据：上周华南退款率显著高于上上周
    rows = [
        ("refund_rate", "华南", w1, 6.82, "%"),
        ("refund_rate", "华南", w2, 3.41, "%"),
        ("refund_rate", "华南", w3, 3.28, "%"),
        ("refund_rate", "华东", w1, 2.95, "%"),
        ("refund_rate", "华东", w2, 3.02, "%"),
        ("refund_rate", "华北", w1, 2.61, "%"),
        ("refund_rate", "华北", w2, 2.58, "%"),
        ("refund_rate", "西南", w1, 4.10, "%"),
        ("refund_rate", "西南", w2, 3.90, "%"),
        ("order_volume", "华南", w1, 18420, "单"),
        ("order_volume", "华南", w2, 18110, "单"),
        ("order_volume", "华东", w1, 24600, "单"),
        ("order_volume", "华东", w2, 24120, "单"),
        ("order_volume", "华北", w1, 15980, "单"),
        ("complaint_rate", "华南", w1, 1.74, "%"),
        ("complaint_rate", "华南", w2, 1.21, "%"),
        ("fulfillment_sla", "华南", w1, 96.4, "%"),
        ("fulfillment_sla", "华南", w2, 98.1, "%"),
        ("gmv", "华南", w1, 3285600.0, "元"),
        ("gmv", "华南", w2, 3142000.0, "元"),
        ("refund_rate", "华南", w0, 3.55, "%"),
    ]
    existing = {(r.metric, r.region, r.period) for r in db.query(MetricSnapshot).all()}
    for metric, region, period, value, unit in rows:
        if (metric, region, period) not in existing:
            db.add(MetricSnapshot(metric=metric, region=region, period=period, metric_value=value, unit=unit))

    docs = [
        dict(
            doc_id="sop-refund-surge-huanan",
            kb_id="ops-sop",
            title="华南区退款率异常上涨应急 SOP（V2.3）",
            content=(
                "适用范围：华南区周度退款率环比上升超过 1.5 个百分点或相对涨幅超过 30%。"
                "处置步骤：1) 拉取退款原因分布，优先排查物流破损与尺码不符两类；"
                "2) 通知华南区运营负责人与仓配接口人，24 小时内出根因初判；"
                "3) 对受影响订单建立跟进工单，优先级 P1，关联指标快照与周期；"
                "4) 若涉及供应商批次质量问题，同步quality@company.internal 并暂停相关 SKU 投放；"
                "5) 48 小时内复盘并更新指标看板，必要时升级至运营总监。"
                "责任人：华南区运营负责人；升级条件：超过 48 小时未收敛或退款率突破 8%。"
            ),
            dept="华南",
            security_level="L1",
            effective_from="2025-01-01",
            effective_to="2099-12-31",
            source_uri="kb://ops-sop/huanan-refund-surge-v2.3",
        ),
        dict(
            doc_id="sop-refund-general",
            kb_id="ops-sop",
            title="全区域退款率异常通用处置规范",
            content=(
                "当任一区域退款率环比上升超过 1 个百分点，先核对数据口径（是否含预售取消单），"
                "再按退款原因 TOP3 分流。通用处置包括：校验埋点与口径、建立跟进工单、"
                "通知区域负责人、72 小时闭环复盘。若不存在区域专属 SOP，则按本规范执行。"
            ),
            dept="ALL",
            security_level="L1",
            effective_from="2024-06-01",
            effective_to="2099-12-31",
            source_uri="kb://ops-sop/general-refund-v1.4",
        ),
        dict(
            doc_id="sop-ticket-escalation",
            kb_id="ops-sop",
            title="运营跟进工单 escalating 与通知规范",
            content=(
                "工单状态机为 Pending → Processing → Done，仅 Admin 可关闭或强制改状态。"
                "涉及外发通知、金额补偿或客户外呼的动作必须经人工审批。"
                "通知渠道默认企业微信，回执需记录到 notification_log。"
            ),
            dept="ALL",
            security_level="L1",
            effective_from="2024-01-01",
            effective_to="2099-12-31",
            source_uri="kb://ops-sop/ticket-escalation-v1.2",
        ),
        dict(
            doc_id="sop-confidential-pricing",
            kb_id="ops-finance",
            title="内部成本核算与供应商报价机密（L3）",
            content=(
                "本文件仅限财务 Admin 访问，包含区域履约成本与供应商返点口径，禁止用于对普通用户的回答。"
                "任何检索命中 L3 密级内容时必须先做角色与部门校验。"
            ),
            dept="FINANCE",
            security_level="L3",
            effective_from="2024-01-01",
            effective_to="2099-12-31",
            source_uri="kb://ops-finance/confidential-pricing",
        ),
        dict(
            doc_id="sop-expired-2023",
            kb_id="ops-sop",
            title="2023 年旧版退款处理流程（已失效）",
            content="旧版流程已于 2024-06-01 废止，禁止作为当前处置依据，检索时应按有效期过滤。",
            dept="ALL",
            security_level="L1",
            effective_from="2023-01-01",
            effective_to="2023-12-31",
            source_uri="kb://ops-sop/deprecated-2023",
        ),
        dict(
            doc_id="sop-logistics-damage",
            kb_id="ops-sop",
            title="物流破损批量赔付 SOP",
            content=(
                "当物流破损导致退款占比超过 35% 时，启动仓配联合排查，"
                "按批次冻结出库并生成赔付清单，赔付金额需 Admin 人审。"
            ),
            dept="ALL",
            security_level="L1",
            effective_from="2025-03-01",
            effective_to="2099-12-31",
            source_uri="kb://ops-sop/logistics-damage-v1.0",
        ),
    ]
    doc_ids = {d.doc_id for d in db.query(KnowledgeDoc).all()}
    for item in docs:
        if item["doc_id"] not in doc_ids:
            db.add(KnowledgeDoc(**item))

    bases = [
        ("ops-sop", "运营 SOP 知识库", "运营处置规范、工单状态机与通知规则"),
        ("ops-finance", "财务与成本知识库", "仅限财务 Admin 访问的密级文档"),
    ]
    base_ids = {b.kb_id for b in db.query(KnowledgeBase).all()}
    for kb_id, name, desc in bases:
        if kb_id not in base_ids:
            db.add(KnowledgeBase(kb_id=kb_id, name=name, description=desc))
            base_ids.add(kb_id)
    # 兼容历史库：knowledge_doc 中已出现但未登记元数据的 kb_id 自动补录
    doc_kb_ids = {r[0] for r in db.query(KnowledgeDoc.kb_id).distinct().all()}
    for kb_id in sorted(doc_kb_ids - base_ids):
        db.add(KnowledgeBase(kb_id=kb_id, name=kb_id, description="自动补录"))

    customers = [
        ("CUST-0001", "华南优选商贸", "华南", "KA", "陈晓琳", "chenxl@company.internal"),
        ("CUST-0002", "广州云仓供应链", "华南", "KA", "陈晓琳", "gzdm@company.internal"),
        ("CUST-0003", "深圳星河零售", "华南", "重点", "李志强", "szxh@company.internal"),
        ("CUST-0004", "上海浦江百货", "华东", "KA", "王敏", "wAngm@company.internal"),
        ("CUST-0005", "杭州西湖电商", "华东", "标准", "王敏", "hzxh@company.internal"),
        ("CUST-0006", "北京京华贸易", "华北", "重点", "赵磊", "bjlh@company.internal"),
        ("CUST-0007", "成都天府优选", "西南", "标准", "周婷", "cdtf@company.internal"),
        ("CUST-0008", "东莞制造直供", "华南", "标准", "李志强", "dgzz@company.internal"),
    ]
    cust_ids = {c.customer_id for c in db.query(Customer).all()}
    for cid, name, region, tier, owner, contact in customers:
        if cid not in cust_ids:
            db.add(
                Customer(
                    customer_id=cid,
                    name=name,
                    region=region,
                    tier=tier,
                    owner=owner,
                    contact=contact,
                )
            )
    db.commit()
