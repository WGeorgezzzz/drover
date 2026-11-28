package main

import (
	"bytes"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestDisconnectSurvivalAndReplay(t *testing.T) {
	j := turns{byID: map[string]*turn{}, host: store.Row{"name": "localhost"}}
	srv := httptest.NewServer(http.HandlerFunc(j.stream))
	defer srv.Close()
	req := runner.Request{TurnID: "example", Session: store.Row{"provider": "mock"}, Content: "sample"}
	raw, _ := json.Marshal(req)
	r, e := http.Post(srv.URL, "application/json", bytes.NewReader(raw))
	if e != nil {
		t.Fatal(e)
	}
	d := json.NewDecoder(r.Body)
	var ev runner.Event
	if e = d.Decode(&ev); e != nil || ev.Kind != "tool" {
		t.Fatal(ev, e)
	}
	r.Body.Close()
	time.Sleep(300 * time.Millisecond)
	r, e = http.Post(srv.URL+"?offset=1", "application/json", bytes.NewReader(raw))
	if e != nil {
		t.Fatal(e)
	}
	defer r.Body.Close()
	d = json.NewDecoder(r.Body)
	n := 0
	for {
		if e = d.Decode(&ev); e != nil {
			t.Fatal(e)
		}
		if ev.Kind == "end" {
			break
		}
		if ev.Kind != "text" {
			t.Fatal(ev)
		}
		n++
	}
	if n != 3 {
		t.Fatal(n)
	}
}
