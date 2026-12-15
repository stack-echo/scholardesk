// control-plane 入口：serve 起 HTTP gateway；token 离线签发 JWT。
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"google.golang.org/grpc"

	"github.com/oklog/ulid/v2"
	"github.com/stack-echo/scholardesk/control-plane/internal/auditsrv"
	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/config"
	"github.com/stack-echo/scholardesk/control-plane/internal/cost"
	"github.com/stack-echo/scholardesk/control-plane/internal/eventsrv"
	"github.com/stack-echo/scholardesk/control-plane/internal/gateway"
	"github.com/stack-echo/scholardesk/control-plane/internal/scheduler"
	"github.com/stack-echo/scholardesk/control-plane/internal/store"

	"github.com/stack-echo/scholardesk/control-plane/internal/telemetry"
	"github.com/stack-echo/scholardesk/control-plane/internal/watchdog"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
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
	grpcSrv := grpc.NewServer(
		grpc.StreamInterceptor(eventsrv.AgentOnlyInterceptor(cfg.JWTSecret())),
		grpc.UnaryInterceptor(auditsrv.ReadOnlyInterceptor(cfg.JWTSecret())),
		// 大结果消息（trace/scan 万级条目的 result_json 实测 12MB）——默认 4MB 不够
		grpc.MaxRecvMsgSize(64<<20),
		grpc.MaxSendMsgSize(64<<20),
	)
	deskv1.RegisterEventServiceServer(grpcSrv, eventsrv.New(db, ledger))
	deskv1.RegisterAuditServiceServer(grpcSrv, auditsrv.New(db))
	go func() {
		if err := grpcSrv.Serve(lis); err != nil {
			slog.Error("grpc serve failed", "err", err)
		}
	}()

	// HTTP gateway：Trace（产生 trace_id + span）→ Authz（认证鉴权）→ 路由
	deps := &gateway.Deps{Store: db, Sched: sched, Cost: ledger}

	// watchdog（判据①常驻性）：默认关，config watchdog.enabled 开启。
	// 文件变更去抖后入队 scene=sync/file-changed（worker 侧 F8 闭环见 #24）
	if cfg.Watchdog.Enabled && len(cfg.Workspace.WatchDirs) > 0 {
		debounce := time.Duration(cfg.Watchdog.DebounceMs) * time.Millisecond
		if debounce <= 0 {
			debounce = 800 * time.Millisecond
		}
		wd, err := watchdog.New(debounce, cfg.Watchdog.Exts, func(ev watchdog.Event) {
			taskID := ulid.Make().String()
			// 必须入队绝对路径：控制面/worker 工作目录不同，相对路径到 worker 侧必漂移
			absPath, err := filepath.Abs(ev.Path)
			if err != nil {
				slog.Error("watchdog abs path failed", "path", ev.Path, "err", err)
				return
			}
			args := map[string]string{"path": absPath, "op": ev.Op.String()}
			argsJSON, _ := json.Marshal(args)
			if err := db.InsertTask(&store.Task{
				TaskID: taskID, Scene: "sync", Action: "file-changed", ArgsJSON: string(argsJSON),
			}); err != nil {
				slog.Error("watchdog insert task failed", "err", err)
				return
			}
			if _, err := sched.Enqueue(ctx, &deskv1.TaskRequest{
				TaskId: taskID, Scene: "sync", Action: "file-changed",
				Args: args, TraceId: telemetry.NewTraceID(),
			}); err != nil {
				slog.Error("watchdog enqueue failed", "err", err)
				return
			}
			slog.Info("watchdog enqueued", "path", ev.Path, "op", ev.Op.String())
		})
		if err != nil {
			return fmt.Errorf("watchdog init: %w", err)
		}
		defer wd.Close()
		go func() {
			if err := wd.Watch(ctx, cfg.Workspace.WatchDirs...); err != nil {
				slog.Error("watchdog watch failed", "err", err)
			}
		}()
		slog.Info("watchdog watching", "dirs", cfg.Workspace.WatchDirs, "debounce", debounce)
	}

	httpAddr := fmt.Sprintf("127.0.0.1:%d", cfg.Server.HTTPPort)

	// 任务超时回收（issue #48 ③）：worker 崩溃后任务卡非终态的兜底。
	// 每 60s 扫一次，回收数 >0 才记日志——每次回收都对应一次真实事故
	maxTaskMin := cfg.Agent.MaxTaskMinutes
	if maxTaskMin <= 0 {
		maxTaskMin = 30
	}
	go func() {
		ticker := time.NewTicker(60 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				if n, err := db.ReapStaleTasks(time.Duration(maxTaskMin) * time.Minute); err != nil {
					slog.Error("reap stale tasks failed", "err", err)
				} else if n > 0 {
					slog.Warn("timeout reaper collected stale tasks", "count", n)
				}
			}
		}
	}()

	slog.Info("gateway listening", "http", httpAddr, "grpc", grpcAddr)
	return http.ListenAndServe(httpAddr,
		gateway.Trace(gateway.Authz(cfg.JWTSecret(), db)(gateway.NewMuxWithDeps(deps))))
}

// tokenCmd：control-plane token -role=admin -sub=me
// 用 env 里的 DESK_JWT_SECRET 离线签发，token 供 CLI `rw` 使用。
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
