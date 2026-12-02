-- 0001_init：W2 端到端最小表集（技术设计 §6.1 冻结 DDL + papers 增量）
-- tasks / audit_records 为冻结 DDL；papers 为 F1 增量（§6.1 v1.1，2026-12-02）

CREATE TABLE IF NOT EXISTS tasks (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT NOT NULL UNIQUE,        -- ULID
  scene       TEXT NOT NULL,
  action      TEXT NOT NULL,
  args_json   TEXT NOT NULL DEFAULT '{}',
  state       TEXT NOT NULL DEFAULT 'PENDING',
  detail      TEXT,
  created_at  INTEGER NOT NULL,
  finished_at INTEGER
);

CREATE TABLE IF NOT EXISTS audit_records (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id    TEXT NOT NULL UNIQUE,
  task_id     TEXT,
  trace_id    TEXT NOT NULL,
  actor       TEXT NOT NULL DEFAULT 'u0',   -- 用户零号
  type        TEXT NOT NULL,                -- authz_deny/tool_call/token_usage/lifecycle/...
  target      TEXT,                         -- 集成名/接口路径
  summary     TEXT,                         -- 输入摘要（≤200字符，不落敏感内容）
  ok          INTEGER NOT NULL,             -- 0/1
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_task ON audit_records(task_id);
CREATE INDEX IF NOT EXISTS idx_audit_type_time ON audit_records(type, created_at);

-- F1 本地文献库（v1.1 增量）：agent 面 lifecycle.result_json 驱动登记
CREATE TABLE IF NOT EXISTS papers (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  arxiv_id    TEXT NOT NULL UNIQUE,
  title       TEXT NOT NULL,
  authors     TEXT,
  path        TEXT NOT NULL,                -- workspace/papers/ 下的落盘位置
  source      TEXT NOT NULL DEFAULT 'arxiv',
  task_id     TEXT NOT NULL,                -- 哪次任务引入（审计链锚点）
  created_at  INTEGER NOT NULL
);
