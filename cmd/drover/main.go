package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

type row map[string]any
type client struct {
	base, token string
	http        *http.Client
}

func (c client) call(method, path string, b row) (json.RawMessage, error) {
	var body io.Reader
	if b != nil {
		raw, e := json.Marshal(b)
		if e != nil {
			return nil, e
		}
		body = bytes.NewReader(raw)
	}
	r, e := http.NewRequest(method, c.base+"/api/v1/"+path, body)
	if e != nil {
		return nil, e
	}
	r.Header.Set("Content-Type", "application/json")
	if c.token != "" {
		r.Header.Set("Authorization", "Bearer "+c.token)
	}
	resp, e := c.http.Do(r)
	if e != nil {
		return nil, e
	}
	defer resp.Body.Close()
	var v struct {
		OK    bool
		Data  json.RawMessage
		Error struct{ Message string }
	}
	if e = json.NewDecoder(resp.Body).Decode(&v); e != nil {
		return nil, e
	}
	if !v.OK {
		return nil, fmt.Errorf("HTTP %d: %s", resp.StatusCode, v.Error.Message)
	}
	return v.Data, nil
}
func command(c client, args []string) (json.RawMessage, error) {
	if len(args) == 0 {
		return nil, fmt.Errorf("usage: drover status | session | task | inbox | learn | ablation | host")
	}
	if args[0] == "status" {
		return c.call("GET", "health", nil)
	}
	if len(args) < 2 {
		return nil, fmt.Errorf("subcommand required")
	}
	cmd := strings.Join(args[:2], " ")
	b := row{}
	id := ""
	for i := 2; i < len(args); i++ {
		arg := args[i]
		if strings.HasPrefix(arg, "--") {
			key := strings.ReplaceAll(strings.TrimPrefix(arg, "--"), "-", "_")
			if i+1 >= len(args) {
				return nil, fmt.Errorf("missing value for %s", arg)
			}
			i++
			if key == "json" {
				if e := json.Unmarshal([]byte(args[i]), &b); e != nil {
					return nil, e
				}
			} else if key == "create_worktree" || key == "queue_paused" {
				b[key] = args[i] == "true"
			} else {
				b[key] = args[i]
			}
		} else if id == "" {
			id = arg
		} else {
			return nil, fmt.Errorf("unexpected argument %s", arg)
		}
	}
	if v, ok := b["id"].(string); ok {
		id = v
		delete(b, "id")
	}
	id = url.PathEscape(id)
	path := map[string]string{"session": "sessions", "task": "tasks", "host": "hosts"}[args[0]]
	switch cmd {
	case "session list", "task list", "host list":
		return c.call("GET", path, nil)
	case "session create", "task create":
		return c.call("POST", path, b)
	case "session read":
		return c.call("GET", "sessions/"+id, nil)
	case "session send":
		return c.call("POST", "sessions/"+id+"/messages", b)
	case "session handoff", "task dispatch", "host heartbeat":
		return c.call("POST", path+"/"+id+"/"+args[1], b)
	case "task update":
		return c.call("PATCH", "tasks/"+id, b)
	case "session wait":
		timeout := 5 * time.Minute
		if t, ok := b["timeout"].(string); ok {
			var e error
			timeout, e = time.ParseDuration(t)
			if e != nil {
				return nil, e
			}
		}
		for until := time.Now().Add(timeout); time.Now().Before(until); {
			v, e := c.call("GET", "sessions/"+id, nil)
			if e != nil {
				return nil, e
			}
			var s struct {
				Status string
				Queue  []row
			}
			if e = json.Unmarshal(v, &s); e != nil {
				return nil, e
			}
			if s.Status == "needs_approval" || s.Status == "error" || (s.Status == "idle" && len(s.Queue) == 0) {
				return v, nil
			}
			time.Sleep(100 * time.Millisecond)
		}
		return nil, fmt.Errorf("wait timeout")
	case "inbox push":
		if b["source"] == nil {
			b["source"] = "manual"
		}
		if b["source_key"] == nil {
			raw, _ := json.Marshal(b)
			b["source_key"] = fmt.Sprintf("cli:%x", sha256.Sum256(raw))
		}
		return c.call("POST", "ingest", row{"items": []row{b}})
	case "learn list":
		return c.call("GET", "learn", nil)
	case "learn add":
		if b["source"] == nil {
			b["source"] = "manual"
		}
		if b["source_key"] == nil {
			keySeed := strings.TrimSpace(fmt.Sprint(b["url"]))
			if keySeed == "" || keySeed == "<nil>" {
				keySeed = fmt.Sprint(b["title"])
			}
			b["source_key"] = fmt.Sprintf("learn-cli:%x", sha256.Sum256([]byte(keySeed)))
		}
		return c.call("POST", "learn/ingest", row{"items": []row{b}})
	case "learn update":
		return c.call("PATCH", "learn/"+id, b)
	case "ablation log":
		if b["arms"] != nil || b["studies"] != nil {
			return c.call("POST", "ablation/sync", b)
		}
		arm := row{"study_id": b["study"], "arm_name": b["arm"]}
		for from, to := range map[string]string{"change": "single_change", "metric": "primary_metric", "delta": "delta_vs_baseline", "status": "status"} {
			if v, ok := b[from]; ok {
				arm[to] = v
			}
		}
		arm["id"] = fmt.Sprintf("cli-%x", sha256.Sum256([]byte(fmt.Sprint(b["study"], "/", b["arm"]))))
		return c.call("POST", "ablation/sync", row{"arms": []row{arm}})
	}
	return nil, fmt.Errorf("unknown command %q", cmd)
}
func main() {
	addr := os.Getenv("DROVER_ADDR")
	if addr == "" {
		addr = "http://127.0.0.1:3020"
	}
	c := client{strings.TrimRight(addr, "/"), os.Getenv("DROVER_TOKEN"), &http.Client{Timeout: 30 * time.Second}}
	v, e := command(c, os.Args[1:])
	if e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
	var out bytes.Buffer
	if e = json.Indent(&out, v, "", "  "); e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
	fmt.Println(out.String())
}
