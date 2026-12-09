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
	"regexp"
	"sort"
	"strconv"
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
	// busy_timeout(5000)：WAL 单写者下并发写竞争时等待 5s 而不是立即 SQLITE_BUSY。
	// soak 实测（issue #36）：30s 任务节奏下 gateway InsertTask 撞上事件流写入，
	// 直接 500 "insert task failed"——瞬时竞争不是事故，是缺等待配置
	db, err := sql.Open("sqlite", path+"?_pragma=journal_mode(WAL)&_pragma=foreign_keys(1)&_pragma=busy_timeout(5000)")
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

// ReapStaleTasks 超时回收（issue #48 ③）：worker 崩溃/失联后任务卡 PENDING/RUNNING
// 永久，清扫器定期把超龄任务置 FAILED，客户端不再无限等待。
// 返回回收数（>0 时值得记日志——每次回收都对应一次真实事故）。
func (d *DB) ReapStaleTasks(maxAge time.Duration) (int64, error) {
	cutoff := time.Now().Add(-maxAge).Unix()
	res, err := d.db.Exec(
		`UPDATE tasks SET state='FAILED', detail='timeout reaper: exceeded max_task_minutes', finished_at=?
		 WHERE state IN ('PENDING','RUNNING') AND created_at < ?`,
		time.Now().Unix(), cutoff)
	if err != nil {
		return 0, err
	}
	return res.RowsAffected()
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
	CreatedAt int64 // 读取路径回填；InsertAudit 由库侧赋值，调用方勿设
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

// ListAudits 最近审计记录（W7 只读面板，按时间倒序）。
func (d *DB) ListAudits(limit int, typ string) ([]Audit, error) {
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	query := `SELECT event_id, task_id, trace_id, actor, type, target, summary, ok, tokens_in, tokens_out, created_at
		FROM audit_records`
	args := []any{}
	if typ != "" {
		query += ` WHERE type = ?`
		args = append(args, typ)
	}
	query += ` ORDER BY id DESC LIMIT ?`
	args = append(args, limit)
	rows, err := d.db.Query(query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Audit{}
	for rows.Next() {
		var a Audit
		if err := rows.Scan(&a.EventID, &a.TaskID, &a.TraceID, &a.Actor,
			&a.Type, &a.Target, &a.Summary, &a.OK, &a.TokensIn, &a.TokensOut,
			&a.CreatedAt); err != nil {
			return nil, err
		}
		out = append(out, a)
	}
	return out, rows.Err()
}

// CostSummaryRow 按模型聚合的成本（W7 只读面板图表数据源）。
type CostSummaryRow struct {
	Model      string `json:"model"`
	Calls      int64  `json:"calls"`
	TokensIn   int64  `json:"tokens_in"`
	TokensOut  int64  `json:"tokens_out"`
	PriceMicro int64  `json:"price_micro"`
}

// CostSummaryByModel 按模型聚合成本台账。
func (d *DB) CostSummaryByModel() ([]CostSummaryRow, error) {
	rows, err := d.db.Query(
		`SELECT model, COUNT(*), SUM(tokens_in), SUM(tokens_out), SUM(price_micro)
		 FROM cost_ledger GROUP BY model ORDER BY SUM(tokens_in) + SUM(tokens_out) DESC`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []CostSummaryRow{}
	for rows.Next() {
		var r CostSummaryRow
		if err := rows.Scan(&r.Model, &r.Calls, &r.TokensIn, &r.TokensOut, &r.PriceMicro); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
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

// InsertTraceEntries 批量落溯源索引（单事务；issue #47 幂等化）。
// 幂等键 (run_id,file_path,line_no,value_text) 上有唯一索引（0005 迁移），
// INSERT OR IGNORE：重复扫描不再膨胀索引，返回 新增/跳过 计数让重复执行可观测。
func (d *DB) InsertTraceEntries(entries []TraceEntry) (inserted, skipped int, err error) {
	tx, err := d.db.Begin()
	if err != nil {
		return 0, 0, err
	}
	defer tx.Rollback()
	stmt, err := tx.Prepare(
		`INSERT OR IGNORE INTO trace_entries(task_id, run_id, file_path, line_no, value_text, value_real, context, created_at)
		 VALUES (?,?,?,?,?,?,?,?)`)
	if err != nil {
		return 0, 0, err
	}
	defer stmt.Close()
	now := time.Now().Unix()
	for _, e := range entries {
		res, err := stmt.Exec(e.TaskID, e.RunID, e.FilePath, e.LineNo,
			e.ValueText, e.ValueReal, e.Context, now)
		if err != nil {
			return inserted, skipped, err
		}
		if n, _ := res.RowsAffected(); n == 0 {
			skipped++
		} else {
			inserted++
		}
	}
	return inserted, skipped, tx.Commit()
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
	Method string     // "derived-sum" | "derived-diff" | "derived-product" | "derived-scale" | "derived-ratio"
	A, B   TraceEntry // 两个操作数来源（diff 语义为 A - B；scale 的 B 是合成常数）
}

// 派生乘法的比例白名单（KGC-CLIP 真实事故模式：80/20 分割、417×6 退化图）。
var derivedRatios = []float64{0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95}

// 派生候选卫生（#33 复检 d7）：操作数上下文是日志噪声（时间戳/日期/进度条/
// 退出标记）的候选确定性剔除——噪声数字不可能参与语义乘法。LLM 裁判在这类
// 候选上行为不稳定（同一候选集两次运行：一次全拒判、一次幻觉确认"乘积语义成立"），
// 噪声识别必须确定性，不交给裁判。
var derivedNoiseCtx = []*regexp.Regexp{
	regexp.MustCompile(`\d{4}-\d{2}-\d{2}`), // ISO 日期（2026-10-21T…）
	regexp.MustCompile(`\d{1,2}:\d{2}`),     // HH:MM(:SS) 时间戳碎片
	regexp.MustCompile(`[█▏▎▌▐]`),           // tqdm 进度条块字符
	regexp.MustCompile(`exit|完成`),           // 运行完成标记
}

func isDerivedNoiseCtx(ctx string) bool {
	for _, re := range derivedNoiseCtx {
		if re.MatchString(ctx) {
			return true
		}
	}
	return false
}

// FindDerivedTraces 派生匹配：同 run_id 内找乘积族派生命中目标值。
// 实现纪律（#28 真实数据教训）：不做 SQL 自连——3.9 万条的 run 自连是 15 亿对，
// SQLite 会算到地老天荒。改为一次拉出全部条目排序后 O(n log n) 配对。
// 模式取舍（trace-bench 证据驱动，2026-12-06；#33 复检修订 2026-12-07）：
//   - 只保留乘积（双操作数在索引）与比例（白名单分割比）两族：
//     自由整数倍（derived-scale）已移除——bench 零真身（d2/d3 是 ratio、j3 是
//     product），却贡献全部噪声候选（27×17、80×23、40×46 巧合乘积）。
//     若日后出现"常数不在索引"的真实需求，带语义门控重新引入。
//   - 和/差已移除：稠密 [0,1] 指标空间里 1e-4 容差的和/差必然巧合命中
//     （编造数字 62.86% 都能配出"来源"），语义门控也救不回来，全组误报
//
// contextTerms 参数保留不用（proto 字段已冻结追加，留作后续语义过滤扩展点）。
func (d *DB) FindDerivedTraces(val float64, relTol float64, _ []string) ([]DerivedMatch, error) {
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
	// 找值 ≈ target 的同 run 条目（b 侧检索）
	findBand := func(target, bandTol float64, runID string, exclude int, fn func(*TraceEntry, int)) {
		for i := lowerBound(target - bandTol); i < len(uniq) && uniq[i].ValueReal <= target+bandTol; i++ {
			if i != exclude && uniq[i].RunID == runID {
				fn(&uniq[i], i)
			}
		}
	}

	var out []DerivedMatch
	push := func(method string, a, b *TraceEntry) {
		if len(out) >= 100 {
			return
		}
		// 卫生剔除：任一操作数上下文是日志噪声（时间戳/进度条/完成标记）
		// 的候选不报（#33 复检 d7：40×46、23×80 全是这类巧合）。
		// 合成常数（<ratio> 等）的 Context 是中文说明文字，不会命中噪声模式。
		if isDerivedNoiseCtx(a.Context) || isDerivedNoiseCtx(b.Context) {
			return
		}
		out = append(out, DerivedMatch{Method: method, A: *a, B: *b})
	}
	for ai := range uniq {
		a := &uniq[ai]
		// 乘法族：被乘数必须是近整数 ≥2（计数类），否则 0.x 指标全是巧合
		if a.ValueReal >= 2 && math.Abs(a.ValueReal-math.Round(a.ValueReal)) <= math.Max(1e-9, a.ValueReal*relTol) {
			k := val / a.ValueReal
			kr := math.Round(k)
			if kr >= 2 && kr <= 10000 && within(a.ValueReal*kr) {
				// 乘积：被乘数的整数倍常数恰好在索引里有同 run 条目
				// （i > ai：乘法对称，只报一次）。
				// 自由整数倍（derived-scale）已移除，见函数注释——
				// bench 证据：零真身、两次误报事件，是噪声放大器。
				findBand(kr, math.Max(1e-12, kr*relTol), a.RunID, ai, func(b *TraceEntry, i int) {
					if i > ai {
						push("derived-product", a, b)
					}
				})
			}
			// 比例：val ≈ a × r（白名单分割比），被乘数在索引
			for _, r := range derivedRatios {
				if within(a.ValueReal * r) {
					rat := &TraceEntry{
						RunID: a.RunID, FilePath: "<ratio>", ValueText: strconv.FormatFloat(r, 'f', -1, 64),
						ValueReal: r, Context: "分割比例常数（如 80/20 划分，需人工确认协议出处）",
					}
					push("derived-ratio", a, rat)
				}
			}
		}
	}
	return out, nil
}
