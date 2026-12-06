#!/usr/bin/env python3
"""Thin Windows edge WeChat URL & document forwarder -> Drover /api/v1/learn/entries/ingest.

Reliability guarantees (post second-round eng-review):
  - Exclusive upper-bound pagination (`until = oldest_ts`, never `oldest_ts - 1`), checking
    `coverage.failures`, `decode_errors`, page-boundary timestamp ties, and page caps:
    a chat's cursor advances ONLY when the full interval was read cleanly AND confirmed
    written to Drover.
  - Handles string `"0"` / numeric `0` server_id safely; falls back to stable
    `(chat_id, database_shard, local_id)` event key consistent across pagination and mentions.
  - Extracts URLs and attachments from link cards, raw XML (all `<url>` tags), and
    nested merged-forward records (`forwarded` / `items` / `children`).
  - Event-scoped attachment keys, byte-bounded chunking (<=1.5 MiB), credential flag
    propagation across merges, and monotonic lock-protected cursor replacement with unique tmp.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import learn_classifier as lc
from learn_sync import post_entries_chunked

SHANQIAO_ID = "wxid_rejbbmbk6ubc12"
ATTACHMENT_RE = re.compile(r"([^\s/\\<>:\"|?*]{3,100}\.(?:pdf|pptx?|docx?|md))\b", re.I)


def iso_utc(ts: int | float | None) -> str:
    if not ts or ts <= 0:
        return ""
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_cursors(path: Path, backfill_days: int) -> dict[str, Any]:
    default_since = int(time.time()) - backfill_days * 86400
    if path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                if isinstance(d.get("chats"), dict):
                    return {
                        "chats": d["chats"],
                        "default_since": int(d.get("default_since") or default_since),
                    }
                old_since = int(d.get("since") or 0)
                if old_since > 0:
                    return {"chats": {}, "default_since": old_since}
        except Exception:
            pass
    return {"chats": {}, "default_since": default_since}


def update_chat_cursor_atomic(path: Path, backfill_days: int, chat_id: str, newest_ts: int, newest_msg_id: str) -> None:
    """Re-read latest cursor file, monotonically merge this chat's cursor, write via unique tmp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with open(lock_path, "a+", encoding="utf-8") as lf:
        try:
            import fcntl
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        except Exception:
            pass
        try:
            latest = load_cursors(path, backfill_days)
            prev = latest["chats"].get(chat_id) or {}
            prev_ts = int(prev.get("since") or 0)
            if newest_ts > prev_ts:
                latest["chats"][chat_id] = {"since": int(newest_ts), "last_msg_id": newest_msg_id}
            latest["updated_at"] = int(time.time())
            tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
            tmp.write_text(json.dumps(latest, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                import fcntl
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass


def import_wechat_db(infohub_root: Path):
    candidates = [
        infohub_root / "infohub" / "sources" / "wechat",
        Path.home() / ".agents" / "skills" / "wechat-skill" / "scripts",
        Path.home() / ".codex" / "skills" / "wechat-skill" / "scripts",
    ]
    for d in candidates:
        if (d / "wechat_db.py").exists():
            sys.path.insert(0, str(d))
            import wechat_db  # type: ignore
            return wechat_db
    raise FileNotFoundError(f"wechat_db.py not found in {[str(c) for c in candidates]}")


def valid_record_msg_id(rec: dict[str, Any], chat_id: str) -> str:
    """Return stable message ID, rejecting empty, 0, or string '0' server_ids."""
    srv = str(rec.get("server_id") or "").strip()
    if srv and srv != "0":
        return srv
    db_shard = str(rec.get("database") or rec.get("db") or "").strip()
    local_id = str(rec.get("local_id") or "").strip()
    if local_id and local_id != "0":
        return f"wx:{chat_id}:{db_shard}:{local_id}"
    ts = int(rec.get("timestamp") or 0)
    h = hashlib.sha1(f"{chat_id}:{ts}:{rec.get('text','')}:{rec.get('title','')}".encode("utf-8")).hexdigest()[:10]
    return f"wx:{chat_id}:{ts}:{h}"


def parse_appmsg_xml_all(raw_xml: str) -> tuple[list[str], list[str], list[str]]:
    """Extract ALL titles, descriptions, and URLs from appmsg & nested recorditem XML."""
    titles: list[str] = []
    descs: list[str] = []
    urls: list[str] = []
    if not raw_xml:
        return titles, descs, urls
    idx = raw_xml.find("<msg")
    if idx < 0:
        idx = raw_xml.find("<")
    if idx < 0:
        return titles, descs, urls
    try:
        root = ET.fromstring(raw_xml[idx:])
    except Exception:
        return titles, descs, urls

    def _walk(node: ET.Element) -> None:
        for tag in ("url", "link", "cdnurl", "sourceurl", "dataurl"):
            for el in node.iter(tag):
                u = (el.text or "").strip()
                if u.startswith(("http://", "https://")) and u not in urls:
                    urls.append(u)
        for tag in ("title", "datatitle"):
            for el in node.iter(tag):
                t = (el.text or "").strip()
                if t and t not in titles:
                    titles.append(t)
        for tag in ("des", "datadesc"):
            for el in node.iter(tag):
                d = (el.text or "").strip()
                if d and d not in descs:
                    descs.append(d)
        for el in node.iter("recorditem"):
            inner = (el.text or "").strip()
            if "<" in inner:
                try:
                    _walk(ET.fromstring(inner))
                except Exception:
                    pass

    _walk(root)
    return titles, descs, urls


def extract_urls_and_text(rec: dict[str, Any]) -> tuple[list[str], str, str, list[str]]:
    """Return (all_urls, primary_title, scrubbed_text, attachment_names) incl. cards & merged forwards."""
    texts: list[str] = []
    titles: list[str] = []
    urls: list[str] = []
    attachments: list[str] = []

    def _ingest_obj(obj: dict[str, Any]) -> None:
        t_text = str(obj.get("text") or obj.get("content") or "").strip()
        t_title = str(obj.get("title") or "").strip()
        t_desc = str(obj.get("description") or obj.get("des") or "").strip()
        for u_field in ("url", "link", "target_url", "href"):
            u = str(obj.get(u_field) or "").strip()
            if u.startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
        if isinstance(obj.get("appmsg"), dict):
            _ingest_obj(obj["appmsg"])
        for list_field in ("forwarded", "items", "children", "records", "attachments"):
            sub = obj.get(list_field)
            if isinstance(sub, list):
                for child in sub:
                    if isinstance(child, dict):
                        _ingest_obj(child)
                    elif isinstance(child, str) and child.strip():
                        texts.append(child.strip())
        raw = obj.get("raw") or obj.get("xml") or obj.get("message_content") or ""
        if isinstance(raw, str) and "<" in raw:
            xt, xd, xu = parse_appmsg_xml_all(raw)
            for u in xu:
                if u not in urls:
                    urls.append(u)
            for t in xt:
                if t not in titles:
                    titles.append(t)
            texts.extend(xd)
        if t_title and t_title not in titles:
            titles.append(t_title)
        for part in (t_text, t_title, t_desc):
            if part:
                texts.append(part)
        for fname_field in ("filename", "file_name"):
            fn = str(obj.get(fname_field) or "").strip()
            if fn and ATTACHMENT_RE.search(fn) and fn not in attachments:
                attachments.append(fn)

    _ingest_obj(rec)
    raw_full = "\n".join(texts)
    for u in lc.extract_urls(raw_full):
        if u not in urls:
            urls.append(u)
    for m in ATTACHMENT_RE.findall(raw_full):
        if m not in attachments:
            attachments.append(m)

    primary_title = lc.scrub_text(titles[0])[:140] if titles else ""
    return urls, primary_title, lc.scrub_text(raw_full)[:1600], attachments


def read_chat_paginated(
    reader: Any,
    chat_id: str,
    since_ts: int,
    page_size: int = 250,
    max_pages: int = 50,
) -> tuple[list[dict[str, Any]], bool]:
    """Read chat history cleanly using exclusive `until = oldest_ts`.

    Returns `(records, complete)`. If any shard failed, decode errors occurred, page cap
    was hit before reaching `since_ts`, or a full page shares one timestamp (same-second tie),
    returns `complete = False` so the caller NEVER advances the chat cursor past an unread gap.
    """
    all_recs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    until_ts: int | None = None
    complete = True

    for _ in range(max_pages):
        res = reader.history(chat_id, since=max(0, since_ts - 60), until=until_ts, limit=page_size)
        coverage = res.get("coverage") if isinstance(res.get("coverage"), dict) else {}
        if coverage.get("failures") or res.get("decode_errors"):
            complete = False
        recs = list(res.get("records") or [])
        if not recs:
            break
        oldest_ts: int | None = None
        newest_page_ts: int | None = None
        new_in_page = 0
        for r in recs:
            rid = valid_record_msg_id(r, chat_id)
            if rid not in seen_ids:
                seen_ids.add(rid)
                all_recs.append(r)
                new_in_page += 1
            ts = int(r.get("timestamp") or 0)
            if ts > 0:
                if oldest_ts is None or ts < oldest_ts:
                    oldest_ts = ts
                if newest_page_ts is None or ts > newest_page_ts:
                    newest_page_ts = ts

        if len(recs) < page_size:
            break
        if oldest_ts is None or oldest_ts <= since_ts:
            break
        if newest_page_ts == oldest_ts:
            # All records on a full page share one second; exclusive `until=oldest_ts` would drop ties -> mark incomplete
            complete = False
            break
        if new_in_page == 0:
            complete = False
            break
        # Reader `until` is an exclusive upper bound (< until), so pass `oldest_ts` directly (never `oldest_ts - 1`)
        until_ts = oldest_ts
    else:
        # Exhausted max_pages without reaching since_ts
        complete = False

    return all_recs, complete


def collect_chat_entries(
    chat_id: str,
    cname: str,
    records: list[dict[str, Any]],
    names: dict[str, str],
    groups: set[str],
    alias_map: dict[str, str],
    known_keys: dict[str, Any],
) -> tuple[list[dict[str, Any]], int, str]:
    is_shanqiao = (chat_id == SHANQIAO_ID)
    source = "shanqiao" if is_shanqiao else "wechat"
    ch_label = "山樵Q" if is_shanqiao else cname

    by_sk: dict[str, dict[str, Any]] = {}
    newest_ts = 0
    newest_msg_id = ""

    for rec in records:
        ts = int(rec.get("timestamp") or 0)
        msg_id = valid_record_msg_id(rec, chat_id)
        if ts > newest_ts:
            newest_ts = ts
            newest_msg_id = msg_id
        if ts <= 0 or rec.get("base_type") not in (1, 49):
            continue

        sender_id = str(rec.get("sender_username") or ("" if chat_id in groups else ("" if rec.get("is_sender") else chat_id))).strip()
        raw_sender = str(rec.get("sender") or names.get(sender_id, sender_id) or "").strip()
        if sender_id.lower() in alias_map:
            sender = lc.normalize_person(sender_id, alias_map)
        else:
            sender = lc.normalize_person(raw_sender, alias_map)

        urls, title, full_text, attachments = extract_urls_and_text(rec)
        occ = iso_utc(ts)
        mention = {
            "sender": sender,
            "channel": ch_label,
            "source": source,
            "platform": "wechat",
            "chat_id": chat_id,
            "message_id": msg_id,
            "shared_at": occ,
            "comment": full_text[:360],
        }

        def _add_candidate(sk: str, url_val: str, title_val: str, sensitive: bool = False) -> None:
            known = known_keys.get(sk)
            known_st = str((known or {}).get("review_status") or "")
            existing = by_sk.get(sk)
            if not existing:
                if known_st in ("accepted", "needs_review", "rejected"):
                    by_sk[sk] = {
                        "source_key": sk,
                        "mentions_only": True,
                        "source": source,
                        "channel": ch_label,
                        "sender": sender,
                        "occurred_at": occ,
                        "mentions": [mention],
                    }
                else:
                    by_sk[sk] = {
                        "source_key": sk,
                        "review_status": "rejected" if sensitive else "pending",
                        "review_score": 15 if sensitive else 0,
                        "review_reason": "链接含敏感授权参数，已脱敏并自主过滤（未外发 LLM）" if sensitive else "",
                        "title": title_val,
                        "url": url_val,
                        "source": source,
                        "channel": ch_label,
                        "sender": sender,
                        "raw_text": full_text,
                        "mentions": [mention],
                        "occurred_at": occ,
                        "meta": {"collector": "learn_wechat_edge"},
                    }
            else:
                existing["mentions"].append(mention)
                if sensitive and not existing.get("mentions_only"):
                    existing["review_status"] = "rejected"
                    existing["review_score"] = 15
                    existing["review_reason"] = "合并事件含敏感授权参数，已脱敏并自主过滤（未外发 LLM）"
                if occ > existing.get("occurred_at", ""):
                    existing["occurred_at"] = occ
                if len(full_text) > len(existing.get("raw_text", "")):
                    existing["raw_text"] = full_text

        if urls:
            for raw_u in urls:
                if lc.is_hard_noise(full_text, raw_u, ch_label):
                    continue
                sensitive = lc.has_sensitive_url_credentials(raw_u)
                cu = lc.canonical_url(raw_u)
                if not cu:
                    continue
                sk, _ = lc.make_source_key(cu, "")
                if not sk:
                    continue
                fallback_t = title or (full_text.splitlines()[0][:120] if full_text else cu)
                _add_candidate(sk, cu, fallback_t, sensitive=sensitive)
        elif attachments and not lc.is_hard_noise(full_text, "", ch_label):
            for idx_a, fname in enumerate(attachments):
                ev_hash = hashlib.sha1(f"wechat:{chat_id}:{msg_id}:{idx_a}:{fname.lower()}".encode("utf-8")).hexdigest()[:16]
                _add_candidate(f"file:{ev_hash}", "", fname, sensitive=False)

    return list(by_sk.values()), newest_ts, newest_msg_id


def main() -> None:
    p = common.parser("Forward Windows WeChat URLs & docs (incl. muted groups & 山樵Q) -> Drover /learn review queue")
    p.add_argument("--infohub-root", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_ROOT", "D:/embodied/info-hub")))
    p.add_argument("--cursor", type=Path, default=Path(__file__).resolve().parent.parent / "logs" / "learn_wechat_cursor.json")
    p.add_argument("--backfill-days", type=int, default=7)
    p.add_argument("--since-days", type=int, default=0)
    p.add_argument("--max-per-chat", type=int, default=250)
    args = p.parse_args()

    alias_map: dict[str, str] = {}
    known_keys: dict[str, Any] = {}
    try:
        cat = common.request(args.addr, "learn/catalog?pending_limit=1")
        alias_map = lc.build_alias_map(cat.get("people") or [])
        known_keys = dict(cat.get("known_keys") or {})
    except Exception:
        pass

    cursor_state = load_cursors(args.cursor, args.backfill_days)
    override_since = (int(time.time()) - args.since_days * 86400) if args.since_days > 0 else 0

    wechat_db = import_wechat_db(args.infohub_root)
    reader = wechat_db.Reader()
    contacts = reader.contacts()
    names = {c["username"]: (c["remark"] or c["name"] or c["username"]) for c in contacts}
    groups = {c["username"] for c in contacts if c["is_group"]}
    reader.contacts = lambda query="", _c=contacts: _c if not query else [
        c for c in _c if any(query.casefold() in (s or "").casefold() for s in (c["username"], c["name"], c["remark"]))
    ]

    with closing(reader.connect("session/session.db")) as db:
        sess_rows = db.execute("SELECT username, sort_timestamp FROM SessionTable").fetchall()

    candidate_chats: list[str] = [SHANQIAO_ID]
    seen_chats = {SHANQIAO_ID}
    min_known_since = override_since or cursor_state["default_since"]
    for u, sort_ts in sess_rows:
        if not u or u in seen_chats:
            continue
        chat_cur = cursor_state["chats"].get(u) or {}
        chat_since = override_since or int(chat_cur.get("since") or min_known_since)
        if (sort_ts or 0) < chat_since - 300:
            continue
        if u.startswith("gh_") or u in ("weixin", "filehelper", "fmessage", "newsapp", "notifymessage"):
            continue
        cname = names.get(u, u)
        if lc.is_hard_noise("", "", cname):
            continue
        seen_chats.add(u)
        candidate_chats.append(u)

    total_entries = ins = upd = merged = skip = failed_chats = incomplete_chats = 0

    for chat_id in candidate_chats:
        cname = names.get(chat_id, chat_id)
        chat_cur = cursor_state["chats"].get(chat_id) or {}
        chat_since = override_since or int(chat_cur.get("since") or cursor_state["default_since"])
        try:
            records, complete = read_chat_paginated(reader, chat_id, chat_since, page_size=args.max_per_chat)
        except Exception as exc:
            failed_chats += 1
            print(f"learn_wechat_sync WARN: chat {cname} read failed ({exc}); keeping cursor", file=sys.stderr)
            continue

        entries, newest_ts, newest_msg_id = collect_chat_entries(
            chat_id, cname, records, names, groups, alias_map, known_keys
        )
        total_entries += len(entries)

        if args.dry_run:
            continue

        try:
            res = post_entries_chunked(args.addr, entries)
            ins += res["inserted"]
            upd += res["updated"]
            merged += res["merged_mentions"]
            skip += res["skipped"]
            if not complete:
                incomplete_chats += 1
            elif newest_ts > chat_since and override_since == 0:
                update_chat_cursor_atomic(args.cursor, args.backfill_days, chat_id, newest_ts, newest_msg_id)
        except Exception as exc:
            failed_chats += 1
            print(f"learn_wechat_sync WARN: chat {cname} ingest failed ({exc}); keeping cursor", file=sys.stderr)

    print(
        f"learn_wechat_sync: wx_urls={total_entries}(+{ins}/~{upd}/m{merged}/={skip}) "
        f"failed_chats={failed_chats} incomplete_chats={incomplete_chats}"
    )


if __name__ == "__main__":
    main()
