package api

import (
	"bytes"
	"drover-v2/internal/db"
	"drover-v2/internal/hub"
	"drover-v2/internal/seed"
	"drover-v2/internal/store"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

type fixture struct {
	t      *testing.T
	s      *Server
	server *httptest.Server
}

func setup(t *testing.T) *fixture {
	dir := t.TempDir()
	d, e := db.Open(filepath.Join(dir, "test.db"))
	if e != nil {
		t.Fatal(e)
	}
	s, e := store.New(d)
	if e != nil {
		t.Fatal(e)
	}
	if e = seed.Load(s); e != nil {
		t.Fatal(e)
	}
	h, e := hub.New(s)
	if e != nil {
		t.Fatal(e)
	}
	a := New(s, h, "test.db", "", []string{dir})
	srv := httptest.NewServer(Protect("", a.Mux))
	t.Cleanup(func() { srv.Close(); h.Close(); d.Close() })
	return &fixture{t, a, srv}
}
func (f *fixture) req(method, path string, b Row, status int) Row {
	f.t.Helper()
	var buf bytes.Buffer
	if b != nil {
		json.NewEncoder(&buf).Encode(b)
	}
	r, _ := http.NewRequest(method, f.server.URL+prefix+path, &buf)
	res, e := f.server.Client().Do(r)
	if e != nil {
		f.t.Fatal(e)
	}
	defer res.Body.Close()
	var v struct {
		Data  Row
		Error Row
	}
	if e = json.NewDecoder(res.Body).Decode(&v); e != nil {
		f.t.Fatal(e)
	}
	if res.StatusCode != status {
		f.t.Fatalf("%s %s: %d %v", method, path, res.StatusCode, v.Error)
	}
	return v.Data
}
func (f *fixture) until(id string, match func(Row) bool) Row {
	f.t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); {
		r := f.req("GET", "/sessions/"+id, nil, 200)
		if match(r) {
			return r
		}
		time.Sleep(15 * time.Millisecond)
	}
	f.t.Fatal("session timed out")
	return nil
}
func TestFIFOApprovalAndBranches(t *testing.T) {
	f := setup(t)
	task := f.req("POST", "/tasks", Row{"title": "test"}, 200)
	s := f.req("POST", "/tasks/"+task.S("id")+"/dispatch", Row{"prompt": "[APPROVAL]"}, 200)
	id := s.S("id")
	r := f.until(id, func(v Row) bool { return v.S("status") == "needs_approval" })
	tk, e := store.Get(f.s.S.DB, "tasks", task.S("id"))
	if e != nil || tk.S("ball_owner") != "me" {
		t.Fatal(tk, e)
	}
	for _, content := range []string{"first", "second", "urgent"} {
		mode := "queued"
		if content == "urgent" {
			mode = "steer"
		}
		f.req("POST", "/sessions/"+id+"/messages", Row{"content": content, "mode": mode}, 200)
	}
	approval := r["approvals"].([]any)[0].(map[string]any)["id"].(string)
	f.req("POST", "/approvals/"+approval+"/resolve", Row{"decision": "approved"}, 200)
	f.until(id, func(v Row) bool { return v.S("status") == "idle" && len(v["messages"].([]any)) == 8 })
	rows, e := store.List(f.s.S.DB, "SELECT content FROM session_messages WHERE session_id=? AND role='user' ORDER BY rowid", id)
	if e != nil {
		t.Fatal(e)
	}
	for i, want := range []string{"[APPROVAL]", "urgent", "first", "second"} {
		if rows[i].S("content") != want {
			t.Fatal(rows)
		}
	}
	for _, op := range []string{"side-chat", "handoff"} {
		child := f.req("POST", "/sessions/"+id+"/"+op, Row{"target_provider": "codex"}, 200)
		if child.S("parent_session_id") != id {
			t.Fatal(child)
		}
		d := f.req("GET", "/sessions/"+child.S("id"), nil, 200)
		if len(d["messages"].([]any)) != 1 {
			t.Fatal(d)
		}
	}
}
func TestRestrictedDispatchAtomic(t *testing.T) {
	f := setup(t)
	f.req("POST", "/inbox/inb-001/convert-task", Row{"dispatch_agent": Row{"host_id": "host-h20-4"}}, 403)
	r, e := store.Get(f.s.S.DB, "inbox_items", "inb-001")
	if e != nil || r.S("converted_task_id") != "" {
		t.Fatal(r, e)
	}
	f.req("POST", "/sessions", Row{"host_id": "host-h20-4"}, 403)
}
func TestArtifactRange(t *testing.T) {
	f := setup(t)
	if e := os.WriteFile(filepath.Join(f.s.Roots[0], "sample.mp4"), []byte("0123456789"), 0600); e != nil {
		t.Fatal(e)
	}
	for _, tc := range []struct {
		p    string
		want int
	}{{"sample.mp4", 206}, {"../private.md", 403}} {
		r, _ := http.NewRequest("GET", f.server.URL+prefix+"/artifacts/stream?path="+tc.p, nil)
		r.Header.Set("Range", "bytes=2-5")
		res, e := f.server.Client().Do(r)
		if e != nil {
			t.Fatal(e)
		}
		b, _ := io.ReadAll(res.Body)
		res.Body.Close()
		if res.StatusCode != tc.want || tc.want == 206 && string(b) != "2345" {
			t.Fatal(res.StatusCode, string(b))
		}
	}
}
