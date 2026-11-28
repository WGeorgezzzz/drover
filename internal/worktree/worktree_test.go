package worktree

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestWorktreeLifecycle(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	run := func(d string, args ...string) {
		t.Helper()
		if _, e := git(ctx, d, args...); e != nil {
			t.Fatal(e)
		}
	}
	run(dir, "init")
	run(dir, "config", "user.name", "Drover Test")
	run(dir, "config", "user.email", "test@localhost")
	run(dir, "commit", "--allow-empty", "-m", "base")
	p, e := Create(ctx, dir, "trial", "HEAD")
	if e != nil {
		t.Fatal(e)
	}
	if e = os.WriteFile(filepath.Join(p, "result.txt"), []byte("verified"), 0644); e != nil {
		t.Fatal(e)
	}
	d, e := Diff(ctx, p)
	if e != nil || !strings.Contains(d["status"], "result.txt") {
		t.Fatal(d, e)
	}
	run(p, "add", "result.txt")
	run(p, "commit", "-m", "result")
	if _, e = Merge(ctx, dir, "trial"); e != nil {
		t.Fatal(e)
	}
	if _, e = os.Stat(filepath.Join(dir, "result.txt")); e != nil {
		t.Fatal(e)
	}
	if e = Remove(ctx, dir, p); e != nil {
		t.Fatal(e)
	}
}
