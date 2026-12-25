#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城管理 API（FastAPI Router，挂载到 server.py 复用 8766 端口）。

设计：
  - 真相源 admin/strategies.json 唯一，写操作带 version 乐观锁 + 原子替换；
  - 所有写操作追加审计日志 data/admin_audit.jsonl（随 Git 可追踪）；
  - 同步/发布完全复用 scripts/fetch_strategies.py 与 backend/publish.py，不重写口径；
  - 鉴权用环境变量 STRAT_ADMIN_TOKEN（X-Admin-Token 头）；未设置时拒绝写，只读可用。

挂载（server.py 末尾）：
  from backend.admin_api import router as admin_router
  app.include_router(admin_router)
"""

import json
import os
import sys
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import publish as pub  # noqa: E402

router = APIRouter(prefix="/api/admin", tags=["策略商城管理"])
AUDIT = os.path.join(ROOT, "data", "admin_audit.jsonl")
ADMIN_UI = os.path.join(ROOT, "backend", "admin", "index.html")


def token_of():
    return os.environ.get("STRAT_ADMIN_TOKEN", "").strip()


def require_auth(x_admin_token: str = Header(default="")):
    expected = token_of()
    if not expected:
        raise HTTPException(401, "未配置 STRAT_ADMIN_TOKEN，写操作已禁用（只读可用）")
    if x_admin_token != expected:
        raise HTTPException(401, "管理令牌无效")


def audit(actor, action, entity, entity_id="", detail=None):
    os.makedirs(os.path.dirname(AUDIT), exist_ok=True)
    rec = {
        "ts": pub.now_iso(),
        "actor": actor,
        "action": action,
        "entity": entity,
        "entity_id": entity_id,
        "detail": detail or {},
    }
    with open(AUDIT, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def read_audit(limit=100):
    if not os.path.exists(AUDIT):
        return []
    with open(AUDIT, encoding="utf-8") as f:
        lines = [ln for ln in f if ln.strip()]
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return list(reversed(out))


def load_truth():
    t = pub.load_json(pub.TRUTH)
    if not t or not isinstance(t.get("strategies"), list):
        raise HTTPException(500, "真相源缺失或损坏")
    return t


def save_truth(truth, actor="admin"):
    """校验 + 原子写入真相源；不触碰任何同步字段。"""
    strategies = truth.get("strategies")
    if not isinstance(strategies, list) or not strategies:
        raise HTTPException(400, "策略列表不能为空")
    ids = set()
    keys = set()
    for s in strategies:
        if not s.get("id") or not s.get("name") or not s.get("no"):
            raise HTTPException(400, "策略 id/no/name 必填")
        if s["id"] in ids:
            raise HTTPException(400, "策略 id 重复: %s" % s["id"])
        ids.add(s["id"])
        k = s.get("source_strategy_key") or s["id"]
        if k in keys:
            raise HTTPException(400, "source_strategy_key 重复: %s" % k)
        keys.add(k)
        if s.get("status", "active") not in ("draft", "active", "archived"):
            raise HTTPException(400, "status 非法: %s" % s.get("status"))
        if s.get("visible", 1) not in (0, 1):
            raise HTTPException(400, "visible 须为 0/1")
        # 防误写同步字段：人工真相源不接受绩效/持仓/曲线
        for forbidden in ("metrics", "holding", "rebalance", "curve", "cached", "cachedDate"):
            if forbidden in s:
                raise HTTPException(400, "真相源不允许写入同步字段: %s" % forbidden)

    truth["version"] = int(truth.get("version", 0)) + 1
    truth["updated_at"] = pub.now_iso()
    os.makedirs(os.path.dirname(pub.TRUTH), exist_ok=True)
    tmp = pub.TRUTH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(truth, f, ensure_ascii=False, indent=2)
    os.replace(tmp, pub.TRUTH)
    audit(actor, "update_truth", "strategies.json", str(truth["version"]),
          {"strategy_count": len(strategies)})
    return truth


@router.get("/state")
def state():
    truth = load_truth()
    sync_map = pub.load_json(pub.SYNC, {}) or {}
    payload = pub.load_json(pub.OUT, {}) or {}
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    return {
        "auth_configured": bool(token_of()),
        "truth": truth,
        "sync_keys": sorted(sync_map.keys()),
        "published": {
            "asOf": payload.get("asOf"),
            "ts": payload.get("ts"),
            "strategy_count": len(payload.get("strategies") or []),
            "errors": payload.get("errors") or [],
        },
        "snapshot_count": len(snaps),
        "snapshots": pub.load_json(pub.SNAPSHOTS, []) and [
            {"seq": s["seq"], "as_of": s["as_of"], "published_at": s["published_at"],
             "strategy_count": s["strategy_count"], "note": s.get("note", ""),
             "published_by": s.get("published_by", "")}
            for s in snaps[-20:]
        ][::-1] or [],
        "audit": read_audit(50),
    }


@router.put("/truth")
def update_truth(body: dict, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    truth = load_truth()
    expected = body.get("version")
    if expected is not None and int(expected) != int(truth.get("version", 0)):
        raise HTTPException(409, "真相源已被他人更新（version=%s），请刷新后重试" % truth.get("version"))
    new_truth = {k: v for k, v in body.items() if k != "version"}
    new_truth["version"] = truth.get("version", 0)
    return save_truth(new_truth, actor=body.get("actor") or "admin")


@router.post("/sync")
def sync_now(x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "fetch_strategies.py")],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    audit("admin", "sync", "fetch_strategies.py", "", {"rc": r.returncode})
    if r.returncode != 0:
        raise HTTPException(502, "同步失败: %s" % (r.stderr.strip() or r.stdout.strip())[:400])
    return {"ok": True, "log": (r.stdout.strip() or "").splitlines()[-6:]}


@router.post("/publish")
def publish_now(body: dict = None, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    body = body or {}
    truth = load_truth()
    sync_map = pub.load_json(pub.SYNC, {}) or {}
    payload = pub.render(truth, sync_map)
    # 发布前校验：active 策略必须有分组与有效指标
    for s in payload["strategies"]:
        m = s.get("metrics") or {}
        if not s.get("group") or m.get("annual") is None or m.get("maxDD") is None:
            raise HTTPException(422, "策略 %s 缺少分组或关键指标，拒绝发布（不编造）" % s.get("id"))
    old = pub.load_json(pub.OUT)
    changed = old is None or pub.content_hash(old) != pub.content_hash(payload)
    snap = pub.record_snapshot(payload, note=body.get("note", "manual"),
                               published_by=body.get("actor", "admin")) if changed else None
    if changed:
        pub.save_json(pub.OUT, payload)
    audit(body.get("actor") or "admin", "publish", "strategies.json", "",
          {"changed": changed, "strategy_count": len(payload["strategies"])})
    return {"ok": True, "changed": changed, "asOf": payload["asOf"], "snapshot": snap}


@router.get("/snapshots")
def list_snapshots():
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    return [{"seq": s["seq"], "as_of": s["as_of"], "published_at": s["published_at"],
             "strategy_count": s["strategy_count"], "note": s.get("note", ""),
             "published_by": s.get("published_by", "")} for s in snaps[-20:]][::-1]


@router.post("/rollback")
def rollback(body: dict, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    seq = int(body.get("seq") or 0)
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    target = next((s for s in snaps if s.get("seq") == seq), None)
    if not target:
        raise HTTPException(404, "快照 #%s 不存在" % seq)
    payload = json.loads(target["payload_json"])
    payload["ts"] = pub.now_iso()
    pub.save_json(pub.OUT, payload)
    snap = pub.record_snapshot(payload, note="rollback to #%d" % seq,
                               published_by=body.get("actor", "admin"))
    audit(body.get("actor") or "admin", "rollback", "strategies.json", str(seq), {"snapshot": snap})
    return {"ok": True, "restored": seq, "snapshot": snap,
            "note": "已恢复发布产物；后续同步仍以 Git 真相源为准"}


@router.get("/audit")
def get_audit(limit: int = 100):
    return read_audit(limit)


@router.get("/ui", include_in_schema=False)
def admin_ui():
    if not os.path.exists(ADMIN_UI):
        raise HTTPException(404, "管理端页面不存在")
    return FileResponse(ADMIN_UI, media_type="text/html")
