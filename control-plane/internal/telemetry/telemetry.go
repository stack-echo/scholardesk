// Package telemetry：OTel 埋点（初期形态：JSONL 文件导出，技术设计 §9 允许的轻量路径；
// OTel collector / Langfuse 作为后续可选项，接口不变）。
//
// trace_id 纪律：全链路统一 32-hex（OTel 原生格式），gateway 收到请求时产生/继承，
// 经 TaskRequest.trace_id 传到 agent 面，事件与审计记录同源携带。
package telemetry

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/exporters/stdout/stdouttrace"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	semconv "go.opentelemetry.io/otel/semconv/v1.26.0"
	"go.opentelemetry.io/otel/trace"
)

// NewTraceID 生成 OTel 兼容的 32-hex trace_id。
func NewTraceID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

// IsValidTraceID 校验 32-hex 格式。
func IsValidTraceID(s string) bool {
	if len(s) != 32 {
		return false
	}
	_, err := hex.DecodeString(s)
	return err == nil
}

// InitJSONLProvider 初始化全局 TracerProvider，span 以 JSONL 追加写入 path。
// 返回 shutdown（进程退出前调用，刷盘）。
func InitJSONLProvider(service, path string) (func(context.Context) error, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return nil, fmt.Errorf("open trace file: %w", err)
	}
	exp, err := stdouttrace.New(stdouttrace.WithWriter(f))
	if err != nil {
		return nil, fmt.Errorf("stdouttrace exporter: %w", err)
	}
	tp := sdktrace.NewTracerProvider(
		sdktrace.WithSyncer(exp), // 量小，同步导出即可
		sdktrace.WithResource(resource.NewWithAttributes(
			semconv.SchemaURL, semconv.ServiceName(service))),
	)
	otel.SetTracerProvider(tp)
	return tp.Shutdown, nil
}

// ContextWithTrace 构造以 traceIDHex 为 trace 根的远端父上下文——
// 跨进程穿通的关键：子 span 将携带与上游相同的 trace_id。
// traceIDHex 非法时原样返回 ctx（降级为无父 span，不阻断业务）。
func ContextWithTrace(ctx context.Context, traceIDHex string) context.Context {
	tid, err := trace.TraceIDFromHex(traceIDHex)
	if err != nil {
		return ctx
	}
	var sid trace.SpanID
	_, _ = rand.Read(sid[:])
	remote := trace.NewSpanContext(trace.SpanContextConfig{
		TraceID:    tid,
		SpanID:     sid,
		TraceFlags: trace.FlagsSampled,
		Remote:     true,
	})
	return trace.ContextWithRemoteSpanContext(ctx, remote)
}
