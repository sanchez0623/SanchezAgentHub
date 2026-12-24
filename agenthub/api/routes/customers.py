"""客户只读视图接口：由 Data Gateway 行列级权限控制。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agenthub.api.deps import get_db
from agenthub.data_gateway.gateway import DataGateway
from agenthub.gateway.auth import Principal, get_current_principal

router = APIRouter(prefix="/api/customers", tags=["customers"])


@router.get("")
def list_customers(
    regions: str | None = None,
    row_limit: int = 50,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> dict:
    region_list = regions.split(",") if regions else None
    return DataGateway(db).query_customers(principal, regions=region_list, row_limit=row_limit)
