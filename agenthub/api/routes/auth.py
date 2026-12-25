"""认证接口：JWT 签发与当前用户。"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from agenthub.gateway.auth import DEMO_USERS, Principal, create_token, get_current_principal, verify_password

logger = logging.getLogger("agenthub.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request) -> LoginResponse:
    # 去掉粘贴/输入法带来的首尾空白；失败时只记录用户名与长度，不落密码
    username = body.username.strip()
    password = body.password.strip()
    user = DEMO_USERS.get(username)
    if not user or not verify_password(password, user["password"]):
        logger.warning(
            "login failed username=%r pwd_len=%d trimmed=%s",
            username, len(password), len(body.password) != len(password),
        )
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    principal = Principal(
        user_id=username,
        role=user["role"],
        dept=user["dept"],
        display_name=user["display_name"],
        scopes=frozenset(
            {"chat:use", "data:read", "kb:read", "ops:write", "ticket:read", "ticket:write"}
            if user["role"] == "user"
            else {
                "chat:use", "data:read", "kb:read", "kb:write", "ops:write", "ticket:read",
                "ticket:write", "notify:send", "approval:decide", "audit:read", "eval:run", "mcp:use",
            }
        ),
    )
    token = create_token(principal)
    request.state.user_id = principal.user_id
    request.state.role = principal.role
    return LoginResponse(
        access_token=token,
        user={
            "user_id": principal.user_id,
            "role": principal.role,
            "dept": principal.dept,
            "display_name": principal.display_name,
            "scopes": sorted(principal.scopes),
        },
    )


@router.get("/me")
def me(principal: Principal = Depends(get_current_principal)) -> dict:
    return {
        "user_id": principal.user_id,
        "role": principal.role,
        "dept": principal.dept,
        "display_name": principal.display_name,
        "scopes": sorted(principal.scopes),
        "allowed_regions": principal.allowed_regions(),
    }
