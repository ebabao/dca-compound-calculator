#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自愈服务 + 业务逻辑迭代自检（受控、可验证、不编造）。

自愈范围（数据层，自动执行）：
  1) data/strategies.json 损坏/缺失/字段契约不符 → 用 Git 真相源 + 同步数据重建真实产物；
  2) 真相源与发布产物 active 策略集合不一致 → 按真相源重新发布；
  3) 同步数据缺口 → 仅标记告警，绝不编造或用占位值填补。

自我进化（业务逻辑层，只出报告与建议，不自动改核心代码）：
  - 统计源站覆盖率、指标缺失率、缓存兜底次数、数据新鲜度；
  - 发现缺失字段/过期数据/异常回撤等，产出可执行的迭代建议到
    data/self_heal_report.json，供人工确认后按受控 PR 迭代。

运行：python3 backend/self_heal.py [--check-only]
"""

import json
import math
import os
import sys
import threading
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import auto_sync, publish as pub  # noqa: E402

REPORT = os.path.join(ROOT, "data", "self_heal_report.json")
REQUIRED = ["id", "group", "no", "name", "intro", "metrics", "holding", "rebalance",
            "curve", "asOf", "source", "url", "cached", "cachedDate"]


def valid_number(v):
    return v is None or (isinstance(v, (int, float)) and math.isfinite(v))


def check_contract(payload, truth):
    """返回契约/一致性问题列表（空列表表示健康）。"""
    issues = []
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return ["发布产物不是合法 ok=true 对象"]
    if not isinstance(payload.get("strategies"), list):
        return ["发布产物缺少 strategies 列表"]
    if not isinstance(payload.get("groups"), list):
        issues.append("发布产物缺少 groups 列表")

    expected = {s["id"] for s in (truth.get("strategies") or [])
                if s.get("status") == "active" and s.get("visible", 1) == 1}
    actual = {s.get("id") for s in payload["strategies"]}
    if actual != expected:
        issues.append("active 策略集合与真相源不一致: 发布=%s 真相源=%s" % (sorted(actual), sorted(expected)))

    for s in payload["strategies"]:
        sid = s.get("id") or "?"
        miss = [k for k in REQUIRED if k not in s]
        if miss:
            issues.append("%s 缺少契约字段: %s" % (sid, ",".join(miss)))
        m = s.get("metrics") or {}
        for k in ("annual", "maxDD", "sharpe", "calmar", "total", "ytd", "r1y", "r3y"):
            if not valid_number(m.get(k)):
                issues.append("%s 指标 %s 非有限数" % (sid, k))
        c = s.get("curve") or []
        if c and len(c) < 2:
            issues.append("%s 曲线点数不足: %d" % (sid, len(c)))
        # 纯手工策略无同步数据时允许 asOf 为空（前台显示「—」，不编造）
        if not s.get("asOf") and (s.get("curve") or (s.get("metrics") or {}).get("annual") is not None):
            issues.append("%s 有数据但缺少数据日期 asOf" % sid)
        if s.get("holding") or s.get("rebalance"):
            issues.append("%s 公开产物包含未脱敏的持仓/调仓数据" % sid)
    return issues


def diagnose(truth, sync_map, payload, issues):
    """产出可执行的业务迭代建议（只诊断，不改代码、不编造数据）。"""
    advices = []
    # 1) 指标缺失率
    for s in payload.get("strategies") or []:
        m = s.get("metrics") or {}
        missing = [k for k in ("annual", "maxDD", "sharpe", "calmar", "ytd", "r1y", "r3y") if m.get(k) is None]
        if missing:
            advices.append({
                "type": "metric_coverage", "target": s.get("id"),
                "message": "指标缺失 %s；源站未提供则维持「—」，若源站已上线对应字段可扩展解析器" % ",".join(missing)})
    # 2) 缓存兜底
    cached = [s.get("id") for s in payload.get("strategies") or [] if s.get("cached")]
    if cached or payload.get("errors"):
        advices.append({
            "type": "cache_fallback", "target": ",".join(cached or payload.get("errors") or []),
            "message": "存在缓存兜底（%s）；检查源站可达性，缓存超 7 天将自动剔除" % (payload.get("errors") or cached)})
    # 3) 数据新鲜度
    as_of = payload.get("asOf") or ""
    if as_of:
        try:
            age = (datetime.now(timezone.utc).date() - datetime.strptime(as_of[:10], "%Y-%m-%d").date()).days
            if age > 7:
                advices.append({
                    "type": "stale_data", "target": "all",
                    "message": "最新数据日期 %s 距今 %d 天，建议检查源站更新节奏" % (as_of, age)})
        except ValueError:
            advices.append({"type": "bad_date", "target": "all", "message": "asOf 格式异常: %s" % as_of})
    # 4) 真相源策略未绑定数据源（纯手工策略，需人工维护同步）
    bound = {s.get("source_id") for s in truth.get("strategies") or []}
    for s in truth.get("strategies") or []:
        if not s.get("source_id"):
            advices.append({
                "type": "manual_strategy", "target": s.get("id"),
                "message": "纯手工策略无数据源绑定，绩效字段需人工维护或后续接入解析器"})
    # 5) 同步数据是否有孤儿键（源站已下线或真相源删了策略）
    truth_keys = {s.get("source_strategy_key") or s["id"] for s in truth.get("strategies") or []}
    orphan = set(sync_map.keys()) - truth_keys
    if orphan:
        advices.append({
            "type": "orphan_sync", "target": ",".join(sorted(orphan)),
            "message": "同步数据存在真相源未引用的键，可在确认后清理"})
    return advices


def run(check_only=False):
    # 与自动同步互斥，避免抓取写产物与自愈重建并发
    with auto_sync.DATA_LOCK:
        return _run_locked(check_only)


def _run_locked(check_only=False):
    truth = pub.load_json(pub.TRUTH)
    sync_map = pub.load_json(pub.SYNC, {}) or {}
    payload = pub.load_json(pub.OUT)
    issues = check_contract(payload, truth) if payload else ["发布产物缺失"]
    healed = False

    if issues and not check_only:
        # 用真实数据重建，不编造；同步数据缺失时按真相源渲染（缺失字段 None）
        payload = pub.render(truth, sync_map)
        issues = check_contract(payload, truth)
        pub.save_json(pub.OUT, payload)
        pub.record_snapshot(payload, note="self-heal rebuild", published_by="self_heal")
        healed = True

    advices = diagnose(truth, sync_map, payload or {}, issues)
    report = {
        "ts": pub.now_iso(),
        "healthy": len(issues) == 0,
        "healed": healed,
        "issues": issues,
        "advices": advices,
        "as_of": (payload or {}).get("asOf"),
        "strategy_count": len((payload or {}).get("strategies") or []),
    }
    pub.save_json(REPORT, report)
    return report


# ---- 常驻自动修复守护（受控、幂等、只修数据层，绝不自动推送上线）----
DAEMON = {
    "running": False,
    "interval": 300,
    "last_run": None,
    "last_result": None,
    "runs": 0,
    "heals": 0,
    "last_error": None,
}
_daemon_lock = threading.Lock()


def daemon_status():
    """返回守护线程运行态 + 最近一次自愈报告摘要。"""
    report = pub.load_json(REPORT) or {}
    with _daemon_lock:
        d = dict(DAEMON)
    return {
        "running": d["running"],
        "interval": d["interval"],
        "runs": d["runs"],
        "heals": d["heals"],
        "last_run": d["last_run"],
        "last_error": d["last_error"],
        "healthy": report.get("healthy"),
        "healed": report.get("healed"),
        "issues": report.get("issues") or [],
        "advices": report.get("advices") or [],
        "report_ts": report.get("ts"),
        "as_of": report.get("as_of"),
    }


def start_daemon(interval=None):
    """启动后台常驻自愈巡检线程（幂等）。interval<=0 表示不启动。"""
    if interval is None:
        try:
            interval = int(os.environ.get("STRAT_HEAL_INTERVAL", "300"))
        except ValueError:
            interval = 300
    if interval <= 0:
        DAEMON["running"] = False
        DAEMON["interval"] = interval
        return False
    with _daemon_lock:
        if DAEMON["running"]:
            return True
        DAEMON["running"] = True
        DAEMON["interval"] = interval

    def _loop():
        first = True
        while True:
            if not first:
                time.sleep(interval)
            first = False
            try:
                rep = run()
                with _daemon_lock:
                    DAEMON["runs"] += 1
                    DAEMON["last_run"] = rep.get("ts")
                    DAEMON["last_result"] = {"healthy": rep.get("healthy"), "healed": rep.get("healed")}
                    if rep.get("healed"):
                        DAEMON["heals"] += 1
                    DAEMON["last_error"] = None
            except Exception as e:
                with _daemon_lock:
                    DAEMON["last_error"] = str(e)[:300]

    t = threading.Thread(target=_loop, name="self-heal-daemon", daemon=True)
    t.start()
    return True


if __name__ == "__main__":
    check_only = "--check-only" in sys.argv
    r = run(check_only=check_only)
    print("自愈检查: healthy=%s healed=%s issues=%d advices=%d" % (
        r["healthy"], r["healed"], len(r["issues"]), len(r["advices"])))
    for i in r["issues"]:
        print("  [问题]", i)
    for a in r["advices"]:
        print("  [建议]", a["type"], a["target"], "->", a["message"])
    sys.exit(0 if r["healthy"] else 1)
