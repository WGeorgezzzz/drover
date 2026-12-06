package api

import (
	"bytes"
	"drover-v2/internal/db"
	"drover-v2/internal/hub"
	"drover-v2/internal/seed"
	"drover-v2/internal/store"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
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

	// 35-minute-old snapshot must NOT be stale (within 45m grace for 20m quota cadence);
	// 50-minute-old snapshot MUST be marked stale.
	f.req("POST", "/quota/snapshot", Row{
		"provider":       "codex",
		"account_label":  "Codex Fresh35m",
		"window_label":   "Weekly",
		"used_pct":       20,
		"remaining_text": "剩余 80%",
		"captured_at":    time.Now().UTC().Add(-35 * time.Minute).Format(time.RFC3339),
		"stale":          0,
	}, 200)
	f.req("POST", "/quota/snapshot", Row{
		"provider":       "codex",
		"account_label":  "Codex Stale50m",
		"window_label":   "Weekly",
		"used_pct":       20,
		"remaining_text": "剩余 80%",
		"captured_at":    time.Now().UTC().Add(-50 * time.Minute).Format(time.RFC3339),
		"stale":          0,
	}, 200)
	var fresh35, stale50 any
	for _, row := range getQuota() {
		switch row.S("account_label") {
		case "Codex Fresh35m":
			fresh35 = row["stale"]
		case "Codex Stale50m":
			stale50 = row["stale"]
		}
	}
	if fmt.Sprint(fresh35) != "0" {
		t.Fatalf("expected 35m-old quota card to be fresh (stale=0), got %v", fresh35)
	}
	if fmt.Sprint(stale50) != "1" {
		t.Fatalf("expected 50m-old quota card to be stale (stale=1), got %v", stale50)
	}
}

func TestLearnEntriesPeopleAndSplit(t *testing.T) {
	f := setup(t)

	// 1. Register pinned person with alias
	f.req("PUT", "/learn/people", Row{
		"name":       "徐灵昀",
		"aliases":    []string{"君", "wxid_tuqsssc7jxlv11"},
		"pinned":     true,
		"sort_order": 10,
	}, 200)

	// 2. Ingest accepted entry creating a new block
	res1 := f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{
				"source_key":    "arxiv:2612.01001",
				"review_status": "accepted",
				"review_score":  92,
				"review_reason": "核心 3DGS Real2Sim 方法",
				"kind":          "paper",
				"title":         "InstanceRecon: Sparse-View Instance Reconstruction",
				"summary":       "稀疏视角实例级 3D 重建框架",
				"url":           "https://arxiv.org/abs/2612.01001",
				"source":        "feishu",
				"channel":       "INTACT影溯真机",
				"sender":        "孙俊涵",
				"tags":          []string{"Real2Sim", "3DGS"},
				"occurred_at":   "2026-12-04T10:00:00Z",
				"new_block": Row{
					"category":  "control",
					"gap_focus": "仿真物理与Real2Sim",
					"priority":  "P0",
					"title":     "3DGS 与稀疏视角场景重建专题",
					"summary":   "聚合稀疏视角 3DGS/Mesh 重建与物理形变",
				},
			},
		},
	}, 200)
	if int(res1["inserted"].(float64)) != 1 || int(res1["blocks_created"].(float64)) != 1 {
		t.Fatalf("unexpected ingest 1: %v", res1)
	}

	// Fetch blocks to get block_id
	getList := func(path string) []Row {
		r, _ := http.NewRequest("GET", f.server.URL+prefix+path, nil)
		resp, err := f.server.Client().Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		var payload struct {
			Ok   bool  `json:"ok"`
			Data []Row `json:"data"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&payload); err != nil {
			t.Fatal(err)
		}
		if !payload.Ok {
			t.Fatalf("GET %s failed", path)
		}
		return payload.Data
	}

	blocks := getList("/learn")
	if len(blocks) != 1 {
		t.Fatalf("expected 1 block, got %d", len(blocks))
	}
	blockID := blocks[0].S("id")

	// User marks block as learning and edits notes
	f.req("PATCH", "/learn/"+blockID, Row{
		"status": "learning",
		"notes":  "用户手写笔记：不可被覆盖",
	}, 200)

	// 3. Another person (using alias "君" -> 徐灵昀) shares same paper AND a second paper merged into same block
	res2 := f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{
				"source_key":    "arxiv:2612.01001",
				"review_status": "accepted",
				"source":        "wechat",
				"channel":       "RoboParty Lab-吃喝玩乐",
				"sender":        "君",
				"raw_text":      "这篇实例重建很有意思",
				"occurred_at":   "2026-12-05T08:00:00Z",
			},
			Row{
				"source_key":    "x:2128667849308983457",
				"review_status": "accepted",
				"review_score":  85,
				"review_reason": "3DGS + MPM 物理形变",
				"kind":          "post",
				"title":         "Deformable Gaussians: 3DGS + MPM 物理形变",
				"summary":       "68万高斯配合21万MPM粒子做实时形变仿真",
				"url":           "https://x.com/tokufxug/status/2128667849308983457",
				"source":        "feishu",
				"channel":       "112紧急群",
				"sender":        "孙俊涵",
				"tags":          []string{"3DGS", "物理仿真"},
				"block_id":      blockID,
				"occurred_at":   "2026-12-05T09:00:00Z",
			},
			Row{
				"source_key":    "url:example.com/borderline",
				"review_status": "needs_review",
				"review_score":  60,
				"review_reason": "边界文章待确认",
				"title":         "某行业观察短评",
				"url":           "https://example.com/borderline",
				"source":        "wechat",
				"sender":        "路人甲",
				"occurred_at":   "2026-12-05T09:30:00Z",
			},
		},
	}, 200)
	if int(res2["merged_mentions"].(float64)) != 1 || int(res2["inserted"].(float64)) != 2 || int(res2["blocks_created"].(float64)) != 0 {
		t.Fatalf("unexpected ingest 2: %v", res2)
	}

	// Verify user status/notes on block preserved and 2 entries attached
	detail := f.req("GET", "/learn/"+blockID, nil, 200)
	if detail.S("status") != "learning" || detail.S("notes") != "用户手写笔记：不可被覆盖" {
		t.Fatalf("user block state overwritten: %v", detail)
	}
	detEntries := detail["entries"].([]any)
	if len(detEntries) != 2 {
		t.Fatalf("expected 2 entries on block, got %d", len(detEntries))
	}

	// Verify person filter matches alias-normalized 徐灵昀
	xlyBlocks := getList("/learn?person=徐灵昀")
	if len(xlyBlocks) != 1 || xlyBlocks[0].S("id") != blockID {
		t.Fatalf("expected 徐灵昀 filter to hit merged block, got %v", xlyBlocks)
	}

	// 4. Verify people aggregation recommends 孙俊涵 (2 accepted entries, avg >= 72, not pinned)
	ppl := f.req("GET", "/learn/people", nil, 200)
	rec := ppl["recommended"].([]any)
	foundSJH := false
	for _, item := range rec {
		if m := item.(map[string]any); m["name"] == "孙俊涵" {
			foundSJH = true
		}
	}
	if !foundSJH {
		t.Fatalf("expected 孙俊涵 in recommended people, got %v", rec)
	}

	// 5. Split second entry into its own standalone block
	secondEntryID := detEntries[0].(map[string]any)["id"].(string)
	splitRes := f.req("POST", "/learn/entries/"+secondEntryID+"/split", Row{}, 200)
	newBlk := splitRes["block"].(map[string]any)
	if newBlk["id"] == blockID {
		t.Fatalf("expected split to create a different block id")
	}
	if len(getList("/learn")) != 2 {
		t.Fatalf("expected 2 blocks after split")
	}

	// 6. Verify catalog endpoint
	cat := f.req("GET", "/learn/catalog", nil, 200)
	if len(cat["blocks"].([]any)) != 2 {
		t.Fatalf("expected 2 blocks in catalog, got %v", cat["blocks"])
	}

	// 7. Verify idempotent split replay does not create a third block
	splitAgain := f.req("POST", "/learn/entries/"+secondEntryID+"/split", Row{
		"expected_block_id": blockID,
		"op_id":             "replay-1",
	}, 400)
	_ = splitAgain
	// Replay with fresh op_id on current block succeeds once, replaying same op_id returns same block
	curBlkID := newBlk["id"].(string)
	s1 := f.req("POST", "/learn/entries/"+secondEntryID+"/split", Row{"expected_block_id": curBlkID, "op_id": "op-stable"}, 200)
	s2 := f.req("POST", "/learn/entries/"+secondEntryID+"/split", Row{"expected_block_id": curBlkID, "op_id": "op-stable"}, 200)
	if s1["block"].(map[string]any)["id"] != s2["block"].(map[string]any)["id"] {
		t.Fatalf("idempotent split replay created duplicate block: %v vs %v", s1, s2)
	}

	// 8. Verify message_id mention dedup (two comments in same minute preserved) + mentions_only on needs_review
	f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{
				"source_key":    "url:example.com/borderline",
				"mentions_only": true,
				"mentions": []any{
					Row{"sender": "叶雷", "channel": "技术群", "platform": "wechat", "chat_id": "c1", "message_id": "m1", "shared_at": "2026-12-05T10:00:05Z", "comment": "第一条评论"},
					Row{"sender": "叶雷", "channel": "技术群", "platform": "wechat", "chat_id": "c1", "message_id": "m2", "shared_at": "2026-12-05T10:00:25Z", "comment": "第二条评论"},
				},
			},
		},
	}, 200)
	nrEntries := getList("/learn/entries?review_status=needs_review")
	if len(nrEntries) != 1 {
		t.Fatalf("expected borderline entry to remain needs_review, got %d", len(nrEntries))
	}
	var ms []learnMention
	_ = json.Unmarshal([]byte(nrEntries[0].S("mentions_json")), &ms)
	if len(ms) < 3 {
		t.Fatalf("expected both distinct message_id mentions preserved alongside initial mention, got %v", ms)
	}

	// 9. Verify new_block_group shares one block across batch + previous_source_key short-link migration
	f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{"source_key": "url:t.co/shortabc", "review_status": "pending", "url": "https://t.co/shortabc", "sender": "翁颢洋", "occurred_at": "2026-12-05T11:00:00Z"},
		},
	}, 200)
	grpRes := f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{
				"source_key":          "x:9990001",
				"previous_source_key": "url:t.co/shortabc",
				"review_status":       "accepted",
				"review_score":        88,
				"title":               "新主题文章 A",
				"url":                 "https://x.com/a/status/9990001",
				"sender":              "翁颢洋",
				"new_block_group":     "grp-new-1",
				"new_block":           Row{"category": "rl", "gap_focus": "新方向", "title": "同批共享新块"},
				"occurred_at":         "2026-12-05T11:01:00Z",
			},
			Row{
				"source_key":      "x:9990002",
				"review_status":   "accepted",
				"review_score":    86,
				"title":           "新主题文章 B",
				"url":             "https://x.com/b/status/9990002",
				"sender":          "孙俊涵",
				"new_block_group": "grp-new-1",
				"new_block":       Row{"category": "rl", "gap_focus": "新方向", "title": "同批共享新块"},
				"occurred_at":     "2026-12-05T11:02:00Z",
			},
		},
	}, 200)
	if int(grpRes["blocks_created"].(float64)) != 1 {
		t.Fatalf("expected new_block_group to create exactly 1 block, got %v", grpRes)
	}
	// Confirm old short-link key no longer exists
	if len(getList("/learn/entries?review_status=pending")) != 0 {
		t.Fatalf("expected short-link pending entry to be migrated")
	}

	// 10. Verify concurrent first upsert on learning_people succeeds atomically
	done := make(chan error, 4)
	for i := 0; i < 4; i++ {
		go func() {
			r, _ := http.NewRequest("PUT", f.server.URL+prefix+"/learn/people", strings.NewReader(`{"name":"并发测试人物","pinned":true}`))
			r.Header.Set("Content-Type", "application/json")
			resp, err := f.server.Client().Do(r)
			if err != nil {
				done <- err
				return
			}
			defer resp.Body.Close()
			if resp.StatusCode != 200 {
				done <- fmt.Errorf("status %d", resp.StatusCode)
				return
			}
			done <- nil
		}()
	}
	for i := 0; i < 4; i++ {
		if err := <-done; err != nil {
			t.Fatalf("concurrent people upsert failed: %v", err)
		}
	}

	// 11. Verify server-side mark_user_edited preserves merge_migrated_extra_urls + optimistic lock
	f.req("PATCH", "/learn/"+blockID, Row{
		"merge_migrated_extra_urls": Row{"https://example.com/old": "ent-1"},
	}, 200)
	blkAfterMig := f.req("GET", "/learn/"+blockID, nil, 200)
	updAt := blkAfterMig.S("updated_at")
	// Editing notes with correct expected_updated_at & mark_user_edited preserves migrated_extra_urls
	f.req("PATCH", "/learn/"+blockID, Row{
		"notes":               "更新后的笔记",
		"mark_user_edited":    true,
		"expected_updated_at": updAt,
	}, 200)
	// Stale expected_updated_at must fail with conflict
	f.req("PATCH", "/learn/"+blockID, Row{
		"notes":               "过期并发写入",
		"expected_updated_at": updAt,
	}, 400)
	blkFinal := f.req("GET", "/learn/"+blockID, nil, 200)
	if !strings.Contains(blkFinal.S("meta_json"), `"migrated_extra_urls"`) || !strings.Contains(blkFinal.S("meta_json"), `"user_edited":true`) {
		t.Fatalf("expected both migrated_extra_urls and user_edited preserved, got %s", blkFinal.S("meta_json"))
	}

	// 12. Verify if_not_exists does NOT overwrite user unpin/edit on learning_people
	f.req("PUT", "/learn/people", Row{"name": "徐灵昀", "pinned": false}, 200)
	f.req("PUT", "/learn/people", Row{"name": "徐灵昀", "pinned": true, "if_not_exists": true}, 200)
	pplAfter := f.req("GET", "/learn/people", nil, 200)
	for _, p := range pplAfter["pinned"].([]any) {
		if p.(map[string]any)["name"] == "徐灵昀" {
			t.Fatalf("if_not_exists unexpectedly re-pinned user-unpinned person")
		}
	}
}
