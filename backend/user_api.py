#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户认证、白名单权限与管理后台用户管理 API（挂载到 server.py 同一 8766 端口）。

公开接口（前缀 /api/auth）：
  POST /api/auth/register          注册（默认非白名单）并返回会话 Token
  POST /api/auth/login             登录并返回会话 Token
  POST /api/auth/logout            注销当前 Token
  GET  /api/auth/me                当前登录用户及白名单状态（Bearer Token）
  POST /api/auth/password          修改密码（吊销其它会话）

会员专享接口：
  GET  /api/member/strategies      仅白名单用户可获取全部策略持仓与调仓明细

管理接口（前缀 /api/admin/users，鉴权沿用 STRAT_ADMIN_TOKEN + X-Admin-Token）：
  GET    /api/admin/users                 用户列表/搜索/统计
  POST   /api/admin/users/whitelist       批量加入/移出白名单（可附备注）
  POST   /api/admin/users/note            修改备注
  POST   /api/admin/users/reset-password  重置某用户密码
  DELETE /api/admin/users/{user_id}       删除用户
"""
import json
import os
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from backend import users as umod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

auth_router = APIRouter(prefix="/api/auth", tags=["用户认证"])
member_router = APIRouter(prefix="/api/member", tags=["会员专享"])
admin_users_router = APIRouter(prefix="/api/admin/users", tags=["用户与白名单管理"])

# 简单内存限流：防止暴力破解（同 IP+用户名 60 秒内最多 10 次失败登录）
_FAILS = {}


def _bearer(authorization: str = Header(default="")) -> str:
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _candidate_tokens(authorization="", x_user_token="", token="", ut=""):
    # 公网代理会用分享码 Bearer 覆盖 Authorization，因此多个候选逐个尝试
    return [t for t in (
        (x_user_token or "").strip(),
        (ut or "").strip(),
        (token or "").strip(),
        _bearer(authorization),
    ) if t]


def _resolve_user(authorization="", x_user_token="", token="", ut=""):
    for t in _candidate_tokens(authorization, x_user_token, token, ut):
        u = umod.user_by_token(t)
        if u:
            return u
    return None


def current_user(authorization: str = Header(default=""),
                 x_user_token: str = Header(default=""),
                 token: str = Query(default=""),
                 ut: str = Query(default="")):
    u = _resolve_user(authorization, x_user_token, token, ut)
    if not u:
        raise HTTPException(401, "请先登录或登录已过期")
    return u


def require_whitelist(authorization: str = Header(default=""),
                      x_user_token: str = Header(default=""),
                      token: str = Query(default=""),
                      ut: str = Query(default="")):
    u = current_user(authorization, x_user_token, token, ut)
    if not u["isWhitelisted"]:
        raise HTTPException(403, "该功能仅对白名单会员开放")
    return u


def require_admin(x_admin_token: str = Header(default="")):
    # 优先复用新版后台统一鉴权（兼容登录会话 Token 与 STRAT_ADMIN_TOKEN）
    try:
        from backend.admin_api import require_auth
        require_auth(x_admin_token)
        return True
    except HTTPException:
        raise HTTPException(401, "管理令牌无效或登录已过期")


class RegisterIn(BaseModel):
    username: str = Field(..., max_length=30)
    password: str = Field(..., max_length=80)


class LoginIn(BaseModel):
    username: str = Field(..., max_length=30)
    password: str = Field(..., max_length=80)


class PasswordIn(BaseModel):
    oldPassword: str = Field(..., max_length=80)
    newPassword: str = Field(..., max_length=80)


class WhitelistIn(BaseModel):
    userIds: list[int] = Field(..., min_length=1)
    whitelisted: bool
    note: str | None = Field(default=None, max_length=200)


class NoteIn(BaseModel):
    userId: int
    note: str = Field(default="", max_length=200)


class ResetPwdIn(BaseModel):
    userId: int
    newPassword: str = Field(..., max_length=80)


@auth_router.post("/register")
def api_register(body: RegisterIn):
    try:
        u = umod.register(body.username, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "user": u}


@auth_router.post("/login")
def api_login(body: LoginIn, x_forwarded_for: str = Header(default="")):
    key = (x_forwarded_for or "local") + ":" + body.username.lower()
    now = time.time()
    fails = [t for t in _FAILS.get(key, []) if now - t < 60]
    if len(fails) >= 10:
        raise HTTPException(429, "尝试过于频繁，请 1 分钟后再试")
    try:
        u = umod.login(body.username, body.password)
    except ValueError as e:
        fails.append(now)
        _FAILS[key] = fails
        raise HTTPException(401, str(e))
    _FAILS.pop(key, None)
    return {"ok": True, "user": u}


@auth_router.post("/logout")
def api_logout(authorization: str = Header(default=""),
               x_user_token: str = Header(default=""),
               token: str = Query(default=""),
               ut: str = Query(default="")):
    for t in _candidate_tokens(authorization, x_user_token, token, ut):
        if umod.user_by_token(t):
            umod.logout(t)
            break
    return {"ok": True}


@auth_router.get("/me")
def api_me(user=Depends(current_user)):
    return {"ok": True, "user": user}


@auth_router.post("/password")
def api_password(body: PasswordIn, user=Depends(current_user)):
    try:
        u = umod.change_password(user["id"], body.oldPassword, body.newPassword)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "user": u}


def _load_member_items():
    """优先从私有同步数据渲染完整持仓/调仓；缺失时回退兼容本地旧版静态文件。"""
    from backend import publish as pub
    truth = pub.load_json(pub.TRUTH)
    sync_map = pub.load_json(pub.SYNC, {})
    if truth and sync_map:
        full = pub.render(truth, sync_map, include_private=True)
    else:
        full = pub.load_json(pub.OUT, {}) or {}
    return [
        {
            "id": s.get("id"),
            "holding": s.get("holding") or [],
            "rebalance": s.get("rebalance") or [],
            "asOf": s.get("asOf"),
        }
        for s in full.get("strategies", [])
    ]


@member_router.get("/strategies")
def api_member_strategies(user=Depends(require_whitelist)):
    """白名单会员专享：返回完整持仓与调仓明细。"""
    return {
        "ok": True,
        "viewer": user["username"],
        "items": _load_member_items(),
    }


@admin_users_router.get("")
def api_admin_list_users(
    q: str = Query(default="", max_length=50),
    whitelistOnly: bool = Query(default=False),
    _: bool = Depends(require_admin),
):
    data = umod.list_users(q=q, whitelist_only=whitelistOnly)
    data["ok"] = True
    return data


@admin_users_router.post("/whitelist")
def api_admin_whitelist(body: WhitelistIn, _: bool = Depends(require_admin)):
    try:
        data = umod.set_whitelist(body.userIds, body.whitelisted, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    data["ok"] = True
    return data


@admin_users_router.post("/note")
def api_admin_note(body: NoteIn, _: bool = Depends(require_admin)):
    try:
        umod.set_note(body.userId, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@admin_users_router.post("/reset-password")
def api_admin_reset_pwd(body: ResetPwdIn, _: bool = Depends(require_admin)):
    try:
        umod.reset_password(body.userId, body.newPassword)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@admin_users_router.delete("/{user_id}")
def api_admin_delete_user(user_id: int, _: bool = Depends(require_admin)):
    try:
        umod.delete_user(user_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
