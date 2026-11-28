package hub

import (
	"database/sql"
	"errors"
	"fmt"
	"log"
	"strconv"
	"strings"
	"time"

	"drover-v2/internal/runner"
	"drover-v2/internal/store"
)

func nextRun(minutes string) string {
	n, _ := strconv.Atoi(minutes)
	return time.Now().UTC().Add(time.Duration(n) * time.Minute).Format("2006-01-02T15:04:05.000000000Z")
}

// Resolve the execution context in the same transaction as dispatch. A host's
// policy or a workspace binding can change after the schedule was created.
func scheduleTarget(tx *sql.Tx, v Row) (Row, error) {
	var target Row
	var err error
	switch v.S("kind") {
	case "heartbeat":
		target, err = store.Get(tx, "sessions", v.S("session_id"))
		if err == nil && target.S("status") == "archived" {
			return nil, errors.New("session is archived")
		}
	case "new_session":
		ws, e := store.Get(tx, "workspaces", v.S("workspace_id"))
		if e != nil {
			return nil, e
		}
		if !runner.Known(v.S("provider")) {
			return nil, errors.New("unknown provider")
		}
		host := ws.S("host_id")
		if v.S("host_id") != "" && host != v.S("host_id") {
			return nil, errors.New("workspace belongs to another host")
		}
		target = Row{"title": v["name"], "cwd": ws["path"], "host_id": host, "provider": v["provider"], "model": v.S("model")}
	default:
		return nil, errors.New("unknown schedule kind")
	}
	if err != nil {
		return nil, err
	}
	if host := target.S("host_id"); host != "" {
		h, e := store.Get(tx, "hosts", host)
		if e != nil {
			return nil, e
		}
		if e = runner.Guard(h); e != nil {
			return nil, e
		}
	}
	return target, nil
}

func (h *Hub) SaveSchedule(id string, b Row) (Row, error) {
	var saved Row
	err := h.S.Tx(func(tx *sql.Tx) error {
		v := Row{"enabled": 1, "provider": "mock", "interval_minutes": 30}
		if id != "" {
			var e error
			v, e = store.Get(tx, "schedules", id)
			if e != nil {
				return e
			}
		}
		for k, val := range b.Pick("name", "kind", "session_id", "workspace_id", "host_id", "provider", "model", "prompt", "interval_minutes", "enabled") {
			v[k] = val
		}
		n, e := strconv.Atoi(v.S("interval_minutes"))
		if e != nil || n < 1 || n > 525600 {
			return errors.New("interval must be 1–525600 whole minutes")
		}
		if strings.TrimSpace(v.S("prompt")) == "" || strings.TrimSpace(v.S("name")) == "" {
			return errors.New("name and prompt are required")
		}
		if v.S("kind") == "heartbeat" {
			v["workspace_id"], v["host_id"] = nil, nil
		} else {
			v["session_id"] = nil
		}
		if _, e = scheduleTarget(tx, v); e != nil {
			return e
		}
		if id == "" || b["interval_minutes"] != nil || b["enabled"] != nil {
			v["next_run_at"] = nextRun(v.S("interval_minutes"))
		}
		saved, e = h.S.Write(tx, "schedules", id, v)
		return e
	})
	if err == nil {
		h.Event("schedule.updated", saved)
	}
	return saved, err
}

func (h *Hub) RunSchedule(id string, dueOnly bool) (Row, error) {
	var queued Row
	var dispatchErr error
	err := h.S.Tx(func(tx *sql.Tx) error {
		v, e := store.Get(tx, "schedules", id)
		if e != nil {
			return e
		}
		if dueOnly && (v.S("enabled") != "1" || v.S("next_run_at") > store.Now()) {
			return nil
		}
		target, e := scheduleTarget(tx, v)
		if e != nil {
			dispatchErr = e
		} else {
			if v.S("kind") == "new_session" {
				target, e = h.S.Write(tx, "sessions", "", target)
				if e != nil {
					return e
				}
			}
			queued, e = h.Queue(tx, target.S("id"), v.S("prompt"), "queued")
			if e != nil {
				return e
			}
		}
		status := "queued"
		if dispatchErr != nil {
			status = fmt.Sprint(dispatchErr)
		}
		_, e = h.S.Write(tx, "schedules", id, Row{"last_run_at": store.Now(), "last_status": status, "next_run_at": nextRun(v.S("interval_minutes"))})
		return e
	})
	if err != nil {
		return nil, err
	}
	if queued != nil {
		h.Event("session.updated", queued)
		h.Wake(queued.S("session_id"))
	}
	h.Event("schedule.updated", Row{"id": id})
	return queued, dispatchErr
}

func (h *Hub) startScheduler() {
	h.wg.Add(1)
	go func() {
		defer h.wg.Done()
		tick := time.NewTicker(15 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-h.done:
				return
			case <-tick.C:
				due, e := store.List(h.S.DB, "SELECT id FROM schedules WHERE enabled=1 AND next_run_at<=?", store.Now())
				if e != nil {
					log.Print(e)
					continue
				}
				for _, v := range due {
					if _, e := h.RunSchedule(v.S("id"), true); e != nil {
						log.Print("schedule ", v.S("id"), ": ", e)
					}
				}
			}
		}
	}()
}
