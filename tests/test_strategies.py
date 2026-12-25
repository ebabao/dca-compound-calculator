#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""聚合策略商城数据抓取健壮性测试（标准库 unittest + mock，无新依赖）"""
import json
import os
import sys
import unittest
from unittest import mock
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import fetch_strategies as fs  # noqa: E402


class TestStrategies(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.join(ROOT, "tests", ".tmp_strat_cache.json")
        self.orig_cache = fs.CACHE
        fs.CACHE = self.tmp
        if os.path.exists(self.tmp):
            os.remove(self.tmp)

    def tearDown(self):
        fs.CACHE = self.orig_cache
        if os.path.exists(self.tmp):
            os.remove(self.tmp)

    def test_num_no_fabrication(self):
        self.assertEqual(fs.num(None), None)
        self.assertEqual(fs.num("—"), None)
        self.assertEqual(fs.num("abc"), None)
        self.assertEqual(fs.num(12.34567), 12.3457)

    def test_sample_curve(self):
        dates = ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-04"]
        nav = [1.0, 1.1, 1.2, 1.5]
        c = fs.sample_curve(dates, nav, max_pts=2)
        self.assertTrue(len(c) >= 2)
        self.assertEqual(c[0]["v"], 0.0)
        self.assertEqual(c[-1]["v"], 50.0)

    def test_cache_write_and_fresh(self):
        fs.save_cache("srn", {"k": 1})
        with open(self.tmp, encoding="utf-8") as f:
            c = json.load(f)
        self.assertEqual(c["srn"]["k"], 1)
        self.assertTrue(fs.cache_fresh(c))
        c["ts"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        self.assertFalse(fs.cache_fresh(c))

    def test_cache_merge_no_overwrite(self):
        fs.save_cache("srn", {"k": 1})
        fs.save_cache("srnav", {"k": 2})
        with open(self.tmp, encoding="utf-8") as f:
            c = json.load(f)
        self.assertEqual(c["srn"]["k"], 1)
        self.assertEqual(c["srnav"]["k"], 2)

    def test_fetch_json_retry_then_fail(self):
        with mock.patch.object(fs.requests, "get", side_effect=RuntimeError("net down")), \
             mock.patch.object(fs.time, "sleep", lambda x: None):
            with self.assertRaises(RuntimeError):
                fs.fetch_json("https://example.invalid/x.json")

    def test_output_contract(self):
        with open(os.path.join(ROOT, "data", "strategies.json"), encoding="utf-8") as f:
            d = json.load(f)
        self.assertTrue(d["ok"])
        self.assertEqual(len(d["strategies"]), 2)
        ids = {s["id"] for s in d["strategies"]}
        self.assertEqual(ids, {"SRN-v142", "SRNAV-v10"})
        for s in d["strategies"]:
            self.assertIsNotNone(s["metrics"]["annual"])
            self.assertIsNotNone(s["metrics"]["maxDD"])
            self.assertIn("url", s)
            self.assertTrue(len(s["curve"]) >= 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
