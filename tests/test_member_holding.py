#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会员持仓回归：接口数据非空 + 前端竞态回填逻辑不被回退。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.user_api import _load_member_items  # noqa: E402


class TestMemberHolding(unittest.TestCase):
    def test_member_items_have_private_holdings(self):
        items = _load_member_items()
        self.assertEqual(len(items), 6)
        for it in items:
            with self.subTest(strategy=it["id"]):
                self.assertTrue(it["holding"], "会员持仓不应为空")
                self.assertTrue(it["rebalance"], "会员调仓不应为空")
                first = it["holding"][0]
                self.assertTrue(first.get("name"))
                self.assertIsNotNone(first.get("weight"))

    def test_frontend_reapplies_member_data_after_strat_load(self):
        for name in ("index.src.html", "index.html"):
            with self.subTest(file=name):
                html = open(os.path.join(ROOT, name), encoding="utf-8").read()
                self.assertIn("function applyMemberPrivate()", html)
                # 渲染入口必须回填，避免策略数据晚到覆盖持仓
                self.assertGreaterEqual(html.count("applyMemberPrivate();"), 3)


if __name__ == "__main__":
    unittest.main()
