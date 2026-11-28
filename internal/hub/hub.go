package hub

import (
	"context"
	"database/sql"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"errors"
	"fmt"
	"github.com/gorilla/websocket"
	"net/http"
	"sync"
	"time"
)

type Row = store.Row
type Hub struct {
	S       *store.Store
	mu      sync.Mutex
	workers map[string]context.CancelFunc
	done    chan struct{}
	closed  bool
	wg      sync.WaitGroup
	bus     sync.Mutex
	subs    map[chan Row]bool
}

func New(s *store.Store) (*Hub, error) {
	h := &Hub{S: s, done: make(chan struct{}), workers: map[string]context.CancelFunc{}, subs: map[chan Row]bool{}}
	e := s.Tx(func(tx *sql.Tx) error {
		_, e := tx.Exec("UPDATE tasks SET ball_owner='me' WHERE session_id IN (SELECT id FROM sessions WHERE status IN ('running','needs_approval')); UPDATE sessions SET status='error', last_error='Interrupted turn; review before resuming',queue_paused=1 WHERE status IN ('running','needs_approval'); UPDATE session_queue SET status='cancelled' WHERE status='running'; UPDATE approvals SET status='denied',resolved_at=CURRENT_TIMESTAMP WHERE status='pending'")
		return e
	})
	if e != nil {
		return nil, e
	}
	rows, e := store.List(s.DB, "SELECT DISTINCT session_id FROM session_queue WHERE status='pending'")
	for _, r := range rows {
		h.Wake(r.S("session_id"))
	}
	if e == nil {
		h.startScheduler()
	}
	return h, e
}
func (h *Hub) Close() {
	h.mu.Lock()
	if !h.closed {
		close(h.done)
	}
	h.closed = true
	for _, cancel := range h.workers {
		cancel()
	}
	h.mu.Unlock()
	h.wg.Wait()
}
func (h *Hub) Event(kind string, data any) {
	h.bus.Lock()
	defer h.bus.Unlock()
	for c := range h.subs {
		select {
		case c <- Row{"type": kind, "payload": data, "ts": store.Now()}:
		default:
			delete(h.subs, c)
			close(c)
		}
	}
}
func (h *Hub) Socket(w http.ResponseWriter, r *http.Request) {
	u := websocket.Upgrader{}
	conn, e := u.Upgrade(w, r, nil)
	if e != nil {
		return
	}
	defer conn.Close()
	c := make(chan Row, 128)
	h.bus.Lock()
	h.subs[c] = true
	h.bus.Unlock()
	defer func() { h.bus.Lock(); delete(h.subs, c); h.bus.Unlock() }()
	done := make(chan struct{})
	go func() {
		defer close(done)
		conn.SetReadLimit(4096)
		for {
			if _, _, e := conn.ReadMessage(); e != nil {
				return
			}
		}
	}()
	for {
		select {
		case <-done:
			return
		case v, ok := <-c:
			if !ok {
				return
			}
			conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
			if conn.WriteJSON(v) != nil {
				return
			}
		}
	}
}
func (h *Hub) Queue(tx *sql.Tx, id, content, mode string) (Row, error) {
	if content == "" {
		return nil, errors.New("empty message")
	}
	q := "SELECT coalesce(max(position),0)+1 FROM session_queue WHERE session_id=? AND status='pending'"
	if mode == "steer" {
		q = "SELECT coalesce(min(position),0)-1 FROM session_queue WHERE session_id=? AND status='pending'"
	} else if mode != "send" && mode != "queued" {
		return nil, errors.New("invalid queue mode")
	}
	var pos int
	if e := tx.QueryRow(q, id).Scan(&pos); e != nil {
		return nil, e
	}
	return h.S.Write(tx, "session_queue", "", Row{"session_id": id, "content": content, "mode": mode, "position": pos})
}
func (h *Hub) Wake(id string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closed || h.workers[id] != nil {
		return
	}
	ctx, cancel := context.WithCancel(context.Background())
	h.workers[id] = cancel
	h.wg.Add(1)
	go func() {
		defer h.wg.Done()
		defer cancel()
		for ctx.Err() == nil {
			h.mu.Lock()
			s, q, e := h.claim(id)
			if e != nil || q == nil {
				delete(h.workers, id)
				h.mu.Unlock()
				return
			}
			h.mu.Unlock()
			h.turn(ctx, s, q)
		}
		h.mu.Lock()
		delete(h.workers, id)
		h.mu.Unlock()
		// A resume may have arrived while the cancelled worker was unwinding.
		h.Wake(id)
	}()
}
func (h *Hub) Stop(id string) error {
	h.mu.Lock()
	defer h.mu.Unlock()
	_, e := h.S.Write(h.S.DB, "sessions", id, Row{"queue_paused": 1})
	if c := h.workers[id]; c != nil {
		c()
	}
	h.Event("session.updated", Row{"id": id})
	return e
}
func (h *Hub) claim(id string) (s, q Row, e error) {
	e = h.S.Tx(func(tx *sql.Tx) error {
		var err error
		s, err = store.Get(tx, "sessions", id)
		if err != nil || s.S("queue_paused") == "1" || s.S("status") == "archived" {
			return err
		}
		qs, err := store.List(tx, "SELECT * FROM session_queue WHERE session_id=? AND status='pending' ORDER BY position,rowid LIMIT 1", id)
		if err != nil || len(qs) == 0 {
			return err
		}
		q = qs[0]
		if _, err = tx.Exec("UPDATE session_queue SET status='running' WHERE id=?", q["id"]); err != nil {
			return err
		}
		if _, err = tx.Exec("UPDATE sessions SET status='running',last_error='',updated_at=? WHERE id=?", store.Now(), id); err != nil {
			return err
		}
		_, err = h.S.Write(tx, "session_messages", "", Row{"session_id": id, "content": q["content"], "role": "user"})
		return err
	})
	return
}
func (h *Hub) turn(ctx context.Context, s, q Row) {
	id := s.S("id")
	h.Event("session.updated", s.Pick("id"))
	var host Row
	var e error
	if s.S("host_id") != "" {
		host, e = store.Get(h.S.DB, "hosts", s.S("host_id"))
	}
	var msg Row
	if e == nil {
		msg, e = h.S.Write(h.S.DB, "session_messages", "", Row{"id": q["id"], "session_id": id, "role": "assistant"})
	}
	content := ""
	prompt := q.S("content")
	if e == nil && s.S("parent_session_id") != "" && s.S("provider_session_id") == "" && s.S("provider") != "mock" {
		var summary string
		e = h.S.DB.QueryRow("SELECT coalesce((SELECT content FROM session_messages WHERE session_id=? AND role='system' ORDER BY rowid LIMIT 1), '')", id).Scan(&summary)
		prompt = summary + "\n\n" + prompt
	}
	calls := []Row{}
	if e == nil {
		e = runner.Run(ctx, host, runner.Request{Session: s, Content: prompt, TurnID: q.S("id")}, func(ev runner.Event) error {
			switch ev.Kind {
			case "text":
				content += ev.Text
			case "tool":
				calls = append(calls, ev.Data)
			case "resume":
				_, err := h.S.Write(h.S.DB, "sessions", id, Row{"provider_session_id": ev.Text})
				return err
			}
			_, err := h.S.Write(h.S.DB, "session_messages", msg.S("id"), Row{"content": content, "tool_calls_json": calls})
			if err == nil {
				h.Event("session.event", Row{"session_id": id, "message_id": msg["id"], "event": ev})
			}
			return err
		}, func() error { return h.approve(ctx, id) })
	}
	status, qs, detail := "idle", "done", ""
	if e != nil {
		status, qs, detail = "error", "cancelled", e.Error()
		if ctx.Err() != nil {
			status = "idle"
		}
	}
	err := h.S.Tx(func(tx *sql.Tx) error {
		if _, e := tx.Exec("UPDATE sessions SET status=?,last_error=?,updated_at=? WHERE id=?", status, detail, store.Now(), id); e != nil {
			return e
		}
		if _, e := tx.Exec("UPDATE session_queue SET status=?,updated_at=? WHERE id=?", qs, store.Now(), q["id"]); e != nil {
			return e
		}
		if source := q.S("source_session_id"); source != "" {
			summary := []rune(content)
			if len(summary) > 2000 {
				summary = summary[:2000]
			}
			if detail != "" {
				summary = []rune(detail)
			}
			_, err := h.S.Write(tx, "session_messages", "", Row{"session_id": source, "role": "tool", "content": string(summary), "tool_calls_json": []Row{{"name": "peer-reply", "source_session_id": id, "turn_id": q.S("id"), "status": qs}}})
			if err != nil {
				return err
			}
		}
		_, e := tx.Exec("UPDATE tasks SET ball_owner='me',updated_at=? WHERE session_id=?", store.Now(), id)
		return e
	})
	if err != nil {
		h.Event("session.updated", Row{"id": id, "error": err.Error()})
		return
	}
	h.Event("session.updated", Row{"id": id})
	h.Event("task.updated", Row{"session_id": id})
	if source := q.S("source_session_id"); source != "" {
		h.Event("session.updated", Row{"id": source})
	}
}
func (h *Hub) approve(ctx context.Context, id string) error {
	var a Row
	e := h.S.Tx(func(tx *sql.Tx) error {
		var e error
		a, e = h.S.Write(tx, "approvals", "", Row{"session_id": id, "tool_name": "mock.inspect", "summary": "允许 Mock 继续本轮执行？"})
		if e != nil {
			return e
		}
		if _, e = tx.Exec("UPDATE sessions SET status='needs_approval' WHERE id=?", id); e != nil {
			return e
		}
		_, e = tx.Exec("UPDATE tasks SET ball_owner='me' WHERE session_id=?", id)
		return e
	})
	if e != nil {
		return e
	}
	h.Event("approval.created", a)
	h.Event("task.updated", Row{"session_id": id})
	tick := time.NewTicker(25 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			h.Resolve(a.S("id"), "denied")
			return ctx.Err()
		case <-tick.C:
			r, e := store.Get(h.S.DB, "approvals", a.S("id"))
			if e != nil {
				return e
			}
			switch r.S("status") {
			case "approved":
				return nil
			case "denied":
				return errors.New("approval denied")
			}
		}
	}
}
func (h *Hub) Resolve(id, decision string, note ...string) error {
	if decision != "approved" && decision != "denied" {
		return fmt.Errorf("invalid decision")
	}
	e := h.S.Tx(func(tx *sql.Tx) error {
		memo := ""
		if len(note) > 0 {
			memo = note[0]
		}
		res, e := tx.Exec("UPDATE approvals SET status=?,resolved_at=?,payload_json=json_set(payload_json,'$.resolution_note',?) WHERE id=? AND status='pending'", decision, store.Now(), memo, id)
		if e != nil {
			return e
		}
		n, _ := res.RowsAffected()
		if n != 1 {
			return fmt.Errorf("approval is not pending")
		}
		_, e = tx.Exec("UPDATE sessions SET status='running' WHERE id=(SELECT session_id FROM approvals WHERE id=?)", id)
		return e
	})
	if e == nil {
		h.Event("approval.resolved", Row{"id": id, "decision": decision})
	}
	return e
}
