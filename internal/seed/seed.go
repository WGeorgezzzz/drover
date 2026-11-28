package seed

import (
	"database/sql"
	"drover-v2/fixtures"
	"drover-v2/internal/store"
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

func Load(s *store.Store) error {
	cwd, _ := os.Getwd()
	if cwd == "" {
		cwd = "."
	}
	var data map[string][]store.Row
	if e := json.Unmarshal(fixtures.Seed, &data); e != nil {
		return e
	}
	return s.Tx(func(tx *sql.Tx) error {
		for _, t := range []string{"hosts", "workspaces", "tracks", "tasks", "inbox_items", "ablation_studies", "quota_snapshots"} {
			for _, r := range data[t] {
				if t == "quota_snapshots" {
					r["captured_at"] = store.Now()
				}
				if _, e := s.Upsert(tx, t, r, true); e != nil {
					return e
				}
				if arms, ok := r["arms"].([]any); ok {
					for _, a := range arms {
						arm := store.Row(a.(map[string]any))
						arm["study_id"] = r["id"]
						if _, e := s.Upsert(tx, "ablation_arms", arm, true); e != nil {
							return e
						}
					}
				}
			}
		}
		for _, study := range data["ablation_studies"] {
			sid := "session-" + study.S("id")
			r, err := s.Upsert(tx, "sessions", store.Row{"id": sid, "title": study.S("dataset_task"), "track_id": study["track_id"], "provider": "mock", "cwd": cwd, "host_id": "host-local"}, true)
			if err != nil {
				return err
			}
			summary := fmt.Sprintf("**种子快照 · 研究记录**\n\n%s\n\n%s\n\n基线 %s，最优 %s（%s）。", study.S("eval_protocol"), study.S("takeaways"), study.S("baseline_score"), study.S("sota_score"), study.S("delta_text"))
			if _, err = s.Upsert(tx, "session_messages", store.Row{"id": "message-" + sid, "session_id": r["id"], "role": "assistant", "content": summary}, true); err != nil {
				return err
			}
		}
		r, e := s.Upsert(tx, "sessions", store.Row{"id": "session-workbench", "cwd": cwd, "provider": "mock", "title": "Drover v2 · 工作台验收", "track_id": "trk-drover-v2", "host_id": "host-local"}, true)
		if e != nil {
			return e
		}
		_, e = s.Upsert(tx, "session_messages", store.Row{"id": "message-workbench", "session_id": r["id"], "role": "system", "content": "本会话使用 Mock。可以发送消息验证流式输出，或输入 [APPROVAL] 体验审批。"}, true)
		if e != nil {
			return e
		}
		// Older fixture sessions predate workspace directories; preserve operator edits.
		for _, ws := range data["workspaces"] {
			id := "session-workbench"
			if ws.S("id") == "ws-lab" {
				for _, study := range data["ablation_studies"] {
					if _, e = tx.Exec("UPDATE sessions SET cwd=? WHERE id=? AND cwd='' AND host_id='host-local'", ws.S("path"), "session-"+study.S("id")); e != nil {
						return e
					}
				}
			} else if _, e = tx.Exec("UPDATE sessions SET cwd=? WHERE id=? AND cwd='' AND host_id='host-local'", ws.S("path"), id); e != nil {
				return e
			}
		}
		var summary strings.Builder
		summary.WriteString("### 研究进展 · 种子快照\n\n")
		for _, study := range data["ablation_studies"] {
			fmt.Fprintf(&summary, "- **%s** · %s，Δ %s。\n", study.S("dataset_task"), study.S("sota_score"), study.S("delta_text"))
		}
		summary.WriteString("\n### 待我处理\n\n")
		for _, task := range data["tasks"] {
			if task.S("ball_owner") == "me" {
				fmt.Fprintf(&summary, "- **%s** · %s\n", task.S("priority"), task.S("title"))
			}
		}
		_, e = s.Upsert(tx, "session_messages", store.Row{"id": "message-workbench-snapshot", "session_id": r["id"], "role": "assistant", "content": summary.String()}, true)
		return e
	})
}
