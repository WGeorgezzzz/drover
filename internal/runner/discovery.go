package runner

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
)

// npm installs a .cmd trampoline on Windows. Execute its known JS entry point
// through Node so user prompts never enter cmd.exe command-line parsing.
func binary(name string) (string, []string, error) {
	path, e := exec.LookPath(name)
	if name != "dsh" {
		return path, nil, e
	}
	entry := os.Getenv("DROVER_DSH_ENTRY")
	if entry == "" {
		if e != nil || !strings.EqualFold(filepath.Ext(path), ".cmd") {
			return path, nil, e
		}
		shim := path
		if raw, err := os.ReadFile(path); err == nil {
			call := regexp.MustCompile("(?im)^call\\s+\"([^\"\\r\\n]+\\.cmd)\"\\s+%\\*")
			if m := call.FindSubmatch(raw); len(m) > 0 && filepath.IsAbs(string(m[1])) {
				shim = string(m[1])
			}
		}
		entry = filepath.Join(filepath.Dir(shim), "..", "@deepseek-ai", "dsh", "lib", "bin.js")
		if _, err := os.Stat(entry); err != nil {
			entry = filepath.Join(filepath.Dir(shim), "node_modules", "@deepseek-ai", "dsh", "lib", "bin.js")
		}
	}
	if st, err := os.Stat(entry); err != nil || st.IsDir() {
		return "", nil, errors.New("set DROVER_DSH_ENTRY to the installed dsh lib/bin.js")
	}
	node, e := exec.LookPath("node")
	return node, []string{entry}, e
}
