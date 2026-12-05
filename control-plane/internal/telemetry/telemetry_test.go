package telemetry

import (
	"bufio"
	"context"
	"os"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
)

func TestTraceIDFormat(t *testing.T) {
	id := NewTraceID()
	if !IsValidTraceID(id) {
		t.Fatalf("generated id must be valid 32-hex: %q", id)
	}
	if IsValidTraceID("01JXXX-ULID-STYLE") || IsValidTraceID("") {
		t.Fatal("invalid ids must be rejected")
	}
}

// 核心验收：以远端 trace_id 为根起 span，导出后 JSONL 里必须是同一个 trace_id。
func TestSpanCarriesRemoteTraceID(t *testing.T) {
	path := t.TempDir() + "/traces.jsonl"
	shutdown, err := InitJSONLProvider("test", path)
	if err != nil {
		t.Fatalf("init: %v", err)
	}

	traceID := NewTraceID()
	ctx := ContextWithTrace(context.Background(), traceID)
	_, span := otel.Tracer("test").Start(ctx, "unit-test-span")
	span.End()

	if got := span.SpanContext().TraceID().String(); got != traceID {
		t.Fatalf("span trace_id = %s, want %s", got, traceID)
	}
	if err := shutdown(ctx); err != nil { // shutdown 触发同步刷盘
		t.Fatalf("shutdown: %v", err)
	}

	// JSONL 文件里能找到该 trace_id（穿通的文件级证据）
	time.Sleep(50 * time.Millisecond)
	f, err := os.Open(path)
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	defer f.Close()
	found := false
	for sc := bufio.NewScanner(f); sc.Scan(); {
		if strings.Contains(sc.Text(), traceID) {
			found = true
			break
		}
	}
	if !found {
		t.Fatal("exported spans must contain the remote trace_id")
	}
}

// 非法 trace_id 降级为无父 span，不阻断业务。
func TestContextWithInvalidTraceDegrades(t *testing.T) {
	ctx := ContextWithTrace(context.Background(), "not-hex")
	if ctx == nil {
		t.Fatal("must not return nil")
	}
}
