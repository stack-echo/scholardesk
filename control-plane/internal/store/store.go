// Package store 是控制面的 SQLite 持久层（纯 Go 驱动，无 cgo）。
// DDL 冻结于技术设计 §6.1，迁移文件在 migrations/，按文件名序执行。
package store

import (
	"database/sql"
	"embed"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"sort"
	"time"

	_ "modernc.org/sqlite"
)

//go:embed all:migrations
var migrationsFS embed.FS

// DB 包装 sql.DB，提供本项目冻结表的读写。
type DB struct {
	db *sql.DB
}

// Open 打开（必要时创建）SQLite 并执行全部迁移。
func Open(path string) (*DB, error) {
	if dir := filepath.Dir(path); dir != "." {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return nil, fmt.Errorf("mkdir db dir: %w", err)
		}
	}
	db, err := sql.Open("sqlite", path+"?_pragma=journal_mode(WAL)&_pragma=foreign_keys(1)")
	if err != nil {
		return nil, fmt.Errorf("open sqlite: %w", err)
	}
	d := &DB{db: db}
	if err := d.migrate(); err != nil {
		db.Close()
		return nil, err
	}
	return d, nil
}

func (d *DB) Close() error { return d.db.Close() }

// Raw 暴露底层 *sql.DB（测试断言与一次性查询用；业务代码不得绕过上面的方法）。
func (d *DB) Raw() *sql.DB { return d.db }

func (d *DB) migrate() error {
	if _, err := d.db.Exec(`CREATE TABLE IF NOT EXISTS schema_migrations (
		name TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)`); err != nil {
		return err
	}
	names, err := fs.Glob(migrationsFS, "migrations/*.sql")
	if err != nil {
		return err
	}
	sort.Strings(names)
	for _, name := range names {
		var applied int
		if err := d.db.QueryRow(`SELECT COUNT(1) FROM schema_migrations WHERE name=?`, name).Scan(&applied); err != nil {
			return err
		}
		if applied > 0 {
			continue
		}
		sqlText, err := fs.ReadFile(migrationsFS, name)
		if err != nil {
			return err
		}
		if _, err := d.db.Exec(string(sqlText)); err != nil {
			return fmt.Errorf("migrate %s: %w", name, err)
		}
		if _, err := d.db.Exec(`INSERT INTO schema_migrations(name, applied_at) VALUES (?,?)`,
			name, time.Now().Unix()); err != nil {
			return err
		}
	}
	return nil
}

// Task 对应 tasks 表。
type Task struct {
	TaskID     string
	Scene      string
	Action     string
	ArgsJSON   string
	State      string
	Detail     string
	CreatedAt  int64
	FinishedAt sql.NullInt64
}

// InsertTask 登记新任务（PENDING）。
func (d *DB) InsertTask(t *Task) error {
	_, err := d.db.Exec(
		`INSERT INTO tasks(task_id, scene, action, args_json, state, detail, created_at)
		 VALUES (?,?,?,?, 'PENDING', '', ?)`,
		t.TaskID, t.Scene, t.Action, t.ArgsJSON, time.Now().Unix())
	return err
}

// GetTask 按 task_id 查询。
func (d *DB) GetTask(taskID string) (*Task, error) {
	var t Task
	err := d.db.QueryRow(
		`SELECT task_id, scene, action, args_json, state, detail, created_at, finished_at
		 FROM tasks WHERE task_id=?`, taskID).
		Scan(&t.TaskID, &t.Scene, &t.Action, &t.ArgsJSON, &t.State, &t.Detail, &t.CreatedAt, &t.FinishedAt)
	if err != nil {
		return nil, err
	}
	return &t, nil
}

// FinishTask 置终态（DONE/FAILED/CANCELLED）。
func (d *DB) FinishTask(taskID, state, detail string) error {
	res, err := d.db.Exec(
		`UPDATE tasks SET state=?, detail=?, finished_at=? WHERE task_id=? AND state IN ('PENDING','RUNNING')`,
		state, detail, time.Now().Unix(), taskID)
	if err != nil {
		return err
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return fmt.Errorf("task %s not found or already finished", taskID)
	}
	return nil
}

// SaveTaskResult 落任务结果全文（issue #45）。INSERT OR REPLACE：崩溃重投幂等。
func (d *DB) SaveTaskResult(taskID, resultJSON string) error {
	_, err := d.db.Exec(
		`INSERT OR REPLACE INTO task_results (task_id, result_json, created_at) VALUES (?,?,?)`,
		taskID, resultJSON, time.Now().Unix())
	return err
}

// GetTaskResult 取任务结果全文；无结果（FAILED/老任务）返回 sql.ErrNoRows。
func (d *DB) GetTaskResult(taskID string) (string, error) {
	var r string
	err := d.db.QueryRow(
		`SELECT result_json FROM task_results WHERE task_id=?`, taskID).Scan(&r)
	return r, err
}

// MarkRunning 置 RUNNING（agent 面领取后第一个事件到达时）。
func (d *DB) MarkRunning(taskID string) error {
	_, err := d.db.Exec(
		`UPDATE tasks SET state='RUNNING' WHERE task_id=? AND state='PENDING'`, taskID)
	return err
}

// Audit 对应 audit_records 表（append-only，技术设计 §11：更新操作不存在）。
type Audit struct {
	EventID   string
	TaskID    string
	TraceID   string
	Actor     string
	Type      string
	Target    string
	Summary   string
	OK        bool
	TokensIn  int64
	TokensOut int64
}

// InsertAudit 追加审计记录。
func (d *DB) InsertAudit(a *Audit) error {
	actor := a.Actor
	if actor == "" {
		actor = "u0"
	}
	ok := int64(0)
	if a.OK {
		ok = 1
	}
	_, err := d.db.Exec(
		`INSERT INTO audit_records(event_id, task_id, trace_id, actor, type, target, summary, ok, tokens_in, tokens_out, created_at)
		 VALUES (?,?,?,?,?,?,?,?,?,?,?)`,
		a.EventID, a.TaskID, a.TraceID, actor, a.Type, a.Target, a.Summary, ok,
		a.TokensIn, a.TokensOut, time.Now().Unix())
	return err
}

// CountAuditsByType 按类型计数（W7 面板统计与测试断言共用）。
func (d *DB) CountAuditsByType(typ string) (int, error) {
	var n int
	err := d.db.QueryRow(
		`SELECT COUNT(*) FROM audit_records WHERE type = ?`, typ).Scan(&n)
	return n, err
}

// CostEntry 对应 cost_ledger 表（与服务商账单对账用——判据④）。
type CostEntry struct {
	TaskID     string
	Model      string
	TokensIn   int64
	TokensOut  int64
	PriceMicro int64
}

// InsertCostLedger 追加成本台账（append-only）。
func (d *DB) InsertCostLedger(e *CostEntry) error {
	_, err := d.db.Exec(
		`INSERT INTO cost_ledger(task_id, model, tokens_in, tokens_out, price_micro, created_at)
		 VALUES (?,?,?,?,?,?)`,
		e.TaskID, e.Model, e.TokensIn, e.TokensOut, e.PriceMicro, time.Now().Unix())
	return err
}

// Paper 对应 papers 表。
type Paper struct {
	ArxivID string
	Title   string
	Authors string
	Path    string
	TaskID  string
}

// InsertPaper 登记入库（arxiv_id 唯一，重复视为幂等成功）。
func (d *DB) InsertPaper(p *Paper) error {
	_, err := d.db.Exec(
		`INSERT INTO papers(arxiv_id, title, authors, path, source, task_id, created_at)
		 VALUES (?,?,?,?, 'arxiv', ?, ?)
		 ON CONFLICT(arxiv_id) DO NOTHING`,
		p.ArxivID, p.Title, p.Authors, p.Path, p.TaskID, time.Now().Unix())
	return err
}

// ListPapers 列出本地库（验收"本地库可查"的查询路径）。
func (d *DB) ListPapers() ([]Paper, error) {
	rows, err := d.db.Query(`SELECT arxiv_id, title, authors, path, task_id FROM papers ORDER BY id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Paper
	for rows.Next() {
		var p Paper
		if err := rows.Scan(&p.ArxivID, &p.Title, &p.Authors, &p.Path, &p.TaskID); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// TraceEntry 对应 trace_entries 表（F4 数字溯源，issue #26）。
type TraceEntry struct {
	TaskID    string
	RunID     string
	FilePath  string
	LineNo    int
	ValueText string
	ValueReal float64
	Context   string
}

// InsertTraceEntries 批量落溯源索引（单事务；崩溃重投由上游幂等控制）。
func (d *DB) InsertTraceEntries(entries []TraceEntry) error {
	tx, err := d.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	stmt, err := tx.Prepare(
		`INSERT INTO trace_entries(task_id, run_id, file_path, line_no, value_text, value_real, context, created_at)
		 VALUES (?,?,?,?,?,?,?,?)`)
	if err != nil {
		return err
	}
	defer stmt.Close()
	now := time.Now().Unix()
	for _, e := range entries {
		if _, err := stmt.Exec(e.TaskID, e.RunID, e.FilePath, e.LineNo,
			e.ValueText, e.ValueReal, e.Context, now); err != nil {
			return err
		}
	}
	return tx.Commit()
}

// FindTraceByValue 按归一化值查溯源（容差内匹配，绝对/相对双保险）。
func (d *DB) FindTraceByValue(val float64, relTol float64) ([]TraceEntry, error) {
	rows, err := d.db.Query(
		`SELECT task_id, run_id, file_path, line_no, value_text, value_real, context
		 FROM trace_entries
		 WHERE ABS(value_real - ?) <= MAX(1e-12, ABS(?) * ?)
		 ORDER BY id`, val, val, relTol)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []TraceEntry
	for rows.Next() {
		var e TraceEntry
		if err := rows.Scan(&e.TaskID, &e.RunID, &e.FilePath, &e.LineNo,
			&e.ValueText, &e.ValueReal, &e.Context); err != nil {
			return nil, err
		}
		out = append(out, e)
	}
	return out, rows.Err()
}

// DerivedMatch 派生匹配：目标值 ≈ 同一 run 内两条目之和/差（issue #27 阶梯末段）。
type DerivedMatch struct {
	Method string     // "derived-sum" | "derived-diff"
	A, B   TraceEntry // 两个操作数来源（diff 语义为 A - B）
}

// FindDerivedTraces 派生匹配：同 run_id 内枚举两数之和/差命中目标值。
// 比值匹配刻意不做：除零与浮点噪声会制造大量伪命中，解释力差。
// FindDerivedTraces 派生匹配：同 run_id 内找两数之和/差命中目标值。
// 实现纪律（#28 真实数据教训）：不做 SQL 自连——3.9 万条的 run 自连是 15 亿对，
// SQLite 会算到地老天荒。改为一次拉出全部条目排序后 O(n log n) 配对：
// 和（假设非负操作数，指标/计数域成立）：a+b≈val → 只需看 [0, val+tol] 区间；
// 差：对每个 b 查 b+val 的容差带。比值刻意不做：除零与浮点噪声会制造大量伪命中。
func (d *DB) FindDerivedTraces(val float64, relTol float64) ([]DerivedMatch, error) {
	rows, err := d.db.Query(
		`SELECT task_id, run_id, file_path, line_no, value_text, value_real, context
		 FROM trace_entries ORDER BY value_real`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var all []TraceEntry
	for rows.Next() {
		var e TraceEntry
		if err := rows.Scan(&e.TaskID, &e.RunID, &e.FilePath, &e.LineNo,
			&e.ValueText, &e.ValueReal, &e.Context); err != nil {
			return nil, err
		}
		all = append(all, e)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}

	tol := math.Max(1e-12, math.Abs(val)*relTol)
	within := func(x float64) bool { return math.Abs(x-val) <= tol }

	// 按 (run_id, value_real 四舍五入到容差粒度) 去重：同一 run 里同一数值的
	// 几十条重复日志行不产生几十个雷同配对，只保留第一条。
	type dedupKey struct {
		run  string
		buck int64
	}
	seen := map[dedupKey]bool{}
	uniq := make([]TraceEntry, 0, len(all))
	for _, e := range all {
		k := dedupKey{e.RunID, int64(math.Round(e.ValueReal / math.Max(tol, 1e-9)))}
		if seen[k] {
			continue
		}
		seen[k] = true
		uniq = append(uniq, e)
	}

	// 容差带内检索排序切片中第一个 >= lo 的下标
	lowerBound := func(lo float64) int {
		return sort.Search(len(uniq), func(i int) bool { return uniq[i].ValueReal >= lo })
	}

	var out []DerivedMatch
	push := func(method string, a, b *TraceEntry) {
		if len(out) < 100 {
			out = append(out, DerivedMatch{Method: method, A: *a, B: *b})
		}
	}
	for ai := range uniq {
		a := &uniq[ai]
		// 和：b ≈ val - a；非负假设下只枚举 a <= val+tol。
		// i > ai：和对顺序不敏感，(a,b)/(b,a) 只报一次。
		if a.ValueReal >= -tol && a.ValueReal <= val+tol {
			need := val - a.ValueReal
			for i := lowerBound(need - tol); i < len(uniq) && uniq[i].ValueReal <= need+tol; i++ {
				b := &uniq[i]
				if i > ai && b.RunID == a.RunID && within(a.ValueReal+b.ValueReal) {
					push("derived-sum", a, b)
				}
			}
		}
		// 差：a - b ≈ val → b ≈ a - val
		need := a.ValueReal - val
		for i := lowerBound(need - tol); i < len(uniq) && uniq[i].ValueReal <= need+tol; i++ {
			b := &uniq[i]
			if i != ai && b.RunID == a.RunID && within(a.ValueReal-b.ValueReal) {
				push("derived-diff", a, b)
			}
		}
	}
	return out, nil
}
