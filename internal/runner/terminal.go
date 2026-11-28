package runner

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"runtime"
	"strings"
	"time"

	"drover-v2/internal/hostclient"
	"drover-v2/internal/process"
)

type cappedOutput struct {
	buf       bytes.Buffer
	truncated bool
}

func (b *cappedOutput) Write(p []byte) (int, error) {
	n := min(len(p), (256<<10)-b.buf.Len())
	b.buf.Write(p[:n])
	b.truncated = b.truncated || n < len(p)
	return len(p), nil
}

func Terminal(ctx context.Context, host Row, dir, command string) (Row, error) {
	if e := Guard(host); e != nil {
		return nil, e
	}
	if strings.TrimSpace(command) == "" || dir == "" {
		return nil, errors.New("workspace directory and command are required")
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	var cmd *exec.Cmd
	switch host.S("mode") {
	case "hostd":
		res, e := hostclient.Do(ctx, host.S("endpoint"), "POST", "/terminal", nil, Row{"cwd": dir, "command": command}, "")
		if e != nil {
			return nil, e
		}
		defer res.Body.Close()
		if res.StatusCode == 403 {
			return nil, Restricted
		}
		if res.StatusCode != 200 {
			reason, _ := io.ReadAll(io.LimitReader(res.Body, 1024))
			return nil, fmt.Errorf("hostd: %s", reason)
		}
		var v Row
		e = json.NewDecoder(res.Body).Decode(&v)
		return v, e
	case "ssh":
		alias := host.S("ssh_alias")
		if e := checkSSH(ctx, alias); e != nil {
			return nil, e
		}
		cmd = process.Command(ctx, "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", alias, "cd "+quote(dir)+" && sh -c "+quote(command))
	case "", "local":
		if runtime.GOOS == "windows" {
			cmd = process.Command(ctx, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command)
		} else {
			cmd = process.Command(ctx, "sh", "-c", command)
		}
		cmd.Dir = dir
	default:
		return nil, errors.New("unsupported host mode")
	}
	var out, errOut cappedOutput
	cmd.Stdout, cmd.Stderr = &out, &errOut
	cmd.WaitDelay = time.Second
	start := time.Now()
	err := cmd.Run()
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	var exit *exec.ExitError
	if err != nil && !errors.As(err, &exit) {
		return nil, err
	}
	return Row{"exit_code": cmd.ProcessState.ExitCode(), "stdout": out.buf.String(), "stderr": errOut.buf.String(), "duration_ms": time.Since(start).Milliseconds(), "truncated": out.truncated || errOut.truncated}, nil
}
