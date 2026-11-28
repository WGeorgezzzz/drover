#!/usr/bin/env python3
"""Thin Windows WeChat incremental transport -> Contabo InfoHub primary (/opt/infohub/edge_ingest.py).

Reads ONLY newly changed WeChat sessions directly from the local Windows WeChat DB
using InfoHub's vendored read-only wechat_db reader, tracks a small watermark cursor,
and streams the compact JSON delta over SSH to the Contabo primary InfoHub server.
Zero local AI calls, zero Feishu polling, zero 4GB DB copies.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

KINDS = {
    1: "text",
    3: "image",
    34: "voice",
    42: "card",
    43: "video",
    47: "sticker",
    48: "location",
    49: "link/file",
    50: "call",
    10000: "system",
    10002: "system",
}


def load_cursor(path: Path, default_backfill_hours: int) -> int:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            v = int(data.get("wechat_since", 0))
            if v > 0:
                return v
        except Exception:
            pass
    return int(time.time()) - default_backfill_hours * 3600


def save_cursor(path: Path, ts: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"wechat_since": int(ts), "updated_at": int(time.time())}, indent=2), encoding="utf-8")


def msg_text(rec: dict) -> str:
    kind = KINDS.get(rec.get("base_type"), "other")
    body = " — ".join(str(p).strip() for p in (rec.get("text"), rec.get("title"), rec.get("description")) if p)
    return body if body else f"[{kind}]"


def collect_wechat_delta(infohub_root: Path, since: int, max_per_chat: int = 200) -> tuple[dict, int]:
    wechat_dir = infohub_root / "infohub" / "sources" / "wechat"
    if not wechat_dir.exists():
        raise FileNotFoundError(f"WeChat reader directory not found: {wechat_dir}")
    sys.path.insert(0, str(wechat_dir))
    import wechat_db  # type: ignore

    reader = wechat_db.Reader()
    contacts = reader.contacts()
    names = {c["username"]: (c["remark"] or c["name"] or c["username"]) for c in contacts}
    groups = {c["username"] for c in contacts if c["is_group"]}
    reader.contacts = lambda query="", _c=contacts: _c if not query else [
        c for c in _c if any(query.casefold() in (s or "").casefold() for s in (c["username"], c["name"], c["remark"]))
    ]
    me = getattr(reader, "vault", {}).get("account") or ""

    with closing(reader.connect("contact/contact.db")) as db:
        notify = {u: n for u, n in db.execute("SELECT username, chat_room_notify FROM contact WHERE username IS NOT NULL")}
    with closing(reader.connect("session/session.db")) as db:
        sess_rows = db.execute("SELECT username, unread_count, sort_timestamp, is_hidden FROM SessionTable").fetchall()

    changed = [
        {"username": u, "unread": n or 0, "sort_ts": t or 0, "hidden": h}
        for u, n, t, h in sess_rows
        if u and (t or 0) > since - 120
    ]

    channels_out: list[dict] = []
    messages_out: list[dict] = []
    newest = since

    for s in changed:
        user = s["username"]
        if user.startswith("gh_") or user in ("weixin", "filehelper", "fmessage", "newsapp", "notifymessage"):
            continue
        name = names.get(user, user)
        is_group = user in groups
        # WeChat chat_room_notify: 1 = notify on (not muted), 0 = muted (when notify_on mode)
        raw_notify = notify.get(user)
        muted = (raw_notify == 0) if (is_group and raw_notify is not None) else False
        channels_out.append({
            "channel": user,
            "channel_name": name,
            "is_group": is_group,
            "unread": s["unread"],
            "last_at": s["sort_ts"],
            "muted": muted,
            "chat_mode": "group" if is_group else "p2p",
        })
        newest = max(newest, int(s["sort_ts"] or 0))
        if muted:
            continue
        try:
            res = reader.history(user, since=since - 120, until=None, limit=max_per_chat)
        except Exception:
            continue
        for rec in (res.get("records") or []):
            ts = int(rec.get("timestamp") or 0)
            if ts <= 0:
                continue
            newest = max(newest, ts)
            kind = KINDS.get(rec.get("base_type"), "other")
            if kind in ("sticker", "system"):
                continue
            sender = rec.get("sender_username") or ""
            sender_name = rec.get("sender") or names.get(sender, sender) or name
            item_key = f"{user}:{rec.get('server_id') or rec.get('local_id')}:{ts}"
            messages_out.append({
                "source": "wechat",
                "account": "",
                "item_key": item_key,
                "channel": user,
                "channel_name": name,
                "is_group": int(is_group),
                "sender": sender,
                "sender_name": sender_name,
                "sent_at": ts,
                "kind": kind,
                "text": msg_text(rec)[:4000],
                "link": rec.get("url") or "",
                "from_me": int(bool(me) and sender == me),
            })

    return {"channels": channels_out, "messages": messages_out, "since": since, "newest": newest}, newest


def push_to_remote(remote: str, payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    remote_cmd = "if [ \"$(id -u)\" = \"0\" ]; then su - drover -c 'python3 /opt/infohub/edge_ingest.py'; else python3 /opt/infohub/edge_ingest.py; fi"
    p = subprocess.run(
        [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
            remote,
            remote_cmd,
        ],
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
    ap.add_argument("--infohub-root", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_ROOT", "info-hub")))
    ap.add_argument("--cursor", type=Path, default=Path(__file__).resolve().parent.parent / "logs" / "wechat_edge_cursor.json")
    ap.add_argument("--backfill-hours", type=int, default=48)
    ap.add_argument("--max-per-chat", type=int, default=200)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    since = load_cursor(args.cursor, args.backfill_hours)
    payload, newest = collect_wechat_delta(args.infohub_root, since, args.max_per_chat)
    if args.dry_run:
        print(f"wechat_edge_push dry-run: channels={len(payload['channels'])}, messages={len(payload['messages'])}, since={since}, newest={newest}")
        return
    if not args.remote:
        raise SystemExit("DROVER_REMOTE_SSH / --remote is required")
    if not payload["channels"] and not payload["messages"]:
        print("wechat_edge_push: no new wechat messages")
        return
    res = push_to_remote(args.remote, payload)
    save_cursor(args.cursor, newest)
    print(f"wechat_edge_push: sent ch={len(payload['channels'])} msg={len(payload['messages'])} -> {res}")


if __name__ == "__main__":
    main()
