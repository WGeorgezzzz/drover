package api

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func TestExpandFanoutScheduleCampaigns(t *testing.T) {
	lcStates := map[string]string{
		"photonics-qbic-rcwa-20261205":       "PAUSED",
		"wm-jacobian-align-20261205":         "TERMINATED_FALSIFIED",
		"wam-cotrain-emergence-20261206":     "PILOT",
		"deformable-r2s2r-phys-20261206":     "PILOT",
		"contact-impulse-action-tok-20261206": "PILOT",
	}
	metaMap := map[string]campaignMeta{
		"acl2027-research-memory-graph-20261205": {Slug: "acl2027-research-memory-graph-20261205", hasCampaignCfg: true},
		"acl2027-vlm-shortcut-20261205":          {Slug: "acl2027-vlm-shortcut-20261205", hasCampaignCfg: true},
		"acl2027-tts-homogenization-20261205":    {Slug: "acl2027-tts-homogenization-20261205", hasCampaignCfg: true},
		"acl2027-agent-homogenization-20261205":  {Slug: "acl2027-agent-homogenization-20261205", hasCampaignCfg: true},
		"acl2027-skill-contract-agent-20261205":  {Slug: "acl2027-skill-contract-agent-20261205", hasCampaignCfg: true},
		"photonics-nonlocal-diff-20261205":       {Slug: "photonics-nonlocal-diff-20261205", hasCampaignCfg: true},
		"photonics-nonlocal-diff-20261205_seed_au": {Slug: "photonics-nonlocal-diff-20261205_seed_au", hasCampaignCfg: false},
		"photonics-topo-singularity-20261205":    {Slug: "photonics-topo-singularity-20261205", hasCampaignCfg: true},
		"photonics-qbic-rcwa-20261205":           {Slug: "photonics-qbic-rcwa-20261205", hasCampaignCfg: true},
	}
	known := make([]string, 0, len(metaMap))
	for k := range metaMap {
		known = append(known, k)
	}

	gotACL, isFanout := expandFanoutScheduleCampaigns(
		"PYTHONPATH=/opt/drover python3 -m research_engine fanout --group acl --max-concurrent 12",
		known, metaMap, lcStates,
	)
	if !isFanout || len(gotACL) != 5 {
		t.Fatalf("expected 5 runnable ACL campaigns, got isFanout=%v list=%v", isFanout, gotACL)
	}

	gotPhot, isFanout := expandFanoutScheduleCampaigns(
		"PYTHONPATH=/opt/drover python3 -m research_engine fanout --group photonics --max-concurrent 12",
		known, metaMap, lcStates,
	)
	wantPhot := []string{"photonics-nonlocal-diff-20261205", "photonics-topo-singularity-20261205"}
	if !isFanout || !reflect.DeepEqual(gotPhot, wantPhot) {
		t.Fatalf("photonics mismatch: isFanout=%v got=%v want=%v", isFanout, gotPhot, wantPhot)
	}

	gotTri, isFanout := expandFanoutScheduleCampaigns(
		"跳过已终止的 wm-jacobian-align-20261205\nPYTHONPATH=/opt/drover python3 -m research_engine fanout --group tri --include-pilots --max-concurrent 12",
		known, metaMap, lcStates,
	)
	wantTri := []string{
		"phys-graph-jepa-20261205",
		"modality-shortcut-theory-20261205",
		"contact-impulse-action-tok-20261206",
		"deformable-r2s2r-phys-20261206",
		"wam-cotrain-emergence-20261206",
	}
	if !isFanout || !reflect.DeepEqual(gotTri, wantTri) {
		t.Fatalf("tri+pilots mismatch: isFanout=%v got=%v want=%v", isFanout, gotTri, wantTri)
	}
}

func TestReadPaseoLiveSessionsExtractsCampaignLabels(t *testing.T) {
	paseoCacheMu.Lock()
	prev := paseoCacheAgents
	paseoCacheAgents = []any{
		map[string]any{
			"id":        "abc12345",
			"name":      "并行科研｜ACL 2027｜视觉语言大模型跨模态捷径与视觉证据｜acl2027-vlm-shortcut-2",
			"provider":  "codex/gpt-6.2-astra",
			"status":    "running",
			"cwd":       "/home/drover/embodied",
			"updatedAt": "2026-12-06T16:41:33Z",
			"labels": map[string]any{
				"research.campaign": "acl2027-vlm-shortcut-20261205",
				"research.mode":     "parallel-fanout",
			},
		},
	}
	paseoCacheMu.Unlock()
	defer func() {
		paseoCacheMu.Lock()
		paseoCacheAgents = prev
		paseoCacheMu.Unlock()
	}()

	got := readPaseoLiveSessions()
	if len(got) != 1 {
		t.Fatalf("expected 1 session, got %d", len(got))
	}
	if !reflect.DeepEqual(got[0].Campaigns, []string{"acl2027-vlm-shortcut-20261205"}) {
		t.Fatalf("unexpected campaigns: %v", got[0].Campaigns)
	}
	if got[0].ResearchMode != "parallel-fanout" {
		t.Fatalf("unexpected research_mode: %q", got[0].ResearchMode)
	}
}

func TestReadCampaignLifecycleStates(t *testing.T) {
	dir := t.TempDir()
	portfolioDir := filepath.Join(dir, "_idea_portfolio")
	if err := os.MkdirAll(portfolioDir, 0o755); err != nil {
		t.Fatal(err)
	}
	content := `{"campaigns":{"photonics-qbic-rcwa-20261205":{"state":"PAUSED"},"wam-cotrain-emergence-20261206":{"state":"PILOT"}}}`
	if err := os.WriteFile(filepath.Join(portfolioDir, "lifecycle_state.json"), []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
	lc := readCampaignLifecycleStates(dir)
	if isCampaignRunnable("photonics-qbic-rcwa-20261205", lc) {
		t.Fatal("expected PAUSED campaign not runnable")
	}
	if !isCampaignRunnable("wam-cotrain-emergence-20261206", lc) {
		t.Fatal("expected PILOT campaign runnable")
	}
	if !isCampaignRunnable("acl2027-vlm-shortcut-20261205", lc) {
		t.Fatal("expected unregistered campaign default runnable")
	}
}

func TestReadLiveCompetitionsAndEngineeringProjects(t *testing.T) {
	cRoot := t.TempDir()
	cmpDir := filepath.Join(cRoot, "ecm2027-competition-20261205")
	if err := os.MkdirAll(cmpDir, 0o755); err != nil {
		t.Fatal(err)
	}
	stateJSON := `{
		"title": "ECM2027 挑战赛",
		"metric_name": "official_13_rate",
		"secondary_metric": "true_physical_13_rate",
		"primary_split": "official",
		"higher_is_better": true,
		"baseline_score": 0.1,
		"best_score": 0.3,
		"best_secondary_score": 0.0,
		"best_attempt": "v33b",
		"target_score": 0.85,
		"deadline": "2026-12-30 12:00 UTC+8",
		"official_e2e_verified": true,
		"routes": {
			"r1": {"route_id": "r1", "status": "ACTIVE", "paradigm": "vis", "gpu_quota": 2},
			"r0": {"route_id": "r0", "status": "PLATEAU", "paradigm": "bc", "gpu_quota": 0}
		},
		"attempts": [
			{"name": "v33b", "route": "r0", "stage": "full", "eval_split": "official", "score": 0.3, "secondary_score": 0.0, "is_sota": true, "breakdown": {"P06": 0.2}},
			{"name": "wd1", "route": "r0", "stage": "full", "eval_split": "wide_dr", "score": 0.2, "is_sota": false},
			{"name": "p1", "route": "r1", "stage": "probe", "eval_split": "official", "score": 0.0, "is_sota": false}
		],
		"updated_at": "2026-12-07 01:00:00 UTC+8"
	}`
	if err := os.WriteFile(filepath.Join(cmpDir, "compete_state.json"), []byte(stateJSON), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cmpDir, "watchdog_jobs.json"), []byte(`{"jobs":[{"arm_id":"a1","host":"4090-12","pid":123,"gpu_index":1,"route":"r1"}]}`), 0o644); err != nil {
		t.Fatal(err)
	}
	comps := readLiveCompetitions(cRoot)
	if len(comps) != 1 {
		t.Fatalf("expected 1 competition, got %d", len(comps))
	}
	if comps[0].FullAttemptsCount != 1 || comps[0].StaleStreak != 0 || len(comps[0].WatchdogJobs) != 1 {
		t.Fatalf("unexpected competition stats: %+v", comps[0])
	}
	if len(comps[0].TopBottlenecks) != 1 || comps[0].TopBottlenecks[0].Item != "P06" {
		t.Fatalf("unexpected bottlenecks: %+v", comps[0].TopBottlenecks)
	}

	// Engineering roadmap + worktree dedup test
	wsRoot := t.TempDir()
	mainRepo := filepath.Join(wsRoot, "Any2Sim")
	wtRepo := filepath.Join(wsRoot, "Any2Sim-wt-track-a")
	if err := os.MkdirAll(filepath.Join(mainRepo, ".git"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(mainRepo, "docs"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(wtRepo, "docs"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wtRepo, ".git"), []byte("gitdir: ../Any2Sim/.git/worktrees/a\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	roadmap := `repo: https://github.com/Roboparty/Any2Sim
updated_at_cst: "2026-12-06 20:56:00+08:00"
north_star: >
  Deliver photoreal Any2Sim factory.
tracks:
  - id: Track-A
    name: "照片级 NuRec"
    priority: P0
    status: IN_PROGRESS
    branch: feat/track-a
    worktree: ` + wtRepo + `
milestones:
  - id: M0
    title: "底座骨架"
    status: DONE
    completed_commit: 54be003
`
	if err := os.WriteFile(filepath.Join(mainRepo, "docs", "core_roadmap.yaml"), []byte(roadmap), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wtRepo, "docs", "core_roadmap.yaml"), []byte(roadmap), 0o644); err != nil {
		t.Fatal(err)
	}
	engs := readLiveEngineeringProjects(
		wsRoot,
		[]liveAISession{{ID: "p1", Source: "paseo", Title: "Any2Sim Track-A 续跑", Status: "running", Cwd: wtRepo}},
		[]liveGPUJob{{ID: "g1", Status: "running", Server: "4090-14", GPUIndices: "2", Session: "any2sim-track-a", Job: "nurec"}},
		[]liveAutoSchedule{{ID: "f4fb8532", Name: "Any2Sim Track-A 并行续跑", Kind: "engineering", Status: "active"}},
	)
	if len(engs) != 1 {
		t.Fatalf("expected 1 deduplicated engineering project, got %d", len(engs))
	}
	if len(engs[0].Tracks) != 1 || engs[0].Tracks[0].RunningSession != 1 || engs[0].Tracks[0].GPUJobCount != 1 {
		t.Fatalf("unexpected engineering track bindings: %+v", engs[0].Tracks)
	}
	if len(engs[0].Milestones) != 1 || engs[0].Milestones[0].Status != "DONE" {
		t.Fatalf("unexpected milestones: %+v", engs[0].Milestones)
	}
	if !engs[0].Autonomous {
		t.Fatalf("expected roadmap project to default autonomous=true")
	}

	// Verify active milestones (M3.5 / M4B) are promoted into live tracks and match Paseo sessions
	roadmapM4 := `repo: https://github.com/Roboparty/Any2Sim
updated_at_cst: "2026-12-07 20:57:00+08:00"
parallel_tracks:
  - id: Track-A
    name: "照片级 NuRec"
    status: DONE
milestones:
  - id: M3.5
    title: "动作拟人化"
    status: IN_PROGRESS
    priority: P0
    branch: feat/m35-motion-anthropomorphism
  - id: M4B-EmbodiVerse
    title: "EmbodiVerse 集成"
    status: IN_PROGRESS
    priority: P0
    parallel_group: M4-Parallel
    branch: feat/m4b-embodiverse
`
	if err := os.WriteFile(filepath.Join(mainRepo, "docs", "core_roadmap.yaml"), []byte(roadmapM4), 0o644); err != nil {
		t.Fatal(err)
	}
	engsM4 := readLiveEngineeringProjects(
		wsRoot,
		[]liveAISession{
			{ID: "s-m35", Source: "paseo", Title: "Any2Sim M3.5 执行 Worker", Status: "running", Cwd: mainRepo},
			{ID: "s-m4b", Source: "paseo", Title: "Any2Sim M4B-EmbodiVerse 执行 Worker", Status: "running", Cwd: "/home/drover/.paseo/worktrees/xyz/m4b-embodiverse"},
		},
		[]liveGPUJob{{ID: "g-m4b", Status: "running", Server: "4090-14", GPUIndices: "1", Session: "any2sim-m4b", Job: "eval"}},
		nil,
	)
	if len(engsM4) != 1 || engsM4[0].ActiveTracks != 2 || engsM4[0].RunningAgents != 2 || engsM4[0].ActiveGPUJobs != 1 {
		t.Fatalf("expected 2 active milestone tracks + 2 running sessions + 1 GPU, got %+v", engsM4[0])
	}

	// Verify milestone-only engineering project (Cléo) promotes IN_PROGRESS & DONE milestones and matches accented title + GPU lease
	cleoRepo := filepath.Join(wsRoot, "cleo-robot-dev-repro")
	if err := os.MkdirAll(filepath.Join(cleoRepo, ".git"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(cleoRepo, "docs"), 0o755); err != nil {
		t.Fatal(err)
	}
	cleoRoadmap := `project: cleo-robot-dev-repro
updated_at: "2026-12-08T02:25:00+08:00"
remote_workdir: "5090-13:/data/rhg-wqz/cleo_repro"
milestones:
  - id: M0_infra_and_baseline_lock
    title: "物理基座修通"
    status: DONE
  - id: M1_teachers_and_robot_use_baseline
    title: "教师数据工厂"
    status: DONE
  - id: M2_system1_and_dual_loop_v0_v6
    title: "System 1 双路线策略"
    status: IN_PROGRESS
  - id: M3_thin_plugins_and_async_runtime
    title: "异步双频调度"
    status: PENDING
`
	if err := os.WriteFile(filepath.Join(cleoRepo, "docs", "core_roadmap.yaml"), []byte(cleoRoadmap), 0o644); err != nil {
		t.Fatal(err)
	}
	engsAll := readLiveEngineeringProjects(
		wsRoot,
		[]liveAISession{
			{
				ID:     "p-cleo",
				Source: "paseo",
				Title:  "Cléo 路线 C 复现与 B2 探针主线 Worker (Contabo)",
				Status: "running",
				Cwd:    "/home/drover/embodied",
				Route:  "cleo-route-c",
				Labels: map[string]string{"line": "cleo-route-c", "strategy": "route-c-then-research-b2"},
			},
			{
				ID:     "p-m4c-remote",
				Source: "paseo",
				Title:  "M4C WiLoR 手部米制约束",
				Status: "running",
				Cwd:    "/home/wqz/paseo-work/m4c-background-431aff0/hand-tree",
				Host:   "5090D-1",
			},
		},
		[]liveGPUJob{
			{
				ID:         "lease-m2-dual-loop-b887613c-g0",
				Status:     "running",
				Server:     "Pro6000D-2",
				GPUIndices: "0",
				Job:        "m2-dual-loop",
				Session:    "cleo-robot-dev-repro",
			},
		},
		nil,
	)
	var cleoProj *liveEngineeringProject
	for i := range engsAll {
		if engsAll[i].Slug == "cleo-robot-dev-repro" {
			cleoProj = &engsAll[i]
			break
		}
	}
	if cleoProj == nil {
		t.Fatalf("expected cleo-robot-dev-repro engineering project, got %+v", engsAll)
	}
	if cleoProj.ActiveTracks != 1 || len(cleoProj.Tracks) != 3 || cleoProj.RunningAgents != 1 || cleoProj.ActiveGPUJobs != 1 {
		t.Fatalf("unexpected cleo stats: active=%d total=%d agents=%d gpu=%d tracks=%+v",
			cleoProj.ActiveTracks, len(cleoProj.Tracks), cleoProj.RunningAgents, cleoProj.ActiveGPUJobs, cleoProj.Tracks)
	}
	if cleoProj.Tracks[0].ID != "M2_system1_and_dual_loop_v0_v6" || cleoProj.Tracks[0].RunningSession != 1 || cleoProj.Tracks[0].GPUJobCount != 1 {
		t.Fatalf("expected M2 active track with 1 session + 1 GPU, got %+v", cleoProj.Tracks[0])
	}
}

func TestReadPaseoLiveSessionsFleetRouteAndHost(t *testing.T) {
	paseoFleetMu.Lock()
	prev := paseoFleetAgents
	paseoFleetAgents = []any{
		map[string]any{
			"id":        "r4-route-1",
			"name":      "VLA R4 clock_commit",
			"provider":  "codex/gpt-6.2-astra",
			"status":    "running",
			"cwd":       "/data/wqz/paseo-work/vla-compression-safety-law-20261207/routes/clock_commit",
			"updatedAt": "2026-12-07T18:28:05Z",
			"_host":     "4090-48-1",
			"labels": map[string]any{
				"research.campaign": "vla-compression-safety-law-20261207",
				"research.route":    "clock_commit",
				"research.mode":     "route-race",
			},
		},
	}
	paseoFleetMu.Unlock()
	defer func() {
		paseoFleetMu.Lock()
		paseoFleetAgents = prev
		paseoFleetMu.Unlock()
	}()

	got := readPaseoLiveSessions()
	if len(got) != 1 {
		t.Fatalf("expected 1 fleet session, got %d", len(got))
	}
	if got[0].Route != "clock_commit" || got[0].Host != "4090-48-1" || got[0].ResearchMode != "route-race" {
		t.Fatalf("unexpected fleet session metadata: %+v", got[0])
	}
}

func TestDeduplicateGPUJobs(t *testing.T) {
	leases := []liveGPUJob{
		{ID: "lease-1", Status: "running", Server: "5090D-1", GPUIndices: "1", Job: "trace", Session: "modality-shortcut-theory-20261205"},
	}
	fileJobs := []liveGPUJob{
		{ID: "file-dup", Status: "running", Server: "5090D-1", GPUIndices: "1", Job: "modality-shortcut-theory-20261205", Session: "modality-shortcut-theory-20261205"},
		{ID: "file-empty-dup", Status: "running", Server: "5090D-1", GPUIndices: "", Job: "modality-shortcut-theory-20261205", Session: "modality-shortcut-theory-20261205"},
		{ID: "file-unique", Status: "running", Server: "4090-4", GPUIndices: "0", Job: "vla", Session: "vla-compression-safety-law-20261207"},
		{ID: "file-unique-empty", Status: "running", Server: "4090-4", GPUIndices: "", Job: "vla", Session: "vla-compression-safety-law-20261207"},
	}
	got := deduplicateGPUJobs(leases, fileJobs, nil)
	if len(got) != 2 {
		t.Fatalf("expected 2 deduplicated GPU jobs, got %d: %+v", len(got), got)
	}
}
