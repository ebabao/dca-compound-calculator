#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城后台工程回归测试（标准库 unittest，无新依赖）。

覆盖：真相源/同步字段分离、发布契约一致、乐观锁、管理 API 鉴权、
自愈重建、回滚、SQLite 缓存刷新、以及「人工改简介不被同步冲掉」。
所有测试在临时目录运行，绝不污染生产数据。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import publish as pub, db, self_heal  # noqa: E402


FIX_TRUTH = {
    "version": 1, "updated_at": "2026-12-26T00:00:00Z",
    "groups": [{"id": "rotation", "name": "轮动策略", "source": "ebabao.github.io", "sort_order": 0}],
    "sources": [{"id": "srn", "name": "源A", "base_url": "https://x/",
                 "endpoints": ["nav.json"], "source": "ebabao.github.io/x", "enabled": True}],
    "strategies": [
        {"id": "SRN-v142", "source_strategy_key": "SRN-v142", "group": "rotation", "source_id": "srn",
         "no": "01", "name": "大类资产轮动", "fullName": "全称", "intro": "原始简介",
         "keywords": ["轮动"], "indices": ["沪深300"], "status": "active", "visible": 1,
         "sort_order": 0, "url": "https://x/index.html"},
    ],
}
FIX_SYNC = {
    "SRN-v142": {
        "metrics": {"annual": 25.2, "maxDD": -18.6, "sharpe": 1.29, "calmar": 1.36,
                    "total": 1549.2, "ytd": 23.2, "r1y": 21.3, "r3y": None},
        "holding": [{"name": "国债ETF", "weight": "100.00%", "cumPnl": None}],
        "rebalance": [], "curve": [{"date": "2024-01-01", "v": 0.0}, {"date": "2026-12-25", "v": 1549.2}],
        "asOf": "2026-12-25", "source": "ebabao.github.io/x", "cached": False, "cachedDate": None,
    }
}


class TestBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strat_backend_")
        self.orig = (pub.TRUTH, pub.SYNC, pub.OUT, pub.SNAPSHOTS, db.DB_PATH, self_heal.REPORT)
        pub.TRUTH = os.path.join(self.tmp, "admin", "strategies.json")
        pub.SYNC = os.path.join(self.tmp, "data", "strategies_sync.json")
        pub.OUT = os.path.join(self.tmp, "data", "strategies.json")
        pub.SNAPSHOTS = os.path.join(self.tmp, "data", "publish_snapshots.json")
        db.DB_PATH = os.path.join(self.tmp, "data", "strategies.db")
        self_heal.REPORT = os.path.join(self.tmp, "data", "self_heal_report.json")
        pub.save_json(pub.TRUTH, json.loads(json.dumps(FIX_TRUTH)))
        pub.save_json(pub.SYNC, json.loads(json.dumps(FIX_SYNC)))

    def tearDown(self):
        pub.TRUTH, pub.SYNC, pub.OUT, pub.SNAPSHOTS, db.DB_PATH, self_heal.REPORT = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_contract_and_no_fabrication(self):
        p = pub.render(FIX_TRUTH, FIX_SYNC)
        self.assertEqual(set(p), {"ok", "asOf", "ts", "source", "groups", "errors", "strategies", "ui"})
        self.assertIn("metricMeta", p["ui"])
        s = p["strategies"][0]
        self.assertIn("spec", s)
        self.assertEqual(s["name"], "大类资产轮动")           # 人工字段
        self.assertEqual(s["metrics"]["annual"], 25.2)       # 同步字段
        self.assertIsNone(s["metrics"]["r3y"])               # 缺失不编造
        self.assertEqual(p["asOf"], "2026-12-25")
        self.assertEqual(len(s["curve"]), 2)

    def test_manual_edit_not_overwritten_by_sync(self):
        """核心：改人工简介后，再次同步（同样 sync_map）不应冲掉简介。"""
        truth = json.loads(json.dumps(FIX_TRUTH))
        truth["strategies"][0]["intro"] = "人工改写的新简介"
        pub.save_json(pub.TRUTH, truth)
        p, changed, snap = pub.publish()
        self.assertTrue(changed)
        self.assertEqual(p["strategies"][0]["intro"], "人工改写的新简介")
        self.assertEqual(p["strategies"][0]["metrics"]["annual"], 25.2)

    def test_status_filter_and_snapshot_dedup(self):
        # 草稿策略被过滤出发布产物
        truth = json.loads(json.dumps(FIX_TRUTH))
        truth["strategies"][0]["status"] = "draft"
        p = pub.render(truth, FIX_SYNC)
        self.assertEqual(p["strategies"], [])
        # 同内容重复发布：快照幂等，不重复记录
        pub.publish()
        _, changed2, snap2 = pub.publish()
        self.assertFalse(changed2)
        self.assertIsNone(snap2)

    def test_self_heal_rebuilds_corrupted_output(self):
        with open(pub.OUT, "w", encoding="utf-8") as f:
            f.write('{"ok":false,"broken":true}')
        rep = self_heal.run()
        self.assertTrue(rep["healed"])       # 触发了自愈重建
        self.assertTrue(rep["healthy"])      # 重建后恢复健康
        self.assertEqual(rep["issues"], [])
        self.assertEqual(rep["strategy_count"], 1)
        p = pub.load_json(pub.OUT)
        self.assertTrue(p["ok"])
        self.assertEqual(p["strategies"][0]["metrics"]["annual"], 25.2)

    def test_rollback_restores_snapshot(self):
        pub.publish(note="v1")
        good = pub.load_json(pub.OUT)
        with open(pub.OUT, "w", encoding="utf-8") as f:
            json.dump({"ok": True, "asOf": "bad", "strategies": [], "groups": []}, f)
        snaps = pub.load_json(pub.SNAPSHOTS)
        self.assertGreaterEqual(len(snaps), 1)
        payload = json.loads(snaps[0]["payload_json"])
        payload["ts"] = pub.now_iso()
        pub.save_json(pub.OUT, payload)
        self.assertEqual(pub.load_json(pub.OUT)["asOf"], good["asOf"])

    def test_sqlite_cache_refresh(self):
        con = db.connect()
        db.init_db(con)
        db.refresh(con)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM strategies").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT annual FROM strategy_metrics").fetchone()[0], 25.2)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM strategy_curves").fetchone()[0], 1)
        con.close()

    def test_admin_api_auth_and_optimistic_lock(self):
        os.environ["STRAT_ADMIN_TOKEN"] = "unit-test-token"
        try:
            from fastapi.testclient import TestClient
            import server
            c = TestClient(server.app)
            self.assertEqual(c.get("/api/admin/state").status_code, 200)
            self.assertEqual(c.put("/api/admin/truth", json={"version": 1}).status_code, 401)
            r = c.put("/api/admin/truth", json={"version": 999, "strategies": []},
                      headers={"X-Admin-Token": "unit-test-token"})
            self.assertEqual(r.status_code, 409)
            self.assertEqual(c.get("/api/admin/ui").status_code, 200)
        finally:
            os.environ.pop("STRAT_ADMIN_TOKEN", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
