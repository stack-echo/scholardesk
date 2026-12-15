// Package eventsrv 实现 EventService gRPC 服务（agent 面 → 控制面的事件入口）。
// 安全纪律（技术设计 §10）：agent 角色的唯一通道——gRPC 拦截器强制 role=agent，
// 治理面 REST 对 agent 一律 403，两面权限在机制层隔离。
package eventsrv

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"strings"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/cost"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"
	"github.com/stack-echo/scholardesk/control-plane/internal/telemetry"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

// Server 实现 deskv1.EventServiceServer。
type Server struct {
	deskv1.UnimplementedEventServiceServer
	store *store.DB
	cost  *cost.Ledger
}

func New(db *store.DB, ledger *cost.Ledger) *Server { return &Server{store: db, cost: ledger} }

// PushEvents：客户端流，agent 面批量上报事件。
// 每个事件写一条 audit_records（append-only）；lifecycle 事件驱动任务终态与产物登记。
// span 以首个事件的 trace_id 接续上游 trace（跨进程穿通的控制面侧锚点）。
func (s *Server) PushEvents(stream grpc.ClientStreamingServer[deskv1.Event, deskv1.PushEventsResponse]) error {
	var received int64
	var span trace.Span
	defer func() {
		if span != nil {
			span.End()
		}
	}()
	for {
		ev, err := stream.Recv()
		if err == io.EOF {
			return stream.SendAndClose(&deskv1.PushEventsResponse{Received: received})
		}
		if err != nil {
			return err
		}
		if span == nil {
			ctx := telemetry.ContextWithTrace(context.Background(), ev.TraceId)
			_, span = otel.Tracer("eventsrv").Start(ctx, "eventsrv.PushEvents")
		}
		received++
		s.handle(ev)
	}
}

func (s *Server) handle(ev *deskv1.Event) {
	ctx := context.Background()
	_ = s.store.MarkRunning(ev.TaskId) // 首个事件到达即视为 RUNNING

	switch p := ev.Payload.(type) {
	case *deskv1.Event_ToolCall:
		summary := p.ToolCall.InputSummary
		if !p.ToolCall.Success && p.ToolCall.Error != "" {
			// 失败原因的留痕（判据②的观测数据源）：summary 带 error 尾部
			summary = summary + " | error: " + p.ToolCall.Error
		}
		s.insertAudit(ev, "tool_call", p.ToolCall.ToolName, summary,
			p.ToolCall.Success, 0, 0)
	case *deskv1.Event_TokenUsage:
		tu := p.TokenUsage
		s.insertAudit(ev, "token_usage", tu.Model, "", true, tu.InputTokens, tu.OutputTokens)
		// 成本台账（判据④的对账数据源）+ 累计实际用量（lifecycle 结算用）
		if s.cost != nil {
			ctx := context.Background()
			if err := s.store.InsertCostLedger(&store.CostEntry{
				TaskID: ev.TaskId, Model: tu.Model,
				TokensIn: tu.InputTokens, TokensOut: tu.OutputTokens,
				PriceMicro: cost.PriceMicro(tu.Model, tu.InputTokens, tu.OutputTokens),
			}); err != nil {
				slog.Error("insert cost ledger failed", "task_id", ev.TaskId, "err", err)
			}
			if err := s.cost.AddUsage(ctx, ev.TaskId, tu.InputTokens+tu.OutputTokens); err != nil {
				slog.Error("add usage failed", "task_id", ev.TaskId, "err", err)
			}
		}
	case *deskv1.Event_Progress:
		s.insertAudit(ev, "progress", "", p.Progress.Message, true, 0, 0)
	case *deskv1.Event_Lifecycle:
		s.handleLifecycle(ev, p.Lifecycle)
	default:
		slog.Warn("unknown event payload", "event_id", ev.EventId)
	}
	_ = ctx
}

func (s *Server) handleLifecycle(ev *deskv1.Event, lc *deskv1.TaskLifecycleEvent) {
	s.insertAudit(ev, "lifecycle", "", lc.Detail, lc.State == "DONE", 0, 0)
	// 结算：按实际用量退预留差额（占位扣减的对称操作，§5 数据流）
	if s.cost != nil {
		ctx := context.Background()
		if used, err := s.cost.GetUsage(ctx, ev.TaskId); err == nil && used >= 0 {
			if refund, err := s.cost.Settle(ctx, ev.TaskId, used); err != nil {
				slog.Error("settle failed", "task_id", ev.TaskId, "err", err)
			} else if refund > 0 {
				slog.Info("budget settled", "task_id", ev.TaskId, "used", used, "refund", refund)
			}
			_ = s.cost.ClearUsage(ctx, ev.TaskId)
		}
	}
	if err := s.store.FinishTask(ev.TaskId, lc.State, lc.Detail); err != nil {
		slog.Error("finish task failed", "task_id", ev.TaskId, "err", err)
		return
	}
	// 结果全文持久化（issue #45，dogfooding 发现 #1）：所有场景的 DONE 结果落
	// task_results，不再只有 lit-workflow 消费 result_json
	if lc.ResultJson != "" && lc.State == "DONE" {
		if err := s.store.SaveTaskResult(ev.TaskId, lc.ResultJson); err != nil {
			slog.Error("save task result failed", "task_id", ev.TaskId, "err", err)
		}
	}
	// 产物登记：lit-workflow 的 result_json 约定为 {"papers": [...]}，
	// trace/scan 的约定为 {"entries": [...]}。soak 实测（2026-12-07）：memory/write
	// 的结果也有 "entries" 键但类型是数字——强类型 Unmarshal 整批失败刷错误日志。
	// 先用宽松预检（键存在且类型是数组）再强类型解析：非本场景的结果安静跳过，
	// 类型冲突和真损坏分开——前者是常态不是事故。
	if lc.ResultJson == "" || lc.State != "DONE" {
		return
	}
	var probe map[string]json.RawMessage
	if err := json.Unmarshal([]byte(lc.ResultJson), &probe); err != nil {
		slog.Error("parse result_json failed", "task_id", ev.TaskId, "err", err)
		return
	}
	hasArray := func(key string) bool {
		raw, ok := probe[key]
		return ok && len(raw) > 0 && raw[0] == '['
	}
	var result struct {
		Papers []struct {
			ArxivID string `json:"arxiv_id"`
			Title   string `json:"title"`
			Authors string `json:"authors"`
			Path    string `json:"path"`
		} `json:"papers"`
		// F4 溯源索引（issue #26）：trace/scan 的 result_json 约定为 {"entries": [...]}，
		// 与 papers 同一"产物登记"先例——agent 面不直连 db，经事件流落地
		Entries []struct {
			RunID     string  `json:"run_id"`
			FilePath  string  `json:"file_path"`
			LineNo    int     `json:"line_no"`
			ValueText string  `json:"value_text"`
			ValueReal float64 `json:"value_real"`
			Context   string  `json:"context"`
		} `json:"entries"`
	}
	if hasArray("papers") || hasArray("entries") {
		if err := json.Unmarshal([]byte(lc.ResultJson), &result); err != nil {
			slog.Error("parse product result_json failed", "task_id", ev.TaskId, "err", err)
			return
		}
	}
	for _, p := range result.Papers {
		if err := s.store.InsertPaper(&store.Paper{
			ArxivID: p.ArxivID, Title: p.Title, Authors: p.Authors,
			Path: p.Path, TaskID: ev.TaskId,
		}); err != nil {
			slog.Error("insert paper failed", "arxiv_id", p.ArxivID, "err", err)
		}
	}
	if len(result.Entries) > 0 {
		entries := make([]store.TraceEntry, 0, len(result.Entries))
		for _, e := range result.Entries {
			entries = append(entries, store.TraceEntry{
				TaskID: ev.TaskId, RunID: e.RunID, FilePath: e.FilePath,
				LineNo: e.LineNo, ValueText: e.ValueText, ValueReal: e.ValueReal,
				Context: e.Context,
			})
		}
		if inserted, skipped, err := s.store.InsertTraceEntries(entries); err != nil {
			slog.Error("insert trace entries failed", "task_id", ev.TaskId, "err", err)
		} else {
			// #47：新增/跳过计数让重复扫描可观测（重复执行 skipped>0 是正常幂等命中）
			slog.Info("trace entries indexed", "task_id", ev.TaskId,
				"inserted", inserted, "skipped", skipped)
		}
	}
}

func (s *Server) insertAudit(ev *deskv1.Event, typ, target, summary string, ok bool, tin, tout int64) {
	if len(summary) > 200 {
		summary = summary[:200] // §6.1：摘要 ≤200 字符，不落敏感内容
	}
	if err := s.store.InsertAudit(&store.Audit{
		EventID: ev.EventId, TaskID: ev.TaskId, TraceID: ev.TraceId,
		Type: typ, Target: target, Summary: summary, OK: ok,
		TokensIn: tin, TokensOut: tout,
	}); err != nil {
		slog.Error("insert audit failed", "event_id", ev.EventId, "err", err)
	}
}

// AgentOnlyInterceptor：流式拦截器，强制 role=agent（§10：agent 唯一通道是 EventService）。
func AgentOnlyInterceptor(secret string) grpc.StreamServerInterceptor {
	return func(srv any, ss grpc.ServerStream, info *grpc.StreamServerInfo, handler grpc.StreamHandler) error {
		md, ok := metadata.FromIncomingContext(ss.Context())
		if !ok {
			return status.Error(codes.Unauthenticated, "missing metadata")
		}
		var token string
		for _, v := range md.Get("authorization") {
			token = strings.TrimPrefix(v, "Bearer ")
		}
		claims, err := authn.VerifyToken(secret, token)
		if err != nil {
			return status.Error(codes.Unauthenticated, "invalid token")
		}
		if claims.Role != authn.RoleAgent {
			return status.Error(codes.PermissionDenied, "agent role required")
		}
		return handler(srv, ss)
	}
}
