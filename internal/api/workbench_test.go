package api

import (
	"context"
	"encoding/json"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"drover-v2/internal/process"
	"drover-v2/internal/store"
)

func (f *fixture) list(path string) []Row {
	f.t.Helper()
	res, e := http.Get(f.server.URL + prefix + path)
	if e != nil {
		f.t.Fatal(e)
	}
	defer res.Body.Close()
	var v struct{ Data []Row }
	if e = json.NewDecoder(res.Body).Decode(&v); e != nil || res.StatusCode != 200 {
		f.t.Fatal(e, res.Status)
	}
	return v.Data
}
func TestWorkspaceInspectionAndTerminal(t *testing.T) {
	f := setup(t)
	dir := t.TempDir()
	if out, e := process.Command(context.Background(), "git", "-C", dir, "init", "-b", "trunk").CombinedOutput(); e != nil {
		t.Fatal(e, string(out))
	}
	ws := f.req("POST", "/workspaces", Row{"name": "sample", "path": dir}, 200)
	if ws.S("default_branch") != "trunk" || ws.S("is_git") != "1" || len(f.list("/workspaces")) != 3 {
		t.Fatal(ws)
	}
	updated := f.req("PATCH", "/workspaces/"+ws.S("id"), Row{"name": "renamed"}, 200)
	if updated.S("name") != "renamed" || f.req("GET", "/workspaces/"+ws.S("id"), nil, 200).S("default_branch") != "trunk" {
		t.Fatal(updated)
	}
	s := f.req("POST", "/sessions", Row{"workspace_id": ws["id"]}, 200)
	base := "/sessions/" + s.S("id")
	if e := os.WriteFile(filepath.Join(dir, "sample.md"), []byte("# text"), 0600); e != nil {
		t.Fatal(e)
	}
	if v := f.req("GET", base+"/files", nil, 200); len(v["entries"].([]any)) < 2 {
		t.Fatal(v)
	}
	if v := f.req("GET", base+"/files?subpath=sample.md", nil, 200); v.S("content") != "# text" {
		t.Fatal(v)
	}
	for _, path := range []string{"../sample.md", "x/../../private", dir} {
		f.req("GET", base+"/files?subpath="+url.QueryEscape(path), nil, 403)
	}
	if e := os.Symlink(t.TempDir(), filepath.Join(dir, "outside")); e == nil {
		f.req("GET", base+"/files?subpath=outside", nil, 403)
	}
	run := f.req("POST", base+"/exec", Row{"command": "git rev-parse --show-toplevel"}, 200)
	if run.S("exit_code") != "0" || !strings.EqualFold(filepath.Clean(strings.TrimSpace(run.S("stdout"))), filepath.Clean(dir)) {
		t.Fatal(run)
	}
	run = f.req("POST", base+"/exec", Row{"command": "exit 7"}, 200)
	if run.S("exit_code") != "7" {
		t.Fatal(run)
	}
	if _, e := f.s.S.DB.Exec("UPDATE sessions SET host_id='host-h20-4' WHERE id=?", s["id"]); e != nil {
		t.Fatal(e)
	}
	f.req("POST", base+"/exec", Row{"command": "echo blocked"}, 403)
	f.req("DELETE", "/workspaces/"+ws.S("id"), nil, 200)
	if len(f.list("/workspaces")) != 2 {
		t.Fatal("workspace not deleted")
	}
}
func TestPeerTurnCorrelation(t *testing.T) {
	f := setup(t)
	a := f.req("POST", "/sessions", Row{"title": "Source"}, 200)
	b := f.req("POST", "/sessions", Row{"title": "Target"}, 200)
	f.req("POST", "/sessions/"+b.S("id")+"/messages", Row{"content": "unrelated turn"}, 200)
	p := "/sessions/" + a.S("id")
	v := f.req("POST", p+"/ask-peer", Row{"target_session_id": b["id"], "prompt": "which turn?", "wait": true}, 200)
	if v.S("status") != "done" || !strings.Contains(v.S("response"), "which turn?") || !strings.Contains(v.S("response"), a.S("id")) {
		t.Fatal(v)
	}
	msgs, e := store.List(f.s.S.DB, "SELECT * FROM session_messages WHERE session_id=? ORDER BY rowid", a["id"])
	if e != nil || len(msgs) != 2 || msgs[1].S("content") != v.S("response") || !strings.Contains(msgs[1].S("tool_calls_json"), v.S("turn_id")) {
		t.Fatal(msgs, e)
	}
	f.req("POST", p+"/ask-peer", Row{"target_session_id": a["id"], "prompt": "self"}, 400)
}
func TestSchedulesAndTicker(t *testing.T) {
	f := setup(t)
	session := f.req("POST", "/sessions", Row{"title": "existing"}, 200)
	makePlan := func(kind string) Row {
		return f.req("POST", "/schedules", Row{"name": "monitor", "kind": kind, "session_id": session["id"], "workspace_id": "ws-drover", "prompt": "scheduled turn", "interval_minutes": 3, "enabled": false}, 200)
	}
	heartbeat := makePlan("heartbeat")
	fresh := makePlan("new_session")
	if len(f.list("/schedules")) != 2 {
		t.Fatal("missing schedules")
	}
	for _, q := range []Row{heartbeat, fresh} {
		p := "/schedules/" + q.S("id")
		f.req("PATCH", p, Row{"interval_minutes": 0}, 400)
		v := f.req("POST", p+"/run", nil, 200)
		if (q.S("kind") == "heartbeat") != (v.S("session_id") == session.S("id")) {
			t.Fatal(q, v)
		}
		s := f.until(v.S("session_id"), func(s Row) bool { return s.S("status") == "idle" && len(s["messages"].([]any)) == 2 })
		if !strings.Contains(s["messages"].([]any)[1].(map[string]any)["content"].(string), "scheduled turn") {
			t.Fatal(s)
		}
	}
	f.req("PATCH", "/schedules/"+heartbeat.S("id"), Row{"enabled": true, "prompt": "ticker fired"}, 200)
	if _, e := f.s.S.DB.Exec("UPDATE schedules SET next_run_at='2000'"); e != nil {
		t.Fatal(e)
	}
	var count int
	for deadline := time.Now().Add(20 * time.Second); time.Now().Before(deadline); time.Sleep(100 * time.Millisecond) {
		if e := f.s.S.DB.QueryRow("SELECT count(*) FROM session_messages WHERE role='assistant' AND content LIKE '%ticker fired%'").Scan(&count); e != nil {
			t.Fatal(e)
		}
		if count == 1 {
			break
		}
	}
	if count != 1 {
		t.Fatal("no automatic heartbeat")
	}
	f.req("DELETE", "/schedules/"+fresh.S("id"), nil, 200)
	f.req("DELETE", "/schedules/"+heartbeat.S("id"), nil, 200)
	if len(f.list("/schedules")) != 0 {
		t.Fatal("delete failed")
	}
}
