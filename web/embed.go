package web

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"embed"
	"encoding/hex"
	"io/fs"
	"mime"
	"net/http"
	"path"
	"strconv"
	"strings"
	"sync"
)

//go:embed all:dist
var assets embed.FS

type embedGzEntry struct {
	contentType string
	etag        string
	gzBytes     []byte
}

var embedGzCache sync.Map // map[string]*embedGzEntry

func Handler() http.Handler {
	root, _ := fs.Sub(assets, "dist")
	files := http.FileServer(http.FS(root))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		isSPA := false
		switch r.URL.Path {
		case "/", "/inbox", "/learn", "/board", "/tasks", "/research", "/fleet":
			r.URL.Path = "/"
			isSPA = true
		default:
			if !strings.HasPrefix(r.URL.Path, "/assets/") && !strings.HasPrefix(r.URL.Path, "/icons/") &&
				r.URL.Path != "/favicon.svg" && r.URL.Path != "/manifest.webmanifest" {
				http.NotFound(w, r)
				return
			}
		}

		if isSPA {
			w.Header().Set("Cache-Control", "no-cache")
		} else if strings.HasPrefix(r.URL.Path, "/assets/") {
			w.Header().Set("Cache-Control", "private, max-age=31536000, immutable")
		} else {
			w.Header().Set("Cache-Control", "private, max-age=86400")
		}

		if !strings.Contains(strings.ToLower(r.Header.Get("Accept-Encoding")), "gzip") || r.Header.Get("Range") != "" {
			files.ServeHTTP(w, r)
			return
		}

		fileName := strings.TrimPrefix(r.URL.Path, "/")
		if fileName == "" {
			fileName = "index.html"
		}
		ext := strings.ToLower(path.Ext(fileName))
		if ext != ".js" && ext != ".css" && ext != ".html" && ext != ".svg" {
			files.ServeHTTP(w, r)
			return
		}

		var entry *embedGzEntry
		if cached, ok := embedGzCache.Load(fileName); ok {
			entry = cached.(*embedGzEntry)
		} else {
			raw, err := fs.ReadFile(root, fileName)
			if err != nil {
				files.ServeHTTP(w, r)
				return
			}
			var buf bytes.Buffer
			gz, _ := gzip.NewWriterLevel(&buf, 5)
			_, _ = gz.Write(raw)
			_ = gz.Close()
			sum := sha256.Sum256(buf.Bytes())
			ct := mime.TypeByExtension(ext)
			if ct == "" {
				ct = "application/octet-stream"
			}
			entry = &embedGzEntry{
				contentType: ct,
				etag:        `W/"` + hex.EncodeToString(sum[:12]) + `-gz"`,
				gzBytes:     buf.Bytes(),
			}
			embedGzCache.Store(fileName, entry)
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
		_, _ = w.Write(entry.gzBytes)
	})
}

func init() {
	_ = mime.AddExtensionType(".webmanifest", "application/manifest+json")
}

// AssetPaths lists the hashed, immutable build assets (/assets/*) so the
// service worker can precache the app shell for the current build.
func AssetPaths() []string {
	var out []string
	_ = fs.WalkDir(assets, "dist/assets", func(p string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			out = append(out, "/"+strings.TrimPrefix(p, "dist/"))
		}
		return nil
	})
	return out
}
