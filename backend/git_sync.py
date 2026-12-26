#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后台发布上线：把受控数据文件提交并推送到 origin/main，触发 Actions 自动同步。

约束（与 .github/workflows/update-strategies.yml 共用同一套受控文件口径）：
  - 只 add 受控文件，绝不把后台代码/本地临时改动一并提交；
  - 受控文件存在才 add，缺失跳过；
  - 用独立 git worktree 完成提交/对齐/推送，主工作区的未提交代码改动不会
    阻塞 rebase，也不被误提交；
  - 推送前 fetch + pull --rebase 对齐远端（GIT_EDITOR=true 防卡编辑器），
    冲突时中止 rebase 并如实报错，不编造、不静默、不反复重试（上限 2 次）；
  - 推送成功后由 Actions 以真相源为准重新同步绩效并发布上线。
"""

import os
import shutil
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTROLLED = [
    "admin/strategies.json",
    "data/strategies.json",
    "data/strategies_sync.json",
    "data/strategies_cache.json",
    "data/publish_snapshots.json",
    "data/admin_audit.jsonl",
]
MAX_REBASE = 2


def _run(args, cwd=None, timeout=180):
    env = os.environ.copy()
    env["GIT_EDITOR"] = "true"
    env["GIT_TERMINAL_PROMPT"] = "0"
    token = os.environ.get("STRAT_ADMIN_GIT_TOKEN", "").strip()
    cmd = ["git"]
    if token and args and args[0] in ("fetch", "pull", "push", "ls-remote"):
        # 用临时 http.extraheader 注入凭据，绝不写入 .git/config 或 remote URL
        import base64
        basic = base64.b64encode(("x-access-token:" + token).encode()).decode()
        cmd += ["-c", "http.https://github.com/.extraheader=Authorization: basic " + basic]
    return subprocess.run(cmd + list(args), cwd=cwd or ROOT,
                          capture_output=True, text=True, timeout=timeout, env=env)


def _err(r, what):
    return "%s 失败：%s" % (what, (r.stderr.strip() or r.stdout.strip() or "rc=%s" % r.returncode)[:400])


def pending_push():
    """本地受控文件内容是否与 origin/main 不一致（即仍待推送）。

    直接比对文件内容而非相对 HEAD 的 git status：主工作区的本地提交/审计追加
    只要已通过 worktree 推送到远端，就不应误报「待推送」。
    """
    existing = [p for p in CONTROLLED if os.path.exists(os.path.join(ROOT, p))]
    for p in existing:
        r = _run(["show", "origin/main:" + p])
        remote = r.stdout.encode("utf-8") if r.returncode == 0 else b""
        with open(os.path.join(ROOT, p), "rb") as f:
            local = f.read()
        if local != remote:
            return True
    return False


def _snapshot_controlled(existing):
    """读取受控文件当前内容到内存，供 worktree 落盘。"""
    out = {}
    for p in existing:
        with open(os.path.join(ROOT, p), "rb") as f:
            out[p] = f.read()
    return out


def push_controlled(note="admin publish"):
    """在独立 worktree 中提交并推送受控文件到 origin/main。返回 {pushed, commit, detail}。"""
    existing = [p for p in CONTROLLED if os.path.exists(os.path.join(ROOT, p))]
    r = _run(["fetch", "origin", "main"])
    if r.returncode != 0:
        raise RuntimeError(_err(r, "git fetch"))
    snapshot = _snapshot_controlled(existing)
    tmp = tempfile.mkdtemp(prefix="strat_push_")
    wt = os.path.join(tmp, "wt")
    try:
        r = _run(["worktree", "add", "--detach", wt, "origin/main"])
        if r.returncode != 0:
            raise RuntimeError(_err(r, "git worktree add"))
        # 只把受控文件写入 worktree，绝不触碰主工作区未提交的代码改动
        for p, blob in snapshot.items():
            dst = os.path.join(wt, p)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(blob)
        r = _run(["add", "--"] + list(snapshot.keys()), cwd=wt)
        if r.returncode != 0:
            raise RuntimeError(_err(r, "git add"))
        r = _run(["diff", "--cached", "--quiet"], cwd=wt)
        if r.returncode == 0:
            return {"pushed": False, "commit": "", "detail": "无待推送变更"}
        from backend import publish as pub
        msg = "chore: 后台发布 %s %s" % (note, pub.now_iso())
        r = _run(["commit", "-m", msg], cwd=wt)
        if r.returncode != 0:
            raise RuntimeError(_err(r, "git commit"))
        for _ in range(MAX_REBASE):
            r = _run(["pull", "--rebase", "origin", "main"], cwd=wt)
            if r.returncode == 0:
                break
            _run(["rebase", "--abort"], cwd=wt)
            raise RuntimeError(_err(r, "与远端合并冲突，已中止 rebase（未推送）"))
        r = _run(["push", "origin", "HEAD:main"], cwd=wt)
        if r.returncode != 0:
            raise RuntimeError(_err(r, "git push"))
        return {"pushed": True, "commit": msg, "detail": "已推送 origin/main，触发 Actions 同步上线"}
    finally:
        _run(["worktree", "remove", "--force", wt])
        shutil.rmtree(tmp, ignore_errors=True)
