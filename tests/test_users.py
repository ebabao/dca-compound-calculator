#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户注册、登录、会话与白名单权限回归测试（隔离临时数据库）。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.user_api import auth_router, member_router, admin_users_router  # noqa: E402
from backend import publish as pub  # noqa: E402


class TestUsers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dca_users_test_")
        self.dbfile = os.path.join(self.tmp, "users.db")
        self.env_patch = patch.dict(os.environ, {
            "DCA_USERS_DB": self.dbfile,
            "STRAT_ADMIN_TOKEN": "test-admin-token",
            "DCA_ADMIN_USERS": "boss",
        })
        self.env_patch.start()
        app = FastAPI()
        app.include_router(auth_router)
        app.include_router(member_router)
        app.include_router(admin_users_router)
        self.client = TestClient(app)

        self.truth = {"groups": [{"id": "g1", "name": "轮动"}], "sources": [], "strategies": [{
            "id": "S1", "source_strategy_key": "S1", "group": "g1", "source_id": "s",
            "no": "01", "name": "测试策略", "status": "active", "visible": 1,
        }]}
        self.sync = {"S1": {"metrics": {"annual": 10}, "holding": [{"name": "国债ETF", "weight": "100%"}], "rebalance": [{"date": "2026-01-01", "summary": "买入"}]}}

    def tearDown(self):
        self.env_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_register_login_me_logout_and_password(self):
        r = self.client.post("/api/auth/register", json={"username": "alice", "password": "secret123"})
        self.assertEqual(r.status_code, 200, r.text)
        u = r.json()["user"]
        self.assertFalse(u["isWhitelisted"])
        tok = u["token"]
        h = {"Authorization": "Bearer " + tok}

        # 重复注册拒绝
        r2 = self.client.post("/api/auth/register", json={"username": "ALICE", "password": "secret123"})
        self.assertEqual(r2.status_code, 400)
        # 弱密码/短用户名拒绝
        self.assertEqual(self.client.post("/api/auth/register", json={"username": "ab", "password": "secret123"}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/register", json={"username": "bob", "password": "123"}).status_code, 400)

        # 错误密码拒绝，正确密码可登录
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "alice", "password": "wrong123"}).status_code, 401)
        rl = self.client.post("/api/auth/login", json={"username": "alice", "password": "secret123"})
        self.assertEqual(rl.status_code, 200)

        # me 接口
        me = self.client.get("/api/auth/me", headers=h)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user"]["username"], "alice")
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        # 非白名单访问会员接口 403
        denied = self.client.get("/api/member/strategies", headers=h)
        self.assertEqual(denied.status_code, 403)

        # 管理员加入白名单后可访问持仓/调仓
        admin_h = {"X-Admin-Token": "test-admin-token"}
        lst = self.client.get("/api/admin/users", headers=admin_h)
        self.assertEqual(lst.status_code, 200)
        uid = lst.json()["items"][0]["id"]
        wl = self.client.post("/api/admin/users/whitelist", headers=admin_h, json={"userIds": [uid], "whitelisted": True, "note": "内测用户"})
        self.assertEqual(wl.status_code, 200)
        self.assertTrue(wl.json()["items"][0]["isWhitelisted"])
        self.assertEqual(wl.json()["items"][0]["note"], "内测用户")

        with patch.object(pub, "TRUTH", self._write_json("truth.json", self.truth)), \
             patch.object(pub, "SYNC", self._write_json("sync.json", self.sync)):
            mem = self.client.get("/api/member/strategies", headers=h)
            self.assertEqual(mem.status_code, 200)
            self.assertEqual(mem.json()["items"][0]["holding"][0]["name"], "国债ETF")
            self.assertEqual(mem.json()["items"][0]["rebalance"][0]["summary"], "买入")

        # 修改密码后旧密码失效，新密码可登录
        cp = self.client.post("/api/auth/password", headers=h, json={"oldPassword": "secret123", "newPassword": "newpass456"})
        self.assertEqual(cp.status_code, 200)
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "alice", "password": "secret123"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "alice", "password": "newpass456"}).status_code, 200)

        # 管理员移除白名单后再次 403
        self.client.post("/api/admin/users/whitelist", headers=admin_h, json={"userIds": [uid], "whitelisted": False})
        h2 = {"Authorization": "Bearer " + cp.json()["user"]["token"]}
        self.assertEqual(self.client.get("/api/member/strategies", headers=h2).status_code, 403)

        # 注销 Token 失效
        self.client.post("/api/auth/logout", headers=h2)
        self.assertEqual(self.client.get("/api/auth/me", headers=h2).status_code, 401)

    def test_admin_auth_required(self):
        self.assertEqual(self.client.get("/api/admin/users").status_code, 401)
        self.assertEqual(self.client.get("/api/admin/users", headers={"X-Admin-Token": "bad"}).status_code, 401)

    def test_public_json_has_no_private_fields(self):
        p = pub.render(self.truth, self.sync)
        self.assertEqual(p["strategies"][0]["holding"], [])
        self.assertEqual(p["strategies"][0]["rebalance"], [])
        full = pub.render(self.truth, self.sync, include_private=True)
        self.assertEqual(len(full["strategies"][0]["holding"]), 1)

    def _write_json(self, name, obj):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        return p


if __name__ == "__main__":
    unittest.main()
