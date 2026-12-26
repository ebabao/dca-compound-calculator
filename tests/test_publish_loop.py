#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「保存真相源 → 自动发布 → 推送上线」闭环回归测试（临时目录，绝不碰真实 Git）。"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from backend import publish as pub, admin_auth as auth, git_sync  # noqa: E402
import server  # noqa: E402

TRUTH = {
    "version": 1, "updated_at": "2026-12-26T00:00:00Z",
    "groups": [{"id": "rotation", "name": "轮动策略", "source": "ebabao.github.io", "sort_order": 0}],
    "sources": [{"id": "srn", "name": "源A", "base_url": "https://x/",
                 "endpoints": ["nav.json"], "source": "ebabao.github.io/x", "enabled": True}],
    "strategies": [
        {"id": "SRN-v142", "source_strategy_key": "SRN-v142", "group": "rotation", "source_id": "srn",
         "no": "01", "name": "大类资产轮动 v1.4.2", "fullName": "全称", "intro": "原始简介",
         "keywords": ["轮动"], "indices": ["沪深300"], "status": "active", "visible": 1,
         "sort_order": 0, "url": "https://x/index.html"},
    ],
}
SYNC = {
    "SRN-v142": {
        "metrics": {"annual": 25.2, "maxDD": -18.6},
        "holding": [], "rebalance": [], "curve": [], "asOf": "2026-12-25",
        "source": "ebabao.github.io/x", "cached": False, "cachedDate": None,
    }
}


class TestPublishLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.truth = os.path.join(d, "admin", "strategies.json")
        self.sync = os.path.join(d, "data", "strategies_sync.json")
        self.out = os.path.join(d, "data", "strategies.json")
        self.snaps = os.path.join(d, "data", "publish_snapshots.json")
        self.audit = os.path.join(d, "data", "admin_audit.jsonl")
        self.cred = os.path.join(d, "backend", ".cred", "admin_cred.json")
        self.heal_report = os.path.join(d, "data", "self_heal_report.json")
        pub.save_json(self.truth, json.loads(json.dumps(TRUTH)))
        pub.save_json(self.sync, json.loads(json.dumps(SYNC)))
        pub.save_json(self.out, pub.render(TRUTH, SYNC))   # 初始产物与真相源一致
        pub.save_json(self.snaps, [])
        auth._sessions.clear(); auth._fail.clear(); auth._cred_cache = None
        os.environ.pop("STRAT_ADMIN_TOKEN", None)

        self.patches = [
            patch.object(pub, "TRUTH", self.truth), patch.object(pub, "SYNC", self.sync),
            patch.object(pub, "OUT", self.out), patch.object(pub, "SNAPSHOTS", self.snaps),
            patch("backend.admin_api.AUDIT", self.audit),
            patch("backend.admin_api.ADMIN_UI", os.path.join(d, "backend", "admin", "index.html")),
            patch.object(auth, "CRED_FILE", self.cred),
            patch.object(git_sync, "push_controlled", return_value={"pushed": True, "commit": "mock"}),
            patch.object(git_sync, "pending_push", return_value=False),
            patch("backend.self_heal.REPORT", self.heal_report),
        ]
        for p in self.patches:
            p.start()
        self.c = TestClient(server.app)
        self.tok = self.c.post("/api/admin/login", json={"username": "admin", "password": "Strat@2026"}).json()["token"]
        self.h = {"X-Admin-Token": self.tok}

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()
        auth._sessions.clear(); auth._cred_cache = None

    def test_save_truth_auto_publishes_and_pushes(self):
        """改真相源名称后一次保存：产物立即更新、in_sync=True、push 被调用。"""
        t = pub.load_json(self.truth)
        t["strategies"][0]["name"] = "大类资产轮动"
        r = self.c.put("/api/admin/truth", headers=self.h, json=dict(t, version=1))
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertTrue(d["publish"]["changed"])
        self.assertEqual(d["push"]["pushed"], True)
        # 前端读的产物必须已是新名字
        self.assertEqual(pub.load_json(self.out)["strategies"][0]["name"], "大类资产轮动")
        self.assertTrue(self.c.get("/api/admin/state", headers=self.h).json()["in_sync"])

    def test_state_detects_unpublished_truth(self):
        """真相源改了但未发布时，in_sync=False，前端能看出「待发布」。"""
        t = pub.load_json(self.truth)
        t["strategies"][0]["name"] = "未发布的新名"
        pub.save_json(self.truth, t)
        self.assertFalse(self.c.get("/api/admin/state", headers=self.h).json()["in_sync"])

    def test_heal_endpoint_and_state(self):
        """手动自愈端点需鉴权，且能修复被破坏的发布产物并暴露守护状态。"""
        from backend import self_heal
        self.assertEqual(self.c.post("/api/admin/heal", json={}).status_code, 401)
        pub.save_json(self.out, {"ok": False, "strategies": []})  # 模拟产物损坏
        r = self.c.post("/api/admin/heal", headers=self.h, json={"check_only": False})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertTrue(d["healed"])
        self.assertTrue(d["healthy"])
        self.assertIn("daemon", d)
        state = self.c.get("/api/admin/state", headers=self.h).json()
        self.assertIn("self_heal", state)
        self.assertIn("running", state["self_heal"])

    def test_daemon_status_shape(self):
        from backend import self_heal
        st = self_heal.daemon_status()
        for k in ("running", "interval", "runs", "heals", "healthy", "issues", "advices"):
            self.assertIn(k, st)


if __name__ == "__main__":
    unittest.main()
