package runner

import (
	"bufio"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"

	"drover-v2/internal/process"
)

//go:embed ssh_files.py
var fileBrowser string

// SSHFiles streams a single file or directory response, without staging remote
// content on the Hub. The remote helper only receives operator-selected paths.
func SSHFiles(w http.ResponseWriter, r *http.Request, host Row, dir string) error {
	if err := Guard(host); err != nil {
		return err
	}
	alias := host.S("ssh_alias")
	if err := checkSSH(r.Context(), alias); err != nil {
		return err
	}
	media := "0"
	if strings.HasSuffix(r.URL.Path, "/stream") {
		media = "1"
	}
	line := "python3 - " + quote(dir) + " " + quote(r.URL.Query().Get("subpath")) + " " + media + " " + quote(r.Header.Get("Range"))
	cmd := process.Command(r.Context(), "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", alias, line)
	cmd.Stdin = strings.NewReader(fileBrowser)
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	rd := bufio.NewReader(pipe)
	lineBytes, err := rd.ReadBytes('\n')
	if err != nil {
		return fmt.Errorf("remote file browser requires Python 3: %w", err)
	}
	var header struct {
		Status                    int
		Data                      Row
		Mime, Error               string
		First, Last, Size, Length int64
	}
	if err = json.Unmarshal(lineBytes, &header); err != nil {
		return err
	}
	if header.Error != "" {
		return errors.New(header.Error)
	}
	if header.Status == 416 {
		w.Header().Set("Content-Range", fmt.Sprintf("bytes */%d", header.Size))
		w.WriteHeader(416)
		return nil
	}
	if header.Data != nil {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(Row{"ok": true, "data": header.Data})
		return nil
	}
	if header.Status != 200 && header.Status != 206 {
		return errors.New("invalid remote stream")
	}
	w.Header().Set("Content-Security-Policy", "sandbox; default-src 'none'")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Type", header.Mime)
	w.Header().Set("Accept-Ranges", "bytes")
	w.Header().Set("Content-Length", strconv.FormatInt(header.Length, 10))
	if header.Status == 206 {
		w.Header().Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", header.First, header.Last, header.Size))
	}
	w.WriteHeader(header.Status)
	io.CopyN(w, rd, header.Length)
	return nil
}
