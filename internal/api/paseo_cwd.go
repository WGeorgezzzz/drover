package api

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// Paseo agents are always launched by the daemon on the Drover server, so every
// cwd must be a directory that exists on *this* host. Paths coming from the UI or
// from synced data (Feishu "关键链接与路径", legacy workspaces rows) are often
// Windows paths such as `D:\embodied\foo\REPORT.md`; resolvePaseoCwd maps them
// onto DROVER_WORKSPACE_ROOT and falls back to the closest existing directory.

var winDrivePath = regexp.MustCompile(`^[A-Za-z]:[\\/]`)

// legacyWorkspacePrefixes are Windows roots that correspond to the server
// workspace root (case-insensitive, separators normalised to "/").
var legacyWorkspacePrefixes = []string{"d:/embodied"}

func paseoWorkspaceRoot() string {
	if ws := strings.TrimSpace(os.Getenv("DROVER_WORKSPACE_ROOT")); ws != "" {
		return filepath.Clean(ws)
	}
	if wd, err := os.Getwd(); err == nil {
		return wd
	}
	return "/"
}

func isDir(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.IsDir()
}

// resolvePaseoCwd returns the directory to launch in plus a human-readable note
// when the requested path could not be used verbatim (empty note = used as-is).
func resolvePaseoCwd(raw, root string) (string, string) {
	raw = strings.TrimSpace(strings.Trim(strings.TrimSpace(raw), `"'`))
	if raw == "" {
		return root, ""
	}

	candidate := raw
	if winDrivePath.MatchString(raw) || strings.Contains(raw, `\`) {
		norm := strings.ReplaceAll(raw, `\`, "/")
		low := strings.ToLower(norm)
		rel := ""
		mapped := false
		for _, pre := range legacyWorkspacePrefixes {
			if low == pre || strings.HasPrefix(low, pre+"/") {
				rel = strings.TrimPrefix(norm[len(pre):], "/")
				mapped = true
				break
			}
		}
		if !mapped {
			return root, "工作目录 " + raw + " 是本机 Windows 路径，服务器上无对应目录，已改在 " + root + " 启动"
		}
		candidate = filepath.Join(root, filepath.FromSlash(rel))
	} else if !filepath.IsAbs(raw) {
		candidate = filepath.Join(root, raw)
	}
	candidate = filepath.Clean(candidate)

	if isDir(candidate) {
		if candidate == raw {
			return candidate, ""
		}
		return candidate, "工作目录 " + raw + " 已映射为服务器路径 " + candidate
	}
	// A file path (e.g. REPORT.md) or a not-yet-synced directory: walk up to the
	// nearest existing directory, but never above the workspace root when the
	// path was inside it.
	dir := candidate
	insideRoot := dir == root || strings.HasPrefix(dir, root+string(filepath.Separator))
	if !insideRoot {
		// Unknown absolute path outside the workspace (e.g. a GPU-host /data path):
		// never climb to "/" — launch at the workspace root instead.
		return root, "工作目录 " + raw + " 在服务器上不存在，已改在 " + root + " 启动"
	}
	for {
		parent := filepath.Dir(dir)
		if parent == dir {
			break
		}
		dir = parent
		if !(dir == root || strings.HasPrefix(dir, root+string(filepath.Separator))) {
			dir = root
			break
		}
		if isDir(dir) {
			break
		}
	}
	if !isDir(dir) {
		dir = root
	}
	if st, err := os.Stat(candidate); err == nil && !st.IsDir() && dir == filepath.Dir(candidate) {
		return dir, "工作目录 " + raw + " 指向文件，已在其所在目录 " + dir + " 启动"
	}
	return dir, "工作目录 " + raw + " 在服务器上不存在，已改在 " + dir + " 启动"
}
