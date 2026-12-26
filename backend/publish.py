#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布渲染器：把「Git 真相源 + 同步数据」渲染为前端契约 data/strategies.json。

纯标准库实现，供以下场景共用（复用同一套渲染，绝不出现两套口径）：
  - scripts/fetch_strategies.py（Actions 每日同步后发布）
  - backend/admin_api.py（管理端点「发布」）
  - backend/self_heal.py（自愈重建发布产物）

契约保证：与现有 index.src.html 消费的 data/strategies.json 字段级一致，
前端零改动。人工字段只来自真相源，同步字段只来自同步数据，互不覆盖。
缺失数值一律 None（前端显示「—」），绝不编造。
"""

import hashlib
import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRUTH = os.path.join(ROOT, "admin", "strategies.json")
SYNC = os.path.join(ROOT, "data", "strategies_sync.json")
OUT = os.path.join(ROOT, "data", "strategies.json")
SNAPSHOTS = os.path.join(ROOT, "data", "publish_snapshots.json")


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def content_hash(payload):
    """对 payload 去掉易变字段 ts 后求 sha256，用于幂等判断。"""
    core = {k: v for k, v in payload.items() if k != "ts"}
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def render(truth, sync_map, errors=None, ts=None, include_private=False):
    """合并真相源与同步数据，产出前端契约 payload。

    truth: admin/strategies.json 解析结果
    sync_map: {source_strategy_key: {metrics, holding, rebalance, curve, asOf, source, cached, cachedDate}}
    errors: 同步阶段失败的源标识列表（用于前端「部分源用缓存」提示）
    include_private: 默认 False（公开产物不含持仓/调仓）；仅会员接口传 True 时输出私有字段。
    """
    errors = errors or []
    sources = {s["id"]: s for s in (truth.get("sources") or [])}
    groups_all = truth.get("groups") or []
    strategies = truth.get("strategies") or []

    # 只发布 active 且 visible 的策略，按 sort_order + no 排序
    active = [s for s in strategies if s.get("status") == "active" and s.get("visible", 1) == 1]
    active.sort(key=lambda s: (s.get("sort_order", 0), s.get("no", "")))

    out_strategies = []
    used_groups = set()
    for s in active:
        key = s.get("source_strategy_key") or s.get("id")
        syn = (sync_map or {}).get(key) or {}
        src = sources.get(s.get("source_id"), {})
        merged = {
            "id": s.get("id"),
            "group": s.get("group"),
            "no": s.get("no"),
            "name": s.get("name"),
            "fullName": s.get("fullName"),
            "intro": s.get("intro"),
            "keywords": s.get("keywords") or [],
            "indices": s.get("indices") or [],
            "metrics": syn.get("metrics") or {},
            "holding": (syn.get("holding") or []) if include_private else [],
            "rebalance": (syn.get("rebalance") or []) if include_private else [],
            "curve": syn.get("curve") or [],
            "asOf": syn.get("asOf"),
            "source": syn.get("source") or src.get("source"),
            "url": s.get("url") or syn.get("url"),
            "cached": bool(syn.get("cached", False)),
            "cachedDate": syn.get("cachedDate"),
            "spec": s.get("spec") or {},
        }
        out_strategies.append(merged)
        used_groups.add(s.get("group"))

    out_groups = [
        {"id": g["id"], "name": g["name"], "source": g.get("source")}
        for g in sorted(groups_all, key=lambda x: x.get("sort_order", 0))
        if g["id"] in used_groups
    ]
    as_of = max([s.get("asOf") or "" for s in out_strategies if s.get("asOf")] or [""])
    from backend import registry as reg
    return {
        "ok": True,
        "asOf": as_of,
        "ts": ts or now_iso(),
        "source": "aggregate",
        "groups": out_groups,
        "errors": errors,
        "strategies": out_strategies,
        "ui": reg.build_ui(truth),
    }


def record_snapshot(payload, note="", published_by="system", snapshots_path=None):
    """写发布快照；同内容（忽略 ts）幂等返回已有快照序号，否则追加。"""
    snapshots_path = snapshots_path or SNAPSHOTS
    h = content_hash(payload)
    snaps = load_json(snapshots_path, []) or []
    for i, snap in enumerate(snaps, 1):
        if snap.get("content_hash") == h:
            return {"id": i, "dedup": True, "hash": h}
    snaps.append({
        "seq": len(snaps) + 1,
        "content_hash": h,
        "payload_json": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        "strategy_count": len(payload.get("strategies") or []),
        "as_of": payload.get("asOf"),
        "published_by": published_by,
        "published_at": now_iso(),
        "note": note,
    })
    # 仅保留最近 30 个快照，防止曲线加密后快照无限膨胀
    snaps = snaps[-30:]
    save_json(snapshots_path, snaps)
    return {"id": len(snaps), "dedup": False, "hash": h}


def publish(truth_path=None, sync_path=None, out_path=None, errors=None,
            note="", published_by="system", do_snapshot=True):
    """从真相源 + 同步数据发布一次，返回 (payload, changed, snapshot_info)。"""
    truth_path = truth_path or TRUTH
    sync_path = sync_path or SYNC
    out_path = out_path or OUT
    truth = load_json(truth_path)
    sync_map = load_json(sync_path, {}) or {}
    if not truth or not truth.get("strategies"):
        raise RuntimeError("真相源为空或无效: %s" % truth_path)
    payload = render(truth, sync_map, errors=errors)

    # 与当前产物比较（忽略 ts）决定是否真的变化
    old = load_json(out_path)
    changed = (old is None) or (content_hash(old) != content_hash(payload))
    if changed:
        save_json(out_path, payload)
    snap = record_snapshot(payload, note=note, published_by=published_by) if (do_snapshot and changed) else None
    return payload, changed, snap


if __name__ == "__main__":
    p, ch, s = publish()
    print("发布完成: %d 策略, asOf=%s, 变化=%s, 快照=%s" % (
        len(p["strategies"]), p["asOf"], ch, s))
