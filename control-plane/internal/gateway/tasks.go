package gateway

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"

	"github.com/oklog/ulid/v2"

	"github.com/stack-echo/scholardesk/control-plane/internal/cost"
	"github.com/stack-echo/scholardesk/control-plane/internal/scheduler"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

// Deps 是 gateway 的依赖注入口（W2 #14 起接入）。
type Deps struct {
	Store *store.DB
	Sched *scheduler.Scheduler
	Cost  *cost.Ledger
}

// NewMuxWithDeps 注册完整路由（§5 冻结表的 W2 子集）。
func NewMuxWithDeps(d *Deps) *http.ServeMux {
	mux := NewMux()
	mux.HandleFunc("POST /api/v1/tasks", d.handleSubmitTask)
	mux.HandleFunc("GET /api/v1/tasks/{id}", d.handleGetTask)
	// W7 只读面板（issue #37）：全部 GET、无写交互
	mux.HandleFunc("GET /api/v1/audits", d.handleListAudits)
	mux.HandleFunc("GET /api/v1/cost/summary", d.handleCostSummary)
	mux.HandleFunc("GET /api/v1/trace/query", d.handleTraceQuery)
	mux.HandleFunc("GET /panel/", d.handlePanel)
	return mux
}

type submitTaskBody struct {
	Scene       string            `json:"scene"`
	Action      string            `json:"action"`
	Args        map[string]string `json:"args"`
	TokenBudget int64             `json:"token_budget"`
}

// handleSubmitTask：创建任务 → 登记 tasks 表 → 投递 Stream。§5: POST /api/v1/tasks
func (d *Deps) handleSubmitTask(w http.ResponseWriter, r *http.Request) {
	var body submitTaskBody
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeError(w, http.StatusBadRequest, 40010, "invalid json body", TraceIDFrom(r))
		return
	}
	if body.Scene == "" || body.Action == "" {
		writeError(w, http.StatusBadRequest, 40010, "scene and action are required", TraceIDFrom(r))
		return
	}

	taskID := ulid.Make().String()

	// 成本治理下推（§5/判据④）：提交即占位扣减，预算耗尽→402 拒绝并记审计
	if d.Cost != nil && body.TokenBudget > 0 {
		if err := d.Cost.Reserve(r.Context(), taskID, body.TokenBudget); err != nil {
			if errors.Is(err, cost.ErrBudgetExceeded) {
				_ = d.Store.InsertAudit(&store.Audit{
					EventID: ulid.Make().String(), TraceID: TraceIDFrom(r), Actor: "u0",
					Type: "cost_deny", Target: "POST /api/v1/tasks",
					Summary: fmt.Sprintf("token_budget=%d rejected", body.TokenBudget), OK: false,
				})
				writeError(w, http.StatusPaymentRequired, 40001, "token budget exceeded", TraceIDFrom(r))
				return
			}
			writeError(w, http.StatusInternalServerError, 50000, "reserve budget failed", TraceIDFrom(r))
			return
		}
	}

	argsJSON, _ := json.Marshal(body.Args)
	if err := d.Store.InsertTask(&store.Task{
		TaskID: taskID, Scene: body.Scene, Action: body.Action, ArgsJSON: string(argsJSON),
	}); err != nil {
		// issue #36：soak 抓出的瞬时 500——不写日志的 500 无法诊断，补上
		slog.Error("insert task failed", "task_id", taskID, "err", err)
		writeError(w, http.StatusInternalServerError, 50000, "insert task failed", TraceIDFrom(r))
		return
	}
	if _, err := d.Sched.Enqueue(r.Context(), &deskv1.TaskRequest{
		TaskId: taskID, Scene: body.Scene, Action: body.Action,
		Args: body.Args, TokenBudget: body.TokenBudget,
		TraceId: TraceIDFrom(r), // trace 穿通：gateway → Stream → agent（§9）
	}); err != nil {
		writeError(w, http.StatusInternalServerError, 50000, "enqueue failed", TraceIDFrom(r))
		return
	}
	writeOK(w, r, map[string]any{"task_id": taskID, "state": "PENDING"})
}

// handleGetTask：查询任务状态。§5: GET /api/v1/tasks/{id}
// DONE 任务附带 result_json 全文（issue #45：结果可查询，不再只有 200 字 detail）。
func (d *Deps) handleGetTask(w http.ResponseWriter, r *http.Request) {
	task, err := d.Store.GetTask(r.PathValue("id"))
	if errors.Is(err, sql.ErrNoRows) {
		writeError(w, http.StatusBadRequest, 40010, "task not found", TraceIDFrom(r))
		return
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, 50000, "query failed", TraceIDFrom(r))
		return
	}
	data := map[string]any{
		"task_id": task.TaskID, "state": task.State, "detail": task.Detail,
	}
	if task.State == "DONE" {
		// 无结果（老任务）不是错误，安静省略该字段
		if result, err := d.Store.GetTaskResult(task.TaskID); err == nil {
			data["result_json"] = json.RawMessage(result)
		}
	}
	writeOK(w, r, data)
}

// writeOK 统一成功响应（§7：{code:0, data, trace_id}）。
func writeOK(w http.ResponseWriter, r *http.Request, data any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"code": 0, "data": data, "trace_id": TraceIDFrom(r),
	})
}
