package api

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestCachedStaticHandlerBrotliSidecar(t *testing.T) {
	dir := t.TempDir()
	js := filepath.Join(dir, "_expo", "static", "a.js")
	if err := os.MkdirAll(filepath.Dir(js), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(js, []byte("console.log('plain plain plain plain')"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(js+".br", []byte("BROTLI"), 0o644); err != nil {
		t.Fatal(err)
	}
	future := time.Now().Add(time.Minute)
	_ = os.Chtimes(js+".br", future, future)
	h := CachedStaticHandler(dir, "/_expo/static/")

	get := func(ae string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodGet, "/_expo/static/a.js", nil)
		if ae != "" {
			req.Header.Set("Accept-Encoding", ae)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec
	}
	for _, ae := range []string{"br", "gzip, deflate, br, zstd"} {
		rec := get(ae)
		if rec.Header().Get("Content-Encoding") != "br" || rec.Body.String() != "BROTLI" {
			t.Errorf("AE %q: got encoding %q body %q", ae, rec.Header().Get("Content-Encoding"), rec.Body.String())
		}
	}
	if rec := get("gzip"); rec.Header().Get("Content-Encoding") != "gzip" {
		t.Errorf("gzip-only client got %q", rec.Header().Get("Content-Encoding"))
	}
	if rec := get("br;q=0, gzip"); rec.Header().Get("Content-Encoding") != "gzip" {
		t.Errorf("br;q=0 client got %q", rec.Header().Get("Content-Encoding"))
	}
	if rec := get(""); rec.Header().Get("Content-Encoding") != "" {
		t.Errorf("identity client got %q", rec.Header().Get("Content-Encoding"))
	}
	// stale sidecar (older than source) must be ignored
	past := time.Now().Add(-time.Hour)
	_ = os.Chtimes(js+".br", past, past)
	if rec := get("br, gzip"); rec.Header().Get("Content-Encoding") == "br" {
		t.Errorf("stale sidecar was served")
	}
}
