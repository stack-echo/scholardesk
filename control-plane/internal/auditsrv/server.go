// Package auditsrv 实现 AuditService gRPC 服务（溯源/审计的只读查询面）。
// 安全纪律：§10 细化——agent 的唯一【写】通道仍是 EventService；
// AuditService.QueryTrace 是 agent 的只读查询通道（每次调用落审计，类型 trace_query）。
// admin（CLI / W7 只读面板）同样走此服务，不加 REST 孪生路径。
package auditsrv

import (
	"context"
	"log/slog"
	"strings"

	"github.com/oklog/ulid/v2"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

// DefaultRelTol 值查默认相对容差（阶梯第一级，issue #27 预注册规则）。
const DefaultRelTol = 1e-6

// Server 实现 deskv1.AuditServiceServer。
type Server struct {
	deskv1.UnimplementedAuditServiceServer
	store *store.DB
}

func New(db *store.DB) *Server { return &Server{store: db} }

// QueryTrace 溯源查询：值查（value 设置）/ 派生匹配（derived=true）两种模式互斥；
// artifact+locator 模式留给 W7 只读面板（v1 未实现）。
func (s *Server) QueryTrace(ctx context.Context, q *deskv1.TraceQuery) (*deskv1.TraceResult, error) {
	tol := q.RelTol
	if tol <= 0 {
		tol = DefaultRelTol
	}
	switch {
	case q.Value == nil && !q.Derived:
		return nil, status.Error(codes.Unimplemented, "artifact+locator mode not implemented (W7)")
	case q.Derived && q.Value == nil:
		return nil, status.Error(codes.InvalidArgument, "derived mode requires value")
	}

	res := &deskv1.TraceResult{}
	if q.Derived {
		matches, err := s.store.FindDerivedTraces(*q.Value, tol, q.ContextTerms)
		if err != nil {
			return nil, status.Errorf(codes.Internal, "derived query: %v", err)
		}
		for _, m := range matches {
			res.Matches = append(res.Matches, &deskv1.TraceMatch{
				Method:  m.Method,
				Sources: []*deskv1.TraceCandidate{toCandidate(m.A), toCandidate(m.B)},
			})
		}
	} else {
		entries, err := s.store.FindTraceByValue(*q.Value, tol)
		if err != nil {
			return nil, status.Errorf(codes.Internal, "value query: %v", err)
		}
		for _, e := range entries {
			res.Matches = append(res.Matches, &deskv1.TraceMatch{
				Method:  "value",
				Sources: []*deskv1.TraceCandidate{toCandidate(e)},
			})
		}
	}

	// 只读查询也进审计：谁查了什么值、命中几条——溯源功能自身的治理留痕。
	mode := "value"
	if q.Derived {
		mode = "derived"
	}
	if err := s.store.InsertAudit(&store.Audit{
		EventID: ulid.Make().String(), TaskID: "audit-query", TraceID: "auditsrv",
		Type: "trace_query", Target: mode,
		Summary: "value lookup, matches=" + itoa(len(res.Matches)),
		OK:      true,
	}); err != nil {
		slog.Error("audit trace_query failed", "err", err)
	}
	return res, nil
}

func toCandidate(e store.TraceEntry) *deskv1.TraceCandidate {
	return &deskv1.TraceCandidate{
		TaskId:     e.TaskID,
		RunId:      e.RunID,
		SourceFile: e.FilePath,
		Line:       int64(e.LineNo),
		ValueText:  e.ValueText,
		ValueReal:  e.ValueReal,
		Context:    e.Context,
	}
}

func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	var b [8]byte
	i := len(b)
	for n > 0 {
		i--
		b[i] = byte('0' + n%10)
		n /= 10
	}
	return string(b[i:])
}

// ReadOnlyInterceptor：一元拦截器，AuditService 放行 agent 与 admin（只读面）。
// agent 的写通道纪律（仅 EventService）不受影响——本服务没有任何写语义。
func ReadOnlyInterceptor(secret string) grpc.UnaryServerInterceptor {
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		md, ok := metadata.FromIncomingContext(ctx)
		if !ok {
			return nil, status.Error(codes.Unauthenticated, "missing metadata")
		}
		var token string
		for _, v := range md.Get("authorization") {
			token = strings.TrimPrefix(v, "Bearer ")
		}
		claims, err := authn.VerifyToken(secret, token)
		if err != nil {
			return nil, status.Error(codes.Unauthenticated, "invalid token")
		}
		if claims.Role != authn.RoleAgent && claims.Role != authn.RoleAdmin {
			return nil, status.Error(codes.PermissionDenied, "agent or admin role required")
		}
		return handler(ctx, req)
	}
}
