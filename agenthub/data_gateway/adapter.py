"""ExternalSystemAdapter 抽象：统一接入 CRM / ERP / OA / 公司数据平台（只读）。"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from datetime import date

from sqlalchemy import text

from agenthub.db.seed import iso_week_offset
from agenthub.gateway.auth import Principal


class ExternalSystemError(RuntimeError):
    pass


class ExternalSystemAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def query(self, template_sql: str, params: dict, *, timeout: float = 3.0) -> list[dict]: ...


class LocalReadOnlyViewAdapter(ExternalSystemAdapter):
    """公司数据平台只读视图的本地镜像实现；生产替换为真实只读账号连接。"""

    name = "local_readonly_view"

    def __init__(self, db) -> None:
        self.db = db

    def query(self, template_sql: str, params: dict, *, timeout: float = 3.0) -> list[dict]:
        started = time.monotonic()
        if "v_ops_metrics" in template_sql:
            # SQL 白名单模板内 IN 列表安全展开为绑定参数，杜绝拼接注入
            safe_params = dict(params)
            regions = safe_params.pop("regions", [])
            placeholders = []
            for i, reg in enumerate(regions):
                key = f"region_{i}"
                placeholders.append(f":{key}")
                safe_params[key] = reg
            expanded = template_sql.replace(":regions", ", ".join(placeholders) or "''")
            q = self.db.execute(text(expanded), safe_params)
            cols = list(q.keys())
            rows = [dict(zip(cols, r, strict=False)) for r in q.fetchall()]
        elif "v_customers" in template_sql:
            from agenthub.db.models import Customer

            regions = params.get("regions", [])
            limit = int(params.get("row_limit", 50))
            rows = [
                {
                    "customer_id": c.customer_id,
                    "name": c.name,
                    "region": c.region,
                    "tier": c.tier,
                    "owner": c.owner,
                    "contact": c.contact,
                }
                for c in self.db.query(Customer).filter(Customer.region.in_(regions)).limit(limit).all()
            ]
        else:
            raise ExternalSystemError("模板不属于允许的只读视图")
        if (time.monotonic() - started) > timeout:
            raise ExternalSystemError("QUERY_TIMEOUT")
        return rows


def resolve_periods(time_range: str, now: date | None = None) -> tuple[str, str]:
    now = now or date.today()
    mapping = {
        "last_week_vs_prior_week": (iso_week_offset(now, 2), iso_week_offset(now, 1)),
        "last_week": (iso_week_offset(now, 1), iso_week_offset(now, 1)),
        "prior_week": (iso_week_offset(now, 3), iso_week_offset(now, 2)),
        "current_week": (iso_week_offset(now, 0), iso_week_offset(now, 0)),
        "last_two_weeks": (iso_week_offset(now, 2), iso_week_offset(now, 0)),
    }
    return mapping.get(time_range, mapping["last_week_vs_prior_week"])


def restrict_regions(requested: list[str] | str | None, principal: Principal) -> list[str]:
    allowed = set(principal.allowed_regions())
    if not requested or requested == "ALL":
        return sorted(allowed)
    req = [requested] if isinstance(requested, str) else list(requested)
    final = sorted(allowed.intersection(req))
    if not final:
        raise PermissionError(f"越权访问区域：{req}，授权范围：{sorted(allowed)}")
    return final
