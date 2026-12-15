// Package cost 实现成本治理：预算预留（Lua 原子扣减）+ 结算 + 台账。
// 冻结点（技术设计 §6.2/§11/§5）：
//   - 预算 key：desk:cost:budget:u0（剩余 token 数，String 整数）
//   - 扣减必须 Lua 原子：并发 100 次不超卖（§11 冻结验收）
//   - 预算耗尽 → 拒绝（HTTP 402 / code 40001），拒绝本身记审计（判据②④共用）
package cost

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	budgetKey  = "desk:cost:budget:u0" // §6.2 冻结；u0 = 用户零号
	resvPrefix = "desk:task:reserved:" // 任务级预留：desk:task:reserved:{task_id}
	usedPrefix = "desk:task:used:"     // 任务级实际用量：desk:task:used:{task_id}
)

// ErrBudgetExceeded 预算不足（hard_deny 时网关返回 402）。
var ErrBudgetExceeded = errors.New("token budget exceeded")

// reserveScript：余额够才扣，原子。KEYS[1]=预算 key，ARGV[1]=预留量。
var reserveScript = redis.NewScript(`
local remaining = tonumber(redis.call('GET', KEYS[1]) or '0')
local need = tonumber(ARGV[1])
if remaining >= need then
  redis.call('DECRBY', KEYS[1], need)
  return 1
end
return 0
`)

// settleScript：按实际用量结算——退回 预留-实际 的差额，删预留 key，原子。
// KEYS[1]=预算 key，KEYS[2]=预留 key，ARGV[1]=实际用量。
var settleScript = redis.NewScript(`
local reserved = tonumber(redis.call('GET', KEYS[2]) or '0')
local actual = tonumber(ARGV[1])
local refund = reserved - actual
if refund > 0 then
  redis.call('INCRBY', KEYS[1], refund)
end
redis.call('DEL', KEYS[2])
return refund
`)

type Ledger struct {
	rdb *redis.Client
}

func New(addr string) *Ledger {
	return &Ledger{rdb: redis.NewClient(&redis.Options{Addr: addr})}
}

func (l *Ledger) Close() error { return l.rdb.Close() }

// EnsureBudget 初始化周预算（SET NX：已存在不动，幂等）。
func (l *Ledger) EnsureBudget(ctx context.Context, weeklyTokens int64) error {
	return l.rdb.SetNX(ctx, budgetKey, weeklyTokens, 0).Err()
}

// Remaining 查剩余预算（观测用）。
func (l *Ledger) Remaining(ctx context.Context) (int64, error) {
	return l.rdb.Get(ctx, budgetKey).Int64()
}

// Reserve 为任务预留 token 预算（提交任务时调用，占位扣减）。
// 预算不足返回 ErrBudgetExceeded；成功则记录预留量供结算。
func (l *Ledger) Reserve(ctx context.Context, taskID string, tokens int64) error {
	ok, err := reserveScript.Run(ctx, l.rdb, []string{budgetKey}, tokens).Bool()
	if err != nil {
		return fmt.Errorf("reserve script: %w", err)
	}
	if !ok {
		return ErrBudgetExceeded
	}
	return l.rdb.Set(ctx, resvPrefix+taskID, tokens, 24*time.Hour).Err()
}

// Settle 结算：按实际用量退差额，返回退款额。任务完成时调用。
func (l *Ledger) Settle(ctx context.Context, taskID string, actualTokens int64) (refund int64, err error) {
	refund, err = settleScript.Run(ctx, l.rdb,
		[]string{budgetKey, resvPrefix + taskID}, actualTokens).Int64()
	if err != nil {
		return 0, fmt.Errorf("settle script: %w", err)
	}
	return refund, nil
}

// AddUsage 累加任务实际 token 用量（TokenUsageEvent 驱动）。
func (l *Ledger) AddUsage(ctx context.Context, taskID string, tokens int64) error {
	return l.rdb.IncrBy(ctx, usedPrefix+taskID, tokens).Err()
}

// GetUsage 读任务累计实际用量（结算时）。
// 无用量记录 = 零用量（纯确定性任务不调 LLM、不上报 usage）——
// 必须返回 (0, nil) 而非 redis.Nil，否则 handleLifecycle 跳过结算，
// 预留额度永不退回（evo-bench 调试实证：scan 任务 20k×N 全部泄漏）。
func (l *Ledger) GetUsage(ctx context.Context, taskID string) (int64, error) {
	used, err := l.rdb.Get(ctx, usedPrefix+taskID).Int64()
	if errors.Is(err, redis.Nil) {
		return 0, nil
	}
	return used, err
}

// ClearUsage 结算后清用量 key。
func (l *Ledger) ClearUsage(ctx context.Context, taskID string) error {
	return l.rdb.Del(ctx, usedPrefix+taskID).Err()
}

// 模型单价（微美元/百万 token，整数运算——§2.2：金额/token 用整数）。
// 静态表足够当前用；调价改这里。来源：各厂商公开定价页。
// ⚠️ 单位曾是 1000 倍错误：$0.27/1M = 270,000 微美元/1M，原表写 270——
// 每次调用计价都少了三个数量级，小调用直接截断成 0（W7 面板暴露）。
var pricePerMillion = map[string][2]int64{ // model -> [input, output] micro-USD per 1M tokens
	"deepseek-chat":     {270_000, 1_100_000},
	"deepseek-reasoner": {550_000, 2_190_000},
	"qwen-max":          {1_600_000, 6_400_000},
}

// PriceMicro 计算一次调用的价格（微美元）。未知模型按 0 计并留给对账发现。
func PriceMicro(model string, tokensIn, tokensOut int64) int64 {
	p, ok := pricePerMillion[model]
	if !ok {
		return 0
	}
	return (tokensIn*p[0] + tokensOut*p[1]) / 1_000_000
}
