#!/usr/bin/env python3
"""Thin Windows local AI conversation delta pusher -> Contabo InfoHub primary (/opt/infohub/edge_ingest.py).

Extracts compact, secret-scrubbed user prompts + final assistant conclusions from local
Antigravity, Codex CLI, and Claude Code sessions, tracks a lightweight watermark cursor,
and streams ONLY new conversation turns over SSH into Contabo InfoHub primary so they:
  1. Get organized into InfoHub-style cards in Drover /inbox
  2. Feed directly into Contabo's scheduled daily report, cockpit patrol, and morning digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SECRET_PATTERNS = [
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,})\b"),
    re.compile(r"\b(ghp_[A-Za-z0-9]{20,})\b"),
    re.compile(r"\b(Bearer\s+[A-Za-z0-9._\-]{20,})\b", re.I),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----[\s\S]+?-----END [A-Z ]+ PRIVATE KEY-----"),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9._\-]{16,}['\"]?"),
]


def scrub(text: str, limit: int = 1800) -> str:
    s = (text or "").strip()
    for rx in SECRET_PATTERNS:
        s = rx.sub("[REDACTED]", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return (s[: limit - 1] + "…") if len(s) > limit else s


def parse_iso_ts(val: str | int | float | None, fallback: float) -> int:
    if isinstance(val, (int, float)) and val > 0:
        return int(val / 1000 if val > 1e11 else val)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            pass
    return int(fallback)


def compact_title(text: str, limit: int = 44) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    s = re.sub(r"<[^>]+>", "", s).strip()
    return (s[: limit - 1] + "…") if len(s) > limit else s


def extract_text_from_content(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for blk in content:
            if isinstance(blk, str):
                parts.append(blk)
            elif isinstance(blk, dict) and blk.get("type") in ("text", "output_text", "input_text"):
                t = blk.get("text") or ""
                if t:
                    parts.append(str(t))
        return "\n".join(parts).strip()
    return ""


def collect_antigravity(home: Path, since: int) -> tuple[list[dict], list[dict], int]:
    root = home / ".gemini" / "antigravity" / "brain"
    if not root.exists():
        return [], [], since
    channels, messages = [], []
    newest = since
    for conv_dir in root.iterdir():
        if not conv_dir.is_dir():
            continue
        tfile = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if not tfile.exists():
            continue
        mtime = tfile.stat().st_mtime
        if mtime < since - 60:
            continue
        cid = conv_dir.name
        title = ""
        conv_msgs = []
        for idx, line in enumerate(tfile.read_text(encoding="utf-8", errors="ignore").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            typ = obj.get("type")
            if typ not in ("USER_INPUT", "PLANNER_RESPONSE"):
                continue
            if typ == "PLANNER_RESPONSE" and obj.get("tool_calls"):
                continue
            txt = extract_text_from_content(obj.get("content"))
            if not txt or len(txt) < 4 or txt.startswith("<CONTEXT_SUMMARY>"):
                continue
            ts = parse_iso_ts(obj.get("created_at"), mtime)
            if typ == "USER_INPUT" and not title:
                title = compact_title(txt)
            if ts <= since:
                continue
            newest = max(newest, ts)
            is_user = typ == "USER_INPUT"
            conv_msgs.append((idx, ts, is_user, txt))
        if not conv_msgs:
            continue
        ch_id = f"agy:{cid[:12]}"
        ch_name = f"本机对话 · Antigravity · {title or cid[:8]}"
        channels.append({
            "source": "local_ai",
            "channel": ch_id,
            "channel_name": ch_name,
            "is_group": False,
            "last_at": max(m[1] for m in conv_msgs),
            "muted": False,
            "chat_mode": "p2p",
        })
        for idx, ts, is_user, txt in conv_msgs[-20:]:
            ikey = f"agy:{cid[:12]}:{idx}:{hashlib.sha1(txt[:120].encode('utf-8', 'ignore')).hexdigest()[:8]}"
            messages.append({
                "source": "local_ai",
                "account": "antigravity",
                "item_key": ikey,
                "channel": ch_id,
                "channel_name": ch_name,
                "is_group": 0,
                "sender": "me" if is_user else "antigravity",
                "sender_name": "王樵之" if is_user else "Antigravity",
                "sent_at": ts,
                "kind": "text",
                "text": scrub(f"[{'指令' if is_user else '结论'}] {txt}"),
                "link": "",
                "from_me": int(is_user),
            })
    return channels, messages, newest


def collect_codex(home: Path, since: int) -> tuple[list[dict], list[dict], int]:
    root = home / ".codex" / "sessions"
    if not root.exists():
        return [], [], since
    channels, messages = [], []
    newest = since
    for p in root.rglob("*.jsonl"):
        mtime = p.stat().st_mtime
        if mtime < since - 60:
            continue
        title, cwd = "", ""
        conv_msgs = []
        for idx, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            typ = obj.get("type")
            payload = obj.get("payload") or {}
            if typ == "session_meta" and isinstance(payload, dict) and not cwd:
                cwd = str(payload.get("cwd") or "")
            elif typ == "event_msg" and isinstance(payload, dict):
                pt = payload.get("type")
                if pt in ("user_message", "agent_message"):
                    txt = str(payload.get("message") or "").strip()
                    if not txt or len(txt) < 4 or txt.startswith("<"):
                        continue
                    ts = parse_iso_ts(obj.get("timestamp"), mtime)
                    if pt == "user_message" and not title:
                        title = compact_title(txt)
                    if ts <= since:
                        continue
                    newest = max(newest, ts)
                    conv_msgs.append((idx, ts, pt == "user_message", txt))
        if not conv_msgs:
            continue
        stem = p.stem[-16:]
        proj = Path(cwd).name if cwd else ""
        ch_id = f"codex:{stem}"
        ch_name = f"本机对话 · Codex · {title or proj or stem}"
        channels.append({
            "source": "local_ai",
            "channel": ch_id,
            "channel_name": ch_name,
            "is_group": False,
            "last_at": max(m[1] for m in conv_msgs),
            "muted": False,
            "chat_mode": "p2p",
        })
        for idx, ts, is_user, txt in conv_msgs[-20:]:
            ikey = f"codex:{stem}:{idx}:{hashlib.sha1(txt[:120].encode('utf-8', 'ignore')).hexdigest()[:8]}"
            messages.append({
                "source": "local_ai",
                "account": "codex",
                "item_key": ikey,
                "channel": ch_id,
                "channel_name": ch_name,
                "is_group": 0,
                "sender": "me" if is_user else "codex",
                "sender_name": "王樵之" if is_user else "Codex",
                "sent_at": ts,
                "kind": "text",
                "text": scrub(f"[{'指令' if is_user else '结论'}] {txt}"),
                "link": "",
                "from_me": int(is_user),
            })
    return channels, messages, newest


def collect_claude(home: Path, since: int) -> tuple[list[dict], list[dict], int]:
    root = home / ".claude" / "projects"
    if not root.exists():
        return [], [], since
    channels, messages = [], []
    newest = since
    for p in root.rglob("*.jsonl"):
        mtime = p.stat().st_mtime
        if mtime < since - 60:
            continue
        title, cwd = "", ""
        conv_msgs = []
        for idx, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not cwd and obj.get("cwd"):
                cwd = str(obj.get("cwd"))
            typ = obj.get("type")
            if typ not in ("user", "assistant"):
                continue
            msg = obj.get("message") or {}
            txt = extract_text_from_content(msg.get("content"))
            if not txt or len(txt) < 4 or txt.startswith("<"):
                continue
            ts = parse_iso_ts(obj.get("timestamp"), mtime)
            if typ == "user" and not title:
                title = compact_title(txt)
            if ts <= since:
                continue
            newest = max(newest, ts)
            conv_msgs.append((idx, ts, typ == "user", txt))
        if not conv_msgs:
            continue
        stem = p.stem[:12]
        proj = Path(cwd).name if cwd else p.parent.name
        ch_id = f"claude:{stem}"
        ch_name = f"本机对话 · Claude · {title or proj or stem}"
        channels.append({
            "source": "local_ai",
            "channel": ch_id,
            "channel_name": ch_name,
            "is_group": False,
            "last_at": max(m[1] for m in conv_msgs),
            "muted": False,
            "chat_mode": "p2p",
        })
        for idx, ts, is_user, txt in conv_msgs[-20:]:
            ikey = f"claude:{stem}:{idx}:{hashlib.sha1(txt[:120].encode('utf-8', 'ignore')).hexdigest()[:8]}"
            messages.append({
                "source": "local_ai",
                "account": "claude",
                "item_key": ikey,
                "channel": ch_id,
                "channel_name": ch_name,
                "is_group": 0,
                "sender": "me" if is_user else "claude",
                "sender_name": "王樵之" if is_user else "Claude Code",
                "sent_at": ts,
                "kind": "text",
                "text": scrub(f"[{'指令' if is_user else '结论'}] {txt}"),
                "link": "",
                "from_me": int(is_user),
            })
    return channels, messages, newest


def load_cursor(path: Path, backfill_hours: int) -> int:
    if path.exists():
        try:
            v = int(json.loads(path.read_text(encoding="utf-8")).get("local_ai_since", 0))
            if v > 0:
                return v
        except Exception:
            pass
    return int(time.time()) - backfill_hours * 3600


def save_cursor(path: Path, ts: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"local_ai_since": int(ts), "updated_at": int(time.time())}, indent=2), encoding="utf-8")


def push_to_remote(remote: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", remote, "python3 /opt/infohub/edge_ingest.py"],
        input=data,
        capture_output=True,
        timeout=90,
    )
    out = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    err = (p.stderr or b"").decode("utf-8", errors="replace").strip()
    if p.returncode != 0:
        raise RuntimeError(f"remote edge_ingest failed (rc={p.returncode}): {err or out}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--remote", default=os.environ.get("DROVER_REMOTE_SSH", ""))
    ap.add_argument("--cursor", type=Path, default=Path(__file__).resolve().parent.parent / "logs" / "local_ai_edge_cursor.json")
    ap.add_argument("--backfill-hours", type=int, default=48)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    home = Path.home()
    since = load_cursor(args.cursor, args.backfill_hours)
    all_ch, all_msg = [], []
    newest = since
    for fn in (collect_antigravity, collect_codex, collect_claude):
        ch, msg, nts = fn(home, since)
        all_ch.extend(ch)
        all_msg.extend(msg)
        newest = max(newest, nts)

    if args.dry_run:
        print(f"local_ai_edge_push dry-run: channels={len(all_ch)}, messages={len(all_msg)}, since={since}, newest={newest}")
        return
    if not all_msg:
        print("local_ai_edge_push: no new local AI turns")
        return
    if not args.remote:
        raise SystemExit("DROVER_REMOTE_SSH / --remote is required")
    res = push_to_remote(args.remote, {"source": "local_ai", "channels": all_ch, "messages": all_msg})
    save_cursor(args.cursor, newest)
    print(f"local_ai_edge_push: sent ch={len(all_ch)} msg={len(all_msg)} -> {res}")


if __name__ == "__main__":
    main()
