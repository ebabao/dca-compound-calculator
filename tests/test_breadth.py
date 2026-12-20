#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""市场宽度（f5）抓取健壮性回归测试。

固化「必须有解决方案能抓取」的核心能力：
  1. 真实抓取成功时返回真实值并写落盘缓存；
  2. 抓取失败时用缓存真实值兜底（标注 cached/date），绝不编造；
  3. 缓存超过 7 天失效，宁可剔除也不用陈旧值；
  4. 缓存结构损坏时安全降级返回 None。

运行：python3 -m unittest tests.test_breadth -v
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402


class TestBreadth(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.cache = os.path.join(self.tmpdir, "breadth_cache.json")
        self._orig_cache = server.BREADTH_CACHE
        server.BREADTH_CACHE = self.cache

    def tearDown(self):
        server.BREADTH_CACHE = self._orig_cache

    def _write_cache(self, nasdaq, sp, days_ago=0):
        payload = {
            "nasdaq": nasdaq, "sp": sp,
            "date": (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d"),
            "ts": (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(),
        }
        with open(self.cache, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def test_fetch_success_writes_cache(self):
        """抓取成功：返回真实值、cached=False，并原子写入缓存。"""
        def fake_get(url, headers=None, timeout=None):
            idx_ndx = "f=idx_ndx" in url or "f=idx_ndx," in url
            above = "ta_sma200_pa" in url
            total = 100 if above else 200
            return mock.Mock(status_code=200, raise_for_status=lambda: None,
                             text="#1 / %d Total" % total)
        with mock.patch.object(server.requests, "get", side_effect=fake_get), \
             mock.patch.object(server.time, "sleep", return_value=None):
            r = server.fetch_breadth()
        self.assertIsNotNone(r)
        self.assertEqual(r["nasdaq"], 50.0)
        self.assertEqual(r["sp"], 50.0)
        self.assertFalse(r["cached"])
        self.assertTrue(os.path.exists(self.cache))
        with open(self.cache, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["nasdaq"], 50.0)
        self.assertEqual(saved["sp"], 50.0)

    def test_fetch_fail_uses_cache(self):
        """抓取失败：用缓存真实值兜底，标注 cached=True，绝不编造。"""
        self._write_cache(49.5, 50.1, days_ago=1)
        with mock.patch.object(server.requests, "get", side_effect=RuntimeError("反爬")), \
             mock.patch.object(server.time, "sleep", return_value=None):
            r = server.fetch_breadth()
        self.assertIsNotNone(r)
        self.assertTrue(r["cached"])
        self.assertEqual(r["nasdaq"], 49.5)
        self.assertEqual(r["sp"], 50.1)
        self.assertTrue(r["date"])

    def test_stale_cache_invalid(self):
        """缓存超 7 天：失效返回 None（宁剔除不用陈旧值）。"""
        self._write_cache(49.5, 50.1, days_ago=8)
        with mock.patch.object(server.requests, "get", side_effect=RuntimeError("反爬")), \
             mock.patch.object(server.time, "sleep", return_value=None):
            r = server.fetch_breadth()
        self.assertIsNone(r)

    def test_corrupt_cache_safe(self):
        """缓存结构损坏：安全降级返回 None，不抛异常。"""
        with open(self.cache, "w", encoding="utf-8") as f:
            f.write("not json")
        with mock.patch.object(server.requests, "get", side_effect=RuntimeError("反爬")), \
             mock.patch.object(server.time, "sleep", return_value=None):
            r = server.fetch_breadth()
        self.assertIsNone(r)

    def test_five_factors_present_after_cache(self):
        """缓存兜底场景下 build_dashboard 五因子齐全、missing 不含 f5。"""
        self._write_cache(49.5, 50.1, days_ago=1)
        with mock.patch.object(server.requests, "get", side_effect=RuntimeError("反爬")), \
             mock.patch.object(server.time, "sleep", return_value=None), \
             mock.patch.object(server, "fetch_fgi", return_value=45.0), \
             mock.patch.object(server, "fetch_symbol", side_effect=RuntimeError("网络失败")):
            payload = server.build_dashboard()
        for k in ("nasdaq", "sp"):
            d = payload["data"][k]
            self.assertIsNotNone(d["f5"], "f5 不应因缓存兜底而缺失")
            self.assertNotIn("f5", d["missing"])
            self.assertIn("缓存", d["f5"]["note"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
