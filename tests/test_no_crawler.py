#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全站禁爬回归测试：robots.txt、X-Robots-Tag、爬虫 UA 403、页面 meta。"""
import glob
import os
import sys
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.no_crawler import NOINDEX_TAG, ROBOTS_TXT, install_no_crawler, router  # noqa: E402


class TestNoCrawler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = FastAPI()
        install_no_crawler(app)
        app.include_router(router)

        @app.get("/app")
        def app_page():
            return {"ok": True}

        cls.client = TestClient(app)

    def test_robots_disallow_all(self):
        r = self.client.get("/robots.txt", headers={"User-Agent": "Googlebot/2.1"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("User-agent: *", r.text)
        self.assertIn("Disallow: /", r.text)
        self.assertIn(NOINDEX_TAG, r.headers.get("x-robots-tag", ""))

    def test_crawler_ua_blocked(self):
        for ua in ("Googlebot/2.1", "Baiduspider", "bingbot/2.0", "GPTBot/1.0",
                   "ClaudeBot/1.0", "Bytespider", "Scrapy/2.11", "python-requests/2.31"):
            with self.subTest(ua=ua):
                r = self.client.get("/app", headers={"User-Agent": ua})
                self.assertEqual(r.status_code, 403, ua)
                self.assertIn("x-robots-tag", r.headers)
                self.assertIn("noindex", r.headers["x-robots-tag"])

    def test_browser_ua_allowed_with_noindex_header(self):
        for ua in ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
                   "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 MicroMessenger/8.0"):
            with self.subTest(ua=ua):
                r = self.client.get("/app", headers={"User-Agent": ua})
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json()["ok"])
                self.assertIn("noindex", r.headers.get("x-robots-tag", ""))
                self.assertIn("nofollow", r.headers.get("x-robots-tag", ""))

    def test_all_pages_have_robots_meta(self):
        pages = ["index.src.html", "index.html", "backend/admin/index.html",
                 "定投策略回测对比报告.html"]
        pages += sorted(glob.glob(os.path.join(ROOT, "cards-src", "*.html")))
        pages += sorted(glob.glob(os.path.join(ROOT, "知识卡片", "*.html")))
        self.assertGreaterEqual(len(pages), 15)
        for p in pages:
            with self.subTest(page=p):
                html = open(p, encoding="utf-8").read()
                self.assertIn('<meta name="robots" content="noindex,nofollow', html)

    def test_static_robots_file(self):
        with open(os.path.join(ROOT, "robots.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), ROBOTS_TXT)


if __name__ == "__main__":
    unittest.main()
