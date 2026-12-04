package api

import (
	"bytes"
	"context"
	"drover-v2/internal/process"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

func feishuBaseTokenVal() string  { return strings.TrimSpace(os.Getenv("DROVER_FEISHU_BASE_TOKEN")) }
func feishuTblIntVal() string     { return strings.TrimSpace(os.Getenv("DROVER_FEISHU_TBL_INT")) }
func feishuTblExtVal() string     { return strings.TrimSpace(os.Getenv("DROVER_FEISHU_TBL_EXT")) }
func feishuTblActionsVal() string { return strings.TrimSpace(os.Getenv("DROVER_FEISHU_TBL_ACT")) }

func feishuRunJSPath() string {
	if custom := strings.TrimSpace(os.Getenv("DROVER_LARK_CLI_JS")); custom != "" {
		return custom
	}
	if appData := os.Getenv("APPDATA"); appData != "" {
		return filepath.Join(appData, "npm", "node_modules", "@larksuite", "cli", "scripts", "run.js")
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".npm-global", "lib", "node_modules", "@larksuite", "cli", "scripts", "run.js")
}

var mdLinkRe = regexp.MustCompile(`\[([^\]]+)\]\((https?://[^)]+)\)`)

func stripSummaryMarkdown(s string) string {
	s = strings.TrimSpace(s)
	s = strings.TrimLeft(s, "#")
	s = strings.TrimSpace(s)
	s = strings.ReplaceAll(s, "**", "")
	return strings.TrimSpace(s)
}

func isSummaryLinkLine(line string) bool {
	if !mdLinkRe.MatchString(line) {
		return false
	}
	rest := mdLinkRe.ReplaceAllString(line, "")
	rest = strings.NewReplacer("|", "", "｜", "", "·", "", " ", "", "\t", "", "👉", "", "链接", "", ":", "", "：", "").Replace(rest)
	return rest == ""
}

func (s *Server) cockpitRoutes() {
	s.route("GET "+prefix+"/cockpit/overview", func(r *http.Request, b Row) (any, error) {
		p := strings.TrimSpace(os.Getenv("DROVER_DAILY_SUMMARY_PATH"))
		if p == "" {
			return Row{
				"available":       false,
				"headline":        "",
				"counts_line":     "",
				"urgent_ddls":     []string{},
				"recent_progress": []string{},
				"links":           []Row{},
			}, nil
		}
		rawBytes, err := os.ReadFile(p)
		if err != nil {
			return Row{
				"available":       false,
				"headline":        "",
				"counts_line":     "",
				"urgent_ddls":     []string{},
				"recent_progress": []string{},
				"links":           []Row{},
			}, nil
		}
		info, _ := os.Stat(p)
		updatedAt := ""
		if info != nil {
			updatedAt = info.ModTime().UTC().Format(time.RFC3339)
		}
		text := strings.TrimSpace(string(rawBytes))
		lines := strings.Split(text, "\n")
		headline := ""
		countsLine := ""
		links := []Row{}
		urgent := []string{}
		progress := []string{}
		section := ""

		for _, rawLine := range lines {
			line := strings.TrimSpace(rawLine)
			if line == "" {
				continue
			}
			if isSummaryLinkLine(line) {
				for _, m := range mdLinkRe.FindAllStringSubmatch(line, -1) {
					links = append(links, Row{"label": strings.TrimSpace(m[1]), "url": strings.TrimSpace(m[2])})
				}
				continue
			}
			isBullet := strings.HasPrefix(line, "- ") || strings.HasPrefix(line, "• ") || strings.HasPrefix(line, "* ")
			plain := stripSummaryMarkdown(line)
			if headline == "" && !isBullet {
				headline = plain
				continue
			}
			if !isBullet && (strings.HasPrefix(plain, "未闭环") || strings.HasPrefix(plain, "⚠") || strings.HasPrefix(plain, "数据源")) {
				if countsLine == "" {
					countsLine = plain
				} else {
					countsLine += " · " + plain
				}
				section = ""
				continue
			}
			if !isBullet && (strings.Contains(plain, "紧迫") || strings.Contains(plain, "全天必办") || strings.Contains(plain, "今日必办") || strings.HasPrefix(plain, "🔥")) {
				section = "urgent"
				continue
			}
			if !isBullet && (strings.Contains(plain, "新进展") || strings.Contains(plain, "增量") || strings.HasPrefix(plain, "📌") || strings.HasPrefix(plain, "📈")) {
				section = "progress"
				continue
			}
			if strings.HasPrefix(plain, "👉") {
				section = ""
				continue
			}
			clean := stripSummaryMarkdown(strings.TrimLeft(line, "-•* "))
			if clean == "" {
				continue
			}
			if section == "urgent" {
				urgent = append(urgent, clean)
			} else if section == "progress" {
				progress = append(progress, clean)
			}
		}

		return Row{
			"available":       true,
			"updated_at":      updatedAt,
			"headline":        headline,
			"counts_line":     countsLine,
			"urgent_ddls":     urgent,
			"recent_progress": progress,
			"links":           links,
			"raw":             text,
		}, nil
	})
}

func feishuWriteBackRecord(ctx context.Context, tableID, recordID string, fields map[string]any) error {
	if os.Getenv("DROVER_FEISHU_NO_WRITEBACK") == "1" {
		return nil
	}
	if len(fields) == 0 {
		return nil
	}
	node, err := exec.LookPath("node")
	if err != nil {
		return fmt.Errorf("未检测到 node，无法回写飞书 Base")
	}
	baseToken := feishuBaseTokenVal()
	if baseToken == "" || tableID == "" {
		return nil
	}
	runJS := feishuRunJSPath()
	if _, err := os.Stat(runJS); err != nil {
		return fmt.Errorf("未检测到 lark-cli (%s)，无法回写飞书 Base", runJS)
	}
	payloadBytes, err := json.Marshal(map[string]any{
		"update_records": map[string]any{
			recordID: fields,
		},
	})
	if err != nil {
		return err
	}
	cctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	cmd := process.Command(
		cctx,
		node,
		runJS,
		"base", "+record-batch-update",
		"--base-token", baseToken,
		"--table-id", tableID,
		"--json", string(payloadBytes),
		"--as", "user",
	)
	cmd.Env = append(os.Environ(),
		"LARKSUITE_CLI_NO_UPDATE_NOTIFIER=1",
		"LARKSUITE_CLI_NO_SKILLS_NOTIFIER=1",
	)
	var out, errBuf bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errBuf
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(errBuf.String())
		if msg == "" {
			msg = strings.TrimSpace(out.String())
		}
		if len(msg) > 260 {
			msg = msg[:260] + "…"
		}
		return fmt.Errorf("飞书 Base 回写失败: %s", msg)
	}
	raw := bytes.TrimSpace(out.Bytes())
	if idx := bytes.IndexByte(raw, '{'); idx >= 0 {
		var resp map[string]any
		if json.Unmarshal(raw[idx:], &resp) == nil {
			if ok, exists := resp["ok"].(bool); exists && !ok {
				return fmt.Errorf("飞书 Base 回写拒绝: %v", resp["error"])
			}
		}
	}
	return nil
}

func feishuWriteBackTrack(ctx context.Context, id string, patch Row) error {
	meta := parseMetaMap(patch["meta_json"])
	if strings.HasPrefix(id, "fs-int-") {
		rid := strings.TrimPrefix(id, "fs-int-")
		fields := map[string]any{}
		if v := strings.TrimSpace(patch.S("title")); v != "" {
			fields["主线名称"] = v
		}
		if v, ok := patch["summary_metric"]; ok {
			fields["最新进展与实测指标"] = fmt.Sprint(v)
		}
		if v, ok := patch["blocker"]; ok {
			fields["核心卡点与跨部门依赖"] = fmt.Sprint(v)
		}
		if v := strings.TrimSpace(patch.S("owner")); v != "" {
			fields["负责人与协作者"] = v
		}
		if v := strings.TrimSpace(patch.S("ddl")); v != "" && len(v) == 10 {
			fields["硬节点/DDL"] = v
		}
		if fs := strVal(meta["feishu_status"]); fs != "" {
			fields["当前状态"] = []string{fs}
		} else if st := strings.TrimSpace(patch.S("status")); st != "" {
			mapped := map[string]string{
				"active":   "冲刺中",
				"paused":   "受阻/风险",
				"done":     "阶段完成/待决策",
				"archived": "已终止/取消",
			}[st]
			if mapped != "" {
				fields["当前状态"] = []string{mapped}
			}
		}
		if fp := strVal(meta["feishu_priority"]); fp != "" {
			fields["优先级"] = []string{fp}
		} else if pr := strings.TrimSpace(patch.S("priority")); pr != "" {
			mapped := map[string]string{
				"P0": "P0-硬DDL/阻塞",
				"P1": "P1-核心主线",
				"P2": "P2-持续推进",
			}[pr]
			if mapped != "" {
				fields["优先级"] = []string{mapped}
			}
		}
		return feishuWriteBackRecord(ctx, feishuTblIntVal(), rid, fields)
	}
	if strings.HasPrefix(id, "fs-ext-") {
		rid := strings.TrimPrefix(id, "fs-ext-")
		fields := map[string]any{}
		if v := strings.TrimSpace(patch.S("title")); v != "" {
			fields["主体名称"] = v
		}
		if v, ok := patch["summary_metric"]; ok {
			fields["最新进展与判断"] = fmt.Sprint(v)
		}
		if v, ok := patch["blocker"]; ok {
			fields["核心场景与目标"] = fmt.Sprint(v)
		}
		if v := strings.TrimSpace(patch.S("owner")); v != "" {
			fields["我方对接"] = v
		}
		if v := strings.TrimSpace(patch.S("ddl")); v != "" && len(v) == 10 {
			fields["下次跟进日"] = v
		}
		if stage := strVal(meta["stage"]); stage != "" {
			fields["推进阶段"] = []string{stage}
		} else if st := strings.TrimSpace(patch.S("status")); st != "" {
			mapped := map[string]string{
				"active":   "活跃推进",
				"paused":   "等对方反馈",
				"archived": "暂缓/归档",
			}[st]
			if mapped != "" {
				fields["推进阶段"] = []string{mapped}
			}
		}
		if ball := strVal(meta["ball"]); ball != "" {
			fields["球在谁手里"] = []string{ball}
		}
		if fp := strVal(meta["feishu_priority"]); fp != "" {
			fields["优先级"] = []string{fp}
		} else if pr := strings.TrimSpace(patch.S("priority")); pr != "" {
			mapped := map[string]string{
				"P0": "P0-核心必保",
				"P1": "P1-重点推进",
				"P2": "P2-常规跟进",
			}[pr]
			if mapped != "" {
				fields["优先级"] = []string{mapped}
			}
		}
		return feishuWriteBackRecord(ctx, feishuTblExtVal(), rid, fields)
	}
	return nil
}

func feishuWriteBackTask(ctx context.Context, id string, patch Row) error {
	if !strings.HasPrefix(id, "fs-act-") {
		return nil
	}
	rid := strings.TrimPrefix(id, "fs-act-")
	meta := parseMetaMap(patch["meta_json"])
	fields := map[string]any{}
	if v := strings.TrimSpace(patch.S("title")); v != "" {
		fields["事项名称"] = v
	}
	if v, ok := patch["next_step"]; ok {
		fields["具体上下文与下一步"] = fmt.Sprint(v)
	}
	if v := strings.TrimSpace(patch.S("assignee")); v != "" {
		fields["责任人/催办对象"] = v
	}
	if v := strings.TrimSpace(patch.S("due_date")); v != "" && len(v) == 10 {
		fields["下次跟进日"] = v
	}
	if fs := strVal(meta["feishu_status"]); fs != "" {
		fields["执行状态"] = []string{fs}
	} else if st := strings.TrimSpace(patch.S("status")); st != "" {
		mapped := map[string]string{
			"todo":        "待我处理",
			"in_progress": "进行中",
			"waiting":     "待催办/等回复",
			"done":        "已完成",
			"cancelled":   "已搁置",
		}[st]
		if mapped != "" {
			fields["执行状态"] = []string{mapped}
		}
	}
	if fb := strVal(meta["feishu_ball"]); fb != "" {
		fields["球在谁手里"] = []string{fb}
	} else if bo := strings.TrimSpace(patch.S("ball_owner")); bo != "" {
		mapped := map[string]string{
			"me":    "我",
			"other": "组内同事",
		}[bo]
		if mapped != "" {
			fields["球在谁手里"] = []string{mapped}
		}
	}
	if fp := strVal(meta["feishu_priority"]); fp != "" {
		fields["优先级"] = []string{fp}
	} else if pr := strings.TrimSpace(patch.S("priority")); pr != "" {
		mapped := map[string]string{
			"P0": "P0-逾期/48h急办",
			"P1": "P1-本周必推",
			"P2": "P2-近期跟进",
		}[pr]
		if mapped != "" {
			fields["优先级"] = []string{mapped}
		}
	}
	return feishuWriteBackRecord(ctx, feishuTblActionsVal(), rid, fields)
}

func parseMetaMap(raw any) map[string]any {
	out := map[string]any{}
	switch v := raw.(type) {
	case string:
		_ = json.Unmarshal([]byte(v), &out)
	case map[string]any:
		out = v
	}
	return out
}
