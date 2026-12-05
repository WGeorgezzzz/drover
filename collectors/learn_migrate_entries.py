#!/usr/bin/env python3
"""Idempotent upgrade migration: backfill ALL existing `learning_items` -> `learning_entries`
with pagination, record migrated extra_urls on parent blocks, and initialize default
`learning_people` ONLY for people not yet present (never overwriting user edits).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import learn_classifier as lc

INITIAL_PEOPLE: list[dict[str, Any]] = [
    {
        "name": "徐灵昀",
        "aliases": ["君", "wxid_tuqsssc7jxlv11"],
        "pinned": True,
        "pinned_by": "user",
        "note": "RL/运控/生成模型/方法论高密度推荐",
        "sort_order": 10,
    },
    {
        "name": "山樵Q",
        "aliases": ["wxid_rejbbmbk6ubc12"],
        "pinned": True,
        "pinned_by": "user",
        "note": "个人收藏与主动整理的待学笔记",
        "sort_order": 20,
    },
    {
        "name": "孙俊涵",
        "aliases": ["Junhan Sun", "junhan"],
        "pinned": True,
        "pinned_by": "ai_suggested",
        "note": "高频分享 3DGS/Real2Sim/世界模型/RL 论文与代码",
        "sort_order": 30,
    },
    {
        "name": "翁颢洋",
        "aliases": [],
        "pinned": True,
        "pinned_by": "ai_suggested",
        "note": "灵巧手/运控/具身前沿论文与推文",
        "sort_order": 40,
    },
    {
        "name": "徐圣泽",
        "aliases": [],
        "pinned": True,
        "pinned_by": "ai_suggested",
        "note": "场景重建/HomeWorld/arXiv 前沿论文高频分享",
        "sort_order": 50,
    },
    {
        "name": "叶雷",
        "aliases": ["叶雷 哈工大 上海创智学院"],
        "pinned": True,
        "pinned_by": "ai_suggested",
        "note": "运控/评测基准/架构讨论",
        "sort_order": 60,
    },
    {
        "name": "罗浩洋",
        "aliases": [],
        "pinned": True,
        "pinned_by": "ai_suggested",
        "note": "Agentic/仿真平台/基准前沿分享",
        "sort_order": 70,
    },
    {
        "name": "王樵之",
        "aliases": ["王樵之George"],
        "pinned": False,
        "pinned_by": "user",
        "note": "本人转发（仅归一化别名，默认不占分栏）",
        "sort_order": 200,
    },
]


def _parse_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            if isinstance(v, type(default)):
                return v
        except Exception:
            pass
    return default


def _infer_kind(url: str) -> str:
    u = (url or "").lower()
    if "arxiv.org" in u or "openreview.net" in u or "huggingface.co/papers" in u:
        return "paper"
    if "github.com/" in u:
        return "repo"
    if "bilibili.com" in u or "b23.tv" in u or "youtube.com" in u or "youtu.be" in u:
        return "video"
    if "x.com/" in u or "twitter.com/" in u:
        return "post"
    if "/learn-docs/" in u or "readthedocs.io" in u or "gitbook.io" in u or "docs." in u:
        return "doc"
    if any(k in u for k in ("blog", "spaces.ac.cn", "zhihu.com", "mp.weixin.qq.com", "substack.com", "medium.com")):
        return "blog"
    return "article"


def _http_json(addr: str, path: str, method: str, payload: dict[str, Any]) -> Any:
    headers = {"Content-Type": "application/json"}
    if token := os.getenv("DROVER_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    elif "172.29.250.1" in addr:
        headers["Host"] = "127.0.0.1:18097"
    req = urllib.request.Request(
        addr.rstrip("/") + "/api/v1/" + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method=method,
    )
    with common._open(req, addr) as resp:
        res = json.load(resp)
    if not res.get("ok"):
        raise RuntimeError(f"{method} {path} failed: {res}")
    return res.get("data")


def fetch_all_blocks(addr: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    page = 200
    while True:
        chunk = common.request(addr, f"learn?limit={page}&offset={offset}")
        if not chunk:
            break
        out.extend(chunk)
        if len(chunk) < page:
            break
        offset += len(chunk)
    return out


SEED_VERSION = "people_v1"
DEFAULT_STATE_PATHS = (
    Path("/opt/drover/logs/learn_migration_state.json"),
    Path(__file__).resolve().parent.parent / "logs" / "learn_migration_state.json",
)


def _state_path(explicit: str) -> Path:
    if explicit:
        return Path(explicit)
    for p in DEFAULT_STATE_PATHS:
        if p.parent.exists():
            return p
    return DEFAULT_STATE_PATHS[-1]


def main() -> None:
    p = common.parser("Paginated idempotent migration: learning_items -> learning_entries + initial learning_people")
    p.add_argument("--state-file", default="", help="Migration state marker JSON path")
    args = p.parse_args()

    state_file = _state_path(args.state_file)
    mig_state: dict[str, Any] = {}
    if state_file.exists():
        try:
            mig_state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            mig_state = {}

    cat_before = common.request(args.addr, "learn/catalog")

    # 1. Seed default people ONCE using atomic if_not_exists (never restore user-deleted people on subsequent deploys)
    created_people = 0
    if not mig_state.get(SEED_VERSION):
        for person in INITIAL_PEOPLE:
            if not args.dry_run:
                _http_json(args.addr, "learn/people", "PUT", {**person, "if_not_exists": True})
            created_people += 1
        if not args.dry_run:
            mig_state[SEED_VERSION] = True
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(json.dumps(mig_state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"people seeded ({SEED_VERSION}): {created_people}")
    else:
        print(f"people seed ({SEED_VERSION}) already applied; preserving user edits/deletions")

    alias_map = lc.build_alias_map((cat_before.get("people") or []) + INITIAL_PEOPLE)
    blocks = fetch_all_blocks(args.addr)

    entries: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    block_migrated_urls: dict[str, tuple[dict[str, Any], list[tuple[str, str]]]] = {}
    unmapped_blocks = 0

    for blk in blocks:
        bid = str(blk.get("id") or "")
        if not bid:
            continue
        title = str(blk.get("title") or "").strip()
        summary = str(blk.get("summary") or "").strip()
        src = str(blk.get("source") or "manual").strip()
        channel = str(blk.get("channel") or "").strip()
        raw_sender = str(blk.get("sender") or "").strip()
        sender_parts = [lc.normalize_person(s.strip(), alias_map) for s in raw_sender.replace(" / ", "/").split("/") if s.strip()]
        primary_sender = sender_parts[0] if sender_parts else raw_sender
        occ = str(blk.get("occurred_at") or "").strip()
        tags = _parse_json(blk.get("tags_json"), [])
        meta = _parse_json(blk.get("meta_json"), {})
        main_url = str(blk.get("url") or "").strip()

        def _make_mentions() -> list[dict[str, Any]]:
            ms = []
            for idx_s, sp in enumerate(sender_parts or [primary_sender]):
                if sp:
                    ms.append({
                        "sender": sp,
                        "channel": channel,
                        "source": src,
                        "platform": src,
                        "message_id": f"mig:{bid}:{idx_s}",
                        "shared_at": occ,
                        "comment": "",
                    })
            if not ms and channel:
                ms.append({
                    "sender": "",
                    "channel": channel,
                    "source": src,
                    "platform": src,
                    "message_id": f"mig:{bid}:ch",
                    "shared_at": occ,
                    "comment": "",
                })
            return ms

        block_has_entry = False
        if main_url:
            if main_url.startswith(("http://", "https://")):
                cu = lc.canonical_url(main_url)
                sk, _ = lc.make_source_key(cu, f"blkurl:{bid}")
            else:
                cu = main_url
                sk = str(blk.get("source_key") or f"doc:{bid}")
            if sk and sk not in seen_keys:
                seen_keys.add(sk)
                block_has_entry = True
                entries.append({
                    "source_key": sk,
                    "block_id": bid,
                    "review_status": "accepted",
                    "review_score": 90 if meta.get("curated") else 78,
                    "review_reason": "历史精选知识块主文献" if meta.get("curated") else "存量自动采集文献",
                    "kind": _infer_kind(cu),
                    "title": title,
                    "summary": summary,
                    "url": cu,
                    "source": src,
                    "channel": channel,
                    "sender": primary_sender,
                    "tags": tags[:5],
                    "mentions": _make_mentions(),
                    "occurred_at": occ,
                    "meta": {"migrated_from_block": bid, "primary": True},
                })

        mig_pairs: list[tuple[str, str]] = []
        for idx_u, eu in enumerate(meta.get("extra_urls") or []):
            if isinstance(eu, dict):
                eu_url = str(eu.get("url") or "").strip()
                eu_label = str(eu.get("label") or "").strip()
            else:
                eu_url = str(eu or "").strip()
                eu_label = ""
            if not eu_url.startswith(("http://", "https://")):
                continue
            cu = lc.canonical_url(eu_url)
            sk, _ = lc.make_source_key(cu, f"blkextra:{bid}:{idx_u}")
            if not sk:
                continue
            block_has_entry = True
            if sk in seen_keys:
                # Duplicate URL shared across multiple blocks: preserve mentions on the shared entry
                # WITHOUT falsely marking this second block's extra_url as migrated unless it owns the entry.
                entries.append({
                    "source_key": sk,
                    "mentions_only": True,
                    "source": src,
                    "channel": channel,
                    "sender": primary_sender,
                    "mentions": _make_mentions(),
                    "occurred_at": occ,
                })
                continue
            seen_keys.add(sk)
            mig_pairs.append((eu_url, sk))
            entries.append({
                "source_key": sk,
                "block_id": bid,
                "review_status": "accepted",
                "review_score": 88,
                "review_reason": f"归属知识块「{title[:32]}」的关联文献",
                "kind": _infer_kind(cu),
                "title": eu_label or f"{title[:40]} · 关联资料 {idx_u + 1}",
                "summary": f"关联自知识块：{title}",
                "url": cu,
                "source": src,
                "channel": channel,
                "sender": primary_sender,
                "tags": tags[:4],
                "mentions": _make_mentions(),
                "occurred_at": occ,
                "meta": {"migrated_from_block": bid, "extra": True},
            })
        if mig_pairs:
            block_migrated_urls[bid] = (meta, mig_pairs)
        if not block_has_entry:
            unmapped_blocks += 1

    if args.dry_run:
        print(f"learn_migrate_entries dry-run: blocks={len(blocks)} entries={len(entries)} unmapped_blocks={unmapped_blocks}")
        return

    ins = upd = merged = skip = 0
    for i in range(0, len(entries), 80):
        chunk = entries[i : i + 80]
        res = common.request(args.addr, "learn/entries/ingest", {"entries": chunk})
        ins += int(res.get("inserted", 0))
        upd += int(res.get("updated", 0))
        merged += int(res.get("merged_mentions", 0))
        skip += int(res.get("skipped", 0))

    # Re-read authoritative catalog after ingest and mark migrated_extra_urls ONLY for entries
    # actually owned by each block, using server-side atomic merge_migrated_extra_urls.
    cat_after = common.request(args.addr, "learn/catalog")
    known_after = dict(cat_after.get("known_keys") or {})
    meta_updated = 0
    for bid, (_meta, pairs) in block_migrated_urls.items():
        merge_map: dict[str, str] = {}
        for raw_u, sk in pairs:
            info = known_after.get(sk) or {}
            if info.get("id") and info.get("block_id") == bid:
                merge_map[raw_u] = str(info["id"])
        if merge_map:
            _http_json(args.addr, f"learn/{bid}", "PATCH", {"merge_migrated_extra_urls": merge_map})
            meta_updated += 1

    print(
        f"learn_migrate_entries: blocks={len(blocks)} entries={len(entries)} "
        f"(+{ins}/~{upd}/m{merged}/={skip}) meta_marked={meta_updated} unmapped_blocks={unmapped_blocks}"
    )


if __name__ == "__main__":
    main()
