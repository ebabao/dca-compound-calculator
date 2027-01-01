#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略数据自动同步守护。

背景：动态服务（公网 /app 与本地 3000）读取本机 data/strategies.json，而云端
Actions 每日同步只更新仓库与 Pages；运行环境重启或长期在线时，本机数据会落后。
本守护在服务启动后延迟执行一次同步，之后定时（默认 6 小时）重新抓取源站，
使动态服务与静态站保持同一数据日期。

原则：复用既有 scripts/fetch_strategies.py（失败时不写产物、保留旧数据），
     只更新本地数据，不越权推送 Git；失败仅记录状态，下轮重试。
配置：STRAT_AUTO_SYNC_INTERVAL 秒（默认 21600，<=0 关闭）
     STRAT_AUTO_SYNC_DELAY 首次同步延迟秒（默认 10）
"""
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "fetch_strategies.py")
DEFAULT_INTERVAL = 6 * 3600
DEFAULT_DELAY = 10

# 与自愈线程共用，避免抓取写入与自愈重建同时进行
DATA_LOCK = threading.RLock()
_STATE_LOCK = threading.Lock()
_STOP = threading.Event()
STATE = {
    "running": False,
    "interval": DEFAULT_INTERVAL,
    "initial_delay": DEFAULT_DELAY,
    "runs": 0,
    "ok_runs": 0,
    "last_run": None,
    "last_ok": None,
    "last_error": None,
    "last_duration_sec": None,
}


def _env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _under_test():
    argv = (sys.argv[0] or "").lower()
    return "unittest" in argv or "pytest" in argv


def status():
    with _STATE_LOCK:
        return dict(STATE)


def sync_once():
    """执行一次同步；成功返回 (True, None)，失败返回 (False, 错误摘要)。"""
    started = time.time()
    ok, err = False, None
    try:
        with DATA_LOCK:
            r = subprocess.run(
                [sys.executable, SCRIPT],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=300,
            )
        if r.returncode == 0:
            ok = True
        else:
            lines = ((r.stderr or "") + "\n" + (r.stdout or "")).strip().splitlines()
            err = (lines[-1] if lines else "同步脚本退出码 %d" % r.returncode)[:300]
    except Exception as e:  # 超时、解释器异常等，均保留旧数据
        err = ("%s: %s" % (type(e).__name__, e))[:300]
    duration = round(time.time() - started, 2)
    with _STATE_LOCK:
        STATE["runs"] += 1
        if ok:
            STATE["ok_runs"] += 1
        STATE["last_run"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        STATE["last_ok"] = ok
        STATE["last_error"] = err
        STATE["last_duration_sec"] = duration
    return ok, err


def start_daemon(interval=None, initial_delay=None):
    """启动后台同步守护（幂等）。interval<=0 或测试进程不启动。"""
    if interval is None:
        interval = _env_int("STRAT_AUTO_SYNC_INTERVAL", DEFAULT_INTERVAL)
    if initial_delay is None:
        initial_delay = _env_int("STRAT_AUTO_SYNC_DELAY", DEFAULT_DELAY)
    if interval <= 0 or _under_test():
        return False
    initial_delay = max(0, initial_delay)
    with _STATE_LOCK:
        if STATE["running"]:
            return True
        STATE["running"] = True
        STATE["interval"] = interval
        STATE["initial_delay"] = initial_delay
    _STOP.clear()

    def _loop():
        try:
            if _STOP.wait(initial_delay):
                return
            while not _STOP.is_set():
                sync_once()
                if _STOP.wait(interval):
                    break
        finally:
            with _STATE_LOCK:
                STATE["running"] = False

    threading.Thread(target=_loop, name="strat-auto-sync", daemon=True).start()
    return True


def stop_daemon():
    _STOP.set()
    with _STATE_LOCK:
        STATE["running"] = False
