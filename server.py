#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市场情绪数据源服务
==================
为「定投复利计算器」提供 VIX / VXN 恐慌指数的真实数据接口，
以及「五维定投情绪仪表盘」的五因子真实数据（复刻参考图日报结构）。

数据源：Yahoo Finance 公开 chart 接口（^VIX/^VXN/^NDX/^SPX/^TNX）、
        CNN Fear & Greed、Finviz（%above 200DMA 市场宽度）、Wind MCP 校准 PE 锚点。
接口：
  GET /api/sentiment          —— 返回纳指100(VXN)与标普500(VIX)的情绪数据
  GET /api/sentiment?symbol=^VIX —— 只取单个指数
  GET /api/dashboard          —— 实时构建五因子仪表盘数据（本地调试）
  GET /api/health             —— 健康检查（含缓存状态）
  GET /api/refresh            —— 强制刷新情绪缓存

计算口径（全部基于真实数据，绝不编造）：
  - 情绪：当前值 = 最新交易日收盘；分位 = 当前值在过去 N 年日线样本中的百分位。
  - 仪表盘：五因子 PE(35%) / DD(20%) / VIX-VXN(15%) / FGI(15%) / MB(15%)，
    每因子输出 0–100 分、完整分档区间表与当前档；综合评分按五因子加权，
    缺失因子剔除后重归一化；倍数用分段线性连续插值。

运行：
  pip install fastapi uvicorn requests
  uvicorn server:app --host 0.0.0.0 --port 8766
  或：python3 server.py

注意：本服务仅做数据转发与计算，不编造任何数值；上游不可用时返回 503 与明确错误，
前端应降级为手动配置，不得用假数据填充。
"""

import json
import math
import os
import re
import time
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
import requests

# 后台推送用的 GitHub 令牌：优先环境变量，其次本地凭据文件（不入 Git、不对外暴露）
if not os.environ.get("STRAT_ADMIN_GIT_TOKEN", "").strip():
    _git_tok = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend", ".cred", "git_token")
    if os.path.isfile(_git_tok):
        try:
            _v = open(_git_tok, encoding="utf-8").read().strip()
            if _v:
                os.environ["STRAT_ADMIN_GIT_TOKEN"] = _v
        except OSError:
            pass

app = FastAPI(title="市场情绪数据源", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],       # 本地小程序（file:// / localhost）跨域读取
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# 策略商城全站禁爬：全响应 X-Robots-Tag + 爬虫 UA 403 + /robots.txt
from backend.no_crawler import install_no_crawler, router as no_crawler_router  # noqa: E402
install_no_crawler(app)
app.include_router(no_crawler_router)

# 策略数据自动同步守护（启动后延迟首次同步，之后定时刷新本地数据）
from backend import auto_sync as _auto_sync  # noqa: E402

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
CACHE_TTL = 15 * 60          # 15 分钟缓存（与"延迟约15分钟"口径一致）
HTTP_TIMEOUT = 20
MAX_RETRY = 2

# symbol -> 中文元信息
META = {
    "^VIX": {"key": "sp", "name": "标普500", "index": "VIX"},
    "^VXN": {"key": "nasdaq", "name": "纳指100", "index": "VXN"},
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
        "autoSync": _auto_sync.status(),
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


# ==============================================================================
# 五维定投情绪仪表盘（复刻参考图：PE / DD / VIX-VXN / FGI / MB 五因子）
# ------------------------------------------------------------------------------
# 复刻参考图「纳斯达克100 / 标普500 · 五维定投情绪仪表盘日报」的信息结构与分档，
# 权重对齐参考图：估值利率锚 35% / 趋势回顾 DD 20% / 波动率 15% / 市场情绪 FGI 15% / 市场广度 MB 15%。
# 每因子输出 0–100 分 + 完整分档区间表（含当前档），综合评分按五因子加权，
# 缺失因子剔除后对存在因子重归一化；倍数用分段线性连续插值，绝不编造。
# 数据策略（混合）：PE 用 Wind MCP 校准锚点（慢变量）；指数K线/波动率/UST10Y 用 Yahoo；
# FGI 用 CNN 公开接口；MB 用 Finviz 真实 %above 200DMA。
# ==============================================================================

PE_ANCHOR = {"nasdaq": 24.25, "sp": 21.46}          # Wind MCP get_index_fundamentals 校准
PE_ANCHOR_NOTE = "PE(TTM) 为 Wind MCP 校准锚点（2026-12-17），慢变量"
UST10Y_ANCHOR = 4.99                                # Wind EDB G0000891；^TNX 实测同量级
IDX_SYMBOL = {"nasdaq": "^NDX", "sp": "^SPX"}
VOL_SYMBOL = {"nasdaq": "^VXN", "sp": "^VIX"}
IDX_META = {
    "nasdaq": {"name": "纳斯达克100", "ticker": "QQQM / NDX", "mbIndex": "$$NDTH"},
    "sp":     {"name": "标普500",     "ticker": "VOO / SPX",  "mbIndex": "$$S5TH"},
}
FGI_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
# Finviz 反爬较严：多 UA 轮换 + 重试 + 落盘缓存兜底（见 fetch_breadth）
FINVIZ_UAS = [
    {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"},
    {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36"},
    {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"},
]
FINVIZ_UA = FINVIZ_UAS[0]                            # 兼容旧引用
FINVIZ_SCREENER = "https://finviz.com/screener.ashx?v=111&f={f}"
# 市场宽度落盘缓存：GitHub Actions 每次全新环境，进程内缓存无效，必须落盘跨运行复用
BREADTH_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "breadth_cache.json")
BREADTH_CACHE_MAX_AGE_DAYS = 7                       # 缓存超过 7 天视为失效，宁剔除不用陈旧值

# 五因子基准权重（复刻参考图，合计 100%）
W_FIVE = {"f1": 0.35, "f2": 0.20, "f3": 0.15, "f4": 0.15, "f5": 0.15}

# 综合评分档位（复刻参考图语义：分越高越恐慌/越该加仓）
DASH_BANDS = [
    (80,  "恐慌重仓区", "#D4553F", "市场极度恐慌，重仓买入，积累廉价筹码"),
    (65,  "恐慌加仓区", "#D98A5A", "市场恐慌，加大定投，积累廉价筹码"),
    (50,  "积极加仓区", "#D9A54C", "情绪偏冷，积极加仓，稳步增持"),
    (35,  "中性均衡区", "#C8A45C", "情绪中性，按基准定投、均衡配置"),
    (20,  "谨慎减仓区", "#5C7C93", "情绪偏热，减少定投、保留弹药"),
    (-1e9,"过热止盈区", "#3E6FB0", "市场过热，暂停新增、分批止盈兑现"),
]
# 分段线性连续倍数（贴合参考图：65→1.5x，80→2x，越高越加）
MULT_POINTS = [(10, 0.3), (25, 0.5), (40, 1.0), (55, 1.3), (65, 1.5),
               (80, 2.0), (90, 2.5), (100, 3.0)]
FORMULA = "综合评分 = 估值利率锚(35%) + 趋势回顾DD(20%) + 情绪指数(15%) + 恐惧指数FGI(15%) + 市场广度MB(15%)"
MA_CLAMP = "均线距离：站上200D SMA且综合分<35时，信号下限锁定0.8x"

# 分档区间表：完全复刻参考图。每项 {range,name,action,tone,lo,hi}
#   tone: buy(深加仓) / add(加仓) / hold(正常) / cut(减量) / stop(暂停)
#   lo/hi: 判定当前值落入哪档的区间（lo <= value < hi）；仅服务端用，不展示。
#   DD 展示顺序为"高位→深坑"（value 由高到低），其余因子为 value 由低到高。
_B = lambda rng, name, action, tone, lo, hi: {"range": rng, "name": name, "action": action,
                                              "tone": tone, "lo": lo, "hi": hi}
BANDS = {
    "nasdaq": {
        "f1": [  # PE 市盈率(TTM) — 纳指阈值
            _B("< 20",   "显著低估", "加倍 2.0x",   "buy",  -1e9, 20),
            _B("20~28",  "合理偏低", "正常 1.0x",   "hold", 20, 28),
            _B("28~35",  "合理偏高", "正常 1.0x",   "hold", 28, 35),
            _B("35~40",  "高估/警惕","减量 0.5x",   "cut",  35, 40),
            _B("> 40",   "极度泡沫", "暂停定投",     "stop", 40, 1e9),
        ],
        "f2": [  # DD 历史高点回撤 — 纳指阈值（展示：高位→深坑）
            _B("0 ~ -5%",     "高位缓势",      "正常 1.0x", "hold", -5, 1e9),
            _B("-5% ~ -10%",  "常规回调",      "正常 1.0x", "hold", -10, -5),
            _B("-10% ~ -20%", "深度回调·黄金区","加仓 2.0x", "buy",  -20, -10),
            _B("-20% ~ -30%", "熊市深坑",      "重仓 3.0x", "buy",  -30, -20),
            _B("≤ -30%",      "极端坑",        "满仓 3.0x", "buy",  -1e9, -30),
        ],
        "f3": [  # VXN 恐慌指数 — 纳指阈值
            _B("< 15",  "低波动·警惕泡沫", "减量 0.5x", "cut",  -1e9, 15),
            _B("15~20", "偏低波动",        "正常 1.0x", "hold", 15, 20),
            _B("20~25", "正常波动",        "正常 1.0x", "hold", 20, 25),
            _B("25~30", "恐慌上升",        "加仓 1.5x", "add",  25, 30),
            _B("30~35", "高恐慌",          "加仓 2.0x", "buy",  30, 35),
            _B("≥ 35",  "极端恐慌",        "重仓 2.0x", "buy",  35, 1e9),
        ],
        "f5": [  # MB 市场广度 — 纳指阈值
            _B("< 25%",   "极端冰点", "重仓 2.0x", "buy",  -1e9, 25),
            _B("25%~45%", "广度走弱", "加仓 1.5x", "add",  25, 45),
            _B("45%~65%", "健康均衡", "正常 1.0x", "hold", 45, 65),
            _B("65%~80%", "强势扩散", "正常 1.0x", "hold", 65, 80),
            _B("> 80%",   "广度过热", "减量 0.5x", "cut",  80, 1e9),
        ],
    },
    "sp": {
        "f1": [  # PE 市盈率(TTM) — 标普阈值
            _B("< 17",  "显著低估", "加仓 2.0x",   "buy",  -1e9, 17),
            _B("17~22", "合理低估", "加仓 1.5x",   "add",  17, 22),
            _B("22~26", "合理中枢", "正常 1.0x",   "hold", 22, 26),
            _B("26~30", "偏高/警惕","减量 0.5x",   "cut",  26, 30),
            _B("> 30",  "极度泡沫", "暂停定投",     "stop", 30, 1e9),
        ],
        "f2": [  # DD 历史高点回撤 — 标普阈值（展示：高位→深坑）
            _B("0 ~ -3%",    "高位缓势",   "正常 1.0x", "hold", -3, 1e9),
            _B("-3% ~ -8%",  "常规回调",   "正常 1.0x", "hold", -8, -3),
            _B("-8% ~ -15%", "技术性回调区","加仓 1.5x", "add",  -15, -8),
            _B("-15% ~ -22%","深度回调",   "加仓 2.0x", "buy",  -22, -15),
            _B("≤ -22%",     "熊市坑",     "重仓 2.5x", "buy",  -1e9, -22),
        ],
        "f3": [  # VIX 恐慌指数 — 标普阈值
            _B("< 13",  "低波动·警惕泡沫", "减量 0.5x", "cut",  -1e9, 13),
            _B("13~17", "偏低波动",        "正常 1.0x", "hold", 13, 17),
            _B("17~21", "正常波动",        "正常 1.0x", "hold", 17, 21),
            _B("21~26", "恐慌上升",        "加仓 1.5x", "add",  21, 26),
            _B("26~32", "高恐慌",          "加仓 2.0x", "buy",  26, 32),
            _B("≥ 32",  "极端恐慌",        "重仓 2.0x", "buy",  32, 1e9),
        ],
        "f5": [  # MB 市场广度 — 标普阈值
            _B("< 30%",   "极端冰点", "重仓 2.0x", "buy",  -1e9, 30),
            _B("30%~50%", "广度走弱", "加仓 1.5x", "add",  30, 50),
            _B("50%~70%", "健康均衡", "正常 1.0x", "hold", 50, 70),
            _B("70%~85%", "强势扩散", "正常 1.0x", "hold", 70, 85),
            _B("> 85%",   "广度过热", "减量 0.5x", "cut",  85, 1e9),
        ],
    },
}
# FGI 分档（两指数相同）
BANDS_FGI = [
    _B("0~25",   "极度恐惧", "加仓 2.0x", "buy",  -1e9, 25),
    _B("25~40",  "恐惧",     "加仓 1.5x", "add",  25, 40),
    _B("40~55",  "中性",     "正常 1.0x", "hold", 40, 55),
    _B("55~75",  "贪婪",     "减量 0.5x", "cut",  55, 75),
    _B("75~100", "极度贪婪", "暂停定投",   "stop", 75, 1e9),
]

# score 映射锚点：[(value, score), ...]，按 value 升序；越高分=越该加仓。
# 通过分段线性插值把真实 value 映射到 0–100，方向与分档动作一致。
SCORE_ANCHORS = {
    "nasdaq": {
        "f1": [(15, 95), (20, 82), (28, 52), (35, 30), (40, 15), (50, 3)],
        "f2": [(-30, 99), (-20, 93), (-16, 86), (-10, 66), (-5, 40), (0, 22)],
        "f3": [(10, 5), (15, 15), (20, 32), (25, 50), (30, 72), (35, 88), (45, 98)],
        "f5": [(0, 98), (25, 86), (45, 66), (65, 46), (80, 28), (100, 8)],
    },
    "sp": {
        "f1": [(12, 95), (17, 82), (22, 55), (26, 38), (30, 18), (42, 3)],
        "f2": [(-22, 97), (-15, 88), (-11, 76), (-8, 66), (-3, 40), (0, 22)],
        "f3": [(10, 5), (13, 15), (17, 32), (21, 50), (26, 72), (32, 88), (45, 98)],
        "f5": [(0, 98), (25, 86), (45, 66), (65, 46), (80, 28), (100, 8)],
    },
}
SCORE_ANCHORS_FGI = [(0, 98), (25, 82), (40, 62), (55, 45), (75, 25), (100, 6)]


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def score_from(value, anchors):
    """按锚点分段线性插值，把真实 value 映射为 0–100 分（越高越该加仓）。"""
    if value is None:
        return None
    if value <= anchors[0][0]:
        return round(anchors[0][1], 2)
    for i in range(len(anchors) - 1):
        x0, y0 = anchors[i]
        x1, y1 = anchors[i + 1]
        if value <= x1:
            if x1 == x0:
                return round(y1, 2)
            return round(y0 + (y1 - y0) * (value - x0) / (x1 - x0), 2)
    return round(anchors[-1][1], 2)


def active_of(value, bands):
    """返回当前值落入分档表的索引；未命中返回 None。"""
    if value is None:
        return None
    for i, b in enumerate(bands):
        if b["lo"] <= value < b["hi"]:
            return i
    return None


def dash_band(score):
    for lo, name, color, action in DASH_BANDS:
        if score >= lo:
            return {"name": name, "color": color, "action": action}
    return {"name": DASH_BANDS[-1][1], "color": DASH_BANDS[-1][2], "action": DASH_BANDS[-1][3]}


def multiplier_of(score):
    """分段线性连续插值，禁止阶梯跳变。"""
    s = clamp(score, MULT_POINTS[0][0], MULT_POINTS[-1][0])
    for i in range(len(MULT_POINTS) - 1):
        x0, y0 = MULT_POINTS[i]
        x1, y1 = MULT_POINTS[i + 1]
        if s <= x1:
            if x1 == x0:
                return round(y1, 2)
            return round(y0 + (y1 - y0) * (s - x0) / (x1 - x0), 2)
    return round(MULT_POINTS[-1][1], 2)


_fgi_cache = {"value": None, "ts": 0}


def fetch_fgi():
    """CNN 恐惧贪婪指数。失败返回 None，不编造；重试上限 MAX_RETRY 次。"""
    now = time.time()
    if _fgi_cache["value"] is not None and now - _fgi_cache["ts"] < 3600:
        return _fgi_cache["value"]
    for attempt in range(MAX_RETRY + 1):
        try:
            r = requests.get(FGI_URL, headers=UA, timeout=12)
            r.raise_for_status()
            score = r.json().get("fear_and_greed", {}).get("score")
            v = round(float(score), 2) if score is not None else None
            if v is not None:
                _fgi_cache.update(value=v, ts=now)
                return v
        except Exception:
            pass
        if attempt < MAX_RETRY:
            time.sleep(0.8 * (attempt + 1))
    return _fgi_cache["value"]


def _load_breadth_cache():
    """读取落盘缓存；超过 MAX_AGE_DAYS 视为失效返回 None。绝不编造，只认真实抓过的值。"""
    try:
        with open(BREADTH_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        vals = {k: c.get(k) for k in ("nasdaq", "sp")}
        if not all(isinstance(v, (int, float)) for v in vals.values()):
            return None
        ts = datetime.fromisoformat(c["ts"])
        if datetime.now(timezone.utc) - ts > timedelta(days=BREADTH_CACHE_MAX_AGE_DAYS):
            return None
        vals.update(date=c.get("date", ""), ts=c.get("ts", ""), cached=True)
        return vals
    except Exception:
        return None


def _save_breadth_cache(vals):
    """抓取成功后原子写入落盘缓存，供后续 Actions 失败时兜底。"""
    try:
        os.makedirs(os.path.dirname(BREADTH_CACHE), exist_ok=True)
        payload = {
            "nasdaq": vals["nasdaq"], "sp": vals["sp"],
            "date": vals["date"], "ts": datetime.now(timezone.utc).isoformat(),
        }
        tmp = BREADTH_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, BREADTH_CACHE)
    except Exception:
        pass


def fetch_breadth():
    """Finviz 真实 %above 200DMA 市场宽度。

    健壮性：每个 UA 轮换重试，任一指数抓取失败即整体回退落盘缓存（真实历史值，
    带 date/cached 标记，绝不编造）；缓存超过 7 天或不可用才返回 None（剔除）。
    返回 {nasdaq, sp, date, cached} 或 None。
    """
    def cnt(f, ua, timeout):
        r = requests.get(FINVIZ_SCREENER.format(f=f), headers=ua, timeout=timeout)
        r.raise_for_status()
        m = re.search(r"#1 / ([0-9,]+) Total", r.text)
        return int(m.group(1).replace(",", "")) if m else None

    out = {}
    for ua in FINVIZ_UAS:                       # 多 UA 轮换，绕过偶发反爬
        out = {}
        try:
            for key, idx in (("nasdaq", "idx_ndx"), ("sp", "idx_sp500")):
                tot = cnt(idx, ua, 12)
                above = cnt(idx + ",ta_sma200_pa", ua, 12)
                if tot and above is not None and above <= tot:
                    out[key] = round(above / tot * 100, 2)
            if len(out) == 2:                   # 两个指数都成功才算本次抓取成功
                out["date"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                out["cached"] = False
                _save_breadth_cache(out)
                return out
        except Exception:
            pass
        time.sleep(0.6)
    # 本次全部失败：回退落盘缓存（真实历史值，标注 cached/date）
    cached = _load_breadth_cache()
    if cached:
        return cached
    return None


def _series_date(raw):
    ts = raw.get("ts") or []
    if ts:
        try:
            return datetime.fromtimestamp(ts[-1], timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            pass
    return ""


def _factor(key, fid, label, tag, value, display, note, anchors, bands, decimals=2):
    """统一构造一个因子对象；缺失 value 时返回带 missing 标记的占位。"""
    if value is None:
        return None
    sc = score_from(value, anchors)
    active = active_of(value, bands)
    return {
        "key": fid, "label": label, "tag": tag, "weight": int(W_FIVE[fid] * 100),
        "value": round(value, decimals if decimals else 0),
        "display": display, "score": sc,
        "note": note,
        "bands": [{k: b[k] for k in ("range", "name", "action", "tone")} for b in bands],
        "active": active,
    }


def build_dashboard(prev_hist=None):
    """构建五因子仪表盘数据。prev_hist: {key: [{date, band}, ...]}，用于连续天数回溯。"""
    prev_hist = prev_hist or {}
    sources = []

    # 公共快变量：UST10Y
    ust_cur = UST10Y_ANCHOR
    try:
        ust_raw = fetch_symbol("^TNX", "10y")
        ust_series = [c for c in ust_raw["closes"] if c > 0]
        if ust_series:
            ust_cur = ust_series[-1]
    except Exception as e:
        sources.append("UST10Y 使用 Wind 校准锚点（抓取失败：%s）" % e)

    # 辅助气泡：FGI、市场广度
    fgi = fetch_fgi()
    breadth = fetch_breadth()
    breadth_cached = bool(breadth and breadth.get("cached"))
    breadth_date = breadth.get("date", "") if breadth else ""
    if breadth is None:
        sources.append("市场广度 MB 抓取失败且无有效缓存，因子剔除并重归一化")
    elif breadth_cached:
        sources.append("市场广度 MB 本次抓取失败，使用 %s 缓存真实值（未编造）" % (breadth_date or "历史"))

    data = {}
    for key in ("nasdaq", "sp"):
        missing = []
        im = IDX_META[key]

        # F1 估值利率锚（PE 绝对值分档 + ERP 展示）
        pe = PE_ANCHOR.get(key)
        ey = round(100.0 / pe, 2) if pe and pe > 0 else None
        erp = round(ey - ust_cur, 2) if ey is not None else None
        f1 = _factor(key, "f1", "PE 市盈率 (TTM)", "估值利率锚", pe,
                     ("%.2f" % pe) if pe else "—",
                     ("盈利收益率 %.2f%% − US10Y %.2f%%　ERP %+.2f%%" % (ey, ust_cur, erp)) if ey is not None else "—",
                     SCORE_ANCHORS[key]["f1"], BANDS[key]["f1"])
        if f1 is None:
            missing.append("f1")

        # F2 趋势回顾（DD 历史高点回撤）
        idx_close = None
        hi52 = None
        ma200 = None
        dd = None
        change_pct = None
        try:
            idx_raw = fetch_symbol(IDX_SYMBOL[key], "5y")
            closes = idx_raw["closes"]
            idx_close = closes[-1]
            prev = closes[-2]
            change_pct = round((idx_close - prev) / prev * 100, 2) if prev else 0.0
            win = closes[-252:] if len(closes) >= 252 else closes
            hi52 = max(win)
            dd = round((idx_close / hi52 - 1) * 100, 2) if hi52 else None
            ma200 = round(sum(closes[-200:]) / 200.0, 2)
            idx_date = _series_date(idx_raw)
        except Exception:
            idx_date = ""
        f2 = _factor(key, "f2", "DD 历史高点回撤", "趋势回顾", dd,
                     ("%+.2f%%" % dd) if dd is not None else "—",
                     ("收盘 %s vs 52周高点 %s" % (format(idx_close, ",.2f"), format(hi52, ",.2f"))) if dd is not None else "—",
                     SCORE_ANCHORS[key]["f2"], BANDS[key]["f2"])
        if f2 is None:
            missing.append("f2")

        # F3 波动率（VIX / VXN 绝对值）
        vol_date = ""
        try:
            vol_raw = fetch_symbol(VOL_SYMBOL[key], "10y")
            vol = vol_raw["closes"][-1]
            vol_date = _series_date(vol_raw)
        except Exception:
            vol = None
        f3 = _factor(key, "f3", ("VXN 恐慌指数" if key == "nasdaq" else "VIX 恐慌指数"), "波动率",
                     vol, ("%.2f" % vol) if vol is not None else "—", "",
                     SCORE_ANCHORS[key]["f3"], BANDS[key]["f3"])
        if f3 is None:
            missing.append("f3")

        # F4 市场情绪（FGI）
        f4 = _factor(key, "f4", "FGI 恐惧贪婪指数", "市场情绪", fgi,
                     ("%.2f" % fgi) if fgi is not None else "—", "",
                     SCORE_ANCHORS_FGI, BANDS_FGI)
        if f4 is None:
            missing.append("f4")

        # F5 市场广度（%above 200DMA）
        mbv = breadth.get(key) if breadth else None
        mb_note = ("成分股站上200日均线比例：监控指数内部结构性强弱（指标 %s）" % im["mbIndex"]) if mbv is not None else "—"
        if mbv is not None and breadth_cached:
            mb_note += " · 使用 %s 缓存真实值" % (breadth_date or "历史")
        f5 = _factor(key, "f5", "MB 市场宽度", "市场广度", mbv,
                     ("%.2f%%" % mbv) if mbv is not None else "—",
                     mb_note,
                     SCORE_ANCHORS[key]["f5"], BANDS[key]["f5"])
        if f5 is None:
            missing.append("f5")

        # 综合评分：五因子加权，缺失剔除后重归一化
        facs = {"f1": f1, "f2": f2, "f3": f3, "f4": f4, "f5": f5}
        present = [k for k in ("f1", "f2", "f3", "f4", "f5") if facs[k] and facs[k].get("score") is not None]
        comp = None
        weights = {}
        if present:
            tot = sum(W_FIVE[k] for k in present)
            comp = round(sum(facs[k]["score"] * W_FIVE[k] / tot for k in present), 2)
            weights = {k: round(W_FIVE[k] / tot, 4) for k in present}

        date = idx_date or vol_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        band = dash_band(comp) if comp is not None else None
        multiplier = multiplier_of(comp) if comp is not None else None

        # 连续天数：按历史档位序列回溯（同档连续计数）
        hist = list(prev_hist.get(key) or [])
        if band:
            hist = [h for h in hist if h.get("date") != date]
            hist.append({"date": date, "band": band["name"]})
            hist = hist[-365:]
            streak = 0
            for h in reversed(hist):
                if h.get("band") == band["name"]:
                    streak += 1
                else:
                    break
        else:
            streak = 0

        # 止盈提示：估值过热（F1 分<20）且综合<25
        exit_hint = ""
        if f1 and comp is not None and f1["score"] < 20 and comp < 25:
            exit_hint = "估值过热，建议分批止盈 / 暂停新增"

        ma_note = ""
        if idx_close is not None and ma200:
            dev = round((idx_close / ma200 - 1) * 100, 2)
            ma_note = "建仓 %s vs 200D SMA %s (%+.2f%%)" % (
                format(idx_close, ",.2f"), format(ma200, ",.2f"), dev)

        disclaimer = ("数据基于 %s 收盘价。PE 与 MB 采用同看板同一口径统计；"
                      "不同数据接口可能造成读数差异。仅供参考，不构成任何投资建议。" % date)

        data[key] = {
            "date": date,
            "index": {"name": im["name"], "ticker": im["ticker"],
                      "close": idx_close, "changePct": change_pct},
            "meta": {"ust10y": round(ust_cur, 2), "fgi": fgi, "breadth": mbv},
            "f1": f1, "f2": f2, "f3": f3, "f4": f4, "f5": f5,
            "composite": comp,
            "band": band,
            "streak": streak,
            "confidence": ("已连续 %d 个交易日维持「%s」" % (streak, band["name"])) if band and streak else "—",
            "maNote": ma_note,
            "maClamp": MA_CLAMP,
            "multiplier": multiplier,
            "formula": FORMULA,
            "disclaimer": disclaimer,
            "exitHint": exit_hint,
            "weights": weights,
            "missing": missing,
        }
        data[key]["_hist"] = hist

    payload = {
        "ok": True,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": "GitHub Actions 定时抓取 · Yahoo Finance / CNN / Finviz（PE 用 Wind MCP 校准锚点）",
        "peNote": PE_ANCHOR_NOTE,
        "data": data,
    }
    if sources:
        payload["notes"] = sources
    return payload


@app.get("/api/dashboard")
def dashboard_api():
    """本地调试接口：实时构建五因子仪表盘数据。"""
    try:
        return build_dashboard()
    except Exception as e:
        return JSONResponse(status_code=503, content={"ok": False, "error": str(e)})


# 策略商城管理 API（挂载到同一服务，复用 8766 端口）
from backend.admin_api import router as admin_router  # noqa: E402
from backend.user_api import auth_router as user_auth_router, member_router, admin_users_router  # noqa: E402
from backend import self_heal as _self_heal  # noqa: E402
app.include_router(admin_router)
app.include_router(user_auth_router)
app.include_router(member_router)
app.include_router(admin_users_router)
# 启动后台常驻自动修复守护（受控、只修数据层、每 5 分钟巡检；STRAT_HEAL_INTERVAL=0 可关闭）
_self_heal.start_daemon()
# 启动策略数据自动同步守护（部署时延迟 10 秒同步源站，之后每 6 小时刷新本地数据）
_auto_sync.start_daemon()

# 公网单端口路由：/ 与 /admin 直达管理后台登录页；/app 为定投小程序（会员登录/持仓查看）；/data/*.json 仅公开白名单
_WEB_ROOT = os.path.dirname(os.path.abspath(__file__))
_ADMIN_UI = os.path.join(_WEB_ROOT, "backend", "admin", "index.html")
_APP_UI = os.path.join(_WEB_ROOT, "index.html")
_DATA_DIR = os.path.join(_WEB_ROOT, "data")


@app.get("/", include_in_schema=False)
@app.get("/admin", include_in_schema=False)
def web_admin():
    return FileResponse(_ADMIN_UI, media_type="text/html",
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.get("/app", include_in_schema=False)
def web_app():
    return FileResponse(_APP_UI, media_type="text/html",
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


# 注意：strategies_sync.json / strategies_cache.json / publish_snapshots.json / users.db
# 含有非公开原始缓存、历史快照或用户数据，绝不通过公网 /data/ 直接下载！
_DATA_WHITELIST = {
    "dashboard.json", "strategies.json",
    "breadth_cache.json",
    "self_heal_report.json",
}


@app.get("/data/{name}", include_in_schema=False)
def web_data(name: str):
    if name not in _DATA_WHITELIST:
        raise HTTPException(404, "not found")
    p = os.path.join(_DATA_DIR, name)
    if not os.path.isfile(p):
        raise HTTPException(404, "not found")
    return FileResponse(p, media_type="application/json")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8766)
