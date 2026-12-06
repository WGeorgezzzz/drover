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
