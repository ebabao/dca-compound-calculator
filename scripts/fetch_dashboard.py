#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
五维定投情绪仪表盘数据抓取脚本（供 GitHub Actions 定时调用）
============================================================
复用 server.py 的 build_dashboard()（三因子计算 + 综合评分 + 连续倍数 + 止盈提示），
生成静态 JSON：data/dashboard.json。

数据策略（混合方案，见《五维情绪仪表盘-工程开发文档.md》§5）：
  - PE(TTM) 慢变量：Wind MCP 校准锚点（server.py:PE_ANCHOR），定期人工校准；
  - UST10Y / 指数K线 / VIX-VXN 快变量：Yahoo 公开源实时更新；
  - FGI（CNN）/ 市场广度（Finviz %above 200DMA）：五因子成员，各占 15% 权重。
  - 市场宽度抓取健壮性：多 UA 轮换 + 重试 + 落盘缓存（data/breadth_cache.json，7天内），
    抓取失败时用缓存真实值并标注日期，绝不编造；缓存超期或不可用才剔除。
任何因子缺失则从综合评分剔除并重归一化（server.py:composite_of），绝不编造。

连续天数 streak：读取上一次 dashboard.json 的每指数 _hist 档位序列（保留最近 365 天），
传给 build_dashboard 回溯，实现"已连续 N 个交易日维持 XX 区"。

输出结构与前端约定：
  {ok, ts, source, peNote, data:{nasdaq|sp:{date,f1,f2,f3,composite,band,
   multiplier,weights,streak,exitHint,missing,_hist}}}

运行：
  pip install requests fastapi
  python3 scripts/fetch_dashboard.py

失败时：不写文件、不编造数值，退出码非 0，由 Actions 保留上一次的 JSON。
"""

import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server import build_dashboard  # noqa: E402

OUT = os.path.join(ROOT, "data", "dashboard.json")


def load_prev_hist():
    """读取上一次的档位历史，供 streak 回溯。缺失/损坏则返回空。"""
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
        data = old.get("data") or {}
        return {k: (data.get(k) or {}).get("_hist") or [] for k in ("nasdaq", "sp")}
    except Exception:
        return {}


def main():
    prev_hist = load_prev_hist()
    payload = build_dashboard(prev_hist)
    if not payload.get("ok"):
        raise RuntimeError("build_dashboard 未返回 ok")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OUT)

    for k in ("nasdaq", "sp"):
        x = payload["data"][k]
        print("[ok] %s date=%s comp=%s band=%s mult=%sx streak=%s missing=%s" % (
            k, x["date"], x["composite"],
            x["band"]["name"] if x["band"] else "—",
            x["multiplier"], x["streak"], x["missing"]))
        for fid in ("f1", "f2", "f3", "f4", "f5"):
            f = x.get(fid)
            if f:
                b = f["bands"][f["active"]] if f["active"] is not None else None
                print("     %s %-18s val=%-9s score=%-6s %s" % (
                    fid, f["label"], f["display"], f["score"],
                    (b["name"] + " " + b["action"]) if b else "—"))
    print("[done] wrote %s" % OUT)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("[error] 抓取失败，保留上次数据：%s" % e, file=sys.stderr)
        sys.exit(1)
