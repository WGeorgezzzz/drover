package api

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	mediaCacheMaxBytes = 1500 << 20 // 1.5 GiB disk cap for cached 720p previews + thumbs
	thumbTimeout       = 15 * time.Second
	transcodeTimeout   = 5 * time.Minute
)

var (
	ffmpegPathMu     sync.Mutex
	ffmpegPathCached string
	ffmpegCheckedAt  time.Time

	thumbSem = make(chan struct{}, 2)
	proxySem = make(chan struct{}, 2)

	mediaJobsMu sync.Mutex
	mediaJobs   = make(map[string]*mediaCacheJob)
)

type mediaCacheJob struct {
	done chan struct{}
	path string
	err  error
}

func isVideoArtifactExt(ext string) bool {
	switch strings.ToLower(ext) {
	case ".mp4", ".m4v", ".webm", ".mov", ".ogv", ".mkv":
		return true
	default:
		return false
	}
}

func isFaststartMP4Ext(ext string) bool {
	switch strings.ToLower(ext) {
	case ".mp4", ".m4v", ".mov":
		return true
	default:
		return false
	}
}

func findFFmpegBinary() string {
	ffmpegPathMu.Lock()
	defer ffmpegPathMu.Unlock()
	if ffmpegPathCached != "" && time.Since(ffmpegCheckedAt) < 5*time.Minute {
		return ffmpegPathCached
	}
	if ffmpegPathCached == "" && !ffmpegCheckedAt.IsZero() && time.Since(ffmpegCheckedAt) < 30*time.Second {
		return ""
	}
	ffmpegCheckedAt = time.Now()

	exeName := "ffmpeg"
	if runtime.GOOS == "windows" {
		exeName = "ffmpeg.exe"
	}

	candidates := []string{}
	if env := strings.TrimSpace(os.Getenv("DROVER_FFMPEG_PATH")); env != "" {
		candidates = append(candidates, env)
	}
	if p, err := exec.LookPath(exeName); err == nil {
		ffmpegPathCached = p
		return p
	}
	if exe, err := os.Executable(); err == nil {
		candidates = append(candidates, filepath.Join(filepath.Dir(exe), exeName))
	}
	if home, err := os.UserHomeDir(); err == nil {
		candidates = append(candidates, filepath.Join(home, ".local", "bin", exeName))
	}
	if runtime.GOOS != "windows" {
		candidates = append(candidates, "/opt/drover/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg")
	}

	for _, c := range candidates {
		if st, err := os.Stat(c); err == nil && !st.IsDir() {
			ffmpegPathCached = c
			return c
		}
	}
	ffmpegPathCached = ""
	return ""
}

func mediaCacheDir() (string, error) {
	dir := filepath.Join(os.TempDir(), "drover-media-cache")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	return dir, nil
}

func mediaCacheKey(realPath string, size int64, mtimeNano int64, variant string) string {
	h := sha256.Sum256([]byte(realPath + "|" + strconv.FormatInt(size, 10) + "|" + strconv.FormatInt(mtimeNano, 10) + "|" + variant))
	return hex.EncodeToString(h[:12])
}

func runSingleflightCache(
	ctx context.Context,
	cacheFile string,
	sem chan struct{},
	build func(buildCtx context.Context, tmpFile string) error,
) (string, error) {
	if st, err := os.Stat(cacheFile); err == nil && st.Mode().IsRegular() && st.Size() > 0 {
		return cacheFile, nil
	}

	mediaJobsMu.Lock()
	if job, ok := mediaJobs[cacheFile]; ok {
		mediaJobsMu.Unlock()
		select {
		case <-job.done:
			return job.path, job.err
		case <-ctx.Done():
			return "", ctx.Err()
		}
	}
	job := &mediaCacheJob{done: make(chan struct{})}
	mediaJobs[cacheFile] = job
	mediaJobsMu.Unlock()

	go func() {
		defer func() {
			mediaJobsMu.Lock()
			delete(mediaJobs, cacheFile)
			mediaJobsMu.Unlock()
			close(job.done)
		}()

		sem <- struct{}{}
		defer func() { <-sem }()

		if st, err := os.Stat(cacheFile); err == nil && st.Mode().IsRegular() && st.Size() > 0 {
			job.path = cacheFile
			return
		}

		tmpFile := fmt.Sprintf("%s.tmp.%d.%d", cacheFile, os.Getpid(), time.Now().UnixNano())
		if err := build(context.Background(), tmpFile); err != nil {
			_ = os.Remove(tmpFile)
			job.err = err
			return
		}
		if st, err := os.Stat(tmpFile); err != nil || st.Size() == 0 {
			_ = os.Remove(tmpFile)
			job.err = errors.New("empty ffmpeg output")
			return
		}
		if err := os.Rename(tmpFile, cacheFile); err != nil {
			_ = os.Remove(tmpFile)
			// Another process might have won the rename race.
			if st, statErr := os.Stat(cacheFile); statErr == nil && st.Size() > 0 {
				job.path = cacheFile
				return
			}
			job.err = err
			return
		}
		job.path = cacheFile
		go pruneMediaCache(filepath.Dir(cacheFile))
	}()

	select {
	case <-job.done:
		return job.path, job.err
	case <-ctx.Done():
		return "", ctx.Err()
	}
}

func pruneMediaCache(dir string) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type fileRec struct {
		path  string
		size  int64
		mtime time.Time
	}
	var recs []fileRec
	var total int64
	for _, e := range entries {
		if e.IsDir() || strings.Contains(e.Name(), ".tmp.") {
			continue
		}
		info, err := e.Info()
		if err != nil {
			continue
		}
		total += info.Size()
		recs = append(recs, fileRec{
			path:  filepath.Join(dir, e.Name()),
			size:  info.Size(),
			mtime: info.ModTime(),
		})
	}
	if total <= mediaCacheMaxBytes {
		return
	}
	sort.Slice(recs, func(i, j int) bool { return recs[i].mtime.Before(recs[j].mtime) })
	target := int64(mediaCacheMaxBytes) * 8 / 10
	for _, rec := range recs {
		if total <= target {
			break
		}
		if os.Remove(rec.path) == nil {
			total -= rec.size
		}
	}
}

func ensureVideoThumb(ctx context.Context, realPath string, st os.FileInfo) (string, error) {
	ffmpeg := findFFmpegBinary()
	if ffmpeg == "" {
		return "", errors.New("ffmpeg unavailable")
	}
	dir, err := mediaCacheDir()
	if err != nil {
		return "", err
	}
	key := mediaCacheKey(realPath, st.Size(), st.ModTime().UnixNano(), "thumb360")
	cacheFile := filepath.Join(dir, key+".jpg")

	return runSingleflightCache(ctx, cacheFile, thumbSem, func(buildCtx context.Context, tmpFile string) error {
		runAt := func(seekSec string) error {
			c, cancel := context.WithTimeout(buildCtx, thumbTimeout)
			defer cancel()
			cmd := exec.CommandContext(
				c,
				ffmpeg,
				"-hide_banner", "-loglevel", "error", "-y",
				"-ss", seekSec,
				"-i", realPath,
				"-frames:v", "1",
				"-vf", "scale=360:-2:force_original_aspect_ratio=decrease",
				"-q:v", "5",
				"-f", "image2",
				tmpFile,
			)
			return cmd.Run()
		}
		// Try 0.5s first to avoid black fade-in frames, fall back to 0s for very short clips.
		if err := runAt("0.5"); err == nil {
			if outSt, statErr := os.Stat(tmpFile); statErr == nil && outSt.Size() > 0 {
				return nil
			}
		}
		_ = os.Remove(tmpFile)
		return runAt("0")
	})
}

func ensureVideoPreview720p(ctx context.Context, realPath string, st os.FileInfo) (string, error) {
	ffmpeg := findFFmpegBinary()
	if ffmpeg == "" {
		return "", errors.New("ffmpeg unavailable")
	}
	dir, err := mediaCacheDir()
	if err != nil {
		return "", err
	}
	key := mediaCacheKey(realPath, st.Size(), st.ModTime().UnixNano(), "720p_v1")
	cacheFile := filepath.Join(dir, key+".mp4")

	return runSingleflightCache(ctx, cacheFile, proxySem, func(buildCtx context.Context, tmpFile string) error {
		c, cancel := context.WithTimeout(buildCtx, transcodeTimeout)
		defer cancel()
		cmd := exec.CommandContext(
			c,
			ffmpeg,
			"-hide_banner", "-loglevel", "error", "-y",
			"-i", realPath,
			"-vf", "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2",
			"-c:v", "libx264",
			"-preset", "veryfast",
			"-crf", "28",
			"-pix_fmt", "yuv420p",
			"-c:a", "aac",
			"-b:a", "96k",
			"-ac", "2",
			"-movflags", "+faststart",
			"-f", "mp4",
			tmpFile,
		)
		return cmd.Run()
	})
}

func serveVideoThumb(w http.ResponseWriter, r *http.Request, realPath string, st os.FileInfo) {
	if r.Method == http.MethodHead {
		if findFFmpegBinary() == "" {
			http.Error(w, "ffmpeg unavailable", http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "image/jpeg")
		w.WriteHeader(http.StatusOK)
		return
	}
	thumbPath, err := ensureVideoThumb(r.Context(), realPath, st)
	if err != nil {
		http.Error(w, "video thumbnail unavailable", http.StatusNotFound)
		return
	}
	tf, err := os.Open(thumbPath)
	if err != nil {
		http.Error(w, "video thumbnail open error", http.StatusNotFound)
		return
	}
	defer tf.Close()
	tst, err := tf.Stat()
	if err != nil {
		http.Error(w, "video thumbnail stat error", http.StatusNotFound)
		return
	}
	w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Type", "image/jpeg")
	w.Header().Set("Cache-Control", "private, max-age=86400")
	http.ServeContent(w, r, "thumb.jpg", tst.ModTime(), tf)
}

func serveVideoPreview720p(w http.ResponseWriter, r *http.Request, realPath string, st os.FileInfo) {
	if findFFmpegBinary() == "" {
		http.Error(w, "ffmpeg unavailable for 720p preview", http.StatusNotImplemented)
		return
	}
	if r.Method == http.MethodHead {
		w.Header().Set("Content-Type", "video/mp4")
		w.Header().Set("X-Drover-Preview", "720p")
		w.WriteHeader(http.StatusOK)
		return
	}
	proxyPath, err := ensureVideoPreview720p(r.Context(), realPath, st)
	if err != nil {
		http.Error(w, "720p preview transcode failed: "+err.Error(), http.StatusBadGateway)
		return
	}
	pf, err := os.Open(proxyPath)
	if err != nil {
		http.Error(w, "720p preview open error", http.StatusBadGateway)
		return
	}
	defer pf.Close()
	pst, err := pf.Stat()
	if err != nil {
		http.Error(w, "720p preview stat error", http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Type", "video/mp4")
	w.Header().Set("Cache-Control", "private, max-age=3600")
	w.Header().Set("X-Drover-Preview", "720p")
	http.ServeContent(w, r, st.Name(), pst.ModTime(), pf)
}
