package store

import (
	"fmt"
	"path/filepath"
	"testing"
	"time"
)

func openTmp(t *testing.T) *DB {
	t.Helper()
	db, err := Open(filepath.Join(t.TempDir(), "rw.db"))
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { db.Close() })
	return db
}

func TestTaskLifecycle(t *testing.T) {
	db := openTmp(t)
	task := &Task{TaskID: "01JT", Scene: "lit-workflow", Action: "search", ArgsJSON: `{"query":"x"}`}
	if err := db.InsertTask(task); err != nil {
		t.Fatalf("insert: %v", err)
	}
	got, err := db.GetTask("01JT")
	if err != nil {
		t.Fatalf("get: %v", err)
	}
	if got.State != "PENDING" {
		t.Fatalf("want PENDING, got %s", got.State)
	}
	if err := db.MarkRunning("01JT"); err != nil {
		t.Fatalf("mark running: %v", err)
	}
	if err := db.FinishTask("01JT", "DONE", "ok"); err != nil {
		t.Fatalf("finish: %v", err)
	}
	got, _ = db.GetTask("01JT")
	if got.State != "DONE" || !got.FinishedAt.Valid {
		t.Fatalf("want DONE with finished_at, got %+v", got)
	}
	// 终态不可逆
	if err := db.FinishTask("01JT", "FAILED", "x"); err == nil {
		t.Fatal("finished task must not transition")
	}
}

func TestAuditAppendOnly(t *testing.T) {
	db := openTmp(t)
	a := &Audit{EventID: "e1", TaskID: "t1", TraceID: "tr1", Type: "tool_call", Target: "arxiv-mcp", Summary: "s", OK: true}
	if err := db.InsertAudit(a); err != nil {
		t.Fatalf("insert audit: %v", err)
	}
	// event_id 唯一：重复事件拒绝（幂等防线）
	if err := db.InsertAudit(a); err == nil {
		t.Fatal("duplicate event_id must be rejected")
	}
}

func TestPapersIdempotent(t *testing.T) {
	db := openTmp(t)
	p := &Paper{ArxivID: "2401.00001", Title: "T", Authors: "A", Path: "workspace/papers/x.pdf", TaskID: "t1"}
	if err := db.InsertPaper(p); err != nil {
		t.Fatalf("insert: %v", err)
	}
	if err := db.InsertPaper(p); err != nil { // 重试幂等
		t.Fatalf("re-insert must be idempotent: %v", err)
	}
	papers, err := db.ListPapers()
	if err != nil || len(papers) != 1 {
		t.Fatalf("want 1 paper, got %d err=%v", len(papers), err)
	}
}

func TestTaskResultRoundtrip(t *testing.T) {
	db := openTmp(t)
	task := &Task{TaskID: "01JR", Scene: "qa", Action: "ask", ArgsJSON: `{}`}
	if err := db.InsertTask(task); err != nil {
		t.Fatalf("insert: %v", err)
	}
	// 无结果时查询返回 sql.ErrNoRows（gateway 据此安静省略字段）
	if _, err := db.GetTaskResult("01JR"); err == nil {
		t.Fatal("want error for missing result")
	}
	if err := db.SaveTaskResult("01JR", `{"answer":"28.4 BLEU"}`); err != nil {
		t.Fatalf("save: %v", err)
	}
	got, err := db.GetTaskResult("01JR")
	if err != nil || got != `{"answer":"28.4 BLEU"}` {
		t.Fatalf("roundtrip: %q %v", got, err)
	}
	// 崩溃重投幂等：同 task_id 重存是替换不是报错
	if err := db.SaveTaskResult("01JR", `{"answer":"v2"}`); err != nil {
		t.Fatalf("re-save: %v", err)
	}
	got, _ = db.GetTaskResult("01JR")
	if got != `{"answer":"v2"}` {
		t.Fatalf("want replaced, got %q", got)
	}
}

func TestTraceEntriesRoundtrip(t *testing.T) {
	db := openTmp(t)
	entries := []TraceEntry{
		{TaskID: "t1", RunID: "r1", FilePath: "exp/train.log", LineNo: 3, ValueText: "28.4", ValueReal: 28.4, Context: "bleu: 28.4"},
		{TaskID: "t1", RunID: "r1", FilePath: "exp/train.log", LineNo: 4, ValueText: "87.5%", ValueReal: 0.875, Context: "acc 87.5%"},
	}
	if err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}
	// 按归一化值容差查：28.4 命中，28.5 不命中
	got, err := db.FindTraceByValue(28.4, 1e-6)
	if err != nil || len(got) != 1 || got[0].ValueText != "28.4" || got[0].LineNo != 3 {
		t.Fatalf("find 28.4: %+v err=%v", got, err)
	}
	got, _ = db.FindTraceByValue(28.5, 1e-6)
	if len(got) != 0 {
		t.Fatalf("28.5 should miss, got %+v", got)
	}
	// 百分数归一化后可查（0.875）
	got, _ = db.FindTraceByValue(0.875, 1e-9)
	if len(got) != 1 || got[0].ValueText != "87.5%" {
		t.Fatalf("find 0.875: %+v", got)
	}
}

func TestFindDerivedTraces(t *testing.T) {
	db := openTmp(t)
	entries := []TraceEntry{
		{TaskID: "t1", RunID: "r1", FilePath: "a.log", LineNo: 1, ValueText: "0.412", ValueReal: 0.412},
		{TaskID: "t1", RunID: "r1", FilePath: "a.log", LineNo: 2, ValueText: "0.281", ValueReal: 0.281},
		{TaskID: "t1", RunID: "r2", FilePath: "b.log", LineNo: 1, ValueText: "0.100", ValueReal: 0.100},
	}
	if err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}

	// 和：0.412 + 0.281 = 0.693（同 run）
	got, err := db.FindDerivedTraces(0.693, 1e-6)
	if err != nil || len(got) != 1 || got[0].Method != "derived-sum" {
		t.Fatalf("sum: %+v err=%v", got, err)
	}
	// 差：0.412 - 0.281 = 0.131
	got, _ = db.FindDerivedTraces(0.131, 1e-6)
	if len(got) != 1 || got[0].Method != "derived-diff" {
		t.Fatalf("diff: %+v", got)
	}
	// 跨 run 不派生：0.412 + 0.100 = 0.512 不应命中（run 不同）
	got, _ = db.FindDerivedTraces(0.512, 1e-6)
	if len(got) != 0 {
		t.Fatalf("cross-run derived should miss, got %+v", got)
	}
	// 无命中
	got, _ = db.FindDerivedTraces(9.99, 1e-6)
	if len(got) != 0 {
		t.Fatalf("9.99 should miss, got %+v", got)
	}
}

func TestFindDerivedTracesScale(t *testing.T) {
	// 规模护栏（#28 教训：3.9 万条 run 的 SQL 自连是 15 亿对）：
	// 5000 条同 run 条目下派生查询应秒级完成。
	db := openTmp(t)
	entries := make([]TraceEntry, 0, 5000)
	for i := 0; i < 5000; i++ {
		entries = append(entries, TraceEntry{
			TaskID: "t1", RunID: "big-run", FilePath: "big.log",
			LineNo: i + 1, ValueText: fmt.Sprintf("%d.%d", i, i%97),
			ValueReal: float64(i) * 0.37,
		})
	}
	// 藏一对已知的和：0.412 + 0.281 = 0.693
	entries = append(entries,
		TraceEntry{TaskID: "t1", RunID: "big-run", FilePath: "a.log", LineNo: 1, ValueText: "0.412", ValueReal: 0.412},
		TraceEntry{TaskID: "t1", RunID: "big-run", FilePath: "a.log", LineNo: 2, ValueText: "0.281", ValueReal: 0.281},
	)
	if err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}
	start := time.Now()
	got, err := db.FindDerivedTraces(0.693, 1e-6)
	if err != nil {
		t.Fatalf("derived: %v", err)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("derived query too slow on 5002 entries: %v", elapsed)
	}
	var found bool
	for _, m := range got {
		// 和为无序对：A/B 顺序按值升序，不断言方向
		pair := []float64{m.A.ValueReal, m.B.ValueReal}
		if m.Method == "derived-sum" &&
			((pair[0] == 0.412 && pair[1] == 0.281) || (pair[0] == 0.281 && pair[1] == 0.412)) {
			found = true
		}
	}
	if !found {
		t.Fatalf("known sum pair not found among %d matches", len(got))
	}
}
