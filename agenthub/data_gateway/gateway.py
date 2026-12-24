"""Data Gateway：只读视图 + SQL 白名单模板 + 行列级权限 + 行数上限 + 超时。"""
from __future__ import annotations

from agenthub.config import get_settings
from agenthub.data_gateway.adapter import (
    ExternalSystemAdapter,
    ExternalSystemError,
    LocalReadOnlyViewAdapter,
    resolve_periods,
    restrict_regions,
)
from agenthub.data_gateway.templates import SQL_TEMPLATES
from agenthub.gateway.auth import Principal


class DataGateway:
    def __init__(self, db, adapter: ExternalSystemAdapter | None = None) -> None:
        self.db = db
        self.adapter = adapter or LocalReadOnlyViewAdapter(db)

    def execute_template(
        self,
        template_id: str,
        params: dict,
        principal: Principal,
        *,
        timeout: float | None = None,
    ) -> dict:
        tpl = SQL_TEMPLATES.get(template_id)
        if not tpl or not tpl.readonly:
            raise ValueError(f"非法 SQL 模板：{template_id}")
        for scope in tpl.scopes:
            principal.require(scope)
        unknown = set(params) - set(tpl.allowed_params)
        if unknown:
            raise PermissionError(f"模板参数不在白名单：{sorted(unknown)}")
        settings = get_settings()
        safe = dict(params)
        safe["regions"] = restrict_regions(safe.get("regions"), principal)
        safe["row_limit"] = min(max(1, int(safe.get("row_limit", 100))), settings.data_max_rows)
        if "periods" in safe:
            safe.pop("periods")
        try:
            rows = self.adapter.query(tpl.sql, safe, timeout=timeout or settings.tool_timeout)
        except ExternalSystemError as exc:
            raise RuntimeError(f"DATA_UNAVAILABLE:{exc}") from exc
        return {
            "template_id": template_id,
            "row_count": len(rows),
            "row_limit": safe["row_limit"],
            "allowed_regions": safe["regions"],
            "rows": rows[: safe["row_limit"]],
            "readonly": True,
        }

    def query_metric(
        self,
        principal: Principal,
        *,
        metric: str,
        regions: list[str] | str | None,
        time_range: str = "last_week_vs_prior_week",
        row_limit: int = 100,
    ) -> dict:
        p_from, p_to = resolve_periods(time_range)
        return self.execute_template(
            "metric_by_region",
            {"metric": metric, "regions": regions, "from": p_from, "to": p_to, "row_limit": row_limit},
            principal,
        )

    def query_customers(self, principal: Principal, *, regions: list[str] | str | None = None, row_limit: int = 50) -> dict:
        return self.execute_template(
            "customer_by_region",
            {"regions": regions, "row_limit": row_limit},
            principal,
        )
