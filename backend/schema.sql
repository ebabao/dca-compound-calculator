-- ============================================================================
-- 策略商城后台 · 数据库 schema（SQLite 兼容，可平滑迁 PostgreSQL）
-- 设计原则：
--   1) 数据库为唯一真相源；发布时渲染出与 data/strategies.json 完全一致的契约
--   2) 人工字段与同步字段分离，同步按 source_strategy_key upsert 不覆盖人工字段
--   3) 所有数值允许 NULL：缺失即 NULL，前端显示「—」，绝不编造
--   4) 时间统一 ISO 8601 UTC 字符串；JSON 数组列以文本存储
-- 运行：sqlite3 data/strategies.db < backend/schema.sql
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ---------- 1. 策略分组 ----------
CREATE TABLE IF NOT EXISTS strategy_groups (
  id          TEXT PRIMARY KEY,                 -- 如 'rotation'
  name        TEXT NOT NULL,                    -- 如 '轮动策略'
  source      TEXT,                             -- 来源标注，如 'ebabao.github.io'
  sort_order  INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

-- ---------- 2. 数据源 ----------
CREATE TABLE IF NOT EXISTS data_sources (
  id              TEXT PRIMARY KEY,             -- 如 'srn' / 'srnav'
  name            TEXT NOT NULL,                -- 如 '大类资产轮动 v1.4.2'
  base_url        TEXT NOT NULL,                -- 如 'https://ebabao.github.io/style-rotation-nav/data/'
  endpoints_json  TEXT NOT NULL DEFAULT '[]',   -- 需抓取的文件名列表，如 ["nav.json","signal.json","meta.json"]
  enabled         INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
  interval_min    INTEGER NOT NULL DEFAULT 1440,-- 同步间隔（分钟），默认每日
  timeout_sec     INTEGER NOT NULL DEFAULT 20,
  last_success_at TEXT,
  last_status     TEXT,                         -- ok / failed / cached
  cache_file      TEXT,                         -- 落盘缓存相对路径
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

-- ---------- 3. 策略主表（人工字段 + 展示治理 + 来源绑定 + 同步状态）----------
CREATE TABLE IF NOT EXISTS strategies (
  id                  TEXT PRIMARY KEY,         -- 内部主键，如 'SRN-v142'
  source_strategy_key TEXT UNIQUE,              -- 同步 upsert 业务键；纯手工策略为 NULL
  group_id            TEXT NOT NULL REFERENCES strategy_groups(id),
  source_id           TEXT REFERENCES data_sources(id),
  no                  TEXT NOT NULL,            -- 展示编号 '01'
  name                TEXT NOT NULL,            -- 卡名
  full_name           TEXT,                     -- 全称（详情抽屉）
  intro               TEXT,                     -- 两行简介
  keywords_json       TEXT NOT NULL DEFAULT '[]',
  indices_json        TEXT NOT NULL DEFAULT '[]',
  status              TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('draft','active','archived')),
  visible             INTEGER NOT NULL DEFAULT 1 CHECK(visible IN (0,1)),
  sort_order          INTEGER NOT NULL DEFAULT 0,
  version             INTEGER NOT NULL DEFAULT 1,   -- 乐观锁
  as_of               TEXT,                     -- 数据日期
  url                 TEXT,                     -- 源站跳转链接
  cached              INTEGER NOT NULL DEFAULT 0 CHECK(cached IN (0,1)),
  cached_date         TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);

-- ---------- 4. 当前绩效指标（同步字段，一策略一行）----------
CREATE TABLE IF NOT EXISTS strategy_metrics (
  strategy_id TEXT PRIMARY KEY REFERENCES strategies(id) ON DELETE CASCADE,
  annual      REAL,                             -- 年化收益 %
  max_dd      REAL,                             -- 最大回撤 %
  sharpe      REAL,                             -- 夏普比率
  calmar      REAL,                             -- 卡玛比率
  total       REAL,                             -- 累计收益 %
  ytd         REAL,                             -- 今年以来 %
  r1y         REAL,                             -- 近1年 %
  r3y         REAL,                             -- 近3年 %
  as_of       TEXT,
  updated_at  TEXT NOT NULL
);

-- ---------- 5. 当前持仓明细 ----------
CREATE TABLE IF NOT EXISTS strategy_holdings (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
  name        TEXT,                             -- 标的名
  weight      TEXT,                             -- 权重展示串，如 '100.00%'
  cum_pnl     TEXT,                             -- 累计盈亏展示串，缺失 NULL
  sort_order  INTEGER NOT NULL DEFAULT 0
);

-- ---------- 6. 最近调仓记录 ----------
CREATE TABLE IF NOT EXISTS strategy_rebalances (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
  date        TEXT,                             -- 调仓日期
  summary     TEXT,                             -- 调仓摘要
  sort_order  INTEGER NOT NULL DEFAULT 0
);

-- ---------- 7. 累计收益曲线（抽样点，JSON 列）----------
CREATE TABLE IF NOT EXISTS strategy_curves (
  strategy_id TEXT PRIMARY KEY REFERENCES strategies(id) ON DELETE CASCADE,
  points_json TEXT NOT NULL DEFAULT '[]',       -- [{"date":"YYYY-MM-DD","v":12.34}, ...]
  point_count INTEGER NOT NULL DEFAULT 0,
  updated_at  TEXT NOT NULL
);

-- ---------- 8. 同步日志 ----------
CREATE TABLE IF NOT EXISTS sync_logs (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id    TEXT REFERENCES data_sources(id) ON DELETE SET NULL,
  started_at   TEXT NOT NULL,
  finished_at  TEXT,
  status       TEXT NOT NULL CHECK(status IN ('ok','failed','cached')),
  used_cache   INTEGER NOT NULL DEFAULT 0 CHECK(used_cache IN (0,1)),
  cache_date   TEXT,
  strategy_cnt INTEGER NOT NULL DEFAULT 0,
  error        TEXT,
  duration_ms  INTEGER
);

-- ---------- 9. 发布快照（幂等 + 一键回滚）----------
CREATE TABLE IF NOT EXISTS publish_snapshots (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  content_hash    TEXT NOT NULL UNIQUE,         -- payload_json 的 sha256，同内容不重复发布
  payload_json    TEXT NOT NULL,                -- 完整 strategies.json 内容
  strategy_count  INTEGER NOT NULL DEFAULT 0,
  as_of           TEXT,
  published_by    TEXT,
  published_at    TEXT NOT NULL,
  note            TEXT                          -- 如 'rollback to #12'
);

-- ---------- 10. 管理员 ----------
CREATE TABLE IF NOT EXISTS admin_users (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  username    TEXT NOT NULL UNIQUE,
  token_hash  TEXT NOT NULL,                    -- 口令/令牌哈希，不存明文
  role        TEXT NOT NULL DEFAULT 'admin' CHECK(role IN ('admin','viewer')),
  active      INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  created_at  TEXT NOT NULL
);

-- ---------- 11. 操作审计 ----------
CREATE TABLE IF NOT EXISTS audit_logs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  actor       TEXT NOT NULL,
  action      TEXT NOT NULL,                    -- create/update/status/reorder/sync/publish/rollback/delete
  entity      TEXT,                             -- strategies / data_sources / publish_snapshots
  entity_id   TEXT,
  detail_json TEXT,                             -- 变更前后摘要
  created_at  TEXT NOT NULL
);

-- ---------- 索引 ----------
CREATE INDEX IF NOT EXISTS idx_strategies_publish
  ON strategies(status, visible, sort_order, no);
CREATE INDEX IF NOT EXISTS idx_strategies_group
  ON strategies(group_id);
CREATE INDEX IF NOT EXISTS idx_strategies_source
  ON strategies(source_id);
CREATE INDEX IF NOT EXISTS idx_holdings_strategy
  ON strategy_holdings(strategy_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_rebalances_strategy
  ON strategy_rebalances(strategy_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_synclogs_source_time
  ON sync_logs(source_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_time
  ON audit_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_snapshots_time
  ON publish_snapshots(published_at DESC);

-- ---------- 初始种子分组 ----------
INSERT OR IGNORE INTO strategy_groups (id, name, source, sort_order, created_at, updated_at)
VALUES ('rotation', '轮动策略', 'ebabao.github.io', 0,
        strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now'));
