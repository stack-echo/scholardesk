package store

import (
	"fmt"
	"path/filepath"
	"testing"
	"time"
)

func openTmp(t *testing.T) *DB {
	t.Helper()
	db, err := Open(filepath.Join(t.TempDir(), "desk.db"))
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
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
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
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}

	// 回归钉死（trace-bench 证据）：和/差派生已移除——0.693=0.412+0.281 不得命中，
	// 因为稠密指标空间里这类巧合全是误报
	got, err := db.FindDerivedTraces(0.693, 1e-6, nil)
	if err != nil {
		t.Fatalf("derived: %v", err)
	}
	for _, m := range got {
		if m.Method == "derived-sum" || m.Method == "derived-diff" {
			t.Fatalf("sum/diff must not be produced anymore: %+v", m)
		}
	}
	// 无命中
	got, _ = db.FindDerivedTraces(9.99, 1e-6, nil)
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
	// 藏一对已知的乘积：417 × 6 = 2502（KGC-CLIP 真实模式）
	entries = append(entries,
		TraceEntry{TaskID: "t1", RunID: "big-run", FilePath: "a.log", LineNo: 1, ValueText: "417", ValueReal: 417},
		TraceEntry{TaskID: "t1", RunID: "big-run", FilePath: "a.log", LineNo: 2, ValueText: "6", ValueReal: 6},
	)
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}
	start := time.Now()
	got, err := db.FindDerivedTraces(2502, 1e-6, nil)
	if err != nil {
		t.Fatalf("derived: %v", err)
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("derived query too slow on 5002 entries: %v", elapsed)
	}
	var found bool
	for _, m := range got {
		pair := map[float64]bool{m.A.ValueReal: true, m.B.ValueReal: true}
		if m.Method == "derived-product" && pair[417] && pair[6] {
			found = true
		}
	}
	if !found {
		t.Fatalf("known sum pair not found among %d matches", len(got))
	}
}

func TestFindDerivedTracesProductAndGate(t *testing.T) {
	db := openTmp(t)
	entries := []TraceEntry{
		// KGC-CLIP 真实模式：417 测试实体 × 6 张退化图 = 2,502
		{TaskID: "t1", RunID: "r1", FilePath: "split.json", LineNo: 1, ValueText: "417", ValueReal: 417, Context: "test identities (seen)=417"},
		{TaskID: "t1", RunID: "r1", FilePath: "config.yaml", LineNo: 3, ValueText: "6", ValueReal: 6, Context: "degraded renders per identity: 6"},
		// 2,294 实体 × 0.8 = 1,835（80/20 分割）
		{TaskID: "t1", RunID: "r1", FilePath: "feat.log", LineNo: 7, ValueText: "2294", ValueReal: 2294, Context: "multimodal_embeddings 实体数 2294"},
		// 干扰项：非整数指标不应参与乘法（防巧合）
		{TaskID: "t1", RunID: "r1", FilePath: "eval.log", LineNo: 9, ValueText: "0.835", ValueReal: 0.835, Context: "accuracy"},
	}
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}

	// 乘积：两操作数都在索引
	got, err := db.FindDerivedTraces(2502, 1e-6, nil)
	if err != nil {
		t.Fatalf("product: %v", err)
	}
	var productOK bool
	for _, m := range got {
		if m.Method == "derived-product" {
			pair := map[float64]bool{m.A.ValueReal: true, m.B.ValueReal: true}
			if pair[417] && pair[6] {
				productOK = true
			}
		}
	}
	if !productOK {
		t.Fatalf("417×6 product not found: %+v", got)
	}

	// 比例：2294 × 0.8 ≈ 1835（容差放宽到 1e-3 覆盖舍入）
	got, _ = db.FindDerivedTraces(1835, 1e-3, nil)
	var ratioOK bool
	for _, m := range got {
		if m.Method == "derived-ratio" && m.A.ValueReal == 2294 && m.B.FilePath == "<ratio>" {
			ratioOK = true
		}
	}
	if !ratioOK {
		t.Fatalf("2294×0.8 ratio not found: %+v", got)
	}

	// contextTerms 不再影响乘积族（门控随和/差一起移除；proto 字段保留作扩展点）
	got, _ = db.FindDerivedTraces(2502, 1e-6, []string{"zzzzz-no-such-term"})
	var stillThere bool
	for _, m := range got {
		if m.Method == "derived-product" {
			stillThere = true
		}
	}
	if !stillThere {
		t.Fatalf("product family must ignore contextTerms, got %+v", got)
	}

	// 防巧合：0.835 这类非整指标不产生乘法族匹配
	got, _ = db.FindDerivedTraces(1.67, 1e-6, nil) // 0.835×2 不应命中
	for _, m := range got {
		if m.Method == "derived-scale" || m.Method == "derived-product" {
			t.Fatalf("non-integer operand must not multiply: %+v", m)
		}
	}
}

func TestFindDerivedTracesHygiene(t *testing.T) {
	// #33 复检 d7：噪声操作数（时间戳/进度条/完成标记上下文）不产生派生候选；
	// 自由整数倍（derived-scale）已移除——1840=80×23 这类"K 值×任意整数"不再报。
	db := openTmp(t)
	entries := []TraceEntry{
		{TaskID: "t1", RunID: "r1", FilePath: "a.log", LineNo: 1, ValueText: "40", ValueReal: 40, Context: "[20:40:19] SMILES Parse Error"},
		{TaskID: "t1", RunID: "r1", FilePath: "b.log", LineNo: 2, ValueText: "46", ValueReal: 46, Context: "[21:14:46] clean-only 完成 (exit 0)"},
		{TaskID: "t1", RunID: "r1", FilePath: "c.log", LineNo: 3, ValueText: "80.00", ValueReal: 80, Context: "K0=80.69 K3=80.00 K5=79.54"},
		{TaskID: "t1", RunID: "r1", FilePath: "d.log", LineNo: 4, ValueText: "2294", ValueReal: 2294, Context: "multimodal_embeddings 实体数 2294"},
	}
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert: %v", err)
	}

	// 1840：product(40,46) 被卫生剔除（时间戳/完成标记），scale(80,23) 随族移除
	got, err := db.FindDerivedTraces(1840, 1e-3, nil)
	if err != nil {
		t.Fatalf("derived: %v", err)
	}
	for _, m := range got {
		t.Fatalf("1840 must have no derived match (noise operands + scale removed), got %+v", m)
	}

	// 干净上下文的真身比例不受影响：459 ≈ 2294×0.2（d3 模式）
	got, _ = db.FindDerivedTraces(459, 1e-3, nil)
	var ratioOK bool
	for _, m := range got {
		if m.Method == "derived-ratio" && m.A.ValueReal == 2294 {
			ratioOK = true
		}
	}
	if !ratioOK {
		t.Fatalf("2294×0.2 ratio must survive hygiene: %+v", got)
	}
}

func TestInsertTraceEntriesIdempotent(t *testing.T) {
	// issue #47：重复 trace/scan 不得膨胀索引——幂等键命中唯一索引被忽略，
	// 且 新增/跳过 计数可观测
	db := openTmp(t)
	entries := []TraceEntry{
		{TaskID: "t1", RunID: "r1", FilePath: "a.log", LineNo: 1,
			ValueText: "92.4", ValueReal: 92.4, Context: "acc 92.4"},
		{TaskID: "t1", RunID: "r1", FilePath: "a.log", LineNo: 2,
			ValueText: "0.8657", ValueReal: 0.8657, Context: "top1"},
	}
	ins1, skip1, err := db.InsertTraceEntries(entries)
	if err != nil {
		t.Fatal(err)
	}
	if ins1 != 2 || skip1 != 0 {
		t.Fatalf("first insert: want 2/0, got %d/%d", ins1, skip1)
	}
	// 第二次扫描同一批日志（新 task_id）：幂等键相同，全部跳过
	entries[0].TaskID = "t2"
	entries[1].TaskID = "t2"
	ins2, skip2, err := db.InsertTraceEntries(entries)
	if err != nil {
		t.Fatal(err)
	}
	if ins2 != 0 || skip2 != 2 {
		t.Fatalf("repeat insert must be idempotent: want 0/2, got %d/%d", ins2, skip2)
	}
	got, _ := db.FindTraceByValue(92.4, 1e-6)
	if len(got) != 1 {
		t.Fatalf("index must not grow on repeat scan, got %d rows", len(got))
	}
	// 同 run_id 下不同行的新数字仍应插入（幂等键不含 value_real 以外新行）
	ins3, _, err := db.InsertTraceEntries([]TraceEntry{
		{TaskID: "t3", RunID: "r1", FilePath: "a.log", LineNo: 5,
			ValueText: "7", ValueReal: 7, Context: "seven"},
	})
	if err != nil {
		t.Fatal(err)
	}
	if ins3 != 1 {
		t.Fatalf("new entry must insert, got inserted=%d", ins3)
	}
}

func TestReapStaleTasks(t *testing.T) {
	// issue #48 ③：超龄 PENDING/RUNNING 任务被回收为 FAILED，终态任务不动
	db := openTmp(t)
	stale := &Task{TaskID: "stale", Scene: "trace", Action: "scan", ArgsJSON: "{}"}
	fresh := &Task{TaskID: "fresh", Scene: "trace", Action: "scan", ArgsJSON: "{}"}
	if err := db.InsertTask(stale); err != nil {
		t.Fatal(err)
	}
	if err := db.InsertTask(fresh); err != nil {
		t.Fatal(err)
	}
	// 人为制造超龄：直接改 created_at 到一小时前
	if _, err := db.db.Exec(
		`UPDATE tasks SET created_at=? WHERE task_id='stale'`,
		time.Now().Add(-time.Hour).Unix()); err != nil {
		t.Fatal(err)
	}
	n, err := db.ReapStaleTasks(30 * time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	if n != 1 {
		t.Fatalf("want 1 reaped, got %d", n)
	}
	staleTask, _ := db.GetTask("stale")
	if staleTask.State != "FAILED" {
		t.Fatalf("stale task want FAILED, got %s", staleTask.State)
	}
	freshTask, _ := db.GetTask("fresh")
	if freshTask.State != "PENDING" {
		t.Fatalf("fresh task must stay PENDING, got %s", freshTask.State)
	}
}
