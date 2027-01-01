#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城管理 API（FastAPI Router，挂载到 server.py 复用 8766 端口）。

设计：
  - 真相源 admin/strategies.json 唯一，写操作带 version 乐观锁 + 原子替换；
  - 所有写操作追加审计日志 data/admin_audit.jsonl（随 Git 可追踪）；
  - 同步/发布完全复用 scripts/fetch_strategies.py 与 backend/publish.py，不重写口径；
  - 鉴权：账号密码登录后签发会话令牌，或环境变量 STRAT_ADMIN_TOKEN（X-Admin-Token 头）；
    详见 backend/admin_auth.py。

挂载（server.py 末尾）：
  from backend.admin_api import router as admin_router
  app.include_router(admin_router)
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import publish as pub  # noqa: E402
from backend import admin_auth as auth  # noqa: E402
from backend import git_sync  # noqa: E402
from backend import self_heal  # noqa: E402
from backend import auto_sync  # noqa: E402
from backend import registry as reg  # noqa: E402
from backend import adapters as adp  # noqa: E402
from backend import actions as act  # noqa: E402
from backend import db as sdb  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import fetch_strategies as _fs  # noqa: E402


def _fetch_json(url):
    # 后台「测试连接」用短超时、少重试，避免无效地址阻塞 60 秒导致公网代理超时
    return _fs.fetch_json(url, timeout=8, retries=2)

router = APIRouter(prefix="/api/admin", tags=["策略商城管理"])
router.include_router(auth.router)
AUDIT = os.path.join(ROOT, "data", "admin_audit.jsonl")
ADMIN_UI = os.path.join(ROOT, "backend", "admin", "index.html")


def token_of():
    return os.environ.get("STRAT_ADMIN_TOKEN", "").strip()


def require_auth(x_admin_token: str = Header(default="")):
    if not auth.verify_token(x_admin_token):
        raise HTTPException(401, "未登录或会话已过期，请重新登录")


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

    try:
        reg.validate_truth(truth)
    except ValueError as e:
        raise HTTPException(400, "真相源校验失败: %s" % str(e))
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


def _publish_payload(truth, actor, note="manual"):
    """从真相源渲染、校验、落盘发布产物并记录快照；复用 publish.render 口径。"""
    sync_map = pub.load_json(pub.SYNC, {}) or {}
    payload = pub.render(truth, sync_map)
    for s in payload["strategies"]:
        # 纯手工策略允许无真实指标/曲线上线（前台显示「—」，不编造数字）；仅强制分组必填
        if not s.get("group"):
            raise HTTPException(422, "策略 %s 缺少分组，拒绝发布" % s.get("id"))
    old = pub.load_json(pub.OUT)
    changed = old is None or pub.content_hash(old) != pub.content_hash(payload)
    snap = pub.record_snapshot(payload, note=note, published_by=actor) if changed else None
    if changed:
        pub.save_json(pub.OUT, payload)
    audit(actor, "publish", "strategies.json", "",
          {"changed": changed, "strategy_count": len(payload["strategies"])})
    return {"ok": True, "changed": changed, "asOf": payload["asOf"], "snapshot": snap}


def _push_online(actor, note="admin publish"):
    """提交并推送受控文件上线；失败如实返回，不编造、不阻断已完成的本地发布。"""
    audit(actor, "push", "origin/main", "", {"note": note})
    try:
        return git_sync.push_controlled(note=note)
    except Exception as e:
        err = str(e)[:400]
        if "could not read Username" in err or "Authentication failed" in err or "403" in err:
            err = "GitHub 写凭据不可用（本地发布已生效，仅未推送到 Git）；请配置环境变量 STRAT_ADMIN_GIT_TOKEN 后点「推送上线」重试。" + err
        return {"pushed": False, "error": err}


@router.get("/state")
def state(x_admin_token: str = Header(default="")):
    truth = load_truth()
    sync_map = pub.load_json(pub.SYNC, {}) or {}
    payload = pub.load_json(pub.OUT, {}) or {}
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    # 真相源与发布产物是否一致：让前端能看出「改了还没发布」
    expected = pub.render(truth, sync_map)
    in_sync = bool(payload) and pub.content_hash(payload) == pub.content_hash(expected)
    return {
        "auth_configured": True,
        "username": auth.verify_token(x_admin_token),
        "truth": truth,
        "in_sync": in_sync,
        "pending_push": git_sync.pending_push(),
        "self_heal": self_heal.daemon_status(),
        "jobs": act.list_jobs(30),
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
    new_truth = {k: v for k, v in body.items() if k not in ("version", "auto_publish", "auto_push", "actor")}
    # 扩展字段保护：局部提交未携带 groups/sources/ui 时继承原值；
    # 策略未携带 spec 时按 id 继承原 spec，避免改名称时把策略说明清空。
    for k in ("groups", "sources", "ui"):
        if k not in new_truth and k in truth:
            new_truth[k] = truth[k]
    old_spec = {s.get("id"): s.get("spec") for s in (truth.get("strategies") or []) if s.get("spec")}
    for s in (new_truth.get("strategies") or []):
        if isinstance(s, dict) and "spec" not in s and old_spec.get(s.get("id")):
            s["spec"] = old_spec[s["id"]]
    new_truth["version"] = truth.get("version", 0)
    actor = auth.actor_of(x_admin_token)
    saved = save_truth(new_truth, actor=actor)
    result = {"truth": saved, "version": saved["version"]}
    # 保存真相源后自动发布 + 推送上线（可显式关闭，用于只存草稿）
    if body.get("auto_publish", True):
        try:
            result["publish"] = _publish_payload(saved, actor, note="auto-after-truth")
            if body.get("auto_push", True):
                result["push"] = _push_online(actor, note="truth v%s" % saved["version"])
        except HTTPException as e:
            result["publish"] = {"ok": False, "error": e.detail}
    return result


@router.post("/sync")
def sync_now(x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    import subprocess
    actor = auth.actor_of(x_admin_token)
    with auto_sync.DATA_LOCK:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "fetch_strategies.py")],
                           cwd=ROOT, capture_output=True, text=True, timeout=300)
    audit(actor, "sync", "fetch_strategies.py", "", {"rc": r.returncode})
    if r.returncode != 0:
        raise HTTPException(502, "同步失败: %s" % (r.stderr.strip() or r.stdout.strip())[:400])
    # 同步成功后自动推送受控产物上线，避免「先推送后同步」导致最新净值滞留在本地
    push_res = _push_online(actor, note="sync-auto-push")
    return {"ok": True, "log": (r.stdout.strip() or "").splitlines()[-6:], "push": push_res}


@router.post("/publish")
def publish_now(body: dict = None, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    body = body or {}
    actor = auth.actor_of(x_admin_token)
    res = _publish_payload(load_truth(), actor, note=body.get("note", "manual"))
    if body.get("push", True):
        res["push"] = _push_online(actor, note=body.get("note", "manual"))
    return res


@router.post("/push")
def push_now(body: dict = None, x_admin_token: str = Header(default="")):
    """仅推送受控文件上线（真相源已发布但 push 失败时的重试入口）。"""
    require_auth(x_admin_token)
    actor = auth.actor_of(x_admin_token)
    res = _push_online(actor, note=(body or {}).get("note", "manual-push"))
    if not res.get("pushed") and not res.get("detail"):
        raise HTTPException(502, res.get("error", "推送失败"))
    return res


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
    actor = auth.actor_of(x_admin_token)
    snap = pub.record_snapshot(payload, note="rollback to #%d" % seq,
                               published_by=actor)
    audit(actor, "rollback", "strategies.json", str(seq), {"snapshot": snap})
    return {"ok": True, "restored": seq, "snapshot": snap,
            "note": "已恢复发布产物；后续同步仍以 Git 真相源为准"}


@router.post("/heal")
def heal_now(body: dict = None, x_admin_token: str = Header(default="")):
    """手动触发一次自愈巡检（复用 backend/self_heal.py，不编造、不自动推送上线）。"""
    require_auth(x_admin_token)
    check_only = bool((body or {}).get("check_only", False))
    actor = auth.actor_of(x_admin_token)
    rep = self_heal.run(check_only=check_only)
    audit(actor, "heal", "self_heal_report.json", "",
          {"healthy": rep.get("healthy"), "healed": rep.get("healed"),
           "issues": len(rep.get("issues") or []), "check_only": check_only})
    rep["daemon"] = self_heal.daemon_status()
    return rep


@router.get("/audit")
def get_audit(limit: int = 100):
    return read_audit(limit)


def _run_sync(body, actor):
    import subprocess
    with auto_sync.DATA_LOCK:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "fetch_strategies.py")],
                           cwd=ROOT, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise HTTPException(502, "同步失败: %s" % (r.stderr.strip() or r.stdout.strip())[:400])
    lines = (r.stdout.strip() or "").splitlines()
    return {"ok": True, "log": lines[-6:], "summary": lines[-1] if lines else "同步完成"}


def _test_source(body, actor):
    """真实抓取指定数据源（不写正式产物、不写正式缓存），返回解析结果摘要验证配置可用性。"""
    src = body.get("source")
    if not src:
        sid = body.get("source_id")
        src = next((s for s in (load_truth().get("sources") or []) if s.get("id") == sid), None)
    if not src:
        raise HTTPException(400, "未找到数据源配置，请提供 source 或有效的 source_id")
    aid = adp.resolve_adapter_id(src)
    adapter = adp.ADAPTERS.get(aid)
    if not adapter:
        raise HTTPException(400, "未知适配器: %s" % aid)
    emap = adp.endpoints_for(src, adapter)
    if not emap:
        raise HTTPException(400, "该数据源未配置任何端点")
    base = (src.get("base_url") or "").strip()
    if not base or not (base.startswith("http://") or base.startswith("https://")):
        raise HTTPException(400, "请先填写有效的基址 base_url（以 http:// 或 https:// 开头，并以 / 结尾）")
    try:
        docs = {role: _fetch_json(base + ep) for role, ep in emap.items()}
        res = adp.build_from_docs(src, docs, False, None)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, "测试连接失败：%s" % (str(e)[:300]))
    return {
        "ok": True, "adapter": aid, "asOf": res.get("asOf"),
        "metrics": res.get("metrics"),
        "curve_points": len(res.get("curve") or []),
        "holding_count": len(res.get("holding") or []),
        "rebalance_count": len(res.get("rebalance") or []),
        "summary": "测试成功：asOf=%s，曲线 %d 点，年化 %s" % (
            res.get("asOf"), len(res.get("curve") or []), (res.get("metrics") or {}).get("annual")),
    }


def _rebuild_db(body, actor):
    con = sdb.connect()
    try:
        sdb.init_db(con)
        sdb.refresh(con)
    finally:
        con.close()
    return {"ok": True, "summary": "SQLite 本地缓存已从真相源+同步数据重建"}


def _rollback_action(body, actor):
    seq = int(body.get("seq") or 0)
    snaps = pub.load_json(pub.SNAPSHOTS, []) or []
    target = next((s for s in snaps if s.get("seq") == seq), None)
    if not target:
        raise HTTPException(404, "快照 #%s 不存在" % seq)
    payload = json.loads(target["payload_json"])
    payload["ts"] = pub.now_iso()
    pub.save_json(pub.OUT, payload)
    snap = pub.record_snapshot(payload, note="rollback to #%d" % seq, published_by=actor)
    return {"ok": True, "restored": seq, "snapshot": snap,
            "summary": "已回滚到快照 #%d（仅恢复发布产物，推送后上线）" % seq}


act.register("sync", "立即同步", _run_sync, "从源站重新抓取绩效/持仓/全量曲线并合并发布", "数据维护")
act.register("publish", "发布产物", lambda b, a: dict(_publish_payload(load_truth(), a, b.get("note", "action")),
                                                     summary="已发布本地发布产物"), "把真相源+同步数据渲染为前端产物", "发布上线")
act.register("push", "推送上线", lambda b, a: _push_online(a, b.get("note", "action-push")), "推送受控文件到 origin/main 触发 Actions 上线", "发布上线")
act.register("heal", "立即自愈", lambda b, a: self_heal.run(check_only=bool(b.get("check_only"))), "契约校验，损坏时按真相源重建产物", "数据维护")
act.register("test_source", "测试数据源", _test_source, "真实试抓数据源并预览解析指标，不落盘", "数据维护")
act.register("rebuild_db", "重建 SQLite 缓存", _rebuild_db, "本地 SQLite 缓存从真相源+同步数据全量重建", "数据维护")
act.register("rollback", "回滚到快照", _rollback_action, "按快照序号恢复发布产物（body.seq）", "回滚恢复", danger=True, confirm="确认回滚到指定快照？当前未推送改动会被覆盖。")


@router.get("/capabilities")
def capabilities(x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    return {
        "metrics": reg.METRICS,
        "default_layout": reg.DEFAULT_LAYOUT,
        "spec_preset_keys": reg.SPEC_PRESET_KEYS,
        "adapters": [{"id": k, "label": v["label"], "roles": v["roles"],
                      "default_endpoints": v["default_endpoints"]} for k, v in adp.ADAPTERS.items()],
        "actions": act.catalog(),
    }


@router.post("/actions/{name}")
def run_registered_action(name: str, body: dict = None, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    return act.run_action(name, body or {}, actor=auth.actor_of(x_admin_token), audit_fn=audit)


@router.post("/sources/test")
def test_source_endpoint(body: dict, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    return _test_source(body or {}, auth.actor_of(x_admin_token))


@router.get("/jobs")
def get_jobs(limit: int = 50, x_admin_token: str = Header(default="")):
    require_auth(x_admin_token)
    return act.list_jobs(limit)


@router.get("/ui", include_in_schema=False)
def admin_ui():
    if not os.path.exists(ADMIN_UI):
        raise HTTPException(404, "管理端页面不存在")
    return FileResponse(ADMIN_UI, media_type="text/html")
