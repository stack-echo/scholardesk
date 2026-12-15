package gateway

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"github.com/stack-echo/scholardesk/control-plane/internal/store"
)

// issue #45：DONE 任务的 GET 返回 result_json 全文（dogfooding 发现 #1 的修复验收）
func TestGetTaskReturnsResultJSON(t *testing.T) {
	db, err := store.Open(filepath.Join(t.TempDir(), "desk.db"))
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { db.Close() })

	if err := db.InsertTask(&store.Task{TaskID: "01JG", Scene: "qa", Action: "ask", ArgsJSON: `{}`}); err != nil {
		t.Fatalf("insert: %v", err)
	}
	if err := db.FinishTask("01JG", "DONE", "ok"); err != nil {
		t.Fatalf("finish: %v", err)
	}
	if err := db.SaveTaskResult("01JG", `{"answer":"28.4 BLEU","refused":false}`); err != nil {
		t.Fatalf("save result: %v", err)
	}

	mux := NewMuxWithDeps(&Deps{Store: db})
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/v1/tasks/01JG", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("want 200, got %d", rec.Code)
	}
	var resp struct {
		Data struct {
			State      string          `json:"state"`
			ResultJSON json.RawMessage `json:"result_json"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if resp.Data.State != "DONE" {
		t.Fatalf("want DONE, got %s", resp.Data.State)
	}
	var result struct {
		Answer string `json:"answer"`
	}
	if err := json.Unmarshal(resp.Data.ResultJSON, &result); err != nil || result.Answer != "28.4 BLEU" {
		t.Fatalf("result_json missing/wrong: %s %v", resp.Data.ResultJSON, err)
	}
}

// 老任务/无结果任务：安静省略 result_json，不报错
func TestGetTaskWithoutResultOmitsField(t *testing.T) {
	db, err := store.Open(filepath.Join(t.TempDir(), "desk.db"))
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { db.Close() })
	if err := db.InsertTask(&store.Task{TaskID: "01JH", Scene: "qa", Action: "ask", ArgsJSON: `{}`}); err != nil {
		t.Fatalf("insert: %v", err)
	}
	if err := db.FinishTask("01JH", "DONE", "ok"); err != nil {
		t.Fatalf("finish: %v", err)
	}
	mux := NewMuxWithDeps(&Deps{Store: db})
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/v1/tasks/01JH", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("want 200, got %d", rec.Code)
	}
	var raw map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &raw); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if _, exists := raw["data"].(map[string]any)["result_json"]; exists {
		t.Fatal("result_json should be omitted when absent")
	}
}
