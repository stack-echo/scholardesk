package gateway

import (
	_ "embed"
	"encoding/json"
	"net/http"
	"strconv"

	"github.com/stack-echo/scholardesk/control-plane/internal/store"
)

// W7 只读 Web 面板（issue #37，设计文档 §15）：audit 列表 + cost 图表 + trace 查询。
// 纯只读：全部 GET，无任何写交互；走 Authz 的 /api/v1/* 治理面（仅 admin）。

//go:embed panel.html
var panelHTML []byte

// handlePanel 服务单页面板（admin 专属；HTML 内嵌，无外部 CDN 依赖——离线可用）。
func (d *Deps) handlePanel(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	_, _ = w.Write(panelHTML)
}

type auditRow struct {
	EventID   string `json:"event_id"`
	TaskID    string `json:"task_id"`
	TraceID   string `json:"trace_id"`
	Actor     string `json:"actor"`
	Type      string `json:"type"`
	Target    string `json:"target"`
	Summary   string `json:"summary"`
	OK        bool   `json:"ok"`
	TokensIn  int64  `json:"tokens_in"`
	TokensOut int64  `json:"tokens_out"`
	CreatedAt int64  `json:"created_at"`
}

// handleListAudits：GET /api/v1/audits?type=&limit=
func (d *Deps) handleListAudits(w http.ResponseWriter, r *http.Request) {
	limit, _ := strconv.Atoi(r.URL.Query().Get("limit"))
	typ := r.URL.Query().Get("type")
	audits, err := d.Store.ListAudits(limit, typ)
	if err != nil {
		writeError(w, http.StatusInternalServerError, 500, "list audits failed", traceIDFrom(r))
		return
	}
	rows := make([]auditRow, 0, len(audits))
	for _, a := range audits {
		rows = append(rows, auditRow{
			EventID: a.EventID, TaskID: a.TaskID, TraceID: a.TraceID,
			Actor: a.Actor, Type: a.Type, Target: a.Target, Summary: a.Summary,
			OK: a.OK, TokensIn: a.TokensIn, TokensOut: a.TokensOut,
			CreatedAt: a.CreatedAt,
		})
	}
	writeJSON(w, map[string]any{"data": rows})
}

// handleCostSummary：GET /api/v1/cost/summary —— 按模型聚合 + 合计。
func (d *Deps) handleCostSummary(w http.ResponseWriter, r *http.Request) {
	rows, err := d.Store.CostSummaryByModel()
	if err != nil {
		writeError(w, http.StatusInternalServerError, 500, "cost summary failed", traceIDFrom(r))
		return
	}
	var total store.CostSummaryRow
	total.Model = "(total)"
	for _, row := range rows {
		total.Calls += row.Calls
		total.TokensIn += row.TokensIn
		total.TokensOut += row.TokensOut
		total.PriceMicro += row.PriceMicro
	}
	writeJSON(w, map[string]any{"by_model": rows, "total": total})
}

type traceEntryRow struct {
	FilePath  string  `json:"file_path"`
	LineNo    int     `json:"line_no"`
	ValueText string  `json:"value_text"`
	ValueReal float64 `json:"value_real"`
	Context   string  `json:"context"`
	RunID     string  `json:"run_id"`
}

type derivedRow struct {
	Method string        `json:"method"`
	A      traceEntryRow `json:"a"`
	B      traceEntryRow `json:"b"`
}

// handleTraceQuery：GET /api/v1/trace/query?value=&rel_tol= —— 只读直查索引
// （不走 worker 的归属判断场景；面板提供的是"人肉检索入口"）。
func (d *Deps) handleTraceQuery(w http.ResponseWriter, r *http.Request) {
	valStr := r.URL.Query().Get("value")
	val, err := strconv.ParseFloat(valStr, 64)
	if err != nil {
		writeError(w, http.StatusBadRequest, 400, "value must be a number", traceIDFrom(r))
		return
	}
	relTol := 1e-6
	if s := r.URL.Query().Get("rel_tol"); s != "" {
		if t, err := strconv.ParseFloat(s, 64); err == nil && t > 0 {
			relTol = t
		}
	}
	direct, err := d.Store.FindTraceByValue(val, relTol)
	if err != nil {
		writeError(w, http.StatusInternalServerError, 500, "trace query failed", traceIDFrom(r))
		return
	}
	normalized := false
	// 索引按 tracelib 语义归一（86.57% → 0.8657）；面板用户习惯输论文里的
	// 百分数原值，直查为空时补一次 /100 归一查（与 tracelib 同语义）
	if len(direct) == 0 && val > 1.5 {
		direct, err = d.Store.FindTraceByValue(val/100, relTol)
		if err != nil {
			writeError(w, http.StatusInternalServerError, 500, "trace query failed", traceIDFrom(r))
			return
		}
		normalized = len(direct) > 0
	}
	derived, err := d.Store.FindDerivedTraces(val, relTol, nil)
	if err != nil {
		writeError(w, http.StatusInternalServerError, 500, "derived query failed", traceIDFrom(r))
		return
	}
	toRow := func(e store.TraceEntry) traceEntryRow {
		return traceEntryRow{
			FilePath: e.FilePath, LineNo: e.LineNo, ValueText: e.ValueText,
			ValueReal: e.ValueReal, Context: e.Context, RunID: e.RunID,
		}
	}
	directRows := make([]traceEntryRow, 0, len(direct))
	for _, e := range direct {
		directRows = append(directRows, toRow(e))
	}
	derivedRows := make([]derivedRow, 0, len(derived))
	for _, m := range derived {
		derivedRows = append(derivedRows, derivedRow{
			Method: m.Method, A: toRow(m.A), B: toRow(m.B),
		})
	}
	writeJSON(w, map[string]any{
		"value": val, "rel_tol": relTol, "normalized_percent": normalized,
		"direct": directRows, "derived": derivedRows,
	})
}

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}

func traceIDFrom(r *http.Request) string {
	if id, ok := r.Context().Value(ctxTraceID).(string); ok {
		return id
	}
	return ""
}
