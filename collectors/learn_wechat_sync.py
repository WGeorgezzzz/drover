#!/usr/bin/env python3
"""Windows edge WeChat learning collector -> Drover /api/v1/learn/ingest.

Unlike `wechat_edge_push.py` (which skips muted groups to keep Inbox quiet),
this collector specifically monitors:
  1. `山樵Q` (wxid_rejbbmbk6ubc12) — ALL new learning links/notes/papers
  2. `徐灵昀` (wxid_tuqsssc7jxlv11) — ALL shares, quotes (appmsg_type=57), and insights across all chats
  3. High-signal tech & research WeChat groups (EVEN WHEN MUTED), plus any other group/DM
     that shares arXiv / GitHub / HuggingFace / MIT-Stanford-CMU courses / technical blogs.

Runs read-only against the local Windows WeChat SQLCipher DB via InfoHub's vendored
`wechat_db.Reader` (zero UI actions), maintains a lightweight cursor in
`logs/learn_wechat_cursor.json`, and posts idempotently to Drover `/api/v1/learn/ingest`.
Also supports `--seed-curated` to import `collectors/learn_curated_seed.json`.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import learn_classifier as lc

SHANQIAO_ID = "wxid_rejbbmbk6ubc12"
XLY_ID = "wxid_tuqsssc7jxlv11"

# Core technical & learning groups (monitored even when muted!)
CORE_TECH_GROUPS = {
    "52842944872@chatroom",  # RoboParty Lab-吃喝玩乐
    "44035062592@chatroom",  # Humanoid Party OS
    "53328351847@chatroom",  # JEPA&WM 1群
    "54642636512@chatroom",  # JEPA&WM 2群
    "38673372022@chatroom",  # 机器人强化学习与运动控制
    "44644170122@chatroom",  # RBA 社区讨论群
    "54293733721@chatroom",  # paper加油干群
    "58012518324@chatroom",  # BFM 1群
    "48411937982@chatroom",  # BFM 2群
    "53449667149@chatroom",  # Qwen Embedding Benchmark
    "46263747727@chatroom",  # OpenWAM交流群-1
    "49884131239@chatroom",  # intact-openwam
    "57742430340@chatroom",  # 蛐蛐具身智能
    "51854864684@chatroom",  # claude技术交流群3
    "52089953688@chatroom",  # GPT 6 Astra降临具身 交流群
}

TECH_GROUP_NAME_RE = re.compile(
    r"(机器人|具身|强化学习|运控|运动控制|人形|世界模型|JEPA|WAM|VLA|BFM|RBA|Paper|论文|"
    r"Claude|Codex|Agent|AI|LLM|RoboParty|Humanoid|MuJoCo|Isaac|Sim2Real|Tech|学术|科研|算法|Benchmark)",
    re.I,
)

SKIP_GROUP_NAME_RE = re.compile(
    r"(物业|业主|快递|拼单|外卖|团购|相亲|校友水群|家庭|家人|亲戚|租房|二手|闲置|吃喝玩乐旅游|招聘|HR|行政)",
    re.I,
)


def iso_utc(ts: int | float | None) -> str:
    if not ts or ts <= 0:
        return ""
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_cursor(path: Path, backfill_days: int) -> int:
    if path.exists():
        try:
            v = int(json.loads(path.read_text(encoding="utf-8")).get("since", 0))
            if v > 0:
                return v
        except Exception:
            pass
    return int(time.time()) - backfill_days * 86400


def save_cursor(path: Path, ts: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"since": int(ts), "updated_at": int(time.time())}, indent=2),
        encoding="utf-8",
    )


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


def parse_appmsg_xml(raw_xml: str) -> dict:
    """Safely extract title/des/url/appmsg_type from WeChat base_type=49 XML (handles wxid prefix)."""
    if not raw_xml:
        return {}
    idx = raw_xml.find("<msg")
    if idx < 0:
        idx = raw_xml.find("<")
    if idx < 0:
        return {}
    xml_part = raw_xml[idx:]
    try:
        root = ET.fromstring(xml_part)
    except Exception:
        return {}
    app = root.find("appmsg")
    if app is None:
        return {}
    def txt(tag: str) -> str:
        el = app.find(tag)
        return (el.text or "").strip() if el is not None and el.text else ""
    ref_title = ""
    ref_content = ""
    refer = app.find("refermsg")
    if refer is not None:
        c = refer.find("content")
        if c is not None and c.text:
            ref_content = c.text.strip()[:300]
        d = refer.find("displayname")
        if d is not None and d.text:
            ref_title = d.text.strip()
    return {
        "title": txt("title"),
        "des": txt("des"),
        "url": txt("url"),
        "appmsg_type": txt("type"),
        "refer_by": ref_title,
        "refer_content": ref_content,
    }


def extract_record_fields(rec: dict) -> tuple[str, str, str, list[str], str, bool]:
    """Return (title, desc, primary_url, all_urls, full_text, is_real_card)."""
    base_type = rec.get("base_type")
    text = (rec.get("text") or "").strip()
    title = (rec.get("title") or "").strip()
    desc = (rec.get("description") or "").strip()
    url = (rec.get("url") or "").strip()
    extra_ref = ""
    appmsg_type = str(rec.get("appmsg_type") or "")

    # Fallback XML parsing if Reader didn't populate title/url (especially appmsg_type=57 quotes)
    raw = rec.get("raw") or rec.get("xml") or rec.get("message_content") or ""
    if base_type == 49 and isinstance(raw, str) and "<msg" in raw:
        parsed = parse_appmsg_xml(raw)
        if not title and parsed.get("title"):
            title = parsed["title"]
        if not desc and parsed.get("des"):
            desc = parsed["des"]
        if not url and parsed.get("url"):
            url = parsed["url"]
        if parsed.get("appmsg_type"):
            appmsg_type = parsed["appmsg_type"]
        if appmsg_type == "57" and parsed.get("refer_content"):
            extra_ref = f"\n[引用 {parsed.get('refer_by') or ''}]: {parsed['refer_content']}"

    # Quote replies (type 57) without a URL or file attachment are plain chat replies, not shared cards
    is_quote = (appmsg_type == "57") or (base_type == 49 and not url and not desc and not title.lower().endswith((".pdf", ".md", ".pptx", ".docx")))
    is_real_card = (base_type == 49) and not is_quote

    full_text = "\n".join(p for p in (text, title, desc) if p) + extra_ref
    urls: list[str] = []
    if url.startswith("http"):
        urls.append(url)
    for u in lc.extract_urls(full_text):
        if u not in urls:
            urls.append(u)

    primary_url = ""
    for u in urls:
        if lc.has_learning_domain(u) and not lc.is_noise(full_text, u):
            primary_url = lc.canonical_url(u)
            break
    if not primary_url and urls and not lc.is_noise(full_text, urls[0]):
        primary_url = lc.canonical_url(urls[0])

    if not title:
        lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
        title = lines[0] if lines else ""
        if primary_url and title.startswith(primary_url):
            title = title[len(primary_url):].strip(" -—:：")
    if not title and primary_url:
        title = primary_url.removeprefix("https://").removeprefix("http://")

    return lc.scrub_text(title)[:120], lc.scrub_text(desc)[:360], primary_url, urls, lc.scrub_text(full_text), is_real_card


def collect_wechat_learning(
    infohub_root: Path,
    since: int,
    max_per_chat: int = 300,
) -> tuple[list[dict], int]:
    wechat_db = import_wechat_db(infohub_root)
    reader = wechat_db.Reader()
    contacts = reader.contacts()
    names = {c["username"]: (c["remark"] or c["name"] or c["username"]) for c in contacts}
    groups = {c["username"] for c in contacts if c["is_group"]}
    reader.contacts = lambda query="", _c=contacts: _c if not query else [
        c for c in _c if any(query.casefold() in (s or "").casefold() for s in (c["username"], c["name"], c["remark"]))
    ]

    with closing(reader.connect("session/session.db")) as db:
        sess_rows = db.execute("SELECT username, sort_timestamp FROM SessionTable").fetchall()

    # Always include ShanqiaoQ, XLY DM, core tech groups, and any recently active tech group/DM
    candidate_chats: list[str] = []
    seen_chats: set[str] = set()
    for must in [SHANQIAO_ID, XLY_ID, *sorted(CORE_TECH_GROUPS)]:
        if must not in seen_chats:
            seen_chats.add(must)
            candidate_chats.append(must)

    for u, sort_ts in sess_rows:
        if not u or u in seen_chats:
            continue
        if (sort_ts or 0) < since - 300:
            continue
        if u.startswith("gh_") or u in ("weixin", "filehelper", "fmessage", "newsapp", "notifymessage"):
            continue
        cname = names.get(u, u)
        if u in groups:
            if SKIP_GROUP_NAME_RE.search(cname) and not TECH_GROUP_NAME_RE.search(cname):
                continue
            if TECH_GROUP_NAME_RE.search(cname):
                seen_chats.add(u)
                candidate_chats.append(u)
        else:
            # Active colleague DMs (skip obvious non-person system IDs)
            seen_chats.add(u)
            candidate_chats.append(u)

    by_key: dict[str, dict] = {}
    newest = since

    def merge_item(item: dict) -> None:
        key = item["source_key"]
        existing = by_key.get(key)
        if not existing:
            by_key[key] = item
            return
        meta = existing.setdefault("meta", {})
        grps = set(meta.get("groups") or [])
        if existing.get("channel"):
            grps.add(existing["channel"])
        if item.get("channel"):
            grps.add(item["channel"])
        meta["groups"] = sorted(grps)
        meta["mention_count"] = int(meta.get("mention_count") or 1) + 1
        # Keep VIP sender / shanqiao source if either is VIP
        if item.get("sender") == "徐灵昀":
            existing["sender"] = "徐灵昀"
            existing["priority"] = "P0"
        if item.get("source") == "shanqiao":
            existing["source"] = "shanqiao"
        if len(item.get("notes") or "") > len(existing.get("notes") or ""):
            existing["notes"] = item["notes"]
        if (item.get("occurred_at") or "") > (existing.get("occurred_at") or ""):
            existing["occurred_at"] = item["occurred_at"]

    for chat_id in candidate_chats:
        cname = names.get(chat_id, chat_id)
        is_shanqiao = (chat_id == SHANQIAO_ID)
        is_core_group = (chat_id in CORE_TECH_GROUPS) or bool(TECH_GROUP_NAME_RE.search(cname))
        try:
            res = reader.history(chat_id, since=since - 120, until=None, limit=max_per_chat)
        except Exception:
            continue
        for rec in (res.get("records") or []):
            ts = int(rec.get("timestamp") or 0)
            if ts <= 0:
                continue
            newest = max(newest, ts)
            base_type = rec.get("base_type")
            if base_type not in (1, 49):
                continue

            sender_id = rec.get("sender_username") or ("" if chat_id in groups else chat_id)
            sender_name = rec.get("sender") or names.get(sender_id, sender_id) or cname
            if sender_id == XLY_ID or sender_name in ("君", "徐灵昀"):
                sender_name = "徐灵昀"
            is_xly = (sender_id == XLY_ID or sender_name == "徐灵昀")

            title, desc, primary_url, all_urls, full_text, is_real_card = extract_record_fields(rec)
            if not title or len(title) < 4:
                continue
            if lc.is_noise(full_text, primary_url):
                continue

            has_domain = bool(primary_url and lc.has_learning_domain(primary_url))
            has_signal = bool(lc.LEARNING_SIGNAL_RE.search(full_text))

            # Qualification gates
            if is_shanqiao:
                # Everything shared with ShanqiaoQ that has a URL, shared card/file, or substantive learning note
                if not (primary_url or is_real_card or (has_signal and len(full_text) >= 24)):
                    continue
            elif is_xly:
                # All links, shared cards/files, or substantive technical opinions from XLY (skip casual short replies)
                if not (primary_url or is_real_card or (has_signal and len(full_text) >= 45)):
                    continue
            elif is_core_group:
                if has_domain:
                    u_low = primary_url.lower()
                    auto_ok = any(
                        d in u_low
                        for d in (
                            "arxiv.org", "openreview.net", "github.com", "huggingface.co",
                            "mit.edu", "stanford.edu", "berkeley.edu", "cmu.edu",
                            "distill.pub", "spinningup.openai.com", "deepmind.google",
                        )
                    )
                    if not (auto_ok or has_signal):
                        continue
                elif base_type == 49 and (title.lower().endswith((".pdf", ".md", ".pptx")) and has_signal):
                    pass
                elif has_signal and len(full_text) >= 160 and any(k in full_text for k in ("总结", "原理", "本质", "路线", "教程", "论文", "复现", "核心", "推荐")):
                    pass
                else:
                    continue
            else:
                # Other DMs: only high-confidence academic/repo/course links or explicit learning signal + URL
                if not (has_domain and (
                    any(d in primary_url.lower() for d in ("arxiv.org", "github.com", "huggingface.co", "mit.edu", "stanford.edu", "openreview.net"))
                    or has_signal
                )):
                    continue

            summary = desc or full_text[:320]
            fallback_hash = hashlib.sha1(f"wx:{chat_id}:{rec.get('server_id') or rec.get('local_id')}:{title}".encode("utf-8")).hexdigest()[:16]
            source_key, arxiv_id = lc.make_source_key(primary_url, f"wx:{fallback_hash}")
            source = "shanqiao" if is_shanqiao else "wechat"
            cls = lc.classify_item(title, summary, full_text, primary_url, cname, sender_name)

            merge_item({
                "source": source,
                "source_key": source_key,
                "category": cls["category"],
                "gap_focus": cls["gap_focus"],
                "priority": cls["priority"],
                "title": title,
                "summary": summary,
                "notes": f"微信来源：{cname}（{sender_name}）\n\n{full_text[:2400]}",
                "url": primary_url,
                "channel": "山樵Q" if is_shanqiao else cname,
                "sender": "山樵Q" if is_shanqiao else sender_name,
                "tags": cls["tags"],
                "meta": {
                    "arxiv_id": arxiv_id,
                    "extra_urls": [lc.canonical_url(u) for u in all_urls[1:5] if lc.canonical_url(u)],
                    "groups": ["山樵Q" if is_shanqiao else cname],
                    "mention_count": 1,
                    "collector": "learn_wechat_sync",
                },
                "occurred_at": iso_utc(ts),
            })

    return list(by_key.values()), newest


def post_chunks(args, items: list[dict], force: bool = False) -> tuple[int, int, int]:
    ins = upd = skip = 0
    for i in range(0, len(items), 80):
        chunk = items[i : i + 80]
        if args.dry_run:
            print(f"learn_wechat_sync dry-run chunk {i // 80 + 1}: {len(chunk)} items")
            continue
        res = common.request(args.addr, "learn/ingest", {"items": chunk, "force": force})
        ins += int(res.get("inserted", 0))
        upd += int(res.get("updated", 0))
        skip += int(res.get("skipped", 0))
    return ins, upd, skip


def main() -> None:
    p = common.parser("Sync WeChat learning items (incl. muted tech groups, 山樵Q, 徐灵昀) -> Drover /learn")
    p.add_argument("--infohub-root", type=Path, default=Path(os.environ.get("DROVER_INFOHUB_ROOT", "D:/embodied/info-hub")))
    p.add_argument("--cursor", type=Path, default=Path(__file__).resolve().parent.parent / "logs" / "learn_wechat_cursor.json")
    p.add_argument("--backfill-days", type=int, default=7, help="Initial lookback days when no cursor exists")
    p.add_argument("--since-days", type=int, default=0, help="Override cursor to scan last N days")
    p.add_argument("--max-per-chat", type=int, default=300)
    p.add_argument("--seed-curated", action="store_true", help="Import curated gap-filling seed before incremental sync")
    p.add_argument("--seed-only", action="store_true", help="Only import curated seed and exit")
    p.add_argument("--force-seed", action="store_true", help="Force update existing curated items")
    args = p.parse_args()

    summary_parts: list[str] = []

    if args.seed_curated or args.seed_only:
        seed_path = Path(__file__).resolve().parent / "learn_curated_seed.json"
        if seed_path.exists():
            curated = json.loads(seed_path.read_text(encoding="utf-8"))
            ins, upd, skip = post_chunks(args, curated, force=args.force_seed)
            summary_parts.append(f"seed={len(curated)}(+{ins}/~{upd}/={skip})")
        if args.seed_only:
            print("learn_wechat_sync: " + " ".join(summary_parts))
            return

    since = (int(time.time()) - args.since_days * 86400) if args.since_days > 0 else load_cursor(args.cursor, args.backfill_days)
    items, newest = collect_wechat_learning(args.infohub_root, since, args.max_per_chat)
    ins, upd, skip = post_chunks(args, items, force=False)
    if not args.dry_run and newest > since:
        save_cursor(args.cursor, newest)
    summary_parts.append(f"wx_scanned={len(items)}(+{ins}/~{upd}/={skip})")
    print("learn_wechat_sync: " + " ".join(summary_parts))


if __name__ == "__main__":
    main()
