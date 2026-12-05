package runner

import (
	"bufio"
	"bytes"
	"context"
	"drover-v2/internal/hostclient"
	"drover-v2/internal/process"
	"drover-v2/internal/store"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strconv"

	"net/url"
	"os"
	"os/exec"
	"path/filepath"

	"regexp"
	"strings"
	"time"
)

type Row = store.Row

var Restricted = errors.New("WAM policy: restricted host")
var denied = regexp.MustCompile("(?i)(^|[^a-z0-9])(?:5090d-(?:0|[7-9]|[0-9]{2,}|[a-z][a-z0-9-]*|[1-6][a-z0-9-]+)|5090-(?:16|17|18|19)|h20-(?:96-)?4)(?:$|[^a-z0-9])")

func Guard(h Row) error {
	if h.S("policy") == "restricted" {
		return Restricted
	}
	for _, k := range []string{"id", "name", "ssh_alias", "endpoint"} {
		if denied.MatchString(h.S(k)) {
			return Restricted
		}
	}
	return nil
}

var defaults = map[string]string{"claude": "", "codex": "", "dsh": "", "agy": "", "mock": "mock"}

func Known(name string) bool { _, ok := defaults[name]; return ok }
func Discover() []Row {
	out := []Row{}
	for _, n := range []string{"claude", "codex", "dsh", "agy", "mock"} {
		path, prefix, e := binary(n)
		if len(prefix) > 0 {
			path = prefix[0]
		}
		out = append(out, Row{"name": n, "available": e == nil || n == "mock", "path": path, "default_model": defaults[n]})
	}
	return out
}

type Request struct {
	MockApproved bool   `json:"mock_approved,omitempty"`
	TurnID       string `json:"turn_id,omitempty"`
	Session      Row    `json:"session"`
	Content      string `json:"content"`
}
type Event struct {
	Kind string `json:"kind"`
	Text string `json:"text,omitempty"`
	Data Row    `json:"data,omitempty"`
}
type Emit func(Event) error

func args(r Request) ([]string, error) {
	s := r.Session
	n := s.S("provider")
	m := s.S("model")
	rid := s.S("provider_session_id")
	var a []string
	switch n {
	case "claude":
		a = []string{"-p", "--output-format", "stream-json", "--verbose"}
		if rid != "" {
			a = append(a, "--resume", rid)
		}
		if m != "" {
			a = append(a, "--model", m)
		}
		if s.S("permission_mode") == "plan" {
			a = append(a, "--permission-mode", "plan")
		}
	case "codex":
		a = []string{"exec"}
		if rid != "" {
			a = append(a, "resume")
		}
		a = append(a, "--json")
		if s.S("permission_mode") == "plan" {
			a = append(a, "-c", `sandbox_mode="read-only"`)
		}
		if m != "" {
			a = append(a, "-m", m)
		}
		if rid != "" {
			a = append(a, rid)
		}
	case "dsh":
		return []string{"headless", "--", r.Content}, nil
	case "agy":
		a = []string{"--output-format", "stream-json"}
		if rid != "" {
			a = append(a, "--conversation", rid)
		}
		if m != "" {
			a = append(a, "--model", m)
		}
		if s.S("permission_mode") == "plan" {
			a = append(a, "--mode", "plan")
		}
		return append(a, "-p", r.Content), nil
	default:
		return nil, fmt.Errorf("unsupported provider %q", n)
	}
	return append(a, "--", r.Content), nil
}
func quote(v string) string { return "'" + strings.ReplaceAll(v, "'", "'\"'\"'") + "'" }
func checkSSH(ctx context.Context, alias string) error {
	if !regexp.MustCompile("^[a-zA-Z0-9][a-zA-Z0-9_.-]*$").MatchString(alias) {
		return fmt.Errorf("invalid ssh alias")
	}
	check, cancel := context.WithTimeout(ctx, 5*time.Second)
	resolved, err := process.Command(check, "ssh", "-G", alias).Output()
	cancel()
	if err != nil {
		return fmt.Errorf("read ssh configuration: %w", err)
	}
	for _, line := range strings.Split(string(resolved), "\n") {
		field, dest, _ := strings.Cut(line, " ")
		if field == "hostname" || field == "proxyjump" || field == "proxycommand" {
			if denied.MatchString(dest) {
				return Restricted
			}
		}
	}

	return nil
}
func Run(ctx context.Context, h Row, r Request, emit Emit, approve func() error) error {
	if e := Guard(h); e != nil {
		return e
	}
	n := r.Session.S("provider")
	if h.S("mode") == "hostd" {
		if n == "mock" && strings.Contains(r.Content, "[APPROVAL]") {
			if e := approve(); e != nil {
				return e
			}
			r.MockApproved = true
		}
		return remote(ctx, h, r, emit)
	}
	if n == "mock" {
		if !r.MockApproved && strings.Contains(r.Content, "[APPROVAL]") {
			if e := approve(); e != nil {
				return e
			}
		}
		for _, ev := range []Event{{Kind: "tool", Data: Row{"name": "inspect_context", "status": "done", "output": "已读取当前会话上下文"}}, {Kind: "text", Text: "**Mock 响应**\n\n"}, {Kind: "text", Text: "已收到消息： "}, {Kind: "text", Text: r.Content}} {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(55 * time.Millisecond):
			}
			if e := emit(ev); e != nil {
				return e
			}
		}
		return nil
	}
	a, e := args(r)
	if e != nil {
		return e
	}
	dir := r.Session.S("worktree_path")
	if dir == "" {
		dir = r.Session.S("cwd")
	}
	if h.S("mode") == "ssh" {
		alias := h.S("ssh_alias")
		if err := checkSSH(ctx, alias); err != nil {
			return err
		}
		var words []string
		for _, v := range append([]string{n}, a...) {
			words = append(words, quote(v))
		}
		line := "env PATH=\"${DROVER_BIN_DIR:-$HOME/.local/bin}:$PATH\" DROVER_SESSION_ID=" + quote(r.Session.S("id")) + " DROVER_ADDR=\"${DROVER_ADDR:-http://127.0.0.1:3020}\" " + strings.Join(words, " ")
		if dir != "" {
			line = "cd " + quote(dir) + " && exec " + line
		}
		a = []string{"-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", alias, line}
		n = "ssh"
		dir = ""
	}
	path, prefix, e := binary(n)
	a = append(prefix, a...)
	if e != nil {
		return e
	}
	cmd := process.Command(ctx, path, a...)
	cmd.Dir = dir
	exe, e := os.Executable()
	if e != nil {
		return e
	}
	addr := os.Getenv("DROVER_ADDR")
	if addr == "" {
		addr = "http://127.0.0.1:3020"
	}
	cliDir := filepath.Dir(exe)
	if cli, err := exec.LookPath("drover"); err == nil {
		if _, err := os.Stat(filepath.Join(cliDir, filepath.Base(cli))); err != nil {
			cliDir = filepath.Dir(cli)
		}
	}
	cmd.Env = append(cmd.Environ(), "PATH="+cliDir+string(os.PathListSeparator)+os.Getenv("PATH"), "DROVER_ADDR="+addr, "DROVER_SESSION_ID="+r.Session.S("id"))
	var errBuf bytes.Buffer
	cmd.Stderr = &errBuf
	pipe, e := cmd.StdoutPipe()
	if e != nil {
		return e
	}
	if e = cmd.Start(); e != nil {
		return e
	}
	scan := bufio.NewScanner(pipe)
	scan.Buffer(make([]byte, 65536), 4<<20)
	for scan.Scan() {
		for _, ev := range normalize(scan.Text()) {
			if e = emit(ev); e != nil {
				cmd.Process.Kill()
				cmd.Wait()
				return e
			}
		}
	}
	if e = scan.Err(); e != nil {
		cmd.Process.Kill()
		cmd.Wait()
		return e
	}
	if e = cmd.Wait(); e != nil {
		msg := strings.TrimSpace(errBuf.String())
		if len(msg) > 400 {
			msg = msg[:400] + "…"
		}
		if msg != "" {
			return fmt.Errorf("%w: %s", e, msg)
		}
		return e
	}
	return nil
}
func normalize(line string) []Event {
	var v struct {
		Type, Event, Session_ID, Thread_ID, Conversation_ID string
		Message                                             struct {
			Content []struct {
				Type, Text, Name string
				Input            any
			}
		}
		Item struct{ Type, Text, Command, Aggregated_Output string }
		Step_Update struct {
			Conversation_ID string `json:"conversation_id"`
			Step_Type       string `json:"step_type"`
			State           string `json:"state"`
			Text_Delta      string `json:"text_delta"`
		} `json:"step_update"`
		Result struct {
			Conversation_ID string `json:"conversation_id"`
			Status          string `json:"status"`
			Response        string `json:"response"`
		} `json:"result"`
	}
	if json.Unmarshal([]byte(line), &v) != nil {
		return []Event{{Kind: "text", Text: line + "\n"}}
	}
	out := []Event{}
	id := v.Session_ID
	if id == "" {
		id = v.Thread_ID
	}
	if id == "" {
		id = v.Conversation_ID
	}
	if id == "" {
		id = v.Step_Update.Conversation_ID
	}
	if id == "" {
		id = v.Result.Conversation_ID
	}
	if id != "" && (v.Event == "" || v.Event == "init") {
		out = append(out, Event{Kind: "resume", Text: id})
	}
	if v.Event == "step_update" {
		if v.Step_Update.Text_Delta != "" {
			out = append(out, Event{Kind: "text", Text: v.Step_Update.Text_Delta})
		} else if v.Step_Update.State == "DONE" && v.Step_Update.Step_Type != "" && v.Step_Update.Step_Type != "user_input" && v.Step_Update.Step_Type != "agent_response" {
			out = append(out, Event{Kind: "tool", Data: Row{"name": v.Step_Update.Step_Type, "status": "done"}})
		}
		return out
	}
	if v.Event == "init" || v.Event == "result" {
		return out
	}
	if v.Type == "assistant" {
		for _, c := range v.Message.Content {
			if c.Type == "text" {
				out = append(out, Event{Kind: "text", Text: c.Text})
			} else if c.Type == "tool_use" {
				out = append(out, Event{Kind: "tool", Data: Row{"name": c.Name, "input": c.Input}})
			}
		}
	}
	if v.Type == "item.completed" {
		if v.Item.Type == "agent_message" {
			out = append(out, Event{Kind: "text", Text: v.Item.Text})
		} else {
			out = append(out, Event{Kind: "tool", Data: Row{"name": v.Item.Type, "input": v.Item.Command, "output": v.Item.Aggregated_Output}})
		}
	}
	return out
}
func remote(ctx context.Context, h Row, r Request, emit Emit) error {
	if r.TurnID == "" {
		r.TurnID = store.ID()
	}
	offset := 0
	defer func() {
		if ctx.Err() != nil {
			stop, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			res, e := hostclient.Do(stop, h.S("endpoint"), "POST", "/exec/"+url.PathEscape(r.TurnID)+"/stop", nil, nil, "")
			if e == nil {
				res.Body.Close()
			}
		}
	}()
	var last error
	for attempt := 0; attempt < 3; attempt++ {
		if attempt > 0 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(200 * time.Millisecond):
			}
		}
		res, e := hostclient.Do(ctx, h.S("endpoint"), "POST", "/exec/stream", url.Values{"offset": {strconv.Itoa(offset)}}, r, "")
		if e != nil {
			last = e
			continue
		}
		if res.StatusCode != 200 {
			res.Body.Close()
			return fmt.Errorf("hostd %s", res.Status)
		}
		d := json.NewDecoder(res.Body)
		for {
			var ev Event
			e = d.Decode(&ev)
			if e != nil {
				last = e
				if e == io.EOF {
					last = io.ErrUnexpectedEOF
				}
				break
			}
			if ev.Kind == "end" {
				res.Body.Close()
				return nil
			}
			if ev.Kind == "error" {
				res.Body.Close()
				return errors.New(ev.Text)
			}
			if e = emit(ev); e != nil {
				res.Body.Close()
				return e
			}
			offset++
		}
		res.Body.Close()
	}
	return last
}
