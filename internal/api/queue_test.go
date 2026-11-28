package api

import (
	"drover-v2/internal/store"
	"testing"
)

func TestStopPreservesQueuedMessage(t *testing.T) {
	f := setup(t)
	s := f.req("POST", "/sessions", Row{"title": "stop test", "initial_prompt": "[APPROVAL]"}, 200)
	id := s.S("id")
	waiting := f.until(id, func(r Row) bool { return r.S("status") == "needs_approval" })
	approvalID := waiting["approvals"].([]any)[0].(map[string]any)["id"].(string)
	f.req("POST", "/sessions/"+id+"/messages", Row{"content": "continue later", "mode": "queued"}, 200)
	f.req("POST", "/sessions/"+id+"/stop", nil, 200)
	f.until(id, func(r Row) bool {
		return r.S("queue_paused") == "1" && r.S("status") == "idle" && len(r["queue"].([]any)) == 1
	})
	a, e := store.Get(f.s.S.DB, "approvals", approvalID)
	if e != nil || a.S("status") != "denied" {
		t.Fatal(a, e)
	}
	f.req("PATCH", "/sessions/"+id, Row{"queue_paused": false}, 200)
	f.until(id, func(r Row) bool {
		return r.S("status") == "idle" && len(r["messages"].([]any)) == 4 && len(r["queue"].([]any)) == 0
	})
}
func TestDeniedApprovalEndsTurn(t *testing.T) {
	f := setup(t)
	s := f.req("POST", "/sessions", Row{"title": "denial", "initial_prompt": "[APPROVAL]"}, 200)
	id := s.S("id")
	r := f.until(id, func(v Row) bool { return v.S("status") == "needs_approval" })
	a := r["approvals"].([]any)[0].(map[string]any)["id"].(string)
	f.req("POST", "/approvals/"+a+"/resolve", Row{"decision": "denied", "note": "review"}, 200)
	f.until(id, func(v Row) bool { return v.S("status") == "error" && v.S("last_error") == "approval denied" })
	f.req("POST", "/approvals/"+a+"/resolve", Row{"decision": "approved"}, 400)
}
