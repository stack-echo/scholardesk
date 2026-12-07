package gateway

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"strings"

	"github.com/oklog/ulid/v2"
	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"
	"github.com/stack-echo/scholardesk/control-plane/internal/telemetry"
)

// 统一错误响应（技术设计 §7）
const (
	CodeUnauthenticated = 40100 // 未认证（无/坏 token）
	CodeForbidden       = 40300 // 已认证无权限（角色不够）
)

type ctxKey string

const (
	ctxClaims  ctxKey = "claims"
	ctxTraceID ctxKey = "trace_id"
)

// ClaimsFrom 取出请求携带的身份（下游 handler 用）。
func ClaimsFrom(r *http.Request) *authn.Claims {
	c, _ := r.Context().Value(ctxClaims).(*authn.Claims)
	return c
}

// TraceIDFrom 取出本请求的 trace_id。
func TraceIDFrom(r *http.Request) string {
	s, _ := r.Context().Value(ctxTraceID).(string)
	return s
}

// Authz 中间件：先认证（Bearer JWT）后鉴权（角色→路由策略）。
// 失败即 401/403、写 audit_records（type=authz_deny，append-only）——判据②的产生点。
// /healthz 豁免（技术设计 §5）；/panel/ 是静态 HTML 壳，无数据，豁免（§15）——
// 浏览器导航拿不到 Authorization 头，数据 API 仍全部 admin 保护。
func Authz(secret string, db *store.DB) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/healthz" || strings.HasPrefix(r.URL.Path, "/panel/") {
				next.ServeHTTP(w, r)
				return
			}
			// trace_id：正常路径由 Trace 中间件产生（32-hex，OTel 兼容）；
			// 独立使用 Authz（如单测）时兜底生成
			traceID := TraceIDFrom(r)
			if traceID == "" {
				traceID = telemetry.NewTraceID()
			}

			token := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
			claims, err := authn.VerifyToken(secret, token)
			if token == "" || err != nil {
				deny(w, r, db, http.StatusUnauthorized, CodeUnauthenticated, "missing or invalid token", traceID, "anonymous")
				return
			}
			if !roleAllowed(claims.Role, r) {
				deny(w, r, db, http.StatusForbidden, CodeForbidden, "role not allowed on this route", traceID, claims.Role)
				return
			}
			ctx := context.WithValue(r.Context(), ctxClaims, claims)
			ctx = context.WithValue(ctx, ctxTraceID, traceID)
			next.ServeHTTP(w, r.WithContext(ctx))
		})
	}
}

// roleAllowed 是角色→路由的鉴权策略表。
// REST 面（/api/v1/*）是治理面：仅 admin。agent 角色的唯一通道是 gRPC EventService（§10），
// 在 REST 面一律 403——执行面不碰治理面。
func roleAllowed(role string, r *http.Request) bool {
	if strings.HasPrefix(r.URL.Path, "/api/v1/") {
		return role == authn.RoleAdmin
	}
	if strings.HasPrefix(r.URL.Path, "/panel/") {
		return role == authn.RoleAdmin // W7 只读面板同属治理面
	}
	return false // 未列入 API 表的路径默认拒绝
}

func deny(w http.ResponseWriter, r *http.Request, db *store.DB, status, code int, message, traceID, role string) {
	slog.Warn("authz deny",
		"trace_id", traceID, "module", "authz",
		"path", r.URL.Path, "role", role, "code", code)
	// 落审计（append-only）：判据②"应拦全拦"的观测数据源
	if db != nil {
		if err := db.InsertAudit(&store.Audit{
			EventID: ulid.Make().String(), TraceID: traceID, Actor: role,
			Type: "authz_deny", Target: r.Method + " " + r.URL.Path,
			Summary: message, OK: false,
		}); err != nil {
			slog.Error("authz deny audit failed", "err", err)
		}
	}
	writeError(w, status, code, message, traceID)
}

func writeError(w http.ResponseWriter, status, code int, message, traceID string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"code": code, "message": message, "trace_id": traceID,
	})
}
