package store

import (
	"path/filepath"
	"testing"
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
