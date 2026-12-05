package api

import (
	"database/sql"
	"os"
	"strings"
	"time"
)

func parseAnyTimestamp(raw string) (time.Time, bool) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return time.Time{}, false
	}
	for _, layout := range []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02 15:04:05.999999999Z07:00",
		"2006-01-02 15:04:05Z07:00",
		"2006-01-02 15:04:05",
		"2006-01-02T15:04:05",
	} {
		if t, err := time.Parse(layout, s); err == nil {
			return t.UTC(), true
		}
	}
	return time.Time{}, false
}

func latestTimestamp(values ...string) string {
	var best time.Time
	has := false
	for _, v := range values {
		t, ok := parseAnyTimestamp(v)
		if !ok {
			continue
		}
		if !has || t.After(best) {
			best = t
			has = true
		}
	}
	if !has {
		return ""
	}
	return best.UTC().Format(time.RFC3339)
}

func queryScalarTimestamp(db *sql.DB, query string, args ...any) string {
	if db == nil {
		return ""
	}
	var raw sql.NullString
	if err := db.QueryRow(query, args...).Scan(&raw); err != nil || !raw.Valid {
		return ""
	}
	return latestTimestamp(raw.String)
}

func fileModTimestamp(path string) string {
	p := strings.TrimSpace(path)
	if p == "" {
		return ""
	}
	info, err := os.Stat(p)
	if err != nil {
		return ""
	}
	return info.ModTime().UTC().Format(time.RFC3339)
}

func researchLiveSnapshotTime() string {
	researchLiveMu.Lock()
	at := researchLiveAt
	researchLiveMu.Unlock()
	if !at.IsZero() {
		return at.UTC().Format(time.RFC3339)
	}
	p := os.Getenv("DROVER_LIVE_GPU_JOBS_FILE")
	if p == "" {
		p = "/opt/drover/live_gpu_jobs.json"
	}
	return fileModTimestamp(p)
}

type freshnessDetail struct {
	Label   string `json:"label"`
	At      string `json:"at"`
	Running bool   `json:"running,omitempty"`
}

func compactDetails(items ...freshnessDetail) []freshnessDetail {
	out := make([]freshnessDetail, 0, len(items))
	for _, it := range items {
		if it.At != "" || it.Running {
			out = append(out, it)
		}
	}
	return out
}

func (s *Server) pageFreshness() map[string]Row {
	var db *sql.DB
	if s != nil && s.S != nil {
		db = s.S.DB
	}

	cInfohub := s.collectorSnapshot("infohub")
	cCockpit := s.collectorSnapshot("cockpit")
	cLearn := s.collectorSnapshot("learn")
	cResearch := s.collectorSnapshot("research")
	cIntact := s.collectorSnapshot("intact")
	cGPU := s.collectorSnapshot("gpu")
	cQuota := s.collectorSnapshot("quota")

	// 1. / (Paseo 工作台)
	paseoAt := paseoStatusUpdatedAt()

	// 2. /inbox (信息汇总)
	inboxAutoAt := queryScalarTimestamp(db, "SELECT COALESCE(MAX(ingested_at), '') FROM inbox_items WHERE source != 'manual'")
	if inboxAutoAt == "" {
		inboxAutoAt = queryScalarTimestamp(db, "SELECT COALESCE(MAX(ingested_at), '') FROM inbox_items")
	}
	inboxAt := latestTimestamp(cInfohub.LastOKAt, inboxAutoAt)

	// 3. /board (项目看板)
	boardAutoAt := queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM tracks WHERE id LIKE 'fs-%'")
	if boardAutoAt == "" {
		boardAutoAt = queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM tracks")
	}
	boardAt := latestTimestamp(cCockpit.LastOKAt, boardAutoAt)

	// 4. /tasks (任务与待办)
	tasksAutoAt := queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM tasks WHERE source_type != 'manual'")
	if tasksAutoAt == "" {
		tasksAutoAt = queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM tasks")
	}
	summaryAt := fileModTimestamp(os.Getenv("DROVER_DAILY_SUMMARY_PATH"))
	tasksAt := latestTimestamp(cCockpit.LastOKAt, tasksAutoAt, summaryAt)

	// 5. /learn (待学清单)
	learnAutoIng := queryScalarTimestamp(db, "SELECT COALESCE(MAX(ingested_at), '') FROM learning_items WHERE source != 'manual'")
	learnAutoUpd := queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM learning_items WHERE source != 'manual'")
	learnEntryUpd := queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM learning_entries WHERE source != 'manual'")
	learnDBAt := latestTimestamp(learnAutoIng, learnAutoUpd, learnEntryUpd)
	if learnDBAt == "" {
		learnDBAt = latestTimestamp(
			queryScalarTimestamp(db, "SELECT COALESCE(MAX(ingested_at), '') FROM learning_items"),
			queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM learning_items"),
		)
	}
	learnAt := latestTimestamp(cLearn.LastOKAt, learnDBAt)

	// 6. /research (研究进展)
	researchDBAt := latestTimestamp(
		queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_studies WHERE id LIKE 'rsi-%'"),
		queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_arms WHERE id LIKE 'rsi-%'"),
	)
	intactDBAt := latestTimestamp(
		queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_studies WHERE id NOT LIKE 'rsi-%'"),
		queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_arms WHERE id LIKE 'intact-%'"),
	)
	researchSyncAt := latestTimestamp(cResearch.LastOKAt, researchDBAt)
	intactSyncAt := latestTimestamp(cIntact.LastOKAt, intactDBAt)
	researchLiveAtStr := researchLiveSnapshotTime()
	researchAt := latestTimestamp(researchSyncAt, intactSyncAt)
	if researchAt == "" {
		researchAt = latestTimestamp(
			queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_studies"),
			queryScalarTimestamp(db, "SELECT COALESCE(MAX(updated_at), '') FROM ablation_arms"),
			researchLiveAtStr,
		)
	}

	// 7. /fleet (算力与额度)
	hostsSeenAt := queryScalarTimestamp(db, "SELECT COALESCE(MAX(last_seen_at), '') FROM hosts")
	quotaCapAt := queryScalarTimestamp(db, "SELECT COALESCE(MAX(captured_at), '') FROM quota_snapshots")
	gpuAt := latestTimestamp(cGPU.LastOKAt, hostsSeenAt)
	quotaAt := latestTimestamp(cQuota.LastOKAt, quotaCapAt)
	fleetAt := latestTimestamp(gpuAt, quotaAt)

	return map[string]Row{
		"/": {
			"at":      paseoAt,
			"source":  "Paseo 状态同步",
			"running": false,
		},
		"/inbox": {
			"at":      inboxAt,
			"source":  "InfoHub / 消息采集",
			"running": cInfohub.Running,
			"details": compactDetails(
				freshnessDetail{Label: "InfoHub 采集", At: latestTimestamp(cInfohub.LastOKAt), Running: cInfohub.Running},
				freshnessDetail{Label: "最新入库", At: inboxAutoAt},
			),
		},
		"/board": {
			"at":      boardAt,
			"source":  "飞书总控台同步",
			"running": cCockpit.Running,
			"details": compactDetails(
				freshnessDetail{Label: "飞书总控台同步", At: latestTimestamp(cCockpit.LastOKAt), Running: cCockpit.Running},
				freshnessDetail{Label: "主线最新更新", At: boardAutoAt},
			),
		},
		"/tasks": {
			"at":      tasksAt,
			"source":  "飞书待办 & 巡检同步",
			"running": cCockpit.Running,
			"details": compactDetails(
				freshnessDetail{Label: "飞书待办同步", At: latestTimestamp(cCockpit.LastOKAt, tasksAutoAt), Running: cCockpit.Running},
				freshnessDetail{Label: "每日巡检简报", At: summaryAt},
			),
		},
		"/learn": {
			"at":      learnAt,
			"source":  "学习资料采集",
			"running": cLearn.Running,
			"details": compactDetails(
				freshnessDetail{Label: "自动资料采集", At: latestTimestamp(cLearn.LastOKAt), Running: cLearn.Running},
				freshnessDetail{Label: "最新资料同步", At: learnDBAt},
			),
		},
		"/research": {
			"at":      researchAt,
			"source":  "研究进展 & INTACT 同步",
			"running": cResearch.Running || cIntact.Running,
			"details": compactDetails(
				freshnessDetail{Label: "研究进展同步", At: researchSyncAt, Running: cResearch.Running},
				freshnessDetail{Label: "INTACT 消融表", At: intactSyncAt, Running: cIntact.Running},
				freshnessDetail{Label: "实时算力/会话", At: researchLiveAtStr},
			),
		},
		"/fleet": {
			"at":       fleetAt,
			"gpu_at":   gpuAt,
			"quota_at": quotaAt,
			"source":   "GPU 算力 & 模型额度采集",
			"running":  cGPU.Running || cQuota.Running,
			"details": compactDetails(
				freshnessDetail{Label: "GPU 算力采集", At: gpuAt, Running: cGPU.Running},
				freshnessDetail{Label: "模型额度采集", At: quotaAt, Running: cQuota.Running},
			),
		},
	}
}
