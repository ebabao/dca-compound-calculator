#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市场情绪数据抓取脚本（供 GitHub Actions 定时调用）
====================================================
复用 server.py 的抓取与计算逻辑（fetch_symbol / build_one / META），
拉取 Yahoo Finance 的 ^VIX / ^VXN 十年日线，生成静态 JSON：data/sentiment.json。

输出格式与 /api/sentiment 完全一致：{"ok":true,"data":[...],"ts":"..."}
前端 fetchSentLive() 无需改动解析逻辑，只把请求地址指向该静态文件即可。

运行：
  pip install requests
  python3 scripts/fetch_sentiment.py

失败时：不写文件、不编造数值，退出码非 0，由 Actions 保留上一次的 JSON。
"""

import json
import os
import sys
from datetime import datetime, timezone

# 复用 server.py 的核心函数（不重写抓取/计算逻辑）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server import META, build_one  # noqa: E402

OUT = os.path.join(ROOT, "data", "sentiment.json")


def main():
    data = []
    for sym in META:  # ^VIX, ^VXN
        item = build_one(sym)
        data.append(item)
        print(f"[ok] {item['index']} = {item['value']}  ({item['date']})  {item['level']}")

    payload = {
        "ok": True,
        "data": data,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": "GitHub Actions 定时抓取 · Yahoo Finance（延迟约15分钟）",
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OUT)
    print(f"[done] wrote {OUT}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[error] 抓取失败，保留上次数据：{e}", file=sys.stderr)
        sys.exit(1)
