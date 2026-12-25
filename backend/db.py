#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 SQLite 缓存层（混合式架构）。

定位：Git 真相源（admin/strategies.json）+ 同步数据（data/strategies_sync.json）
      的本地镜像与查询缓存，供沙箱管理端离线编辑、预览、审计使用。
      真相永远在 Git 文件，SQLite 从文件重建（幂等，无第二真相源）。

运行：
  python3 backend/db.py            # 建库并从真相源+同步数据刷新
"""

import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import publish as pub
SCHEMA = os.path.join(ROOT, "backend", "schema.sql")
DB_PATH = os.path.join(ROOT, "data", "strategies.db")


def now():
    return pub.now_iso()


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db(con):
    with open(SCHEMA, encoding="utf-8") as f:
        con.executescript(f.read())


def refresh(con, truth=None, sync_map=None):
    """从真相源与同步数据全量重建 SQLite 缓存（幂等、无漂移）。"""
    truth = truth if truth is not None else pub.load_json(pub.TRUTH, {})
    sync_map = sync_map if sync_map is not None else (pub.load_json(pub.SYNC, {}) or {})
    if not truth or not truth.get("strategies"):
        raise RuntimeError("真相源为空，拒绝刷新缓存")
    ts = now()

    with con:
        # 分组
        for g in truth.get("groups") or []:
            con.execute(
                "INSERT OR REPLACE INTO strategy_groups(id,name,source,sort_order,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (g["id"], g["name"], g.get("source"), g.get("sort_order", 0), ts, ts))
        # 数据源
        for s in truth.get("sources") or []:
            con.execute(
                "INSERT OR REPLACE INTO data_sources(id,name,base_url,endpoints_json,enabled,interval_min,"
                "timeout_sec,last_status,cache_file,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], s["name"], s["base_url"], json.dumps(s.get("endpoints") or [], ensure_ascii=False),
                 1 if s.get("enabled", True) else 0, s.get("interval_min", 1440), s.get("timeout_sec", 20),
                 "ok", s.get("cache_file"), ts, ts))
        # 策略主表（人工字段）
        for s in truth.get("strategies") or []:
            key = s.get("source_strategy_key") or s["id"]
            syn = sync_map.get(key) or {}
            con.execute(
                "INSERT OR REPLACE INTO strategies(id,source_strategy_key,group_id,source_id,no,name,full_name,"
                "intro,keywords_json,indices_json,status,visible,sort_order,as_of,url,cached,cached_date,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], s.get("source_strategy_key"), s["group"], s.get("source_id"), s.get("no"),
                 s["name"], s.get("fullName"), s.get("intro"),
                 json.dumps(s.get("keywords") or [], ensure_ascii=False),
                 json.dumps(s.get("indices") or [], ensure_ascii=False),
                 s.get("status", "active"), 1 if s.get("visible", 1) else 0, s.get("sort_order", 0),
                 syn.get("asOf"), s.get("url"), 1 if syn.get("cached") else 0, syn.get("cachedDate"), ts, ts))
            # 指标
            m = syn.get("metrics") or {}
            con.execute(
                "INSERT OR REPLACE INTO strategy_metrics(strategy_id,annual,max_dd,sharpe,calmar,total,ytd,r1y,r3y,"
                "as_of,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], m.get("annual"), m.get("maxDD"), m.get("sharpe"), m.get("calmar"),
                 m.get("total"), m.get("ytd"), m.get("r1y"), m.get("r3y"), syn.get("asOf"), ts))
            # 持仓
            con.execute("DELETE FROM strategy_holdings WHERE strategy_id=?", (s["id"],))
            for i, h in enumerate(syn.get("holding") or []):
                con.execute(
                    "INSERT INTO strategy_holdings(strategy_id,name,weight,cum_pnl,sort_order) VALUES(?,?,?,?,?)",
                    (s["id"], h.get("name"), h.get("weight"), h.get("cumPnl"), i))
            # 调仓
            con.execute("DELETE FROM strategy_rebalances WHERE strategy_id=?", (s["id"],))
            for i, r in enumerate(syn.get("rebalance") or []):
                con.execute(
                    "INSERT INTO strategy_rebalances(strategy_id,date,summary,sort_order) VALUES(?,?,?,?)",
                    (s["id"], r.get("date"), r.get("summary"), i))
            # 曲线
            curve = syn.get("curve") or []
            con.execute(
                "INSERT OR REPLACE INTO strategy_curves(strategy_id,points_json,point_count,updated_at) "
                "VALUES(?,?,?,?)",
                (s["id"], json.dumps(curve, ensure_ascii=False, separators=(",", ":")), len(curve), ts))
    return con


def audit(con, actor, action, entity, entity_id, detail=None):
    with con:
        con.execute(
            "INSERT INTO audit_logs(actor,action,entity,entity_id,detail_json,created_at) VALUES(?,?,?,?,?,?)",
            (actor, action, entity, entity_id,
             json.dumps(detail or {}, ensure_ascii=False) if not isinstance(detail, str) else detail, now()))


def snapshots(con):
    """从发布快照文件读取列表（与发布器共用一份快照，避免双份）。"""
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    return [dict(s, payload_json=None) for s in snaps]


def main():
    con = connect()
    init_db(con)
    refresh(con)
    n = con.execute("SELECT COUNT(*) FROM strategies").fetchone()[0]
    print("SQLite 缓存刷新完成: %d 策略 -> %s" % (n, DB_PATH))
    con.close()


if __name__ == "__main__":
    main()
