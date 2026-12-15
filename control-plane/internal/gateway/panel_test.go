package gateway

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/stack-echo/scholardesk/control-plane/internal/store"
)

func panelDeps(t *testing.T) *Deps {
	t.Helper()
	db, err := store.Open(t.TempDir() + "/desk.db")
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { db.Close() })
	return &Deps{Store: db}
}

func TestListAudits(t *testing.T) {
	d := panelDeps(t)
	for i, typ := range []string{"tool_call", "tool_call", "authz_deny"} {
		if err := d.Store.InsertAudit(&store.Audit{
			EventID: "e-" + typ + "-" + string(rune('a'+i)), TraceID: "tr", Actor: "admin",
			Type: typ, Target: "target", Summary: "s", OK: true,
		}); err != nil {
			t.Fatalf("insert audit: %v", err)
		}
	}
	mux := NewMuxWithDeps(d)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/audits?type=tool_call", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("code = %d, body = %s", rec.Code, rec.Body)
	}
	var body struct {
		Data []auditRow `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if len(body.Data) != 2 || body.Data[0].Type != "tool_call" {
		t.Fatalf("unexpected rows: %+v", body.Data)
	}

	// 无类型过滤 → 全部 3 条
	rec = httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/audits", nil))
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if len(body.Data) != 3 {
		t.Fatalf("want 3 rows, got %d", len(body.Data))
	}
}

func TestCostSummary(t *testing.T) {
	d := panelDeps(t)
	entries := []store.CostEntry{
		{TaskID: "t1", Model: "deepseek-chat", TokensIn: 100, TokensOut: 20, PriceMicro: 50},
		{TaskID: "t2", Model: "deepseek-chat", TokensIn: 200, TokensOut: 30, PriceMicro: 70},
		{TaskID: "t3", Model: "qwen3-vl-plus", TokensIn: 500, TokensOut: 80, PriceMicro: 900},
	}
	for _, e := range entries {
		if err := d.Store.InsertCostLedger(&e); err != nil {
			t.Fatalf("insert cost: %v", err)
		}
	}
	mux := NewMuxWithDeps(d)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/cost/summary", nil))
	var body struct {
		ByModel []store.CostSummaryRow `json:"by_model"`
		Total   store.CostSummaryRow   `json:"total"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if len(body.ByModel) != 2 {
		t.Fatalf("want 2 models, got %d", len(body.ByModel))
	}
	// qwen3-vl-plus 580 tokens 应排第一
	if body.ByModel[0].Model != "qwen3-vl-plus" || body.ByModel[0].TokensIn != 500 {
		t.Fatalf("unexpected first row: %+v", body.ByModel[0])
	}
	if body.Total.TokensIn != 800 || body.Total.TokensOut != 130 || body.Total.PriceMicro != 1020 {
		t.Fatalf("unexpected total: %+v", body.Total)
	}
}

func TestTraceQuery(t *testing.T) {
	d := panelDeps(t)
	entries := []store.TraceEntry{
		{TaskID: "t1", RunID: "run1", FilePath: "log/a.txt", LineNo: 3, ValueText: "86.57", ValueReal: 86.57, Context: "acc row"},
		{TaskID: "t1", RunID: "run1", FilePath: "log/a.txt", LineNo: 9, ValueText: "2294", ValueReal: 2294, Context: "dataset size"},
	}
	if _, _, err := d.Store.InsertTraceEntries(entries); err != nil {
		t.Fatalf("insert traces: %v", err)
	}
	mux := NewMuxWithDeps(d)

	// 直接命中
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/trace/query?value=86.57", nil))
	var body struct {
		Direct  []traceEntryRow `json:"direct"`
		Derived []derivedRow    `json:"derived"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if len(body.Direct) != 1 || body.Direct[0].ValueReal != 86.57 {
		t.Fatalf("unexpected direct: %+v", body.Direct)
	}

	// value 非数字 → 400
	rec = httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/api/v1/trace/query?value=abc", nil))
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("want 400, got %d", rec.Code)
	}
}

func TestPanelServesHTML(t *testing.T) {
	mux := NewMuxWithDeps(panelDeps(t))
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest("GET", "/panel/", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("code = %d", rec.Code)
	}
	if !strings.Contains(rec.Body.String(), "ScholarDesk 只读面板") {
		t.Fatal("panel html missing title")
	}
	if ct := rec.Header().Get("Content-Type"); !strings.Contains(ct, "text/html") {
		t.Fatalf("content-type = %s", ct)
	}
}
