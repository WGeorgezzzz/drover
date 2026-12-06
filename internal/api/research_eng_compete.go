package api

import (
	"context"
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
	ID              string `json:"id"`
	Title           string `json:"title"`
	Status          string `json:"status"`
	Priority        string `json:"priority,omitempty"`
	CompletedCommit string `json:"completed_commit,omitempty"`
}

type liveEngineeringProject struct {
	ID             string                     `json:"id"`
	Slug           string                     `json:"slug"`
	Title          string                     `json:"title"`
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
	Repo       string
	NorthStar  string
	UpdatedAt  string
	Tracks     []liveEngineeringTrack
	Milestones []liveEngineeringMilestone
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
				}
			}
		}
	}
	flushTrack()
	flushMs()
	res.NorthStar = compactRunes(strings.Join(northParts, " "), 220)
	return res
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

		activeTracks := 0
		doneTracks := 0
		totalRunAgents := 0
		totalGPU := 0

		for i := range parsed.Tracks {
			tr := &parsed.Tracks[i]
			if tr.Status == "" {
				tr.Status = "IN_PROGRESS"
			}
			if tr.Status == "DONE" || tr.Status == "COMPLETED" {
				doneTracks++
			} else if tr.Status != "PAUSED" && tr.Status != "CANCELLED" {
				activeTracks++
			}
			wtDir := tr.Worktree
			if wtDir == "" {
				wtDir = projDir
			}
			b, sha, subj, dt, ahead, dirty := probeGitDir(wtDir)
			if b != "" {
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

			trLow := strings.ToLower(tr.ID)
			trSlug := slug + "-" + trLow
			wtLow := strings.ToLower(wtDir)
			for _, s := range sessions {
				if s.Status != "running" || s.Source != "paseo" {
					continue
				}
				hay := strings.ToLower(s.Title + " " + s.Cwd)
				if (wtDir != projDir && strings.Contains(hay, wtLow)) ||
					(strings.Contains(hay, slug) && strings.Contains(hay, trLow)) {
					tr.RunningSession++
				}
			}
			for _, j := range runningJobs {
				if j.Status != "running" && j.Status != "queued" {
					continue
				}
				hay := strings.ToLower(j.Session + " " + j.Job)
				if strings.Contains(hay, trSlug) ||
					(strings.Contains(hay, slug) && strings.Contains(hay, strings.ReplaceAll(trLow, "-", "_"))) ||
					(strings.Contains(hay, slug) && strings.Contains(hay, trLow)) {
					tr.GPUJobCount++
				}
			}
			for _, sc := range schedules {
				if strings.ToLower(sc.Status) != "active" {
					continue
				}
				hay := strings.ToLower(sc.Name + " " + sc.PromptHint)
				if strings.Contains(hay, slug) && strings.Contains(hay, trLow) {
					tr.ScheduleIDs = append(tr.ScheduleIDs, sc.ID)
				}
			}
			totalRunAgents += tr.RunningSession
			totalGPU += tr.GPUJobCount
		}

		// Also catch project-level running sessions/GPU jobs if no tracks declared or main-repo sessions exist
		if len(parsed.Tracks) == 0 {
			for _, s := range sessions {
				if s.Status == "running" && strings.Contains(strings.ToLower(s.Title+" "+s.Cwd), slug) {
					totalRunAgents++
				}
			}
			for _, j := range runningJobs {
				if (j.Status == "running" || j.Status == "queued") && strings.Contains(strings.ToLower(j.Session+" "+j.Job), slug) {
					totalGPU++
				}
			}
		}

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
		if len(parsed.Tracks) > 0 {
			title = ent.Name() + " 工程交付（" + strconv.Itoa(len(parsed.Tracks)) + " 轨并行）"
		}
		out = append(out, liveEngineeringProject{
			ID:             "eng-" + slug,
			Slug:           slug,
			Title:          title,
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
		return out[i].UpdatedAt > out[j].UpdatedAt
	})
	return out
}
