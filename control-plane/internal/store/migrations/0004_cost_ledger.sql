-- 0004_cost_ledger：成本台账表（判据④对账数据源 + W7 面板图表数据源）
-- 补漏：InsertCostLedger 自引入起就没有对应迁移，生产环境每条 token_usage
-- 事件都静默报 "insert cost ledger failed"（errors 只进日志，判据④读的是
-- audit_records.tokens_* 所以无人察觉——W7 面板做成本图表时才暴露）。

CREATE TABLE IF NOT EXISTS cost_ledger (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id      TEXT NOT NULL,             -- 哪次任务产生（审计链锚点）
  model        TEXT NOT NULL,             -- 计费模型
  tokens_in    INTEGER NOT NULL DEFAULT 0,
  tokens_out   INTEGER NOT NULL DEFAULT 0,
  price_micro  INTEGER NOT NULL DEFAULT 0, -- 微美元（1e6 = $1）
  created_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cost_task ON cost_ledger(task_id);
CREATE INDEX IF NOT EXISTS idx_cost_model ON cost_ledger(model);
