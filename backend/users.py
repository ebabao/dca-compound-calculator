#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户注册、登录、会话与白名单权限模块（独立 SQLite 存储）。

存储：data/users.db（可用环境变量 DCA_USERS_DB 覆盖路径，与 data/strategies.db 隔离，
     避免策略缓存刷新/重建时影响用户数据）。
密码：PBKDF2-HMAC-SHA256（20 万次迭代 + 16 字节随机盐），绝不存明文。
会话：随机 Bearer Token，数据库仅存 SHA-256 摘要，默认有效期 30 天。
白名单：users.is_whitelisted 控制「当前持仓」「最新调仓」专享权限；
       管理员名单来自环境变量 DCA_ADMIN_USERS（逗号分隔用户名，默认 admin）。
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "users.db")
SESSION_DAYS = 30
PBKDF2_ROUNDS = 200_000

USERNAME_RE = re.compile(r"^[A-Za-z0-9_一-龥]{3,20}$")

_LOCK = threading.RLock()


def db_path():
    return os.environ.get("DCA_USERS_DB", "").strip() or DEFAULT_DB


def admin_usernames():
    raw = os.environ.get("DCA_ADMIN_USERS", "admin")
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


@contextmanager
def get_conn():
    path = db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        init_db(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(conn=None):
    sql = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        is_whitelisted INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_login_at TEXT
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
    """
    if conn is not None:
        conn.executescript(sql)
        return
    with _LOCK, get_conn() as c:
        c.executescript(sql)


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ROUNDS, salt.hex(), dk.hex())


def verify_password(password, stored):
    try:
        algo, rounds, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_admin_name(username):
    return (username or "").lower() in admin_usernames()


def row_to_public(row, token=None):
    data = {
        "id": row["id"],
        "username": row["username"],
        "isWhitelisted": bool(row["is_whitelisted"]),
        "isAdmin": is_admin_name(row["username"]),
        "note": row["note"] or "",
        "createdAt": row["created_at"],
        "lastLoginAt": row["last_login_at"],
    }
    if token is not None:
        data["token"] = token
    return data


def validate_credentials(username, password):
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("用户名需为 3–20 位字母、数字、下划线或中文")
    if not password or len(password) < 6 or len(password) > 72:
        raise ValueError("密码长度需为 6–72 位")
    if len(password.encode("utf-8")) > 128:
        raise ValueError("密码过长")
    return username


def register(username, password):
    username = validate_credentials(username, password)
    now = iso(utcnow())
    ph = hash_password(password)
    with _LOCK, get_conn() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users(username, password_hash, is_whitelisted, created_at) VALUES(?,?,0,?)",
                (username, ph, now),
            )
        except sqlite3.IntegrityError:
            raise ValueError("用户名已存在")
        uid = cur.lastrowid
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        token = _create_session(conn, uid)
        return row_to_public(row, token)


def _create_session(conn, user_id):
    token = secrets.token_urlsafe(32)
    now = utcnow()
    conn.execute(
        "INSERT INTO sessions(token_hash, user_id, expires_at, created_at) VALUES(?,?,?,?)",
        (token_hash(token), user_id, iso(now + timedelta(days=SESSION_DAYS)), iso(now)),
    )
    return token


def login(username, password):
    username = (username or "").strip()
    with _LOCK, get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(password or "", row["password_hash"]):
            raise ValueError("用户名或密码错误")
        now = iso(utcnow())
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, row["id"]))
        token = _create_session(conn, row["id"])
        row = conn.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        return row_to_public(row, token)


def user_by_token(token):
    if not token:
        return None
    with _LOCK, get_conn() as conn:
        row = conn.execute(
            """SELECT u.*, s.expires_at AS s_exp FROM sessions s
               JOIN users u ON u.id = s.user_id WHERE s.token_hash=?""",
            (token_hash(token),),
        ).fetchone()
        if not row:
            return None
        if row["s_exp"] <= iso(utcnow()):
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
            return None
        return row_to_public(row)


def logout(token):
    with _LOCK, get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))


def change_password(user_id, old_password, new_password):
    if not new_password or len(new_password) < 6 or len(new_password) > 72:
        raise ValueError("新密码长度需为 6–72 位")
    with _LOCK, get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(old_password or "", row["password_hash"]):
            raise ValueError("原密码不正确")
        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (hash_password(new_password), user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        token = _create_session(conn, user_id)
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return row_to_public(row, token)


def list_users(q="", whitelist_only=False):
    with _LOCK, get_conn() as conn:
        sql = "SELECT * FROM users"
        conds, args = [], []
        if q:
            conds.append("username LIKE ?")
            args.append("%" + q + "%")
        if whitelist_only:
            conds.append("is_whitelisted=1")
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY id DESC"
        rows = conn.execute(sql, args).fetchall()
        items = [row_to_public(r) for r in rows]
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        wl = conn.execute("SELECT COUNT(*) FROM users WHERE is_whitelisted=1").fetchone()[0]
        return {"items": items, "total": total, "whitelisted": wl}


def set_whitelist(user_ids, whitelisted, note=None):
    ids = [int(i) for i in (user_ids or [])]
    if not ids:
        raise ValueError("请选择用户")
    with _LOCK, get_conn() as conn:
        for uid in ids:
            if note is None:
                conn.execute(
                    "UPDATE users SET is_whitelisted=? WHERE id=?",
                    (1 if whitelisted else 0, uid),
                )
            else:
                conn.execute(
                    "UPDATE users SET is_whitelisted=?, note=? WHERE id=?",
                    (1 if whitelisted else 0, str(note)[:200], uid),
                )
    return list_users()


def set_note(user_id, note):
    with _LOCK, get_conn() as conn:
        cur = conn.execute("UPDATE users SET note=? WHERE id=?", (str(note or "")[:200], int(user_id)))
        if cur.rowcount == 0:
            raise ValueError("用户不存在")


def reset_password(user_id, new_password):
    if not new_password or len(new_password) < 6 or len(new_password) > 72:
        raise ValueError("新密码长度需为 6–72 位")
    with _LOCK, get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (hash_password(new_password), int(user_id)),
        )
        if cur.rowcount == 0:
            raise ValueError("用户不存在")
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def delete_user(user_id):
    with _LOCK, get_conn() as conn:
        cur = conn.execute("DELETE FROM users WHERE id=?", (int(user_id),))
        if cur.rowcount == 0:
            raise ValueError("用户不存在")
