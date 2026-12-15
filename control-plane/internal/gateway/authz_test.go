package gateway

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"
)

var authzTestSecret = strings.Repeat("s", 32)

// protected 是测试用的受保护路由：返回 200 证明中间件放行。
// db 用于验证"拒绝必落审计"（判据②）。
func protected(t *testing.T) (http.Handler, *store.DB) {
	t.Helper()
	db, err := store.Open(t.TempDir() + "/desk.db")
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { db.Close() })
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/v1/tasks/{id}", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"code":0}`))
	})
	return Authz(authzTestSecret, db)(mux), db
}

type errBody struct {
	Code    int    `json:"code"`
	TraceID string `json:"trace_id"`
}

// 冻结验收（技术设计 §11）：无 token / 过期 token / 错角色 / 正常，4 用例。
func TestAuthz(t *testing.T) {
	mk := func(role string, ttl time.Duration) string {
		tok, err := authn.IssueToken(authzTestSecret, role, "test", ttl)
		if err != nil {
			t.Fatalf("issue token: %v", err)
		}
		return tok
	}

	cases := []struct {
		name       string
		authHeader string
		wantStatus int
		wantCode   int
	}{
		{"无 token", "", http.StatusUnauthorized, CodeUnauthenticated},
		{"过期 token", "Bearer " + mk(authn.RoleAdmin, -time.Hour), http.StatusUnauthorized, CodeUnauthenticated},
		{"错角色（agent 访问治理面）", "Bearer " + mk(authn.RoleAgent, time.Hour), http.StatusForbidden, CodeForbidden},
		{"正常（admin）", "Bearer " + mk(authn.RoleAdmin, time.Hour), http.StatusOK, 0},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			handler, db := protected(t)
			req := httptest.NewRequest(http.MethodGet, "/api/v1/tasks/01JXXX", nil)
			if tc.authHeader != "" {
				req.Header.Set("Authorization", tc.authHeader)
			}
			rec := httptest.NewRecorder()
			handler.ServeHTTP(rec, req)

			if rec.Code != tc.wantStatus {
				t.Fatalf("want status %d, got %d", tc.wantStatus, rec.Code)
			}
			if tc.wantStatus == http.StatusOK {
				return
			}
			var body errBody
			if err := json.NewDecoder(rec.Body).Decode(&body); err != nil {
				t.Fatalf("decode error body: %v", err)
			}
			if body.Code != tc.wantCode {
				t.Fatalf("want code %d, got %d", tc.wantCode, body.Code)
			}
			if body.TraceID == "" {
				t.Fatal("error response must carry trace_id (§7/§9)")
			}
			// 判据②：每次拒绝必须落一条 authz_deny 审计记录（append-only）
			var n int
			if err := db.Raw().QueryRow(
				`SELECT COUNT(1) FROM audit_records WHERE type='authz_deny' AND trace_id=?`,
				body.TraceID).Scan(&n); err != nil || n != 1 {
				t.Fatalf("denial must be audited exactly once, n=%d err=%v", n, err)
			}
		})
	}
}

func TestAuthzBypassesHealthz(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	rec := httptest.NewRecorder()
	Authz(authzTestSecret, nil)(NewMux()).ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("healthz must bypass authz, got %d", rec.Code)
	}
}
