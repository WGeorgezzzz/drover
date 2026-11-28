package main

import (
	"context"
	"crypto/sha256"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"sync"
	"time"
)

type turn struct {
	mu      sync.Mutex
	events  []runner.Event
	changed chan struct{}
	cancel  context.CancelFunc
	digest  [32]byte
	size    int
}

func (t *turn) emit(ev runner.Event) error {
	data, e := json.Marshal(ev)
	if e != nil {
		return e
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.size+len(data) > 8<<20 && ev.Kind != "error" && ev.Kind != "end" {
		return errors.New("turn replay buffer exceeded 8 MiB")
	}
	t.events = append(t.events, ev)
	t.size += len(data)
	close(t.changed)
	t.changed = make(chan struct{})
	return nil
}

type turns struct {
	workers sync.WaitGroup
	mu      sync.Mutex
	byID    map[string]*turn
	host    store.Row
}

func (j *turns) stream(w http.ResponseWriter, r *http.Request) {
	if runner.Guard(j.host) != nil {
		http.Error(w, "restricted", 403)
		return
	}
	var req runner.Request
	if e := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); e != nil || !runner.Known(req.Session.S("provider")) {
		http.Error(w, "invalid provider request", 400)
		return
	}
	id := req.TurnID
	if id == "" {
		id = store.ID()
	}
	if len(id) > 128 {
		http.Error(w, "invalid turn id", 400)
		return
	}
	offset := 0
	if raw := r.URL.Query().Get("offset"); raw != "" {
		var e error
		offset, e = strconv.Atoi(raw)
		if e != nil || offset < 0 {
			http.Error(w, "invalid offset", 400)
			return
		}
	}
	raw, _ := json.Marshal(req)
	digest := sha256.Sum256(raw)
	j.mu.Lock()
	job := j.byID[id]
	if job == nil {
		if offset != 0 || len(j.byID) >= 256 {
			j.mu.Unlock()
			http.Error(w, "turn unavailable", 409)
			return
		}
		ctx, cancel := context.WithCancel(context.Background())
		job = &turn{changed: make(chan struct{}), cancel: cancel, digest: digest}
		j.byID[id] = job
		j.workers.Add(1)
		go func() {
			defer j.workers.Done()
			defer cancel()
			e := runner.Run(ctx, j.host, req, job.emit, func() error { return fmt.Errorf("approval requires hub") })
			if e != nil {
				job.emit(runner.Event{Kind: "error", Text: e.Error()})
			} else {
				job.emit(runner.Event{Kind: "end"})
			}
			time.AfterFunc(10*time.Minute, func() { j.mu.Lock(); delete(j.byID, id); j.mu.Unlock() })
		}()
	}
	j.mu.Unlock()
	if job.digest != digest {
		http.Error(w, "turn id already in use", 409)
		return
	}
	job.mu.Lock()
	valid := offset <= len(job.events)
	job.mu.Unlock()
	if !valid {
		http.Error(w, "offset exceeds event count", 400)
		return
	}
	w.Header().Set("Content-Type", "application/x-ndjson")
	w.Header().Set("X-Drover-Turn", id)
	w.WriteHeader(200)
	w.(http.Flusher).Flush()
	for {
		job.mu.Lock()
		batch := append([]runner.Event(nil), job.events[offset:]...)
		changed := job.changed
		job.mu.Unlock()
		for _, ev := range batch {
			if json.NewEncoder(w).Encode(ev) != nil {
				return
			}
			w.(http.Flusher).Flush()
			offset++
			if ev.Kind == "end" || ev.Kind == "error" {
				return
			}
		}
		select {
		case <-r.Context().Done():
			return
		case <-changed:
		}
	}
}
func (j *turns) shutdown() {
	j.mu.Lock()
	for _, job := range j.byID {
		job.cancel()
	}
	j.mu.Unlock()
	j.workers.Wait()
}
func (j *turns) stop(w http.ResponseWriter, r *http.Request) {
	j.mu.Lock()
	job := j.byID[r.PathValue("id")]
	j.mu.Unlock()
	if job == nil {
		http.NotFound(w, r)
		return
	}
	job.cancel()
	w.WriteHeader(204)
}
