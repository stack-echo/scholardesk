-- 0003_trace_entries：F4 数字溯源索引（issue #26）
-- 不动 §6.1 冻结 DDL，增量新表（先例：papers 0001 v1.1 / task_results 0002）。
-- 每个数字一行：值（原文+归一化）→ 文件:行 → 哪次运行/哪次任务产生。
-- 抽取与比对是确定性代码（agent-plane/tracelib.py，零 token）；LLM 只做归属判断（#27）。

CREATE TABLE IF NOT EXISTS trace_entries (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT NOT NULL,            -- 哪次扫描任务抽取（审计链锚点）
  run_id      TEXT NOT NULL,            -- 哪次运行产生（默认=文件 mtime 批次，可被显式声明覆盖）
  file_path   TEXT NOT NULL,
  line_no     INTEGER NOT NULL,
  value_text  TEXT NOT NULL,            -- 原文数字串（如 "92.4%"、"3.2e-4"）
  value_real  REAL NOT NULL,            -- 归一化值（0.924、0.00032）
  context     TEXT NOT NULL DEFAULT '', -- 行内上下文（≤200 字符）
  created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trace_value ON trace_entries(value_real);
CREATE INDEX IF NOT EXISTS idx_trace_file ON trace_entries(file_path);
