package api

import (
	"bytes"
	"context"
	"database/sql"
	"drover-v2/internal/process"
	"drover-v2/internal/store"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

var (
	paseoUIOnce sync.Once
	paseoUIURL  string

	paseoCacheMu         sync.Mutex
	paseoCacheVersion    any
	paseoCacheProviders  any = []any{}
	paseoCacheAgents     any = []any{}
	paseoCacheUpdatedAt  time.Time
	paseoCacheRefreshing bool

	paseoFleetMu         sync.Mutex
	paseoFleetAgents     []any
	paseoFleetHostSnaps  = map[string]paseoFleetHostSnap{}
	paseoFleetUpdatedAt  time.Time
	paseoFleetRefreshing bool
)

type paseoFleetHostSnap struct {
	Agents    []any
	UpdatedAt time.Time
}

type paseoFleetHost struct {
	RegistrationID string            `json:"registrationId"`
	ServerID       string            `json:"serverId"`
	Label          string            `json:"label"`
	Connection     string            `json:"connection"`
	Enabled        bool              `json:"enabled"`
	Status         string            `json:"status"`
	Metadata       map[string]string `json:"metadata"`
}

func paseoDaemonAddr() string {
	if addr := strings.TrimSpace(os.Getenv("DROVER_PASEO_DAEMON_ADDR")); addr != "" {
		return addr
	}
	return "127.0.0.1:6767"
}

func isPaseoListening(addr string) bool {
	conn, err := net.DialTimeout("tcp", addr, 250*time.Millisecond)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

func paseoCLIInstalled() bool {
	if runtime.GOOS == "windows" {
		if appData := os.Getenv("APPDATA"); appData != "" {
			script := filepath.Join(appData, "npm", "node_modules", "@getpaseo", "cli", "bin", "paseo")
			if _, err := os.Stat(script); err == nil {
				if _, err := exec.LookPath("node"); err == nil {
					return true
				}
			}
		}
	}
	_, err := exec.LookPath("paseo")
	return err == nil
}

func startPaseoDaemonHeadless() error {
	addr := paseoDaemonAddr()
	if isPaseoListening(addr) {
		return nil
	}
	if runtime.GOOS == "windows" {
		appData := os.Getenv("APPDATA")
		script := filepath.Join(appData, "npm", "node_modules", "@getpaseo", "cli", "bin", "paseo")
		node, err := exec.LookPath("node")
		if err == nil && appData != "" {
			if _, statErr := os.Stat(script); statErr == nil {
				conhost := `C:\Windows\System32\conhost.exe`
				var cmd *exec.Cmd
				if _, chErr := os.Stat(conhost); chErr == nil {
					cmd = exec.Command(conhost, "--headless", node, script, "daemon", "run")
				} else {
					cmd = process.Command(context.Background(), node, script, "daemon", "run")
				}
				return cmd.Start()
			}
		}
	}
	bin, err := exec.LookPath("paseo")
	if err != nil {
		return fmt.Errorf("未检测到 paseo CLI")
	}
	return process.Command(context.Background(), bin, "daemon", "run").Start()
}

func refreshPaseoCacheAsync() {
	paseoCacheMu.Lock()
	if paseoCacheRefreshing {
		paseoCacheMu.Unlock()
		return
	}
	paseoCacheRefreshing = true
	paseoCacheMu.Unlock()

	go func() {
		defer func() {
			paseoCacheMu.Lock()
			paseoCacheRefreshing = false
			paseoCacheMu.Unlock()
		}()
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		var ver any
		var provs any
		var agents any
		if raw, err := runPaseoJSON(ctx, "status", "--json"); err == nil {
			var st map[string]any
			if json.Unmarshal(raw, &st) == nil {
				ver = st["daemonVersion"]
				if p, ok := st["providers"]; ok {
					provs = p
				}
			}
		}
		if raw, err := runPaseoJSON(ctx, "ls", "--json"); err == nil {
			var list []any
			if json.Unmarshal(raw, &list) == nil {
				agents = list
			}
		}
		paseoCacheMu.Lock()
		if ver != nil {
			paseoCacheVersion = ver
		}
		if provs != nil {
			paseoCacheProviders = provs
		}
		if agents != nil {
			paseoCacheAgents = agents
		}
		paseoCacheUpdatedAt = time.Now()
		paseoCacheMu.Unlock()
	}()
}

func localPaseoHostLabel() string {
	if v := strings.TrimSpace(os.Getenv("DROVER_LOCAL_HOST_LABEL")); v != "" {
		return v
	}
	if _, err := os.Stat("/home/drover"); err == nil {
		return "contabo"
	}
	if hn, err := os.Hostname(); err == nil && strings.TrimSpace(hn) != "" {
		return strings.TrimSpace(hn)
	}
	return "local"
}

func paseoHostsFilePath() string {
	if p := strings.TrimSpace(os.Getenv("DROVER_PASEO_HOSTS_FILE")); p != "" {
		return p
	}
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	return filepath.Join(home, ".paseo", "hosts.json")
}

func shouldPollFleetHost(h paseoFleetHost) bool {
	if !h.Enabled || strings.TrimSpace(h.Connection) == "" {
		return false
	}
	st := strings.ToLower(strings.TrimSpace(h.Status))
	if st == "disabled" {
		return false
	}
	if h.Metadata != nil {
		if strings.EqualFold(strings.TrimSpace(h.Metadata["role"]), "astra-offload") ||
			strings.TrimSpace(h.Metadata["gpus"]) != "" {
			return true
		}
	}
	low := strings.ToLower(strings.TrimSpace(h.Label))
	if strings.Contains(low, "windows") ||
		strings.Contains(low, "laptop") ||
		strings.Contains(low, "desktop") ||
		strings.Contains(low, "macbook") {
		return false
	}
	return true
}

func readPaseoFleetHosts() []paseoFleetHost {
	p := paseoHostsFilePath()
	if p == "" {
		return nil
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return nil
	}
	var hosts []paseoFleetHost
	if json.Unmarshal(raw, &hosts) != nil {
		return nil
	}
	out := make([]paseoFleetHost, 0, len(hosts))
	for _, h := range hosts {
		if shouldPollFleetHost(h) {
			out = append(out, h)
		}
	}
	return out
}

func keepFleetAgent(m map[string]any, now time.Time) bool {
	st := strings.ToLower(strings.TrimSpace(strVal(m["status"])))
	if st == "running" || st == "initializing" {
		return true
	}
	labels, ok := m["labels"].(map[string]any)
	if !ok || len(labels) == 0 {
		return false
	}
	hasTrackedLabel := strings.TrimSpace(strVal(labels["research.campaign"])) != "" ||
		strings.TrimSpace(strVal(labels["research.route"])) != "" ||
		strings.TrimSpace(strVal(labels["any2sim.milestone"])) != "" ||
		strings.TrimSpace(strVal(labels["line"])) != ""
	if !hasTrackedLabel {
		return false
	}
	upd := strings.TrimSpace(strVal(m["updatedAt"]))
	if upd == "" {
		return true
	}
	if ts, err := time.Parse(time.RFC3339Nano, upd); err == nil {
		return now.Sub(ts) <= 24*time.Hour
	}
	if ts, err := time.Parse(time.RFC3339, upd); err == nil {
		return now.Sub(ts) <= 24*time.Hour
	}
	return true
}

func annotateFleetAgents(list []any, hostLabel, serverID string, now time.Time) []any {
	out := make([]any, 0, len(list))
	for _, item := range list {
		m, ok := item.(map[string]any)
		if !ok || !keepFleetAgent(m, now) {
			continue
		}
		cp := make(map[string]any, len(m)+2)
		for k, v := range m {
			cp[k] = v
		}
		if hostLabel != "" {
			cp["_host"] = hostLabel
		}
		if serverID != "" {
			cp["_server_id"] = serverID
		}
		out = append(out, cp)
	}
	return out
}

func refreshPaseoFleetCacheAsync() {
	paseoFleetMu.Lock()
	if paseoFleetRefreshing {
		paseoFleetMu.Unlock()
		return
	}
	paseoFleetRefreshing = true
	paseoFleetMu.Unlock()

	go func() {
		defer func() {
			paseoFleetMu.Lock()
			paseoFleetRefreshing = false
			paseoFleetMu.Unlock()
		}()

		now := time.Now().UTC()
		localLabel := localPaseoHostLabel()
		remoteHosts := readPaseoFleetHosts()

		type hostFetchResult struct {
			key    string
			agents []any
			ok     bool
		}
		results := make(chan hostFetchResult, 1+len(remoteHosts))
		var wg sync.WaitGroup

		// 1. Local Paseo daemon (include background workspaces so fanout/coordinator workers are never missed)
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
			defer cancel()
			raw, err := runPaseoJSON(ctx, "ls", "--background", "--json")
			if err != nil {
				results <- hostFetchResult{key: "local", ok: false}
				return
			}
			var list []any
			if json.Unmarshal(raw, &list) != nil {
				results <- hostFetchResult{key: "local", ok: false}
				return
			}
			results <- hostFetchResult{
				key:    "local",
				agents: annotateFleetAgents(list, localLabel, "", now),
				ok:     true,
			}
		}()

		// 2. Remote Paseo Fleet hosts (e.g., 4090-48-1, 5090D-1 offload workers)
		for _, rh := range remoteHosts {
			h := rh
			wg.Add(1)
			go func() {
				defer wg.Done()
				ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
				defer cancel()
				raw, err := runPaseoJSON(ctx, "--host", h.Connection, "ls", "--background", "--json")
				key := h.ServerID
				if key == "" {
					key = h.Label
				}
				if err != nil {
					results <- hostFetchResult{key: key, ok: false}
					return
				}
				var list []any
				if json.Unmarshal(raw, &list) != nil {
					results <- hostFetchResult{key: key, ok: false}
					return
				}
				hostLabel := strings.TrimSpace(h.Label)
				if hostLabel == "" {
					hostLabel = h.ServerID
				}
				results <- hostFetchResult{
					key:    key,
					agents: annotateFleetAgents(list, hostLabel, h.ServerID, now),
					ok:     true,
				}
			}()
		}

		wg.Wait()
		close(results)

		activeKeys := map[string]bool{"local": true}
		for _, h := range remoteHosts {
			k := h.ServerID
			if k == "" {
				k = h.Label
			}
			activeKeys[k] = true
		}

		paseoFleetMu.Lock()
		for res := range results {
			if res.ok {
				paseoFleetHostSnaps[res.key] = paseoFleetHostSnap{
					Agents:    res.agents,
					UpdatedAt: now,
				}
			}
		}
		// Prune stale or removed hosts (>15m without refresh, tolerating 2 missed 5m cycles)
		for k, snap := range paseoFleetHostSnaps {
			if !activeKeys[k] || now.Sub(snap.UpdatedAt) > 15*time.Minute {
				delete(paseoFleetHostSnaps, k)
			}
		}
		// Merge snapshots deterministically (local first, then remote hosts in order), deduplicated by agent id
		merged := []any{}
		seen := map[string]bool{}
		appendSnap := func(key string) {
			snap, ok := paseoFleetHostSnaps[key]
			if !ok {
				return
			}
			for _, item := range snap.Agents {
				m, ok := item.(map[string]any)
				if !ok {
					continue
				}
				id := strings.TrimSpace(strVal(m["id"]))
				if id != "" {
					if seen[id] {
						continue
					}
					seen[id] = true
				}
				merged = append(merged, m)
			}
		}
		appendSnap("local")
		for _, h := range remoteHosts {
			k := h.ServerID
			if k == "" {
				k = h.Label
			}
			appendSnap(k)
		}
		paseoFleetAgents = merged
		paseoFleetUpdatedAt = now
		paseoFleetMu.Unlock()

		// Invalidate research live response cache so the fresh 5m Fleet snapshot takes effect immediately
		researchLiveMu.Lock()
		researchLiveCache = nil
		researchLiveMu.Unlock()
	}()
}

func ensurePaseoFleetFreshAsync(force bool) {
	if !paseoCLIInstalled() || !isPaseoListening(paseoDaemonAddr()) {
		return
	}
	paseoFleetMu.Lock()
	stale := force || paseoFleetUpdatedAt.IsZero() || time.Since(paseoFleetUpdatedAt) > 5*time.Minute
	paseoFleetMu.Unlock()
	if stale {
		refreshPaseoFleetCacheAsync()
	}
}

func paseoStatusUpdatedAt() string {
	paseoCacheMu.Lock()
	ts := paseoCacheUpdatedAt
	paseoCacheMu.Unlock()
	if ts.IsZero() {
		return ""
	}
	return ts.UTC().Format(time.RFC3339)
}

func paseoCommand(ctx context.Context, args ...string) (*exec.Cmd, error) {
	if runtime.GOOS == "windows" {
		if appData := os.Getenv("APPDATA"); appData != "" {
			script := filepath.Join(appData, "npm", "node_modules", "@getpaseo", "cli", "bin", "paseo")
			if _, err := os.Stat(script); err == nil {
				if node, err := exec.LookPath("node"); err == nil {
					return process.Command(ctx, node, append([]string{script}, args...)...), nil
				}
			}
		}
	}
	bin, err := exec.LookPath("paseo")
	if err != nil {
		return nil, fmt.Errorf("未检测到 paseo CLI，请先安装 @getpaseo/cli")
	}
	return process.Command(ctx, bin, args...), nil
}

func paseoDesktopPath() string {
	if runtime.GOOS != "windows" {
		return ""
	}
	candidates := []string{
		filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "Paseo", "Paseo.exe"),
		filepath.Join(os.Getenv("LOCALAPPDATA"), "Paseo", "Paseo.exe"),
		filepath.Join(os.Getenv("ProgramFiles"), "Paseo", "Paseo.exe"),
	}
	for _, p := range candidates {
		if p != "" {
			if _, err := os.Stat(p); err == nil {
				return p
			}
		}
	}
	return ""
}

func paseoAppDistDir() string {
	if os.Getenv("DROVER_PASEO_DISABLE_UI") == "1" {
		return ""
	}
	if custom := os.Getenv("DROVER_PASEO_DIST"); custom != "" {
		if _, err := os.Stat(filepath.Join(custom, "index.html")); err == nil {
			return custom
		}
	}
	if runtime.GOOS == "windows" {
		candidates := []string{
			filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "Paseo", "resources", "app-dist"),
			filepath.Join(os.Getenv("LOCALAPPDATA"), "Paseo", "resources", "app-dist"),
			filepath.Join(os.Getenv("ProgramFiles"), "Paseo", "resources", "app-dist"),
		}
		for _, p := range candidates {
			if _, err := os.Stat(filepath.Join(p, "index.html")); err == nil {
				return p
			}
		}
	}
	return ""
}

func paseoLocalServerID() string {
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	raw, err := os.ReadFile(filepath.Join(home, ".paseo", "server-id"))
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

// MountPaseo mounts Paseo's official app-dist assets and /ws daemon reverse proxy
// directly on Drover's main HTTP mux so both local HTTP and remote HTTPS origins
// work seamlessly on a single origin under reverse proxies / Cloudflare Access.
func MountPaseo(mux *http.ServeMux, token string) {
	dir := paseoAppDistDir()
	if dir == "" {
		return
	}
	indexBytes, err := os.ReadFile(filepath.Join(dir, "index.html"))
	if err != nil {
		return
	}
	indexTemplate := string(indexBytes)

	serveIndex := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		proto := strings.ToLower(strings.TrimSpace(r.Header.Get("X-Forwarded-Proto")))
		isTLS := proto == "https" || r.TLS != nil
		host := strings.TrimSpace(r.Host)
		if host == "" {
			host = "127.0.0.1:3020"
		}
		listen := host
		if _, _, splitErr := net.SplitHostPort(host); splitErr != nil {
			if isTLS {
				listen = net.JoinHostPort(host, "443")
			} else {
				listen = net.JoinHostPort(host, "80")
			}
		}
		bootJSON, _ := json.Marshal(map[string]any{
			"listen": listen,
			"useTls": isTLS,
		})
		sidJSON, _ := json.Marshal(paseoLocalServerID())
		inject := fmt.Sprintf(`<script>try{if(location.pathname.startsWith('/_paseo')){history.replaceState(null,'','/');}var _sid=%s;var _rem=location.hostname!=='127.0.0.1'&&location.hostname!=='localhost';var _raw=localStorage.getItem('@paseo:daemon-registry');if(_raw){var _arr=JSON.parse(_raw);if(Array.isArray(_arr)){var _h=location.hostname.toLowerCase();var _keep=_arr.filter(function(h){if(!h||typeof h!=='object')return false;var cs=Array.isArray(h.connections)?h.connections:[];if(_rem&&cs.length>0&&cs.every(function(c){return c&&c.endpoint&&(c.endpoint.indexOf('localhost:')===0||c.endpoint.indexOf('127.0.0.1:')===0);}))return false;if(_sid&&h.serverId&&h.serverId!==_sid&&cs.some(function(c){return c&&c.endpoint&&c.endpoint.toLowerCase().indexOf(_h)===0;}))return false;return true;});if(_keep.length!==_arr.length){localStorage.setItem('@paseo:daemon-registry',JSON.stringify(_keep));}}}}catch(e){}window.__PASEO_INITIAL_DAEMON_CONNECTION__=%s;window.__DROVER_MEDIA_STREAM_BASE__='/api/v1/artifacts/stream';</script>`, string(sidJSON), string(bootJSON))
		html := strings.Replace(indexTemplate, "<head>", "<head>\n    "+inject, 1)
		if !strings.Contains(html, "__PASEO_INITIAL_DAEMON_CONNECTION__") {
			html = inject + html
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write([]byte(html))
	})

	fs := CachedStaticHandler(dir, "/_expo/static/")
	mux.Handle("/_paseo/", Protect(token, GzipMiddleware(serveIndex)))
	mux.Handle("/_paseo", Protect(token, GzipMiddleware(serveIndex)))
	mux.Handle("/_expo/", fs)
	for _, asset := range []string{"/manifest.json", "/favicon.ico", "/apple-touch-icon.png"} {
		p := filepath.Join(dir, filepath.FromSlash(strings.TrimPrefix(asset, "/")))
		if _, statErr := os.Stat(p); statErr == nil {
			mux.Handle(asset, fs)
		}
	}

	target, _ := url.Parse("http://" + paseoDaemonAddr())
	proxy := httputil.NewSingleHostReverseProxy(target)
	origDirector := proxy.Director
	proxy.Director = func(req *http.Request) {
		origDirector(req)
		req.Host = target.Host
		req.Header.Set("Origin", "http://"+target.Host)
	}
	mux.Handle("/ws", Protect(token, proxy))
}

func startPaseoUIServer() string {
	paseoUIOnce.Do(func() {
		if paseoAppDistDir() != "" {
			paseoUIURL = "/_paseo/"
		}
	})
	return paseoUIURL
}

func runPaseoJSON(ctx context.Context, args ...string) ([]byte, error) {
	cmd, err := paseoCommand(ctx, args...)
	if err != nil {
		return nil, err
	}
	var out, errBuf bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errBuf
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(errBuf.String())
		if msg == "" {
			msg = strings.TrimSpace(out.String())
		}
		if len(msg) > 300 {
			msg = msg[:300] + "…"
		}
		if msg != "" {
			return nil, fmt.Errorf("%w: %s", err, msg)
		}
		return nil, err
	}
	raw := bytes.TrimSpace(out.Bytes())
	if idx := bytes.IndexAny(raw, "{["); idx >= 0 {
		raw = raw[idx:]
	}
	return raw, nil
}

func mapPaseoProvider(p string) string {
	switch strings.ToLower(strings.TrimSpace(p)) {
	case "", "agy", "antigravity":
		return "antigravity"
	case "claude", "claude-code":
		return "claude"
	case "codex":
		return "codex"
	default:
		return strings.TrimSpace(p)
	}
}

func (s *Server) paseoRoutes() {
	uiURL := startPaseoUIServer()
	addr := paseoDaemonAddr()
	if os.Getenv("DROVER_PASEO_NO_AUTOSTART") != "1" && paseoCLIInstalled() {
		if !isPaseoListening(addr) {
			go func() { _ = startPaseoDaemonHeadless() }()
		} else {
			refreshPaseoCacheAsync()
			refreshPaseoFleetCacheAsync()
		}
		go func() {
			ticker := time.NewTicker(5 * time.Minute)
			defer ticker.Stop()
			for range ticker.C {
				if isPaseoListening(addr) {
					refreshPaseoFleetCacheAsync()
				}
			}
		}()
	}

	s.route("GET "+prefix+"/paseo/status", func(r *http.Request, b Row) (any, error) {
		desktop := paseoDesktopPath()
		available := paseoCLIInstalled()
		running := isPaseoListening(addr)
		paseoCacheMu.Lock()
		ver := paseoCacheVersion
		provs := paseoCacheProviders
		agents := paseoCacheAgents
		updatedAt := paseoCacheUpdatedAt
		stale := time.Since(updatedAt) > 10*time.Second
		paseoCacheMu.Unlock()

		if running && available && stale {
			refreshPaseoCacheAsync()
		}
		updatedAtStr := ""
		if !updatedAt.IsZero() {
			updatedAtStr = updatedAt.UTC().Format(time.RFC3339)
		}
		res := Row{
			"available":         available,
			"running":           running,
			"desktop_installed": desktop != "",
			"desktop_path":      desktop,
			"ui_url":            uiURL,
			"listen":            addr,
			"workspace_root":    paseoWorkspaceRoot(),
			"version":           ver,
			"agents":            agents,
			"providers":         provs,
			"updated_at":        updatedAtStr,
		}
		if !available {
			res["error"] = "未检测到 paseo CLI，请先安装 @getpaseo/cli"
		}
		return res, nil
	})

	s.route("POST "+prefix+"/paseo/start", func(r *http.Request, b Row) (any, error) {
		if err := startPaseoDaemonHeadless(); err != nil {
			return nil, fmt.Errorf("启动 Paseo 后台服务失败: %w", err)
		}
		deadline := time.Now().Add(6 * time.Second)
		for time.Now().Before(deadline) {
			if isPaseoListening(addr) {
				refreshPaseoCacheAsync()
				return Row{"running": true, "listen": addr, "ui_url": uiURL}, nil
			}
			time.Sleep(250 * time.Millisecond)
		}
		return Row{"running": isPaseoListening(addr), "listen": addr, "ui_url": uiURL}, nil
	})

	s.route("POST "+prefix+"/paseo/dispatch", func(r *http.Request, b Row) (any, error) {
		prompt := strings.TrimSpace(b.S("prompt"))
		if prompt == "" {
			return nil, errors.New("prompt 不能为空")
		}
		provider := mapPaseoProvider(b.S("provider"))
		title := strings.TrimSpace(b.S("title"))
		if title == "" {
			title = prompt
			if len([]rune(title)) > 36 {
				title = string([]rune(title)[:36])
			}
		}
		requestedCwd := strings.TrimSpace(b.S("cwd"))
		cwd, cwdNote := resolvePaseoCwd(requestedCwd, paseoWorkspaceRoot())
		if cwdNote != "" {
			// Tell the agent where the task was originally meant to run.
			prompt = prompt + "\n\n（Drover 备注：" + cwdNote + "。）"
		}
		args := []string{"run", "--no-wait", "--provider", provider, "--cwd", cwd, "--title", title, "--json"}
		if m := strings.TrimSpace(b.S("model")); m != "" {
			args = append(args, "--model", m)
		}
		if b.S("worktree") == "1" || b.S("worktree") == "true" {
			args = append(args, "--new-workspace", "worktree")
		}
		args = append(args, prompt)

		ctx, cancel := context.WithTimeout(r.Context(), 25*time.Second)
		defer cancel()
		raw, err := runPaseoJSON(ctx, args...)
		if err != nil {
			return nil, fmt.Errorf("派发到 Paseo 失败: %w", err)
		}
		var out map[string]any
		if err := json.Unmarshal(raw, &out); err != nil {
			return nil, fmt.Errorf("解析 Paseo 返回失败: %w", err)
		}
		agentID := fmt.Sprint(out["agentId"])
		if agentID == "" || agentID == "<nil>" {
			agentID = fmt.Sprint(out["id"])
		}
		if agentID == "" || agentID == "<nil>" {
			return nil, errors.New("Paseo 未返回 agentId")
		}

		ref := "paseo:" + agentID
		taskID := strings.TrimSpace(b.S("task_id"))
		inboxID := strings.TrimSpace(b.S("inbox_id"))

		if taskID != "" || inboxID != "" {
			_ = s.S.Tx(func(tx *sql.Tx) error {
				if inboxID != "" && taskID == "" {
					if item, err := store.Get(tx, "inbox_items", inboxID); err == nil {
						if existing := item.S("converted_task_id"); existing != "" {
							taskID = existing
						} else {
							t, err := s.S.Write(tx, "tasks", "", Row{
								"title":       title,
								"source_type": item["source"],
								"source_ref":  ref,
								"source_url":  item["url"],
								"status":      "in_progress",
								"ball_owner":  "agent",
								"next_step":   prompt,
							})
							if err == nil {
								taskID = t.S("id")
								_, _ = s.S.Write(tx, "inbox_items", inboxID, Row{
									"triage_status":     "converted",
									"converted_task_id": taskID,
								})
							}
						}
					}
				}
				if taskID != "" {
					_, _ = s.S.Write(tx, "tasks", taskID, Row{
						"status":     "in_progress",
						"ball_owner": "agent",
						"source_ref": ref,
					})
				}
				return nil
			})
			if taskID != "" {
				s.H.Event("task.updated", Row{"id": taskID, "paseo_agent_id": agentID})
			}
			if inboxID != "" {
				s.H.Event("inbox.updated", Row{"id": inboxID, "paseo_agent_id": agentID})
			}
		}
		s.H.Event("paseo.updated", Row{"agent_id": agentID, "provider": provider, "title": title})
		return Row{
			"agent_id":   agentID,
			"provider":   provider,
			"title":      title,
			"status":     out["status"],
			"task_id":    taskID,
			"cwd":        cwd,
			"cwd_note":   cwdNote,
			"cli_attach": "paseo attach " + agentID,
		}, nil
	})

	s.route("POST "+prefix+"/paseo/open", func(r *http.Request, b Row) (any, error) {
		desktop := paseoDesktopPath()
		if desktop == "" {
			return nil, errors.New("未检测到已安装的 Paseo 桌面端（Paseo.exe）")
		}
		cmd := exec.Command(desktop)
		if err := cmd.Start(); err != nil {
			return nil, fmt.Errorf("启动 Paseo 桌面端失败: %w", err)
		}
		return Row{"launched": true, "path": desktop}, nil
	})
}
