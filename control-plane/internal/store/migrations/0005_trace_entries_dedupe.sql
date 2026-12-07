-- 0005_trace_entries_dedupe：F4 溯源索引幂等化（issue #47）
-- 现象：trace/scan 重复执行时全量条目重复 INSERT，索引无限膨胀（实测 3 次扫描
-- 118k 行），同值候选爆炸是 #48（result_json 184MB 撑爆 gRPC）的导火索。
-- 修法：存量去重（保留最早 id）+ 唯一索引约束增量。幂等键 = (run_id, file_path,
-- line_no, value_text)——同一行同一数字在同一运行批次里就是同一条事实，重复
-- 扫描应命中约束被忽略，而不是再插一份。

DELETE FROM trace_entries WHERE id NOT IN (
  SELECT MIN(id) FROM trace_entries
  GROUP BY run_id, file_path, line_no, value_text
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_trace_unique
  ON trace_entries(run_id, file_path, line_no, value_text);
