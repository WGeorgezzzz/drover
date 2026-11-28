"""Import usage summaries for Codex, Claude, Antigravity (agy), and relay."""
import datetime as dt
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path
from common import parser, post, run

LABELS = {
    "claude": "Claude Code (本地 OAuth)",
    "codex": "Codex (GPT-6.2 Astra)",
    "agy": "Antigravity (agy)",
    "sub2api": "个人中转站 (sub2api)",
}


def snapshot(provider, section, stamp, label, account_label=None):
    pct = section.get("used_percent", section.get("used_percentage", section.get("utilization")))
    if pct is None or not 0 <= float(pct) <= 100:
        raise ValueError("missing or invalid usage percentage")
    reset = section.get("resets_at", "") or ""
    if isinstance(reset, (float, int)):
        reset = dt.datetime.fromtimestamp(reset, dt.timezone.utc).isoformat()
    return {
        "provider": provider,
        "account_label": account_label or LABELS.get(provider, provider),
        "used_pct": float(pct),
        "window_label": label,
        "captured_at": stamp,
        "reset_at": reset,
        "remaining_text": f"剩余 {100 - float(pct):g}%",
    }


def codex(path):
    last = None
    with path.open(encoding="utf-8") as f:
        for line in f:
            if '"rate_limits"' not in line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            rate = record.get("payload", {}).get("rate_limits") or {}
            if rate.get("primary"):
                last = snapshot("codex", rate["primary"], record["timestamp"], "周额度窗口")
    return last


def agy_snapshot(status_path=None, brain_dir=None):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if status_path and status_path.is_file():
        doc = json.loads(status_path.read_text(encoding="utf-8-sig"))
        section = doc.get("quota") or doc.get("rate_limits") or doc
        if any(k in section for k in ("used_percent", "used_percentage", "utilization")):
            stamp = dt.datetime.fromtimestamp(status_path.stat().st_mtime, dt.timezone.utc).isoformat()
            return snapshot("agy", section, stamp, doc.get("window_label", "Gemini / Claude 配额"))
    root = brain_dir or (Path.home() / ".gemini/antigravity/brain")
    recent = 0
    if root.is_dir():
        cutoff = time.time() - 86400
        for child in root.iterdir():
            if child.is_dir():
                try:
                    if child.stat().st_mtime >= cutoff:
                        recent += 1
                except OSError:
                    pass
    has_cli = bool(shutil.which("agy") or (Path.home() / "AppData/Local/agy/bin/agy.exe").is_file())
    if not has_cli and recent == 0:
        return None
    return {
        "provider": "agy",
        "account_label": LABELS["agy"],
        "used_pct": 0.0,
        "window_label": "本地 CLI 活跃统计（未开放余额接口）",
        "captured_at": now,
        "reset_at": "",
        "remaining_text": f"CLI {'已就绪' if has_cli else '未安装'} · 近24h {recent} 个会话",
    }


def paseo_usage():
    """Read live usage windows from local Paseo daemon when available."""
    script = Path(os.getenv("APPDATA", "")) / "npm/node_modules/@getpaseo/cli/bin/paseo"
    node = shutil.which("node")
    if script.is_file() and node:
        argv = [node, str(script), "usage", "--json"]
    elif paseo_bin := shutil.which("paseo"):
        argv = [paseo_bin, "usage", "--json"]
    else:
        return []
    try:
        raw = run(argv, timeout=10).strip()
        if "[" not in raw:
            return []
        docs = json.loads(raw[raw.index("["):])
    except Exception:
        return []
    out = []
    for entry in docs:
        report = entry.get("report") or {}
        if report.get("status") != "available":
            continue
        src = (entry.get("sourceId") or "").lower()
        windows = report.get("windows") or []
        if not windows or src not in ("codex", "claude", "agy", "antigravity"):
            continue
        prov = "agy" if src == "antigravity" else src
        win = windows[0]
        pct = float(win.get("usedPct", 0))
        rem = f"剩余 {100 - pct:g}%"
        balances = report.get("balances") or []
        if balances and balances[0].get("remaining") is not None:
            rem += f" · {float(balances[0]['remaining']):,.0f} {balances[0].get('unit', 'credits')}"
        out.append({
            "provider": prov,
            "account_label": LABELS.get(prov, prov),
            "used_pct": pct,
            "window_label": win.get("label") or "周额度窗口",
            "captured_at": entry.get("fetchedAt") or dt.datetime.now(dt.timezone.utc).isoformat(),
            "reset_at": win.get("resetsAt") or "",
            "remaining_text": rem,
        })
    return out


def main():
    p = parser(__doc__)
    p.add_argument("--codex-log", type=Path)
    p.add_argument("--claude-status", type=Path, help="Claude statusLine JSON with rate_limits.five_hour")
    p.add_argument("--agy-status", type=Path, help="Optional Antigravity quota JSON")
    args = p.parse_args()
    items = []
    seen = set()
    for item in paseo_usage():
        items.append(item)
        seen.add(item["provider"])
    path = args.codex_log
    if "codex" not in seen:
        if not path:
            root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"
            path = max(root.glob("*/*/*/rollout-*.jsonl"), key=lambda f: f.stat().st_mtime, default=None)
        if path and (value := codex(path)):
            items.append(value)
            seen.add("codex")
    source = args.claude_status or Path(os.getenv("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "statusline.json"
    if "claude" not in seen and source.is_file():
        doc = json.loads(source.read_text(encoding="utf-8-sig"))
        section = (doc.get("rate_limits") or {}).get("five_hour")
        if section:
            stamp = dt.datetime.fromtimestamp(source.stat().st_mtime, dt.timezone.utc).isoformat()
            items.append(snapshot("claude", section, stamp, "5h 滚动窗口"))
            seen.add("claude")
    agy_src = args.agy_status or (Path(os.getenv("DROVER_AGY_STATUS_FILE")) if os.getenv("DROVER_AGY_STATUS_FILE") else Path.home() / ".gemini/antigravity/quota.json")
    if "agy" not in seen and (agy_item := agy_snapshot(agy_src)):
        items.append(agy_item)
        seen.add("agy")
    if relay := os.getenv("DROVER_RELAY_BASE_URL"):
        headers = {}
        if token := os.getenv("DROVER_RELAY_TOKEN"):
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(relay.rstrip("/") + "/v1/usage", headers=headers)
        with urllib.request.urlopen(req, timeout=5) as r:
            doc = json.load(r)
        items.append(snapshot("sub2api", doc.get("data", doc), dt.datetime.now(dt.timezone.utc).isoformat(), "实时余额"))
        seen.add("sub2api")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if "claude" not in seen and not args.claude_status:
        has_claude = bool(shutil.which("claude"))
        items.append({
            "provider": "claude",
            "account_label": LABELS["claude"],
            "used_pct": 0.0,
            "window_label": "本地 OAuth 认证状态",
            "captured_at": now,
            "reset_at": "",
            "stale": 1,
            "remaining_text": "CLI 已就绪 · 待执行 /login 登录" if has_claude else "未检测到 claude CLI",
        })
    if "sub2api" not in seen:
        items.append({
            "provider": "sub2api",
            "account_label": LABELS["sub2api"],
            "used_pct": 0.0,
            "window_label": "个人中转站余额",
            "captured_at": now,
            "reset_at": "",
            "stale": 1,
            "remaining_text": "未配置 DROVER_RELAY_BASE_URL（可点击「录入额度」）",
        })
    for item in items:
        post(args, "quota/snapshot", item)
    if not items:
        print("No measured usage window found")


if __name__ == "__main__":
    main()
