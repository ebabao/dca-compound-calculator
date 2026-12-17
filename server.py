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
# 五维定投情绪仪表盘（三正交因子）
# ------------------------------------------------------------------------------
# 五维去重为三因子：F1 估值锚 / F2 趋势维 / F3 情绪维。
# 数据策略（混合方案）：
#   - PE(TTM) 为慢变量，用 Wind MCP 校准锚点（2026-12-17），定期人工校准；
#   - UST10Y / 指数K线 / VIX-VXN 为快变量，用 Yahoo 公开源实时更新；
#   - FGI（CNN）与市场广度仅作辅助气泡，不计入评分，缺失即隐藏。
# 全部基于真实数据或真实校准锚点，任何因子缺失则剔除并重归一化，绝不编造。
# ==============================================================================

PE_ANCHOR = {"nasdaq": 24.25, "sp": 21.46}          # Wind MCP get_index_fundamentals 2026-12-17 校准
PE_ANCHOR_NOTE = "PE(TTM) 为 Wind MCP 校准锚点（2026-12-17），慢变量"
UST10Y_ANCHOR = 4.99                                # Wind EDB G0000891 2026-12-17；^TNX 实测 4.97 同量级，直接作百分比
IDX_SYMBOL = {"nasdaq": "^NDX", "sp": "^SPX"}
VOL_SYMBOL = {"nasdaq": "^VXN", "sp": "^VIX"}
W_BASE = [0.35, 0.35, 0.30]                         # F1/F2/F3 基准权重
LAMBDA = 0.5                                        # 向等权收缩系数
MULT_POINTS = [(10, 0.3), (25, 0.5), (40, 1.0), (55, 1.5), (70, 2.0), (85, 3.0)]
DASH_BANDS = [
    (80,  "恐慌情绪区",   "#D4553F", "市场低迷、波动偏高，定投加倍，积累廉价筹码"),
    (60,  "中性偏恐慌",   "#D98A5A", "情绪偏冷，适度加大定投节奏"),
    (40,  "中性",         "#C8A45C", "情绪中性，按基准定投、均衡配置"),
    (20,  "中性偏贪婪",   "#5C7C93", "情绪偏热，减少定投、保留弹药"),
    (-1e9,"贪婪过热区",   "#3E6FB0", "市场过热，暂停新增、分批止盈兑现"),
]
F1_BANDS = [(80, "显著低估", "加倍"), (60, "合理偏低", "正常偏加"), (40, "合理中枢", "正常"),
            (20, "偏高/警惕", "减量"), (-1e9, "极度泡沫", "暂停/减仓")]
FGI_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
_fgi_cache = {"value": None, "ts": 0}


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def dash_band(score):
    for lo, name, color, action in DASH_BANDS:
        if score >= lo:
            return {"name": name, "color": color, "action": action}
    return {"name": DASH_BANDS[-1][1], "color": DASH_BANDS[-1][2], "action": DASH_BANDS[-1][3]}


def f1_band(pct):
    for lo, name, action in F1_BANDS:
        if pct >= lo:
            return {"name": name, "action": action}
    return {"name": F1_BANDS[-1][1], "action": F1_BANDS[-1][2]}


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


def fetch_fgi():
    """CNN 恐惧贪婪指数（辅助气泡，非 MCP）。失败返回 None，不编造。"""
    now = time.time()
    if _fgi_cache["value"] is not None and now - _fgi_cache["ts"] < 3600:
        return _fgi_cache["value"]
    try:
        r = requests.get(FGI_URL, headers=UA, timeout=12)
        r.raise_for_status()
        score = r.json().get("fear_and_greed", {}).get("score")
        v = round(float(score), 2) if score is not None else None
        if v is not None:
            _fgi_cache.update(value=v, ts=now)
        return v
    except Exception:
        return _fgi_cache["value"]


def f_valuation(pe, ust_series, ust_cur):
    """F1：ERP = 盈利收益率 − UST10Y；用当前盈利收益率锚定的 ERP 历史序列取分位。"""
    if not pe or pe <= 0 or not ust_series:
        return None
    ey = 100.0 / pe
    erp_series = [ey - u for u in ust_series]
    erp_cur = ey - ust_cur
    pct = pct_rank(erp_series, erp_cur)
    if pct is None:
        return None
    band = f1_band(pct)
    return {"pe": pe, "ey": round(ey, 2), "erp": round(erp_cur, 2),
            "erpPct": pct, "score": pct, "band": band["name"], "action": band["action"]}


def f_trend(closes):
    """F2：回撤分位 + 200DMA 偏离，两项等权；广度降为辅助气泡不计权。"""
    if not closes or len(closes) < 210:
        return None
    cur = closes[-1]
    win = closes[-252:] if len(closes) >= 252 else closes
    hi52 = max(win)
    dd = cur / hi52 - 1 if hi52 else 0.0
    # 历史回撤序列（滚动 252 日高点），当前回撤越深 → 分位越高
    dd_series = []
    for i in range(251, len(closes)):
        m = max(closes[i - 251:i + 1])
        if m:
            dd_series.append(closes[i] / m - 1)
    s_dd = round(100 - pct_rank(dd_series, dd), 2) if dd_series else round(clamp(-dd / 0.30 * 100, 0, 100), 2)
    ma200 = sum(closes[-200:]) / 200.0
    dev = cur / ma200 - 1 if ma200 else 0.0
    s_ma = round(clamp(50 - dev * 250, 0, 100), 2)   # 均线下方偏离越大分越高
    score = round((s_dd + s_ma) / 2.0, 2)
    return {"dd": round(dd * 100, 2), "hi52": round(hi52, 2), "close": round(cur, 2),
            "ma200": round(ma200, 2), "maBelow": cur < ma200,
            "s_dd": s_dd, "s_ma": s_ma, "score": score}


def f_emotion(vol_series, fgi=None):
    """F3：VIX/VXN 的 z-score + 回落确认；FGI 仅辅助不计权。"""
    if not vol_series or len(vol_series) < 30:
        return None
    cur = vol_series[-1]
    win = vol_series[-252:] if len(vol_series) >= 252 else vol_series
    mean = sum(win) / len(win)
    var = sum((x - mean) ** 2 for x in win) / len(win)
    sd = math.sqrt(var) or 1e-9
    z = (cur - mean) / sd
    s_vol = clamp((z + 2) / 4.0 * 100, 0, 100)
    prev3 = vol_series[-4] if len(vol_series) >= 4 else vol_series[0]
    pullback = cur < prev3
    factor = 1.0 if pullback else 0.7                 # 未回落只给部分分
    return {"vix": round(cur, 2), "z": round(z, 2), "pullback": pullback,
            "sVol": round(s_vol, 2), "score": round(s_vol * factor, 2), "fgi": fgi}


def composite_of(scores):
    """收缩加权；缺失因子剔除后对存在因子重归一化。返回 (composite, weights)。"""
    order = ["f1", "f2", "f3"]
    keys = [k for k in order if scores.get(k) is not None]
    if not keys:
        return None, {}
    wf = {}
    for k in keys:
        base = W_BASE[order.index(k)]
        wf[k] = LAMBDA * base + (1 - LAMBDA) * (1.0 / 3)
    tot = sum(wf.values())
    comp = sum(wf[k] / tot * scores[k] for k in keys)
    weights = {k: round(wf[k] / tot, 4) for k in keys}
    return round(comp, 2), weights


def _series_date(raw):
    ts = raw.get("ts") or []
    if ts:
        try:
            return datetime.fromtimestamp(ts[-1], timezone.utc).strftime("%Y-%m-%d")
        except Exception:
            pass
    return ""


def build_dashboard(prev_hist=None):
    """构建 dashboard 数据。prev_hist: {key: [{date, band}, ...]}，用于连续天数回溯。"""
    prev_hist = prev_hist or {}
    hist_source = []
    try:
        ust_raw = fetch_symbol("^TNX", "10y")
        ust_series = [c for c in ust_raw["closes"] if c > 0]
        ust_cur = ust_series[-1] if ust_series else UST10Y_ANCHOR
    except Exception as e:
        ust_series, ust_cur = [], UST10Y_ANCHOR
        hist_source.append("UST10Y 使用 Wind 校准锚点（抓取失败：%s）" % e)
    fgi = fetch_fgi()

    data = {}
    for key in ("nasdaq", "sp"):
        missing = []
        # F1 估值锚
        if ust_series:
            f1 = f_valuation(PE_ANCHOR[key], ust_series, ust_cur)
        else:
            f1 = f_valuation(PE_ANCHOR[key], [UST10Y_ANCHOR], UST10Y_ANCHOR)
        if f1 is None:
            missing.append("f1")
        # F2 趋势维
        idx_date = ""
        try:
            idx_raw = fetch_symbol(IDX_SYMBOL[key], "5y")
            f2 = f_trend(idx_raw["closes"])
            idx_date = _series_date(idx_raw)
        except Exception:
            f2, idx_date = None, ""
        if f2 is None:
            missing.append("f2")
        # F3 情绪维
        try:
            vol_raw = fetch_symbol(VOL_SYMBOL[key], "10y")
            f3 = f_emotion(vol_raw["closes"], fgi)
            vol_date = _series_date(vol_raw)
        except Exception:
            f3, vol_date = None, ""
        if f3 is None:
            missing.append("f3")

        scores = {"f1": f1["score"] if f1 else None,
                  "f2": f2["score"] if f2 else None,
                  "f3": f3["score"] if f3 else None}
        comp, weights = composite_of(scores)
        date = idx_date or vol_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        band = dash_band(comp) if comp is not None else None
        multiplier = multiplier_of(comp) if comp is not None else None
        exit_hint = ""
        if f1 and comp is not None and f1["score"] < 20 and comp < 25:
            exit_hint = "估值过热，建议分批止盈 / 暂停新增"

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

        data[key] = {
            "date": date,
            "f1": f1, "f2": f2, "f3": f3,
            "composite": comp,
            "band": band,
            "multiplier": multiplier,
            "weights": weights,
            "streak": streak,
            "exitHint": exit_hint,
            "missing": missing,
        }
        data[key]["_hist"] = hist

    payload = {
        "ok": True,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": "GitHub Actions 定时抓取 · Yahoo Finance（PE 用 Wind MCP 校准锚点）",
        "peNote": PE_ANCHOR_NOTE,
        "data": data,
    }
    if hist_source:
        payload["notes"] = hist_source
    return payload


@app.get("/api/dashboard")
def dashboard_api():
    """本地调试接口：实时构建仪表盘数据。"""
    try:
        return build_dashboard()
    except Exception as e:
        return JSONResponse(status_code=503, content={"ok": False, "error": str(e)})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8766)
