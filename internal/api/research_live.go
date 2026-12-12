package api

import (
	"database/sql"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

var (
	researchLiveMu    sync.Mutex
	researchLiveCache Row
	researchLiveAt    time.Time
)

type liveGPUJob struct {
	ID         string   `json:"id"`
	Status     string   `json:"status"`
	Server     string   `json:"server"`
	GPUIndices string   `json:"gpu_indices"`
	Job        string   `json:"job"`
	Session    string   `json:"session"`
	Campaigns  []string `json:"campaigns,omitempty"`
	StartedAt  string   `json:"started_at"`
	UpdatedAt  string   `json:"updated_at"`
}

type liveAISession struct {
	ID           string            `json:"id"`
	Source       string            `json:"source"` // ark | paseo | codex | claude | agy
	Title        string            `json:"title"`
	Provider     string            `json:"provider"`
	Model        string            `json:"model"`
	Status       string            `json:"status"` // running | active | idle
	Cwd          string            `json:"cwd"`
	UpdatedAt    string            `json:"updated_at"`
	GPUJobs      []liveGPUJob      `json:"gpu_jobs,omitempty"`
	Campaigns    []string          `json:"campaigns,omitempty"`
	ResearchMode string            `json:"research_mode,omitempty"`
	Route        string            `json:"route,omitempty"`
	Host         string            `json:"host,omitempty"`
	Labels       map[string]string `json:"labels,omitempty"`
	Detail       string            `json:"detail,omitempty"`
}

type dynamicAnchor struct {
	Kind      string   `json:"kind"` // topic | auto_research
	UID       string   `json:"uid"`
	Title     string   `json:"title"`
	Status    string   `json:"status"`
	Priority  string   `json:"priority"`
	UpdatedAt string   `json:"updated_at"`
	Tags      []string `json:"tags,omitempty"`
}

type liveAutoSchedule struct {
	ID         string   `json:"id"`
	Name       string   `json:"name"`
	Kind       string   `json:"kind,omitempty"` // research | engineering | competition
	PromptHint string   `json:"prompt_hint,omitempty"`
	Campaigns  []string `json:"campaigns,omitempty"`
	IsFanout   bool     `json:"is_fanout,omitempty"`
	Status     string   `json:"status"`
	UpdatedAt  string   `json:"updated_at"`
	NextRunAt  string   `json:"next_run_at,omitempty"`
	LastRunAt  string   `json:"last_run_at,omitempty"`
}

type campaignMeta struct {
	Slug            string `json:"slug"`
	Title           string `json:"title,omitempty"`
	Summary         string `json:"summary,omitempty"`
	LatestProgress  string `json:"latest_progress,omitempty"`
	LatestHeading   string `json:"latest_heading,omitempty"`
	UpdatedAtCST    string `json:"updated_at_cst,omitempty"`
	PilotRoundsDone int    `json:"pilot_rounds_done,omitempty"`
	PilotRoundsMax  int    `json:"pilot_rounds_max,omitempty"`
	DirectionID     string `json:"direction_id,omitempty"`
	DirectionTitle  string `json:"direction_title,omitempty"`
	Domain          string `json:"domain,omitempty"`
	ProjectKind     string `json:"project_kind,omitempty"` // research | engineering | competition
	LifecycleState  string `json:"lifecycle_state,omitempty"`
	Stage           string `json:"stage,omitempty"`
	InV3Focus       bool   `json:"in_v3_focus,omitempty"`
	hasCampaignCfg  bool
}

func (s *Server) researchLiveRoutes() {
	s.route("GET "+prefix+"/research/live", func(r *http.Request, b Row) (any, error) {
		forceRefresh := r.URL.Query().Get("refresh") == "1"
		ensurePaseoFleetFreshAsync(forceRefresh)
		researchLiveMu.Lock()
		if !forceRefresh && researchLiveCache != nil && time.Since(researchLiveAt) < 5*time.Minute {
			cached := researchLiveCache
			researchLiveMu.Unlock()
			return cached, nil
		}
		researchLiveMu.Unlock()

		campaignsDir := researchCampaignsDir()
		lcStates := readCampaignLifecycleStates(campaignsDir)
		campaignMetaMap := readCampaignMetadataMap(campaignsDir, lcStates)
		knownSlugs := make([]string, 0, len(campaignMetaMap))
		for k := range campaignMetaMap {
			knownSlugs = append(knownSlugs, k)
		}
		sort.Strings(knownSlugs)

		leaseJobs := readRSIGPUJobs()
		fileJobs := readLiveGPUJobsFile()
		colabJobs := s.readColabGPUJobs()
		jobs := deduplicateGPUJobs(leaseJobs, fileJobs, colabJobs)
		jobsBySession := map[string][]liveGPUJob{}
		runningJobs := []liveGPUJob{}
		for _, j := range jobs {
			j.Campaigns = extractCampaignSlugs(j.Session+" "+j.Job, knownSlugs)
			if j.Session != "" {
				jobsBySession[j.Session] = append(jobsBySession[j.Session], j)
			}
			if j.Status == "running" || j.Status == "queued" {
				runningJobs = append(runningJobs, j)
			}
		}

		sessions := []liveAISession{}
		sessions = append(sessions, readPaseoLiveSessions()...)
		sessions = append(sessions, readLocalCodexSessions(24*time.Hour)...)
		sessions = append(sessions, readLocalClaudeSessions(24*time.Hour)...)
		sessions = append(sessions, readLocalAgySessions(24*time.Hour)...)
		sessions = append(sessions, s.readEdgeLocalAISessions(24*time.Hour)...)
		for i := range sessions {
			extracted := extractCampaignSlugs(sessions[i].Title+" "+sessions[i].Detail+" "+sessions[i].Cwd, knownSlugs)
			sessions[i].Campaigns = mergeUniqueSlugs(sessions[i].Campaigns, extracted)
		}

		// Sort: running first, then active, then newest updated_at
		rank := func(st string) int {
			switch st {
			case "running":
				return 0
			case "active":
				return 1
			default:
				return 2
			}
		}
		sort.SliceStable(sessions, func(i, j int) bool {
			ri, rj := rank(sessions[i].Status), rank(sessions[j].Status)
			if ri != rj {
				return ri < rj
			}
			return sessions[i].UpdatedAt > sessions[j].UpdatedAt
		})

		anchors := readRSICampaignAnchors(campaignsDir, campaignMetaMap)
		autoSchedules := readPaseoAutoResearchSchedules(knownSlugs, campaignMetaMap, lcStates)
		competitions := readLiveCompetitions(campaignsDir)
		engineeringProjects := readLiveEngineeringProjects(workspaceProjectsRoot(), sessions, runningJobs, autoSchedules)
		if s.S != nil && s.S.DB != nil {
			teamEng := readTeamEngineeringProjects(s.S.DB, engineeringProjects)
			engineeringProjects = append(engineeringProjects, teamEng...)
		}

		result := Row{
			"captured_at":          time.Now().UTC().Format(time.RFC3339),
			"sessions":             sessions,
			"running_jobs":         runningJobs,
			"anchors":              anchors,
			"auto_schedules":       autoSchedules,
			"campaign_meta":        campaignMetaMap,
			"competitions":         competitions,
			"engineering_projects": engineeringProjects,
		}
		researchLiveMu.Lock()
		researchLiveCache = result
		researchLiveAt = time.Now()
		researchLiveMu.Unlock()
		return result, nil
	})

	s.route("GET "+prefix+"/research/maps", func(r *http.Request, b Row) (any, error) {
		return Row{"maps": listResearchEvolutionMaps()}, nil
	})
	s.Mux.HandleFunc("GET "+prefix+"/research/maps/{campaign}", s.serveResearchMapHTML)
}

func rsiStateDBPath() string {
	if p := os.Getenv("DROVER_RSI_STATE_DB"); p != "" {
		return p
	}
	return "/opt/drover/research_engine/state.sqlite3"
}

func readRSIGPUJobs() []liveGPUJob {
	dbPath := rsiStateDBPath()
	if _, err := os.Stat(dbPath); err != nil {
		return nil
	}
	conn, err := sql.Open("sqlite", "file:"+filepath.ToSlash(dbPath)+"?mode=ro")
	if err != nil {
		return nil
	}
	defer conn.Close()
	rows, err := conn.Query(`
		SELECT lease_id, status, COALESCE(host,''), CAST(gpu_index AS TEXT), COALESCE(arm_id,''),
		       COALESCE(campaign_id,''), datetime(acquired_at, 'unixepoch'), datetime(acquired_at, 'unixepoch')
		FROM gpu_leases
		WHERE status='active'
		ORDER BY acquired_at DESC
		LIMIT 200
	`)
	if err != nil {
		return nil
	}
	defer rows.Close()
	out := []liveGPUJob{}
	for rows.Next() {
		var j liveGPUJob
		if rows.Scan(&j.ID, &j.Status, &j.Server, &j.GPUIndices, &j.Job, &j.Session, &j.StartedAt, &j.UpdatedAt) == nil {
			j.Status = "running"
			out = append(out, j)
		}
	}
	return out
}

func (s *Server) readColabGPUJobs() []liveGPUJob {
	if s == nil || s.S == nil || s.S.DB == nil {
		return nil
	}
	rows, err := s.S.DB.Query(`SELECT id, name, gpus_json, last_seen_at FROM hosts WHERE gpu_tier='Colab' AND status='online'`)
	if err != nil {
		return nil
	}
	defer rows.Close()
	out := []liveGPUJob{}
	for rows.Next() {
		var hid, name, raw, seen string
		if rows.Scan(&hid, &name, &raw, &seen) != nil {
			continue
		}
		var gpus []struct {
			Index int      `json:"index"`
			Name  string   `json:"name"`
			Jobs  []string `json:"jobs"`
		}
		if json.Unmarshal([]byte(raw), &gpus) != nil {
			continue
		}
		for _, g := range gpus {
			jobLabel := g.Name
			if len(g.Jobs) > 0 && g.Jobs[0] != "" {
				jobLabel = g.Jobs[0] + " (" + g.Name + ")"
			}
			out = append(out, liveGPUJob{
				ID:         "colab-" + hid + "-" + strings.TrimSpace(jobLabel),
				Status:     "running",
				Server:     name,
				GPUIndices: strings.TrimSpace(g.Name),
				Job:        jobLabel,
				Session:    "四线自动科研 colab",
				StartedAt:  seen,
				UpdatedAt:  seen,
			})
		}
	}
	return out
}

func readLiveGPUJobsFile() []liveGPUJob {
	p := os.Getenv("DROVER_LIVE_GPU_JOBS_FILE")
	if p == "" {
		p = "/opt/drover/live_gpu_jobs.json"
	}
	info, err := os.Stat(p)
	if err != nil || time.Since(info.ModTime()) > 2*time.Hour {
		return nil
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return nil
	}
	var payload struct {
		Jobs []liveGPUJob `json:"jobs"`
	}
	if json.Unmarshal(raw, &payload) != nil {
		return nil
	}
	return payload.Jobs
}

func (s *Server) readEdgeLocalAISessions(window time.Duration) []liveAISession {
	if s == nil || s.S == nil || s.S.DB == nil {
		return nil
	}
	cutoff := time.Now().UTC().Add(-window).Format(time.RFC3339)
	rows, err := s.S.DB.Query(`
		SELECT id, COALESCE(channel,''), COALESCE(sender,''), COALESCE(title,''), COALESCE(occurred_at,'')
		FROM inbox_items
		WHERE source='local_ai' AND occurred_at >= ?
		ORDER BY occurred_at DESC
		LIMIT 24
	`, cutoff)
	if err != nil {
		return nil
	}
	defer rows.Close()
	out := []liveAISession{}
	seenTitle := map[string]bool{}
	now := time.Now().UTC()
	for rows.Next() {
		var id, ch, sender, title, occ string
		if rows.Scan(&id, &ch, &sender, &title, &occ) != nil {
			continue
		}
		cleanTitle := compactRunes(title, 64)
		if cleanTitle == "" || seenTitle[cleanTitle] {
			continue
		}
		seenTitle[cleanTitle] = true
		src := "agy"
		prov := "Antigravity"
		low := strings.ToLower(ch + " " + sender)
		if strings.Contains(low, "codex") {
			src = "codex"
			prov = "Codex CLI"
		} else if strings.Contains(low, "claude") {
			src = "claude"
			prov = "Claude Code"
		}
		st := "idle"
		if t, e := time.Parse(time.RFC3339, occ); e == nil {
			age := now.Sub(t)
			if age < 20*time.Minute {
				st = "running"
			} else if age < 3*time.Hour {
				st = "active"
			}
		}
		out = append(out, liveAISession{
			ID:        "edge:" + id,
			Source:    src,
			Title:     cleanTitle,
			Provider:  prov,
			Model:     sender,
			Status:    st,
			Cwd:       ch,
			UpdatedAt: occ,
		})
		if len(out) >= 12 {
			break
		}
	}
	return out
}

func deduplicateGPUJobs(leaseJobs, fileJobs, colabJobs []liveGPUJob) []liveGPUJob {
	out := make([]liveGPUJob, 0, len(leaseJobs)+len(fileJobs)+len(colabJobs))
	seenID := map[string]bool{}
	seenSlot := map[string]bool{}
	seenHostSession := map[string]bool{}

	norm := func(s string) string { return strings.ToLower(strings.TrimSpace(s)) }
	add := func(j liveGPUJob, isFallback bool) {
		if j.ID != "" && seenID[j.ID] {
			return
		}
		srv := norm(j.Server)
		idx := norm(j.GPUIndices)
		sess := norm(j.Session)
		if isFallback && srv != "" {
			if idx != "" {
				if seenSlot[srv+":"+idx] {
					return
				}
			} else if sess != "" && seenHostSession[srv+"|"+sess] {
				// Skip empty-GPU-index aggregate line when a pinned GPU index already exists on the same server+session
				return
			}
		}
		if j.ID != "" {
			seenID[j.ID] = true
		}
		if srv != "" && idx != "" {
			seenSlot[srv+":"+idx] = true
			if sess != "" {
				seenHostSession[srv+"|"+sess] = true
			}
		}
		out = append(out, j)
	}

	for _, j := range leaseJobs {
		add(j, false)
	}
	// Process fileJobs with explicit gpu_indices before empty-index aggregate lines
	for _, j := range fileJobs {
		if strings.TrimSpace(j.GPUIndices) != "" {
			add(j, true)
		}
	}
	for _, j := range fileJobs {
		if strings.TrimSpace(j.GPUIndices) == "" {
			add(j, true)
		}
	}
	for _, j := range colabJobs {
		add(j, false)
	}
	return out
}

func readPaseoLiveSessions() []liveAISession {
	paseoFleetMu.Lock()
	fleetList := paseoFleetAgents
	paseoFleetMu.Unlock()

	var list []any
	if len(fleetList) > 0 {
		list = fleetList
	} else {
		paseoCacheMu.Lock()
		rawAgents := paseoCacheAgents
		paseoCacheMu.Unlock()
		var ok bool
		list, ok = rawAgents.([]any)
		if !ok {
			return nil
		}
	}

	out := []liveAISession{}
	keepLabels := []string{
		"research.campaign",
		"research.route",
		"research.mode",
		"research.tier",
		"research.offload_host",
		"line",
		"strategy",
		"any2sim.milestone",
	}
	for _, item := range list {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		provFull := strVal(m["provider"])
		prov, model := provFull, ""
		if idx := strings.Index(provFull, "/"); idx > 0 {
			prov = provFull[:idx]
			model = provFull[idx+1:]
		}
		st := strVal(m["status"])
		if st == "" {
			st = "idle"
		}
		var campaigns []string
		var researchMode string
		var route string
		host := strings.TrimSpace(strVal(m["_host"]))
		var extractedLabels map[string]string
		if labels, ok := m["labels"].(map[string]any); ok {
			if c := strings.ToLower(strings.TrimSpace(strVal(labels["research.campaign"]))); c != "" {
				campaigns = append(campaigns, c)
			}
			researchMode = strings.ToLower(strings.TrimSpace(strVal(labels["research.mode"])))
			if r := strings.TrimSpace(strVal(labels["research.route"])); r != "" {
				route = r
			} else if r := strings.TrimSpace(strVal(labels["any2sim.milestone"])); r != "" {
				route = r
			} else if r := strings.TrimSpace(strVal(labels["line"])); r != "" {
				route = r
			}
			if h := strings.TrimSpace(strVal(labels["research.offload_host"])); h != "" {
				host = h
			}
			for _, k := range keepLabels {
				if v := strings.TrimSpace(strVal(labels[k])); v != "" {
					if extractedLabels == nil {
						extractedLabels = map[string]string{}
					}
					extractedLabels[k] = v
				}
			}
		}
		updatedAt := strVal(m["updatedAt"])
		if updatedAt == "" {
			updatedAt = time.Now().UTC().Format(time.RFC3339)
		}
		out = append(out, liveAISession{
			ID:           "paseo:" + strVal(m["id"]),
			Source:       "paseo",
			Title:        strVal(m["name"]),
			Provider:     prov,
			Model:        model,
			Status:       st,
			Cwd:          strVal(m["cwd"]),
			UpdatedAt:    updatedAt,
			Campaigns:    campaigns,
			ResearchMode: researchMode,
			Route:        route,
			Host:         host,
			Labels:       extractedLabels,
			Detail:       strVal(m["created"]),
		})
	}
	return out
}

func readLocalCodexSessions(window time.Duration) []liveAISession {
	home, _ := os.UserHomeDir()
	root := filepath.Join(home, ".codex", "sessions")
	cutoff := time.Now().Add(-window)
	type cand struct {
		path  string
		mtime time.Time
	}
	cands := []cand{}
	_ = filepath.WalkDir(root, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(d.Name(), ".jsonl") {
			return nil
		}
		if info, e := d.Info(); e == nil && info.ModTime().After(cutoff) {
			cands = append(cands, cand{p, info.ModTime()})
		}
		return nil
	})
	sort.Slice(cands, func(i, j int) bool { return cands[i].mtime.After(cands[j].mtime) })
	if len(cands) > 12 {
		cands = cands[:12]
	}
	out := []liveAISession{}
	now := time.Now()
	for _, c := range cands {
		title, cwd, model := parseCodexRolloutHead(c.path)
		if title == "" {
			title = filepath.Base(c.path)
		}
		if model == "" {
			model = "gpt-6.2-astra"
		}
		st := "idle"
		if now.Sub(c.mtime) < 5*time.Minute {
			st = "running"
		} else if now.Sub(c.mtime) < 2*time.Hour {
			st = "active"
		}
		out = append(out, liveAISession{
			ID:        "codex:" + filepath.Base(c.path),
			Source:    "codex",
			Title:     title,
			Provider:  "Codex CLI",
			Model:     model,
			Status:    st,
			Cwd:       cwd,
			UpdatedAt: c.mtime.UTC().Format(time.RFC3339),
		})
	}
	return out
}

func parseCodexRolloutHead(path string) (title, cwd, model string) {
	f, err := os.Open(path)
	if err != nil {
		return
	}
	defer f.Close()
	buf := make([]byte, 32768)
	n, _ := f.Read(buf)
	for _, line := range strings.Split(string(buf[:n]), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || !strings.HasPrefix(line, "{") {
			continue
		}
		var obj map[string]any
		if json.Unmarshal([]byte(line), &obj) != nil {
			continue
		}
		if obj["type"] == "session_meta" {
			if p, ok := obj["payload"].(map[string]any); ok {
				if cwd == "" {
					cwd = strVal(p["cwd"])
				}
				if model == "" {
					model = strVal(p["model"])
				}
			}
		}
		if obj["type"] == "turn_context" {
			if p, ok := obj["payload"].(map[string]any); ok && model == "" {
				model = strVal(p["model"])
			}
		}
		if obj["type"] == "event_msg" {
			if p, ok := obj["payload"].(map[string]any); ok && p["type"] == "user_message" && title == "" {
				msg := strings.TrimSpace(strVal(p["message"]))
				if msg != "" && !strings.HasPrefix(msg, "<") {
					title = compactRunes(msg, 64)
				}
			}
		}
		if title != "" && cwd != "" && model != "" {
			break
		}
	}
	return
}

func readLocalClaudeSessions(window time.Duration) []liveAISession {
	home, _ := os.UserHomeDir()
	root := filepath.Join(home, ".claude", "projects")
	cutoff := time.Now().Add(-window)
	type cand struct {
		path    string
		project string
		mtime   time.Time
	}
	cands := []cand{}
	_ = filepath.WalkDir(root, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(d.Name(), ".jsonl") {
			return nil
		}
		if info, e := d.Info(); e == nil && info.ModTime().After(cutoff) {
			cands = append(cands, cand{p, filepath.Base(filepath.Dir(p)), info.ModTime()})
		}
		return nil
	})
	sort.Slice(cands, func(i, j int) bool { return cands[i].mtime.After(cands[j].mtime) })
	if len(cands) > 8 {
		cands = cands[:8]
	}
	out := []liveAISession{}
	now := time.Now()
	for _, c := range cands {
		st := "idle"
		if now.Sub(c.mtime) < 5*time.Minute {
			st = "running"
		} else if now.Sub(c.mtime) < 2*time.Hour {
			st = "active"
		}
		out = append(out, liveAISession{
			ID:        "claude:" + filepath.Base(c.path),
			Source:    "claude",
			Title:     "Claude 会话 · " + strings.ReplaceAll(c.project, "-", "/"),
			Provider:  "Claude Code",
			Model:     "claude-opus",
			Status:    st,
			Cwd:       c.project,
			UpdatedAt: c.mtime.UTC().Format(time.RFC3339),
		})
	}
	return out
}

func readLocalAgySessions(window time.Duration) []liveAISession {
	home, _ := os.UserHomeDir()
	root := filepath.Join(home, ".gemini", "antigravity", "brain")
	entries, err := os.ReadDir(root)
	if err != nil {
		return nil
	}
	cutoff := time.Now().Add(-window)
	type cand struct {
		id    string
		dir   string
		mtime time.Time
	}
	cands := []cand{}
	for _, ent := range entries {
		if !ent.IsDir() {
			continue
		}
		dir := filepath.Join(root, ent.Name())
		mt := fileMtime(filepath.Join(dir, ".system_generated", "logs", "transcript.jsonl"))
		if mt.IsZero() {
			if info, e := ent.Info(); e == nil {
				mt = info.ModTime()
			}
		}
		if mt.After(cutoff) {
			cands = append(cands, cand{ent.Name(), dir, mt})
		}
	}
	sort.Slice(cands, func(i, j int) bool { return cands[i].mtime.After(cands[j].mtime) })
	if len(cands) > 8 {
		cands = cands[:8]
	}
	out := []liveAISession{}
	now := time.Now()
	for _, c := range cands {
		title := readAgyBrainTitle(c.dir)
		if title == "" {
			title = "Antigravity 会话 · " + c.id[:min(8, len(c.id))]
		}
		st := "idle"
		if now.Sub(c.mtime) < 5*time.Minute {
			st = "running"
		} else if now.Sub(c.mtime) < 2*time.Hour {
			st = "active"
		}
		out = append(out, liveAISession{
			ID:        "agy:" + c.id,
			Source:    "agy",
			Title:     title,
			Provider:  "Antigravity",
			Model:     "gemini-4-neon",
			Status:    st,
			UpdatedAt: c.mtime.UTC().Format(time.RFC3339),
		})
	}
	return out
}

func readAgyBrainTitle(dir string) string {
	for _, name := range []string{"task.md", "implementation_plan.md"} {
		raw, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(raw), "\n") {
			t := strings.TrimSpace(strings.TrimLeft(line, "#*- "))
			if t != "" {
				return compactRunes(t, 60)
			}
		}
	}
	return ""
}

var campaignSlugRe = regexp.MustCompile(`(?i)\b([a-z][a-z0-9_-]{2,}-202\d{4,5})\b`)

func extractCampaignSlugs(text string, knownSlugs []string) []string {
	low := strings.ToLower(text)
	if strings.TrimSpace(low) == "" {
		return nil
	}
	seen := map[string]bool{}
	out := []string{}
	add := func(s string) {
		k := strings.ToLower(strings.TrimSpace(s))
		if k == "" || seen[k] {
			return
		}
		seen[k] = true
		out = append(out, k)
	}
	for _, slug := range knownSlugs {
		if len(slug) >= 4 && strings.Contains(low, slug) {
			add(slug)
		}
	}
	for _, m := range campaignSlugRe.FindAllStringSubmatch(low, -1) {
		if len(m) > 1 {
			add(m[1])
		}
	}
	return out
}

func parseSimpleYAMLField(text string, keys ...string) string {
	for _, ln := range strings.Split(text, "\n") {
		trim := strings.TrimSpace(ln)
		if trim == "" || strings.HasPrefix(trim, "#") {
			continue
		}
		for _, k := range keys {
			prefix := k + ":"
			if strings.HasPrefix(trim, prefix) {
				val := strings.TrimSpace(strings.TrimPrefix(trim, prefix))
				if val == ">" || val == "|" || val == "" {
					continue
				}
				val = strings.Trim(val, `"'`)
				if val != "" {
					return val
				}
			}
		}
	}
	return ""
}

func researchCampaignsDir() string {
	if dir := os.Getenv("DROVER_CAMPAIGNS_DIR"); dir != "" {
		return dir
	}
	return "/home/drover/embodied/docs/research_campaigns"
}

func readCampaignLifecycleStates(campaignsDir string) map[string]string {
	out := map[string]string{}
	p := filepath.Join(campaignsDir, "_idea_portfolio", "lifecycle_state.json")
	raw, err := os.ReadFile(p)
	if err != nil {
		return out
	}
	var payload struct {
		Campaigns map[string]struct {
			State          string `json:"state"`
			LifecycleState string `json:"lifecycle_state"`
		} `json:"campaigns"`
	}
	if json.Unmarshal(raw, &payload) != nil {
		return out
	}
	for k, v := range payload.Campaigns {
		slug := strings.ToLower(strings.TrimSpace(k))
		if slug == "" {
			continue
		}
		st := strings.ToUpper(strings.TrimSpace(v.State))
		if st == "" {
			st = strings.ToUpper(strings.TrimSpace(v.LifecycleState))
		}
		if st != "" {
			out[slug] = st
		}
	}
	return out
}

func isCampaignRunnable(slug string, lcStates map[string]string) bool {
	k := strings.ToLower(strings.TrimSpace(slug))
	if k == "" {
		return false
	}
	st, ok := lcStates[k]
	if !ok || st == "" {
		return true
	}
	return st == "ACTIVE" || st == "PILOT"
}

func mergeUniqueSlugs(lists ...[]string) []string {
	seen := map[string]bool{}
	out := []string{}
	for _, list := range lists {
		for _, raw := range list {
			k := strings.ToLower(strings.TrimSpace(raw))
			if k == "" || seen[k] {
				continue
			}
			seen[k] = true
			out = append(out, k)
		}
	}
	return out
}

func filterRunnableSlugs(slugs []string, lcStates map[string]string) []string {
	out := []string{}
	seen := map[string]bool{}
	for _, raw := range slugs {
		k := strings.ToLower(strings.TrimSpace(raw))
		if k == "" || seen[k] || !isCampaignRunnable(k, lcStates) {
			continue
		}
		seen[k] = true
		out = append(out, k)
	}
	return out
}

var (
	fanoutGroupRe     = regexp.MustCompile(`(?i)\bfanout\b[^\n]*--group(?:=|\s+)([a-z0-9_-]+)`)
	fanoutCampaignsRe = regexp.MustCompile(`(?i)\bfanout\b[^\n]*--campaigns(?:=|\s+)([a-z0-9_,.-]+)`)
	fanoutPilotsRe    = regexp.MustCompile(`(?i)\bfanout\b[^\n]*--include-pilots\b`)
)

var presetFanoutGroups = map[string][]string{
	"acl": {
		"acl2027-research-memory-graph-20261205",
		"acl2027-vlm-shortcut-20261205",
		"acl2027-tts-homogenization-20261205",
		"acl2027-agent-homogenization-20261205",
		"acl2027-skill-contract-agent-20261205",
	},
	"photonics": {
		"photonics-nonlocal-diff-20261205",
		"photonics-topo-singularity-20261205",
		"photonics-qbic-rcwa-20261205",
	},
	"tri": {
		"phys-graph-jepa-20261205",
		"modality-shortcut-theory-20261205",
		"wm-jacobian-align-20261205",
	},
}

func expandFanoutScheduleCampaigns(prompt string, knownSlugs []string, metaMap map[string]campaignMeta, lcStates map[string]string) ([]string, bool) {
	gm := fanoutGroupRe.FindStringSubmatch(prompt)
	cm := fanoutCampaignsRe.FindStringSubmatch(prompt)
	hasPilots := fanoutPilotsRe.MatchString(prompt)
	if len(gm) == 0 && len(cm) == 0 && !hasPilots {
		return nil, false
	}

	cands := []string{}
	if len(cm) > 1 {
		for _, part := range strings.Split(cm[1], ",") {
			if s := strings.ToLower(strings.TrimSpace(part)); s != "" {
				cands = append(cands, s)
			}
		}
	}
	if len(gm) > 1 {
		g := strings.ToLower(strings.TrimSpace(gm[1]))
		if preset, ok := presetFanoutGroups[g]; ok {
			cands = append(cands, preset...)
		}
		for _, slug := range knownSlugs {
			meta, hasMeta := metaMap[slug]
			if !hasMeta || !meta.hasCampaignCfg {
				continue
			}
			switch g {
			case "acl":
				if strings.HasPrefix(slug, "acl2027-") || strings.HasPrefix(slug, "acl-") {
					cands = append(cands, slug)
				}
			case "photonics":
				if strings.HasPrefix(slug, "photonics-") {
					cands = append(cands, slug)
				}
			case "all-active":
				cands = append(cands, slug)
			}
		}
	}
	if hasPilots {
		pilotSlugs := make([]string, 0)
		for slug, st := range lcStates {
			if st == "PILOT" {
				pilotSlugs = append(pilotSlugs, slug)
			}
		}
		sort.Strings(pilotSlugs)
		cands = append(cands, pilotSlugs...)
	}
	return filterRunnableSlugs(cands, lcStates), true
}

type lifecycleDetailEntry struct {
	State             string `json:"state"`
	ReasonZh          string `json:"reason_zh"`
	EvidenceSummaryZh string `json:"evidence_summary_zh"`
	PilotRoundsDone   int    `json:"pilot_rounds_done"`
	PilotRoundsMax    int    `json:"pilot_rounds_max"`
	UpdatedAtCST      string `json:"updated_at_cst"`
}

func readCampaignLifecycleDetails(dir string) map[string]lifecycleDetailEntry {
	if dir == "" {
		dir = researchCampaignsDir()
	}
	raw, err := os.ReadFile(filepath.Join(dir, "_idea_portfolio", "lifecycle_state.json"))
	if err != nil {
		return nil
	}
	var payload struct {
		Campaigns map[string]lifecycleDetailEntry `json:"campaigns"`
	}
	if json.Unmarshal(raw, &payload) != nil || len(payload.Campaigns) == 0 {
		return nil
	}
	out := make(map[string]lifecycleDetailEntry, len(payload.Campaigns))
	for k, v := range payload.Campaigns {
		out[strings.ToLower(strings.TrimSpace(k))] = v
	}
	return out
}

func readV3FocusCampaigns(dir string) map[string]bool {
	out := map[string]bool{}
	if dir == "" {
		dir = researchCampaignsDir()
	}
	raw, err := os.ReadFile(filepath.Join(dir, "_v3", "v3_focus.json"))
	if err != nil {
		return out
	}
	var payload struct {
		Campaigns []string `json:"campaigns"`
	}
	if json.Unmarshal(raw, &payload) != nil {
		return out
	}
	for _, c := range payload.Campaigns {
		k := strings.ToLower(strings.TrimSpace(c))
		if k != "" {
			out[k] = true
		}
	}
	return out
}

func mapYAMLStatusToLifecycle(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	switch {
	case s == "" :
		return ""
	case s == "active" || s == "running" || s == "explore" || s == "needs_pivot" || s == "pivot" || s == "audit" || strings.HasPrefix(s, "paper_"):
		return "ACTIVE"
	case s == "pilot":
		return "PILOT"
	case s == "paused":
		return "PAUSED"
	case s == "completed" || s == "done" || s == "merged":
		return "COMPLETED"
	case s == "demoted_infra" || s == "downgraded_base":
		return "DEMOTED_INFRA"
	case s == "stopped" || s == "terminated" || s == "terminated_falsified" || s == "dropped":
		return "TERMINATED_FALSIFIED"
	default:
		return ""
	}
}

func readCampaignMetadataMap(dir string, lcStates map[string]string) map[string]campaignMeta {
	if dir == "" {
		dir = researchCampaignsDir()
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	lcDetails := readCampaignLifecycleDetails(dir)
	v3Focus := readV3FocusCampaigns(dir)
	cstLoc := time.FixedZone("CST", 8*3600)
	out := map[string]campaignMeta{}
	for _, ent := range entries {
		if !ent.IsDir() || strings.HasPrefix(ent.Name(), ".") || strings.HasPrefix(ent.Name(), "_") || strings.HasPrefix(strings.ToLower(ent.Name()), "overleaf_") {
			continue
		}
		slug := strings.ToLower(ent.Name())
		cdir := filepath.Join(dir, ent.Name())
		meta := campaignMeta{Slug: slug, ProjectKind: "research", InV3Focus: v3Focus[slug]}
		if st, ok := lcStates[slug]; ok && st != "" {
			meta.LifecycleState = st
		}

		if _, err := os.Stat(filepath.Join(cdir, "compete_state.json")); err == nil {
			meta.ProjectKind = "competition"
			meta.Domain = "比赛冲榜"
		}
		if raw, err := os.ReadFile(filepath.Join(cdir, "campaign.yaml")); err == nil {
			s := string(raw)
			meta.hasCampaignCfg = true
			meta.Title = compactRunes(parseSimpleYAMLField(s, "title"), 60)
			meta.Summary = compactRunes(parseSimpleYAMLField(s, "summary", "dataset_task"), 140)
			meta.DirectionID = parseSimpleYAMLField(s, "direction_id", "direction")
			meta.DirectionTitle = compactRunes(parseSimpleYAMLField(s, "direction_title"), 48)
			meta.Stage = strings.ToLower(strings.TrimSpace(parseSimpleYAMLField(s, "stage")))
			if yamlLC := mapYAMLStatusToLifecycle(parseSimpleYAMLField(s, "status")); yamlLC != "" {
				// v3 campaign.yaml status is authoritative over legacy lifecycle_state.json
				meta.LifecycleState = yamlLC
			}
			if dom := compactRunes(parseSimpleYAMLField(s, "domain"), 24); dom != "" {
				meta.Domain = dom
			}
			if meta.Domain == "" {
				meta.Domain = "前沿研究"
			}
		} else if raw, err := os.ReadFile(filepath.Join(cdir, "infra_contract.yaml")); err == nil {
			s := string(raw)
			meta.ProjectKind = "engineering"
			meta.Title = compactRunes(parseSimpleYAMLField(s, "title"), 60)
			meta.Summary = compactRunes(parseSimpleYAMLField(s, "summary", "goal"), 140)
			meta.DirectionID = parseSimpleYAMLField(s, "direction_id", "direction")
			meta.DirectionTitle = compactRunes(parseSimpleYAMLField(s, "direction_title"), 48)
			meta.Domain = compactRunes(parseSimpleYAMLField(s, "domain"), 24)
			if meta.Domain == "" {
				meta.Domain = "工程系统"
			}
		}
		if meta.InV3Focus && (meta.LifecycleState == "" || meta.LifecycleState == "TERMINATED_FALSIFIED" || meta.LifecycleState == "PAUSED") {
			meta.LifecycleState = "ACTIVE"
		}
		if strings.HasPrefix(slug, "any2sim") {
			meta.ProjectKind = "engineering"
			if meta.Domain == "" || meta.Domain == "前沿研究" {
				meta.Domain = "工程交付"
			}
		}

		// Enrich with real-time per-round progress from status_card.json & lifecycle_state.json
		if raw, err := os.ReadFile(filepath.Join(cdir, "status_card.json")); err == nil {
			var card struct {
				TitleZh              string `json:"title_zh"`
				LifecycleState       string `json:"lifecycle_state"`
				LifecycleReasonZh    string `json:"lifecycle_reason_zh"`
				SummaryZh            string `json:"summary_zh"`
				LatestSectionHeading string `json:"latest_section_heading"`
				UpdatedAtCST         string `json:"updated_at_cst"`
			}
			if json.Unmarshal(raw, &card) == nil {
				if meta.LifecycleState == "" && strings.TrimSpace(card.LifecycleState) != "" {
					meta.LifecycleState = strings.ToUpper(strings.TrimSpace(card.LifecycleState))
				}
				if meta.Title == "" && strings.TrimSpace(card.TitleZh) != "" {
					meta.Title = compactRunes(strings.TrimSpace(card.TitleZh), 60)
				}
				if strings.TrimSpace(card.LatestSectionHeading) != "" {
					meta.LatestHeading = compactRunes(strings.TrimSpace(card.LatestSectionHeading), 90)
				}
				if strings.TrimSpace(card.UpdatedAtCST) != "" {
					meta.UpdatedAtCST = strings.TrimSpace(card.UpdatedAtCST)
				}
				prog := strings.TrimSpace(card.LifecycleReasonZh)
				if prog == "" {
					prog = strings.TrimSpace(card.SummaryZh)
				}
				if prog != "" {
					meta.LatestProgress = compactRunes(prog, 160)
				}
			}
		}
		if det, ok := lcDetails[slug]; ok {
			if meta.LifecycleState == "" && strings.TrimSpace(det.State) != "" {
				meta.LifecycleState = strings.ToUpper(strings.TrimSpace(det.State))
			}
			meta.PilotRoundsDone = det.PilotRoundsDone
			meta.PilotRoundsMax = det.PilotRoundsMax
			if strings.TrimSpace(det.ReasonZh) != "" && (meta.LatestProgress == "" || strings.TrimSpace(det.UpdatedAtCST) > meta.UpdatedAtCST) {
				meta.LatestProgress = compactRunes(strings.TrimSpace(det.ReasonZh), 160)
			}
			if strings.TrimSpace(det.UpdatedAtCST) != "" && strings.TrimSpace(det.UpdatedAtCST) > meta.UpdatedAtCST {
				meta.UpdatedAtCST = strings.TrimSpace(det.UpdatedAtCST)
			}
		}
		// Fallback UpdatedAtCST to newest v3 artifact mtime when legacy status_card.json is absent
		if meta.UpdatedAtCST == "" {
			var newest time.Time
			for _, fn := range []string{"exp_graph.json", "campaign_report.md", "handoff.md", "campaign.yaml"} {
				if mt := fileMtime(filepath.Join(cdir, fn)); mt.After(newest) {
					newest = mt
				}
			}
			if !newest.IsZero() {
				meta.UpdatedAtCST = newest.In(cstLoc).Format("2006-01-02 15:04") + " CST"
			}
		}
		// Prefer fresh per-round progress over stale kickoff summary when available
		if meta.LatestProgress != "" {
			meta.Summary = meta.LatestProgress
		}

		// Fallback to report heading / first body line when yaml has no Chinese title or doesn't exist
		for _, fn := range []string{"campaign_report.md", "infra_report.md", "kickoff_report.md", "research_master_plan.md"} {
			if meta.Title != "" && meta.Summary != "" {
				break
			}
			raw, err := os.ReadFile(filepath.Join(cdir, fn))
			if err != nil {
				continue
			}
			for _, ln := range strings.Split(string(raw), "\n") {
				t := strings.TrimSpace(ln)
				if meta.Title == "" && strings.HasPrefix(t, "# ") {
					h := strings.TrimSpace(strings.TrimPrefix(t, "# "))
					h = strings.TrimLeft(h, "*` ")
					meta.Title = compactRunes(h, 60)
				} else if meta.Summary == "" && t != "" && !strings.HasPrefix(t, "#") && !strings.HasPrefix(t, "---") && !strings.HasPrefix(t, "|") && !strings.HasPrefix(t, "```") && !strings.HasPrefix(t, "!") {
					clean := strings.TrimSpace(strings.NewReplacer("*", "", "`", "", ">", "").Replace(t))
					if len([]rune(clean)) >= 12 {
						meta.Summary = compactRunes(clean, 140)
					}
				}
				if meta.Title != "" && meta.Summary != "" {
					break
				}
			}
		}
		out[slug] = meta
	}
	return out
}

func readPaseoAutoResearchSchedules(knownSlugs []string, metaMap map[string]campaignMeta, lcStates map[string]string) []liveAutoSchedule {
	home, _ := os.UserHomeDir()
	root := filepath.Join(home, ".paseo", "schedules")
	entries, err := os.ReadDir(root)
	if err != nil {
		return nil
	}
	out := []liveAutoSchedule{}
	for _, ent := range entries {
		if ent.IsDir() || !strings.HasSuffix(ent.Name(), ".json") {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(root, ent.Name()))
		if err != nil {
			continue
		}
		var item struct {
			ID        string `json:"id"`
			Name      string `json:"name"`
			Prompt    string `json:"prompt"`
			Status    string `json:"status"`
			UpdatedAt string `json:"updatedAt"`
			NextRunAt string `json:"nextRunAt"`
			LastRunAt string `json:"lastRunAt"`
		}
		if json.Unmarshal(raw, &item) != nil {
			continue
		}
		if strings.ToLower(strings.TrimSpace(item.Status)) != "active" {
			continue
		}
		low := strings.ToLower(item.Name + " " + compactRunes(item.Prompt, 240))
		isCompetition := strings.Contains(item.Name, "比赛") ||
			strings.Contains(item.Name, "冲榜") ||
			strings.Contains(low, "compete-loop") ||
			strings.Contains(low, "ecm2027")
		isEngineering := strings.Contains(item.Name, "自动工程") ||
			strings.Contains(item.Name, "并行续跑") ||
			strings.Contains(item.Name, "路线图总控") ||
			strings.Contains(low, "eng-ship") ||
			strings.Contains(low, "core_roadmap") ||
			strings.Contains(low, "any2sim") ||
			strings.Contains(low, "cleo-robot") ||
			strings.Contains(item.Name, "复现总控")
		isResearch := strings.Contains(item.Name, "自动科研") ||
			strings.Contains(item.Name, "自动研究") ||
			strings.Contains(item.Name, "永动闭环") ||
			strings.Contains(low, "auto-research") ||
			strings.Contains(low, "autoresearch")
		if !isCompetition && !isEngineering && !isResearch {
			continue
		}
		schedKind := "research"
		if isCompetition {
			schedKind = "competition"
		} else if isEngineering {
			schedKind = "engineering"
		}
		campaigns, isFanout := expandFanoutScheduleCampaigns(item.Prompt, knownSlugs, metaMap, lcStates)
		if !isFanout {
			if schedKind == "research" && strings.Contains(strings.ToLower(item.Prompt+" "+item.Name), "research_v3") {
				v3Slugs := []string{}
				for _, slug := range knownSlugs {
					if m, ok := metaMap[slug]; ok && m.InV3Focus && m.ProjectKind == "research" {
						v3Slugs = append(v3Slugs, slug)
					}
				}
				campaigns = v3Slugs
				isFanout = len(v3Slugs) > 0
			} else {
				campaigns = filterRunnableSlugs(extractCampaignSlugs(item.Name+" "+item.Prompt, knownSlugs), lcStates)
			}
		}
		out = append(out, liveAutoSchedule{
			ID:         item.ID,
			Name:       strings.TrimSpace(item.Name),
			Kind:       schedKind,
			PromptHint: compactRunes(item.Prompt, 600),
			Campaigns:  campaigns,
			IsFanout:   isFanout,
			Status:     "active",
			UpdatedAt:  item.UpdatedAt,
			NextRunAt:  item.NextRunAt,
			LastRunAt:  item.LastRunAt,
		})
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].UpdatedAt > out[j].UpdatedAt
	})
	return out
}

func readRSICampaignAnchors(campaignsDir string, metaMap map[string]campaignMeta) []dynamicAnchor {
	out := []dynamicAnchor{}
	seen := map[string]bool{}
	// First surface all active v3_focus campaigns so newly launched tracks appear immediately on /research
	v3Focus := readV3FocusCampaigns(campaignsDir)
	v3Slugs := make([]string, 0, len(v3Focus))
	for s := range v3Focus {
		v3Slugs = append(v3Slugs, s)
	}
	sort.Strings(v3Slugs)
	for _, slug := range v3Slugs {
		m := metaMap[slug]
		title := m.DirectionTitle
		if title == "" {
			title = m.Title
		}
		if title == "" {
			title = slug
		}
		uid := "rsi-" + slug
		seen[uid] = true
		out = append(out, dynamicAnchor{
			Kind:      "auto_research",
			UID:       uid,
			Title:     title,
			Status:    "active",
			Priority:  "P0",
			UpdatedAt: m.UpdatedAtCST,
			Tags:      []string{"rsi", "v3_focus"},
		})
	}
	dbPath := rsiStateDBPath()
	if _, err := os.Stat(dbPath); err != nil {
		return out
	}
	conn, err := sql.Open("sqlite", "file:"+filepath.ToSlash(dbPath)+"?mode=ro")
	if err != nil {
		return out
	}
	defer conn.Close()
	rows, err := conn.Query(`
		SELECT campaign_id, title, status, updated_at
		FROM campaigns
		ORDER BY updated_at DESC
		LIMIT 30
	`)
	if err != nil {
		return out
	}
	defer rows.Close()
	for rows.Next() {
		var cid, title, status, upd string
		if rows.Scan(&cid, &title, &status, &upd) != nil {
			continue
		}
		uid := "rsi-" + cid
		if seen[uid] {
			continue
		}
		seen[uid] = true
		out = append(out, dynamicAnchor{
			Kind:      "auto_research",
			UID:       uid,
			Title:     title,
			Status:    status,
			Priority:  "P1",
			UpdatedAt: upd,
			Tags:      []string{"rsi"},
		})
	}
	return out
}

func fileMtime(path string) time.Time {
	if info, err := os.Stat(path); err == nil {
		return info.ModTime()
	}
	return time.Time{}
}

func strVal(v any) string {
	if v == nil {
		return ""
	}
	if s, ok := v.(string); ok {
		return strings.TrimSpace(s)
	}
	return ""
}

func compactRunes(s string, max int) string {
	s = strings.Join(strings.Fields(s), " ")
	r := []rune(s)
	if len(r) <= max {
		return s
	}
	return string(r[:max-1]) + "…"
}

var safeCampaignSlugRe = regexp.MustCompile(`^[a-zA-Z0-9._-]{1,128}$`)

func researchCampaignsRoot() string {
	if p := os.Getenv("DROVER_RESEARCH_CAMPAIGNS_DIR"); p != "" {
		return p
	}
	return "/home/drover/embodied/docs/research_campaigns"
}

type researchMapItem struct {
	CampaignID       string `json:"campaign_id"`
	DirName          string `json:"dir_name"`
	Title            string `json:"title"`
	DatasetTask      string `json:"dataset_task"`
	ProblemPlain     string `json:"problem_plain"`
	BestProgress     string `json:"best_progress_plain"`
	RuledOutPlain    string `json:"ruled_out_plain"`
	NextStepPlain    string `json:"next_step_plain"`
	NodesCount       int    `json:"nodes_count"`
	ElitesCount      int    `json:"elites_count"`
	UpdatedAt        string `json:"updated_at"`
	MapURL           string `json:"map_url"`
}

func listResearchEvolutionMaps() []researchMapItem {
	root := researchCampaignsRoot()
	entries, err := os.ReadDir(root)
	if err != nil {
		return []researchMapItem{}
	}
	out := []researchMapItem{}
	for _, ent := range entries {
		if !ent.IsDir() || strings.HasPrefix(ent.Name(), ".") || strings.HasPrefix(ent.Name(), "_") || !safeCampaignSlugRe.MatchString(ent.Name()) {
			continue
		}
		dir := filepath.Join(root, ent.Name(), ".research")
		htmlPath := filepath.Join(dir, "evolution_map.html")
		info, err := os.Stat(htmlPath)
		if err != nil || info.IsDir() {
			continue
		}
		item := researchMapItem{
			CampaignID: ent.Name(),
			DirName:    ent.Name(),
			Title:      ent.Name(),
			UpdatedAt:  info.ModTime().UTC().Format(time.RFC3339),
			MapURL:     prefix + "/research/maps/" + ent.Name(),
		}
		bundlePath := filepath.Join(dir, "labweft_bundle.json")
		if raw, err := os.ReadFile(bundlePath); err == nil {
			var b struct {
				ExportedAt string `json:"exported_at"`
				Campaign   struct {
					CampaignID  string `json:"campaign_id"`
					Title       string `json:"title"`
					DatasetTask string `json:"dataset_task"`
				} `json:"campaign"`
				PlainDigest struct {
					ProblemPlain      string `json:"problem_plain"`
					BestProgressPlain string `json:"best_progress_plain"`
					RuledOutPlain     string `json:"ruled_out_plain"`
					NextStepPlain     string `json:"next_step_plain"`
				} `json:"plain_digest"`
				Nodes     []any `json:"nodes"`
				MapElites struct {
					Cells []any `json:"cells"`
				} `json:"map_elites"`
			}
			if json.Unmarshal(raw, &b) == nil {
				if b.Campaign.CampaignID != "" {
					item.CampaignID = b.Campaign.CampaignID
				}
				if b.Campaign.Title != "" {
					item.Title = b.Campaign.Title
				}
				item.DatasetTask = b.Campaign.DatasetTask
				item.ProblemPlain = b.PlainDigest.ProblemPlain
				item.BestProgress = b.PlainDigest.BestProgressPlain
				item.RuledOutPlain = b.PlainDigest.RuledOutPlain
				item.NextStepPlain = b.PlainDigest.NextStepPlain
				item.NodesCount = len(b.Nodes)
				item.ElitesCount = len(b.MapElites.Cells)
				if b.ExportedAt != "" {
					item.UpdatedAt = b.ExportedAt
				}
			}
		}
		out = append(out, item)
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].UpdatedAt > out[j].UpdatedAt
	})
	return out
}

func (s *Server) serveResearchMapHTML(w http.ResponseWriter, r *http.Request) {
	slug := strings.TrimSpace(r.PathValue("campaign"))
	if !safeCampaignSlugRe.MatchString(slug) || strings.Contains(slug, "..") {
		http.Error(w, "invalid campaign id", http.StatusBadRequest)
		return
	}
	root := researchCampaignsRoot()
	target := filepath.Join(root, slug, ".research", "evolution_map.html")
	cleanRoot, err1 := filepath.Abs(root)
	cleanTarget, err2 := filepath.Abs(target)
	if err1 != nil || err2 != nil || !strings.HasPrefix(cleanTarget, cleanRoot+string(os.PathSeparator)) {
		http.Error(w, "forbidden path", http.StatusForbidden)
		return
	}
	raw, err := os.ReadFile(cleanTarget)
	if err != nil {
		http.Error(w, "evolution map not found", http.StatusNotFound)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(raw)
}
