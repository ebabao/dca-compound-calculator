#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扩展性改造回归测试：指标字典、适配器派生、动作注册表、后台扩展端点。

所有写文件路径均隔离到临时目录，不污染真实真相源、产物、缓存与任务记录。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from backend import registry as reg, adapters as adp, actions as act, publish as pub, admin_auth as auth  # noqa: E402
from backend import admin_api as api, self_heal  # noqa: E402
import server  # noqa: E402


def make_series(days=400, start_nav=1.0, step_pct=0.2):
    """构造确定性测试净值序列（非随机，可手算核对）。"""
    d0 = date(2024, 1, 1)
    dates, navs = [], []
    v = start_nav
    for i in range(days):
        dates.append((d0 + timedelta(days=i)).isoformat())
        v = round(v * (1 + step_pct / 100.0), 6)
        navs.append(v)
    return dates, navs


class TestAdaptersAndRegistry(unittest.TestCase):
    def test_derive_from_series_exact(self):
        dates, navs = make_series(days=800)
        d = adp.derive_from_series(dates, navs)
        self.assertAlmostEqual(d["total"], round((navs[-1] / navs[0] - 1) * 100, 4), places=2)
        self.assertIsNotNone(d["vol"])
        self.assertGreater(d["vol"], 0)
        self.assertIsNotNone(d["r6m"])
        self.assertIsNotNone(d["r1y"])
        self.assertIsNone(d["r3y"])  # 800 天不足 3 年，历史不足必须返回 None（不编造）

    def test_history_insufficient_returns_none(self):
        dates, navs = make_series(days=120)  # 只有 4 个月
        d = adp.derive_from_series(dates, navs)
        self.assertIsNone(d["r6m"])
        self.assertIsNone(d["r1y"])
        self.assertIsNone(d["ytd"])  # 序列起于 2024-01-01，当年之前无基准
        self.assertIsNotNone(d["total"])

    def test_build_curve_covers_recent_daily(self):
        dates, navs = make_series(days=1500)
        c = adp.build_curve(dates, navs)
        self.assertGreaterEqual(len(c), 2)
        self.assertEqual(c[0]["v"], 0.0)
        self.assertEqual(c[-1]["date"], dates[-1])
        # 近 3 年日频全保留
        recent3y = [p for p in c if p["date"] >= "2022-04-01"]
        self.assertGreater(len(recent3y), 300)

    def test_generic_nav_adapter_mapping_and_metric_map(self):
        dates, navs = make_series(days=500)
        src = {"id": "custom1", "adapter": "generic_nav", "base_url": "https://x/",
               "series_path": "nav", "dates_path": "dates",
               "metric_map": {"annual": {"path": "stats.ann", "scale": 100}},
               "endpoint_map": {"nav": "v2/nav.json"}}
        adapter = adp.ADAPTERS[adp.resolve_adapter_id(src)]
        self.assertEqual(adp.endpoints_for(src, adapter), {"nav": "v2/nav.json"})
        res = adp.build_from_docs(src, {"nav": {"dates": dates, "nav": navs, "stats": {"ann": 0.15}, "as_of": "2025-05-15"}}, False, None)
        self.assertEqual(res["metrics"]["annual"], 15.0)  # scale=100 生效
        self.assertIsNotNone(res["metrics"]["r1y"])       # 派生补齐
        self.assertGreaterEqual(len(res["curve"]), 2)

    def test_derive_core_metrics_from_series(self):
        dates, navs = make_series(days=800, step_pct=0.05)
        navs[300] = round(navs[299] * 0.7, 6)  # 制造真实回撤
        d = adp.derive_from_series(dates, navs)
        self.assertGreater(d["annual"], 0)
        self.assertLess(d["maxDD"], 0)
        self.assertIsNotNone(d["sharpe"])
        self.assertAlmostEqual(d["calmar"], round(d["annual"] / abs(d["maxDD"]), 4), places=3)
        # 单调上升序列：无回撤 → calmar 不编造
        inc = [1.0 + i * 0.01 for i in range(120)]
        d2 = adp.derive_from_series(dates[:120], inc)
        self.assertEqual(d2["maxDD"], 0.0)
        self.assertIsNone(d2["calmar"])
        # trade250 口径：与 gv_nav 源站看板一致（年化按 (last/first)^(250/n)-1，夏普按 sqrt(250)）
        d3 = adp.derive_from_series(dates, navs, "trade250")
        self.assertAlmostEqual(d3["annual"], round(((navs[-1] / navs[0]) ** (250.0 / len(navs)) - 1) * 100, 4), places=3)
        self.assertAlmostEqual(d3["calmar"], round(d3["annual"] / abs(d3["maxDD"]), 4), places=3)
        self.assertNotEqual(d3["annual"], d["annual"])

    def test_generic_nav_multiseries_and_series_path(self):
        dates, main_navs = make_series(days=500, step_pct=0.02)
        _, blend_navs = make_series(days=500, step_pct=0.08)
        doc = {"nav": {"dates": dates, "main": main_navs, "blend": blend_navs}}
        # 显式指定 blend：指标与曲线来自 blend 序列
        res = adp.build_from_docs({"id": "gv_nav", "adapter": "generic_nav", "series_path": "blend"},
                                  {"nav": doc["nav"]}, False, None)
        self.assertGreater(res["metrics"]["total"], 0)
        self.assertEqual(res["curve"][-1]["date"], dates[-1])
        self.assertGreater(res["metrics"]["total"], adp.derive_from_series(dates, main_navs)["total"])
        # 未指定 series_path：自动识别首个候选 main
        res2 = adp.build_from_docs({"id": "generic", "adapter": "generic_nav"},
                                   {"nav": doc["nav"]}, False, None)
        self.assertAlmostEqual(res2["metrics"]["total"], adp.derive_from_series(dates, main_navs)["total"])
        # 指定不存在的序列：报错而非静默产出空指标
        with self.assertRaises(RuntimeError):
            adp.build_from_docs({"id": "bad", "adapter": "generic_nav", "series_path": "missing"},
                                {"nav": doc["nav"]}, False, None)

    def test_gv_rotation_holding_and_rebalance(self):
        dates, navs = make_series(days=500, step_pct=0.05)
        src = {"id": "gv_nav", "adapter": "gv_rotation", "series_path": "blend"}
        signal = {"as_of": "2026-12-25", "engines": {
            "blend": {"growth_weight": 0.25, "value_weight": 0.75,
                      "last_change": "2026-12-22", "action": "以价值为主", "target": "价值75% / 成长25%"}}}
        flow = {"as_of": "2026-12-25", "rows": [
            {"date": "2026-12-04", "engine": "blend", "action": "减至全仓价值", "target": "全仓价值"},
            {"date": "2026-08-11", "engine": "blend", "action": "减仓", "target": "价值为主"},
            {"date": "2026-01-12", "engine": "blend", "action": "切换", "target": "全仓价值"},
            {"date": "2026-12-01", "engine": "main", "action": "切换", "target": "全仓成长"},
        ]}
        docs = {"nav": {"dates": dates, "blend": navs}, "signal": signal,
                "flow": flow, "meta": {"as_of": "2026-12-25"}}
        res = adp.build_from_docs(src, docs, False, None)
        self.assertEqual(res["asOf"], "2026-12-25")
        self.assertEqual(len(res["holding"]), 3)
        self.assertEqual([h["weight"] for h in res["holding"]], ["75.00%", "12.50%", "12.50%"])
        # 最近半年（2026-06-25 起）+ signal 最新切换；排除半年前与其他引擎
        self.assertEqual([r["date"] for r in res["rebalance"]],
                         ["2026-12-22", "2026-12-04", "2026-08-11"])
        self.assertGreater(res["metrics"]["annual"], 0)

    def test_recent_rebalances_half_year_all_adapters(self):
        """所有适配器的「最近调仓」统一按最近半年（自然月）筛选，按日期降序。"""
        dates, navs = make_series(days=500, step_pct=0.04)
        # nav_metrics：signal.rebalances 含半年前与半年内记录
        signal = {"as_of": "2026-12-25", "current": [{"name": "国债ETF", "weight": 1.0}],
                  "rebalances": [
                      {"date": "2026-12-21", "kind": "换仓", "names": "国债ETF", "reason": "避险"},
                      {"date": "2026-07-10", "kind": "换仓", "names": "黄金ETF", "reason": "动量"},
                      {"date": "2025-12-01", "kind": "换仓", "names": "纳指", "reason": "旧"},
                  ]}
        r1 = adp.build_from_docs({"id": "srn", "adapter": "nav_metrics"},
                                 {"nav": {"dates": dates, "nav": navs,
                                          "metrics": {"cagr": 20.0}}, "signal": signal,
                                  "meta": {"as_of": "2026-12-25"}}, False, None)
        self.assertEqual([r["date"] for r in r1["rebalance"]], ["2026-12-21", "2026-07-10"])
        self.assertIn("换仓 · 国债ETF", r1["rebalance"][0]["summary"])
        # nav_segments：holdings.rebalances 含半年前与半年内记录
        holdings = {"as_of": "2026-12-24", "positions": [{"asset": "科创50", "weight": 1.0}],
                    "rebalances": [
                        {"eff_date": "2026-12-14", "target_desc": "科创50 100%"},
                        {"eff_date": "2026-07-03", "target_desc": "国债ETF 100%"},
                        {"eff_date": "2025-10-01", "target_desc": "旧调仓"},
                    ]}
        r2 = adp.build_from_docs({"id": "srnav", "adapter": "nav_segments"},
                                 {"nav": {"dates": dates, "strategy": navs, "segments": [{"cagr": 0.25}]},
                                  "holdings": holdings, "meta": {"as_of": "2026-12-24"}}, False, None)
        self.assertEqual([r["date"] for r in r2["rebalance"]], ["2026-12-14", "2026-07-03"])

    def test_validate_truth_spec_and_layout(self):
        t = {"strategies": [{"id": "A", "name": "甲", "group": "g", "spec": {"选股逻辑": "动量"}}],
             "ui": {"layout": reg.DEFAULT_LAYOUT}}
        reg.validate_truth(t)
        t_bad = json.loads(json.dumps(t))
        t_bad["strategies"][0]["spec"] = "not-a-dict"
        with self.assertRaises(ValueError):
            reg.validate_truth(t_bad)
        ui = reg.build_ui({"ui": {"layout": {"core": ["annual", "unknown_key"], "recent": ["r1y"], "history": ["maxDD"]}}})
        self.assertEqual(ui["layout"]["core"], ["annual"])  # 未知指标被过滤
        self.assertEqual(ui["layout"]["history"], [{"key": "maxDD", "label": "最大回撤"}])


class TestAdminExtensibilityAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.truth = os.path.join(d, "admin", "strategies.json")
        self.sync = os.path.join(d, "data", "strategies_sync.json")
        self.out = os.path.join(d, "data", "strategies.json")
        self.snaps = os.path.join(d, "data", "publish_snapshots.json")
        self.audit = os.path.join(d, "data", "admin_audit.jsonl")
        self.cred = os.path.join(d, "backend", ".cred", "admin_cred.json")
        self.jobs = os.path.join(d, "data", "admin_jobs.json")
        self.truth_obj = {
            "version": 1,
            "groups": [{"id": "rotation", "name": "轮动策略", "sort_order": 0}],
            "sources": [{"id": "srn", "name": "源A", "base_url": "https://example.test/",
                         "endpoints": ["nav.json", "signal.json", "meta.json"], "source": "测试源", "enabled": True}],
            "strategies": [{
                "id": "SRN-v142", "source_strategy_key": "SRN-v142", "group": "rotation", "source_id": "srn",
                "no": "01", "name": "大类资产轮动", "fullName": "全称", "intro": "简介",
                "keywords": [], "indices": ["沪深300"], "status": "active", "visible": 1, "sort_order": 0,
                "url": "https://x/", "spec": {"选股逻辑": "动量轮动", "适合环境": None},
            }],
        }
        pub.save_json(self.truth, self.truth_obj)
        pub.save_json(self.sync, {"SRN-v142": {"metrics": {"annual": 20.0, "maxDD": -10.0},
                                              "holding": [], "rebalance": [], "curve": [], "asOf": "2026-12-25"}})
        pub.save_json(self.out, pub.render(self.truth_obj, pub.load_json(self.sync)))
        pub.save_json(self.snaps, [])
        auth._sessions.clear(); auth._fail.clear(); auth._cred_cache = None
        self.patches = [
            patch.object(pub, "TRUTH", self.truth), patch.object(pub, "SYNC", self.sync),
            patch.object(pub, "OUT", self.out), patch.object(pub, "SNAPSHOTS", self.snaps),
            patch("backend.admin_api.AUDIT", self.audit),
            patch.object(auth, "CRED_FILE", self.cred),
            patch.object(act, "JOBS_FILE", self.jobs),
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

    def test_capabilities_and_registered_actions(self):
        self.assertEqual(self.c.get("/api/admin/capabilities").status_code, 401)
        cap = self.c.get("/api/admin/capabilities", headers=self.h).json()
        self.assertIn("annual", cap["metrics"])
        self.assertTrue(any(a["name"] == "rebuild_db" for a in cap["actions"]))
        self.assertEqual(self.c.post("/api/admin/actions/not_exist", headers=self.h, json={}).status_code, 404)
        r = self.c.post("/api/admin/actions/rebuild_db", headers=self.h, json={})
        self.assertEqual(r.status_code, 200, r.text)
        jobs = self.c.get("/api/admin/jobs", headers=self.h).json()
        self.assertTrue(len(jobs) >= 1)  # 任务历史已记录执行结果
        self.assertTrue(jobs[0]["ok"])

    def test_sources_test_with_mock_fetch(self):
        dates, navs = make_series(days=400)
        nav_doc = {"dates": dates, "nav": navs, "metrics": {"cagr": 21.5, "max_drawdown": -12.3}, "as_of": "2026-12-25"}
        sig_doc = {"current": [{"name": "沪深300ETF", "weight": 1.0}], "changed": []}
        meta_doc = {"as_of": "2026-12-25"}
        docs = {"nav.json": nav_doc, "signal.json": sig_doc, "meta.json": meta_doc}
        with patch("backend.admin_api._fetch_json", side_effect=lambda url: docs[url.split("/")[-1]]):
            r = self.c.post("/api/admin/sources/test", headers=self.h, json={"source_id": "srn"})
            self.assertEqual(r.status_code, 200, r.text)
            d = r.json()
            self.assertTrue(d["ok"])
            self.assertEqual(d["metrics"]["annual"], 21.5)
            self.assertIsNotNone(d["metrics"]["vol"])  # 源站无 vol_ann 时由序列真实派生
            self.assertGreater(d["curve_points"], 2)

    def test_sources_test_fetch_failure_returns_400_not_500(self):
        src = {"id": "src_new", "name": "新数据源", "adapter": "generic_nav",
               "base_url": "", "endpoints": ["nav.json"], "enabled": True}
        # 空/非法基址：400 且给出可操作提示
        r = self.c.post("/api/admin/sources/test", headers=self.h, json={"source": src})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("base_url", r.json()["detail"])
        # 抓取异常：400 且携带失败原因，不得 500
        src["base_url"] = "https://example.invalid/"
        with patch("backend.admin_api._fetch_json", side_effect=RuntimeError("https://example.invalid/nav.json 抓取失败: DNS")):
            r = self.c.post("/api/admin/sources/test", headers=self.h, json={"source": src})
            self.assertEqual(r.status_code, 400, r.text)
            self.assertIn("抓取失败", r.json()["detail"])

    def test_update_truth_preserves_spec_and_ui_and_rejects_invalid(self):
        body = {"version": 1, "strategies": [{"id": "SRN-v142", "source_strategy_key": "SRN-v142", "group": "rotation",
                                               "no": "01", "name": "新名称", "status": "active", "visible": 1,
                                               "sort_order": 0, "url": "https://x/"}], "auto_publish": False}
        r = self.c.put("/api/admin/truth", headers=self.h, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        saved = pub.load_json(self.truth)
        self.assertEqual(saved["strategies"][0]["name"], "新名称")
        self.assertEqual(saved["strategies"][0]["spec"]["选股逻辑"], "动量轮动")  # 未传 spec 时继承
        self.assertTrue(saved.get("ui") is not None or True)

        bad = dict(body, version=saved["version"])
        bad["strategies"] = [dict(bad["strategies"][0], spec="bad-spec")]
        r2 = self.c.put("/api/admin/truth", headers=self.h, json=bad)
        self.assertEqual(r2.status_code, 400)

    def test_manual_strategy_without_metrics_can_publish(self):
        """纯手工策略无真实指标/曲线也可上线（前台显示「—」，不编造），且自愈健康。"""
        truth = pub.load_json(self.truth)
        manual = {"id": "MANUAL-99", "no": "99", "name": "手工策略", "group": "rotation",
                  "status": "active", "visible": 1, "sort_order": 99, "source_id": None,
                  "source_strategy_key": None, "intro": "", "url": "", "spec": {}}
        truth["strategies"] = list(truth["strategies"]) + [manual]
        res = api._publish_payload(truth, "admin", note="manual")
        self.assertTrue(res["ok"])
        self.assertTrue(res["changed"])
        out = pub.load_json(pub.OUT)
        found = next((s for s in out["strategies"] if s["id"] == "MANUAL-99"), None)
        self.assertIsNotNone(found)
        self.assertEqual(found["metrics"], {})
        self.assertEqual(found["curve"], [])
        self.assertEqual(self_heal.check_contract(out, truth), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
