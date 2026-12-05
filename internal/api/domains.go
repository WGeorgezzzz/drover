package api

import (
	"database/sql"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"errors"
	"fmt"
	"net/http"
	"strings"
)

func (s *Server) domainRoutes() {
	s.listing("tracks", "tracks", ",(SELECT count(*) FROM tasks WHERE track_id=tracks.id AND status NOT IN ('done','cancelled')) open_tasks_count,(SELECT count(*) FROM sessions WHERE track_id=tracks.id AND status IN ('running','needs_approval')) active_sessions_count,(SELECT count(*) FROM ablation_studies WHERE track_id=tracks.id) studies_count", "domain status", "priority,created_at")
	s.crud("tracks", "tracks", "track.updated", "domain title status priority owner summary_metric blocker ddl repo_path host_id links_json meta_json", true, true)
	s.listing("tasks", "tasks", ",(SELECT title FROM tracks WHERE id=tasks.track_id) track_title,(SELECT status FROM sessions WHERE id=tasks.session_id) session_status", "ball_owner status track_id priority category", "priority,due_date,title")
	s.crud("tasks", "tasks", "task.updated", "title track_id status priority ball_owner assignee category next_step due_date source_type source_ref source_url meta_json", true, true)
	s.listing("hosts", "hosts", "", "gpu_tier policy", "rowid")
	s.crud("hosts", "hosts", "host.updated", "id name mode policy endpoint ssh_alias os gpu_tier status", true, false)
	s.route("POST "+prefix+"/hosts/{id}/heartbeat", func(r *http.Request, b Row) (any, error) {
		id := r.PathValue("id")
		host, e := store.Get(s.S.DB, "hosts", id)
		if e != nil {
			return nil, e
		}
		if e = runner.Guard(host); e != nil {
			return nil, e
		}
		v := b.Pick("status", "gpus", "gpus_json", "endpoint")
		v["last_seen_at"] = store.Now()
		row, e := s.S.Write(s.S.DB, "hosts", id, v)
		if e == nil {
			s.recordExternalCollection("gpu", row.S("last_seen_at"))
			s.H.Event("host.updated", row)
		}
		return row, e
	})
	s.route("GET "+prefix+"/quota", func(r *http.Request, b Row) (any, error) {
		return store.List(s.S.DB, `SELECT id,provider,account_label,window_label,used_pct,remaining_text,reset_at,captured_at,
			CASE WHEN stale=1 OR julianday('now')-julianday(captured_at)>1.0/48 THEN 1 ELSE 0 END stale
			FROM (SELECT *,row_number() OVER(PARTITION BY provider,account_label ORDER BY CASE WHEN id LIKE 'qt-%' THEN 1 ELSE 0 END, captured_at DESC, rowid DESC) rank FROM quota_snapshots) q
			WHERE rank=1
			  AND NOT (q.window_label LIKE '本地 CLI 活跃统计%' AND EXISTS (
			    SELECT 1 FROM quota_snapshots r
			    WHERE r.provider = q.provider AND r.id NOT LIKE 'qt-%' AND r.window_label NOT LIKE '本地 CLI 活跃统计%'
			  ))
			ORDER BY provider`)
	})
	s.route("POST "+prefix+"/quota/snapshot", func(r *http.Request, b Row) (any, error) {
		row, e := s.S.Write(s.S.DB, "quota_snapshots", "", b.Pick("provider", "account_label", "window_label", "used_pct", "remaining_text", "reset_at", "stale", "captured_at"))
		if e == nil {
			if row.S("window_label") != "手动校准" {
				s.recordExternalCollection("quota", row.S("captured_at"))
			}
			s.H.Event("quota.updated", row)
		}
		return row, e
	})
	s.listing("ablation/studies", "ablation_studies", ",(SELECT count(*) FROM ablation_arms WHERE study_id=ablation_studies.id) arms_count,(SELECT count(*) FROM ablation_arms WHERE study_id=ablation_studies.id AND status='running') running_arms_count,(SELECT count(*) FROM ablation_arms WHERE study_id=ablation_studies.id AND status='failed') failed_arms_count,COALESCE((SELECT MAX(run_date) FROM ablation_arms WHERE study_id=ablation_studies.id), '') latest_run_date", "track_id status", "COALESCE((SELECT MAX(run_date) FROM ablation_arms WHERE study_id=ablation_studies.id), '') DESC, updated_at DESC, rowid DESC")
	s.crud("ablation/studies", "ablation_studies", "ablation.updated", "id track_id dataset_task eval_protocol sota_arm sota_score baseline_arm baseline_score delta_text owner takeaways status", true, true)
	s.crud("ablation/arms", "ablation_arms", "ablation.updated", "id study_id parent_arm_id arm_name single_change primary_metric aux_metric delta_vs_baseline seeds_done seeds_total seed_details_json status confound_warning host_id data_source artifacts_json owner run_date", true, true)
	s.route("GET "+prefix+"/ablation/studies/{id}/arms", func(r *http.Request, b Row) (any, error) {
		return store.List(s.S.DB, "SELECT * FROM ablation_arms WHERE study_id=? ORDER BY run_date DESC, rowid DESC", r.PathValue("id"))
	})
	s.route("POST "+prefix+"/ablation/sync", s.syncStudies)
	s.route("POST "+prefix+"/board/sync", s.syncBoard)
	s.listing("inbox", "inbox_items", "", "source triage_status topic kind priority ai_organized", "occurred_at DESC")
	s.route("GET "+prefix+"/inbox/{id}", func(r *http.Request, b Row) (any, error) {
		return store.Get(s.S.DB, "inbox_items", r.PathValue("id"))
	})
	s.crud("inbox", "inbox_items", "inbox.updated", "triage_status topic digest kind priority ai_organized tags_json meta_json", false, false)
	s.route("POST "+prefix+"/ingest", s.ingest)
	s.route("POST "+prefix+"/inbox/{id}/convert-task", s.convert)
	s.listing("learn", "learning_items", "", "source category status priority sender channel", "CASE status WHEN 'learning' THEN 0 WHEN 'to_learn' THEN 1 WHEN 'learned' THEN 2 ELSE 3 END, priority, occurred_at DESC")
	s.route("GET "+prefix+"/learn/{id}", func(r *http.Request, b Row) (any, error) {
		return store.Get(s.S.DB, "learning_items", r.PathValue("id"))
	})
	s.crud("learn", "learning_items", "learn.updated", "source source_key category gap_focus status priority title summary notes url channel sender tags_json meta_json occurred_at", true, true)
	s.route("POST "+prefix+"/learn/ingest", s.learnIngest)
	for _, kind := range []string{"tasks", "ablation/arms"} {
		s.route("POST "+prefix+"/"+kind+"/{id}/dispatch", func(r *http.Request, b Row) (any, error) {
			var row Row
			e := s.S.Tx(func(tx *sql.Tx) error {
				var task Row
				var e error
				if kind == "tasks" {
					task, e = store.Get(tx, "tasks", r.PathValue("id"))
				} else {
					arm, err := store.Get(tx, "ablation_arms", r.PathValue("id"))
					if err != nil {
						return err
					}
					study, err := store.Get(tx, "ablation_studies", arm.S("study_id"))
					if err != nil {
						return err
					}
					action, ok := map[string]string{"fill_seeds": "补跑缺失 Seed", "debug_failure": "排查失败", "new_ablation": "新建消融"}[b.S("action")]
					if !ok {
						return errors.New("invalid research action")
					}
					title := action + " · " + arm.S("arm_name")
					prompt := fmt.Sprintf("%s\n任务 %s\n协议 %s\n改动 %s\nΔ %s\nSeed %s/%s %s\n来源 %s\n%s", title, study.S("dataset_task"), study.S("eval_protocol"), arm.S("single_change"), arm.S("delta_vs_baseline"), arm.S("seeds_done"), arm.S("seeds_total"), arm.S("seed_details_json"), arm.S("data_source"), b.S("extra_prompt"))
					task, e = s.S.Write(tx, "tasks", "", Row{"title": title, "track_id": study["track_id"], "category": "research", "source_type": "research", "source_ref": arm["id"], "next_step": prompt})
					b["arm_id"] = arm["id"]
					b["host_id"] = value(b.S("host_id"), arm.S("host_id"))
					b["prompt"] = prompt
				}
				if e != nil {
					return e
				}
				row, e = s.dispatch(r, tx, b, task)
				return e
			})
			if e == nil {
				s.created(row)
			}
			return row, e
		})
	}
}
func (s *Server) dispatch(r *http.Request, tx *sql.Tx, b, task Row) (Row, error) {
	v := b.Pick("provider", "model", "host_id", "cwd", "create_worktree", "arm_id")
	v["task_id"] = task["id"]
	v["track_id"] = task["track_id"]
	v["title"] = task["title"]
	v["initial_prompt"] = value(b.S("prompt"), strings.TrimSpace(task.S("title")+"\n"+task.S("next_step")))
	return s.create(r.Context(), tx, v)
}
func (s *Server) ingest(r *http.Request, b Row) (any, error) {
	inserted, updated := 0, 0
	hasAutoSource := false
	items, ok := b["items"].([]any)
	if !ok {
		return nil, errors.New("items must be an array")
	}
	e := s.S.Tx(func(tx *sql.Tx) error {
		for _, item := range items {
			m, ok := item.(map[string]any)
			if !ok {
				return errors.New("invalid item")
			}
			v := Row(m).Pick("source", "source_key", "channel", "sender", "title", "body", "url", "topic", "digest", "kind", "priority", "ai_organized", "tags_json", "meta_json", "occurred_at")
			if err := required(v, "source", "source_key", "title"); err != nil {
				return err
			}
			if v.S("source") != "manual" {
				hasAutoSource = true
			}
			var id string
			e := tx.QueryRow("SELECT id FROM inbox_items WHERE source_key=?", v["source_key"]).Scan(&id)
			if e == sql.ErrNoRows {
				inserted++
			} else if e != nil {
				return e
			} else {
				updated++
			}
			if _, e = s.S.Write(tx, "inbox_items", id, v); e != nil {
				return e
			}
		}
		return nil
	})
	if e == nil {
		if hasAutoSource {
			s.recordExternalCollection("infohub")
		}
		s.H.Event("inbox.updated", Row{"inserted": inserted, "updated": updated})
	}
	return Row{"inserted": inserted, "updated": updated}, e
}
func (s *Server) learnIngest(r *http.Request, b Row) (any, error) {
	inserted, updated, skipped := 0, 0, 0
	hasAutoSource := false
	ids := []string{}
	items, ok := b["items"].([]any)
	if !ok {
		return nil, errors.New("items must be an array")
	}
	force := b["force"] == true
	e := s.S.Tx(func(tx *sql.Tx) error {
		for _, item := range items {
			m, ok := item.(map[string]any)
			if !ok {
				return errors.New("invalid learning item")
			}
			v := Row(m).Pick("source", "source_key", "category", "gap_focus", "status", "priority", "title", "summary", "notes", "url", "channel", "sender", "tags_json", "tags", "meta_json", "meta", "occurred_at")
			if err := required(v, "source_key", "title"); err != nil {
				return err
			}
			if v.S("source") == "" {
				v["source"] = "manual"
			}
			if v.S("source") != "manual" {
				hasAutoSource = true
			}
			if strings.TrimSpace(v.S("occurred_at")) == "" {
				delete(v, "occurred_at")
			}
			var id, oldStatus, oldNotes, oldMeta string
			e := tx.QueryRow("SELECT id,status,notes,meta_json FROM learning_items WHERE source_key=?", v["source_key"]).Scan(&id, &oldStatus, &oldNotes, &oldMeta)
			if e == sql.ErrNoRows {
				inserted++
				row, err := s.S.Write(tx, "learning_items", "", v)
				if err != nil {
					return err
				}
				ids = append(ids, row.S("id"))
				continue
			} else if e != nil {
				return e
			}
			ids = append(ids, id)
			// Existing record: never overwrite user progress (learning/learned/archived), personal notes, or curated edits unless force=true.
			if !force {
				if oldStatus != "" && oldStatus != "to_learn" {
					delete(v, "status")
				}
				if strings.Contains(oldMeta, `"curated":true`) || strings.Contains(oldMeta, `"user_edited":true`) {
					skipped++
					continue
				}
				if strings.TrimSpace(oldNotes) != "" && len(strings.TrimSpace(v.S("notes"))) <= len(strings.TrimSpace(oldNotes)) {
					delete(v, "notes")
				}
			}
			updated++
			if _, e = s.S.Write(tx, "learning_items", id, v); e != nil {
				return e
			}
		}
		return nil
	})
	if e == nil {
		if hasAutoSource {
			s.recordExternalCollection("learn")
		}
		s.H.Event("learn.updated", Row{"inserted": inserted, "updated": updated, "skipped": skipped})
	}
	return Row{"inserted": inserted, "updated": updated, "skipped": skipped, "ids": ids}, e
}
func (s *Server) convert(r *http.Request, b Row) (any, error) {
	var task, session Row
	e := s.S.Tx(func(tx *sql.Tx) error {
		item, e := store.Get(tx, "inbox_items", r.PathValue("id"))
		if e != nil {
			return e
		}
		if id := item.S("converted_task_id"); id != "" {
			task, e = store.Get(tx, "tasks", id)
			if e != nil {
				return e
			}
		} else {
			v := b.Pick("track_id", "priority", "ball_owner", "next_step", "due_date")
			v["title"] = value(b.S("title"), item.S("title"))
			v["source_type"] = item["source"]
			v["source_ref"] = item["id"]
			v["source_url"] = item["url"]
			task, e = s.S.Write(tx, "tasks", "", v)
			if e != nil {
				return e
			}
			_, e = s.S.Write(tx, "inbox_items", item.S("id"), Row{"triage_status": "converted", "converted_task_id": task["id"]})
			if e != nil {
				return e
			}
		}
		if d, ok := b["dispatch_agent"].(map[string]any); ok && task.S("session_id") == "" {
			session, e = s.dispatch(r, tx, Row(d), task)
			if e == nil {
				task["session_id"] = session["id"]
				task["ball_owner"] = "agent"
				task["status"] = "in_progress"
			}
		}
		return e
	})
	if e == nil {
		s.H.Event("inbox.updated", task)
		s.H.Event("task.updated", task)
		if session != nil {
			s.created(session)
		}
	}
	return task, e
}
func (s *Server) syncStudies(r *http.Request, b Row) (any, error) {
	n := 0
	hasIntact, hasResearch := false, false
	e := s.S.Tx(func(tx *sql.Tx) error {
		var upsert func(string, any, string) error
		upsert = func(table string, raw any, parent string) error {
			items, ok := raw.([]any)
			if !ok {
				return errors.New("expected array")
			}
			for _, item := range items {
				m, ok := item.(map[string]any)
				if !ok {
					return errors.New("invalid record")
				}
				v := Row(m)
				if e := required(v, "id"); e != nil {
					return e
				}
				vid := v.S("id")
				if strings.HasPrefix(vid, "intact-") || strings.HasPrefix(vid, "ablation-") {
					hasIntact = true
				} else {
					hasResearch = true
				}
				if parent != "" {
					v["study_id"] = parent
				}
				if _, e := s.S.Upsert(tx, table, v, false); e != nil {
					return e
				}
				n++
				if children, ok := v["arms"]; ok && table == "ablation_studies" {
					if e := upsert("ablation_arms", children, v.S("id")); e != nil {
						return e
					}
				}
			}
			return nil
		}
		for _, p := range [][2]string{{"studies", "ablation_studies"}, {"arms", "ablation_arms"}} {
			if raw, ok := b[p[0]]; ok {
				if e := upsert(p[1], raw, ""); e != nil {
					return e
				}
			}
		}
		return nil
	})
	if e == nil {
		if hasIntact {
			s.recordExternalCollection("intact")
		}
		if hasResearch || (!hasIntact && n > 0) {
			s.recordExternalCollection("research")
		}
		s.H.Event("ablation.updated", Row{"synced": n})
	}
	return Row{"synced": n}, e
}
func (s *Server) syncBoard(r *http.Request, b Row) (any, error) {
	tracksSynced, tasksSynced := 0, 0
	e := s.S.Tx(func(tx *sql.Tx) error {
		upsertList := func(table string, raw any, counter *int) error {
			items, ok := raw.([]any)
			if !ok {
				return errors.New("expected array")
			}
			for _, item := range items {
				m, ok := item.(map[string]any)
				if !ok {
					return errors.New("invalid record")
				}
				v := Row(m)
				if e := required(v, "id"); e != nil {
					return e
				}
				if _, e := s.S.Upsert(tx, table, v, false); e != nil {
					return e
				}
				*counter++
			}
			return nil
		}
		if raw, ok := b["tracks"]; ok {
			if e := upsertList("tracks", raw, &tracksSynced); e != nil {
				return e
			}
		}
		if raw, ok := b["tasks"]; ok {
			if e := upsertList("tasks", raw, &tasksSynced); e != nil {
				return e
			}
		}
		return nil
	})
	if e == nil {
		if tracksSynced > 0 || tasksSynced > 0 {
			s.recordExternalCollection("cockpit")
		}
		if tracksSynced > 0 {
			s.H.Event("track.updated", Row{"synced": tracksSynced})
		}
		if tasksSynced > 0 {
			s.H.Event("task.updated", Row{"synced": tasksSynced})
		}
	}
	return Row{"tracks": tracksSynced, "tasks": tasksSynced}, e
}
