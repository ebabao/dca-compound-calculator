#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市场情绪数据源服务
==================
为「定投复利计算器」提供 VIX / VXN 恐慌指数的真实数据接口。

数据源：Yahoo Finance 公开 chart 接口（^VIX 标普500波动率 / ^VXN 纳指100波动率）
接口：
  GET /api/sentiment          —— 返回纳指100(VXN)与标普500(VIX)的情绪数据
  GET /api/sentiment?symbol=^VIX —— 只取单个指数
  GET /api/health             —— 健康检查（含缓存状态）

计算口径（全部基于 Yahoo 日线收盘序列）：
  - 当前值 = 最新一个交易日收盘
  - 较上一交易日 = 当前 - 上一交易日收盘，含点数与百分比
  - 十年分位 = 当前值在过去十年全部日线样本中的百分位（0-100，越高越"贵"/越慌）
  - 近1年分位 / 近3年分位 = 同理，取最近 252 / 756 个交易日样本
  - "比过去十年 X% 的时间都低" = 100 - 十年分位（当前值高于过去十年 X% 的时间）
  - 五档判定：按 VIX 绝对水平划分（数值越高越恐慌）
      0-15 极度乐观 / 15-20 偏乐观 / 20-25 正常 / 25-30 谨慎 / 30+ 恐慌

运行：
  pip install fastapi uvicorn requests
  uvicorn server:app --host 0.0.0.0 --port 8766
  或：python3 server.py

注意：本服务仅做数据转发与计算，不编造任何数值；上游不可用时返回 503 与明确错误，
前端应降级为手动配置，不得用假数据填充。
"""

import json
import math
import time
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import requests

app = FastAPI(title="市场情绪数据源", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],       # 本地小程序（file:// / localhost）跨域读取
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
CACHE_TTL = 15 * 60          # 15 分钟缓存（与"延迟约15分钟"口径一致）
HTTP_TIMEOUT = 20
MAX_RETRY = 2

# symbol -> 中文元信息
META = {
    "^VIX": {"key": "sp", "name": "标普500", "index": "VIX", "desc": "标普500期权反推的波动率，衡量未来30天预期波动。"},
    "^VXN": {"key": "nasdaq", "name": "纳指100", "index": "VXN", "desc": "纳斯达克100期权反推的波动率，衡量未来30天预期波动。"},
}
LEVELS = [
    (15, "极度乐观", "#7B8794", "市场情绪极度乐观，波动率处于历史低位，需警惕风险积累。"),
    (20, "偏乐观",   "#3E6E96", "情绪偏向乐观，市场对下行风险警惕不足。"),
    (25, "正常",     "#C8A45C", "波动率处于常态区间，市场情绪平稳。"),
    (30, "谨慎",     "#D98A5A", "开始有避险需求，市场对下行更敏感。"),
    (1e9, "恐慌",    "#D4553F", "市场高度紧张，避险情绪主导，波动剧烈。"),
]

_cache = {"data": None, "ts": 0, "error": None}


def level_of(v):
    for upper, name, color, note in LEVELS:
        if v < upper:
            return {"name": name, "color": color, "note": note}
    return {"name": "恐慌", "color": "#D4553F", "note": LEVELS[-1][3]}


def pct_rank(series, value):
    """当前值在样本中的百分位：低于/等于当前值的样本占比 *100。"""
    if not series:
        return None
    below = sum(1 for x in series if x <= value)
    return round(below / len(series) * 100, 1)


def fetch_symbol(symbol, range_="10y"):
    url = YAHOO.format(symbol=symbol.replace("^", "%5E"))
    params = {"range": range_, "interval": "1d"}
    last_err = None
    for attempt in range(MAX_RETRY + 1):
        try:
            resp = requests.get(url, params=params, headers=UA, timeout=HTTP_TIMEOUT)
            resp.raise_for_status()
            obj = resp.json()
            result = obj.get("chart", {}).get("result")
            if not result:
                raise ValueError("Yahoo 返回无 result")
            r = result[0]
            closes = [c for c in r.get("indicators", {}).get("quote", [{}])[0].get("close", []) if isinstance(c, (int, float))]
            ts = r.get("timestamp") or []
            if len(closes) < 2:
                raise ValueError("有效收盘样本不足")
            # 对齐时间戳与收盘（长度可能差 1，取尾部对齐）
            if len(ts) != len(closes):
                ts = ts[-len(closes):] if len(ts) > len(closes) else []
            return {"closes": closes, "ts": ts, "meta": r.get("meta", {})}
        except Exception as e:
            last_err = e
            if attempt < MAX_RETRY:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"{symbol} 拉取失败：{last_err}")


def build_one(symbol):
    raw = fetch_symbol(symbol, "10y")
    closes = raw["closes"]
    cur = closes[-1]
    prev = closes[-2]
    chg = round(cur - prev, 2)
    chg_pct = round(chg / prev * 100, 2) if prev else 0.0

    d10 = pct_rank(closes, cur)
    d3 = pct_rank(closes[-756:], cur)
    d1 = pct_rank(closes[-252:], cur)

    ts = raw["ts"]
    date_str = ""
    if ts:
        try:
            date_str = datetime.fromtimestamp(ts[-1], timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            pass
    if not date_str:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    info = META[symbol]
    lv = level_of(cur)
    return {
        "key": info["key"],
        "name": info["name"],
        "index": info["index"],
        "symbol": symbol,
        "value": round(cur, 2),
        "change": chg,
        "changePct": chg_pct,
        "date": date_str,
        "level": lv["name"],
        "color": lv["color"],
        "note": lv["note"],
        "percentile10y": d10,
        "percentile3y": d3,
        "percentile1y": d1,
        "lowerThan10y": round(100 - d10, 1) if d10 is not None else None,
        "samples": {"d10": len(closes), "d3": min(756, len(closes)), "d1": min(252, len(closes))},
        "source": "Yahoo Finance（延迟约 15 分钟）",
        "desc": info["desc"],
        "disclaimer": "反映市场情绪强弱，不预测指数涨跌；仅供参考，不构成投资建议。",
    }


def load_all(force=False):
    now = time.time()
    if not force and _cache["data"] and (now - _cache["ts"] < CACHE_TTL):
        return _cache["data"], None
    try:
        data = {sym: build_one(sym) for sym in META}
        _cache.update(data=data, ts=now, error=None)
        return data, None
    except Exception as e:
        _cache["error"] = str(e)
        return None, str(e)


@app.get("/api/health")
def health():
    age = round(time.time() - _cache["ts"]) if _cache["ts"] else None
    return {
        "ok": True,
        "cacheAgeSec": age,
        "cacheValid": bool(_cache["data"] and age is not None and age < CACHE_TTL),
        "lastError": _cache.get("error"),
    }


@app.get("/api/sentiment")
def sentiment(symbol: str = Query(default="", description="可选：^VIX 或 ^VXN；留空返回全部")):
    data, err = load_all()
    if err or not data:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "数据源暂不可用", "detail": err, "ts": datetime.now().isoformat()},
        )
    if symbol:
        hit = data.get(symbol)
        if not hit:
            return JSONResponse(status_code=404, content={"ok": False, "error": f"不支持的符号 {symbol}"})
        return {"ok": True, "data": [hit], "ts": datetime.now().isoformat()}
    return {"ok": True, "data": [data[s] for s in META], "ts": datetime.now().isoformat()}


@app.get("/api/refresh")
def refresh():
    """强制刷新缓存（手动触发）。"""
    data, err = load_all(force=True)
    if err or not data:
        return JSONResponse(status_code=503, content={"ok": False, "error": "数据源暂不可用", "detail": err})
    return {"ok": True, "data": [data[s] for s in META], "ts": datetime.now().isoformat()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8766)
