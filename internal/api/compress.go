package api

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
)

func acceptsGzip(r *http.Request) bool {
	return strings.Contains(strings.ToLower(r.Header.Get("Accept-Encoding")), "gzip")
}

func acceptsBrotli(r *http.Request) bool {
	for _, part := range strings.Split(strings.ToLower(r.Header.Get("Accept-Encoding")), ",") {
		name, params, _ := strings.Cut(strings.TrimSpace(part), ";")
		if strings.TrimSpace(name) != "br" {
			continue
		}
		for _, param := range strings.Split(params, ";") {
			k, v, ok := strings.Cut(strings.TrimSpace(param), "=")
			if ok && strings.TrimSpace(k) == "q" {
				if q, err := strconv.ParseFloat(strings.TrimSpace(v), 64); err == nil && q <= 0 {
					return false
				}
			}
		}
		return true
	}
	return false
}

func isCompressibleType(ct string) bool {
	ct = strings.ToLower(ct)
	return strings.HasPrefix(ct, "application/json") ||
		strings.HasPrefix(ct, "text/") ||
		strings.HasPrefix(ct, "application/javascript") ||
		strings.HasPrefix(ct, "application/x-javascript") ||
		strings.HasPrefix(ct, "image/svg+xml")
}

type gzipResponseWriter struct {
	http.ResponseWriter
	gz          *gzip.Writer
	wroteHeader bool
	compressing bool
}

func (w *gzipResponseWriter) WriteHeader(code int) {
	if w.wroteHeader {
		return
	}
	w.wroteHeader = true
	h := w.Header()
	if code != http.StatusNoContent && code != http.StatusNotModified &&
		h.Get("Content-Encoding") == "" && isCompressibleType(h.Get("Content-Type")) {
		h.Del("Content-Length")
		h.Set("Content-Encoding", "gzip")
		h.Add("Vary", "Accept-Encoding")
		gz, err := gzip.NewWriterLevel(w.ResponseWriter, gzip.BestSpeed)
		if err == nil {
			w.gz = gz
			w.compressing = true
		}
	}
	w.ResponseWriter.WriteHeader(code)
}

func (w *gzipResponseWriter) Write(p []byte) (int, error) {
	if !w.wroteHeader {
		if w.Header().Get("Content-Type") == "" {
			w.Header().Set("Content-Type", http.DetectContentType(p))
		}
		w.WriteHeader(http.StatusOK)
	}
	if w.compressing && w.gz != nil {
		return w.gz.Write(p)
	}
	return w.ResponseWriter.Write(p)
}

func (w *gzipResponseWriter) Close() {
	if w.gz != nil {
		_ = w.gz.Close()
		w.gz = nil
	}
}

// GzipMiddleware transparently compresses JSON/text/JS responses while
// bypassing WebSocket upgrades, SSE streams, HTTP Range media, and HEAD requests.
func GzipMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodHead ||
			!acceptsGzip(r) ||
			r.Header.Get("Upgrade") != "" ||
			r.Header.Get("Range") != "" ||
			strings.HasSuffix(r.URL.Path, "/ws") ||
			strings.HasSuffix(r.URL.Path, "/stream") {
			next.ServeHTTP(w, r)
			return
		}
		gw := &gzipResponseWriter{ResponseWriter: w}
		defer gw.Close()
		next.ServeHTTP(gw, r)
	})
}

type cachedGzipAsset struct {
	key         string
	contentType string
	etag        string
	gzBytes     []byte
}

var staticGzipCache sync.Map // map[fullPath]*cachedGzipAsset

// CachedStaticHandler serves static files from dir with immutable browser caching
// for hashed asset prefixes and in-memory gzip caching for large JS/CSS bundles
// (e.g., Paseo's multi-MB Expo bundle) so remote Cloudflare Tunnel loads stay fast.
func CachedStaticHandler(dir string, immutablePrefix string) http.Handler {
	baseFS := http.FileServer(http.Dir(dir))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		clean := path.Clean("/" + r.URL.Path)
		full := filepath.Join(dir, filepath.FromSlash(strings.TrimPrefix(clean, "/")))
		isImmutable := immutablePrefix != "" && strings.HasPrefix(clean, immutablePrefix)
		if isImmutable {
			w.Header().Set("Cache-Control", "private, max-age=31536000, immutable")
		} else {
			w.Header().Set("Cache-Control", "private, max-age=3600")
		}

		ext := strings.ToLower(filepath.Ext(full))
		compressibleExt := ext == ".js" || ext == ".mjs" || ext == ".css" || ext == ".svg" || ext == ".json" || ext == ".html"
		if !compressibleExt || !(acceptsGzip(r) || acceptsBrotli(r)) || r.Header.Get("Range") != "" {
			baseFS.ServeHTTP(w, r)
			return
		}

		info, err := os.Stat(full)
		if err != nil || info.IsDir() {
			baseFS.ServeHTTP(w, r)
			return
		}

		// Prefer a precompressed Brotli sidecar (file.js.br, produced at deploy time
		// by scripts/precompress-paseo.mjs): ~30% smaller than gzip for the 25 MB
		// Paseo Expo bundle, which dominates first-load time on mobile networks.
		if acceptsBrotli(r) {
			if brInfo, brErr := os.Stat(full + ".br"); brErr == nil && !brInfo.IsDir() && !brInfo.ModTime().Before(info.ModTime()) {
				etag := fmt.Sprintf(`W/"%x-%x-br"`, info.Size(), info.ModTime().UnixNano())
				w.Header().Set("Vary", "Accept-Encoding")
				w.Header().Set("ETag", etag)
				if inm := r.Header.Get("If-None-Match"); inm != "" && strings.Contains(inm, etag) {
					w.WriteHeader(http.StatusNotModified)
					return
				}
				if f, openErr := os.Open(full + ".br"); openErr == nil {
					defer f.Close()
					ct := mime.TypeByExtension(ext)
					if ct == "" {
						ct = "application/octet-stream"
					}
					w.Header().Set("Content-Type", ct)
					w.Header().Set("Content-Encoding", "br")
					w.Header().Set("Content-Length", strconv.FormatInt(brInfo.Size(), 10))
					w.WriteHeader(http.StatusOK)
					if r.Method != http.MethodHead {
						_, _ = io.Copy(w, f)
					}
					return
				}
			}
		}

		if !acceptsGzip(r) {
			baseFS.ServeHTTP(w, r)
			return
		}

		cacheKey := fmt.Sprintf("%d:%d", info.Size(), info.ModTime().UnixNano())
		var entry *cachedGzipAsset
		if raw, ok := staticGzipCache.Load(full); ok {
			if existing, ok2 := raw.(*cachedGzipAsset); ok2 && existing.key == cacheKey {
				entry = existing
			}
		}
		if entry == nil {
			rawBytes, readErr := os.ReadFile(full)
			if readErr != nil {
				baseFS.ServeHTTP(w, r)
				return
			}
			var buf bytes.Buffer
			gz, _ := gzip.NewWriterLevel(&buf, 5)
			_, _ = gz.Write(rawBytes)
			_ = gz.Close()
			sum := sha256.Sum256(buf.Bytes())
			ct := mime.TypeByExtension(ext)
			if ct == "" {
				ct = "application/octet-stream"
			}
			entry = &cachedGzipAsset{
				key:         cacheKey,
				contentType: ct,
				etag:        `W/"` + hex.EncodeToString(sum[:12]) + `-gz"`,
				gzBytes:     buf.Bytes(),
			}
			staticGzipCache.Store(full, entry)
		}

		w.Header().Set("Vary", "Accept-Encoding")
		w.Header().Set("ETag", entry.etag)
		if inm := r.Header.Get("If-None-Match"); inm != "" && strings.Contains(inm, entry.etag) {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		w.Header().Set("Content-Type", entry.contentType)
		w.Header().Set("Content-Encoding", "gzip")
		w.Header().Set("Content-Length", strconv.Itoa(len(entry.gzBytes)))
		if r.Method == http.MethodHead {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = io.Copy(w, bytes.NewReader(entry.gzBytes))
	})
}
