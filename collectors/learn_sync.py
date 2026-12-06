#!/usr/bin/env python3
"""Unified Contabo cloud learning pipeline (two decoupled phases):

Phase 1 (Lossless Discovery & Persistence):
  - Incrementally scans InfoHub messages (Feishu + WeChat) via persistent cursor
    (or explicit --days backfill) with full pagination (no 8000-row cap, no 3-URL cap).
  - Extracts all non-hard-noise external URLs and document attachments from everyone.
  - Preserves true sender & stable event IDs (platform, chat_id, message_id).
  - Strips URL credentials; credential-dependent private links are autonomously filtered locally as `rejected` (never sent to LLM and never piled into manual review).
  - Appends mentions_only updates for ALL already-reviewed keys (accepted/needs_review/rejected).
  - Persists ALL genuinely new candidates as `pending` in batches before advancing cursor.

Phase 2 (Budgeted Metadata Fetch + Batch LLM Review & Clustering):
  - Pulls up to `--max-review` pending entries from `/api/v1/learn/catalog` (covering both
    cloud InfoHub discoveries and Windows edge WeChat muted-group discoveries).
  - Expands short links safely (pinned-IP DNS-rebinding proof) and migrates short-link keys
    atomically via `previous_source_key`.
  - Sends sanitized payloads + relevance-selected existing block catalog to LLM.
  - Supports `new_block_group` so same-batch novel papers share one newly created block.
  - Validates every LLM result item independently (type, finite score, decision/score gate).
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import learn_classifier as lc

DEFAULT_HUB_PATHS = (
    Path("/opt/infohub/data/hub.db"),
    Path(__file__).resolve().parent.parent.parent / "info-hub" / "data" / "hub.db",
)
DEFAULT_CURSOR_PATHS = (
    Path("/opt/drover/logs/learn_hub_cursor.json"),
    Path(__file__).resolve().parent.parent / "logs" / "learn_hub_cursor.json",
)
DEFAULT_LLM_BASE_URL = "https://api.qiaozhiw.com/v1"
DEFAULT_LLM_MODEL = "gpt-6.2-astra"
DEFAULT_ENV_FILES = (
    Path("/home/drover/.codex/sub2api.env"),
    Path("/opt/drover/.env"),
)

ATTACHMENT_RE = re.compile(r"([^\s/\\<>:\"|?*]{3,100}\.(?:pdf|pptx?|docx?|md))\b", re.I)

REVIEW_SYSTEM_PROMPT = """你是王樵之（具身智能/机器人研究者与工程负责人，方向涵盖 RL/MBRL/WBC/人形运控、世界模型 JEPA/WAM、3DGS/Real2Sim/仿真物理、灵巧手/触觉/力控、扩散/流匹配策略、AI Agent/RSI/评测基准、数学优化与机器人硬件工程）的「学习资料审核与知识块整理助手」。

你的任务是对一批群聊/私聊转发的外部链接、文档，以及用户个人的知乎阅读历史（`source: "zhihu"`）做两件事：
1. **全自主二元审核学习价值（禁止甩给用户人工确认）**：
   - `accept`（score 70–100）：有明确学习/科研/工程参考价值的论文、开源仓库、技术博客、教程课程、高信息密度技术推文/视频/文档、重要评测基准、具体竞品工程/机构拆解或行业深度技术分析（含高信息密度知乎技术回答与专栏、重要行业合规/出口管制公告）。即使群友只发了裸链接没写评论，只要抓取到的网页/论文/仓库本身干货满满，也应 `accept`！
   - `reject`（score 0–69）：凡不达 `accept` 标准的边界内容或噪声，一律自主直接 `reject`，绝不输出 `needs_review`！包括：广告营销、购物/餐饮、会议通知/日程、闲聊八卦、搞笑/情感/社会热点/情绪吐槽类知乎回答或短想法、招聘求职、工具登录/余额查询页、自家 RoboParty/RoboHome/ECM 宣传或内部业务汇报/进度同步/需求讨论、无法抓取正文且缺少技术上下文的内部飞书裸链接（wiki/docx/base/sheets/file/minutes/folder）与无 URL 裸附件名、被登录墙拦截且无实质技术细节的短链、纯行业简讯/每日新闻汇总、个人主页入口、或与已有正式项目页/论文重复的转发短帖。
2. **清洗标题摘要 + 智能归并到知识块**：
   - `clean_title`：干净精炼的中文或中英双语标题（≤55字），绝不允许保留“hello大家好”“转发”“看这个”等聊天口水话或裸 URL。
   - `summary`：一句话中文核心看点（≤120字），说清它解决什么问题、有什么核心机制或启发。
   - `kind`：`paper` | `repo` | `blog` | `video` | `post` | `doc` | `article` 之一。
   - `tags`：2–4 个简洁主题标签（如 `3DGS`, `Real2Sim`, `RL`, `JEPA`, `灵巧手`, `Benchmark`, `WBC`, `优化器`），不要把人名写进 tags。
   - **归并原则（核心）**：
     - 仔细对照输入的 `existing_blocks`（已有知识块目录）。如果新文献与某个已有知识块属于同一细分学习主题，**优先填写 `merge_block_id` 合并进该已有知识块**，不要碎片化新建重复块！
     - 只有当现有知识块里确实没有高度匹配的主题时，才把 `merge_block_id` 留空 `""`，并填写 `new_block: {category, gap_focus, priority, title, summary}` 新建主题块。
     - 如果**本批次内有多条候选属于同一个新主题**，请为它们填写相同的 `new_block_group`（例如 `"grp-1"`）以及一致的 `new_block`，服务端会在事务内只新建一次知识块并将它们自动归并到同一块！
     - `category` 必须严格取自：`foundation`、`rl`、`control`、`emerging`、`tool`。
     - `priority` 严格取自 `P0` / `P1` / `P2`。

只返回一个合法 JSON 对象，格式严格为：
{
  "results": [
    {
      "item_id": "c1",
      "decision": "accept" | "reject",
      "score": 85,
      "reason": "简短中文审核理由",
      "kind": "paper",
      "clean_title": "...",
      "summary": "...",
      "tags": ["..."],
      "merge_block_id": "",
      "new_block_group": "",
      "new_block": {
        "category": "control",
        "gap_focus": "仿真物理与Real2Sim",
        "priority": "P1",
        "title": "...",
        "summary": "..."
      }
    }
  ]
}
"""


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


def resolve_cursor_path(explicit: str) -> Path:
    if explicit:
        return Path(explicit)
    for p in DEFAULT_CURSOR_PATHS:
        if p.parent.exists():
            return p
    return DEFAULT_CURSOR_PATHS[-1]


def load_hub_cursor(path: Path) -> dict[str, int]:
    if path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {"last_id": int(d.get("last_id") or 0), "last_sent_at": int(d.get("last_sent_at") or 0)}
        except Exception:
            pass
    return {"last_id": 0, "last_sent_at": 0}


def save_hub_cursor(path: Path, last_id: int, last_sent_at: int) -> None:
    """Lock-protected monotonic cursor update with unique PID/ns temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with open(lock_path, "a+", encoding="utf-8") as lf:
        try:
            import fcntl
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        except Exception:
            pass
        try:
            cur = load_hub_cursor(path)
            merged_id = max(int(cur.get("last_id") or 0), int(last_id))
            merged_sent = max(int(cur.get("last_sent_at") or 0), int(last_sent_at))
            tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            tmp.write_text(
                json.dumps({"last_id": merged_id, "last_sent_at": merged_sent, "updated_at": int(time.time())}, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        finally:
            try:
                import fcntl
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass


def normalize_event_msg_id(platform: str, chat_id: str, raw_key: str, fallback_num: int) -> str:
    """Produce a stable message_id consistent across InfoHub cloud and WeChat edge paths."""
    k = str(raw_key or "").strip()
    if platform == "wechat" and k:
        # InfoHub wechat item_key format is often `<chat_id>:<server_id>:<ts>` or `<server_id>`
        parts = [p for p in k.split(":") if p]
        for seg in parts:
            if seg.isdigit() and seg != "0" and len(seg) >= 12:
                return seg
        if len(parts) >= 2 and parts[1].isdigit() and parts[1] != "0":
            return parts[1]
    if k and k != "0":
        return k
    return f"{platform}:{chat_id}:{fallback_num}"


def post_entries_chunked(addr: str, entries: list[dict[str, Any]], max_bytes: int = 1_500_000, max_items: int = 80) -> dict[str, int]:
    """Byte-bounded idempotent batching (never exceeds droverd's 4 MiB body limit)."""
    totals = {"inserted": 0, "updated": 0, "merged_mentions": 0, "skipped": 0, "blocks_created": 0}
    expanded: list[dict[str, Any]] = []
    # Split oversized mention lists on a single entry into idempotent mention shards
    for ent in entries:
        ms = ent.get("mentions") or []
        if len(ms) <= 150:
            expanded.append(ent)
            continue
        first = dict(ent)
        first["mentions"] = ms[:150]
        expanded.append(first)
        for off in range(150, len(ms), 150):
            expanded.append({
                "source_key": ent["source_key"],
                "mentions_only": True,
                "source": ent.get("source", "wechat"),
                "channel": ent.get("channel", ""),
                "sender": ent.get("sender", ""),
                "occurred_at": ent.get("occurred_at", ""),
                "mentions": ms[off : off + 150],
            })

    batch: list[dict[str, Any]] = []
    batch_bytes = 32
    def _flush() -> None:
        nonlocal batch, batch_bytes
        if not batch:
            return
        res = common.request(addr, "learn/entries/ingest", {"entries": batch})
        for k in totals:
            totals[k] += int(res.get(k, 0))
        batch = []
        batch_bytes = 32

    for item in expanded:
        sz = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
        if batch and (len(batch) >= max_items or batch_bytes + sz > max_bytes):
            _flush()
        batch.append(item)
        batch_bytes += sz
    _flush()
    return totals


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def resolve_llm_config() -> tuple[str, str, str]:
    merged: dict[str, str] = {}
    for fp in DEFAULT_ENV_FILES:
        merged.update(_load_env_file(fp))
    base_url = (
        os.getenv("DROVER_LEARN_LLM_BASE_URL")
        or os.getenv("SUB2API_BASE_URL")
        or merged.get("DROVER_LEARN_LLM_BASE_URL")
        or merged.get("SUB2API_BASE_URL")
        or DEFAULT_LLM_BASE_URL
    ).rstrip("/")
    api_key = (
        os.getenv("DROVER_LEARN_LLM_API_KEY")
        or os.getenv("SUB2API_API_KEY")
        or merged.get("DROVER_LEARN_LLM_API_KEY")
        or merged.get("SUB2API_API_KEY")
        or ""
    )
    model = (
        os.getenv("DROVER_LEARN_LLM_MODEL")
        or merged.get("DROVER_LEARN_LLM_MODEL")
        or DEFAULT_LLM_MODEL
    )
    return base_url, api_key, model


def _is_short_host(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
        return host in lc.SHORT_LINK_HOSTS
    except Exception:
        return False


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("["):
        try:
            v = json.loads(raw)
            return v if isinstance(v, list) else []
        except Exception:
            return []
    return []


def extract_hub_candidates(
    db_path: Path,
    *,
    since_ts: int,
    after_id: int,
    alias_map: dict[str, str],
) -> tuple[list[dict[str, Any]], int, int]:
    """Paginate through ALL matching Feishu + WeChat messages in InfoHub (no 8000-row or 3-URL cap)."""
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    by_raw_key: dict[str, dict[str, Any]] = {}
    max_id = after_id
    max_sent = since_ts
    page_size = 1000
    cur_id = after_id

    try:
        while True:
            if after_id > 0:
                rows = conn.execute(
                    """
                    SELECT id, source, item_key, channel, channel_name, is_group,
                           sender, sender_name, sent_at, kind, text, link
                    FROM messages
                    WHERE id > ?
                      AND source IN ('feishu', 'lark', 'wechat')
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (cur_id, page_size),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, source, item_key, channel, channel_name, is_group,
                           sender, sender_name, sent_at, kind, text, link
                    FROM messages
                    WHERE sent_at >= ? AND id > ?
                      AND source IN ('feishu', 'lark', 'wechat')
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (since_ts, cur_id, page_size),
                ).fetchall()
            if not rows:
                break

            for r in rows:
                mid = int(r["id"] or 0)
                sent_at = int(r["sent_at"] or 0)
                if mid > cur_id:
                    cur_id = mid
                if mid > max_id:
                    max_id = mid
                if sent_at > max_sent:
                    max_sent = sent_at

                src_raw = (r["source"] or "").lower()
                platform = "feishu" if src_raw in ("feishu", "lark") else src_raw
                chat_id = str(r["channel"] or "").strip()
                channel = str(r["channel_name"] or chat_id).strip()
                # Preserve true sender identity (normalize by stable id first, then display name; never overwrite with channel!)
                raw_sender_id = str(r["sender"] or "").strip()
                raw_sender_name = str(r["sender_name"] or "").strip()
                sender = (
                    lc.normalize_person(raw_sender_id, alias_map)
                    if raw_sender_id.lower() in alias_map
                    else lc.normalize_person(raw_sender_name or raw_sender_id, alias_map)
                )
                source = "shanqiao" if "山樵" in channel else platform

                raw_text_orig = str(r["text"] or "")
                raw_link_orig = str(r["link"] or "").strip()
                # Collect ALL distinct URLs before scrubbing (so we can detect credentialed URLs accurately)
                raw_urls: list[str] = []
                if raw_link_orig.startswith(("http://", "https://")):
                    raw_urls.append(raw_link_orig)
                for u in lc.extract_urls(raw_text_orig):
                    if u not in raw_urls:
                        raw_urls.append(u)

                scrubbed_text = lc.scrub_text(raw_text_orig)
                msg_uid = normalize_event_msg_id(platform, chat_id, str(r["item_key"] or ""), mid)
                occ = iso_utc(sent_at)

                mention = {
                    "sender": sender,
                    "channel": channel,
                    "source": source,
                    "platform": platform,
                    "chat_id": chat_id,
                    "message_id": msg_uid,
                    "shared_at": occ,
                    "comment": scrubbed_text[:360],
                }

                # Case A: external URLs (iterate ALL unique URLs, zero [:3] truncation)
                if raw_urls:
                    for raw_u in raw_urls:
                        if lc.is_hard_noise(scrubbed_text, raw_u, channel):
                            continue
                        sensitive = lc.has_sensitive_url_credentials(raw_u)
                        safe_u = lc.canonical_url(raw_u)
                        if not safe_u:
                            continue
                        sk, arxiv_id = lc.make_source_key(safe_u, "")
                        if not sk:
                            continue
                        existing = by_raw_key.get(sk)
                        if not existing:
                            by_raw_key[sk] = {
                                "source_key": sk,
                                "arxiv_id": arxiv_id,
                                "raw_url": safe_u if sensitive else raw_u,
                                "url": safe_u,
                                "sensitive_url": sensitive,
                                "is_feishu_doc": lc.is_feishu_doc_url(safe_u),
                                "source": source,
                                "channel": channel,
                                "sender": sender,
                                "raw_text": scrubbed_text[:1600],
                                "occurred_at": occ,
                                "mentions": [mention],
                            }
                        else:
                            existing["mentions"].append(mention)
                            if sensitive:
                                existing["sensitive_url"] = True
                            if occ > existing["occurred_at"]:
                                existing["occurred_at"] = occ
                            if len(scrubbed_text) > len(existing["raw_text"]):
                                existing["raw_text"] = scrubbed_text[:1600]
                else:
                    # Case B: standalone document attachment (event-scoped key so distinct same-named files never collide)
                    m_att = ATTACHMENT_RE.search(scrubbed_text)
                    if m_att and not lc.is_hard_noise(scrubbed_text, "", channel):
                        fname = m_att.group(1).strip()
                        ev_hash = hashlib.sha1(f"{platform}:{chat_id}:{msg_uid}:{fname.lower()}".encode("utf-8")).hexdigest()[:16]
                        sk_file = f"file:{ev_hash}"
                        existing = by_raw_key.get(sk_file)
                        if not existing:
                            by_raw_key[sk_file] = {
                                "source_key": sk_file,
                                "raw_url": "",
                                "url": "",
                                "sensitive_url": False,
                                "is_attachment": True,
                                "attachment_name": fname,
                                "source": source,
                                "channel": channel,
                                "sender": sender,
                                "raw_text": scrubbed_text[:1600],
                                "occurred_at": occ,
                                "mentions": [mention],
                            }
                        else:
                            existing["mentions"].append(mention)
                            if occ > existing["occurred_at"]:
                                existing["occurred_at"] = occ

            if len(rows) < page_size:
                break
    finally:
        conn.close()

    return list(by_raw_key.values()), max_id, max_sent


def expand_and_canonicalize(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand non-sensitive short links safely and compute canonical source_key."""
    def _expand(c: dict[str, Any]) -> None:
        if c.get("sensitive_url") or not c.get("url"):
            return
        u = c["url"]
        if _is_short_host(u):
            expanded = lc.expand_short_url(u, timeout=5.0)
            if expanded and expanded != u:
                if lc.has_sensitive_url_credentials(expanded):
                    c["sensitive_url"] = True
                cu = lc.canonical_url(expanded)
                if cu:
                    c["url"] = cu

    short_cands = [c for c in candidates if not c.get("sensitive_url") and _is_short_host(c.get("url", ""))]
    if short_cands:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_expand, short_cands))

    by_sk: dict[str, dict[str, Any]] = {}
    for c in candidates:
        u = c.get("url") or ""
        if u and lc.is_hard_noise(c.get("raw_text", ""), u, c.get("channel", "")):
            continue
        sk = c.get("source_key") or ""
        if not sk and u:
            sk, arxiv_id = lc.make_source_key(u, "")
            c["arxiv_id"] = arxiv_id
        if not sk:
            continue
        c["source_key"] = sk
        existing = by_sk.get(sk)
        if not existing:
            by_sk[sk] = c
        else:
            existing["mentions"].extend(c.get("mentions") or [])
            if (c.get("occurred_at") or "") > (existing.get("occurred_at") or ""):
                existing["occurred_at"] = c["occurred_at"]
            if len(c.get("raw_text") or "") > len(existing.get("raw_text") or ""):
                existing["raw_text"] = c["raw_text"]
            if c.get("sensitive_url"):
                existing["sensitive_url"] = True
    return list(by_sk.values())


def enrich_metadata(candidates: list[dict[str, Any]], max_workers: int = 6) -> None:
    def _one(c: dict[str, Any]) -> None:
        u = c.get("url") or ""
        pre_title = lc.scrub_text(str(c.get("prefetched_title") or ""))
        pre_desc = lc.scrub_text(str(c.get("prefetched_desc") or ""))
        pre_kind = str(c.get("prefetched_kind") or "").strip().lower()
        if pre_kind not in ("paper", "repo", "blog", "video", "post", "doc", "article"):
            pre_kind = ""
        if not u or c.get("sensitive_url") or c.get("is_feishu_doc"):
            c["fetched_title"] = pre_title or c.get("attachment_name", "")
            c["fetched_desc"] = pre_desc
            c["inferred_kind"] = pre_kind or ("doc" if (c.get("is_attachment") or c.get("is_feishu_doc")) else "article")
            return
        # Reuse rich local edge metadata (e.g. Zhihu read history) without hitting remote 403/login walls
        is_zhihu = (c.get("source") == "zhihu") or ("zhihu.com" in u.lower())
        if is_zhihu and pre_title and pre_desc:
            c["fetched_title"] = pre_title
            c["fetched_desc"] = pre_desc
            c["inferred_kind"] = pre_kind or ("blog" if "zhuanlan.zhihu.com" in u.lower() or "/p/" in u.lower() else "article")
            return
        meta = lc.fetch_url_metadata(u, timeout=6.0)
        c["fetched_title"] = lc.scrub_text(meta.get("title", "")) or pre_title
        c["fetched_desc"] = lc.scrub_text(meta.get("description", "")) or pre_desc
        c["inferred_kind"] = pre_kind or meta.get("kind", "article")

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        list(pool.map(_one, candidates))


def select_relevant_blocks(blocks: list[dict[str, Any]], batch: list[dict[str, Any]], max_blocks: int = 200) -> list[dict[str, str]]:
    """Select sanitized block catalog up to 200; when >200, pick top keyword-relevant + most recent."""
    def _fmt(b: dict[str, Any]) -> dict[str, str]:
        return {
            "id": str(b.get("id") or ""),
            "category": str(b.get("category") or "emerging"),
            "gap_focus": lc.scrub_text(str(b.get("gap_focus") or "")),
            "title": lc.scrub_text(str(b.get("title") or ""))[:90],
            "summary": lc.scrub_text(str(b.get("summary") or ""))[:140],
        }

    if len(blocks) <= max_blocks:
        return [_fmt(b) for b in blocks]

    tokens: set[str] = set()
    for c in batch:
        blob = f"{c.get('fetched_title','')} {c.get('fetched_desc','')} {c.get('raw_text','')} {c.get('url','')}"
        for tok in re.findall(r"[A-Za-z0-9_-]{3,}|[\u4e00-\u9fff]{2,4}", blob.lower()):
            tokens.add(tok)

    scored = []
    for idx, b in enumerate(blocks):
        btext = f"{b.get('title','')} {b.get('summary','')} {b.get('gap_focus','')} {b.get('tags_json','')}".lower()
        hits = sum(1 for t in tokens if t in btext)
        scored.append((hits, -idx, b))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

    picked: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for _, _, b in scored[: max_blocks - 50]:
        bid = str(b.get("id") or "")
        if bid and bid not in seen_ids:
            seen_ids.add(bid)
            picked.append(b)
    for b in blocks:
        if len(picked) >= max_blocks:
            break
        bid = str(b.get("id") or "")
        if bid and bid not in seen_ids:
            seen_ids.add(bid)
            picked.append(b)
    return [_fmt(b) for b in picked]


def _strip_json_fences(raw: str) -> str:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def call_llm_review(
    batch: list[dict[str, Any]],
    blocks: list[dict[str, Any]],
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = 90.0,
) -> dict[str, dict[str, Any]]:
    """Call OpenAI-compatible chat/completions with fully scrubbed payloads and ephemeral item_ids."""
    payload_items = []
    id_to_sk: dict[str, str] = {}
    for idx_i, c in enumerate(batch, start=1):
        eid = f"c{idx_i}"
        id_to_sk[eid] = c["source_key"]
        safe_url = lc.sanitize_url_for_display(c.get("url") or "") if c.get("url") else ""
        payload_items.append({
            "item_id": eid,
            "url": safe_url,
            "inferred_kind": c.get("inferred_kind", "article"),
            "fetched_title": lc.scrub_text(str(c.get("fetched_title") or "")),
            "fetched_description": lc.scrub_text(str(c.get("fetched_desc") or "")),
            "shared_by": lc.scrub_text(str(c.get("sender") or "")),
            "channel": lc.scrub_text(str(c.get("channel") or "")),
            "source": str(c.get("source") or ""),
            "chat_context": lc.scrub_text(str(c.get("raw_text") or ""))[:500],
            "mention_count": len(c.get("mentions") or []),
        })

    user_content = json.dumps(
        {
            "existing_blocks": select_relevant_blocks(blocks, batch, max_blocks=200),
            "candidates": payload_items,
        },
        ensure_ascii=False,
    )
    body = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": 4096,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": REVIEW_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    choice = (data.get("choices") or [{}])[0]
    content = _strip_json_fences(str((choice.get("message") or {}).get("content") or ""))
    parsed = json.loads(content)
    results = parsed.get("results") if isinstance(parsed, dict) else None
    if not isinstance(results, list):
        raise ValueError("LLM review output missing 'results' array")

    by_sk: dict[str, dict[str, Any]] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        sk = id_to_sk.get(str(item.get("item_id") or "")) or str(item.get("source_key") or "")
        if sk:
            by_sk[sk] = item
    return by_sk


def _parse_score(raw: Any) -> int | None:
    """Strictly parse a finite score within [0, 100]; out-of-range values are rejected (never silently clamped)."""
    if isinstance(raw, bool):
        return None
    val: float
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            val = float(s)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(val) or val < 0.0 or val > 100.0:
        return None
    return int(round(val))


def _pending_payload(cand: dict[str, Any], reason: str = "等待 AI 审核") -> dict[str, Any]:
    raw_lines = [ln.strip() for ln in str(cand.get("raw_text") or "").splitlines() if ln.strip()]
    fallback_title = cand.get("fetched_title") or cand.get("attachment_name") or (raw_lines[0][:100] if raw_lines else "") or cand.get("url", "")
    item: dict[str, Any] = {
        "source_key": cand["source_key"],
        "review_status": "pending",
        "review_score": 0,
        "review_reason": reason,
        "kind": cand.get("inferred_kind", "article"),
        "title": lc.scrub_text(str(fallback_title))[:140],
        "summary": lc.scrub_text(str(cand.get("fetched_desc") or ""))[:300],
        "url": lc.sanitize_url_for_display(cand.get("url") or "") if cand.get("url") else "",
        "source": cand.get("source") or "wechat",
        "channel": cand.get("channel") or "",
        "sender": cand.get("sender") or "",
        "raw_text": lc.scrub_text(str(cand.get("raw_text") or ""))[:1600],
        "mentions": cand.get("mentions") or [],
        "occurred_at": cand.get("occurred_at") or "",
    }
    if cand.get("previous_source_key"):
        item["previous_source_key"] = cand["previous_source_key"]
    return item


def build_ingest_payload(
    cand: dict[str, Any],
    verdict: dict[str, Any] | None,
    valid_block_ids: set[str],
) -> dict[str, Any]:
    if not isinstance(verdict, dict):
        return _pending_payload(cand)
    try:
        decision = str(verdict.get("decision") or "").strip().lower()
        if decision not in ("accept", "accepted", "needs_review", "reject", "rejected"):
            return _pending_payload(cand, reason="AI 返回 decision 非法，保留待审")
        score = _parse_score(verdict.get("score"))
        if score is None:
            return _pending_payload(cand, reason="AI 返回 score 非法，保留待审")

        review_status = {
            "accept": "accepted",
            "accepted": "accepted",
            "reject": "rejected",
            "rejected": "rejected",
            "needs_review": "rejected",
        }[decision]
        reason = lc.scrub_text(str(verdict.get("reason") or "")).strip()[:240]

        # Enforce autonomous binary decision (no human needs_review queue):
        # accept requires score >= 70; any borderline / needs_review / contradictory verdict resolves to rejected.
        if decision == "needs_review":
            reason = f"[自主决断:边界条目自动过滤(score={score})] {reason}"[:240]
        elif review_status == "accepted" and score < 70:
            review_status = "rejected"
            reason = f"[自主决断:评分{score}<70自动过滤] {reason}"[:240]
        elif review_status == "rejected" and score >= 70:
            reason = f"[自主决断:模型拒绝优先(score={score})] {reason}"[:240]

        kind = str(verdict.get("kind") or cand.get("inferred_kind") or "article").strip().lower()
        if kind not in ("paper", "repo", "blog", "video", "post", "doc", "article"):
            kind = "article"
        clean_title = lc.scrub_text(str(verdict.get("clean_title") or cand.get("fetched_title") or cand.get("url") or cand["source_key"])).strip()[:140]
        summary = lc.scrub_text(str(verdict.get("summary") or cand.get("fetched_desc") or "")).strip()[:360]
        raw_tags = verdict.get("tags")
        tags = [str(t).strip() for t in (raw_tags if isinstance(raw_tags, list) else []) if str(t).strip()][:5]

        payload: dict[str, Any] = {
            "source_key": cand["source_key"],
            "review_status": review_status,
            "review_score": score,
            "review_reason": reason,
            "kind": kind,
            "title": clean_title,
            "summary": summary,
            "url": lc.sanitize_url_for_display(cand.get("url") or "") if cand.get("url") else "",
            "source": cand.get("source") or "wechat",
            "channel": cand.get("channel") or "",
            "sender": cand.get("sender") or "",
            "raw_text": lc.scrub_text(str(cand.get("raw_text") or ""))[:1600],
            "tags": tags,
            "mentions": cand.get("mentions") or [],
            "occurred_at": cand.get("occurred_at") or "",
            "meta": {
                "fetched_title": cand.get("fetched_title", ""),
                "collector": "learn_sync_v2",
            },
        }
        if cand.get("previous_source_key"):
            payload["previous_source_key"] = cand["previous_source_key"]

        if review_status == "accepted":
            merge_bid = str(verdict.get("merge_block_id") or "").strip()
            if merge_bid and merge_bid in valid_block_ids:
                payload["block_id"] = merge_bid
            else:
                nb = verdict.get("new_block") if isinstance(verdict.get("new_block"), dict) else {}
                grp = str(verdict.get("new_block_group") or "").strip()[:60]
                if grp:
                    payload["new_block_group"] = grp
                payload["new_block"] = {
                    "category": str(nb.get("category") or "emerging"),
                    "gap_focus": str(nb.get("gap_focus") or "")[:40],
                    "priority": str(nb.get("priority") or "P1"),
                    "title": lc.scrub_text(str(nb.get("title") or clean_title))[:120],
                    "summary": lc.scrub_text(str(nb.get("summary") or summary))[:320],
                    "tags": tags,
                }
        return payload
    except Exception as exc:
        return _pending_payload(cand, reason=f"AI 输出解析异常({type(exc).__name__})，保留待审")


def main() -> None:
    p = common.parser("Unified learning funnel: lossless persist -> budgeted LLM review & block merge")
    p.add_argument("--hub-db", default="", help="Path to InfoHub hub.db")
    p.add_argument("--cursor", default="", help="Persistent hub scan cursor JSON")
    p.add_argument("--days", type=int, default=0, help="Explicit lookback days (overrides cursor for backfill)")
    p.add_argument("--batch-size", type=int, default=10, help="Candidates per LLM review batch")
    p.add_argument("--max-review", type=int, default=40, help="Max pending items to LLM-review per run")
    p.add_argument("--no-llm", action="store_true", help="Skip LLM review (persist candidates & mentions only)")
    args = p.parse_args()
    if args.max_review < 0:
        p.error("--max-review must be >= 0")
    if args.batch_size <= 0:
        p.error("--batch-size must be > 0")

    catalog = common.request(args.addr, f"learn/catalog?pending_limit={max(args.max_review, 50)}")
    blocks: list[dict[str, Any]] = list(catalog.get("blocks") or [])
    known_keys: dict[str, dict[str, Any]] = dict(catalog.get("known_keys") or {})
    alias_map = lc.build_alias_map(catalog.get("people") or [])

    stats = {
        "discovered": 0,
        "mentions": 0,
        "persisted_pending": 0,
        "local_review": 0,
        "reviewed": 0,
        "accepted": 0,
        "needs_review": 0,
        "rejected": 0,
        "pending_left": 0,
        "blocks_created": 0,
    }

    # ── PHASE 1: Lossless discovery & persistence (zero external network calls) ──
    hub_db = find_hub_db(args.hub_db)
    cursor_path = resolve_cursor_path(args.cursor)
    discovered_cands: list[dict[str, Any]] = []
    if hub_db:
        cur = load_hub_cursor(cursor_path)
        if args.days > 0:
            since_ts = int(time.time()) - args.days * 86400
            after_id = 0
        elif cur["last_id"] > 0:
            since_ts = cur["last_sent_at"]
            after_id = cur["last_id"]
        else:
            since_ts = int(time.time()) - 14 * 86400
            after_id = 0

        discovered_cands, max_id, max_sent = extract_hub_candidates(
            hub_db, since_ts=since_ts, after_id=after_id, alias_map=alias_map
        )
        stats["discovered"] = len(discovered_cands)

        phase1_batch: list[dict[str, Any]] = []
        for c in discovered_cands:
            sk = c["source_key"]
            known = known_keys.get(sk)
            if known and str(known.get("review_status") or "") in ("accepted", "needs_review", "rejected"):
                phase1_batch.append({
                    "source_key": sk,
                    "mentions_only": True,
                    "source": c["source"],
                    "channel": c["channel"],
                    "sender": c["sender"],
                    "occurred_at": c["occurred_at"],
                    "mentions": c["mentions"],
                })
                continue

            if c.get("sensitive_url"):
                item = _pending_payload(c, reason="链接含敏感授权参数，已脱敏并自主过滤（未外发 LLM）")
                item["review_status"] = "rejected"
                item["review_score"] = 15
                phase1_batch.append(item)
                stats["local_review"] += 1
                continue

            phase1_batch.append(_pending_payload(c))
            stats["persisted_pending"] += 1

        if phase1_batch:
            if args.dry_run:
                print(f"learn_sync phase1 dry-run: discovered={len(discovered_cands)} to_persist={len(phase1_batch)}")
            else:
                res = post_entries_chunked(args.addr, phase1_batch)
                stats["mentions"] += res["merged_mentions"]
                if args.days == 0 and max_id > cur["last_id"]:
                    save_hub_cursor(cursor_path, max_id, max_sent)
        elif not args.dry_run and args.days == 0 and max_id > cur["last_id"]:
            save_hub_cursor(cursor_path, max_id, max_sent)

    # Exit immediately when review budget is 0 (zero external HTTP / LLM work)
    if args.max_review == 0:
        print(
            f"learn_sync: phase1 only (max_review=0, discovered={stats['discovered']}, "
            f"persisted_pending={stats['persisted_pending']}, mentions_merged={stats['mentions']})"
        )
        return

    # ── PHASE 2: Budgeted claim -> short-link expand -> metadata -> LLM review ──
    if args.dry_run:
        claimed_pool = [
            c for c in discovered_cands
            if not c.get("sensitive_url")
            and str((known_keys.get(c["source_key"]) or {}).get("review_status") or "pending") == "pending"
        ][: args.max_review]
        total_pending = len(discovered_cands)
    else:
        catalog = common.request(args.addr, f"learn/catalog?pending_limit={args.max_review}")
        blocks = list(catalog.get("blocks") or [])
        known_keys = dict(catalog.get("known_keys") or {})
        total_pending = int(catalog.get("pending_total") or 0)
        claimed_pool = []
        for pe in (catalog.get("pending_entries") or [])[: args.max_review]:
            sk = str(pe.get("source_key") or "").strip()
            u = str(pe.get("url") or "").strip()
            if not sk:
                continue
            claimed_pool.append({
                "source_key": sk,
                "url": u,
                "source": pe.get("source") or "wechat",
                "channel": pe.get("channel") or "",
                "sender": lc.normalize_person(str(pe.get("sender") or ""), alias_map),
                "raw_text": str(pe.get("raw_text") or ""),
                "prefetched_title": str(pe.get("title") or ""),
                "prefetched_desc": str(pe.get("summary") or ""),
                "prefetched_kind": str(pe.get("kind") or ""),
                "occurred_at": str(pe.get("occurred_at") or ""),
                "mentions": _parse_json_list(pe.get("mentions_json")),
                "is_feishu_doc": lc.is_feishu_doc_url(u) if u else False,
                "sensitive_url": lc.has_sensitive_url_credentials(u) if u else False,
            })

    # Expand short links ONLY for the claimed budget
    def _expand_claimed(c: dict[str, Any]) -> None:
        u = c.get("url") or ""
        if not u or c.get("sensitive_url") or not _is_short_host(u):
            return
        expanded = lc.expand_short_url(u, timeout=5.0)
        if expanded and expanded != u:
            if lc.has_sensitive_url_credentials(expanded):
                c["sensitive_url"] = True
            cu = lc.canonical_url(expanded)
            if cu:
                orig_sk = c["source_key"]
                new_sk, _ = lc.make_source_key(cu, orig_sk)
                c["url"] = cu
                if new_sk and new_sk != orig_sk:
                    c["previous_source_key"] = orig_sk
                    c["source_key"] = new_sk

    short_claimed = [c for c in claimed_pool if not c.get("sensitive_url") and _is_short_host(c.get("url", ""))]
    if short_claimed:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_expand_claimed, short_claimed))

    key_migrations: list[dict[str, Any]] = []
    review_queue: list[dict[str, Any]] = []
    seen_in_queue: set[str] = set()

    for c in claimed_pool:
        if c.get("url") and lc.is_hard_noise(c.get("raw_text", ""), c["url"], c.get("channel", "")):
            key_migrations.append({
                "source_key": c["source_key"],
                "previous_source_key": c.get("previous_source_key", ""),
                "review_status": "rejected",
                "review_score": 0,
                "review_reason": "展开后命中硬噪声过滤（非学习资料/内部链接）",
                "url": lc.sanitize_url_for_display(c["url"]),
                "source": c["source"],
                "channel": c["channel"],
                "sender": c["sender"],
                "occurred_at": c["occurred_at"],
                "mentions": c["mentions"],
            })
            continue

        if c.get("sensitive_url"):
            item = _pending_payload(c, reason="展开后链接含敏感授权参数，已脱敏并自主过滤（未外发 LLM）")
            item["review_status"] = "rejected"
            item["review_score"] = 15
            key_migrations.append(item)
            continue

        if c.get("previous_source_key") and c["source_key"] in known_keys:
            kn_st = str(known_keys[c["source_key"]].get("review_status") or "")
            if kn_st in ("accepted", "needs_review", "rejected"):
                key_migrations.append({
                    "source_key": c["source_key"],
                    "previous_source_key": c["previous_source_key"],
                    "mentions_only": True,
                    "source": c["source"],
                    "channel": c["channel"],
                    "sender": c["sender"],
                    "occurred_at": c["occurred_at"],
                    "mentions": c["mentions"],
                })
                continue

        if c["source_key"] in seen_in_queue:
            continue
        seen_in_queue.add(c["source_key"])
        review_queue.append(c)

    if key_migrations and not args.dry_run:
        res = post_entries_chunked(args.addr, key_migrations)
        stats["mentions"] += res["merged_mentions"]

    to_review = review_queue
    stats["pending_left"] = max(0, total_pending - len(claimed_pool))

    if not to_review:
        print(
            f"learn_sync: 0 pending to review (discovered={stats['discovered']}, "
            f"mentions_merged={stats['mentions']}, local_review={stats['local_review']})"
        )
        return

    enrich_metadata(to_review, max_workers=6)
    base_url, api_key, model = resolve_llm_config()
    use_llm = (not args.no_llm) and bool(api_key)
    valid_block_ids = {str(b.get("id") or "") for b in blocks if b.get("id")}

    for i in range(0, len(to_review), args.batch_size):
        batch = to_review[i : i + args.batch_size]
        verdicts: dict[str, dict[str, Any]] = {}
        if use_llm:
            try:
                verdicts = call_llm_review(batch, blocks, base_url, api_key, model)
            except Exception as exc:
                print(f"learn_sync WARN: LLM batch {i // args.batch_size + 1} failed ({exc}); keeping pending", file=sys.stderr)
                verdicts = {}

        ingest_items = [build_ingest_payload(c, verdicts.get(c["source_key"]), valid_block_ids) for c in batch]
        stats["reviewed"] += len(batch)
        for it in ingest_items:
            st = it["review_status"]
            if st in ("accepted", "needs_review", "rejected"):
                stats[st] += 1

        if args.dry_run:
            for it in ingest_items:
                blk_hint = it.get("block_id") or ("NEW:" + (it.get("new_block") or {}).get("title", ""))
                print(f"  [{it['review_status']:12s} {it['review_score']:3d}] ({it['sender']} | {it['channel']}) {it['title']} -> {blk_hint} | {it['review_reason']}")
            continue

        res = post_entries_chunked(args.addr, ingest_items)
        created_n = res["blocks_created"]
        stats["blocks_created"] += created_n
        if created_n > 0:
            fresh_cat = common.request(args.addr, "learn/catalog?pending_limit=1")
            blocks = list(fresh_cat.get("blocks") or [])
            valid_block_ids = {str(b.get("id") or "") for b in blocks if b.get("id")}

    mode = "dry-run" if args.dry_run else "done"
    print(
        f"learn_sync ({mode}): discovered={stats['discovered']} reviewed={stats['reviewed']} "
        f"accepted={stats['accepted']} needs_review={stats['needs_review']} rejected={stats['rejected']} "
        f"pending_left={stats['pending_left']} blocks_created={stats['blocks_created']} "
        f"mentions_merged={stats['mentions']}"
    )


if __name__ == "__main__":
    main()
