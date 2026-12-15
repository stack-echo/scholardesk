package auditsrv

import (
	"context"
	"net"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

var testSecret = strings.Repeat("s", 32)

func dialer(t *testing.T) (*store.DB, deskv1.AuditServiceClient) {
	t.Helper()
	db, err := store.Open(t.TempDir() + "/desk.db")
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { db.Close() })

	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer(grpc.UnaryInterceptor(ReadOnlyInterceptor(testSecret)))
	deskv1.RegisterAuditServiceServer(srv, New(db))
	go srv.Serve(lis)
	t.Cleanup(srv.Stop)

	conn, err := grpc.NewClient("passthrough:///bufconn",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return lis.DialContext(ctx)
		}),
		grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	t.Cleanup(func() { conn.Close() })
	return db, deskv1.NewAuditServiceClient(conn)
}

func tokenCtx(t *testing.T, role string) context.Context {
	t.Helper()
	tok, err := authn.IssueToken(testSecret, role, "tester", time.Hour)
	if err != nil {
		t.Fatalf("issue: %v", err)
	}
	return metadata.AppendToOutgoingContext(context.Background(), "authorization", "Bearer "+tok)
}

func seed(t *testing.T, db *store.DB) {
	t.Helper()
	entries := []store.TraceEntry{
		{TaskID: "t1", RunID: "run-a", FilePath: "exp/train.log", LineNo: 1, ValueText: "0.412", ValueReal: 0.412, Context: "epoch 2: loss=0.412"},
		{TaskID: "t1", RunID: "run-a", FilePath: "exp/train.log", LineNo: 2, ValueText: "0.281", ValueReal: 0.281, Context: "aux loss=0.281"},
		{TaskID: "t1", RunID: "run-a", FilePath: "exp/eval.log", LineNo: 5, ValueText: "87.5%", ValueReal: 0.875, Context: "acc 87.5%"},
	}
	if _, _, err := db.InsertTraceEntries(entries); err != nil {
		t.Fatalf("seed: %v", err)
	}
}

func TestQueryTraceValueMode(t *testing.T) {
	db, cli := dialer(t)
	seed(t, db)

	v := 0.875
	res, err := cli.QueryTrace(tokenCtx(t, authn.RoleAgent), &deskv1.TraceQuery{Value: &v})
	if err != nil {
		t.Fatalf("query: %v", err)
	}
	if len(res.Matches) != 1 || res.Matches[0].Method != "value" {
		t.Fatalf("want 1 value match, got %+v", res.Matches)
	}
	c := res.Matches[0].Sources[0]
	if c.ValueText != "87.5%" || c.Line != 5 || c.RunId != "run-a" {
		t.Fatalf("bad candidate: %+v", c)
	}

	// admin 角色同样放行（CLI / W7 面板通道）
	if _, err := cli.QueryTrace(tokenCtx(t, authn.RoleAdmin), &deskv1.TraceQuery{Value: &v}); err != nil {
		t.Fatalf("admin query: %v", err)
	}

	// 审计留痕：两次 trace_query
	n, err := db.CountAuditsByType("trace_query")
	if err != nil {
		t.Fatalf("count audit: %v", err)
	}
	if n != 2 {
		t.Fatalf("want 2 trace_query audits, got %d", n)
	}
}

func TestQueryTraceDerived(t *testing.T) {
	db, cli := dialer(t)
	// 乘积族口径（#28 修订：和/差已移除）：417 × 6 = 2502
	if _, _, err := db.InsertTraceEntries([]store.TraceEntry{
		{TaskID: "t1", RunID: "run-b", FilePath: "split.json", LineNo: 1, ValueText: "417", ValueReal: 417, Context: "test identities=417"},
		{TaskID: "t1", RunID: "run-b", FilePath: "cfg.yaml", LineNo: 2, ValueText: "6", ValueReal: 6, Context: "renders per identity: 6"},
	}); err != nil {
		t.Fatalf("seed: %v", err)
	}

	v := 2502.0
	res, err := cli.QueryTrace(tokenCtx(t, authn.RoleAgent),
		&deskv1.TraceQuery{Value: &v, Derived: true})
	if err != nil {
		t.Fatalf("derived query: %v", err)
	}
	var found bool
	for _, m := range res.Matches {
		if m.Method == "derived-product" && len(m.Sources) == 2 {
			found = true
		}
	}
	if !found {
		t.Fatalf("want derived-product match, got %+v", res.Matches)
	}

	// 直接值查 2502 应无命中（派生不是撞大运）
	res2, err := cli.QueryTrace(tokenCtx(t, authn.RoleAgent), &deskv1.TraceQuery{Value: &v})
	if err != nil {
		t.Fatalf("value query: %v", err)
	}
	if len(res2.Matches) != 0 {
		t.Fatalf("want 0 direct matches for 2502, got %d", len(res2.Matches))
	}
}

func TestQueryTraceAuthz(t *testing.T) {
	_, cli := dialer(t)
	v := 0.875

	// 无 token → Unauthenticated
	if _, err := cli.QueryTrace(context.Background(), &deskv1.TraceQuery{Value: &v}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("no token: want Unauthenticated, got %v", err)
	}
	// artifact 模式 → Unimplemented（W7 才做）
	if _, err := cli.QueryTrace(tokenCtx(t, authn.RoleAgent),
		&deskv1.TraceQuery{Artifact: "table2.tex"}); status.Code(err) != codes.Unimplemented {
		t.Fatalf("artifact mode: want Unimplemented, got %v", err)
	}
	// derived 缺 value → InvalidArgument
	if _, err := cli.QueryTrace(tokenCtx(t, authn.RoleAgent),
		&deskv1.TraceQuery{Derived: true}); status.Code(err) != codes.InvalidArgument {
		t.Fatalf("derived without value: want InvalidArgument, got %v", err)
	}
}
