package api

import (
	"context"
	"drover-v2/internal/hostclient"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"drover-v2/internal/worktree"
	"fmt"
	"io"
	"net/http"
	"net/url"
)

func tree(ctx context.Context, host Row, op string, s Row) (map[string]string, error) {
	if e := runner.Guard(host); e != nil {
		return nil, e
	}
	if host.S("mode") == "hostd" {
		return hostclient.Worktree(ctx, host.S("endpoint"), op, s)
	}
	if host.S("mode") == "ssh" {
		if op == "diff" || op == "summary" {
			dir := value(s.S("worktree_path"), s.S("cwd"))
			commands := map[string]string{"status": "git status --short", "branch": "git branch --show-current"}
			if op == "diff" {
				commands["diff"] = "git diff HEAD --"
			} else {
				commands["diff_stat"] = "git diff --stat HEAD --"
			}
			values := map[string]string{}
			for key, command := range commands {
				result, e := runner.Terminal(ctx, host, dir, command)
				if e != nil {
					return nil, e
				}
				if result.S("exit_code") != "0" {
					return nil, fmt.Errorf("git: %s", result.S("stderr"))
				}
				values[key] = result.S("stdout")
			}
			return values, nil
		}
		return nil, fmt.Errorf("remote worktree management requires hostd; SSH accepts an existing cwd")
	}
	return worktree.Operation(ctx, op, s.S("cwd"), s.S("worktree_path"), s.S("worktree_branch"), s.S("base_branch"))
}
func (s *Server) artifacts(w http.ResponseWriter, r *http.Request) {
	id := r.URL.Query().Get("host_id")
	if id == "" {
		Artifact(s.Roots)(w, r)
		return
	}
	h, e := store.Get(s.S.DB, "hosts", id)
	if e != nil {
		http.Error(w, "unknown artifact host", 404)
		return
	}
	if h.S("mode") == "local" {
		Artifact(s.Roots)(w, r)
		return
	}
	if runner.Guard(h) != nil || h.S("mode") != "hostd" {
		http.Error(w, "artifact host unavailable", 403)
		return
	}
	resp, e := hostclient.Do(r.Context(), h.S("endpoint"), "GET", "/artifacts/stream", url.Values{"path": {r.URL.Query().Get("path")}}, nil, r.Header.Get("Range"))
	if e != nil {
		http.Error(w, "hostd unavailable", 502)
		return
	}
	defer resp.Body.Close()
	for _, k := range []string{"Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Last-Modified"} {
		if v := resp.Header.Get(k); v != "" {
			w.Header().Set(k, v)
		}
	}
	w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(resp.StatusCode)
	io.Copy(w, resp.Body)
}
