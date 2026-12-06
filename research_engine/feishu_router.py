"""Unified Feishu channel router & human-readable brief formatter for Drover / Research Engine.

Design goals:
1. Channel isolation: route research / engineering / ops / cockpit / blocker to dedicated Feishu chats
   instead of mixing everything into the private bot DM.
2. Human-readable by default: every brief explicitly states WHO is reporting (model or module),
   plain-Chinese conclusion, <=4 key points, explicit action needed, and clean named links.
3. Noise sanitization: strip internal Linux/Windows file paths, shell commands, raw schedule IDs,
   and naked internal identifiers before sending to the owner.
4. Topic threading: in the `research` topic group, updates sharing the same `thread_key`
   automatically reply into the same topic thread so one project stays collapsed in one thread.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

BJ_TZ = timezone(timedelta(hours=8))
DEFAULT_OWNER_OPEN_ID = os.getenv("DROVER_FEISHU_USER_OPEN_ID", "")
CHANNELS_CONFIG_PATH = Path(os.getenv("DROVER_FEISHU_CHANNELS_PATH", "/opt/drover/feishu_channels.json"))
THREADS_STATE_PATH = Path(os.getenv("DROVER_FEISHU_THREADS_PATH", "/opt/drover/feishu_topic_threads.json"))

DEFAULT_CHANNELS: dict[str, dict[str, str]] = {
    "research": {
        "name": "科研与论文进展",
        "chat_id": os.getenv("DROVER_FEISHU_CHAT_RESEARCH", ""),
        "chat_mode": "topic",
    },
    "engineering": {
        "name": "工程与比赛战报",
        "chat_id": os.getenv("DROVER_FEISHU_CHAT_ENGINEERING", ""),
        "chat_mode": "group",
    },
    "ops": {
        "name": "系统运维日志",
        "chat_id": os.getenv("DROVER_FEISHU_CHAT_OPS", ""),
        "chat_mode": "group",
    },
    "cockpit": {
        "name": "总控台待办",
        "chat_id": os.getenv("DROVER_FEISHU_CHAT_COCKPIT", ""),
        "chat_mode": "group",
    },
    "blocker": {
        "name": "机器人私聊（仅 P0 阻塞与实时对话）",
        "user_id": DEFAULT_OWNER_OPEN_ID,
        "chat_mode": "p2p",
    },
}

CHANNEL_ALIASES = {
    "paper": "research",
    "papers": "research",
    "idea": "research",
    "lifecycle": "research",
    "compete": "engineering",
    "competition": "engineering",
    "eng": "engineering",
    "code": "engineering",
    "watchdog": "ops",
    "sync": "ops",
    "infra": "ops",
    "system": "ops",
    "todo": "cockpit",
    "dm": "blocker",
    "urgent": "blocker",
    "p0": "blocker",
}

CHANNEL_BADGES = {
    "research": "科研进展",
    "engineering": "工程与比赛",
    "ops": "系统运维",
    "cockpit": "总控台待办",
    "blocker": "需立即拍板",
}


def now_bj_short() -> str:
    return datetime.now(BJ_TZ).strftime("%m-%d %H:%M")


def load_channels_config(path: Path = CHANNELS_CONFIG_PATH) -> dict[str, Any]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("channels"), dict):
                return data
        except Exception:
            pass
    return {
        "owner_open_id": DEFAULT_OWNER_OPEN_ID,
        "channels": DEFAULT_CHANNELS,
        "campaign_titles": {},
    }


def resolve_channel(channel: str) -> tuple[str, dict[str, str]]:
    cfg = load_channels_config()
    raw = (channel or "research").strip().lower()
    canonical = CHANNEL_ALIASES.get(raw, raw)
    channels = cfg.get("channels") or DEFAULT_CHANNELS
    info = channels.get(canonical) or DEFAULT_CHANNELS.get(canonical) or DEFAULT_CHANNELS["research"]
    return canonical, dict(info)


def normalize_reporter(reporter: str) -> str:
    s = (reporter or "").strip()
    if not s:
        return "自动化任务"
    low = s.lower()
    if "neon" in low or "gemini-4" in low or "gemini 4" in low:
        return "Gemini 4 Neon"
    if "astra" in low or "gpt-6.2" in low or "gpt-5" in low or "codex" in low:
        return "GPT-6.2 Astra"
    if "opus" in low:
        return "Claude Opus 5.5"
    if "sonnet" in low:
        return "Claude Sonnet"
    if low in ("engine", "research_engine", "auto-research"):
        return "自动科研引擎"
    if low in ("watchdog", "drover-watchdog"):
        return "Drover 看门狗"
    if low in ("sync", "syncthing", "sync_health_check"):
        return "双端同步巡检"
    return s


def humanize_topic(topic: str, campaign_id: str = "") -> str:
    cfg = load_channels_config()
    cmap = cfg.get("campaign_titles") or {}
    t = (topic or "").strip()
    cid = (campaign_id or "").strip()
    if t and t in cmap:
        return str(cmap[t])
    if not t and cid and cid in cmap:
        return str(cmap[cid])
    candidate = t or cid or "未命名事项"
    # Strip trailing date slug like -20261205 when it looks like a raw campaign slug
    candidate = re.sub(r"-20\d{6}$", "", candidate)
    return candidate


def clean_for_human(text: str, *, max_len: int = 320) -> str:
    """Remove internal paths, shell commands, and noisy machine IDs from human-facing copy."""
    s = (text or "").strip()
    if not s:
        return ""
    # Strip inline shell commands like `PYTHONPATH=/opt/drover ...`
    s = re.sub(r"`?PYTHONPATH=[^`\n]+`?", "", s)
    # Replace local filesystem paths with cleaner hints
    s = re.sub(r"(?:/home/drover|/opt/drover|/srv/drover)/[^\s`，。,;；)）]+", "（详见本地归档）", s)
    s = re.sub(r"[A-Za-z]:\\[^\s`，。,;；)）]+", "（详见本地归档）", s)
    # Strip raw open_id / chat_id / schedule_id noise in parentheses or backticks
    s = re.sub(r"`?(?:ou|oc|om)_[0-9a-fA-F]{16,}`?", "", s)
    # Collapse repeated whitespace / punctuation artifacts
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"（详见本地归档）(?:\s*[、,，/]\s*（详见本地归档）)+", "（详见本地归档）", s)
    s = s.strip(" \t\r\n-—;；")
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def format_human_brief(
    *,
    channel: str,
    topic: str,
    summary: str,
    reporter: str = "",
    badge: str = "",
    bullets: Iterable[str] = (),
    action: str = "仅知会，无需操作",
    links: Iterable[tuple[str, str]] = (),
    sanitize: bool = True,
) -> str:
    """Format a concise, decision-maker-friendly Markdown brief (<= ~10 lines)."""
    canonical, _ = resolve_channel(channel)
    tag = (badge or CHANNEL_BADGES.get(canonical, "进度汇报")).strip()
    title_clean = humanize_topic(topic)
    rep = normalize_reporter(reporter)
    ts = now_bj_short()

    sum_text = clean_for_human(summary, max_len=280) if sanitize else (summary or "").strip()
    act_text = clean_for_human(action, max_len=140) if sanitize else (action or "").strip()

    lines = [
        f"**【{tag}】{title_clean}**",
        f"来源：{rep} ｜ {ts}（北京时间）",
        "",
        f"**结论**：{sum_text or '已完成本轮更新，详情见下方链接。'}",
    ]

    clean_bullets: list[str] = []
    for b in bullets:
        item = clean_for_human(str(b), max_len=180) if sanitize else str(b).strip()
        if item:
            clean_bullets.append(item)
        if len(clean_bullets) >= 4:
            break

    if clean_bullets:
        lines.append("")
        lines.append("**关键要点**")
        for b in clean_bullets:
            lines.append(f"- {b}")

    if act_text:
        lines.append("")
        lines.append(f"**需要你做什么**：{act_text}")

    valid_links: list[str] = []
    for label, url in links:
        u = (url or "").strip()
        lbl = (label or "查看详情").strip()
        if u.startswith("http://") or u.startswith("https://"):
            valid_links.append(f"[{lbl}]({u})")
    if valid_links:
        lines.append("")
        lines.append("**查看文档**：" + " ｜ ".join(valid_links[:4]))

    return "\n".join(lines).strip()


def _load_threads(path: Path = THREADS_STATE_PATH) -> dict[str, Any]:
    if path.is_file():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _save_threads(data: dict[str, Any], path: Path = THREADS_STATE_PATH) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _run_lark_cli(args: list[str], *, timeout: int = 45) -> dict[str, Any]:
    lark_bin = shutil.which("lark-cli")
    if not lark_bin:
        raise RuntimeError("lark-cli not found on PATH")
    env = dict(
        os.environ,
        LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1",
        LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1",
    )
    proc = subprocess.run(
        [lark_bin, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    raw = (proc.stdout or "").strip()
    parsed: dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except Exception:
            idx = raw.find("{")
            if idx >= 0:
                try:
                    parsed = json.loads(raw[idx:])
                except Exception:
                    parsed = {"raw_stdout": raw}
    if proc.returncode != 0 or parsed.get("ok") is False:
        err = parsed.get("error") or proc.stderr or raw
        raise RuntimeError(f"lark-cli failed rc={proc.returncode}: {str(err)[:300]}")
    return parsed


def _extract_mid(res: dict[str, Any]) -> str:
    data = res.get("data") or {}
    if not isinstance(data, dict):
        return ""
    return str(data.get("message_id") or (data.get("message") or {}).get("message_id") or "")


def send_channel_markdown(
    channel: str,
    markdown: str,
    *,
    thread_key: str = "",
    idempotency_key: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send a Markdown message to the resolved Feishu channel, supporting topic thread grouping."""
    canonical, ch = resolve_channel(channel)
    chat_id = ch.get("chat_id", "")
    user_id = ch.get("user_id", "")
    is_topic = ch.get("chat_mode") == "topic"

    tkey = (thread_key or "").strip().lower()
    threads = _load_threads() if (is_topic and tkey) else {}
    existing_root_mid = ""
    if is_topic and tkey:
        entry = threads.get(f"{canonical}:{tkey}") or {}
        if entry.get("chat_id") == chat_id and entry.get("message_id"):
            existing_root_mid = str(entry["message_id"])

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "channel": canonical,
            "channel_name": ch.get("name", canonical),
            "target": chat_id or user_id,
            "reply_to_thread_mid": existing_root_mid,
            "markdown": markdown,
        }

    # Try replying inside existing topic thread first when available
    if existing_root_mid:
        reply_args = [
            "im", "+messages-reply", "--as", "bot",
            "--message-id", existing_root_mid,
            "--reply-in-thread",
            "--markdown", markdown,
        ]
        if idempotency_key:
            reply_args.extend(["--idempotency-key", idempotency_key[:50]])
        try:
            res = _run_lark_cli(reply_args)
            return {
                "ok": True,
                "channel": canonical,
                "channel_name": ch.get("name", canonical),
                "target": chat_id,
                "threaded": True,
                "root_message_id": existing_root_mid,
                "message_id": _extract_mid(res),
            }
        except Exception:
            # Fall back to posting a fresh topic if root message was deleted/inaccessible
            pass

    send_args = ["im", "+messages-send", "--as", "bot"]
    if chat_id:
        send_args.extend(["--chat-id", chat_id])
    else:
        send_args.extend(["--user-id", user_id or DEFAULT_OWNER_OPEN_ID])
    if idempotency_key:
        send_args.extend(["--idempotency-key", idempotency_key[:50]])

    try:
        res = _run_lark_cli([*send_args, "--markdown", markdown])
    except Exception:
        # Safe fallback to plain text if markdown post rejects any edge formatting
        res = _run_lark_cli([*send_args, "--text", markdown])

    mid = _extract_mid(res)
    if is_topic and tkey and mid and chat_id:
        threads[f"{canonical}:{tkey}"] = {
            "chat_id": chat_id,
            "message_id": mid,
            "updated_at": datetime.now(BJ_TZ).isoformat(),
        }
        _save_threads(threads)

    return {
        "ok": True,
        "channel": canonical,
        "channel_name": ch.get("name", canonical),
        "target": chat_id or user_id,
        "threaded": False,
        "message_id": mid,
    }


def send_human_brief(
    *,
    channel: str,
    topic: str,
    summary: str,
    reporter: str = "",
    badge: str = "",
    bullets: Iterable[str] = (),
    action: str = "仅知会，无需操作",
    links: Iterable[tuple[str, str]] = (),
    thread_key: str = "",
    idempotency_key: str = "",
    sanitize: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    md = format_human_brief(
        channel=channel,
        topic=topic,
        summary=summary,
        reporter=reporter,
        badge=badge,
        bullets=bullets,
        action=action,
        links=links,
        sanitize=sanitize,
    )
    return send_channel_markdown(
        channel,
        md,
        thread_key=thread_key,
        idempotency_key=idempotency_key,
        dry_run=dry_run,
    )
