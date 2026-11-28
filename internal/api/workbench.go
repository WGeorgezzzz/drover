package api

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"drover-v2/internal/hostclient"
	"drover-v2/internal/process"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
)

func guardedHost(q store.Queryer, id string) (Row, error) {
	if id == "" {
		return nil, nil
	}
	h, e := store.Get(q, "hosts", id)
	if e != nil {
		return nil, e
	}
	return h, runner.Guard(h)
}
func (s *Server) location(id string) (Row, string, error) {
	session, e := store.Get(s.S.DB, "sessions", id)
	if e != nil {
		return nil, "", e
	}
	host, e := guardedHost(s.S.DB, session.S("host_id"))
	dir := value(session.S("worktree_path"), session.S("cwd"))
	if dir == "" && (host.S("mode") == "" || host.S("mode") == "local") {
		dir, _ = os.Getwd()
	}
	return host, dir, e
}
func (s *Server) saveWorkspace(r *http.Request, b Row) (any, error) {
	id := r.PathValue("id")
	v := b.Pick("name", "path", "host_id")
	if id != "" {
		old, e := store.Get(s.S.DB, "workspaces", id)
		if e != nil {
			return nil, e
		}
		base := old.Pick("name", "path", "host_id")
		for k, val := range v {
			base[k] = val
		}
		v = base
	}
	v["default_branch"], v["is_git"] = "", 0
	if e := required(v, "name", "path"); e != nil {
		return nil, e
	}
	h, e := guardedHost(s.S.DB, v.S("host_id"))
	if e != nil {
		return nil, e
	}
	if h.S("mode") == "" || h.S("mode") == "local" {
		path, e := filepath.Abs(v.S("path"))
		if e != nil {
			return nil, e
		}
		info, e := os.Stat(path)
		if e != nil || !info.IsDir() {
			return nil, errors.New("workspace directory not found")
		}
		v["path"] = path
		git := func(args ...string) string {
			out, _ := process.Command(r.Context(), "git", append([]string{"-C", path}, args...)...).Output()
			return strings.TrimSpace(string(out))
		}
		if git("rev-parse", "--is-inside-work-tree") == "true" {
			v["is_git"] = 1
			branch := strings.TrimPrefix(git("symbolic-ref", "--short", "refs/remotes/origin/HEAD"), "origin/")
			if branch == "" {
				branch = git("symbolic-ref", "--short", "HEAD")
			}
			v["default_branch"] = branch
		}
	}
	row, e := s.S.Write(s.S.DB, "workspaces", id, v)
	if e == nil {
		s.H.Event("workspace.updated", row)
	}
	return row, e
}

func (s *Server) workbenchRoutes() {
	s.listing("workspaces", "workspaces", "", "host_id", "created_at")
	s.route("POST "+prefix+"/workspaces", s.saveWorkspace)
	s.route("PATCH "+prefix+"/workspaces/{id}", s.saveWorkspace)
	s.route("GET "+prefix+"/workspaces/{id}", func(r *http.Request, _ Row) (any, error) { return store.Get(s.S.DB, "workspaces", r.PathValue("id")) })
	s.listing("schedules", "schedules", "", "enabled kind", "created_at")
	for _, t := range []string{"workspaces", "schedules"} {
		s.route("DELETE "+prefix+"/"+t+"/{id}", func(r *http.Request, _ Row) (any, error) {
			id := r.PathValue("id")
			res, e := s.S.DB.Exec("DELETE FROM "+t+" WHERE id=?", id)
			if e != nil {
				return nil, e
			}
			n, _ := res.RowsAffected()
			if n == 0 {
				return nil, sql.ErrNoRows
			}
			s.H.Event(t+".updated", Row{"id": id})
			return Row{"id": id}, nil
		})
	}
	for _, pattern := range []string{"POST " + prefix + "/schedules", "PATCH " + prefix + "/schedules/{id}"} {
		s.route(pattern, func(r *http.Request, b Row) (any, error) { return s.H.SaveSchedule(r.PathValue("id"), b) })
	}
	s.route("POST "+prefix+"/schedules/{id}/run", func(r *http.Request, _ Row) (any, error) { return s.H.RunSchedule(r.PathValue("id"), false) })
	p := prefix + "/sessions/{id}"
	s.Mux.HandleFunc("GET "+p+"/files", s.files)
	s.Mux.HandleFunc("GET "+p+"/files/stream", s.files)
	s.route("POST "+p+"/exec", func(r *http.Request, b Row) (any, error) {
		id := r.PathValue("id")
		h, dir, e := s.location(id)
		if e != nil {
			return nil, e
		}
		result, e := runner.Terminal(r.Context(), h, dir, b.S("command"))
		if e != nil {
			return nil, e
		}
		_, e = s.S.Write(s.S.DB, "session_messages", "", Row{"session_id": id, "role": "tool", "content": b.S("command"), "tool_calls_json": []Row{{"name": "terminal", "status": fmt.Sprintf("exit %v", result["exit_code"]), "output": result}}})
		if e == nil {
			s.H.Event("session.updated", Row{"id": id})
		}
		return result, e
	})
	s.route("POST "+p+"/ask-peer", s.askPeer)
}

func (s *Server) askPeer(r *http.Request, b Row) (any, error) {
	from, to := r.PathValue("id"), b.S("target_session_id")
	if e := required(b, "target_session_id", "prompt"); e != nil {
		return nil, e
	}
	if from == to {
		return nil, errors.New("select another session")
	}
	var q Row
	e := s.S.Tx(func(tx *sql.Tx) error {
		source, e := store.Get(tx, "sessions", from)
		if e != nil {
			return e
		}
		target, e := store.Get(tx, "sessions", to)
		if e != nil {
			return e
		}
		if target.S("status") == "archived" {
			return errors.New("target is archived")
		}
		if _, e = guardedHost(tx, target.S("host_id")); e != nil {
			return e
		}
		q, e = s.H.Queue(tx, to, fmt.Sprintf("[%s · %s]\n%s", source.S("title"), from, b.S("prompt")), "queued")
		if e != nil {
			return e
		}
		_, e = tx.Exec("UPDATE session_queue SET source_session_id=? WHERE id=?", from, q.S("id"))
		if e != nil {
			return e
		}
		_, e = s.S.Write(tx, "session_messages", "", Row{"session_id": from, "role": "tool", "content": b.S("prompt"), "tool_calls_json": []Row{{"name": "ask-peer", "target": target.S("title"), "target_session_id": to, "turn_id": q.S("id")}}})
		return e
	})
	if e != nil {
		return nil, e
	}
	s.H.Event("session.updated", Row{"id": from})
	s.H.Event("session.updated", Row{"id": to})
	s.H.Wake(to)
	result := Row{"turn_id": q.S("id"), "status": "queued"}
	if b["wait"] != true {
		return result, nil
	}
	ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	tick := time.NewTicker(60 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			result["status"] = "timeout"
			return result, nil
		case <-tick.C:
			row, e := store.Get(s.S.DB, "session_queue", q.S("id"))
			if e != nil {
				return nil, e
			}
			if row.S("status") == "cancelled" {
				result["status"] = "cancelled"
				return result, nil
			}
			if row.S("status") == "done" {
				reply, e := store.Get(s.S.DB, "session_messages", q.S("id"))
				if e != nil {
					return nil, e
				}
				result["status"] = "done"
				result["response"] = excerpt(reply.S("content"), 2000)
				return result, nil
			}
		}
	}
}

func (s *Server) files(w http.ResponseWriter, r *http.Request) {
	h, dir, e := s.location(r.PathValue("id"))
	if e != nil {
		code := 404
		if errors.Is(e, runner.Restricted) {
			code = 403
		}
		reply(w, code, nil, e)
		return
	}
	raw := strings.HasSuffix(r.URL.Path, "/stream")
	if h.S("mode") == "hostd" {
		q := url.Values{"cwd": {dir}, "subpath": {r.URL.Query().Get("subpath")}}
		if raw {
			q.Set("media", "1")
		}
		res, e := hostclient.Do(r.Context(), h.S("endpoint"), "GET", "/files", q, nil, r.Header.Get("Range"))
		if e != nil {
			reply(w, 502, nil, e)
			return
		}
		defer res.Body.Close()
		for _, k := range []string{"Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Content-Security-Policy", "X-Content-Type-Options"} {
			if v := res.Header.Get(k); v != "" {
				w.Header().Set(k, v)
			}
		}
		w.WriteHeader(res.StatusCode)
		io.Copy(w, res.Body)
		return
	}
	if h.S("mode") == "ssh" {
		if err := runner.SSHFiles(w, r, h, dir); err != nil {
			reply(w, 403, nil, err)
		}
		return
	}
	WorkspaceFiles(w, r, dir)
}

// OpenRoot confines all opens, including symbolic links and Windows junctions.
func WorkspaceFiles(w http.ResponseWriter, r *http.Request, dir string) {
	sub := value(r.URL.Query().Get("subpath"), ".")
	if !filepath.IsLocal(sub) || strings.ContainsAny(sub, ":\\") || strings.Contains("/"+sub+"/", "/../") {
		reply(w, 403, nil, errors.New("invalid workspace path"))
		return
	}
	root, e := os.OpenRoot(dir)
	if e != nil {
		reply(w, 400, nil, e)
		return
	}
	defer root.Close()
	file, e := root.Open(sub)
	if e != nil {
		reply(w, 403, nil, e)
		return
	}
	defer file.Close()
	info, e := file.Stat()
	if e != nil {
		reply(w, 400, nil, e)
		return
	}
	if info.IsDir() {
		entries, e := file.ReadDir(-1)
		if e != nil {
			reply(w, 400, nil, e)
			return
		}
		sort.Slice(entries, func(i, j int) bool {
			if entries[i].IsDir() != entries[j].IsDir() {
				return entries[i].IsDir()
			}
			return entries[i].Name() < entries[j].Name()
		})
		list := []Row{}
		for _, entry := range entries {
			list = append(list, Row{"name": entry.Name(), "directory": entry.IsDir()})
		}
		reply(w, 200, Row{"kind": "directory", "entries": list}, nil)
		return
	}
	if !info.Mode().IsRegular() {
		reply(w, 403, nil, errors.New("regular files only"))
		return
	}
	typ := mime.TypeByExtension(strings.ToLower(filepath.Ext(info.Name())))
	if strings.HasPrefix(typ, "image/") || strings.HasPrefix(typ, "video/") {
		if r.URL.Query().Get("media") == "1" || strings.HasSuffix(r.URL.Path, "/stream") {
			w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
			w.Header().Set("X-Content-Type-Options", "nosniff")
			w.Header().Set("Content-Type", typ)
			http.ServeContent(w, r, info.Name(), info.ModTime(), file)
			return
		}
		reply(w, 200, Row{"kind": strings.Split(typ, "/")[0], "size": info.Size()}, nil)
		return
	}
	data, e := io.ReadAll(io.LimitReader(file, 128<<10))
	if e != nil {
		reply(w, 400, nil, e)
		return
	}
	if int64(len(data)) < info.Size() { // A byte-limited preview may end inside a multibyte character.
		end := len(data) - 1
		for end > 0 && !utf8.RuneStart(data[end]) {
			end--
		}
		if !utf8.FullRune(data[end:]) {
			data = data[:end]
		}
	}
	if !utf8.Valid(data) || strings.ContainsRune(string(data), 0) {
		reply(w, 200, Row{"kind": "binary", "size": info.Size()}, nil)
		return
	}
	reply(w, 200, Row{"kind": "text", "content": string(data), "truncated": int64(len(data)) < info.Size()}, nil)
}
