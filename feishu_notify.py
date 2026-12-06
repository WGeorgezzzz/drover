#!/usr/bin/env python3
"""Standalone CLI for sending routed, human-readable Feishu briefs.

Examples:
  python3 /opt/drover/feishu_notify.py \
    --channel research \
    --reporter "Gemini 4 Neon" \
    --topic "Newton 视触觉求解器" \
    --thread-key "newton-solver" \
    --summary "中文论文初稿已完成三模型审稿修订，可直接审阅。" \
    --bullet "盲触觉成功率从 44.4% 提至 74.1%" \
    --action "请审阅中文版，确认后出英文投稿版" \
    --link "打开云文档=https://roboparty.feishu.cn/docx/xxx"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research_engine.feishu_router import (  # noqa: E402
    CHANNEL_BADGES,
    load_channels_config,
    send_channel_markdown,
    send_human_brief,
)


def _parse_links(raw_links: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in raw_links or []:
        if "=" in item:
            lbl, url = item.split("=", 1)
            out.append((lbl.strip(), url.strip()))
        elif item.strip().startswith(("http://", "https://")):
            out.append(("查看详情", item.strip()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Send a routed, human-readable Feishu notification.")
    ap.add_argument(
        "--channel",
        default="research",
        help="Target channel: research | engineering | ops | cockpit | blocker (aliases supported)",
    )
    ap.add_argument("--topic", default="", help="Human-readable project/topic name (no internal slugs)")
    ap.add_argument("--summary", default="", help="One-sentence plain-Chinese conclusion")
    ap.add_argument("--reporter", default="", help="Model or script name (e.g. 'Gemini 4 Neon', 'GPT-6.2 Astra')")
    ap.add_argument("--badge", default="", help="Optional header tag override (e.g. '论文可审阅', '比赛提分')")
    ap.add_argument("--bullet", action="append", default=[], help="Key point bullet (repeatable, max 4)")
    ap.add_argument("--action", default="仅知会，无需操作", help="What the user needs to do")
    ap.add_argument("--link", action="append", default=[], help="Named link in '中文标题=https://...' format")
    ap.add_argument("--thread-key", default="", help="Optional topic key to group replies in the research topic group")
    ap.add_argument("--idempotency-key", default="", help="Optional dedupe key (max 50 chars)")
    ap.add_argument("--raw-markdown", default="", help="Send raw markdown directly to the routed channel")
    ap.add_argument("--no-sanitize", action="store_true", help="Disable automatic path/ID sanitization")
    ap.add_argument("--list-channels", action="store_true", help="Print configured Feishu channels and exit")
    ap.add_argument("--dry-run", action="store_true", help="Preview formatted output without sending")
    args = ap.parse_args()

    if args.list_channels:
        print(json.dumps(load_channels_config(), ensure_ascii=False, indent=2))
        return 0

    if args.raw_markdown:
        res = send_channel_markdown(
            args.channel,
            args.raw_markdown,
            thread_key=args.thread_key,
            idempotency_key=args.idempotency_key,
            dry_run=args.dry_run,
        )
    else:
        if not args.topic and not args.summary:
            ap.error("Provide --topic and --summary (or --raw-markdown)")
        res = send_human_brief(
            channel=args.channel,
            topic=args.topic or CHANNEL_BADGES.get(args.channel, "进展汇报"),
            summary=args.summary,
            reporter=args.reporter,
            badge=args.badge,
            bullets=args.bullet,
            action=args.action,
            links=_parse_links(args.link),
            thread_key=args.thread_key,
            idempotency_key=args.idempotency_key,
            sanitize=not args.no_sanitize,
            dry_run=args.dry_run,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
