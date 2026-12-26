#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台动作注册表与任务运行记录（扩展性核心）。

设计：
  - 新后台能力通过 register(name, label, handler, ...) 声明即可：
      · 自动出现在 GET /api/admin/capabilities 的动作清单；
      · 自动暴露 POST /api/admin/actions/{name} 执行入口；
      · 自动写入任务运行记录 data/admin_jobs.json（本地状态，不入 Git）与审计回调；
      · 统一鉴权（需登录会话/STRAT_ADMIN_TOKEN）、异常转 HTTP 422/500、计时统计。
  - handler 统一签名：handler(body: dict, actor: str) -> dict（可 JSON 序列化）。
  - 延迟导入业务函数，兼容测试中 patch 的模块级对象。
"""

import json
import os
import time
import traceback
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS_FILE = os.path.join(ROOT, "data", "admin_jobs.json")
MAX_JOBS = 100

_ACTIONS = {}  # name -> {"name","label","desc","group","danger","confirm","handler"}


def register(name, label, handler, desc="", group="数据维护", danger=False, confirm=None):
    _ACTIONS[name] = {
        "name": name, "label": label, "desc": desc or label,
        "group": group, "danger": bool(danger), "confirm": confirm,
        "handler": handler,
    }


def catalog():
    """返回供管理端动态渲染的公开动作描述（不含 handler）。"""
    out = []
    for a in _ACTIONS.values():
        out.append({k: a[k] for k in ("name", "label", "desc", "group", "danger", "confirm")})
    return out


def _load_jobs():
    try:
        with open(JOBS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("jobs") if isinstance(d, dict) and isinstance(d.get("jobs"), list) else []
    except Exception:
        return []


def list_jobs(limit=50):
    return _load_jobs()[:max(1, min(int(limit), MAX_JOBS))]


def record_job(action, actor, ok, summary, duration_ms, error=None):
    jobs = _load_jobs()
    jobs.insert(0, {
        "ts": datetime.now(timezone.utc).isoformat(),
        "action": action, "actor": actor, "ok": bool(ok),
        "summary": str(summary or "")[:300],
        "duration_ms": int(duration_ms),
        "error": (str(error)[:300] if error else None),
    })
    jobs = jobs[:MAX_JOBS]
    os.makedirs(os.path.dirname(JOBS_FILE), exist_ok=True)
    tmp = JOBS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"jobs": jobs}, f, ensure_ascii=False)
    os.replace(tmp, JOBS_FILE)


def run_action(name, body=None, actor="admin", audit_fn=None):
    from fastapi import HTTPException
    a = _ACTIONS.get(name)
    if not a:
        raise HTTPException(404, "未知动作: %s" % name)
    body = body or {}
    t0 = time.time()
    ok, summary, err = False, "", None
    try:
        result = a["handler"](body, actor)
        ok = True
        if isinstance(result, dict):
            summary = result.get("summary") or result.get("detail") or result.get("message") or "执行完成"
            if not isinstance(summary, str):
                summary = json.dumps(summary, ensure_ascii=False)[:300]
        else:
            summary = str(result)[:300]
    except HTTPException as e:
        err = str(e.detail)
        raise
    except Exception as e:
        err = str(e)[:300] or repr(e)
        traceback.print_exc()
        raise HTTPException(500, "动作 %s 执行失败：%s" % (name, err))
    finally:
        dur = int((time.time() - t0) * 1000)
        try:
            record_job(name, actor, ok, summary if ok else err, dur, error=err)
        except Exception:
            pass
        if audit_fn is not None:
            try:
                audit_fn(actor, "action:" + name, "jobs", "", {"ok": ok, "summary": summary if ok else err})
            except Exception:
                pass
    return result
