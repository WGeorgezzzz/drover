package main

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestCommandRoutes(t *testing.T) {
	for _, tc := range []struct {
		args         []string
		method, path string
	}{{[]string{"status"}, "GET", "health"}, {[]string{"session", "send", "abc", "--content", "hello"}, "POST", "sessions/abc/messages"}, {[]string{"task", "update", "--id", "t", "--priority", "P0"}, "PATCH", "tasks/t"}, {[]string{"inbox", "push", "--title", "test"}, "POST", "ingest"}, {[]string{"ablation", "log", "--study", "s", "--arm", "a"}, "POST", "ablation/sync"}, {[]string{"host", "heartbeat", "h"}, "POST", "hosts/h/heartbeat"}} {
		t.Run(tc.path, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != tc.method || r.URL.Path != "/api/v1/"+tc.path {
					t.Errorf("%s %s", r.Method, r.URL.Path)
				}
				fmt.Fprint(w, `{"ok":true,"data":{}}`)
			}))
			defer srv.Close()
			if _, e := command(client{srv.URL, "", srv.Client()}, tc.args); e != nil {
				t.Fatal(e)
			}
		})
	}
}
