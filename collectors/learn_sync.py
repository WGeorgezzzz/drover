#!/usr/bin/env python3
"""Contabo cloud learning-item collector: InfoHub (Feishu / WeChat / local_ai) -> Drover /api/v1/learn/ingest.

Runs periodically via Drover's collectors.json (every 30m) and on-demand via
the '同步待学' button in /learn. Reads /opt/infohub/data/hub.db in read-only mode,
extracts high-signal learning resources/papers/repos/courses/technical insights
from Feishu groups, pushed WeChat messages, and local_ai conversations, classifies
them by gap-filling category, and idempotently upserts into learning_items.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import learn_classifier as lc

DEFAULT_HUB_PATHS = (
    Path("/opt/infohub/data/hub.db"),
    Path(__file__).resolve().parent.parent.parent / "info-hub" / "data" / "hub.db",
)

# Channels that are strictly operational/HR/admin and shouldn't feed learning queue
SKIP_CHANNEL_RE = re.compile(
    r"(考勤|报销|行政|人事|HR|物业|食堂|外卖|拼车|快递|审批通知|机器人告警|告警群|监控报警|日程助手|飞书文档助手)",
    re.I,
)


def iso_utc(ts: int | float | None) -> str:
    if not ts or ts <= 0:
        return ""
    if ts > 10_000_000_000:
        ts = ts / 1000.0
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_hub_db(explicit: str) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.exists() else None
    env_p = os.getenv("INFOHUB_DB")
    if env_p and Path(env_p).exists():
        return Path(env_p)
    for p in DEFAULT_HUB_PATHS:
        if p.exists():
            return p
    return None


def clean_title(raw: str, url: str = "") -> str:
    s = re.sub(r"\s+", " ", (raw or "").strip())
    # Strip leading URL if title starts with URL
    if url and s.startswith(url):
        s = s[len(url):].strip(" -—:：")
    if not s and url:
        s = url.removeprefix("https://").removeprefix("http://")
    return s[:120]


def collect_from_hub(db_path: Path, lookback_days: int) -> list[dict]:
    since_ts = int(time.time()) - lookback_days * 86400
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    by_key: dict[str, dict] = {}

    def merge_item(item: dict) -> None:
        key = item["source_key"]
        existing = by_key.get(key)
        if not existing:
            by_key[key] = item
            return
        # Merge mentions and prefer richer title/summary/notes
        meta = existing.setdefault("meta", {})
        groups = set(meta.get("groups") or [])
        if existing.get("channel"):
            groups.add(existing["channel"])
        if item.get("channel"):
            groups.add(item["channel"])
        meta["groups"] = sorted(groups)
        meta["mention_count"] = int(meta.get("mention_count") or 1) + 1
        if len(item.get("summary") or "") > len(existing.get("summary") or ""):
            existing["summary"] = item["summary"]
        if len(item.get("notes") or "") > len(existing.get("notes") or ""):
            existing["notes"] = item["notes"]
        if (item.get("occurred_at") or "") > (existing.get("occurred_at") or ""):
            existing["occurred_at"] = item["occurred_at"]

    try:
        # 1. Scan InfoHub messages (Feishu, WeChat, local_ai)
        rows = conn.execute(
            """
            SELECT id, source, item_key, channel, channel_name, is_group,
                   sender, sender_name, sent_at, kind, text, link
            FROM messages
            WHERE sent_at >= ?
              AND source IN ('feishu', 'lark', 'wechat', 'local_ai')
            ORDER BY sent_at DESC
            LIMIT 4000
            """,
            (since_ts,),
        ).fetchall()

        for r in rows:
            src_raw = (r["source"] or "").lower()
            source = "feishu" if src_raw in ("feishu", "lark") else src_raw
            channel = (r["channel_name"] or r["channel"] or "").strip()
            sender = (r["sender_name"] or r["sender"] or "").strip()
            if SKIP_CHANNEL_RE.search(channel):
                continue

            text = lc.scrub_text(r["text"] or "")
            link = (r["link"] or "").strip()
            urls = []
            if link.startswith("http"):
                urls.append(link)
            for u in lc.extract_urls(text):
                if u not in urls:
                    urls.append(u)

            primary_url = ""
            for u in urls:
                if lc.has_learning_domain(u) and not lc.is_noise(text, u):
                    primary_url = lc.canonical_url(u)
                    break
            if not primary_url and urls and not lc.is_noise(text, urls[0]):
                primary_url = lc.canonical_url(urls[0])

            if lc.is_noise(text, primary_url):
                continue

            has_domain = bool(primary_url and lc.has_learning_domain(primary_url))
            has_signal = bool(lc.LEARNING_SIGNAL_RE.search(text))
            is_vip = ("徐灵昀" in sender or sender == "君" or "山樵" in channel or "山樵" in sender)

            # Qualification gate: keep precision high so /learn stays signal-dense
            if source == "local_ai":
                # Only ingest local_ai mentions that carry a genuine external learning/paper/repo/course URL
                # (never raw internal coding logs starting with [指令]/[结论] without external research links)
                if not primary_url or not has_domain:
                    continue
                if "feishu.cn" in primary_url.lower():
                    continue
                if text.startswith(("[指令]", "[结论]")) and not any(
                    d in primary_url.lower()
                    for d in ("arxiv.org", "openreview.net", "mit.edu", "stanford.edu", "berkeley.edu", "cmu.edu", "distill.pub", "github.io")
                ):
                    continue
            else:
                if is_vip:
                    if not (primary_url or (has_signal and len(text) >= 45)):
                        continue
                else:
                    if has_domain:
                        u_low = primary_url.lower()
                        auto_accept = any(
                            d in u_low
                            for d in ("arxiv.org", "openreview.net", "github.com", "huggingface.co", "mit.edu", "stanford.edu", "berkeley.edu", "cmu.edu", "distill.pub", "spinningup.openai.com")
                        )
                        if not (auto_accept or has_signal):
                            continue
                    elif not (has_signal and len(text) >= 180 and ("论文" in text or "总结" in text or "原理" in text or "教程" in text)):
                        continue

            # Extract clean title & summary
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            first_line = lines[0] if lines else text
            # Handle "Title — Desc" produced by wechat_edge_push
            if " — " in first_line:
                parts = [p.strip() for p in first_line.split(" — ") if p.strip()]
                title = clean_title(parts[0], primary_url)
                summary = " — ".join(parts[1:])[:360] if len(parts) > 1 else text[:300]
            else:
                title = clean_title(first_line, primary_url)
                summary = text[:320]

            if len(title) < 4:
                continue

            fallback_hash = hashlib.sha1(f"{source}:{channel}:{r['item_key'] or title}".encode("utf-8")).hexdigest()[:16]
            source_key, arxiv_id = lc.make_source_key(primary_url, f"{source}:{fallback_hash}")

            if "山樵" in channel or "山樵" in sender:
                norm_source = "shanqiao"
            else:
                norm_source = source

            cls = lc.classify_item(title, summary, text, primary_url, channel, sender)
            item = {
                "source": norm_source,
                "source_key": source_key,
                "category": cls["category"],
                "gap_focus": cls["gap_focus"],
                "priority": cls["priority"],
                "title": title,
                "summary": summary,
                "notes": f"来源：{channel or norm_source}（{sender or '未知'}）\n\n{text[:2400]}",
                "url": primary_url,
                "channel": channel,
                "sender": sender,
                "tags": cls["tags"],
                "meta": {
                    "arxiv_id": arxiv_id,
                    "extra_urls": [lc.canonical_url(u) for u in urls[1:5] if lc.canonical_url(u)],
                    "groups": [channel] if channel else [],
                    "mention_count": 1,
                    "collector": "learn_sync",
                },
                "occurred_at": iso_utc(r["sent_at"]),
            }
            merge_item(item)

        # 2. Scan InfoHub AI-organized resource/topic units that carry learning value
        unit_rows = conn.execute(
            """
            SELECT id, key, kind, title, summary, priority, origin, last_activity_at, created_at
            FROM units
            WHERE last_activity_at >= ?
              AND kind IN ('resource', 'topic', 'digest')
              AND status != 'dismissed'
            ORDER BY last_activity_at DESC
            LIMIT 500
            """,
            (since_ts,),
        ).fetchall()

        for u in unit_rows:
            title = lc.scrub_text(u["title"] or "")
            summary = lc.scrub_text(u["summary"] or "")
            blob = f"{title}\n{summary}"
            if lc.is_noise(blob):
                continue
            urls = lc.extract_urls(blob)
            primary_url = lc.canonical_url(urls[0]) if urls else ""
            has_domain = bool(primary_url and lc.has_learning_domain(primary_url))
            has_signal = bool(lc.LEARNING_SIGNAL_RE.search(blob))
            if not (has_domain or (u["kind"] == "resource" and has_signal)):
                continue
            source_key, arxiv_id = lc.make_source_key(primary_url, f"infohub-unit:{u['key'] or u['id']}")
            origin = (u["origin"] or "").lower()
            source = "feishu" if "feishu" in origin or "lark" in origin else ("wechat" if "wechat" in origin else ("local_ai" if "ai" in origin else "feishu"))
            cls = lc.classify_item(title, summary, summary, primary_url, u["origin"] or "", "")
            merge_item({
                "source": source,
                "source_key": source_key,
                "category": cls["category"],
                "gap_focus": cls["gap_focus"],
                "priority": cls["priority"],
                "title": clean_title(title, primary_url),
                "summary": summary[:360],
                "notes": f"InfoHub AI 归类卡片（{u['kind']} / {u['origin'] or ''}）\n\n{summary[:2400]}",
                "url": primary_url,
                "channel": u["origin"] or "InfoHub 精选",
                "sender": "InfoHub AI",
                "tags": cls["tags"],
                "meta": {
                    "arxiv_id": arxiv_id,
                    "groups": [u["origin"]] if u["origin"] else [],
                    "mention_count": 1,
                    "collector": "learn_sync_unit",
                },
                "occurred_at": iso_utc(u["last_activity_at"] or u["created_at"]),
            })
    finally:
        conn.close()

    return list(by_key.values())


def main() -> None:
    p = common.parser("Sync learning items from Contabo InfoHub (Feishu/WeChat/local_ai) into Drover /learn")
    p.add_argument("--hub-db", default="", help="Path to InfoHub hub.db")
    p.add_argument("--days", type=int, default=30, help="Lookback window in days")
    args = p.parse_args()

    hub_db = find_hub_db(args.hub_db)
    if not hub_db:
        print("learn_sync: InfoHub hub.db not found, skipping")
        return

    items = collect_from_hub(hub_db, args.days)
    if not items:
        print("learn_sync: 0 qualifying learning items found")
        return

    # Post in chunks of 100 to keep payload bounded
    total_ins, total_upd, total_skip = 0, 0, 0
    for i in range(0, len(items), 100):
        chunk = items[i : i + 100]
        if args.dry_run:
            print(f"learn_sync dry-run chunk {i // 100 + 1}: {len(chunk)} items")
            continue
        res = common.request(args.addr, "learn/ingest", {"items": chunk})
        total_ins += int(res.get("inserted", 0))
        total_upd += int(res.get("updated", 0))
        total_skip += int(res.get("skipped", 0))

    if args.dry_run:
        print(f"learn_sync dry-run total: {len(items)} items")
    else:
        print(f"learn_sync: scanned={len(items)} inserted={total_ins} updated={total_upd} skipped={total_skip}")


if __name__ == "__main__":
    main()
