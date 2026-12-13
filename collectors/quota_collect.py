"""Import usage summaries for Codex, Claude, Antigravity (agy), Colab, and relay."""
import datetime as dt
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from pathlib import Path
from common import colab_argv, parser, post, run

PASEO_USAGE_ATTEMPTS = (
    (["--refresh", "--json"], 40),
    (["--refresh", "--json"], 40),
    (["--json"], 15),
)
PASEO_TARGET_SOURCES = ("codex", "claude", "agy", "antigravity")
PASEO_AUTH_PROBLEM_KINDS = frozenset({"rejected", "unauthenticated", "auth_required", "expired", "login_required"})
PASEO_AUTH_HTTP_STATUSES = frozenset({401, 403})

LABELS = {
    "claude": "Claude Code (中转额度)",
    "codex": "Codex (GPT-6.2 Astra)",
    "agy": "Antigravity (agy)",
    "colab": "Google Colab",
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


def agy_snapshot(status_path=None, brain_dir=None, allow_cli_fallback=True):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if status_path and status_path.is_file():
        doc = json.loads(status_path.read_text(encoding="utf-8-sig"))
        section = doc.get("quota") or doc.get("rate_limits") or doc
        if any(k in section for k in ("used_percent", "used_percentage", "utilization")):
            stamp = dt.datetime.fromtimestamp(status_path.stat().st_mtime, dt.timezone.utc).isoformat()
            return snapshot("agy", section, stamp, doc.get("window_label", "Gemini / Claude 配额"))
    if not allow_cli_fallback:
        return None
    roots = [brain_dir] if brain_dir is not None else [
        Path.home() / ".gemini/antigravity/brain",
        Path.home() / ".gemini/antigravity-cli/brain",
    ]
    recent = 0
    cutoff = time.time() - 86400
    for root in roots:
        if root.is_dir():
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


def _paseo_base_argv():
    script = Path(os.getenv("APPDATA", "")) / "npm/node_modules/@getpaseo/cli/bin/paseo"
    node = shutil.which("node")
    if script.is_file() and node:
        return [node, str(script), "usage"]
    if paseo_bin := shutil.which("paseo"):
        return [paseo_bin, "usage"]
    return None


def _parse_paseo_entries(docs):
    host_tag = "本机" if os.name == "nt" else "云端"
    out = []
    has_retryable_gap = False
    for entry in docs:
        src = (entry.get("sourceId") or "").lower()
        if src not in PASEO_TARGET_SOURCES:
            continue
        report = entry.get("report") or {}
        status = report.get("status")
        if status != "available":
            if status in ("error", "not_fetched"):
                has_retryable_gap = True
            continue
        windows = report.get("windows") or []
        if not windows:
            continue
        prov = "agy" if src == "antigravity" else src
        win = windows[0]
        pct = float(win.get("usedPct", 0))
        rem = f"剩余 {100 - pct:.1f}%"
        if prov == "agy":
            raw_id = str(entry.get("id") or "")
            short_id = raw_id.split(":", 1)[1][:6] if ":" in raw_id else ""
            acct_email = ((entry.get("account") or {}).get("label") or "").strip()
            ident = acct_email or (f"{host_tag} · {short_id}" if short_id else host_tag)
            acct_label = f"Antigravity ({ident})"
            extra_parts = []
            for w in windows[1:]:
                w_rem = w.get("remainingPct")
                if w_rem is None:
                    continue
                wid = str(w.get("id") or "")
                if wid == "gemini-5h":
                    extra_parts.append(f"5h剩 {float(w_rem):.1f}%")
                elif wid == "3p-weekly":
                    extra_parts.append(f"Claude/GPT周剩 {float(w_rem):.1f}%")
            if extra_parts:
                rem += " · " + " · ".join(extra_parts)
        else:
            acct_label = LABELS.get(prov, prov)
            balances = report.get("balances") or []
            if balances and balances[0].get("remaining") is not None:
                rem += f" · {float(balances[0]['remaining']):,.0f} {balances[0].get('unit', 'credits')}"
        out.append({
            "provider": prov,
            "account_label": acct_label,
            "used_pct": round(pct, 1),
            "window_label": win.get("label") or "周额度窗口",
            "captured_at": entry.get("fetchedAt") or dt.datetime.now(dt.timezone.utc).isoformat(),
            "reset_at": win.get("resetsAt") or "",
            "stale": 0,
            "remaining_text": rem,
        })
    return out, has_retryable_gap


def _paseo_auth_rejection_notes(docs):
    notes = []
    for entry in docs or []:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("sourceId") or "").lower()
        if src not in PASEO_TARGET_SOURCES:
            continue
        report = entry.get("report") or {}
        if report.get("status") != "unavailable":
            continue
        problem = report.get("problem") or {}
        if not problem:
            for le in entry.get("loginErrors") or []:
                cand = ((le or {}).get("report") or {}).get("problem") or {}
                if cand:
                    problem = cand
                    break
        kind = str(problem.get("kind") or "").lower()
        http_status = problem.get("status")
        if kind in PASEO_AUTH_PROBLEM_KINDS or http_status in PASEO_AUTH_HTTP_STATUSES:
            prov = "agy" if src == "antigravity" else src
            parts = [p for p in (f"HTTP {http_status}" if http_status else "", kind) if p]
            notes.append(f"{prov}: {' '.join(parts) or 'auth rejected'}")
    return notes


def paseo_usage(sleep_fn=time.sleep):
    """Read live usage windows from local Paseo daemon when available (refreshing manual sources)."""
    base_argv = _paseo_base_argv()
    if not base_argv:
        return []
    best = []
    best_docs = None
    last_docs = None
    last_err = ""
    for idx, (extra, tout) in enumerate(PASEO_USAGE_ATTEMPTS):
        if idx > 0:
            sleep_fn(2)
        try:
            raw = run([*base_argv, *extra], timeout=tout).strip()
            if "[" not in raw:
                last_err = f"no JSON array in output for {' '.join(extra)}"
                continue
            docs = json.loads(raw[raw.index("["):])
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {str(exc)[:180]}"
            continue
        last_docs = docs
        parsed, has_retryable_gap = _parse_paseo_entries(docs)
        if len(parsed) > len(best):
            best = parsed
            best_docs = docs
        if parsed and not has_retryable_gap:
            notes = _paseo_auth_rejection_notes(docs)
            if notes:
                print(f"quota_collect: paseo auth rejected ({'; '.join(notes)})", file=sys.stderr)
            return parsed
        if not parsed:
            last_err = f"no available usage reports for {' '.join(extra)}"
    notes = _paseo_auth_rejection_notes(best_docs or last_docs)
    if notes:
        print(f"quota_collect: paseo auth rejected ({'; '.join(notes)})", file=sys.stderr)
    if not best and last_err:
        print(f"quota_collect: paseo usage unavailable ({last_err})", file=sys.stderr)
    return best


def _read_dotenv_value(path: Path, key: str) -> str:
    if not path.is_file():
        return ""
    for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == key:
            return v.strip().strip('"').strip("'")
    return ""


def _fetch_relay_usage(base_url: str, token: str) -> dict | None:
    if not base_url or not token:
        return None
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/usage",
        headers={"Authorization": "Bearer " + token},
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        doc = json.load(r)
    return doc.get("data", doc) if isinstance(doc, dict) else None


def claude_relay_snapshot() -> dict | None:
    """Query configured Claude Code relay (/v1/usage) from ~/.claude/settings.json."""
    cfg_path = Path(os.getenv("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "settings.json"
    base_url = os.getenv("ANTHROPIC_BASE_URL", "").strip()
    token = os.getenv("ANTHROPIC_AUTH_TOKEN", "").strip()
    if cfg_path.is_file():
        try:
            env = (json.loads(cfg_path.read_text(encoding="utf-8-sig")) or {}).get("env") or {}
            base_url = base_url or str(env.get("ANTHROPIC_BASE_URL") or "").strip()
            token = token or str(env.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
        except Exception:
            pass
    if not base_url or not token:
        return None
    try:
        doc = _fetch_relay_usage(base_url, token)
    except Exception:
        return None
    if not doc:
        return None
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    quota = doc.get("quota") or {}
    today = (doc.get("usage") or {}).get("today") or {}
    limit = float(quota.get("limit") or 0)
    used = float(quota.get("used") or 0)
    rem = float(quota.get("remaining") if quota.get("remaining") is not None else max(0.0, limit - used))
    today_cost = float(today.get("actual_cost") or today.get("cost") or 0)
    today_req = int(today.get("requests") or 0)
    if limit > 0:
        pct = round(max(0.0, min(100.0, (used / limit) * 100.0)), 1)
        rem_text = f"剩余 ${rem:,.2f} / ${limit:,.0f} · 今日 ${today_cost:.2f} ({today_req}次)"
        wlabel = f"中转额度 (${limit:,.0f} 上限)"
    elif doc.get("balance") is not None:
        bal = float(doc["balance"])
        pct = round(min(100.0, (today_cost / max(1.0, bal + today_cost)) * 100.0), 1)
        rem_text = f"余额 ${bal:,.2f} · 今日 ${today_cost:.2f} ({today_req}次)"
        wlabel = "中转余额"
    else:
        return None
    return {
        "provider": "claude",
        "account_label": LABELS["claude"],
        "used_pct": pct,
        "window_label": wlabel,
        "captured_at": now,
        "reset_at": "",
        "stale": 0,
        "remaining_text": rem_text,
    }


def sub2api_snapshot() -> dict | None:
    """Query personal sub2api relay (/v1/usage) via env or ~/.codex/sub2api.env."""
    base_url = os.getenv("DROVER_RELAY_BASE_URL", "").strip()
    token = os.getenv("DROVER_RELAY_TOKEN", "").strip()
    if not token:
        token = _read_dotenv_value(Path.home() / ".codex" / "sub2api.env", "SUB2API_API_KEY")
        if token and not base_url:
            base_url = "https://api.qiaozhiw.com"
    if not base_url or not token:
        return None
    try:
        doc = _fetch_relay_usage(base_url, token)
    except Exception:
        return None
    if not doc:
        return None
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if any(k in doc for k in ("used_percent", "used_percentage", "utilization")):
        item = snapshot("sub2api", doc, now, "实时余额")
        item["stale"] = 0
        return item
    bal = doc.get("balance")
    if bal is None:
        bal = doc.get("remaining")
    if bal is None:
        return None
    bal_f = float(bal)
    usage = doc.get("usage") or {}
    today = usage.get("today") or {}
    total = usage.get("total") or {}
    today_cost = float(today.get("actual_cost") or today.get("cost") or 0)
    today_req = int(today.get("requests") or 0)
    total_cost = float(total.get("actual_cost") or total.get("cost") or 0)
    pct = round(min(100.0, (total_cost / max(1.0, bal_f + total_cost)) * 100.0), 1)
    return {
        "provider": "sub2api",
        "account_label": LABELS["sub2api"],
        "used_pct": pct,
        "window_label": "钱包余额 · 实时",
        "captured_at": now,
        "reset_at": "",
        "stale": 0,
        "remaining_text": f"余额 ${bal_f:,.2f} · 今日 ${today_cost:.2f} ({today_req}次)",
    }


def colab_snapshot() -> dict | None:
    """Query Google Colab compute unit balance and burn rate via colab CLI."""
    colab_bin = None
    for cand in (
        shutil.which("colab"),
        str(Path.home() / ".local" / "bin" / ("colab.exe" if os.name == "nt" else "colab")),
    ):
        if cand and Path(cand).is_file():
            colab_bin = cand
            break
    if not colab_bin:
        return None
    is_win = os.name == "nt"
    sub_args = ["usage"] if is_win else ["--auth=adc", "usage"]
    cmd = colab_argv(colab_bin, sub_args)
    raw = None
    for _ in range(2):
        try:
            raw = run(cmd, timeout=25)
            break
        except Exception:
            raw = None
    if not raw:
        return None
    bal_m = re.search(r"Current balance:\s*([0-9.]+)", raw, re.I)
    if not bal_m:
        return None
    bal = float(bal_m.group(1))
    rate_m = re.search(r"Usage rate:\s*([0-9.]+)/hr", raw, re.I)
    act_m = re.search(r"Active assignments:\s*(\d+)", raw, re.I)
    rate = float(rate_m.group(1)) if rate_m else 0.0
    active = int(act_m.group(1)) if act_m else 0
    cap = 2500.0 if bal > 500 else 500.0
    if bal > cap:
        cap = bal
    pct = round(max(0.0, min(100.0, (1.0 - bal / cap) * 100.0)), 1)
    acct_label = "Colab (本机 · Windows)" if is_win else "Colab (云端 · ADC)"
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    return {
        "provider": "colab",
        "account_label": acct_label,
        "used_pct": pct,
        "window_label": "Compute Units 余额",
        "captured_at": now,
        "reset_at": "",
        "stale": 0,
        "remaining_text": f"剩余 {bal:,.2f} CU · {rate:.2f}/hr · {active} 活跃会话",
    }


def main():
    p = parser(__doc__)
    p.add_argument("--codex-log", type=Path)
    p.add_argument("--claude-status", type=Path, help="Claude statusLine JSON with rate_limits.five_hour")
    p.add_argument("--agy-status", type=Path, help="Optional Antigravity quota JSON")
    args = p.parse_args()
    has_paseo = bool(_paseo_base_argv())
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
    if "claude" not in seen and (cl_item := claude_relay_snapshot()):
        items.append(cl_item)
        seen.add("claude")
    agy_src = args.agy_status or (Path(os.getenv("DROVER_AGY_STATUS_FILE")) if os.getenv("DROVER_AGY_STATUS_FILE") else Path.home() / ".gemini/antigravity/quota.json")
    if "agy" not in seen and (agy_item := agy_snapshot(agy_src, allow_cli_fallback=not has_paseo)):
        items.append(agy_item)
        seen.add("agy")
    if sub_item := sub2api_snapshot():
        items.append(sub_item)
        seen.add("sub2api")
    if col_item := colab_snapshot():
        items.append(col_item)
        seen.add("colab")
    for item in items:
        post(args, "quota/snapshot", item)
    if not items:
        print("No measured usage window found")
    else:
        print("quota_collect:", ", ".join(f"{x['account_label']}={x['used_pct']}%" for x in items))


if __name__ == "__main__":
    main()
