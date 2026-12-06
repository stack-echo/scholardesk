package watchdog

import (
	"context"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

// collector 收集事件，供断言。
type collector struct {
	mu     sync.Mutex
	events []Event
}

func (c *collector) add(e Event) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.events = append(c.events, e)
}

func (c *collector) all() []Event {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]Event(nil), c.events...)
}

func startWatcher(t *testing.T, debounce time.Duration, exts []string) (*collector, string, context.CancelFunc) {
	t.Helper()
	dir := t.TempDir()
	c := &collector{}
	w, err := New(debounce, exts, c.add)
	if err != nil {
		t.Fatalf("new watcher: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	go func() { _ = w.Watch(ctx, dir) }()
	t.Cleanup(func() { cancel(); _ = w.Close() })
	time.Sleep(100 * time.Millisecond) // 等 addTree 完成
	return c, dir, cancel
}

func TestDebounce_FiveSavesOneEvent(t *testing.T) {
	// 验收标准：连续 5 次保存只产生 1 个事件
	c, dir, _ := startWatcher(t, 150*time.Millisecond, nil)
	p := filepath.Join(dir, "paper.md")
	for i := 0; i < 5; i++ {
		if err := os.WriteFile(p, []byte("v"+string(rune('0'+i))), 0o644); err != nil {
			t.Fatal(err)
		}
		time.Sleep(30 * time.Millisecond) // 模拟编辑器快速连存
	}
	time.Sleep(500 * time.Millisecond) // 超过静默窗口
	events := c.all()
	if len(events) != 1 {
		t.Fatalf("want exactly 1 event after 5 rapid saves, got %d: %+v", len(events), events)
	}
	if events[0].Op&OpWrite == 0 && events[0].Op&OpCreate == 0 {
		t.Fatalf("want create/write op, got %v", events[0].Op)
	}
}

func TestDebounce_DistinctFilesNotMerged(t *testing.T) {
	c, dir, _ := startWatcher(t, 150*time.Millisecond, nil)
	for _, name := range []string{"a.md", "b.md", "c.md"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	time.Sleep(500 * time.Millisecond)
	if got := len(c.all()); got != 3 {
		t.Fatalf("distinct files must not be merged, want 3 got %d", got)
	}
}

func TestExtFilter(t *testing.T) {
	c, dir, _ := startWatcher(t, 150*time.Millisecond, []string{".md", ".pdf"})
	_ = os.WriteFile(filepath.Join(dir, "keep.md"), []byte("x"), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "skip.log"), []byte("x"), 0o644)
	time.Sleep(500 * time.Millisecond)
	events := c.all()
	if len(events) != 1 || filepath.Ext(events[0].Path) != ".md" {
		t.Fatalf("ext filter failed: %+v", events)
	}
}

func TestHiddenAndTempIgnored(t *testing.T) {
	c, dir, _ := startWatcher(t, 150*time.Millisecond, nil)
	for _, name := range []string{".hidden", ".gitignore", "~lock", "draft.tmp"} {
		_ = os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o644)
	}
	time.Sleep(500 * time.Millisecond)
	if got := len(c.all()); got != 0 {
		t.Fatalf("hidden/temp files must be ignored, got %d events", got)
	}
}

func TestNewDirWatchedRecursively(t *testing.T) {
	c, dir, _ := startWatcher(t, 150*time.Millisecond, nil)
	sub := filepath.Join(dir, "sub")
	if err := os.Mkdir(sub, 0o755); err != nil {
		t.Fatal(err)
	}
	time.Sleep(100 * time.Millisecond)
	if err := os.WriteFile(filepath.Join(sub, "deep.md"), []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	time.Sleep(500 * time.Millisecond)
	found := false
	for _, e := range c.all() {
		if filepath.Base(e.Path) == "deep.md" {
			found = true
		}
	}
	if !found {
		t.Fatalf("new subdir must be watched recursively, events: %+v", c.all())
	}
}

func TestRemoveEvent(t *testing.T) {
	c, dir, _ := startWatcher(t, 150*time.Millisecond, nil)
	p := filepath.Join(dir, "gone.md")
	if err := os.WriteFile(p, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	time.Sleep(300 * time.Millisecond)
	if err := os.Remove(p); err != nil {
		t.Fatal(err)
	}
	time.Sleep(500 * time.Millisecond)
	var ops []Op
	for _, e := range c.all() {
		ops = append(ops, e.Op)
	}
	hasRemove := false
	for _, o := range ops {
		if o&OpRemove != 0 {
			hasRemove = true
		}
	}
	if !hasRemove {
		t.Fatalf("want a remove event, ops: %v", ops)
	}
}
