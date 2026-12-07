package api

import (
	"context"
	"drover-v2/internal/process"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

type collectorConfig struct {
	Name string   `json:"name"`
	Args []string `json:"args"`
	// IntervalMinutes > 0 makes droverd run this collector periodically in the
	// background (the server has no cron/user-systemd, and the Windows-side
	// scheduler that used to trigger collection no longer applies).
	IntervalMinutes int `json:"interval_minutes,omitempty"`
}

type collectorHealth struct {
	Name             string `json:"name"`
	IntervalMinutes  int    `json:"interval_minutes"`
	Running          bool   `json:"running"`
	LastStartedAt    string `json:"last_started_at,omitempty"`
	LastOKAt         string `json:"last_ok_at,omitempty"`
	LastErrAt        string `json:"last_err_at,omitempty"`
	LastError        string `json:"last_error,omitempty"`
	ConsecutiveFails int    `json:"consecutive_fails"`
	LastDurationMs   int64  `json:"last_duration_ms"`
}

var (
	collectorLocks sync.Map // name -> *sync.Mutex
)

func collectorLock(name string) *sync.Mutex {
	m, _ := collectorLocks.LoadOrStore(name, &sync.Mutex{})
	return m.(*sync.Mutex)
}

func (s *Server) loadCollectorRuns() {
	if s == nil || s.S == nil || s.S.DB == nil {
		return
	}
	rows, err := s.S.DB.Query(`
		SELECT name, last_started_at, last_ok_at, last_err_at, last_error, consecutive_fails, last_duration_ms
		FROM collector_runs
	`)
	if err != nil {
		return
	}
	defer rows.Close()
	s.collectorMu.Lock()
	defer s.collectorMu.Unlock()
	for rows.Next() {
		var st collectorHealth
		if rows.Scan(&st.Name, &st.LastStartedAt, &st.LastOKAt, &st.LastErrAt, &st.LastError, &st.ConsecutiveFails, &st.LastDurationMs) == nil && st.Name != "" {
			cp := st
			s.collectorStates[st.Name] = &cp
		}
	}
}

func (s *Server) persistCollectorState(st collectorHealth) {
	if s == nil || s.S == nil || s.S.DB == nil || st.Name == "" {
		return
	}
	now := time.Now().UTC().Format(time.RFC3339)
	_, _ = s.S.DB.Exec(`
		INSERT INTO collector_runs (name, last_started_at, last_ok_at, last_err_at, last_error, consecutive_fails, last_duration_ms, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(name) DO UPDATE SET
			last_started_at=excluded.last_started_at,
			last_ok_at=excluded.last_ok_at,
			last_err_at=excluded.last_err_at,
			last_error=excluded.last_error,
			consecutive_fails=excluded.consecutive_fails,
			last_duration_ms=excluded.last_duration_ms,
			updated_at=excluded.updated_at
	`, st.Name, st.LastStartedAt, st.LastOKAt, st.LastErrAt, st.LastError, st.ConsecutiveFails, st.LastDurationMs, now)
}

func (s *Server) recordCollectorStart(job collectorConfig) {
	s.collectorMu.Lock()
	st := s.collectorStates[job.Name]
	if st == nil {
		st = &collectorHealth{Name: job.Name}
		s.collectorStates[job.Name] = st
	}
	st.IntervalMinutes = job.IntervalMinutes
	st.Running = true
	st.LastStartedAt = time.Now().UTC().Format(time.RFC3339)
	cp := *st
	s.collectorMu.Unlock()
	s.persistCollectorState(cp)
	if s.H != nil {
		s.H.Event("collectors.updated", Row{"name": job.Name, "running": true})
	}
}

func (s *Server) recordCollectorFinish(job collectorConfig, dur time.Duration, err error) {
	s.collectorMu.Lock()
	st := s.collectorStates[job.Name]
	if st == nil {
		st = &collectorHealth{Name: job.Name}
		s.collectorStates[job.Name] = st
	}
	st.IntervalMinutes = job.IntervalMinutes
	st.Running = false
	st.LastDurationMs = dur.Milliseconds()
	now := time.Now().UTC().Format(time.RFC3339)
	if err != nil {
		st.LastErrAt = now
		st.LastError = err.Error()
		st.ConsecutiveFails++
	} else {
		st.LastOKAt = now
		st.LastError = ""
		st.ConsecutiveFails = 0
	}
	cp := *st
	s.collectorMu.Unlock()
	s.persistCollectorState(cp)
	if s.H != nil {
		s.H.Event("collectors.updated", Row{"name": job.Name, "running": false, "last_ok_at": cp.LastOKAt})
	}
}

// recordExternalCollection advances a collector's last_ok_at timestamp when data
// is pushed directly into droverd by an external timer, edge script, or collector
// without overriding running/failure counters.
func (s *Server) recordExternalCollection(name string, ts ...string) {
	if s == nil || name == "" {
		return
	}
	now := time.Now().UTC().Format(time.RFC3339)
	if len(ts) > 0 && strings.TrimSpace(ts[0]) != "" {
		if parsed, ok := parseAnyTimestamp(ts[0]); ok {
			now = parsed.UTC().Format(time.RFC3339)
		}
	}
	s.collectorMu.Lock()
	st := s.collectorStates[name]
	if st == nil {
		st = &collectorHealth{Name: name}
		s.collectorStates[name] = st
	}
	changed := false
	if existing, ok := parseAnyTimestamp(st.LastOKAt); !ok {
		st.LastOKAt = now
		changed = true
	} else if cand, ok := parseAnyTimestamp(now); ok && cand.After(existing) {
		st.LastOKAt = now
		changed = true
	}
	cp := *st
	s.collectorMu.Unlock()
	if changed {
		s.persistCollectorState(cp)
	}
}

func (s *Server) collectorSnapshot(name string) collectorHealth {
	s.collectorMu.RLock()
	defer s.collectorMu.RUnlock()
	if st := s.collectorStates[name]; st != nil {
		return *st
	}
	return collectorHealth{Name: name}
}

func (s *Server) runCollector(ctx context.Context, job collectorConfig, addr string) error {
	dir := os.Getenv("DROVER_COLLECTORS_DIR")
	if dir == "" {
		dir = "collectors"
	}
	python := value(os.Getenv("DROVER_PYTHON"), "python")
	ctx, cancel := context.WithTimeout(ctx, 3*time.Minute)
	defer cancel()
	args := append([]string{filepath.Join(dir, collectorFiles[job.Name])}, job.Args...)
	if addr != "" {
		args = append(args, "--addr", addr)
	}
	s.recordCollectorStart(job)
	start := time.Now()
	out, err := process.Command(ctx, python, args...).CombinedOutput()
	if err != nil {
		tail := strings.TrimSpace(string(out))
		if len(tail) > 400 {
			tail = tail[len(tail)-400:]
		}
		if tail != "" {
			err = fmt.Errorf("%v | %s", err, strings.ReplaceAll(tail, "\n", " "))
		}
	}
	s.recordCollectorFinish(job, time.Since(start), err)
	return err
}

// startCollectorSchedules launches one ticker per collector that declares
// interval_minutes. The first run is staggered so startup is not a burst.
func (s *Server) startCollectorSchedules() {
	jobs, err := collectorPlan()
	if err != nil {
		log.Printf("collectors: schedule disabled: %v", err)
		return
	}
	addr := strings.TrimSpace(os.Getenv("DROVER_ADDR"))
	for i, job := range jobs {
		if job.IntervalMinutes <= 0 {
			continue
		}
		job, delay := job, time.Duration(20+15*i)*time.Second
		go func() {
			time.Sleep(delay)
			runOnce := func() {
				mu := collectorLock(job.Name)
				if mu.TryLock() {
					start := time.Now()
					err := s.runCollector(context.Background(), job, addr)
					mu.Unlock()
					if err != nil {
						log.Printf("collectors: scheduled %s failed after %s: %v", job.Name, time.Since(start).Round(time.Second), err)
					}
				}
			}
			runOnce()
			ticker := time.NewTicker(time.Duration(job.IntervalMinutes) * time.Minute)
			defer ticker.Stop()
			for range ticker.C {
				runOnce()
			}
		}()
		log.Printf("collectors: %s every %dm", job.Name, job.IntervalMinutes)
	}
}

var collectorFiles = map[string]string{
	"gpu":      "gpu_collect.py",
	"feishu":   "feishu_collect.py",
	"wechat":   "wechat_collect.py",
	"ablation": "ablation_sync.py",
	"quota":    "quota_collect.py",
	"cockpit":  "cockpit_sync.py",
	"infohub":  "infohub_refresh.py",
	"intact":   "intact_sheet_sync.py",
	"research": "research_sync.py",
	"learn":    "learn_sync.py",
	"watchdog": "watchdog_collect.py",
}

func collectorPlan() ([]collectorConfig, error) {
	file := os.Getenv("DROVER_COLLECTORS_CONFIG")
	if file == "" {
		return []collectorConfig{}, nil
	}
	raw, e := os.ReadFile(file)
	if e != nil {
		return nil, e
	}
	var plan []collectorConfig
	if e = json.Unmarshal(raw, &plan); e != nil {
		return nil, e
	}
	for _, job := range plan {
		if collectorFiles[job.Name] == "" {
			return nil, fmt.Errorf("unknown configured collector")
		}
	}
	return plan, nil
}
func (s *Server) collectorRoutes() {
	s.loadCollectorRuns()
	if os.Getenv("DROVER_COLLECTORS_NO_SCHEDULE") != "1" {
		s.startCollectorSchedules()
	}
	s.route("GET "+prefix+"/collectors", func(r *http.Request, b Row) (any, error) {
		p, e := collectorPlan()
		if e != nil {
			return nil, e
		}
		names := []string{}
		for _, job := range p {
			names = append(names, job.Name)
		}
		return names, nil
	})
	s.route("GET "+prefix+"/health/collectors", func(r *http.Request, b Row) (any, error) {
		p, err := collectorPlan()
		if err != nil {
			return nil, err
		}
		s.collectorMu.RLock()
		defer s.collectorMu.RUnlock()
		items := make([]collectorHealth, 0, len(p))
		for _, job := range p {
			if st := s.collectorStates[job.Name]; st != nil {
				cp := *st
				cp.IntervalMinutes = job.IntervalMinutes
				items = append(items, cp)
			} else {
				items = append(items, collectorHealth{
					Name:            job.Name,
					IntervalMinutes: job.IntervalMinutes,
				})
			}
		}
		return Row{
			"boot_at":    s.Started.UTC().Format(time.RFC3339),
			"now":        time.Now().UTC().Format(time.RFC3339),
			"collectors": items,
		}, nil
	})
	s.route("POST "+prefix+"/collectors/refresh", func(r *http.Request, b Row) (any, error) {
		jobs, e := collectorPlan()
		if e != nil {
			return nil, e
		}
		addr := ""
		if listener, ok := r.Context().Value(http.LocalAddrContextKey).(net.Addr); ok {
			addr = "http://" + listener.String()
		}
		done := []string{}
		var failed []string
		for _, job := range jobs {
			if filter := b.S("name"); filter != "" && filter != job.Name {
				continue
			}
			mu := collectorLock(job.Name)
			if !mu.TryLock() {
				failed = append(failed, job.Name+": 正在后台采集中，请稍后刷新")
				continue
			}
			e := s.runCollector(r.Context(), job, addr)
			mu.Unlock()
			if e != nil {
				failed = append(failed, job.Name+": "+e.Error())
			} else {
				done = append(done, job.Name)
			}
		}
		if len(failed) > 0 {
			return nil, fmt.Errorf("采集未完成：%s", strings.Join(failed, ", "))
		}
		if len(done) == 0 {
			return nil, fmt.Errorf("请在 DROVER_COLLECTORS_CONFIG 中配置此采集源")
		}
		return Row{"completed": done}, nil
	})
}
