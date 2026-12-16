#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市场热度温度计数据抓取脚本（供 GitHub Actions 定时调用）
============================================================
数据源：天天基金 / 东方财富 CompanyIndexSeries（COMPANYCODE=80000226）
  - 纳指：INDEXCODE=IXIC   标普：INDEXCODE=SPX
  - 字段：PDATE / CLOSE / SIGNALSCORE（信号打分 1-10）
量纲映射：温度(°C) = SIGNALSCORE × 10  →  10~100°C
  - ≤20°C 过冷 / 20-40 偏冷 / 40-60 中性 / 60-80 偏热 / ≥80°C 过热
复刻截图「市场热度」：当前热度 + 分档解读 + 历史曲线 + 过冷/过热点统计 + 最近异动。

输出：data/heat.json
  {"ok":true,"ts":"...","source":"...","data":{
     "nasdaq": {...}, "sp": {...}
  }}
失败时：不写文件、不编造数值，退出码非 0（由 Actions 保留上一次 JSON）。
"""

import json
import os
import sys
from datetime import datetime, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "heat.json")

API = "https://fundcomapi.tiantianfunds.com/mm/FundIndex/CompanyIndexSeries"
COMPANY = "80000226"
FIELDS = "PDATE,CLOSE,SIGNALSCORE"
# 复刻官方口径：y近1月/3y近3月/6y近6月/n近1年/3n近3年/5n近5年
RANGE = "5n"            # 抓 5 年全量用于统计（截图统计跨度约 2022 至今）
TIMEOUT = 20

INDEXES = {
    "nasdaq": {"code": "IXIC", "name": "纳斯达克100"},
    "sp":     {"code": "SPX",  "name": "标普500"},
}

# 分档：按温度(°C)。阈值与截图一致：<20 过冷，>80 过热
BANDS = [
    {"max": 20,  "level": "过冷", "color": "#3E6FB0", "note": "市场热度偏低，情绪冷却，历史上过冷后大盘大概率出现反转。"},
    {"max": 40,  "level": "偏冷", "color": "#5C7C93", "note": "市场热度偏低迷，关注度不足，情绪仍偏谨慎。"},
    {"max": 60,  "level": "中性", "color": "#C8A45C", "note": "热度中等，偏中性，市场情绪平稳。"},
    {"max": 80,  "level": "偏热", "color": "#D98A5A", "note": "市场热度偏高，情绪逐渐升温，注意追高风险。"},
    {"max": 1e9, "level": "过热", "color": "#D4553F", "note": "市场热度过热，情绪高涨，关注热度状态异动。"},
]


def band_of(temp):
    for b in BANDS:
        if temp <= b["max"]:
            return b
    return BANDS[-1]


def fetch_series(code):
    """抓取单个指数的全量热度序列，返回按日期升序的 [{date, temp, close}]。"""
    r = requests.get(API, params={
        "INDEXCODE": code, "RANGE": RANGE, "FIELDS": FIELDS, "COMPANYCODE": COMPANY,
    }, timeout=TIMEOUT)
    r.raise_for_status()
    obj = r.json()
    rows = obj.get("data") or []
    if not rows:
        raise RuntimeError(f"{code} 无数据返回")
    out = []
    for x in rows:
        try:
            score = int(x["SIGNALSCORE"])
            temp = score * 10
        except (ValueError, TypeError, KeyError):
            continue
        out.append({
            "date": x["PDATE"],
            "temp": temp,
            "score": score,
            "close": round(float(x["CLOSE"]), 2) if x.get("CLOSE") is not None else None,
        })
    out.sort(key=lambda z: z["date"])
    if not out:
        raise RuntimeError(f"{code} 无有效热度字段")
    return out


def max_drop_after(series, idx, days=40):
    """异动点后 days 个交易日内，收盘价相对异动日的最大跌幅（%），负数。"""
    base = series[idx].get("close")
    if base is None or base <= 0:
        return None
    lo = None
    for j in range(idx + 1, min(idx + 1 + days, len(series))):
        c = series[j].get("close")
        if c is not None:
            if lo is None or c < lo:
                lo = c
    if lo is None:
        return None
    return round((lo / base - 1) * 100, 2)


def build_one(key, meta):
    s = fetch_series(meta["code"])
    cur = s[-1]
    band = band_of(cur["temp"])

    # 过冷/过热点：进入极端区的「状态跃迁点」（与截图"出现过 N 次"口径一致）
    # 即上一点处于温和区(20<t<80)、当前点进入极端区(t<=20 或 t>=80)才计一次。
    def extreme(t):
        return t <= 20 or t >= 80
    events = []
    for i, x in enumerate(s):
        if extreme(x["temp"]) and (i == 0 or not extreme(s[i - 1]["temp"])):
            events.append(i)
    start_date = s[0]["date"]

    # 最近一次异动
    latest_ev = None
    if events:
        i = events[-1]
        ev = s[i]
        ev_band = band_of(ev["temp"])
        latest_ev = {
            "date": ev["date"],
            "temp": ev["temp"],
            "level": ev_band["level"],
            "note": "热度过热，关注热度状态异动" if ev["temp"] >= 80 else "热度过冷，关注反转机会",
            "maxDrop40": max_drop_after(s, i, 40),
        }

    # 最近 1 年曲线（约 252 点），降采样到 ~180 点以内以控制 JSON 体积
    year = s[-252:]
    if len(year) > 180:
        step = len(year) / 180.0
        picked = []
        k = 0
        while k < len(year) - 1:
            picked.append(year[int(k)])
            k += step
        picked.append(year[-1])
        curve = picked
    else:
        curve = year

    return {
        "key": key,
        "name": meta["name"],
        "indexCode": meta["code"],
        "temp": cur["temp"],
        "score": cur["score"],
        "date": cur["date"],
        "level": band["level"],
        "color": band["color"],
        "note": band["note"],
        "startDate": start_date,
        "eventCount": len(events),
        "latestEvent": latest_ev,
        "curve": [{"d": x["date"], "t": x["temp"]} for x in curve],
        "curveRange": [curve[0]["date"], curve[-1]["date"]],
    }


def main():
    data = {}
    for key, meta in INDEXES.items():
        item = build_one(key, meta)
        data[key] = item
        print(f"[ok] {item['name']} {item['temp']}°C / {item['level']} / "
              f"{item['date']} / 异动{item['eventCount']}次")

    payload = {
        "ok": True,
        "ts": datetime.now(timezone.utc).isoformat(),
        "source": "GitHub Actions 定时抓取 · 天天基金指数热度（SIGNALSCORE×10）",
        "data": data,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    print(f"[done] wrote {OUT}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[error] 抓取失败，保留上次数据：{e}", file=sys.stderr)
        sys.exit(1)
