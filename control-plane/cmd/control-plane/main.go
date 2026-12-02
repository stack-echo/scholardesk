// control-plane 入口：serve 起 HTTP gateway；token 离线签发 JWT。
package main

import (
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"time"

	"github.com/stack-echo/scholardesk/control-plane/internal/authn"
	"github.com/stack-echo/scholardesk/control-plane/internal/config"
	"github.com/stack-echo/scholardesk/control-plane/internal/gateway"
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

// serve 加载配置并在 127.0.0.1 起 HTTP gateway（本机回环绑定，技术设计 §10）。
func serve() error {
	fs := flag.NewFlagSet("serve", flag.ExitOnError)
	configPath := fs.String("config", "config.yaml", "config.yaml 路径")
	_ = fs.Parse(os.Args[1:])

	cfg, err := config.Load(*configPath)
	if err != nil {
		return err
	}
	addr := fmt.Sprintf("127.0.0.1:%d", cfg.Server.HTTPPort)
	slog.Info("gateway listening", "addr", addr)
	return http.ListenAndServe(addr, gateway.Authz(cfg.JWTSecret())(gateway.NewMux()))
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
