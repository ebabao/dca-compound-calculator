#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城同步适配器（供 GitHub Actions 每日调用 / 管理端手动同步）

职责边界（混合式架构）：
  - 只抓源站绩效/持仓/曲线/日期，产出 data/strategies_sync.json（同步字段）；
  - 人工元数据（名称/简介/排序/上下架）唯一真相源是 admin/strategies.json，本脚本绝不覆盖；
  - 最后调用 backend.publish 合并二者，产出前端契约 data/strategies.json。

设计原则（与 f5 市场宽度同一套健壮性）：
  - 多 UA 轮换 + MAX_RETRY 重试；
  - 成功写落盘缓存 data/strategies_cache.json（含值 + 日期 + 时间）；
  - 抓取失败时读缓存真实值并标注 cached=true + 缓存日期，绝不编造；
  - 缓存超 7 天失效，宁可剔除该源策略也不用陈旧数据；
  - 缺失字段一律置 None，前端显示「—」，不补数不推算；
  - 不跨来源排名，策略自带 source / asOf。

运行：
  python3 scripts/fetch_strategies.py
失败时：不写输出文件，退出码非 0，由 Actions 保留上一次产物。
"""

import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TRUTH = os.path.join(ROOT, "admin", "strategies.json")
SYNC_OUT = os.path.join(ROOT, "data", "strategies_sync.json")
CACHE = os.path.join(ROOT, "data", "strategies_cache.json")

MAX_RETRY = 3
CACHE_DAYS = 7
UAS = [
    {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"},
    {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"},
    {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121 Safari/537.36"},
]

SRN = "https://ebabao.github.io/style-rotation-nav/data/"
SRNAV = "https://ebabao.github.io/sr-nav/data/"


def fetch_json(url):
    """多 UA 轮换 + 重试抓取 JSON，全部失败抛出异常。"""
    last = None
    for attempt in range(MAX_RETRY):
        ua = UAS[attempt % len(UAS)]
        try:
            r = requests.get(url, headers=ua, timeout=20)
            r.raise_for_status()
            obj = r.json()
            if not isinstance(obj, dict) or not obj:
                raise RuntimeError("空响应")
            return obj
        except Exception as e:
            last = e
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError("%s 抓取失败: %s" % (url, last))


def num(v):
    """转 float，缺失/非法返回 None，不编造。"""
    if v is None or v == "" or v == "—":
        return None
    try:
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None


def sample_curve(dates, values, max_pts=80):
    """等距抽样净值曲线为 [{date, v}]，v 为累计收益%（净值转收益）。"""
    n = min(len(dates), len(values))
    if not n:
        return []
    step = max(1, n // max_pts)
    out = []
    for i in range(0, n, step):
        v = num(values[i])
        out.append({"date": dates[i], "v": None if v is None else round((v - 1) * 100, 4)})
    if (n - 1) % step != 0:
        v = num(values[n - 1])
        out.append({"date": dates[n - 1], "v": None if v is None else round((v - 1) * 100, 4)})
    return out


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(key, obj):
    """把单个源的最新真实值合并写入缓存（不覆盖其他源）。"""
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    try:
        with open(CACHE, encoding="utf-8") as f:
            payload = json.load(f)
    except Exception:
        payload = {}
    payload[key] = obj
    payload["date"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload["ts"] = datetime.now(timezone.utc).isoformat()
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def cache_fresh(cache):
    ts = cache.get("ts")
    if not ts:
        return False
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) <= timedelta(days=CACHE_DAYS)
    except Exception:
        return False


def sync_srn(nav, signal, meta, cached, cache_date, source_label):
    """大类资产轮动 v1.4.2 —— 仅同步字段。"""
    mt = nav.get("metrics") or {}
    cur = (signal or {}).get("current") or []
    rb = []
    for c in ((signal or {}).get("changed") or [])[:6]:
        rb.append({"date": (signal or {}).get("decision_date"), "summary": str(c)})
    return {
        "metrics": {
            "annual": num(mt.get("cagr")),
            "maxDD": num(mt.get("max_drawdown")),
            "sharpe": num(mt.get("sharp")),
            "calmar": num(mt.get("calmar")),
            "total": num(mt.get("total_return")),
            "ytd": num(mt.get("ret_ytd")),
            "r1y": num(mt.get("ret_1y")),
            "r3y": None,
        },
        "holding": [{"name": x.get("name"),
                     "weight": ("%.2f%%" % x["weight"]) if x.get("weight") is not None else None,
                     "cumPnl": None} for x in cur],
        "rebalance": rb,
        "curve": sample_curve(nav.get("dates") or [], nav.get("nav") or []),
        "asOf": (meta or {}).get("as_of") or nav.get("as_of"),
        "source": source_label,
        "cached": cached,
        "cachedDate": cache_date if cached else None,
    }


def sync_srnav(nav, signal, holdings, meta, cached, cache_date, source_label):
    """行业轮动增强版 v1.0 —— 仅同步字段。"""
    seg = ((nav.get("segments") or [{}])[0])
    positions = (holdings or {}).get("positions") or []
    sh = num((holdings or {}).get("shelter_weight"))
    holding = [{"name": p.get("asset"), "weight": ("%.0f%%" % (p["weight"] * 100)) if p.get("weight") is not None else None,
                "cumPnl": None} for p in positions]
    if sh:
        holding.append({"name": "国债/避险", "weight": "%.0f%%" % (sh * 100), "cumPnl": None})
    rb = []
    for r in ((holdings or {}).get("rebalances") or [])[-6:]:
        rb.append({"date": r.get("eff_date") or r.get("date"), "summary": r.get("target_desc") or r.get("actual") or ""})
    return {
        "metrics": {
            "annual": num(seg.get("cagr")) * 100 if seg.get("cagr") is not None else None,
            "maxDD": num(seg.get("mdd")) * 100 if seg.get("mdd") is not None else None,
            "sharpe": num(seg.get("sharpe")),
            "calmar": num(seg.get("calmar")),
            "total": None,
            "ytd": None,
            "r1y": None,
            "r3y": None,
        },
        "holding": holding,
        "rebalance": rb,
        "curve": sample_curve(nav.get("dates") or [], nav.get("strategy") or []),
        "asOf": (meta or {}).get("as_of") or (holdings or {}).get("as_of"),
        "source": source_label,
        "cached": cached,
        "cachedDate": cache_date if cached else None,
    }


def fetch_source(src, cache, fresh, cache_date):
    """按真相源的数据源配置抓取一个源，返回同步字段与是否用缓存。"""
    sid = src["id"]
    base = src["base_url"]
    endpoints = src["endpoints"]
    label = src.get("source") or base
    if sid == "srn":
        def build(nav, signal, meta, cached, cdate):
            return sync_srn(nav, signal, meta, cached, cdate, label)
        data = [fetch_json(base + e) for e in endpoints]
        result = build(data[0], data[1], data[2], False, None)
        save_cache(sid, {"nav": {"metrics": data[0].get("metrics"), "as_of": data[0].get("as_of"),
                                 "dates": data[0].get("dates"), "nav": data[0].get("nav")},
                         "signal": data[1], "meta": data[2]})
        return result, False
    elif sid == "srnav":
        def build(nav, signal, holdings, meta, cached, cdate):
            return sync_srnav(nav, signal, holdings, meta, cached, cdate, label)
        data = [fetch_json(base + e) for e in endpoints]
        result = build(data[0], data[1], data[2], data[3], False, None)
        save_cache(sid, {"nav": {"dates": data[0].get("dates"), "strategy": data[0].get("strategy"),
                                 "segments": data[0].get("segments")},
                         "signal": data[1], "holdings": data[2], "meta": data[3]})
        return result, False
    else:
        raise RuntimeError("未知数据源 id（缺少解析器）: %s" % sid)


def main():
    from backend import publish as pub

    with open(TRUTH, encoding="utf-8") as f:
        truth = json.load(f)
    cache = load_cache()
    fresh = cache_fresh(cache)
    cache_date = (cache.get("date") or (cache.get("ts") or "")[:10]) or None
    errors = []
    sync_map = {}

    # 真相源中每个策略的来源配置决定抓取顺序与缓存键
    src_map = {s["id"]: s for s in (truth.get("sources") or [])}
    for sid, src in src_map.items():
        if not src.get("enabled", True):
            continue
        try:
            res, _ = fetch_source(src, cache, fresh, cache_date)
            # 找 truth 中绑定此 source_id 的策略键
            keys = [s.get("source_strategy_key") or s["id"]
                    for s in (truth.get("strategies") or []) if s.get("source_id") == sid]
            for k in keys:
                sync_map[k] = res
            print("源 %s 抓取成功 -> %s" % (sid, ",".join(keys)))
        except Exception as e:
            print("源 %s 抓取失败: %s" % (sid, e), file=sys.stderr)
            errors.append(sid)
            if fresh and cache.get(sid):
                c = cache[sid]
                if sid == "srn":
                    res = sync_srn(c["nav"], c["signal"], c["meta"], True, cache_date, src.get("source"))
                elif sid == "srnav":
                    res = sync_srnav(c["nav"], c["signal"], c["holdings"], c["meta"], True, cache_date, src.get("source"))
                else:
                    continue
                keys = [s.get("source_strategy_key") or s["id"]
                        for s in (truth.get("strategies") or []) if s.get("source_id") == sid]
                for k in keys:
                    sync_map[k] = res
                print("源 %s 使用缓存真实值 (%s)" % (sid, cache_date))
            else:
                # 缓存不可用：剔除该源策略（不编造）
                for s in (truth.get("strategies") or []):
                    if s.get("source_id") == sid:
                        sync_map.pop(s.get("source_strategy_key") or s["id"], None)

    if not sync_map:
        raise RuntimeError("所有源均无可用同步数据，拒绝发布空结果")

    os.makedirs(os.path.dirname(SYNC_OUT), exist_ok=True)
    with open(SYNC_OUT, "w", encoding="utf-8") as f:
        json.dump(sync_map, f, ensure_ascii=False, separators=(",", ":"))
    payload, changed, snap = pub.publish(errors=errors, note="sync", published_by="actions")
    print("同步完成: %d 策略, asOf=%s, 变化=%s, errors=%s" % (
        len(payload["strategies"]), payload["asOf"], changed, errors))


if __name__ == "__main__":
    main()
