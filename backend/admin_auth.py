#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城管理后台鉴权（账号密码 + 会话令牌，兼容 STRAT_ADMIN_TOKEN）。

原则：
  - 默认账号密码仅作首次登录凭据，落盘为加盐 PBKDF2 哈希（不存明文），
    可在后台「修改密码」即时更换；环境变量 STRAT_ADMIN_USER / STRAT_ADMIN_PASS
    优先级最高，便于公网部署时覆盖。
  - 写操作鉴权：X-Admin-Token 可为「登录签发的会话令牌」或 STRAT_ADMIN_TOKEN，
    保持既有自动化与单元测试兼容。
  - 登录失败按来源 IP 限流（5 次失败锁定 60 秒），降低公网暴力破解风险。
  - 保持登录状态：login 传 remember=true 时签发 30 天长效会话（默认 7 天），
    配合前端 localStorage 持久化，关闭浏览器后仍免登录；服务端只存令牌不存明文密码。
"""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException, Request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CRED_FILE = os.path.join(ROOT, "backend", ".cred", "admin_cred.json")
SESSION_FILE = os.path.join(ROOT, "backend", ".cred", "admin_sessions.json")
DEFAULT_USER = "admin"
DEFAULT_PASS = "Strat@2026"
SESSION_TTL = 7 * 24 * 3600        # 普通会话 7 天（滑动续期）
REMEMBER_TTL = 30 * 24 * 3600      # 保持登录状态 30 天（滑动续期）
SESSION_SLIDE_SEC = 60             # 活跃会话距上次落盘超过该秒数则滑动续期并落盘
MAX_SESSIONS = 200                 # 落盘会话上限，超出淘汰最久未活跃会话
MAX_FAIL = 5                       # 连续失败上限
LOCK_SECONDS = 60                  # 锁定时长

router = APIRouter(tags=["策略商城鉴权"])  # 由 admin_api.router（prefix=/api/admin）统一挂载
_sessions = {}                     # token -> {"user": str, "ts": float, "ttl": int}
_sessions_loaded = False
_sessions_mtime = 0.0
_sessions_lock = threading.RLock()
_fail = {}                         # ip -> {"n": int, "ts": float}
_cred_cache = None                 # 进程内缓存，改密后刷新


def _persist_sessions_locked():
    """原子写会话文件（0600），落盘前清理过期会话并限制条数。"""
    global _sessions_mtime
    try:
        now = time.time()
        for k in [k for k, s in _sessions.items() if now - s.get("ts", 0) >= s.get("ttl", SESSION_TTL)]:
            _sessions.pop(k, None)
        if len(_sessions) > MAX_SESSIONS:
            ordered = sorted(_sessions.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)
            keep = {k: v for k, v in ordered[:MAX_SESSIONS]}
            _sessions.clear()
            _sessions.update(keep)
        os.makedirs(os.path.dirname(SESSION_FILE), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (SESSION_FILE, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_sessions, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SESSION_FILE)
        _sessions_mtime = os.path.getmtime(SESSION_FILE)
    except Exception:
        # 持久化失败不影响本次请求内存态校验
        pass


def _load_sessions_locked():
    """从磁盘合并会话；文件未变化且已加载时直接用内存（兼容测试内直接改 _sessions）。"""
    global _sessions_loaded, _sessions_mtime
    try:
        mtime = os.path.getmtime(SESSION_FILE)
    except OSError:
        _sessions_loaded = True
        return
    if _sessions_loaded and mtime <= _sessions_mtime:
        return
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            data = json.load(f)
        now = time.time()
        if isinstance(data, dict):
            for tok, s in data.items():
                if isinstance(s, dict) and now - s.get("ts", 0) < s.get("ttl", SESSION_TTL):
                    cur = _sessions.get(tok)
                    if not cur or s.get("ts", 0) >= cur.get("ts", 0):
                        _sessions[tok] = {"user": s.get("user", DEFAULT_USER),
                                          "ts": float(s.get("ts", now)),
                                          "ttl": int(s.get("ttl", SESSION_TTL))}
        _sessions_mtime = mtime
    except Exception:
        pass
    _sessions_loaded = True


def _pbkdf2(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               salt.encode("utf-8"), 120000).hex()


def _load_cred():
    """返回 (username, salt, hash)。环境变量优先；否则读落盘哈希，首次生成默认。"""
    global _cred_cache
    env_user = os.environ.get("STRAT_ADMIN_USER", "").strip()
    env_pass = os.environ.get("STRAT_ADMIN_PASS", "").strip()
    if env_user and env_pass:
        salt = "env-" + hashlib.sha256(env_user.encode("utf-8")).hexdigest()[:16]
        return env_user, salt, _pbkdf2(env_pass, salt)

    if _cred_cache:
        return _cred_cache
    try:
        with open(CRED_FILE, encoding="utf-8") as f:
            c = json.load(f)
        if c.get("username") and c.get("salt") and c.get("hash"):
            _cred_cache = (c["username"], c["salt"], c["hash"])
            return _cred_cache
    except Exception:
        pass
    # 首次初始化：默认账号密码加盐哈希落盘，不存明文
    salt = secrets.token_hex(16)
    rec = {"username": DEFAULT_USER, "salt": salt,
           "hash": _pbkdf2(DEFAULT_PASS, salt),
           "note": "首次初始化默认凭据，请登录后立即修改密码"}
    os.makedirs(os.path.dirname(CRED_FILE), exist_ok=True)
    tmp = CRED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CRED_FILE)
    _cred_cache = (DEFAULT_USER, salt, rec["hash"])
    return _cred_cache


def _save_cred(username, password):
    global _cred_cache
    salt = secrets.token_hex(16)
    rec = {"username": username, "salt": salt, "hash": _pbkdf2(password, salt)}
    os.makedirs(os.path.dirname(CRED_FILE), exist_ok=True)
    tmp = CRED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CRED_FILE)
    _cred_cache = (username, salt, rec["hash"])


def _client_ip(request):
    xff = request.headers.get("x-forwarded-for", "")
    return (xff.split(",")[0].strip() if xff else
            (request.client.host if request.client else "unknown"))


def _check_lock(ip):
    st = _fail.get(ip)
    if st and time.time() - st["ts"] < LOCK_SECONDS and st["n"] >= MAX_FAIL:
        raise HTTPException(429, "登录失败次数过多，请 %d 秒后重试" % LOCK_SECONDS)
    if st and time.time() - st["ts"] >= LOCK_SECONDS:
        _fail.pop(ip, None)


def _note_fail(ip):
    st = _fail.get(ip) or {"n": 0, "ts": time.time()}
    st["n"] += 1
    st["ts"] = time.time()
    _fail[ip] = st


def verify_token(token):
    """校验 X-Admin-Token：会话令牌（落盘持久化+活跃滑动续期）或 STRAT_ADMIN_TOKEN。"""
    token = (token or "").strip()
    if not token:
        return None
    with _sessions_lock:
        _load_sessions_locked()
        sess = _sessions.get(token)
        if sess:
            now = time.time()
            if now - sess["ts"] < sess.get("ttl", SESSION_TTL):
                user = sess["user"]
                if now - sess["ts"] >= SESSION_SLIDE_SEC:
                    sess["ts"] = now
                    _persist_sessions_locked()
                return user
            _sessions.pop(token, None)
            _persist_sessions_locked()
    env_token = os.environ.get("STRAT_ADMIN_TOKEN", "").strip()
    if env_token and hmac.compare_digest(token, env_token):
        return "env-token"
    return None


def actor_of(token):
    return verify_token(token) or "admin"


def rotate_session(token):
    """改密/登出时销毁旧会话（同步落盘）。"""
    with _sessions_lock:
        _load_sessions_locked()
        _sessions.pop((token or "").strip(), None)
        _persist_sessions_locked()


@router.post("/login")
def login(body: dict, request: Request):
    ip = _client_ip(request)
    _check_lock(ip)
    user = str(body.get("username") or "").strip()
    pwd = str(body.get("password") or "")
    expect_user, salt, expect_hash = _load_cred()
    ok = hmac.compare_digest(user, expect_user) and hmac.compare_digest(_pbkdf2(pwd, salt), expect_hash)
    if not ok:
        _note_fail(ip)
        raise HTTPException(401, "账号或密码错误")
    _fail.pop(ip, None)
    remember = bool(body.get("remember"))
    ttl = REMEMBER_TTL if remember else SESSION_TTL
    token = secrets.token_urlsafe(32)
    with _sessions_lock:
        _load_sessions_locked()
        _sessions[token] = {"user": expect_user, "ts": time.time(), "ttl": ttl}
        _persist_sessions_locked()
    return {"ok": True, "token": token, "username": expect_user,
            "expires_in": ttl, "remember": remember,
            "default_credential": bool(not (os.environ.get("STRAT_ADMIN_USER") and
                                            os.environ.get("STRAT_ADMIN_PASS")) and
                                       expect_user == DEFAULT_USER and
                                       hmac.compare_digest(_pbkdf2(DEFAULT_PASS, salt), expect_hash))}


@router.post("/logout")
def logout(request: Request):
    rotate_session(request.headers.get("x-admin-token", ""))
    return {"ok": True}


@router.post("/password")
def change_password(body: dict, request: Request):
    token = request.headers.get("x-admin-token", "")
    who = verify_token(token)
    if not who:
        raise HTTPException(401, "未登录或会话已过期")
    user, salt, expect_hash = _load_cred()
    old = str(body.get("old_password") or "")
    new = str(body.get("new_password") or "")
    if not hmac.compare_digest(_pbkdf2(old, salt), expect_hash):
        # 旧密码填错属于表单校验错误（400），不触发前端“会话过期自动退出”
        raise HTTPException(400, "旧密码错误")
    if len(new) < 8:
        raise HTTPException(400, "新密码至少 8 位")
    if os.environ.get("STRAT_ADMIN_PASS"):
        raise HTTPException(400, "当前由环境变量 STRAT_ADMIN_PASS 管理密码，请修改环境变量后重启")
    _save_cred(user, new)
    with _sessions_lock:
        _sessions.clear()              # 改密后强制所有会话重新登录
        _persist_sessions_locked()
    return {"ok": True, "note": "密码已更新，请重新登录"}
