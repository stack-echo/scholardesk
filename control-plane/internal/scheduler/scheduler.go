// Package scheduler 负责任务队列：Redis Stream 投递 / 消费 / ACK / 重试。
// 契约：Stream 名与消费组冻结于技术设计 §6.2；载荷是 proto 序列化的 TaskRequest（§4），
// 即"契约贯穿到队列"——两侧不靠字段约定，靠同一份 proto。
package scheduler

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/redis/go-redis/v9"
	"google.golang.org/protobuf/proto"

	deskv1 "github.com/stack-echo/scholardesk/control-plane/gen/desk/v1"
)

// 冻结的 Redis 结构（技术设计 §6.2）
const (
	StreamTasks = "desk:stream:tasks"
	GroupAgents = "agents"
	streamDLQ   = "desk:stream:tasks:dlq" // 死信：超过最大投递次数的任务

	fieldPayload = "payload" // base64(proto.Marshal(TaskRequest))
)

type Scheduler struct {
	rdb *redis.Client
}

func New(addr string) *Scheduler {
	return &Scheduler{rdb: redis.NewClient(&redis.Options{Addr: addr})}
}

func (s *Scheduler) Close() error { return s.rdb.Close() }

// Ping 用于 /healthz 深度检查与启动自检。
func (s *Scheduler) Ping(ctx context.Context) error { return s.rdb.Ping(ctx).Err() }

// EnsureGroup 创建消费组（幂等：BUSYGROUP 视为成功）。启动时调用一次。
func (s *Scheduler) EnsureGroup(ctx context.Context) error {
	err := s.rdb.XGroupCreateMkStream(ctx, StreamTasks, GroupAgents, "0").Err()
	if err != nil && err.Error() != "BUSYGROUP Consumer Group name already exists" {
		return fmt.Errorf("create consumer group: %w", err)
	}
	return nil
}

// Enqueue 投递任务，返回 Stream 条目 ID。
func (s *Scheduler) Enqueue(ctx context.Context, task *deskv1.TaskRequest) (string, error) {
	raw, err := proto.Marshal(task)
	if err != nil {
		return "", fmt.Errorf("marshal task: %w", err)
	}
	id, err := s.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: StreamTasks,
		Values: map[string]any{fieldPayload: base64.StdEncoding.EncodeToString(raw)},
	}).Result()
	if err != nil {
		return "", fmt.Errorf("xadd: %w", err)
	}
	return id, nil
}

// Handler 处理一条任务；返回 nil 则 ACK，返回 error 则留在 pending 等重试。
type Handler func(ctx context.Context, task *deskv1.TaskRequest) error

// Consume 消费循环：XREADGROUP 阻塞拉新消息，成功后 ACK。
// consumer 是消费者名（如 "agent-plane-1"），用于 pending 归属与重投。
// ctx 取消时优雅退出。
func (s *Scheduler) Consume(ctx context.Context, consumer string, h Handler) error {
	for {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		streams, err := s.rdb.XReadGroup(ctx, &redis.XReadGroupArgs{
			Group:    GroupAgents,
			Consumer: consumer,
			Streams:  []string{StreamTasks, ">"},
			Count:    10,
			Block:    2 * time.Second,
		}).Result()
		if errors.Is(err, redis.Nil) {
			continue // 阻塞超时，无新消息
		}
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			return fmt.Errorf("xreadgroup: %w", err)
		}
		for _, msg := range streams[0].Messages {
			task, err := decode(msg.Values[fieldPayload])
			if err != nil {
				// 载荷损坏无法处理：直接进死信并 ACK，防止毒消息卡死队列
				slog.Error("corrupt payload, to DLQ", "id", msg.ID, "err", err)
				s.toDLQ(ctx, msg.ID, msg.Values)
				continue
			}
			if err := h(ctx, task); err != nil {
				slog.Warn("handler failed, left pending for retry",
					"id", msg.ID, "task_id", task.TaskId, "err", err)
				continue // 不 ACK，等 ReclaimStale 重投或进死信
			}
			if err := s.rdb.XAck(ctx, StreamTasks, GroupAgents, msg.ID).Err(); err != nil {
				slog.Error("xack failed", "id", msg.ID, "err", err)
			}
		}
	}
}

// ReclaimStale 巡检 pending 条目：投递次数超限的进死信，其余重投给存活消费者。
// 由控制面定期调用（如每 30s），是"重试"语义的实现点。
func (s *Scheduler) ReclaimStale(ctx context.Context, consumer string, minIdle time.Duration, maxDeliveries int64) (reclaimed, deadlettered int, err error) {
	pendings, err := s.rdb.XPendingExt(ctx, &redis.XPendingExtArgs{
		Stream: StreamTasks,
		Group:  GroupAgents,
		Idle:   minIdle,
		Start:  "-",
		End:    "+",
		Count:  100,
	}).Result()
	if err != nil {
		return 0, 0, fmt.Errorf("xpending: %w", err)
	}
	for _, p := range pendings {
		if p.RetryCount >= maxDeliveries {
			msgs, err := s.rdb.XRange(ctx, StreamTasks, p.ID, p.ID).Result()
			if err != nil || len(msgs) == 0 {
				continue
			}
			s.toDLQ(ctx, p.ID, msgs[0].Values)
			deadlettered++
			continue
		}
		if err := s.rdb.XClaim(ctx, &redis.XClaimArgs{
			Stream:   StreamTasks,
			Group:    GroupAgents,
			Consumer: consumer,
			MinIdle:  minIdle,
			Messages: []string{p.ID},
		}).Err(); err == nil {
			reclaimed++
		}
	}
	return reclaimed, deadlettered, nil
}

// toDLQ 把条目搬进死信流并 ACK 原条目。
func (s *Scheduler) toDLQ(ctx context.Context, id string, values map[string]any) {
	vals := map[string]any{"orig_id": id}
	for k, v := range values {
		vals[k] = v
	}
	if err := s.rdb.XAdd(ctx, &redis.XAddArgs{Stream: streamDLQ, Values: vals}).Err(); err != nil {
		slog.Error("dlq xadd failed", "id", id, "err", err)
		return
	}
	_ = s.rdb.XAck(ctx, StreamTasks, GroupAgents, id).Err()
}

// DLQLen 返回死信流长度（观测与测试用）。
func (s *Scheduler) DLQLen(ctx context.Context) (int64, error) {
	return s.rdb.XLen(ctx, streamDLQ).Result()
}

// PendingCount 返回消费组 pending 条目数（观测与测试用）。
func (s *Scheduler) PendingCount(ctx context.Context) (int64, error) {
	p, err := s.rdb.XPending(ctx, StreamTasks, GroupAgents).Result()
	if err != nil {
		return 0, err
	}
	return p.Count, nil
}

func decode(v any) (*deskv1.TaskRequest, error) {
	s, ok := v.(string)
	if !ok {
		return nil, errors.New("payload missing or not string")
	}
	raw, err := base64.StdEncoding.DecodeString(s)
	if err != nil {
		return nil, fmt.Errorf("base64: %w", err)
	}
	var task deskv1.TaskRequest
	if err := proto.Unmarshal(raw, &task); err != nil {
		return nil, fmt.Errorf("unmarshal task: %w", err)
	}
	return &task, nil
}
