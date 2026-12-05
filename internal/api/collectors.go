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
	collectorLocks    sync.Map // name -> *sync.Mutex
	collectorHealthMu sync.RWMutex
	collectorStates   = map[string]*collectorHealth{}
	collectorBootAt   = time.Now().UTC().Format(time.RFC3339)
)

func collectorLock(name string) *sync.Mutex {
	m, _ := collectorLocks.LoadOrStore(name, &sync.Mutex{})
	return m.(*sync.Mutex)
}

func recordCollectorStart(job collectorConfig) {
	collectorHealthMu.Lock()
	defer collectorHealthMu.Unlock()
	st := collectorStates[job.Name]
	if st == nil {
		st = &collectorHealth{Name: job.Name}
		collectorStates[job.Name] = st
	}
	st.IntervalMinutes = job.IntervalMinutes
	st.Running = true
	st.LastStartedAt = time.Now().UTC().Format(time.RFC3339)
}

func recordCollectorFinish(job collectorConfig, dur time.Duration, err error) {
	collectorHealthMu.Lock()
	defer collectorHealthMu.Unlock()
	st := collectorStates[job.Name]
	if st == nil {
		st = &collectorHealth{Name: job.Name}
		collectorStates[job.Name] = st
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
}

func runCollector(ctx context.Context, job collectorConfig, addr string) error {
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
	recordCollectorStart(job)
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
	recordCollectorFinish(job, time.Since(start), err)
	return err
}

// startCollectorSchedules launches one ticker per collector that declares
// interval_minutes. The first run is staggered so startup is not a burst.
func startCollectorSchedules() {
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
			every := time.Duration(job.IntervalMinutes) * time.Minute
			for {
				mu := collectorLock(job.Name)
				if mu.TryLock() {
					start := time.Now()
					err := runCollector(context.Background(), job, addr)
					mu.Unlock()
					if err != nil {
						log.Printf("collectors: scheduled %s failed after %s: %v", job.Name, time.Since(start).Round(time.Second), err)
					}
				}
				time.Sleep(every)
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
	if os.Getenv("DROVER_COLLECTORS_NO_SCHEDULE") != "1" {
		startCollectorSchedules()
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
		collectorHealthMu.RLock()
		defer collectorHealthMu.RUnlock()
		items := make([]collectorHealth, 0, len(p))
		for _, job := range p {
			if st := collectorStates[job.Name]; st != nil {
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
			"boot_at":    collectorBootAt,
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
			e := runCollector(r.Context(), job, addr)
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
