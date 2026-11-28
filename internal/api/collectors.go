package api

import (
	"context"
	"drover-v2/internal/process"
	"encoding/json"
	"fmt"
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
	var lock sync.Mutex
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
	s.route("POST "+prefix+"/collectors/refresh", func(r *http.Request, b Row) (any, error) {
		if !lock.TryLock() {
			return nil, fmt.Errorf("采集正在运行")
		}
		defer lock.Unlock()
		jobs, e := collectorPlan()
		if e != nil {
			return nil, e
		}
		dir := os.Getenv("DROVER_COLLECTORS_DIR")
		if dir == "" {
			dir = "collectors"
		}
		python := value(os.Getenv("DROVER_PYTHON"), "python")
		done := []string{}
		var failed []string
		for _, job := range jobs {
			if filter := b.S("name"); filter != "" && filter != job.Name {
				continue
			}
			ctx, cancel := context.WithTimeout(r.Context(), 3*time.Minute)
			args := append([]string{filepath.Join(dir, collectorFiles[job.Name])}, job.Args...)
			if listener, ok := r.Context().Value(http.LocalAddrContextKey).(net.Addr); ok {
				args = append(args, "--addr", "http://"+listener.String())
			}
			cmd := process.Command(ctx, python, args...)
			e := cmd.Run()
			cancel()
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
