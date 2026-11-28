package api

import (
	"context"
	"database/sql"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"

	"encoding/json"
	"errors"

	"net/http"
	"os"
	"strings"
)

func (s *Server) create(ctx context.Context, tx *sql.Tx, b Row) (Row, error) {
	v := b.Pick("title", "provider", "model", "host_id", "cwd", "permission_mode", "track_id", "task_id", "arm_id", "parent_session_id", "kind")
	v["provider"] = value(v.S("provider"), "mock")
	v["title"] = value(v.S("title"), "新会话")
	if wid := b.S("workspace_id"); wid != "" {
		ws, e := store.Get(tx, "workspaces", wid)
		if e != nil {
			return nil, e
		}
		v["host_id"], v["cwd"] = ws["host_id"], ws["path"]
	}
	if !runner.Known(v.S("provider")) {
		return nil, errors.New("unknown provider")
	}
	var host Row
	if v.S("host_id") != "" {
		var e error
		host, e = store.Get(tx, "hosts", v.S("host_id"))
		if e != nil {
			return nil, e
		}
		if e = runner.Guard(host); e != nil {
			return nil, e
		}
	}
	if v.S("cwd") == "" && (host == nil || host.S("mode") == "local") {
		v["cwd"], _ = os.Getwd()
	}
	var path string
	if b["create_worktree"] == true {

		branch := value(b.S("worktree_branch"), "drover-"+store.ID())
		v["worktree_branch"] = branch
		v["base_branch"] = b.S("base_branch")
		created, e := tree(ctx, host, "create", v)
		path = created["path"]
		if e != nil {
			return nil, e
		}
		v["worktree_branch"] = branch
		v["worktree_path"] = path
	}
	row, e := s.S.Write(tx, "sessions", "", v)
	if e == nil && v.S("task_id") != "" {
		_, e = s.S.Write(tx, "tasks", v.S("task_id"), Row{"status": "in_progress", "ball_owner": "agent", "session_id": row["id"]})
	}
	if e == nil && v.S("arm_id") != "" {
		_, e = s.S.Write(tx, "ablation_arms", v.S("arm_id"), Row{"session_id": row["id"]})
	}
	if e == nil && b.S("initial_prompt") != "" {
		_, e = s.H.Queue(tx, row.S("id"), b.S("initial_prompt"), "send")
	}
	if e != nil && path != "" {
		tree(ctx, host, "remove", v)
	}
	return row, e
}
func (s *Server) created(r Row) {
	s.H.Event("session.updated", r)
	if r.S("task_id") != "" {
		s.H.Event("task.updated", r.Pick("task_id"))
	}
	if r.S("arm_id") != "" {
		s.H.Event("ablation.updated", r.Pick("arm_id"))
	}
	s.H.Wake(r.S("id"))
}
func (s *Server) detail(id string) (Row, error) {
	tx, e := s.S.DB.Begin()
	if e != nil {
		return nil, e
	}
	defer tx.Rollback()
	r, e := store.Get(tx, "sessions", id)
	if e != nil {
		return nil, e
	}
	for k, query := range map[string]string{"messages": "SELECT * FROM session_messages WHERE session_id=? ORDER BY rowid", "queue": "SELECT * FROM session_queue WHERE session_id=? AND status='pending' ORDER BY position,rowid", "approvals": "SELECT * FROM approvals WHERE session_id=? AND status='pending'", "side_chats": "SELECT * FROM sessions WHERE parent_session_id=? AND kind='side_chat' ORDER BY rowid DESC"} {
		r[k], e = store.List(tx, query, id)
		if e != nil {
			return nil, e
		}
	}
	return r, nil
}
func excerpt(v string, limit int) string {
	r := []rune(v)
	if len(r) > limit {
		return string(r[:limit]) + "…"
	}
	return v
}
func compact(rs []Row, limit int) []Row {
	out := make([]Row, 0, len(rs))
	for _, r := range rs {
		v := r.Pick("role", "mode", "position")
		v["content"] = excerpt(r.S("content"), limit)
		out = append(out, v)
	}
	return out
}
func (s *Server) sessionRoutes() {
	p := prefix + "/sessions"
	s.listing("sessions", "sessions", ",(SELECT count(*) FROM session_queue q WHERE q.session_id=sessions.id AND q.status='pending') queue_count,(SELECT count(*) FROM approvals a WHERE a.session_id=sessions.id AND a.status='pending') approval_count", "status track_id host_id kind", "updated_at DESC")
	s.route("POST "+p, func(r *http.Request, b Row) (any, error) {
		var row Row
		e := s.S.Tx(func(tx *sql.Tx) error { var e error; row, e = s.create(r.Context(), tx, b); return e })
		if e == nil {
			s.created(row)
		}
		return row, e
	})
	s.route("GET "+p+"/{id}", func(r *http.Request, b Row) (any, error) { return s.detail(r.PathValue("id")) })
	s.route("PATCH "+p+"/{id}", func(r *http.Request, b Row) (any, error) {
		if v := b.S("status"); v != "" && v != "archived" && v != "idle" {
			return nil, errors.New("invalid status")
		}
		id := r.PathValue("id")
		var row Row
		e := s.S.Tx(func(tx *sql.Tx) error {
			old, e := store.Get(tx, "sessions", id)
			if e != nil {
				return e
			}
			if _, ok := b["status"]; ok && (old.S("status") == "running" || old.S("status") == "needs_approval") {
				return errors.New("stop the active turn before changing session status")
			}
			if _, changed := b["provider"]; changed && !runner.Known(b.S("provider")) {
				return errors.New("unknown provider")
			}
			resetResume := false
			for _, key := range []string{"host_id", "provider", "model", "permission_mode"} {
				if _, present := b[key]; !present || old.S(key) == b.S(key) {
					continue
				}
				if old.S("status") == "running" || old.S("status") == "needs_approval" {
					return errors.New("wait for the current turn")
				}
				if key == "provider" || key == "host_id" {
					resetResume = true
				}
				if key == "host_id" {
					if old.S("worktree_path") != "" {
						return errors.New("worktree belongs to its host")
					}
					if _, e := guardedHost(tx, b.S(key)); e != nil {
						return e
					}
				}

			}
			for _, link := range [][2]string{{"task_id", "tasks"}, {"arm_id", "ablation_arms"}} {
				key, table := link[0], link[1]
				if _, ok := b[key]; !ok || old.S(key) == b.S(key) {
					continue
				}
				if _, e = tx.Exec("UPDATE "+table+" SET session_id=NULL WHERE id=? AND session_id=?", old.S(key), id); e != nil {
					return e
				}
				if b.S(key) != "" {
					if _, e = s.S.Write(tx, table, b.S(key), Row{"session_id": id}); e != nil {
						return e
					}
				}
			}
			updates := b.Pick("title", "provider", "host_id", "model", "permission_mode", "queue_paused", "status", "track_id", "task_id", "arm_id")
			if resetResume {
				updates["provider_session_id"] = ""
			}
			row, e = s.S.Write(tx, "sessions", id, updates)
			return e
		})
		if e == nil {
			s.created(row)
		}
		return row, e
	})
	s.route("POST "+p+"/{id}/messages", func(r *http.Request, b Row) (any, error) {
		id := r.PathValue("id")
		var row Row
		e := s.S.Tx(func(tx *sql.Tx) error {
			var e error
			row, e = s.H.Queue(tx, id, b.S("content"), value(b.S("mode"), "send"))
			return e
		})
		if e == nil {
			s.H.Event("session.updated", Row{"id": id})
			s.H.Wake(id)
		}
		return row, e
	})
	s.route("POST "+p+"/{id}/stop", func(r *http.Request, b Row) (any, error) { return Row{"paused": true}, s.H.Stop(r.PathValue("id")) })
	for _, op := range []string{"DELETE", "POST"} {
		s.route(op+" "+p+"/{id}/queue/{qid}", func(r *http.Request, b Row) (any, error) {
			id := r.PathValue("id")
			qid := r.PathValue("qid")
			cmd := "DELETE FROM session_queue WHERE session_id=? AND id=? AND status='pending'"
			args := []any{id, qid}
			if op == "POST" {
				cmd = "UPDATE session_queue SET position=(SELECT min(position)-1 FROM session_queue WHERE session_id=? AND status='pending'),mode='steer' WHERE session_id=? AND id=? AND status='pending'"
				args = []any{id, id, qid}
			}
			res, e := s.S.DB.Exec(cmd, args...)
			if e == nil {
				n, _ := res.RowsAffected()
				if n == 0 {
					return nil, sql.ErrNoRows
				}
				s.H.Event("session.updated", Row{"id": id})
			}
			return Row{"id": qid}, e
		})
	}
	for _, op := range []string{"side-chat", "handoff"} {
		s.route("POST "+p+"/{id}/"+op, func(r *http.Request, b Row) (any, error) {
			parent, e := s.detail(r.PathValue("id"))
			if e != nil {
				return nil, e
			}
			v := parent.Pick("provider", "model", "host_id", "cwd", "track_id")
			v["parent_session_id"] = parent["id"]
			v["title"] = parent.S("title") + " · 侧聊"
			v["kind"] = "side_chat"
			dir := value(parent.S("worktree_path"), parent.S("cwd"))
			v["cwd"] = dir
			packet := Row{"goal": parent["title"], "cwd": dir, "branch": parent["worktree_branch"], "queue": parent["queue"], "note": b["note"]}
			msgs := parent["messages"].([]Row)
			if len(msgs) > 8 {
				msgs = msgs[len(msgs)-8:]
			}
			packet["goal"] = excerpt(parent.S("title"), 300)
			packet["note"] = excerpt(b.S("note"), 1000)
			packet["recent_messages"] = compact(msgs, 600)
			queue := parent["queue"].([]Row)
			packet["queue_count"] = len(queue)
			packet["queue"] = compact(queue[:min(8, len(queue))], 200)
			if op == "handoff" {
				v["title"] = parent.S("title") + " · 交接"
				v["kind"] = "main"
				v["provider"] = value(b.S("target_provider"), parent.S("provider"))
				v["model"] = b.S("target_model")
				v["host_id"] = value(b.S("target_host_id"), parent.S("host_id"))
				var host Row
				if id := parent.S("host_id"); id != "" {
					host, e = store.Get(s.S.DB, "hosts", id)
					if e != nil {
						return nil, e
					}
				}
				if diff, err := tree(r.Context(), host, "summary", parent); err == nil {
					for k, v := range diff {
						diff[k] = excerpt(v, 900)
					}
					packet["git"] = diff
				} else {
					packet["git_status"] = err.Error()
				}
			}
			summary, e := json.MarshalIndent(packet, "", "  ")
			if e != nil {
				return nil, e
			}
			var row Row
			e = s.S.Tx(func(tx *sql.Tx) error {
				var e error
				row, e = s.create(r.Context(), tx, v)
				if e != nil {
					return e
				}
				_, e = s.S.Write(tx, "session_messages", "", Row{"session_id": row["id"], "role": "system", "content": string(summary)})
				return e
			})
			if e == nil {
				s.created(row)
			}
			return row, e
		})
	}
	for _, op := range []string{"GET diff", "POST merge"} {
		method, action, _ := strings.Cut(op, " ")
		s.route(method+" "+p+"/{id}/worktree/"+action, func(r *http.Request, b Row) (any, error) {
			row, e := store.Get(s.S.DB, "sessions", r.PathValue("id"))
			if e != nil {
				return nil, e
			}
			var host Row
			if id := row.S("host_id"); id != "" {
				host, e = store.Get(s.S.DB, "hosts", id)
				if e != nil {
					return nil, e
				}
			}
			return tree(r.Context(), host, action, row)
		})
	}
	s.listing("approvals", "approvals", "", "status", "created_at")
	s.route("POST "+prefix+"/approvals/{id}/resolve", func(r *http.Request, b Row) (any, error) {
		return b.Pick("decision"), s.H.Resolve(r.PathValue("id"), b.S("decision"), b.S("note"))
	})
}
