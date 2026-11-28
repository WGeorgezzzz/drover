package worktree

import (
	"context"
	"drover-v2/internal/process"
	"fmt"
	"path/filepath"
	"strings"
)

func git(ctx context.Context, dir string, args ...string) (string, error) {
	cmd := process.Command(ctx, "git", append([]string{"-C", dir}, args...)...)
	out, e := cmd.CombinedOutput()
	if e != nil {
		return "", fmt.Errorf("git %s: %w: %s", args[0], e, out)
	}
	return strings.TrimSpace(string(out)), nil
}
func Create(ctx context.Context, repo, branch, base string) (string, error) {
	if strings.HasPrefix(base, "-") || (!filepath.IsLocal(branch) || strings.Contains(branch, "\\")) || branch == "." || branch == ".." {
		return "", fmt.Errorf("invalid branch")
	}
	if _, e := git(ctx, repo, "check-ref-format", "--branch", branch); e != nil {
		return "", e
	}
	if base == "" {
		base = "HEAD"
	}
	p, e := filepath.Abs(filepath.Join(repo, ".drover-worktrees", branch))
	if e != nil {
		return "", e
	}
	_, e = git(ctx, repo, "worktree", "add", "-b", branch, p, base)
	return p, e
}
func Diff(ctx context.Context, dir string) (map[string]string, error) {
	s, e := git(ctx, dir, "status", "--short")
	if e != nil {
		return nil, e
	}
	d, e := git(ctx, dir, "diff", "HEAD", "--")
	branch, _ := git(ctx, dir, "branch", "--show-current")
	return map[string]string{"status": s, "diff": d, "branch": branch}, e
}
func Operation(ctx context.Context, op, repo, path, branch, base string) (map[string]string, error) {
	switch op {
	case "create":
		p, e := Create(ctx, repo, branch, base)
		return map[string]string{"path": p}, e
	case "diff":
		if path == "" {
			path = repo
		}
		return Diff(ctx, path)
	case "summary":
		if path == "" {
			path = repo
		}
		status, e := git(ctx, path, "status", "--short")
		if e != nil {
			return nil, e
		}
		stat, e := git(ctx, path, "diff", "--stat", "HEAD", "--")
		return map[string]string{"status": status, "diff_stat": stat}, e
	case "merge":
		if branch == "" || path == "" {
			return nil, fmt.Errorf("session has no worktree")
		}
		v, e := Merge(ctx, repo, branch)
		return map[string]string{"result": v}, e
	case "remove":
		return nil, Remove(ctx, repo, path)
	default:
		return nil, fmt.Errorf("unknown operation")
	}
}
func Merge(ctx context.Context, repo, branch string) (string, error) {
	return git(ctx, repo, "merge", "--ff-only", "--", branch)
}
func Remove(ctx context.Context, repo, path string) error {
	_, e := git(ctx, repo, "worktree", "remove", "--", path)
	return e
}
