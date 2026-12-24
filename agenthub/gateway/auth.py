"""JWT 认证 + 双层 RBAC 的权限定义与校验（网关粗粒度、工具细粒度）。"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, Request, status

from agenthub.config import get_settings

ROLE_SCOPES: dict[str, set[str]] = {
    "user": {
        "chat:use",
        "data:read",
        "kb:read",
        "ops:write",
        "ticket:read",
        "ticket:write",
    },
    "admin": {
        "chat:use",
        "data:read",
        "kb:read",
        "kb:write",
        "ops:write",
        "ticket:read",
        "ticket:write",
        "notify:send",
        "approval:decide",
        "audit:read",
        "eval:run",
        "mcp:use",
    },
}


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()
    return f"{salt}${digest}"


def _demo_hash(password: str) -> str:
    return hash_password(password, "agenthub-demo-fixed-salt")


# 演示账号（生产应接 SSO / LDAP，密码 hash 存库；密钥不入库）
DEMO_USERS: dict[str, dict] = {
    "zhangwei": {"password": _demo_hash("agenthub123"), "role": "user", "dept": "华南", "display_name": "张伟（华南运营）"},
    "admin": {"password": _demo_hash("admin123"), "role": "admin", "dept": "ALL", "display_name": "系统管理员"},
    "lisi": {"password": _demo_hash("agenthub123"), "role": "user", "dept": "华东", "display_name": "李四（华东运营）"},
}


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
        return hmac.compare_digest(hash_password(password, salt), stored)
    except ValueError:
        return False


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    dept: str
    display_name: str
    scopes: frozenset[str] = field(default_factory=frozenset)

    def has(self, scope: str) -> bool:
        return scope in self.scopes

    def require(self, scope: str) -> None:
        if not self.has(scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"权限不足：需要 scope={scope}",
            )

    def allowed_regions(self) -> list[str]:
        # 行列级隔离：普通用户仅能访问所属区域，Admin 可访问全部
        return ["华南", "华东", "华北", "西南"] if self.dept == "ALL" else [self.dept]

    def allowed_security_levels(self) -> set[str]:
        return {"L1", "L2", "L3"} if self.role == "admin" else {"L1"}


def create_token(principal: Principal) -> str:
    settings = get_settings()
    now = int(time.time())
    payload = {
        "sub": principal.user_id,
        "role": principal.role,
        "dept": principal.dept,
        "name": principal.display_name,
        "iat": now,
        "exp": now + settings.jwt_expire_minutes * 60,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def principal_from_token(token: str) -> Principal:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="无效或过期的 JWT") from exc
    role = payload.get("role", "user")
    return Principal(
        user_id=payload["sub"],
        role=role,
        dept=payload.get("dept", "ALL"),
        display_name=payload.get("name", payload["sub"]),
        scopes=frozenset(ROLE_SCOPES.get(role, set())),
    )


def get_current_principal(request: Request) -> Principal:
    auth_header = request.headers.get("Authorization", "")
    token = auth_header.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <token>")
    principal = principal_from_token(token)
    request.state.user_id = principal.user_id
    request.state.role = principal.role
    return principal


def require_admin(principal: Principal = Depends(get_current_principal)) -> Principal:
    principal.require("approval:decide")
    return principal


def check_scope(principal: Principal, scope: str) -> None:
    principal.require(scope)
