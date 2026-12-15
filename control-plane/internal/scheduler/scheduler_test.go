// scheduler 集成测试：需要真实 Redis（REDIS_ADDR 环境变量，CI 由 service 提供）。
// 本地：先起 redis（brew services / docker compose），REDIS_ADDR=127.0.0.1:6379 go test。
package scheduler

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

func newTestScheduler(t *testing.T) *Scheduler {
	t.Helper()
	addr := os.Getenv("REDIS_ADDR")
	if addr == "" {
		t.Skip("REDIS_ADDR 未设置，跳过集成测试")
	}
	s := New(addr)
	t.Cleanup(func() { s.Close() })
	ctx := context.Background()
	// 清理残留，保证测试独立
	s.rdb.Del(ctx, StreamTasks, streamDLQ)
	if err := s.EnsureGroup(ctx); err != nil {
		t.Fatalf("ensure group: %v", err)
	}
	return s
}

func sampleTask(id string) *deskv1.TaskRequest {
	return &deskv1.TaskRequest{
		TaskId:      id,
		Scene:       "lit-workflow",
		Action:      "search",
		Args:        map[string]string{"query": "graph rag"},
		TokenBudget: 10000,
	}
}

// 投递 → 消费 → ACK：pending 清零，载荷字段完整。
func TestEnqueueConsumeAck(t *testing.T) {
	s := newTestScheduler(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	if _, err := s.Enqueue(ctx, sampleTask("01JTEST001")); err != nil {
		t.Fatalf("enqueue: %v", err)
	}

	got := make(chan *deskv1.TaskRequest, 1)
	go func() {
		_ = s.Consume(ctx, "test-consumer", func(_ context.Context, task *deskv1.TaskRequest) error {
			got <- task
			return nil
		})
	}()

	select {
	case task := <-got:
		if task.TaskId != "01JTEST001" || task.Args["query"] != "graph rag" || task.TokenBudget != 10000 {
			t.Fatalf("payload roundtrip mismatch: %+v", task)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timeout waiting for consume")
	}

	// 等 ACK 落库后验证 pending 清零
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if n, _ := s.PendingCount(context.Background()); n == 0 {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	n, _ := s.PendingCount(context.Background())
	t.Fatalf("pending not drained: %d", n)
}

// handler 失败 → pending 保留；ReclaimStale 重投；超过最大投递次数进死信。
func TestRetryThenDeadLetter(t *testing.T) {
	s := newTestScheduler(t)
	ctx := context.Background()

	if _, err := s.Enqueue(ctx, sampleTask("01JTEST002")); err != nil {
		t.Fatalf("enqueue: %v", err)
	}

	// 消费两次都失败（模拟崩溃消费者：拿走不 ACK）
	failHandler := func(_ context.Context, _ *deskv1.TaskRequest) error {
		return errors.New("simulated failure")
	}
	for i := 0; i < 2; i++ {
		cctx, cancel := context.WithTimeout(ctx, 3*time.Second)
		_ = s.Consume(cctx, "flaky", failHandler)
		cancel()
	}

	// 重投给存活消费者（idle 阈值 0，立即生效）
	reclaimed, dlq, err := s.ReclaimStale(ctx, "rescuer", 0, 5)
	if err != nil {
		t.Fatalf("reclaim: %v", err)
	}
	if reclaimed != 1 || dlq != 0 {
		t.Fatalf("want reclaimed=1 dlq=0, got %d/%d", reclaimed, dlq)
	}

	// 压低最大投递次数 → 再巡检应进死信
	_, dlq, err = s.ReclaimStale(ctx, "rescuer", 0, 1)
	if err != nil {
		t.Fatalf("reclaim2: %v", err)
	}
	if dlq != 1 {
		t.Fatalf("want 1 deadlettered, got %d", dlq)
	}
	if n, _ := s.DLQLen(ctx); n != 1 {
		t.Fatalf("want DLQ len 1, got %d", n)
	}
	if n, _ := s.PendingCount(ctx); n != 0 {
		t.Fatalf("want pending 0 after DLQ, got %d", n)
	}
}

// 损坏载荷不卡队列：直接进死信。
func TestCorruptPayloadGoesToDLQ(t *testing.T) {
	s := newTestScheduler(t)
	ctx := context.Background()

	if err := s.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: StreamTasks,
		Values: map[string]any{fieldPayload: "not-base64!!!"},
	}).Err(); err != nil {
		t.Fatalf("xadd corrupt: %v", err)
	}

	cctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	_ = s.Consume(cctx, "test-consumer", func(context.Context, *deskv1.TaskRequest) error {
		t.Fatal("corrupt payload must not reach handler")
		return nil
	})
	cancel()

	if n, _ := s.DLQLen(ctx); n != 1 {
		t.Fatalf("want corrupt entry in DLQ, got len %d", n)
	}
}
