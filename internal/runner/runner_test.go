package runner

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
)

func TestProviderArgsAndEvents(t *testing.T) {
	for _, v := range []struct {
		n        string
		expected []string
	}{
		{"claude", []string{"-p", "--output-format", "stream-json", "--verbose", "--resume", "abc", "--model", "chosen", "--", "prompt"}},
		{"codex", []string{"exec", "resume", "--json", "-m", "chosen", "abc", "--", "prompt"}},
		{"dsh", []string{"headless", "--", "prompt"}},
		{"agy", []string{"--output-format", "stream-json", "--conversation", "abc", "--model", "chosen", "-p", "prompt"}},
	} {
		a, e := args(Request{Session: Row{"provider": v.n, "provider_session_id": "abc", "model": "chosen"}, Content: "prompt"})
		if e != nil || !slices.Equal(a, v.expected) {
			t.Fatal(a, e)
		}
	}
	for input, kind := range map[string]string{
		`{"type":"thread.started","thread_id":"t"}`:                                                                             "resume",
		`{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}`:                                                 "text",
		`{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read"}]}}`:                                        "tool",
		`{"event":"init","conversation_id":"conv-1"}`:                                                                           "resume",
		`{"event":"step_update","step_update":{"conversation_id":"conv-1","step_type":"agent_response","text_delta":"hello"}}`:  "text",
	} {
		v := normalize(input)
		if len(v) != 1 || v[0].Kind != kind {
			t.Fatal(v)
		}
	}
}
func TestRemoteReconnectAtOffset(t *testing.T) {
	var n atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if n.Add(1) == 1 {
			json.NewEncoder(w).Encode(Event{Kind: "text", Text: "first"})
			return
		}
		if r.URL.Query().Get("offset") != "1" {
			t.Errorf("offset %s", r.URL.RawQuery)
		}
		fmt.Fprintln(w, `{"kind":"text","text":"second"}`)
		fmt.Fprintln(w, `{"kind":"end"}`)
	}))
	defer srv.Close()
	var out strings.Builder
	e := Run(context.Background(), Row{"mode": "hostd", "endpoint": srv.URL}, Request{Session: Row{"provider": "mock"}, Content: "text"}, func(ev Event) error { out.WriteString(ev.Text); return nil }, nil)
	if e != nil || out.String() != "firstsecond" {
		t.Fatal(out.String(), e)
	}
}

func TestWAMHostGuard(t *testing.T) {
	for _, alias := range []string{"4090-1", "4090-48-2", "5090-12", "5090-13", "5090-14", "5090-15", "5090D-1", "5090D-6", "Pro6000D-1"} {
		if err := Guard(Row{"policy": "allowed", "ssh_alias": alias}); err != nil {
			t.Fatalf("expected %s allowed, got %v", alias, err)
		}
	}
	for _, alias := range []string{"5090D-0", "5090D-7", "5090D-15", "5090-16", "5090-17", "5090-18", "5090-19", "H20-4", "H20-96-4"} {
		if err := Guard(Row{"policy": "allowed", "ssh_alias": alias}); err == nil {
			t.Fatalf("expected %s restricted", alias)
		}
	}
}
