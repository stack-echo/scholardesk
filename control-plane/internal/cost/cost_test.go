// cost 集成测试：需要真实 Redis（REDIS_ADDR，CI 由 service 提供）。
// 冻结验收（技术设计 §11）：并发 100 次扣减不超卖；预算耗尽→拒绝。
package cost

import (
	"context"
	"errors"
	"fmt"
	"os"
	"sync"
	"testing"
)

func newTestLedger(t *testing.T, budget int64) *Ledger {
	t.Helper()
	addr := os.Getenv("REDIS_ADDR")
	if addr == "" {
		t.Skip("REDIS_ADDR 未设置，跳过集成测试")
	}
	l := New(addr)
	t.Cleanup(func() { l.Close() })
	ctx := context.Background()
	l.rdb.Del(ctx, budgetKey)
	if err := l.EnsureBudget(ctx, budget); err != nil {
		t.Fatalf("ensure budget: %v", err)
	}
	return l
}

// 冻结验收：并发 100 次扣减不超卖（Lua 原子性）。
func TestConcurrentReserveNeverOversells(t *testing.T) {
	const budget = 1000
	l := newTestLedger(t, budget)
	ctx := context.Background()

	var wg sync.WaitGroup
	succeeded := make(chan int, 100)
	for i := 0; i < 100; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			// 每次预留 20：100 并发抢 1000 预算，恰好 50 个成功 50 个拒绝
			if err := l.Reserve(ctx, fmt.Sprintf("t-%d", i), 20); err == nil {
				succeeded <- i
			}
		}(i)
	}
	wg.Wait()
	close(succeeded)

	var n int
	for range succeeded {
		n++
	}
	remaining, err := l.Remaining(ctx)
	if err != nil {
		t.Fatalf("remaining: %v", err)
	}
	if remaining < 0 {
		t.Fatalf("超卖！remaining=%d", remaining)
	}
	if n != 50 || remaining != 0 {
		t.Fatalf("want 50 succeeded & remaining 0, got %d succeeded, %d remaining", n, remaining)
	}
}

// 冻结验收：预算耗尽→拒绝。
func TestReserveRejectsWhenExhausted(t *testing.T) {
	l := newTestLedger(t, 100)
	ctx := context.Background()

	if err := l.Reserve(ctx, "t-1", 80); err != nil {
		t.Fatalf("first reserve: %v", err)
	}
	if err := l.Reserve(ctx, "t-2", 30); !errors.Is(err, ErrBudgetExceeded) {
		t.Fatalf("want ErrBudgetExceeded, got %v", err)
	}
}

// 结算退差额：预留 100 实际用 30 → 退 70。
func TestSettleRefundsDifference(t *testing.T) {
	l := newTestLedger(t, 1000)
	ctx := context.Background()

	if err := l.Reserve(ctx, "t-1", 100); err != nil {
		t.Fatalf("reserve: %v", err)
	}
	refund, err := l.Settle(ctx, "t-1", 30)
	if err != nil {
		t.Fatalf("settle: %v", err)
	}
	if refund != 70 {
		t.Fatalf("want refund 70, got %d", refund)
	}
	remaining, _ := l.Remaining(ctx)
	if remaining != 970 {
		t.Fatalf("want remaining 970 (1000-实际30), got %d", remaining)
	}
	// 重复结算幂等：预留 key 已删，refund 为负也不退第二次
	refund2, _ := l.Settle(ctx, "t-1", 30)
	remaining2, _ := l.Remaining(ctx)
	if remaining2 != 970 {
		t.Fatalf("double settle must not refund twice: refund=%d remaining=%d", refund2, remaining2)
	}
}

func TestPriceMicro(t *testing.T) {
	// deepseek-chat: 1M in=$0.27=270000 微美元, 1M out=$1.10=1100000 微美元
	// 100000*270000/1e6=27000, 50000*1100000/1e6=55000 → 82000
	if got := PriceMicro("deepseek-chat", 100_000, 50_000); got != 82_000 {
		t.Fatalf("want 82000 micro-USD, got %d", got)
	}
	// 小调用不再被截断成 0：1449 in + 46 out = 391 + 50 = 441 微美元
	if got := PriceMicro("deepseek-chat", 1449, 46); got != 441 {
		t.Fatalf("want 441 micro-USD, got %d", got)
	}
	if got := PriceMicro("unknown-model", 1000, 1000); got != 0 {
		t.Fatalf("unknown model must price 0, got %d", got)
	}
}

// 回归（evo-bench 调试实证）：零用量任务（纯确定性场景如 trace scan）
// 预留必须全额退回——GetUsage 对缺失 key 返回 (0, nil)，结算不跳过。
func TestGetUsageMissingKeyIsZero(t *testing.T) {
	l := newTestLedger(t, 1000)
	ctx := context.Background()

	used, err := l.GetUsage(ctx, "t-no-llm")
	if err != nil || used != 0 {
		t.Fatalf("missing usage key must be (0, nil), got (%d, %v)", used, err)
	}
	// 端到端：预留 200 → 零用量结算 → 全额退回
	if err := l.Reserve(ctx, "t-no-llm", 200); err != nil {
		t.Fatalf("reserve: %v", err)
	}
	used, err = l.GetUsage(ctx, "t-no-llm")
	if err != nil {
		t.Fatalf("get usage: %v", err)
	}
	refund, err := l.Settle(ctx, "t-no-llm", used)
	if err != nil {
		t.Fatalf("settle: %v", err)
	}
	if refund != 200 {
		t.Fatalf("want full refund 200, got %d", refund)
	}
	remaining, _ := l.Remaining(ctx)
	if remaining != 1000 {
		t.Fatalf("want remaining 1000 after full refund, got %d", remaining)
	}
}
