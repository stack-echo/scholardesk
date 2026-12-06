// Package watchdog 常驻文件监听（判据①的主体）：fsnotify + 去抖 + 事件回调。
//
// 去抖语义：同一文件在静默窗口内的连续变更（编辑器保存风暴：write→rename→
// write…）合并为一个事件，操作类型按位累积。验收：连续 5 次保存只产生 1 个事件。
package watchdog

import (
	"context"
	"io/fs"
	"log"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/fsnotify/fsnotify"
)

// Op 是变更类型的位掩码（一次去抖窗口内可能叠加 create+write）。
type Op uint8

const (
	OpCreate Op = 1 << iota
	OpWrite
	OpRemove
	OpRename
)

func (o Op) String() string {
	var parts []string
	for bit, name := range map[Op]string{
		OpCreate: "create", OpWrite: "write", OpRemove: "remove", OpRename: "rename",
	} {
		if o&bit != 0 {
			parts = append(parts, name)
		}
	}
	return strings.Join(parts, "+")
}

// Event 是去抖后的单次文件变更。
type Event struct {
	Path string
	Op   Op
	At   time.Time
}

// Watcher 监听目录树，去抖后回调。回调在监听 goroutine 里同步执行——
// 调用方若需慢操作（如入队）应自行转交 channel。
type Watcher struct {
	debounce time.Duration
	exts     map[string]bool // nil = 不过滤扩展名
	onEvent  func(Event)

	w *fsnotify.Watcher

	mu      sync.Mutex
	pending map[string]*pendingEvent // path → 去抖中的事件
}

type pendingEvent struct {
	op    Op
	timer *time.Timer
}

func New(debounce time.Duration, exts []string, onEvent func(Event)) (*Watcher, error) {
	fw, err := fsnotify.NewWatcher()
	if err != nil {
		return nil, err
	}
	var extSet map[string]bool
	if len(exts) > 0 {
		extSet = make(map[string]bool, len(exts))
		for _, e := range exts {
			extSet[strings.ToLower(e)] = true
		}
	}
	return &Watcher{
		debounce: debounce,
		exts:     extSet,
		onEvent:  onEvent,
		w:        fw,
		pending:  map[string]*pendingEvent{},
	}, nil
}

func (w *Watcher) Close() error { return w.w.Close() }

// Watch 递归添加目录并阻塞监听，直到 ctx 取消。
func (w *Watcher) Watch(ctx context.Context, dirs ...string) error {
	for _, d := range dirs {
		if err := w.addTree(d); err != nil {
			log.Printf("watchdog: skip %s: %v", d, err)
		}
	}
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case ev, ok := <-w.w.Events:
			if !ok {
				return nil
			}
			w.handle(ev)
		case err, ok := <-w.w.Errors:
			if !ok {
				return nil
			}
			log.Printf("watchdog: fsnotify error: %v", err)
		}
	}
}

func (w *Watcher) addTree(root string) error {
	return filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() && !strings.HasPrefix(d.Name(), ".") {
			return w.w.Add(path)
		}
		return nil
	})
}

func (w *Watcher) handle(ev fsnotify.Event) {
	base := filepath.Base(ev.Name)
	// 编辑器的临时文件/隐藏文件是保存风暴的主要噪声源
	if strings.HasPrefix(base, ".") || strings.HasPrefix(base, "~") ||
		strings.HasSuffix(base, "~") || strings.HasSuffix(base, ".tmp") {
		return
	}

	if ev.Op&fsnotify.Create != 0 {
		// 新建目录 → 递归补监听（watch 只覆盖启动时存在的树）
		if info, err := os.Stat(ev.Name); err == nil && info.IsDir() {
			_ = w.addTree(ev.Name)
			return
		}
	}
	if w.exts != nil && !w.exts[strings.ToLower(filepath.Ext(ev.Name))] {
		return
	}

	var op Op
	switch {
	case ev.Op&fsnotify.Create != 0:
		op = OpCreate
	case ev.Op&fsnotify.Remove != 0:
		op = OpRemove
	case ev.Op&fsnotify.Rename != 0:
		op = OpRename
	default:
		op = OpWrite
	}
	w.debounceEvent(ev.Name, op)
}

func (w *Watcher) debounceEvent(path string, op Op) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if p, ok := w.pending[path]; ok {
		p.op |= op // 同窗口内操作类型累积
		p.timer.Reset(w.debounce)
		return
	}
	p := &pendingEvent{op: op}
	p.timer = time.AfterFunc(w.debounce, func() {
		w.mu.Lock()
		delete(w.pending, path)
		finalOp := p.op
		w.mu.Unlock()
		w.onEvent(Event{Path: path, Op: finalOp, At: time.Now()})
	})
	w.pending[path] = p
}
