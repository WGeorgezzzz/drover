package api

import (
	"database/sql"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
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
	ID         string `json:"id"`
	Status     string `json:"status"`
	Server     string `json:"server"`
	GPUIndices string `json:"gpu_indices"`
	Job        string `json:"job"`
	Session    string `json:"session"`
	StartedAt  string `json:"started_at"`
	UpdatedAt  string `json:"updated_at"`
}

type liveAISession struct {
	ID         string       `json:"id"`
	Source     string       `json:"source"` // ark | paseo | codex | claude | agy
	Title      string       `json:"title"`
	Provider   string       `json:"provider"`
	Model      string       `json:"model"`
	Status     string       `json:"status"` // running | active | idle
	Cwd        string       `json:"cwd"`
	UpdatedAt  string       `json:"updated_at"`
	GPUJobs    []liveGPUJob `json:"gpu_jobs,omitempty"`
	Detail     string       `json:"detail,omitempty"`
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

func (s *Server) researchLiveRoutes() {
	s.route("GET "+prefix+"/research/live", func(r *http.Request, b Row) (any, error) {
		forceRefresh := r.URL.Query().Get("refresh") == "1"
		researchLiveMu.Lock()
		if !forceRefresh && researchLiveCache != nil && time.Since(researchLiveAt) < 5*time.Second {
			cached := researchLiveCache
			researchLiveMu.Unlock()
			return cached, nil
		}
		researchLiveMu.Unlock()

		jobs := readARKGPUJobs()
		jobsBySession := map[string][]liveGPUJob{}
		runningJobs := []liveGPUJob{}
		for _, j := range jobs {
			if j.Session != "" {
				jobsBySession[j.Session] = append(jobsBySession[j.Session], j)
			}
			if j.Status == "running" || j.Status == "queued" {
				runningJobs = append(runningJobs, j)
			}
		}

		sessions := []liveAISession{}
		sessions = append(sessions, readARKInternalSessions(jobsBySession)...)
		sessions = append(sessions, readPaseoLiveSessions()...)
		sessions = append(sessions, readLocalCodexSessions(24*time.Hour)...)
		sessions = append(sessions, readLocalClaudeSessions(24*time.Hour)...)
		sessions = append(sessions, readLocalAgySessions(24*time.Hour)...)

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

		anchors := readARKDynamicAnchors()

		result := Row{
			"captured_at":  time.Now().UTC().Format(time.RFC3339),
			"sessions":     sessions,
			"running_jobs": runningJobs,
			"anchors":      anchors,
		}
		researchLiveMu.Lock()
		researchLiveCache = result
		researchLiveAt = time.Now()
		researchLiveMu.Unlock()
		return result, nil
	})
}

func readARKGPUJobs() []liveGPUJob {
	home, _ := os.UserHomeDir()
	dbPath := filepath.Join(home, ".ark", "gpu_servers.yaml.queue.sqlite3")
	if _, err := os.Stat(dbPath); err != nil {
		return nil
	}
	conn, err := sql.Open("sqlite", "file:"+filepath.ToSlash(dbPath)+"?mode=ro")
	if err != nil {
		return nil
	}
	defer conn.Close()
	rows, err := conn.Query(`
		SELECT id, status, COALESCE(server,''), COALESCE(gpu_indices,'[]'), COALESCE(job,''),
		       COALESCE(session,''), COALESCE(started_at,''), COALESCE(updated_at,'')
		FROM gpu_jobs
		WHERE status IN ('running', 'queued')
		   OR updated_at >= datetime('now', '-12 hours')
		ORDER BY CASE WHEN status='running' THEN 0 WHEN status='queued' THEN 1 ELSE 2 END, updated_at DESC
		LIMIT 40
	`)
	if err != nil {
		return nil
	}
	defer rows.Close()
	out := []liveGPUJob{}
	for rows.Next() {
		var j liveGPUJob
		if rows.Scan(&j.ID, &j.Status, &j.Server, &j.GPUIndices, &j.Job, &j.Session, &j.StartedAt, &j.UpdatedAt) == nil {
			out = append(out, j)
		}
	}
	return out
}

func readARKInternalSessions(jobsBySession map[string][]liveGPUJob) []liveAISession {
	root := `D:\Program Files\ARK Studio\projects\wam.ark\sessions\internal`
	entries, err := os.ReadDir(root)
	if err != nil {
		return nil
	}
	out := []liveAISession{}
	now := time.Now()
	for _, ent := range entries {
		if !ent.IsDir() {
			continue
		}
		dir := filepath.Join(root, ent.Name())
		metaPath := filepath.Join(dir, "meta.json")
		raw, err := os.ReadFile(metaPath)
		if err != nil {
			continue
		}
		var meta map[string]any
		if json.Unmarshal(raw, &meta) != nil {
			continue
		}
		id := strVal(meta["id"])
		if id == "" {
			id = ent.Name()
		}
		modTime := fileMtime(filepath.Join(dir, "stdout.jsonl"))
		if modTime.IsZero() {
			modTime = fileMtime(metaPath)
		}
		linked := jobsBySession[id]
		hasRunningJob := false
		for _, j := range linked {
			if j.Status == "running" || j.Status == "queued" {
				hasRunningJob = true
				break
			}
		}
		status := "idle"
		if hasRunningJob || now.Sub(modTime) < 12*time.Minute {
			status = "running"
		} else if now.Sub(modTime) < 6*time.Hour {
			status = "active"
		}
		prov := strVal(meta["platform_label"])
		if prov == "" {
			prov = strVal(meta["platform"])
		}
		out = append(out, liveAISession{
			ID:        "ark:" + id,
			Source:    "ark",
			Title:     strVal(meta["title"]),
			Provider:  prov,
			Model:     strVal(meta["model"]),
			Status:    status,
			Cwd:       strVal(meta["cwd"]),
			UpdatedAt: modTime.UTC().Format(time.RFC3339),
			GPUJobs:   linked,
		})
	}
	return out
}

func readPaseoLiveSessions() []liveAISession {
	paseoCacheMu.Lock()
	rawAgents := paseoCacheAgents
	paseoCacheMu.Unlock()
	list, ok := rawAgents.([]any)
	if !ok {
		return nil
	}
	out := []liveAISession{}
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
		out = append(out, liveAISession{
			ID:        "paseo:" + strVal(m["id"]),
			Source:    "paseo",
			Title:     strVal(m["name"]),
			Provider:  prov,
			Model:     model,
			Status:    st,
			Cwd:       strVal(m["cwd"]),
			UpdatedAt: time.Now().UTC().Format(time.RFC3339),
			Detail:    strVal(m["created"]),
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

func readARKDynamicAnchors() []dynamicAnchor {
	dbPath := `D:\Program Files\ARK Studio\projects\wam.ark\ark.sqlite3`
	if _, err := os.Stat(dbPath); err != nil {
		return nil
	}
	conn, err := sql.Open("sqlite", "file:"+filepath.ToSlash(dbPath)+"?mode=ro")
	if err != nil {
		return nil
	}
	defer conn.Close()
	rows, err := conn.Query(`
		SELECT uid, type, title, status, importance, updated_at, COALESCE(meta_json, '{}')
		FROM units
		WHERE archived=0 AND status!='archived'
		  AND (
		    (type='topic' AND uid NOT IN ('TP-0001','TP-0002','TP-0003','TP-0004','TP-0012'))
		    OR (type='task' AND title LIKE '%Auto-Research%')
		  )
		ORDER BY type DESC, updated_at DESC
	`)
	if err != nil {
		return nil
	}
	defer rows.Close()
	out := []dynamicAnchor{}
	for rows.Next() {
		var uid, typ, title, status, imp, upd, metaStr string
		if rows.Scan(&uid, &typ, &title, &status, &imp, &upd, &metaStr) != nil {
			continue
		}
		kind := "topic"
		if typ == "task" {
			kind = "auto_research"
		}
		tags := []string{}
		var meta map[string]any
		if json.Unmarshal([]byte(metaStr), &meta) == nil {
			if sg, ok := meta["subgraph"].(map[string]any); ok {
				if rule, ok := sg["rule"].(map[string]any); ok {
					if arr, ok := rule["tags"].([]any); ok {
						for _, t := range arr {
							if ts := strVal(t); ts != "" {
								tags = append(tags, ts)
							}
						}
					}
				}
			}
		}
		out = append(out, dynamicAnchor{
			Kind:      kind,
			UID:       uid,
			Title:     title,
			Status:    status,
			Priority:  strings.ToUpper(imp),
			UpdatedAt: upd,
			Tags:      tags,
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
