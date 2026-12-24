"""SQL 白名单模板：模型只填参数，绝不生成裸 SQL。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SqlTemplate:
    template_id: str
    description: str
    sql: str
    allowed_params: tuple[str, ...]
    scopes: tuple[str, ...] = ("data:read",)
    readonly: bool = True


SQL_TEMPLATES: dict[str, SqlTemplate] = {
    "metric_by_region": SqlTemplate(
        template_id="metric_by_region",
        description="按指标、区域与时间窗查询只读视图 v_ops_metrics；regions 由 JWT dept 注入",
        sql=(
            "SELECT metric_value, period, region, metric, unit FROM v_ops_metrics "
            "WHERE metric = :metric AND region IN (:regions) AND period BETWEEN :from AND :to "
            "ORDER BY period ASC LIMIT :row_limit"
        ),
        allowed_params=("metric", "regions", "from", "to", "row_limit"),
    ),
    "customer_by_region": SqlTemplate(
        template_id="customer_by_region",
        description="按区域查询客户只读视图，受行列级权限约束",
        sql=(
            "SELECT customer_id, name, region, tier, owner, contact FROM v_customers "
            "WHERE region IN (:regions) ORDER BY customer_id LIMIT :row_limit"
        ),
        allowed_params=("regions", "row_limit"),
    ),
}
