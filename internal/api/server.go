package api

import (
	"crypto/subtle"
	"database/sql"
	"drover-v2/internal/hub"
	"drover-v2/internal/runner"
	"drover-v2/internal/seed"
	"drover-v2/internal/store"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"
)

type Row = store.Row
type Server struct {
	S               *store.Store
	H               *hub.Hub
	Path            string
	Roots           []string
	Token           string
	Started         time.Time
	Mux             *http.ServeMux
	collectorMu     sync.RWMutex
	collectorStates map[string]*collectorHealth
}
type action func(*http.Request, Row) (any, error)

func (s *Server) route(pattern string, f action) {
	s.Mux.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
		b := Row{}
		if r.Body != nil && r.ContentLength != 0 {
			d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20))
			if e := d.Decode(&b); e != nil || b == nil {
				reply(w, 400, nil, errors.New("invalid JSON object"))
				return
			}
			if d.Decode(new(any)) != io.EOF {
				reply(w, 400, nil, errors.New("trailing JSON"))
				return
			}
		}
		v, e := f(r, b)
		status := 200
		if e != nil {
			status = 400
			if errors.Is(e, sql.ErrNoRows) {
				status = 404
			}
			if errors.Is(e, runner.Restricted) {
				status = 403
			}
		}
		reply(w, status, v, e)
	})
}
func reply(w http.ResponseWriter, status int, data any, e error) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	v := Row{"ok": true, "data": data}
	if e != nil {
		v = Row{"ok": false, "error": Row{"code": http.StatusText(status), "message": e.Error()}}
	}
	json.NewEncoder(w).Encode(v)
}
func allowedRemoteEmails() map[string]bool {
	raw := strings.TrimSpace(os.Getenv("DROVER_ALLOWED_EMAILS"))
	out := map[string]bool{}
	if raw == "" {
		return out
	}
	for _, part := range strings.Split(raw, ",") {
		if e := strings.ToLower(strings.TrimSpace(part)); e != "" {
			out[e] = true
		}
	}
	return out
}

func isLoopbackRemote(remoteAddr string) bool {
	host, _, err := net.SplitHostPort(remoteAddr)
	if err != nil {
		host = remoteAddr
	}
	ip := net.ParseIP(strings.Trim(host, "[]"))
	return ip != nil && ip.IsLoopback()
}

func isTrustedProxyRemote(remoteAddr string) bool {
	if isLoopbackRemote(remoteAddr) {
		return true
	}
	raw := strings.TrimSpace(os.Getenv("DROVER_TRUSTED_PROXIES"))
	if raw == "" {
		return false
	}
	host, _, err := net.SplitHostPort(remoteAddr)
	if err != nil {
		host = remoteAddr
	}
	ip := net.ParseIP(strings.Trim(host, "[]"))
	if ip == nil {
		return false
	}
	for _, entry := range strings.Split(raw, ",") {
		entry = strings.TrimSpace(entry)
		if entry == "" {
			continue
		}
		if strings.Contains(entry, "/") {
			if _, cidr, err := net.ParseCIDR(entry); err == nil && cidr.Contains(ip) {
				return true
			}
		} else if tip := net.ParseIP(entry); tip != nil && tip.Equal(ip) {
			return true
		}
	}
	return false
}

func isSelfBoundHostAccess(r *http.Request) bool {
	bindIP := strings.TrimSpace(os.Getenv("DROVER_LOCAL_BIND_IP"))
	if bindIP == "" {
		return false
	}
	reqHost, _, err := net.SplitHostPort(r.Host)
	if err != nil {
		reqHost = r.Host
	}
	remHost, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		remHost = r.RemoteAddr
	}
	rip := net.ParseIP(strings.Trim(remHost, "[]"))
	hip := net.ParseIP(strings.Trim(reqHost, "[]"))
	bip := net.ParseIP(bindIP)
	return bip != nil && rip != nil && hip != nil && rip.Equal(bip) && hip.Equal(bip)
}

func isCloudflareAccessAuthorized(r *http.Request) bool {
	if !isTrustedProxyRemote(r.RemoteAddr) {
		return false
	}
	if strings.TrimSpace(r.Header.Get("Cf-Access-Jwt-Assertion")) == "" {
		return false
	}
	email := strings.ToLower(strings.TrimSpace(r.Header.Get("Cf-Access-Authenticated-User-Email")))
	if email == "" {
		return false
	}
	return allowedRemoteEmails()[email]
}

func isLoopbackHostName(host string) bool {
	h := strings.ToLower(strings.Trim(strings.TrimSpace(host), "[]"))
	if h == "localhost" {
		return true
	}
	ip := net.ParseIP(h)
	return ip != nil && ip.IsLoopback()
}

func splitHostDefaultPort(hostport, scheme string) (string, string) {
	h, p, err := net.SplitHostPort(hostport)
	if err != nil {
		h = strings.Trim(hostport, "[]")
		if strings.EqualFold(scheme, "https") || strings.EqualFold(scheme, "wss") {
			p = "443"
		} else {
			p = "80"
		}
	}
	return strings.ToLower(strings.Trim(h, "[]")), p
}

func sameOriginHost(originURL *url.URL, reqHost string) bool {
	if originURL == nil {
		return false
	}
	if strings.EqualFold(originURL.Host, reqHost) {
		return true
	}
	oh, op := splitHostDefaultPort(originURL.Host, originURL.Scheme)
	rh, rp := splitHostDefaultPort(reqHost, originURL.Scheme)
	if op != rp {
		return false
	}
	if oh == rh {
		return true
	}
	return isLoopbackHostName(oh) && isLoopbackHostName(rh)
}

func Protect(token string, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if o := r.Header.Get("Origin"); o != "" {
			u, e := url.Parse(o)
			if e != nil || !sameOriginHost(u, r.Host) {
				reply(w, 403, nil, errors.New("foreign origin"))
				return
			}
		}
		if token == "" {
			name, _, e := net.SplitHostPort(r.Host)
			if e != nil {
				name = r.Host
			}
			if name != "localhost" && !net.ParseIP(strings.Trim(name, "[]")).IsLoopback() {
				if !isSelfBoundHostAccess(r) && !isCloudflareAccessAuthorized(r) {
					reply(w, 403, nil, errors.New("token required for remote access"))
					return
				}
			}
		} else {
			v, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
			if !ok {
				v = ""
			}
			if v == "" && (strings.HasSuffix(r.URL.Path, "/stream") || strings.HasSuffix(r.URL.Path, "/ws")) {
				v = r.URL.Query().Get("token")
			}
			if subtle.ConstantTimeCompare([]byte(v), []byte(token)) != 1 {
				reply(w, 401, nil, errors.New("authentication required"))
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}
var artifactMIMEs = map[string]string{
	".mp4":  "video/mp4",
	".m4v":  "video/mp4",
	".webm": "video/webm",
	".mov":  "video/quicktime",
	".ogv":  "video/ogg",
	".mkv":  "video/x-matroska",
	".mp3":  "audio/mpeg",
	".wav":  "audio/wav",
	".ogg":  "audio/ogg",
	".opus": "audio/ogg",
	".m4a":  "audio/mp4",
	".flac": "audio/flac",
	".aac":  "audio/aac",
	".pdf":  "application/pdf",
	".png":  "image/png",
	".jpg":  "image/jpeg",
	".jpeg": "image/jpeg",
	".gif":  "image/gif",
	".webp": "image/webp",
	".svg":  "image/svg+xml",
	".avif": "image/avif",
	".bmp":  "image/bmp",
	".ico":  "image/x-icon",
	".glb":  "model/gltf-binary",
	".gltf": "model/gltf+json",
	".stl":  "model/stl",
	".obj":  "text/plain; charset=utf-8",
	".ply":  "application/octet-stream",
	".json": "application/json; charset=utf-8",
	".md":   "text/plain; charset=utf-8",
	".log":  "text/plain; charset=utf-8",
	".txt":  "text/plain; charset=utf-8",
	".diff": "text/plain; charset=utf-8",
	".csv":  "text/plain; charset=utf-8",
	".tsv":  "text/plain; charset=utf-8",
	".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
	".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
	".html": "text/html; charset=utf-8",
	".htm":  "text/html; charset=utf-8",
}

func Artifact(roots []string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Query().Get("path")
		ext := strings.ToLower(filepath.Ext(p))
		mimeType, ok := artifactMIMEs[ext]
		if !ok {
			http.Error(w, "unsupported artifact", 403)
			return
		}
		for _, root := range roots {
			abs, e := filepath.Abs(root)
			if e != nil {
				continue
			}
			rel := p
			if filepath.IsAbs(p) {
				rel, e = filepath.Rel(abs, p)
			}
			if e != nil || !filepath.IsLocal(rel) {
				continue
			}
			base, e := os.OpenRoot(abs)
			if e != nil {
				continue
			}
			f, e := base.Open(rel)
			base.Close()
			if e != nil {
				continue
			}
			defer f.Close()
			st, e := f.Stat()
			if e != nil || !st.Mode().IsRegular() {
				continue
			}

			// Resolve canonical path (safe-checked within root) for ffmpeg/cache keying.
			realPath := filepath.Join(abs, rel)
			if evalRoot, rErr := filepath.EvalSymlinks(abs); rErr == nil {
				if evalFile, fErr := filepath.EvalSymlinks(realPath); fErr == nil {
					if checkRel, cErr := filepath.Rel(evalRoot, evalFile); cErr == nil && filepath.IsLocal(checkRel) {
						realPath = evalFile
					} else {
						continue
					}
				}
			}

			// Optional video thumbnail (?thumb=1) and 720p faststart preview (?preview=720p)
			if isVideoArtifactExt(ext) {
				if r.URL.Query().Get("thumb") == "1" {
					serveVideoThumb(w, r, realPath, st)
					return
				}
				if r.URL.Query().Get("preview") == "720p" {
					serveVideoPreview720p(w, r, realPath, st)
					return
				}
			}

			if ext == ".pdf" {
				w.Header().Set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'self'")
			} else {
				w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
			}
			w.Header().Set("X-Content-Type-Options", "nosniff")
			w.Header().Set("Content-Type", mimeType)
			w.Header().Set("Cache-Control", "private, max-age=300")

			var content io.ReadSeeker = f
			if isFaststartMP4Ext(ext) {
				if virtual, faststarted := maybeFaststartMP4(f, realPath, st.Size(), st.ModTime().UnixNano()); faststarted {
					content = virtual
					w.Header().Set("X-Drover-Faststart", "virtual")
				}
			}
			http.ServeContent(w, r, st.Name(), st.ModTime(), content)
			return
		}
		http.Error(w, "artifact outside allowed roots or missing", 403)
	}
}

const prefix = "/api/v1"

func New(s *store.Store, h *hub.Hub, path, token string, roots []string) *Server {
	a := &Server{
		S:               s,
		H:               h,
		Path:            path,
		Roots:           roots,
		Token:           token,
		Started:         time.Now(),
		Mux:             http.NewServeMux(),
		collectorStates: map[string]*collectorHealth{},
	}
	a.collectorRoutes()
	a.routes()
	a.sessionRoutes()
	a.workbenchRoutes()
	a.domainRoutes()
	a.paseoRoutes()
	a.cockpitRoutes()
	a.researchLiveRoutes()
	return a
}
func (s *Server) routes() {
	s.route("GET "+prefix+"/providers", func(r *http.Request, b Row) (any, error) { return runner.Discover(), nil })
	s.route("GET "+prefix+"/health", func(r *http.Request, b Row) (any, error) {
		rows, e := store.List(s.S.DB, "SELECT (SELECT count(*) FROM sessions WHERE status IN ('running','needs_approval')) active_sessions,(SELECT count(*) FROM approvals WHERE status='pending') pending_approvals,CASE WHEN (SELECT count(*) FROM inbox_items WHERE ai_organized=1)>0 THEN (SELECT count(*) FROM inbox_items WHERE triage_status='unread' AND ai_organized=1) ELSE (SELECT count(*) FROM inbox_items WHERE triage_status='unread') END unread_inbox,(SELECT count(*) FROM tasks WHERE ball_owner='me' AND status NOT IN ('done','cancelled')) tasks_ball_me,(SELECT count(*) FROM learning_items WHERE status IN ('to_learn','learning')) to_learn,(SELECT count(*) FROM ablation_arms WHERE status='running') running_arms")
		if e != nil {
			return nil, e
		}
		return Row{
			"version":      "2.0.0",
			"uptime_sec":   int(time.Since(s.Started).Seconds()),
			"db_path":      s.Path,
			"counts":       rows[0],
			"providers":    runner.Discover(),
			"collected_at": s.pageFreshness(),
		}, nil
	})
	s.route("GET "+prefix+"/freshness", func(r *http.Request, b Row) (any, error) {
		return s.pageFreshness(), nil
	})
	s.route("POST "+prefix+"/seed", func(r *http.Request, b Row) (any, error) {
		e := seed.Load(s.S)
		s.H.Event("inbox.updated", Row{})
		return Row{"seeded": e == nil}, e
	})
	s.Mux.HandleFunc("GET "+prefix+"/ws", s.H.Socket)
	s.Mux.HandleFunc("GET "+prefix+"/artifacts/stream", s.artifacts)
	s.route("GET "+prefix+"/search", func(r *http.Request, b Row) (any, error) {
		q := strings.TrimSpace(r.URL.Query().Get("q"))
		out := []Row{}
		if q == "" {
			return out, nil
		}
		for _, t := range []string{"sessions", "tasks", "tracks", "inbox_items", "learning_items", "ablation_studies"} {
			col := "title"
			if t == "ablation_studies" {
				col = "dataset_task"
			}
			query := "SELECT id," + col + " title, ? kind FROM " + t + " WHERE " + col + " LIKE ?"
			args := []any{t, "%" + q + "%"}
			if t == "inbox_items" {
				query += " OR rowid IN (SELECT rowid FROM inbox_fts WHERE inbox_fts MATCH ?)"
				args = append(args, phrase(q))
			} else if t == "learning_items" {
				query += " OR rowid IN (SELECT rowid FROM learning_fts WHERE learning_fts MATCH ?)"
				args = append(args, phrase(q))
			}
			rows, e := store.List(s.S.DB, query+" LIMIT 20", args...)
			if e != nil {
				return nil, e
			}
			out = append(out, rows...)
		}
		return out, nil
	})
}
func phrase(s string) string { return "\"" + strings.ReplaceAll(s, "\"", "\"\"") + "\"*" }
func (s *Server) listing(path, t, extra, filters, order string) {
	s.route("GET "+prefix+"/"+path, func(r *http.Request, b Row) (any, error) {
		cols := t + ".*" + extra
		if t == "inbox_items" && r.URL.Query().Get("compact") == "1" {
			cols = "id,source,source_key,channel,sender,title,url,topic,digest,kind,priority,ai_organized,tags_json,meta_json,triage_status,converted_task_id,occurred_at,ingested_at"
		}
		query := "SELECT " + cols + " FROM " + t + " WHERE 1=1"
		args := []any{}
		for _, k := range strings.Fields(filters) {
			v := r.URL.Query().Get(k)
			if v != "" {
				query += " AND " + t + "." + k + "=?"
				args = append(args, v)
			}
		}
		if t == "inbox_items" {
			if v := r.URL.Query().Get("q"); v != "" {
				query += " AND (rowid IN (SELECT rowid FROM inbox_fts WHERE inbox_fts MATCH ?) OR title LIKE ? OR body LIKE ?)"
				args = append(args, phrase(v), "%"+v+"%", "%"+v+"%")
			}
		} else if t == "learning_items" {
			if v := r.URL.Query().Get("q"); v != "" {
				query += " AND (rowid IN (SELECT rowid FROM learning_fts WHERE learning_fts MATCH ?) OR title LIKE ? OR summary LIKE ? OR notes LIKE ? OR channel LIKE ? OR sender LIKE ?)"
				like := "%" + v + "%"
				args = append(args, phrase(v), like, like, like, like, like)
			}
		}
		if order != "" {
			query += " ORDER BY " + order
		}
		if t == "inbox_items" || t == "learning_items" {
			n, _ := strconv.Atoi(r.URL.Query().Get("limit"))
			if n <= 0 || n > 2000 {
				if t == "learning_items" {
					n = 400
				} else {
					n = 250
				}
			}
			query += " LIMIT ?"
			args = append(args, n)
		}
		return store.List(s.S.DB, query, args...)
	})
}
func (s *Server) crud(path, t, event, fields string, create, del bool) {
	save := func(r *http.Request, b Row) (any, error) {
		id := r.PathValue("id")
		v := b.Pick(strings.Fields(fields)...)
		if t == "hosts" {
			base := Row{}
			if id != "" {
				var e error
				base, e = store.Get(s.S.DB, t, id)
				if e != nil {
					return nil, e
				}
			}
			for k, val := range v {
				base[k] = val
			}
			if runner.Guard(base) != nil {
				v["policy"] = "restricted"
			}
		}
		if id != "" && r.Method == http.MethodPatch {
			if t == "tracks" {
				if err := feishuWriteBackTrack(r.Context(), id, v); err != nil {
					return nil, err
				}
			} else if t == "tasks" {
				if err := feishuWriteBackTask(r.Context(), id, v); err != nil {
					return nil, err
				}
			}
		}
		row, e := s.S.Write(s.S.DB, t, id, v)
		if e == nil {
			s.H.Event(event, row)
		}
		return row, e
	}
	if create {
		s.route("POST "+prefix+"/"+path, save)
	}
	s.route("PATCH "+prefix+"/"+path+"/{id}", save)
	if del {
		s.route("DELETE "+prefix+"/"+path+"/{id}", func(r *http.Request, b Row) (any, error) {
			id := r.PathValue("id")
			res, e := s.S.DB.Exec("DELETE FROM "+t+" WHERE id=?", id)
			if e == nil {
				n, _ := res.RowsAffected()
				if n == 0 {
					return nil, sql.ErrNoRows
				}
				s.H.Event(event, Row{"id": id})
			}
			return Row{"id": id}, e
		})
	}
}
func value(v, fallback string) string {
	if v != "" {
		return v
	}
	return fallback
}
func required(r Row, keys ...string) error {
	for _, k := range keys {
		if strings.TrimSpace(r.S(k)) == "" {
			return fmt.Errorf("missing %s", k)
		}
	}
	return nil
}
