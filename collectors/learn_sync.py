#!/usr/bin/env python3
"""Contabo cloud learning-item collector: InfoHub (Feishu / WeChat) -> Drover /api/v1/learn/ingest.

High-precision mode:
  - Does NOT ingest InfoHub `units` (AI work summaries belong in /inbox, not /learn).
  - Does NOT ingest `local_ai` conversation logs.
  - Only ingests external academic/open-source/course learning resources with clean
    non-URL titles and explicit technical learning signals, skipping internal Feishu docs,
    project/client channels, PR blasts, and bare URL drops.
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

# Operational / internal project / client / admin channels that never feed /learn
SKIP_CHANNEL_RE = re.compile(
    r"(考勤|报销|行政|人事|HR|物业|食堂|外卖|拼车|快递|审批通知|机器人告警|告警群|监控报警|"
    r"日程助手|飞书文档助手|纪要助手|总控台|小比赛|宁德|力高|柏拉蒂|聚天合|上位机|美签|"
    r"客户|周会|例会|调研|交付|INTACT影溯真机|国产大模型\s*API|Siemens|HomeParty\s*Bench|Ombre-Brain)",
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
    # Remove embedded markdown/parenthesized URLs from title
    s = re.sub(r"\(\s*https?://[^)]+\)", "", s).strip()
    if url and s.startswith(url):
        s = s[len(url):].strip(" -—:：")
    s = lc.URL_RE.sub("", s).strip(" -—:：|")
    return s[:120]


def collect_from_hub(db_path: Path, lookback_days: int) -> list[dict]:
    since_ts = int(time.time()) - lookback_days * 86400
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    by_key: dict[str, dict] = {}
    covered_keys = lc.load_curated_covered_keys()

    def merge_item(item: dict) -> None:
        key = item["source_key"]
        existing = by_key.get(key)
        if not existing:
            by_key[key] = item
            return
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
        # Only scan Feishu & WeChat messages (skip local_ai work logs & InfoHub AI units)
        rows = conn.execute(
            """
            SELECT id, source, item_key, channel, channel_name, is_group,
                   sender, sender_name, sent_at, kind, text, link
            FROM messages
            WHERE sent_at >= ?
              AND source IN ('feishu', 'lark', 'wechat')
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
                if lc.has_strong_learning_domain(u) and not lc.is_noise(text, u):
                    primary_url = lc.canonical_url(u)
                    break
            if not primary_url:
                for u in urls:
                    if lc.has_learning_domain(u) and not lc.is_noise(text, u):
                        primary_url = lc.canonical_url(u)
                        break

            # Require a valid external learning URL (no internal Feishu docs, no text-only fragments)
            if not primary_url or lc.is_noise(text, primary_url):
                continue

            has_strong = lc.has_strong_learning_domain(primary_url)
            has_domain = lc.has_learning_domain(primary_url)
            has_signal = bool(lc.LEARNING_SIGNAL_RE.search(text))
            is_vip = ("徐灵昀" in sender or sender == "君" or "山樵" in channel or "山樵" in sender)

            # High-precision qualification gate
            if is_vip:
                if not (has_strong or (has_domain and has_signal)):
                    continue
            else:
                if not (has_strong and has_signal):
                    continue

            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            first_line = lines[0] if lines else text
            if " — " in first_line:
                parts = [p.strip() for p in first_line.split(" — ") if p.strip()]
                title = clean_title(parts[0], primary_url)
                summary = " — ".join(parts[1:])[:360] if len(parts) > 1 else text[:300]
            else:
                title = clean_title(first_line, primary_url)
                summary = text[:320]

            if lc.is_bare_or_broken_title(title, primary_url, text):
                continue

            fallback_hash = hashlib.sha1(f"{source}:{channel}:{r['item_key'] or title}".encode("utf-8")).hexdigest()[:16]
            source_key, arxiv_id = lc.make_source_key(primary_url, f"{source}:{fallback_hash}")
            if source_key in covered_keys:
                continue
            norm_source = "shanqiao" if ("山樵" in channel or "山樵" in sender) else source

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
                    "extra_urls": [lc.canonical_url(u) for u in urls[1:5] if lc.canonical_url(u) and not lc.is_noise("", u)],
                    "groups": [channel] if channel else [],
                    "mention_count": 1,
                    "collector": "learn_sync",
                },
                "occurred_at": iso_utc(r["sent_at"]),
            }
            merge_item(item)
    finally:
        conn.close()

    return list(by_key.values())


def main() -> None:
    p = common.parser("Sync high-signal learning items from Contabo InfoHub into Drover /learn")
    p.add_argument("--hub-db", default="", help="Path to InfoHub hub.db")
    p.add_argument("--days", type=int, default=14, help="Lookback window in days")
    args = p.parse_args()

    hub_db = find_hub_db(args.hub_db)
    if not hub_db:
        print("learn_sync: InfoHub hub.db not found, skipping")
        return

    items = collect_from_hub(hub_db, args.days)
    if not items:
        print("learn_sync: 0 qualifying learning items found")
        return

    total_ins, total_upd, total_skip = 0, 0, 0
    for i in range(0, len(items), 100):
        chunk = items[i : i + 100]
        if args.dry_run:
            print(f"learn_sync dry-run chunk {i // 100 + 1}: {len(chunk)} items")
            for it in chunk:
                print(f"  - [{it['source']}] [{it['category']}/{it['gap_focus']}] {it['title']} | {it['url']}")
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
