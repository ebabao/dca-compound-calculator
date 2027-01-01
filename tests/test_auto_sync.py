#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略数据自动同步守护单测：成功/失败记录、开关、线程触发与健康检查暴露。"""
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import auto_sync  # noqa: E402


class TestAutoSync(unittest.TestCase):
    def setUp(self):
        auto_sync._STOP.set()
        auto_sync.STATE.update({
            "running": False,
            "interval": auto_sync.DEFAULT_INTERVAL,
            "initial_delay": auto_sync.DEFAULT_DELAY,
            "runs": 0,
            "ok_runs": 0,
            "last_run": None,
            "last_ok": None,
            "last_error": None,
            "last_duration_sec": None,
        })

    def tearDown(self):
        auto_sync.stop_daemon()
        time.sleep(0.05)

    def test_status_fields(self):
        st = auto_sync.status()
        for k in ("running", "interval", "initial_delay", "runs", "ok_runs",
                  "last_run", "last_ok", "last_error", "last_duration_sec"):
            self.assertIn(k, st)

    def test_sync_once_success(self):
        fake = SimpleNamespace(returncode=0, stdout="同步完成: 6 策略", stderr="")
        with mock.patch.object(auto_sync.subprocess, "run", return_value=fake) as m:
            ok, err = auto_sync.sync_once()
        self.assertTrue(ok)
        self.assertIsNone(err)
        cmd = m.call_args[0][0]
        self.assertIn("fetch_strategies.py", cmd[-1])
        st = auto_sync.status()
        self.assertEqual(st["runs"], 1)
        self.assertEqual(st["ok_runs"], 1)
        self.assertTrue(st["last_ok"])
        self.assertIsNotNone(st["last_run"])
        self.assertIsInstance(st["last_duration_sec"], float)

    def test_sync_once_failure_keeps_error(self):
        fake = SimpleNamespace(returncode=1, stdout="", stderr="line1\n源 gv_nav 抓取失败: timeout")
        with mock.patch.object(auto_sync.subprocess, "run", return_value=fake):
            ok, err = auto_sync.sync_once()
        self.assertFalse(ok)
        self.assertIn("gv_nav", err)
        st = auto_sync.status()
        self.assertFalse(st["last_ok"])
        self.assertEqual(st["ok_runs"], 0)
        self.assertIn("gv_nav", st["last_error"])

    def test_sync_once_exception(self):
        with mock.patch.object(auto_sync.subprocess, "run", side_effect=TimeoutError("boom")):
            ok, err = auto_sync.sync_once()
        self.assertFalse(ok)
        self.assertIn("TimeoutError", err)

    def test_start_daemon_switch_off_and_test_guard(self):
        self.assertFalse(auto_sync.start_daemon(interval=0))
        # 单测进程默认不启动真实抓取
        with mock.patch.object(auto_sync, "_under_test", return_value=True):
            self.assertFalse(auto_sync.start_daemon(interval=60))

    def test_daemon_triggers_sync_and_stops(self):
        calls = []
        with mock.patch.object(auto_sync, "_under_test", return_value=False), \
             mock.patch.object(auto_sync, "sync_once", side_effect=lambda: calls.append(1) or (True, None)):
            self.assertTrue(auto_sync.start_daemon(interval=0.05, initial_delay=0))
            deadline = time.time() + 1.0
            while not calls and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(calls, "守护线程应在启动后执行同步")
            auto_sync.stop_daemon()
            deadline = time.time() + 1.0
            while auto_sync.status()["running"] and time.time() < deadline:
                time.sleep(0.02)
            self.assertFalse(auto_sync.status()["running"])

    def test_health_exposes_auto_sync(self):
        import server
        data = server.health()
        self.assertTrue(data["ok"])
        self.assertIn("autoSync", data)
        self.assertIn("interval", data["autoSync"])


if __name__ == "__main__":
    unittest.main()
