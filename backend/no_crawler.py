#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城全站禁爬：robots.txt + X-Robots-Tag + 爬虫 User-Agent 拦截。

三层防护各司其职：
  1. robots.txt（静态站与动态服务均提供）：Disallow: /，约束合规爬虫；
  2. 全响应 X-Robots-Tag：禁止索引/跟踪/快照/摘录，覆盖文件与 API；
  3. 动态服务对常见搜索、AI、SEO 与脚本抓取 UA 直接 403，阻止实际抓取。
静态托管（GitHub Pages）无法执行服务端逻辑，另由全部 HTML 页的 meta robots 兜底。
"""
import re

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

ROBOTS_TXT = "User-agent: *\nDisallow: /\n"
NOINDEX_TAG = "noindex, nofollow, noarchive, nosnippet, noimageindex, notranslate"

# 覆盖主流搜索引擎、AI 训练/检索、SEO 分析与通用脚本抓取工具；
# 不拦普通浏览器、微信/支付宝内置浏览器、以及 curl（运维健康检查使用）。
CRAWLER_PATTERN = re.compile(
    r"(?:"
    r"Baiduspider|Baidu\.com|Googlebot|Google-InspectionTool|bingbot|bingpreview|"
    r"Sogou|360Spider|YisouSpider|Bytespider|ToutiaoSpider|YandexBot|DuckDuckBot|"
    r"Applebot|facebookexternalhit|Twitterbot|Slackbot|Discordbot|WhatsApp|"
    r"PetalBot|AhrefsBot|SemrushBot|MJ12bot|DotBot|BLEXBot|DataForSeoBot|SerpstatBot|"
    r"GPTBot|OAI-SearchBot|ChatGPT-User|CCBot|ClaudeBot|anthropic-ai|PerplexityBot|"
    r"Amazonbot|meta-externalagent|Bytespider|"
    r"Scrapy|python-requests|go-http-client|libwww-perl|HTTrack|masscan|zgrab"
    r")",
    re.IGNORECASE,
)

router = APIRouter()


@router.get("/robots.txt", include_in_schema=False)
def robots_txt():
    return PlainTextResponse(
        ROBOTS_TXT,
        media_type="text/plain; charset=utf-8",
        headers={"X-Robots-Tag": NOINDEX_TAG, "Cache-Control": "no-cache"},
    )


def install_no_crawler(app):
    """注册禁爬中间件（应在 CORSMiddleware 之后添加，保证 403 也带 CORS 头）。"""
    @app.middleware("http")
    async def no_crawler_middleware(request: Request, call_next):
        ua = request.headers.get("user-agent", "")
        # robots.txt 须允许爬虫读取以获知全站禁止规则，其余路径一律拦截
        if request.url.path != "/robots.txt" and CRAWLER_PATTERN.search(ua):
            return Response(
                content="Forbidden: crawlers are not allowed\n",
                status_code=403,
                media_type="text/plain; charset=utf-8",
                headers={
                    "X-Robots-Tag": NOINDEX_TAG,
                    "Cache-Control": "no-store",
                    "Access-Control-Allow-Origin": "*",
                },
            )
        response = await call_next(request)
        response.headers["X-Robots-Tag"] = NOINDEX_TAG
        return response
