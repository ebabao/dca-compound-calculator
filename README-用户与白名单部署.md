# 用户注册登录与白名单会员系统 · 部署与使用指南

本项目新增了一套独立的用户账户与白名单权限体系，用于控制「策略商城」中 **当前持仓**、**最新调仓** 两个核心模块（含策略详情内的持仓/调仓明细）。

## 1. 功能概览

| 模块 | 游客（未登录） | 已登录普通用户（非白名单） | 白名单会员 |
|---|---|---|---|
| 首页 / 计算器 / 打卡 / 我的 | ✅ 可用 | ✅ 可用 | ✅ 可用 |
| 策略商城「策略」「业绩」Tab | ✅ 公开 | ✅ 公开 | ✅ 公开 |
| 策略商城「当前持仓」Tab | 🔒 显示会员解锁卡片 | 🔒 显示会员解锁卡片 | ✅ 显示全部策略持仓 |
| 策略商城「最新调仓」Tab | 🔒 显示会员解锁卡片 | 🔒 显示会员解锁卡片 | ✅ 显示全部策略调仓 |
| 策略详情页内持仓/调仓明细 | 🔒 锁定 | 🔒 锁定 | ✅ 解锁 |

- **底部菜单**：由 4 项改为 5 项（首页、计算器、打卡、策略、**我的**）。
- **我的页面**：登录 / 注册入口、账户头像与会员徽章、白名单权限状态、刷新会员状态、修改密码、接口服务地址设置、退出登录。
- **管理后台**：访问 `/admin`（原 `/api/admin/ui` 仍可用），新增「用户与白名单」标签页，支持：
  - 按用户名搜索、按「全部 / 仅白名单」筛选；
  - 单个或批量「加入白名单」「移出白名单」；
  - 保存备注、重置密码（自动吊销该用户旧会话）、删除用户。

## 2. 架构与防泄露设计

- **用户数据库**：`data/users.db`（SQLite，独立于策略缓存库，不会随策略刷新被重建）。
  - 密码：PBKDF2-HMAC-SHA256 20 万次迭代加盐哈希，绝不存明文。
  - 会话：随机 Bearer Token（数据库只存 SHA-256 摘要），有效期 30 天；改密/重置密码自动失效旧 Token。
  - 登录限流：同一用户名 60 秒内连续失败 10 次后暂时拒绝登录。
- **持仓与调仓数据不落公网**：
  - `backend/publish.py` 默认输出的公开 `data/strategies.json` 中 `holding` / `rebalance` 恒为空数组；
  - 原始同步数据保存在服务端本地 `data/strategies_sync.json`（已移出 Git 跟踪并加入 `.gitignore`），GitHub Actions 不再把它提交到公开仓库；
  - 服务端同源托管 `/data/{filename}` 采用严格白名单，外部直接请求 `strategies_sync.json` 或 `users.db` 一律返回 404；
  - 白名单会员的持仓/调仓只通过 `GET /api/member/strategies`（需 Bearer Token 且后端校验 `is_whitelisted`）返回，且前端**只存内存、不写 localStorage**，退出登录或非会员身份立即清空。

## 3. 启动独立后端服务（推荐方式）

GitHub Pages 是纯静态托管，不能运行 Python 接口。因此**完整的登录与白名单功能需要把后端跑在任意一台可联网的服务器/电脑/容器上**（本机、云服务器、Railway、Render、Docker 等均可）。

```bash
pip install -r requirements.txt

# 必设：管理后台令牌（用于进入管理后台修改白名单）
export STRAT_ADMIN_TOKEN="请换成一段足够复杂的随机字符串"

# 可选：管理员用户名（逗号分隔，仅用于在前端「我的」页标识管理员身份）
export DCA_ADMIN_USERS="admin"

# 启动（前端 index.html、公开 JSON、管理后台、API 全部同源托管在 8766 端口）
python3 server.py
# 等价于：uvicorn server:app --host 0.0.0.0 --port 8766
```

启动后直接访问：
- 前台：`http://服务器IP:8766/app` （推荐直接分享这个地址，前后端同源，开箱即用，无需任何配置）
- 管理后台：`http://服务器IP:8766/admin` （输入 `STRAT_ADMIN_TOKEN` → 切到「用户与白名单」）

> 生产环境建议在前面套一层 Nginx / Caddy 开启 HTTPS，并将 `8766` 反代出去。记得持久化挂载 `data/users.db` 与 `data/strategies_sync.json` 所在的 `data/` 目录。

## 4. 前端仍挂在 GitHub Pages 上时如何连接后端

如果你希望前台继续用 GitHub Pages 的域名访问，而后端部署在另一台服务器：

1. 后端按上面第 3 步启动（CORS 已放开 `GET/POST/PUT/DELETE/OPTIONS`）。
2. 用户在浏览器打开：`https://ebabao.github.io/dca-compound-calculator/?api=https://你的后端域名`
   - 首次带 `?api=` 访问后，地址会自动记住在 localStorage，后续正常访问 `https://ebabao.github.io/dca-compound-calculator/` 也会自动连该后端。
   - 也可以在「我的 → 接口服务地址」（或会员弹窗底部的「设置接口服务地址」）里手动填写/修改。

## 5. 给用户开通白名单的标准流程

1. 用户在「我的」页点击「注册新账户」，注册后默认是普通账户（持仓/调仓仍锁定）。
2. 你在管理后台 `/admin` →「用户与白名单」找到该用户名，点「加入白名单」（可填备注，支持批量勾选）。
3. 用户在「我的」页点「刷新会员状态」（或直接重新进入「当前持仓」Tab），立即解锁，无需重新登录。

## 6. 测试

```bash
python3 -m unittest discover -s tests -p "test_*.py"
```

其中 `tests/test_users.py` 覆盖注册、登录、重复注册拦截、会话鉴权、非白名单 403、加白后访问持仓/调仓、改密后会话轮换、移出白名单后立即恢复 403、注销 Token 失效、公开 JSON 不含持仓/调仓字段等。

## 7. 安全提醒

`data/strategies_sync.json` 在历史早期曾被提交进公开仓库 `dca-compound-calculator` 的 Git 历史记录（当前版本已删除并停止跟踪）。如果你介意历史提交里的旧持仓记录被翻到，可以在 GitHub 上把该仓库设为私有，或联系仓库管理员清理 Git 历史。
