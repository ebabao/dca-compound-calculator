#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台账号密码登录 / 会话鉴权 / 公网路由回归测试（隔离临时凭据，不污染真实密码）。"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from backend import admin_auth as auth  # noqa: E402
import server  # noqa: E402


class TestAdminAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cred = os.path.join(self.tmp.name, "admin_cred.json")
        auth._sessions.clear()
        auth._fail.clear()
        auth._cred_cache = None
        os.environ.pop("STRAT_ADMIN_TOKEN", None)
        os.environ.pop("STRAT_ADMIN_USER", None)
        os.environ.pop("STRAT_ADMIN_PASS", None)
        self.patcher = patch.object(auth, "CRED_FILE", self.cred)
        self.patcher.start()
        self.c = TestClient(server.app)

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()
        auth._sessions.clear()
        auth._fail.clear()
        auth._cred_cache = None

    def test_default_login_and_write_auth(self):
        """默认账号密码登录 → 会话令牌可写；无令牌写拒绝。"""
        r = self.c.post("/api/admin/login", json={"username": "admin", "password": "Strat@2026"})
        self.assertEqual(r.status_code, 200, r.text)
        tok = r.json()["token"]
        self.assertTrue(tok)
        self.assertEqual(self.c.get("/api/admin/state").status_code, 200)
        self.assertEqual(self.c.put("/api/admin/truth", json={"version": 1}).status_code, 401)
        self.assertEqual(self.c.put("/api/admin/truth", json={"version": 999, "strategies": []},
                                    headers={"X-Admin-Token": tok}).status_code, 409)
        self.assertEqual(self.c.get("/api/admin/state", headers={"X-Admin-Token": tok})
                         .json()["username"], "admin")

    def test_wrong_password_and_rate_limit(self):
        """错误密码 401，连续失败达上限后 429。"""
        for _ in range(auth.MAX_FAIL):
            r = self.c.post("/api/admin/login", json={"username": "admin", "password": "wrong"})
            self.assertEqual(r.status_code, 401)
        r = self.c.post("/api/admin/login", json={"username": "admin", "password": "Strat@2026"})
        self.assertEqual(r.status_code, 429)

    def test_password_change_invalidates_session(self):
        """改密后旧密码/旧会话失效，新密码可登录。"""
        tok = self.c.post("/api/admin/login", json={"username": "admin", "password": "Strat@2026"}).json()["token"]
        r = self.c.post("/api/admin/password", headers={"X-Admin-Token": tok},
                        json={"old_password": "Strat@2026", "new_password": "NewPass@2026"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.put("/api/admin/truth", json={"version": 1},
                                    headers={"X-Admin-Token": tok}).status_code, 401)
        self.assertEqual(self.c.post("/api/admin/login", json={"username": "admin", "password": "Strat@2026"})
                         .status_code, 401)
        r2 = self.c.post("/api/admin/login", json={"username": "admin", "password": "NewPass@2026"})
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["default_credential"])

    def test_remember_login_longer_session(self):
        """保持登录状态签发 30 天长效会话；普通会话 7 天且各自按 ttl 过期。"""
        r_short = self.c.post("/api/admin/login",
                              json={"username": "admin", "password": "Strat@2026", "remember": False})
        r_long = self.c.post("/api/admin/login",
                             json={"username": "admin", "password": "Strat@2026", "remember": True})
        self.assertEqual(r_short.json()["expires_in"], auth.SESSION_TTL)
        self.assertEqual(r_long.json()["expires_in"], auth.REMEMBER_TTL)
        self.assertTrue(r_long.json()["remember"])
        tok_s, tok_l = r_short.json()["token"], r_long.json()["token"]
        # 回拨 8 天：普通会话过期，长效会话仍有效
        now = auth.time.time()
        auth._sessions[tok_s]["ts"] = now - auth.SESSION_TTL - 60
        auth._sessions[tok_l]["ts"] = now - auth.SESSION_TTL - 60
        self.assertIsNone(auth.verify_token(tok_s))
        self.assertEqual(auth.verify_token(tok_l), "admin")
        # 回拨 31 天：长效会话也过期
        auth._sessions[tok_l]["ts"] = now - auth.REMEMBER_TTL - 60
        self.assertIsNone(auth.verify_token(tok_l))

    def test_env_token_compatibility(self):
        """STRAT_ADMIN_TOKEN 仍然兼容既有自动化。"""
        os.environ["STRAT_ADMIN_TOKEN"] = "compat-token"
        self.assertEqual(self.c.put("/api/admin/truth", json={"version": 999, "strategies": []},
                                    headers={"X-Admin-Token": "compat-token"}).status_code, 409)

    def test_public_routes_and_cred_not_exposed(self):
        """公网路由就绪，凭据文件不可通过 /data 读取。"""
        self.assertIn("策略商城管理后台", self.c.get("/").text)
        self.assertIn("loginForm", self.c.get("/admin").text)
        self.assertIn("var views", self.c.get("/app").text)
        self.assertEqual(self.c.get("/app").status_code, 200)
        self.assertEqual(self.c.get("/data/strategies.json").status_code, 200)
        self.assertEqual(self.c.get("/data/admin_cred.json").status_code, 404)
        self.assertEqual(self.c.get("/data/../backend/admin_auth.py").status_code, 404)


if __name__ == "__main__":
    unittest.main()
