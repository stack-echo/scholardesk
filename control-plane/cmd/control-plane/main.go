// control-plane 入口：serve 起 HTTP gateway；token 离线签发 JWT。
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"time"

	"google.golang.org/grpc"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/config"
	"github.com/stack-echo/scholardesk/control-plane/internal/cost"
	"github.com/stack-echo/scholardesk/control-plane/internal/eventsrv"
	"github.com/stack-echo/scholardesk/control-plane/internal/gateway"
	"github.com/stack-echo/scholardesk/control-plane/internal/scheduler"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"
	"github.com/stack-echo/scholardesk/control-plane/internal/telemetry"

	rwv1 "github.com/stack-echo/scholardesk/control-plane/gen/rw/v1"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "token" {
		tokenCmd(os.Args[2:])
		return
	}
	if err := serve(); err != nil {
		slog.Error("serve failed", "err", err)
		os.Exit(1)
	}
}

// serve 加载配置，起 HTTP gateway + EventService gRPC（均 127.0.0.1，§10）。
func serve() error {
	fs := flag.NewFlagSet("serve", flag.ExitOnError)
	configPath := fs.String("config", "config.yaml", "config.yaml 路径")
	_ = fs.Parse(os.Args[1:])

	cfg, err := config.Load(*configPath)
	if err != nil {
		return err
	}

	// OTel：JSONL 文件导出（初期形态，§9），trace_id 全链 32-hex
	shutdownTrace, err := telemetry.InitJSONLProvider("control-plane", "data/traces-cp.jsonl")
	if err != nil {
		return err
	}
	defer func() { _ = shutdownTrace(context.Background()) }()

	db, err := store.Open(cfg.DB.Path)
	if err != nil {
		return fmt.Errorf("open db: %w", err)
	}
	defer db.Close()

	sched := scheduler.New(cfg.Redis.Addr)
	defer sched.Close()
	ctx := context.Background()
	if err := sched.Ping(ctx); err != nil {
		return fmt.Errorf("redis unreachable: %w", err)
	}
	if err := sched.EnsureGroup(ctx); err != nil {
		return err
	}

	// 成本治理：初始化周预算（幂等），预留/结算走 Lua 原子扣减
	ledger := cost.New(cfg.Redis.Addr)
	defer ledger.Close()
	if err := ledger.EnsureBudget(ctx, cfg.Cost.WeeklyBudgetTokens); err != nil {
		return fmt.Errorf("ensure budget: %w", err)
	}

	// gRPC：agent 面唯一通道（role=agent 强制）
	grpcAddr := fmt.Sprintf("127.0.0.1:%d", cfg.Server.GRPCPort)
	lis, err := net.Listen("tcp", grpcAddr)
	if err != nil {
		return fmt.Errorf("listen grpc: %w", err)
	}
	grpcSrv := grpc.NewServer(grpc.StreamInterceptor(eventsrv.AgentOnlyInterceptor(cfg.JWTSecret())))
	rwv1.RegisterEventServiceServer(grpcSrv, eventsrv.New(db, ledger))
	go func() {
		if err := grpcSrv.Serve(lis); err != nil {
			slog.Error("grpc serve failed", "err", err)
		}
	}()

	// HTTP gateway：Trace（产生 trace_id + span）→ Authz（认证鉴权）→ 路由
	deps := &gateway.Deps{Store: db, Sched: sched, Cost: ledger}
	httpAddr := fmt.Sprintf("127.0.0.1:%d", cfg.Server.HTTPPort)
	slog.Info("gateway listening", "http", httpAddr, "grpc", grpcAddr)
	return http.ListenAndServe(httpAddr,
		gateway.Trace(gateway.Authz(cfg.JWTSecret(), db)(gateway.NewMuxWithDeps(deps))))
}

// tokenCmd：control-plane token -role=admin -sub=me
// 用 env 里的 RW_JWT_SECRET 离线签发，token 供 CLI `rw` 使用。
func tokenCmd(args []string) {
	fs := flag.NewFlagSet("token", flag.ExitOnError)
	configPath := fs.String("config", "config.yaml", "config.yaml 路径")
	role := fs.String("role", authn.RoleAdmin, "角色: admin | agent")
	sub := fs.String("sub", "me", "主体标识")
	_ = fs.Parse(args)

	cfg, err := config.Load(*configPath)
	if err != nil {
		slog.Error("load config failed", "err", err)
		os.Exit(1)
	}
	tok, err := authn.IssueToken(cfg.JWTSecret(), *role, *sub, cfg.TokenTTL())
	if err != nil {
		slog.Error("issue token failed", "err", err)
		os.Exit(1)
	}
	fmt.Println(tok)
	slog.Info("token issued", "role", *role, "sub", *sub, "ttl", cfg.TokenTTL().Round(time.Second))
}
