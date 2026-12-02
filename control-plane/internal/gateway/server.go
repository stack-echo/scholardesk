// Package gateway 是控制面的 HTTP 入口（CLI 的后端）。
// 路由冻结见技术设计 §5；除 /healthz 外全部走 Bearer JWT（#11 authz 中间件接入）。
package gateway

import (
	"encoding/json"
	"net/http"
)

// NewMux 注册路由。W2 先落地 /healthz；业务路由随 W2-W4 逐条接入。
func NewMux() *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", handleHealthz)
	return mux
}

func handleHealthz(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]string{"status": "ok"})
}
