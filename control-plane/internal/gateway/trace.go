package gateway

import (
	"context"
	"net/http"

	"go.opentelemetry.io/otel"

	"github.com/stack-echo/scholardesk/control-plane/internal/telemetry"
)

// Trace 中间件：trace_id 产生点（技术设计 §9）+ 每请求一个 OTel span。
// 在 Authz 之前执行；/healthz 豁免（健康检查不产生追踪噪音）。
func Trace(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/healthz" {
			next.ServeHTTP(w, r)
			return
		}
		traceID := r.Header.Get("X-Trace-Id")
		if !telemetry.IsValidTraceID(traceID) {
			traceID = telemetry.NewTraceID()
		}
		ctx := telemetry.ContextWithTrace(r.Context(), traceID)
		ctx, span := otel.Tracer("gateway").Start(ctx, "http "+r.Method+" "+r.URL.Path)
		defer span.End()
		ctx = context.WithValue(ctx, ctxTraceID, traceID)
		next.ServeHTTP(w, r.WithContext(ctx))
	})
}
