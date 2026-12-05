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

func TestLearnIngestAndSearch(t *testing.T) {
	f := setup(t)
	res := f.req("POST", "/learn/ingest", Row{
		"items": []any{
			Row{
				"source":      "wechat",
				"source_key":  "arxiv:2505.00001",
				"category":    "rl",
				"gap_focus":   "MBRL·BPTT",
				"priority":    "P0",
				"title":       "SuperMimic: Physics-Based Humanoid Control",
				"summary":     "分层 RL 动作跟踪框架",
				"notes":       "徐灵昀推荐：重点看 residual action 与跟踪奖励设计",
				"url":         "https://arxiv.org/abs/2505.00001",
				"channel":     "机器人强化学习与运动控制",
				"sender":      "徐灵昀",
				"tags":        []string{"RL", "Humanoid"},
				"occurred_at": "2026-11-26T10:00:00Z",
			},
			Row{
				"source":     "manual",
				"source_key": "url:pub.cba.mit.edu/863.26/site",
				"category":   "control",
				"gap_focus":  "硬件·制造",
				"priority":   "P0",
				"title":      "MIT MAS.863 How To Make (Almost) Anything",
				"summary":    "麻省理工《制造万物》硬件快速原型全栈课程",
				"meta":       Row{"curated": true},
			},
		},
	}, 200)
	if int(res["inserted"].(float64)) != 2 {
		t.Fatalf("expected 2 inserted, got %v", res)
	}
	ids := res["ids"].([]any)
	firstID := ids[0].(string)

	// Mark first item as learning and edit notes
	f.req("PATCH", "/learn/"+firstID, Row{
		"status": "learning",
		"notes":  "个人精读笔记：已复现奖励函数部分",
	}, 200)

	// Re-ingest same source_keys: status & longer notes preserved, curated skipped
	res2 := f.req("POST", "/learn/ingest", Row{
		"items": []any{
			Row{
				"source":     "wechat",
				"source_key": "arxiv:2505.00001",
				"status":     "to_learn",
				"title":      "SuperMimic Updated Title",
				"notes":      "short",
			},
			Row{
				"source":     "manual",
				"source_key": "url:pub.cba.mit.edu/863.26/site",
				"title":      "Should Not Overwrite Curated",
			},
		},
	}, 200)
	if int(res2["updated"].(float64)) != 1 || int(res2["skipped"].(float64)) != 1 {
		t.Fatalf("unexpected re-ingest result: %v", res2)
	}
	got := f.req("GET", "/learn/"+firstID, nil, 200)
	if got.S("status") != "learning" || got.S("notes") != "个人精读笔记：已复现奖励函数部分" {
		t.Fatalf("user progress overwritten: %v", got)
	}

	// Verify health count includes to_learn + learning = 2
	health := f.req("GET", "/health", nil, 200)
	counts := health["counts"].(map[string]any)
	if int(counts["to_learn"].(float64)) != 2 {
		t.Fatalf("expected to_learn=2, got %v", counts["to_learn"])
	}

	// Verify FTS search on /learn?q= and /search?q=
	r, _ := http.NewRequest("GET", f.server.URL+prefix+"/learn?q=SuperMimic", nil)
	resp, err := f.server.Client().Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var listRes struct {
		Data []Row `json:"data"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&listRes); err != nil {
		t.Fatal(err)
	}
	if len(listRes.Data) != 1 || listRes.Data[0].S("id") != firstID {
		t.Fatalf("expected 1 FTS hit for SuperMimic, got %v", listRes.Data)
	}
}

func TestPageFreshnessAndCollectorPersistence(t *testing.T) {
	f := setup(t)
	// Push an automatic inbox item and a GPU heartbeat to advance freshness
	f.req("POST", "/ingest", Row{
		"items": []any{
			Row{
				"source":     "feishu",
				"source_key": "freshness-test-1",
				"title":      "测试采集时间",
			},
		},
	}, 200)
	f.req("POST", "/hosts/host-4090-6/heartbeat", Row{"status": "online", "gpus": []any{}}, 200)
	f.req("POST", "/learn/ingest", Row{
		"items": []any{
			Row{
				"source":     "wechat",
				"source_key": "freshness-learn-1",
				"title":      "测试学习采集时间",
			},
		},
	}, 200)

	health := f.req("GET", "/health", nil, 200)
	collected, ok := health["collected_at"].(map[string]any)
	if !ok {
		t.Fatalf("missing collected_at in /health: %v", health)
	}
	for _, route := range []string{"/", "/inbox", "/board", "/tasks", "/learn", "/research", "/fleet"} {
		entry, ok := collected[route].(map[string]any)
		if !ok {
			t.Fatalf("missing route %s in collected_at: %v", route, collected)
		}
		if route != "/" && entry["at"] == "" {
			t.Fatalf("expected non-empty collected_at for %s, got %v", route, entry)
		}
	}

	// Verify collector_runs persisted infohub and gpu
	var infohubOK, gpuOK string
	if err := f.s.S.DB.QueryRow("SELECT last_ok_at FROM collector_runs WHERE name='infohub'").Scan(&infohubOK); err != nil || infohubOK == "" {
		t.Fatalf("expected persisted infohub last_ok_at, got %q err=%v", infohubOK, err)
	}
	if err := f.s.S.DB.QueryRow("SELECT last_ok_at FROM collector_runs WHERE name='gpu'").Scan(&gpuOK); err != nil || gpuOK == "" {
		t.Fatalf("expected persisted gpu last_ok_at, got %q err=%v", gpuOK, err)
	}

	// Verify GET /freshness matches
	fresh := f.req("GET", "/freshness", nil, 200)
	if _, ok := fresh["/fleet"].(map[string]any); !ok {
		t.Fatalf("expected /fleet in /freshness, got %v", fresh)
	}
}

func TestQuotaSuppressesSupersededCLIFallback(t *testing.T) {
	f := setup(t)
	getQuota := func() []Row {
		t.Helper()
		r, _ := http.NewRequest("GET", f.server.URL+prefix+"/quota", nil)
		resp, err := f.server.Client().Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		var listRes struct {
			Data []Row `json:"data"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&listRes); err != nil {
			t.Fatal(err)
		}
		return listRes.Data
	}

	// Post a stale synthetic CLI fallback card for agy (e.g. from transient paseo failure)
	f.req("POST", "/quota/snapshot", Row{
		"provider":       "agy",
		"account_label":  "Antigravity (agy)",
		"window_label":   "本地 CLI 活跃统计（未开放余额接口）",
		"used_pct":       0,
		"remaining_text": "CLI 已就绪 · 近24h 0 个会话",
		"captured_at":    "2026-12-05T17:13:43Z",
		"stale":          0,
	}, 200)

	// Without any real non-seed agy measurement, the CLI fallback card is still visible
	before := getQuota()
	foundFallback := false
	for _, row := range before {
		if row.S("provider") == "agy" && row.S("account_label") == "Antigravity (agy)" {
			foundFallback = true
		}
	}
	if !foundFallback {
		t.Fatalf("expected CLI fallback card before real measurement, got %v", before)
	}

	// Once a real Paseo measurement exists for agy, the obsolete CLI fallback must be suppressed
	f.req("POST", "/quota/snapshot", Row{
		"provider":       "agy",
		"account_label":  "Antigravity (云端 · d5eea7)",
		"window_label":   "Gemini · Weekly",
		"used_pct":       31.9,
		"remaining_text": "剩余 68.1%",
		"captured_at":    time.Now().UTC().Format(time.RFC3339),
		"stale":          0,
	}, 200)

	after := getQuota()
	foundReal := false
	for _, row := range after {
		if row.S("provider") == "agy" && row.S("account_label") == "Antigravity (agy)" {
			t.Fatalf("stale CLI fallback card should be suppressed once real agy quota exists: %v", row)
		}
		if row.S("provider") == "agy" && row.S("account_label") == "Antigravity (云端 · d5eea7)" {
			foundReal = true
		}
	}
	if !foundReal {
		t.Fatalf("expected real agy quota card to remain present, got %v", after)
	}
}
