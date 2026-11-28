package hub

import (
	"drover-v2/internal/db"
	"drover-v2/internal/store"
	"path/filepath"
	"testing"
)

func TestCrashRecoveryPreservesPendingWork(t *testing.T) {
	d, e := db.Open(filepath.Join(t.TempDir(), "recovery.db"))
	if e != nil {
		t.Fatal(e)
	}
	defer d.Close()
	s, e := store.New(d)
	if e != nil {
		t.Fatal(e)
	}
	for _, v := range []struct {
		table string
		row   Row
	}{{"sessions", Row{"id": "s", "provider": "mock", "title": "interrupted", "status": "needs_approval"}}, {"session_queue", Row{"id": "q", "session_id": "s", "content": "possibly applied", "status": "running"}}, {"session_queue", Row{"id": "next", "session_id": "s", "content": "keep me"}}, {"approvals", Row{"id": "a", "session_id": "s", "tool_name": "test", "summary": "gate"}}, {"tasks", Row{"id": "t", "title": "review", "session_id": "s", "ball_owner": "agent"}}} {
		if _, e = s.Write(d, v.table, "", v.row); e != nil {
			t.Fatal(e)
		}
	}
	h, e := New(s)
	if e != nil {
		t.Fatal(e)
	}
	defer h.Close()
	for _, v := range [][4]string{{"sessions", "s", "queue_paused", "1"}, {"sessions", "s", "status", "error"}, {"session_queue", "q", "status", "cancelled"}, {"session_queue", "next", "status", "pending"}, {"tasks", "t", "ball_owner", "me"}, {"approvals", "a", "status", "denied"}} {
		r, e := store.Get(d, v[0], v[1])
		if e != nil || r.S(v[2]) != v[3] {
			t.Fatal(v, r, e)
		}
	}
}
