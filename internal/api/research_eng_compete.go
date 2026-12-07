package api

import (
	"context"
	"database/sql"
	"encoding/json"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

type liveCompeteRoute struct {
	RouteID            string   `json:"route_id"`
	Status             string   `json:"status"`
	Paradigm           string   `json:"paradigm"`
	GPUQuota           int      `json:"gpu_quota"`
	TargetBuckets      []string `json:"target_buckets,omitempty"`
	EntryCmd           string   `json:"entry_cmd,omitempty"`
	FullCount          int      `json:"full_count"`
	ProbeCount         int      `json:"probe_count"`
	BestScore          *float64 `json:"best_score,omitempty"`
	BestSecondaryScore *float64 `json:"best_secondary_score,omitempty"`
	LastName           string   `json:"last_name,omitempty"`
	UpdatedAt          string   `json:"updated_at,omitempty"`
}

type liveCompeteBottleneck struct {
	Item     string  `json:"item"`
	MeanRate float64 `json:"mean_rate"`
	N        int     `json:"n"`
}

type liveCompeteAttempt struct {
	Name           string   `json:"name"`
	Route          string   `json:"route"`
	Stage          string   `json:"stage"`
	EvalSplit      string   `json:"eval_split"`
	Score          float64  `json:"score"`
	SecondaryScore *float64 `json:"secondary_score,omitempty"`
	IsSOTA         bool     `json:"is_sota"`
	ErrorBucket    string   `json:"error_bucket,omitempty"`
	Denominator    string   `json:"denominator,omitempty"`
	Change         string   `json:"change,omitempty"`
	RecordedAt     string   `json:"recorded_at,omitempty"`
}

type liveCompeteWatchJob struct {
	ArmID        string `json:"arm_id"`
	Host         string `json:"host"`
	PID          int    `json:"pid"`
	GPUIndex     int    `json:"gpu_index"`
	Route        string `json:"route,omitempty"`
	RegisteredAt string `json:"registered_at,omitempty"`
}

type liveCompetitionProject struct {
	ID                  string                  `json:"id"`
	Title               string                  `json:"title"`
	MetricName          string                  `json:"metric_name"`
	SecondaryMetric     string                  `json:"secondary_metric,omitempty"`
	PrimarySplit        string                  `json:"primary_split"`
	HigherIsBetter      bool                    `json:"higher_is_better"`
	BaselineScore       *float64                `json:"baseline_score,omitempty"`
	BestScore           *float64                `json:"best_score,omitempty"`
	BestSecondaryScore  *float64                `json:"best_secondary_score,omitempty"`
	BestAttempt         string                  `json:"best_attempt,omitempty"`
	TargetScore         *float64                `json:"target_score,omitempty"`
	TargetCrossed       bool                    `json:"target_crossed"`
	Deadline            string                  `json:"deadline,omitempty"`
	OfficialInterface   string                  `json:"official_interface,omitempty"`
	OfficialE2EVerified bool                    `json:"official_e2e_verified"`
	SpecAudited         bool                    `json:"spec_audited"`
	FrozenEvalHash      string                  `json:"frozen_eval_hash,omitempty"`
	StaleStreak         int                     `json:"stale_streak"`
	RethinkRecommended  bool                    `json:"rethink_recommended"`
	AttemptsCount       int                     `json:"attempts_count"`
	FullAttemptsCount   int                     `json:"full_attempts_count"`
	ReorgsCount         int                     `json:"reorgs_count"`
	SubmissionsCount    int                     `json:"submissions_count"`
	Routes              []liveCompeteRoute      `json:"routes"`
	TopBottlenecks      []liveCompeteBottleneck `json:"top_bottlenecks,omitempty"`
	RecentAttempts      []liveCompeteAttempt    `json:"recent_attempts,omitempty"`
	WatchdogJobs        []liveCompeteWatchJob   `json:"watchdog_jobs,omitempty"`
	UpdatedAt           string                  `json:"updated_at,omitempty"`
	HandoffExcerpt      string                  `json:"handoff_excerpt,omitempty"`
}

type liveEngReviewSummary struct {
	Approved       bool   `json:"approved"`
	Verdict        string `json:"verdict"`
	ReviewRound    int    `json:"review_round"`
	MaxRounds      int    `json:"max_rounds"`
	ValidReviewers int    `json:"valid_reviewers"`
	TotalReviewers int    `json:"total_reviewers"`
	P0Count        int    `json:"p0_count"`
	P1Count        int    `json:"p1_count"`
	BlockingP1     int    `json:"blocking_p1_count"`
	DeferredP1     int    `json:"deferred_p1_count"`
	ReviewedAt     string `json:"reviewed_at,omitempty"`
}

type liveEngineeringTrack struct {
	ID             string                `json:"id"`
	Name           string                `json:"name"`
	Priority       string                `json:"priority,omitempty"`
	Status         string                `json:"status"`
	Branch         string                `json:"branch,omitempty"`
	Worktree       string                `json:"worktree,omitempty"`
	RemoteDir      string                `json:"remote_dir,omitempty"`
	HeadSHA        string                `json:"head_sha,omitempty"`
	HeadSubject    string                `json:"head_subject,omitempty"`
	HeadDate       string                `json:"head_date,omitempty"`
	AheadMain      int                   `json:"ahead_main"`
	DirtyCount     int                   `json:"dirty_count"`
	RunningSession int                   `json:"running_sessions"`
	GPUJobCount    int                   `json:"gpu_jobs_count"`
	ScheduleIDs    []string              `json:"schedule_ids,omitempty"`
	LatestReview   *liveEngReviewSummary `json:"latest_review,omitempty"`
}

type liveEngineeringMilestone struct {
	ID               string `json:"id"`
	Title            string `json:"title"`
	Status           string `json:"status"`
	Priority         string `json:"priority,omitempty"`
	CompletedCommit  string `json:"completed_commit,omitempty"`
	Branch           string `json:"branch,omitempty"`
	Worktree         string `json:"worktree,omitempty"`
	RemoteDir        string `json:"remote_dir,omitempty"`
	ParallelGroup    string `json:"parallel_group,omitempty"`
	ProgressEvidence string `json:"progress_evidence,omitempty"`
}

type liveEngineeringProject struct {
	ID             string                     `json:"id"`
	Slug           string                     `json:"slug"`
	Title          string                     `json:"title"`
	Autonomous     bool                       `json:"autonomous"`
	SourceType     string                     `json:"source_type,omitempty"` // roadmap | feishu_track
	Owner          string                     `json:"owner,omitempty"`
	Category       string                     `json:"category,omitempty"`
	Priority       string                     `json:"priority,omitempty"`
	StatusLabel    string                     `json:"status_label,omitempty"`
	SummaryMetric  string                     `json:"summary_metric,omitempty"`
	Blocker        string                     `json:"blocker,omitempty"`
	DDL            string                     `json:"ddl,omitempty"`
	SourceURL      string                     `json:"source_url,omitempty"`
	RepoURL        string                     `json:"repo_url,omitempty"`
	LocalPath      string                     `json:"local_path"`
	NorthStar      string                     `json:"north_star,omitempty"`
	HeadBranch     string                     `json:"head_branch,omitempty"`
	HeadSHA        string                     `json:"head_sha,omitempty"`
	HeadSubject    string                     `json:"head_subject,omitempty"`
	HeadDate       string                     `json:"head_date,omitempty"`
	UpdatedAt      string                     `json:"updated_at,omitempty"`
	ActiveTracks   int                        `json:"active_tracks"`
	DoneTracks     int                        `json:"done_tracks"`
	RunningAgents  int                        `json:"running_agents"`
	ActiveGPUJobs  int                        `json:"active_gpu_jobs"`
	Tracks         []liveEngineeringTrack     `json:"tracks"`
	Milestones     []liveEngineeringMilestone `json:"milestones,omitempty"`
	LatestReview   *liveEngReviewSummary      `json:"latest_review,omitempty"`
	HandoffExcerpt string                     `json:"handoff_excerpt,omitempty"`
}

func workspaceProjectsRoot() string {
	if p := strings.TrimSpace(os.Getenv("DROVER_WORKSPACE_ROOT")); p != "" {
		return p
	}
	return "/home/drover/embodied"
}

func readLiveCompetitions(campaignsDir string) []liveCompetitionProject {
	if campaignsDir == "" {
		campaignsDir = researchCampaignsDir()
	}
	entries, err := os.ReadDir(campaignsDir)
	if err != nil {
		return []liveCompetitionProject{}
	}
	out := []liveCompetitionProject{}
	for _, ent := range entries {
		if !ent.IsDir() || strings.HasPrefix(ent.Name(), ".") || strings.HasPrefix(ent.Name(), "_") {
			continue
		}
		cdir := filepath.Join(campaignsDir, ent.Name())
		statePath := filepath.Join(cdir, "compete_state.json")
		raw, err := os.ReadFile(statePath)
		if err != nil {
			continue
		}
		var st struct {
			Title                 string   `json:"title"`
			MetricName            string   `json:"metric_name"`
			SecondaryMetric       string   `json:"secondary_metric"`
			PrimarySplit          string   `json:"primary_split"`
			HigherIsBetter        *bool    `json:"higher_is_better"`
			BaselineScore         *float64 `json:"baseline_score"`
			BestScore             *float64 `json:"best_score"`
			BestSecondaryScore    *float64 `json:"best_secondary_score"`
			BestAttempt           string   `json:"best_attempt"`
			TargetScore           *float64 `json:"target_score"`
			TargetCrossed         bool     `json:"target_crossed"`
			Deadline              string   `json:"deadline"`
			OfficialInterface     string   `json:"official_interface"`
			OfficialE2EVerified   bool     `json:"official_e2e_verified"`
			FrozenEvalHash        string   `json:"frozen_eval_hash"`
			StaleRethinkThreshold int      `json:"stale_rethink_threshold"`
			UpdatedAt             string   `json:"updated_at"`
			Routes                map[string]struct {
				RouteID       string   `json:"route_id"`
				Status        string   `json:"status"`
				Paradigm      string   `json:"paradigm"`
				GPUQuota      int      `json:"gpu_quota"`
				TargetBuckets []string `json:"target_buckets"`
				EntryCmd      string   `json:"entry_cmd"`
				UpdatedAt     string   `json:"updated_at"`
			} `json:"routes"`
			Attempts []struct {
				Name           string             `json:"name"`
				Route          string             `json:"route"`
				Stage          string             `json:"stage"`
				EvalSplit      string             `json:"eval_split"`
				Score          float64            `json:"score"`
				SecondaryScore *float64           `json:"secondary_score"`
				Breakdown      map[string]float64 `json:"breakdown"`
				IsSOTA         bool               `json:"is_sota"`
				ErrorBucket    string             `json:"error_bucket"`
				Denominator    string             `json:"denominator"`
				Change         string             `json:"change"`
				RecordedAt     string             `json:"recorded_at"`
			} `json:"attempts"`
			SolutionReorgs []any `json:"solution_reorgs"`
			Submissions    []any `json:"submissions"`
		}
		if json.Unmarshal(raw, &st) != nil {
			continue
		}

		hib := true
		if st.HigherIsBetter != nil {
			hib = *st.HigherIsBetter
		}
		primarySplit := strings.ToLower(strings.TrimSpace(st.PrimarySplit))
		if primarySplit == "" {
			primarySplit = "official"
		}
		staleThresh := st.StaleRethinkThreshold
		if staleThresh <= 0 {
			staleThresh = 3
		}

		routeMap := map[string]*liveCompeteRoute{}
		for rk, rv := range st.Routes {
			rid := strings.TrimSpace(rv.RouteID)
			if rid == "" {
				rid = rk
			}
			routeMap[rid] = &liveCompeteRoute{
				RouteID:       rid,
				Status:        strings.ToUpper(strings.TrimSpace(rv.Status)),
				Paradigm:      strings.TrimSpace(rv.Paradigm),
				GPUQuota:      rv.GPUQuota,
				TargetBuckets: rv.TargetBuckets,
				EntryCmd:      strings.TrimSpace(rv.EntryCmd),
				UpdatedAt:     strings.TrimSpace(rv.UpdatedAt),
			}
		}

		fullPrimary := []int{}
		recentAttempts := make([]liveCompeteAttempt, 0, len(st.Attempts))
		for idx, a := range st.Attempts {
			rt := strings.TrimSpace(a.Route)
			if rt == "" {
				rt = "main"
			}
			stg := strings.ToLower(strings.TrimSpace(a.Stage))
			if stg == "" {
				stg = "full"
			}
			sp := strings.ToLower(strings.TrimSpace(a.EvalSplit))
			if sp == "" {
				sp = primarySplit
			}
			info, ok := routeMap[rt]
			if !ok {
				info = &liveCompeteRoute{RouteID: rt, Status: "ACTIVE", GPUQuota: 1}
				routeMap[rt] = info
			}
			info.LastName = a.Name
			isPrimaryFull := (stg == "full" || stg == "official_e2e") && sp == primarySplit
			if isPrimaryFull {
				fullPrimary = append(fullPrimary, idx)
				info.FullCount++
				sc := a.Score
				if info.BestScore == nil || (hib && sc > *info.BestScore) || (!hib && sc < *info.BestScore) {
					v := sc
					info.BestScore = &v
					if a.SecondaryScore != nil {
						sv := *a.SecondaryScore
						info.BestSecondaryScore = &sv
					}
				}
			} else {
				info.ProbeCount++
			}
			recentAttempts = append(recentAttempts, liveCompeteAttempt{
				Name:           a.Name,
				Route:          rt,
				Stage:          stg,
				EvalSplit:      sp,
				Score:          a.Score,
				SecondaryScore: a.SecondaryScore,
				IsSOTA:         a.IsSOTA,
				ErrorBucket:    a.ErrorBucket,
				Denominator:    a.Denominator,
				Change:         compactRunes(a.Change, 120),
				RecordedAt:     a.RecordedAt,
			})
		}

		// Reverse recent attempts so newest comes first, capped at 15
		for i, j := 0, len(recentAttempts)-1; i < j; i, j = i+1, j-1 {
			recentAttempts[i], recentAttempts[j] = recentAttempts[j], recentAttempts[i]
		}
		if len(recentAttempts) > 15 {
			recentAttempts = recentAttempts[:15]
		}

		stale := 0
		for i := len(fullPrimary) - 1; i >= 0; i-- {
			if st.Attempts[fullPrimary[i]].IsSOTA {
				break
			}
			stale++
		}

		// Aggregate Top-5 subtask bottlenecks across recent 12 primary full attempts
		bSums := map[string]float64{}
		bCnts := map[string]int{}
		startIdx := 0
		if len(fullPrimary) > 12 {
			startIdx = len(fullPrimary) - 12
		}
		for _, aIdx := range fullPrimary[startIdx:] {
			for k, v := range st.Attempts[aIdx].Breakdown {
				if !math.IsNaN(v) && !math.IsInf(v, 0) {
					bSums[k] += v
					bCnts[k]++
				}
			}
		}
		bottlenecks := make([]liveCompeteBottleneck, 0, len(bSums))
		for k, sum := range bSums {
			n := bCnts[k]
			if n > 0 {
				bottlenecks = append(bottlenecks, liveCompeteBottleneck{
					Item:     k,
					MeanRate: math.Round((sum/float64(n))*10000) / 10000,
					N:        n,
				})
			}
		}
		sort.Slice(bottlenecks, func(i, j int) bool {
			if bottlenecks[i].MeanRate != bottlenecks[j].MeanRate {
				return bottlenecks[i].MeanRate < bottlenecks[j].MeanRate
			}
			return bottlenecks[i].Item < bottlenecks[j].Item
		})
		if len(bottlenecks) > 6 {
			bottlenecks = bottlenecks[:6]
		}

		routes := make([]liveCompeteRoute, 0, len(routeMap))
		for _, r := range routeMap {
			if r.Status == "" {
				r.Status = "ACTIVE"
			}
			routes = append(routes, *r)
		}
		statusRank := func(s string) int {
			switch s {
			case "CHAMPION":
				return 0
			case "ACTIVE":
				return 1
			case "PROBE":
				return 2
			case "PLATEAU":
				return 3
			default:
				return 4
			}
		}
		sort.Slice(routes, func(i, j int) bool {
			ri, rj := statusRank(routes[i].Status), statusRank(routes[j].Status)
			if ri != rj {
				return ri < rj
			}
			return routes[i].RouteID < routes[j].RouteID
		})

		watchJobs := readCompeteWatchJobs(filepath.Join(cdir, "watchdog_jobs.json"))
		_, specErr := os.Stat(filepath.Join(cdir, "spec_audit.json"))
		handoff := readShortMarkdownExcerpt(filepath.Join(cdir, "handoff.md"), 360)

		title := strings.TrimSpace(st.Title)
		if title == "" {
			title = ent.Name()
		}
		out = append(out, liveCompetitionProject{
			ID:                  strings.ToLower(ent.Name()),
			Title:               title,
			MetricName:          st.MetricName,
			SecondaryMetric:     st.SecondaryMetric,
			PrimarySplit:        primarySplit,
			HigherIsBetter:      hib,
			BaselineScore:       st.BaselineScore,
			BestScore:           st.BestScore,
			BestSecondaryScore:  st.BestSecondaryScore,
			BestAttempt:         st.BestAttempt,
			TargetScore:         st.TargetScore,
			TargetCrossed:       st.TargetCrossed,
			Deadline:            st.Deadline,
			OfficialInterface:   st.OfficialInterface,
			OfficialE2EVerified: st.OfficialE2EVerified,
			SpecAudited:         specErr == nil,
			FrozenEvalHash:      st.FrozenEvalHash,
			StaleStreak:         stale,
			RethinkRecommended:  stale >= staleThresh,
			AttemptsCount:       len(st.Attempts),
			FullAttemptsCount:   len(fullPrimary),
			ReorgsCount:         len(st.SolutionReorgs),
			SubmissionsCount:    len(st.Submissions),
			Routes:              routes,
			TopBottlenecks:      bottlenecks,
			RecentAttempts:      recentAttempts,
			WatchdogJobs:        watchJobs,
			UpdatedAt:           st.UpdatedAt,
			HandoffExcerpt:      handoff,
		})
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].UpdatedAt > out[j].UpdatedAt
	})
	return out
}

func readCompeteWatchJobs(path string) []liveCompeteWatchJob {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var wrap struct {
		Jobs []liveCompeteWatchJob `json:"jobs"`
	}
	if json.Unmarshal(raw, &wrap) == nil && wrap.Jobs != nil {
		return wrap.Jobs
	}
	var arr []liveCompeteWatchJob
	if json.Unmarshal(raw, &arr) == nil {
		return arr
	}
	return nil
}

func readShortMarkdownExcerpt(path string, maxRunes int) string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	parts := []string{}
	for _, ln := range strings.Split(string(raw), "\n") {
		t := strings.TrimSpace(ln)
		if t == "" || strings.HasPrefix(t, "#") || strings.HasPrefix(t, "---") {
			continue
		}
		t = strings.NewReplacer("**", "", "`", "").Replace(t)
		parts = append(parts, t)
		if len([]rune(strings.Join(parts, " "))) >= maxRunes {
			break
		}
	}
	return compactRunes(strings.Join(parts, " "), maxRunes)
}

func runGitQuick(dir string, args ...string) string {
	ctx, cancel := context.WithTimeout(context.Background(), 2500*time.Millisecond)
	defer cancel()
	fullArgs := append([]string{"-C", dir}, args...)
	cmd := exec.CommandContext(ctx, "git", fullArgs...)
	out, err := cmd.Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(out))
}

func probeGitDir(dir string) (branch, sha, subject, date string, aheadMain, dirty int) {
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return
	}
	branch = runGitQuick(dir, "branch", "--show-current")
	logLine := runGitQuick(dir, "log", "-n", "1", "--format=%h\t%ci\t%s")
	if logLine != "" {
		parts := strings.SplitN(logLine, "\t", 3)
		if len(parts) >= 1 {
			sha = strings.TrimSpace(parts[0])
		}
		if len(parts) >= 2 {
			date = strings.TrimSpace(parts[1])
		}
		if len(parts) >= 3 {
			subject = compactRunes(parts[2], 90)
		}
	}
	if aheadStr := runGitQuick(dir, "rev-list", "--count", "origin/main..HEAD"); aheadStr != "" {
		if n, err := strconv.Atoi(aheadStr); err == nil {
			aheadMain = n
		}
	}
	if st := runGitQuick(dir, "status", "--porcelain"); st != "" {
		dirty = len(strings.Split(st, "\n"))
	}
	return
}

func findLatestEngReview(dir string) *liveEngReviewSummary {
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return nil
	}
	cands := []string{
		filepath.Join(dir, ".eng_review", "eng_review_verdict.json"),
	}
	wsDir := filepath.Join(dir, "workspaces")
	if ents, err := os.ReadDir(wsDir); err == nil {
		for _, e := range ents {
			if e.IsDir() && strings.Contains(strings.ToLower(e.Name()), "review") {
				cands = append(cands, filepath.Join(wsDir, e.Name(), "eng_review_verdict.json"))
			}
		}
	}
	var bestPath string
	var bestMtime time.Time
	for _, p := range cands {
		if info, err := os.Stat(p); err == nil && !info.IsDir() {
			if bestPath == "" || info.ModTime().After(bestMtime) {
				bestPath = p
				bestMtime = info.ModTime()
			}
		}
	}
	if bestPath == "" {
		return nil
	}
	raw, err := os.ReadFile(bestPath)
	if err != nil {
		return nil
	}
	var v liveEngReviewSummary
	if json.Unmarshal(raw, &v) != nil {
		return nil
	}
	return &v
}

type parsedRoadmap struct {
	Repo          string
	RemoteWorkdir string
	NorthStar     string
	UpdatedAt     string
	ExecutionMode string
	Owner         string
	Tracks        []liveEngineeringTrack
	Milestones    []liveEngineeringMilestone
}

func parseCoreRoadmapYAML(text string) parsedRoadmap {
	var res parsedRoadmap
	lines := strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n")

	section := "" // "", "north_star", "tracks", "milestones"
	northParts := []string{}
	var curTrack *liveEngineeringTrack
	var curMs *liveEngineeringMilestone

	flushTrack := func() {
		if curTrack != nil && (curTrack.ID != "" || curTrack.Name != "") {
			res.Tracks = append(res.Tracks, *curTrack)
		}
		curTrack = nil
	}
	flushMs := func() {
		if curMs != nil && (curMs.ID != "" || curMs.Title != "") {
			res.Milestones = append(res.Milestones, *curMs)
		}
		curMs = nil
	}

	unquote := func(v string) string {
		v = strings.TrimSpace(v)
		v = strings.Trim(v, `"'`)
		return strings.TrimSpace(v)
	}

	for _, rawLine := range lines {
		trimmed := strings.TrimSpace(rawLine)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		indent := len(rawLine) - len(strings.TrimLeft(rawLine, " "))

		if indent == 0 {
			flushTrack()
			flushMs()
			section = ""
			switch {
			case strings.HasPrefix(trimmed, "repo:"):
				res.Repo = unquote(strings.TrimPrefix(trimmed, "repo:"))
			case strings.HasPrefix(trimmed, "remote_workdir:") || strings.HasPrefix(trimmed, "remote_dir:"):
				if idx := strings.Index(trimmed, ":"); idx > 0 {
					res.RemoteWorkdir = unquote(trimmed[idx+1:])
				}
			case strings.HasPrefix(trimmed, "execution_mode:"):
				res.ExecutionMode = strings.ToLower(unquote(strings.TrimPrefix(trimmed, "execution_mode:")))
			case strings.HasPrefix(trimmed, "owner:"):
				res.Owner = unquote(strings.TrimPrefix(trimmed, "owner:"))
			case strings.HasPrefix(trimmed, "updated_at_cst:") || strings.HasPrefix(trimmed, "updated_at:"):
				if idx := strings.Index(trimmed, ":"); idx > 0 {
					res.UpdatedAt = unquote(trimmed[idx+1:])
				}
			case strings.HasPrefix(trimmed, "north_star:"):
				val := unquote(strings.TrimPrefix(trimmed, "north_star:"))
				if val == ">" || val == "|" || val == "" {
					section = "north_star"
				} else {
					northParts = append(northParts, val)
				}
			case strings.HasPrefix(trimmed, "tracks:") || strings.HasPrefix(trimmed, "parallel_tracks:"):
				section = "tracks"
			case strings.HasPrefix(trimmed, "milestones:"):
				section = "milestones"
			}
			continue
		}

		if section == "north_star" {
			northParts = append(northParts, trimmed)
			continue
		}

		if section == "tracks" {
			if indent == 2 && strings.HasPrefix(trimmed, "- ") {
				flushTrack()
				curTrack = &liveEngineeringTrack{}
				rest := strings.TrimSpace(strings.TrimPrefix(trimmed, "- "))
				if strings.HasPrefix(rest, "id:") {
					curTrack.ID = unquote(strings.TrimPrefix(rest, "id:"))
				}
				continue
			}
			if curTrack != nil && indent == 4 {
				switch {
				case strings.HasPrefix(trimmed, "id:"):
					curTrack.ID = unquote(strings.TrimPrefix(trimmed, "id:"))
				case strings.HasPrefix(trimmed, "name:") || strings.HasPrefix(trimmed, "title:"):
					if idx := strings.Index(trimmed, ":"); idx > 0 {
						curTrack.Name = unquote(trimmed[idx+1:])
					}
				case strings.HasPrefix(trimmed, "priority:"):
					curTrack.Priority = unquote(strings.TrimPrefix(trimmed, "priority:"))
				case strings.HasPrefix(trimmed, "status:"):
					curTrack.Status = strings.ToUpper(unquote(strings.TrimPrefix(trimmed, "status:")))
				case strings.HasPrefix(trimmed, "branch:"):
					curTrack.Branch = unquote(strings.TrimPrefix(trimmed, "branch:"))
				case strings.HasPrefix(trimmed, "worktree:"):
					curTrack.Worktree = unquote(strings.TrimPrefix(trimmed, "worktree:"))
				case strings.HasPrefix(trimmed, "remote_dir:"):
					curTrack.RemoteDir = unquote(strings.TrimPrefix(trimmed, "remote_dir:"))
				}
			}
			continue
		}

		if section == "milestones" {
			if indent == 2 && strings.HasPrefix(trimmed, "- ") {
				flushMs()
				curMs = &liveEngineeringMilestone{}
				rest := strings.TrimSpace(strings.TrimPrefix(trimmed, "- "))
				if strings.HasPrefix(rest, "id:") {
					curMs.ID = unquote(strings.TrimPrefix(rest, "id:"))
				}
				continue
			}
			if curMs != nil && indent == 4 {
				switch {
				case strings.HasPrefix(trimmed, "id:"):
					curMs.ID = unquote(strings.TrimPrefix(trimmed, "id:"))
				case strings.HasPrefix(trimmed, "title:") || strings.HasPrefix(trimmed, "name:"):
					if idx := strings.Index(trimmed, ":"); idx > 0 {
						curMs.Title = unquote(trimmed[idx+1:])
					}
				case strings.HasPrefix(trimmed, "status:"):
					curMs.Status = strings.ToUpper(unquote(strings.TrimPrefix(trimmed, "status:")))
				case strings.HasPrefix(trimmed, "priority:"):
					curMs.Priority = unquote(strings.TrimPrefix(trimmed, "priority:"))
				case strings.HasPrefix(trimmed, "completed_commit:"):
					curMs.CompletedCommit = unquote(strings.TrimPrefix(trimmed, "completed_commit:"))
				case strings.HasPrefix(trimmed, "branch:"):
					curMs.Branch = unquote(strings.TrimPrefix(trimmed, "branch:"))
				case strings.HasPrefix(trimmed, "worktree:"):
					curMs.Worktree = unquote(strings.TrimPrefix(trimmed, "worktree:"))
				case strings.HasPrefix(trimmed, "remote_dir:"):
					curMs.RemoteDir = unquote(strings.TrimPrefix(trimmed, "remote_dir:"))
				case strings.HasPrefix(trimmed, "parallel_group:"):
					curMs.ParallelGroup = unquote(strings.TrimPrefix(trimmed, "parallel_group:"))
				case strings.HasPrefix(trimmed, "progress_evidence:"):
					curMs.ProgressEvidence = unquote(strings.TrimPrefix(trimmed, "progress_evidence:"))
				}
			}
		}
	}
	flushTrack()
	flushMs()
	res.NorthStar = compactRunes(strings.Join(northParts, " "), 220)
	return res
}

func normalizeProjectText(s string) string {
	s = strings.ToLower(s)
	repl := strings.NewReplacer(
		"é", "e", "è", "e", "ê", "e", "ë", "e",
		"á", "a", "à", "a", "â", "a", "ä", "a",
		"í", "i", "ì", "i", "î", "i", "ï", "i",
		"ó", "o", "ò", "o", "ô", "o", "ö", "o",
		"ú", "u", "ù", "u", "û", "u", "ü", "u",
	)
	return repl.Replace(s)
}

func isASCIIAlphaNum(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= '0' && b <= '9')
}

func containsWordToken(hay, tok string) bool {
	if tok == "" || hay == "" {
		return false
	}
	start := 0
	for {
		idx := strings.Index(hay[start:], tok)
		if idx < 0 {
			return false
		}
		abs := start + idx
		leftOK := abs == 0 || !isASCIIAlphaNum(hay[abs-1])
		right := abs + len(tok)
		rightOK := right >= len(hay) || !isASCIIAlphaNum(hay[right])
		if leftOK && rightOK {
			return true
		}
		start = abs + 1
	}
}

func buildProjectAliases(slug string, parsed parsedRoadmap) (longAliases []string, tokenAliases []string) {
	seenLong := map[string]bool{}
	seenTok := map[string]bool{}
	addLong := func(v string) {
		v = normalizeProjectText(strings.TrimSpace(v))
		if len(v) >= 4 && !seenLong[v] {
			seenLong[v] = true
			longAliases = append(longAliases, v)
		}
	}
	addTok := func(v string) {
		v = normalizeProjectText(strings.TrimSpace(v))
		if len(v) >= 4 && !seenTok[v] {
			seenTok[v] = true
			tokenAliases = append(tokenAliases, v)
		}
	}

	addLong(slug)
	addLong(strings.ReplaceAll(slug, "-", "_"))
	if rw := strings.TrimSpace(parsed.RemoteWorkdir); rw != "" {
		if idx := strings.LastIndex(rw, ":"); idx >= 0 && idx+1 < len(rw) {
			rw = rw[idx+1:]
		}
		base := filepath.Base(strings.ReplaceAll(rw, "\\", "/"))
		if base != "" && base != "." && base != "/" {
			addLong(base)
			addLong(strings.ReplaceAll(base, "_", "-"))
		}
	}
	// First segment of a multi-part slug (e.g. "cleo" from "cleo-robot-dev-repro") as a word-bounded token alias
	parts := strings.FieldsFunc(normalizeProjectText(slug), func(r rune) bool { return r == '-' || r == '_' })
	genericFirst := map[string]bool{
		"auto": true, "test": true, "demo": true, "eval": true, "base": true,
		"main": true, "proj": true, "repo": true, "code": true, "data": true,
		"sim": true, "real": true, "open": true, "robot": true, "agent": true,
	}
	if len(parts) >= 2 && len(parts[0]) >= 4 && !genericFirst[parts[0]] {
		addTok(parts[0])
	}
	return longAliases, tokenAliases
}

func matchesProjectAlias(hayNorm string, longAliases, tokenAliases []string) bool {
	for _, a := range longAliases {
		if strings.Contains(hayNorm, a) {
			return true
		}
	}
	for _, t := range tokenAliases {
		if containsWordToken(hayNorm, t) {
			return true
		}
	}
	return false
}

func sessionSearchText(s liveAISession) string {
	var b strings.Builder
	b.WriteString(s.Title)
	b.WriteByte(' ')
	b.WriteString(s.Cwd)
	if s.Route != "" {
		b.WriteByte(' ')
		b.WriteString(s.Route)
	}
	for _, v := range s.Labels {
		b.WriteByte(' ')
		b.WriteString(v)
	}
	return normalizeProjectText(b.String())
}

func jobSearchText(j liveGPUJob) string {
	var b strings.Builder
	b.WriteString(j.Session)
	b.WriteByte(' ')
	b.WriteString(j.Job)
	for _, c := range j.Campaigns {
		b.WriteByte(' ')
		b.WriteString(c)
	}
	return normalizeProjectText(b.String())
}

func isGitWorktreeCheckout(dir string) bool {
	// A linked git worktree has a `.git` regular file pointing to the main repo's gitdir.
	info, err := os.Stat(filepath.Join(dir, ".git"))
	return err == nil && !info.IsDir()
}

func readLiveEngineeringProjects(
	workspaceRoot string,
	sessions []liveAISession,
	runningJobs []liveGPUJob,
	schedules []liveAutoSchedule,
) []liveEngineeringProject {
	if workspaceRoot == "" {
		workspaceRoot = workspaceProjectsRoot()
	}
	entries, err := os.ReadDir(workspaceRoot)
	if err != nil {
		return []liveEngineeringProject{}
	}
	out := []liveEngineeringProject{}
	for _, ent := range entries {
		if !ent.IsDir() || strings.HasPrefix(ent.Name(), ".") || strings.HasPrefix(ent.Name(), "_") {
			continue
		}
		projDir := filepath.Join(workspaceRoot, ent.Name())
		if isGitWorktreeCheckout(projDir) {
			continue
		}
		roadmapPath := filepath.Join(projDir, "docs", "core_roadmap.yaml")
		raw, err := os.ReadFile(roadmapPath)
		if err != nil {
			continue
		}
		parsed := parseCoreRoadmapYAML(string(raw))
		slug := strings.ToLower(ent.Name())
		headBranch, headSHA, headSubject, headDate, _, _ := probeGitDir(projDir)
		projReview := findLatestEngReview(projDir)
		autonomous := parsed.ExecutionMode != "team" && parsed.ExecutionMode != "manual" && parsed.ExecutionMode != "human"

		// Promote active milestones into live tracks:
		// - Projects WITH explicit parallel_tracks (e.g. Any2Sim): promote IN_PROGRESS/ACTIVE milestones with branch/parallel_group/worktree ahead of historical DONE tracks.
		// - Projects WITHOUT explicit tracks (e.g. cleo-robot-dev-repro): map IN_PROGRESS/ACTIVE and DONE/COMPLETED milestones directly into tracks so active/total track progress is always visible.
		existingTrackIDs := map[string]bool{}
		hasExplicitTracks := len(parsed.Tracks) > 0
		for _, tr := range parsed.Tracks {
			existingTrackIDs[strings.ToLower(strings.TrimSpace(tr.ID))] = true
		}
		activeMsTracks := []liveEngineeringTrack{}
		doneMsTracks := []liveEngineeringTrack{}
		for _, ms := range parsed.Milestones {
			msID := strings.TrimSpace(ms.ID)
			if msID == "" || existingTrackIDs[strings.ToLower(msID)] {
				continue
			}
			msStatus := strings.ToUpper(strings.TrimSpace(ms.Status))
			isActiveMs := msStatus == "IN_PROGRESS" || msStatus == "ACTIVE"
			isDoneMs := msStatus == "DONE" || msStatus == "COMPLETED"
			if isActiveMs && (!hasExplicitTracks || ms.Branch != "" || ms.ParallelGroup != "" || ms.Worktree != "") {
				activeMsTracks = append(activeMsTracks, liveEngineeringTrack{
					ID:        msID,
					Name:      ms.Title,
					Priority:  ms.Priority,
					Status:    msStatus,
					Branch:    ms.Branch,
					Worktree:  ms.Worktree,
					RemoteDir: ms.RemoteDir,
				})
				existingTrackIDs[strings.ToLower(msID)] = true
			} else if !hasExplicitTracks && isDoneMs {
				doneMsTracks = append(doneMsTracks, liveEngineeringTrack{
					ID:        msID,
					Name:      ms.Title,
					Priority:  ms.Priority,
					Status:    msStatus,
					Branch:    ms.Branch,
					Worktree:  ms.Worktree,
					RemoteDir: ms.RemoteDir,
				})
				existingTrackIDs[strings.ToLower(msID)] = true
			}
		}
		if len(activeMsTracks) > 0 || len(doneMsTracks) > 0 {
			parsed.Tracks = append(activeMsTracks, append(parsed.Tracks, doneMsTracks...)...)
		}

		activeTracks := 0
		doneTracks := 0
		seenProjSessions := map[string]bool{}
		seenProjJobs := map[string]bool{}
		matchedTrackSessions := map[string]bool{}
		matchedTrackJobs := map[string]bool{}
		longAliases, tokenAliases := buildProjectAliases(slug, parsed)

		matchTrackText := func(hay, trID, branch, wtDir string, allowStandaloneCode bool) bool {
			trLow := normalizeProjectText(strings.TrimSpace(trID))
			if trLow == "" {
				return false
			}
			trSlug := slug + "-" + trLow
			trCompact := strings.ReplaceAll(strings.ReplaceAll(trLow, "-", ""), "_", "")
			trParts := strings.FieldsFunc(trLow, func(r rune) bool { return r == '-' || r == '_' })
			trPrefix := ""
			if len(trParts) > 0 {
				trPrefix = trParts[0]
			}
			if wtDir != "" && wtDir != projDir && strings.Contains(hay, normalizeProjectText(wtDir)) {
				return true
			}
			if branch != "" && strings.Contains(hay, normalizeProjectText(branch)) {
				return true
			}
			if strings.Contains(hay, trSlug) {
				return true
			}
			projMatch := matchesProjectAlias(hay, longAliases, tokenAliases)
			if projMatch && (strings.Contains(hay, trLow) ||
				strings.Contains(hay, strings.ReplaceAll(trLow, "-", "_")) ||
				(len(trCompact) >= 3 && strings.Contains(strings.ReplaceAll(hay, ".", ""), strings.ReplaceAll(trCompact, ".", ""))) ||
				(len(trPrefix) >= 2 && containsWordToken(hay, trPrefix))) {
				return true
			}
			// Also allow distinctive milestone track codes (e.g. m4a/m4b/m4c/m3.5) on offloaded sub-workers whose title omits repo name
			if allowStandaloneCode && len(trPrefix) >= 3 && strings.HasPrefix(trPrefix, "m") {
				hasDigit := false
				for i := 1; i < len(trPrefix); i++ {
					if trPrefix[i] >= '0' && trPrefix[i] <= '9' {
						hasDigit = true
						break
					}
				}
				if hasDigit && containsWordToken(hay, trPrefix) {
					return true
				}
			}
			return false
		}

		activeTrackIndices := []int{}
		for i := range parsed.Tracks {
			tr := &parsed.Tracks[i]
			if tr.Status == "" {
				tr.Status = "IN_PROGRESS"
			}
			if tr.Status == "DONE" || tr.Status == "COMPLETED" {
				doneTracks++
			} else if tr.Status != "PAUSED" && tr.Status != "CANCELLED" {
				activeTracks++
				activeTrackIndices = append(activeTrackIndices, i)
			}
			wtDir := tr.Worktree
			// If milestone track has no static worktree path, discover a live Paseo session worktree matching this track
			if wtDir == "" {
				for _, s := range sessions {
					if s.Source != "paseo" || s.Cwd == "" {
						continue
					}
					hay := sessionSearchText(s)
					if matchTrackText(hay, tr.ID, tr.Branch, "", len(s.Campaigns) == 0) && strings.Contains(strings.ToLower(s.Cwd), "worktree") {
						if info, err := os.Stat(s.Cwd); err == nil && info.IsDir() {
							wtDir = s.Cwd
							tr.Worktree = s.Cwd
							break
						}
					}
				}
			}
			if wtDir == "" {
				wtDir = projDir
			}
			b, sha, subj, dt, ahead, dirty := probeGitDir(wtDir)
			if b != "" && wtDir != projDir {
				tr.Branch = b
			}
			tr.HeadSHA = sha
			tr.HeadSubject = subj
			tr.HeadDate = dt
			tr.AheadMain = ahead
			tr.DirtyCount = dirty
			tr.LatestReview = findLatestEngReview(wtDir)
			if tr.LatestReview != nil && (projReview == nil || tr.LatestReview.ReviewedAt > projReview.ReviewedAt) {
				rvCopy := *tr.LatestReview
				projReview = &rvCopy
			}

			for _, s := range sessions {
				if s.Status != "running" || s.Source != "paseo" {
					continue
				}
				hay := sessionSearchText(s)
				if matchTrackText(hay, tr.ID, tr.Branch, wtDir, len(s.Campaigns) == 0) {
					tr.RunningSession++
					seenProjSessions[s.ID] = true
					matchedTrackSessions[s.ID] = true
				}
			}
			for _, j := range runningJobs {
				if j.Status != "running" && j.Status != "queued" {
					continue
				}
				hay := jobSearchText(j)
				if matchTrackText(hay, tr.ID, tr.Branch, wtDir, false) {
					tr.GPUJobCount++
					seenProjJobs[j.ID] = true
					matchedTrackJobs[j.ID] = true
				}
			}
			for _, sc := range schedules {
				if strings.ToLower(sc.Status) != "active" {
					continue
				}
				hay := normalizeProjectText(sc.Name + " " + sc.PromptHint)
				if matchTrackText(hay, tr.ID, tr.Branch, wtDir, false) {
					tr.ScheduleIDs = append(tr.ScheduleIDs, sc.ID)
				}
			}
		}

		// Always capture project-level running sessions & GPU jobs (deduplicated) so coordinator / milestone workers are never missed
		projDirLow := normalizeProjectText(projDir)
		for _, s := range sessions {
			if s.Status != "running" {
				continue
			}
			// Never steal explicitly tagged research-campaign sessions into engineering projects
			if len(s.Campaigns) > 0 && (s.ResearchMode == "route-race" || s.ResearchMode == "parallel-fanout") {
				continue
			}
			hay := sessionSearchText(s)
			if matchesProjectAlias(hay, longAliases, tokenAliases) || strings.Contains(hay, projDirLow) {
				seenProjSessions[s.ID] = true
				// When the project has exactly one active track, attribute unmatched project-level running workers to it
				if len(activeTrackIndices) == 1 && !matchedTrackSessions[s.ID] {
					parsed.Tracks[activeTrackIndices[0]].RunningSession++
					matchedTrackSessions[s.ID] = true
				}
			}
		}
		for _, j := range runningJobs {
			if j.Status != "running" && j.Status != "queued" {
				continue
			}
			hay := jobSearchText(j)
			if matchesProjectAlias(hay, longAliases, tokenAliases) {
				seenProjJobs[j.ID] = true
				if len(activeTrackIndices) == 1 && !matchedTrackJobs[j.ID] {
					parsed.Tracks[activeTrackIndices[0]].GPUJobCount++
					matchedTrackJobs[j.ID] = true
				}
			}
		}
		totalRunAgents := len(seenProjSessions)
		totalGPU := len(seenProjJobs)

		upd := parsed.UpdatedAt
		if headDate != "" && headDate > upd {
			upd = headDate
		}
		for _, tr := range parsed.Tracks {
			if tr.HeadDate != "" && tr.HeadDate > upd {
				upd = tr.HeadDate
			}
		}

		title := ent.Name() + " 工程交付闭环"
		if activeTracks > 0 {
			title = ent.Name() + " 工程交付（" + strconv.Itoa(activeTracks) + " 轨并行）"
		} else if len(parsed.Tracks) > 0 {
			title = ent.Name() + " 工程交付（" + strconv.Itoa(len(parsed.Tracks)) + " 轨）"
		}
		out = append(out, liveEngineeringProject{
			ID:             "eng-" + slug,
			Slug:           slug,
			Title:          title,
			Autonomous:     autonomous,
			SourceType:     "roadmap",
			Owner:          parsed.Owner,
			Category:       "工程交付",
			RepoURL:        parsed.Repo,
			LocalPath:      projDir,
			NorthStar:      parsed.NorthStar,
			HeadBranch:     headBranch,
			HeadSHA:        headSHA,
			HeadSubject:    headSubject,
			HeadDate:       headDate,
			UpdatedAt:      upd,
			ActiveTracks:   activeTracks,
			DoneTracks:     doneTracks,
			RunningAgents:  totalRunAgents,
			ActiveGPUJobs:  totalGPU,
			Tracks:         parsed.Tracks,
			Milestones:     parsed.Milestones,
			LatestReview:   projReview,
			HandoffExcerpt: readShortMarkdownExcerpt(filepath.Join(projDir, "docs", "handoff.md"), 320),
		})
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Autonomous != out[j].Autonomous {
			return out[i].Autonomous
		}
		return out[i].UpdatedAt > out[j].UpdatedAt
	})
	return out
}

// readTeamEngineeringProjects pulls active team-led engineering tracks from Drover's synced Feishu cockpit `tracks` table.
// These are explicitly marked autonomous=false so they never show up as auto-running AI pipelines.
func readTeamEngineeringProjects(db *sql.DB, existing []liveEngineeringProject) []liveEngineeringProject {
	if db == nil {
		return nil
	}
	rows, err := db.Query(`
		SELECT id, domain, title, status, priority, owner, summary_metric, blocker, ddl, repo_path, links_json, meta_json, updated_at
		FROM tracks
		WHERE id LIKE 'fs-int-%' AND status NOT IN ('archived', 'done')
		ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, updated_at DESC
	`)
	if err != nil {
		return nil
	}
	defer rows.Close()

	existingSlugs := map[string]bool{}
	for _, p := range existing {
		if p.Slug != "" {
			existingSlugs[strings.ToLower(p.Slug)] = true
		}
	}

	out := []liveEngineeringProject{}
	for rows.Next() {
		var id, domain, title, status, priority, owner, summaryMetric, blocker, ddl, repoPath, linksJSON, metaJSON, updatedAt string
		if err := rows.Scan(&id, &domain, &title, &status, &priority, &owner, &summaryMetric, &blocker, &ddl, &repoPath, &linksJSON, &metaJSON, &updatedAt); err != nil {
			continue
		}
		lowTitle := strings.ToLower(title)
		lowDom := strings.ToLower(domain)
		// Exclude pure competitions, pure academic ablation tracks already on the research board, and non-engineering HR/marketing tracks
		if strings.Contains(lowTitle, "ecm2027") ||
			strings.Contains(title, "比赛线") ||
			strings.Contains(lowTitle, "intact / sadl") ||
			strings.Contains(domain, "招聘") ||
			strings.Contains(title, "招聘") ||
			strings.Contains(title, "宣发转化复盘") {
			continue
		}
		dup := false
		for sl := range existingSlugs {
			if len(sl) >= 4 && strings.Contains(lowTitle, sl) {
				dup = true
				break
			}
		}
		if dup {
			continue
		}

		var meta struct {
			FeishuDomain string `json:"feishu_domain"`
			FeishuStatus string `json:"feishu_status"`
			LastActive   string `json:"last_active"`
		}
		_ = json.Unmarshal([]byte(metaJSON), &meta)

		sourceURL := ""
		var links []struct {
			Label string `json:"label"`
			URL   string `json:"url"`
		}
		if json.Unmarshal([]byte(linksJSON), &links) == nil {
			for _, lk := range links {
				if lk.URL != "" {
					sourceURL = lk.URL
					if strings.Contains(lk.Label, "飞书总控台") {
						break
					}
				}
			}
		}

		cat := strings.TrimSpace(meta.FeishuDomain)
		if cat == "" {
			cat = strings.TrimSpace(strings.TrimPrefix(domain, "内部 · "))
		}
		if cat == "" || strings.Contains(lowDom, "内部") && cat == "" {
			cat = "团队工程"
		}
		stLabel := strings.TrimSpace(meta.FeishuStatus)
		if stLabel == "" {
			if status == "paused" {
				stLabel = "受阻 / 暂停"
			} else {
				stLabel = "团队推进中"
			}
		}
		upd := strings.TrimSpace(meta.LastActive)
		if upd == "" {
			upd = updatedAt
		}
		out = append(out, liveEngineeringProject{
			ID:            "eng-team-" + strings.TrimPrefix(id, "fs-int-"),
			Slug:          strings.TrimPrefix(id, "fs-int-"),
			Title:         title,
			Autonomous:    false,
			SourceType:    "feishu_track",
			Owner:         owner,
			Category:      cat,
			Priority:      priority,
			StatusLabel:   stLabel,
			SummaryMetric: compactRunes(summaryMetric, 320),
			Blocker:       compactRunes(blocker, 240),
			DDL:           ddl,
			SourceURL:     sourceURL,
			LocalPath:     repoPath,
			NorthStar:     compactRunes(summaryMetric, 220),
			UpdatedAt:     upd,
			Tracks:        []liveEngineeringTrack{},
		})
	}
	return out
}
