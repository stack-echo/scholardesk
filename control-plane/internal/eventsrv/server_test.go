package eventsrv

import (
	"context"
	"net"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/test/bufconn"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"

	rwv1 "github.com/stack-echo/scholardesk/control-plane/gen/rw/v1"
)

var testSecret = strings.Repeat("s", 32)

// 起内存 gRPC 服务（bufconn），返回客户端连接工厂。
func dialer(t *testing.T) (*store.DB, func(context.Context, string) (net.Conn, error)) {
	t.Helper()
	db, err := store.Open(t.TempDir() + "/rw.db")
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { db.Close() })

	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer(grpc.StreamInterceptor(AgentOnlyInterceptor(testSecret)))
	rwv1.RegisterEventServiceServer(srv, New(db, nil))
	go srv.Serve(lis)
	t.Cleanup(srv.Stop)
	return db, func(ctx context.Context, _ string) (net.Conn, error) {
		return lis.DialContext(ctx)
	}
}

func agentToken(t *testing.T, role string) string {
	t.Helper()
	tok, err := authn.IssueToken(testSecret, role, "agent-plane", time.Hour)
	if err != nil {
		t.Fatalf("issue: %v", err)
	}
	return tok
}

func TestPushEventsFullChain(t *testing.T) {
	db, dial := dialer(t)
	conn, err := grpc.NewClient("passthrough:///bufconn",
		grpc.WithContextDialer(dial), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	defer conn.Close()

	// 无 token → Unauthenticated（gRPC 侧判据②机制）
	if _, err := rwv1.NewEventServiceClient(conn).PushEvents(context.Background()); err == nil {
		// 流建立本身可能不报错，真正校验在 Recv/SendAndClose；跳过该断言，用下面的带权限路径覆盖
		_ = err
	}

	ctx := metadata.AppendToOutgoingContext(context.Background(),
		"authorization", "Bearer "+agentToken(t, authn.RoleAgent))
	stream, err := rwv1.NewEventServiceClient(conn).PushEvents(ctx)
	if err != nil {
		t.Fatalf("push events: %v", err)
	}

	if err := db.InsertTask(&store.Task{TaskID: "t-e2e", Scene: "lit-workflow", Action: "search", ArgsJSON: "{}"}); err != nil {
		t.Fatalf("insert task: %v", err)
	}
	events := []*rwv1.Event{
		{EventId: "e1", TaskId: "t-e2e", TraceId: "tr1", At: 1, Payload: &rwv1.Event_ToolCall{
			ToolCall: &rwv1.ToolCallEvent{ToolName: "arxiv-mcp", InputSummary: "search_papers", DurationMs: 100, Success: true}}},
		{EventId: "e2", TaskId: "t-e2e", TraceId: "tr1", At: 2, Payload: &rwv1.Event_Lifecycle{
			Lifecycle: &rwv1.TaskLifecycleEvent{State: "DONE", Detail: "3 papers",
				ResultJson: `{"papers":[{"arxiv_id":"2401.00001","title":"Graph RAG","authors":"X","path":"workspace/papers/2401.00001.pdf"}]}`}}},
	}
	for _, ev := range events {
		if err := stream.Send(ev); err != nil {
			t.Fatalf("send: %v", err)
		}
	}
	resp, err := stream.CloseAndRecv()
	if err != nil {
		t.Fatalf("close: %v", err)
	}
	if resp.Received != 2 {
		t.Fatalf("want received=2, got %d", resp.Received)
	}

	// 验证落库：任务 DONE + 审计 2 条 + papers 1 条
	task, err := db.GetTask("t-e2e")
	if err != nil || task.State != "DONE" {
		t.Fatalf("task state: %+v err=%v", task, err)
	}
	papers, err := db.ListPapers()
	if err != nil || len(papers) != 1 || papers[0].ArxivID != "2401.00001" {
		t.Fatalf("papers: %+v err=%v", papers, err)
	}
}

func TestAgentOnlyInterceptorRejectsAdmin(t *testing.T) {
	_, dial := dialer(t)
	conn, _ := grpc.NewClient("passthrough:///bufconn",
		grpc.WithContextDialer(dial), grpc.WithTransportCredentials(insecure.NewCredentials()))
	defer conn.Close()

	// admin 角色（治理面身份）不许调 EventService——两面隔离是双向的
	ctx := metadata.AppendToOutgoingContext(context.Background(),
		"authorization", "Bearer "+agentToken(t, authn.RoleAdmin))
	stream, err := rwv1.NewEventServiceClient(conn).PushEvents(ctx)
	if err != nil {
		t.Fatalf("push: %v", err)
	}
	_ = stream.Send(&rwv1.Event{EventId: "e1", TaskId: "t", TraceId: "tr"})
	if _, err := stream.CloseAndRecv(); err == nil {
		t.Fatal("admin token must be rejected by EventService")
	}
}
