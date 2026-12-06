-- 0002_task_results：任务结果全文持久化（dogfooding 发现 #1，issue #45）
-- 不动 §6.1 冻结的 tasks/audit_records DDL，增量新表（先例：papers，§6.1 v1.1）。
-- 审计记"回答完成了"（audit_records.summary ≤200 字），本表记"回答是什么"。

CREATE TABLE IF NOT EXISTS task_results (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT NOT NULL UNIQUE,
  result_json TEXT NOT NULL,
  created_at  INTEGER NOT NULL
);
