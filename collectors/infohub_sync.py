"""Read-only sync from InfoHub (hub.db) and local Feishu Minutes (妙记.sqlite) into Drover v2 Inbox."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import parser, post

TZ_CN = timezone(timedelta(hours=8))
DEFAULT_CFG = Path(os.environ.get("DROVER_COCKPIT_CONFIG", "cockpit_config.json"))
DEFAULT_HUB_DB = Path(os.environ.get("DROVER_INFOHUB_DB", "hub.db"))
DEFAULT_MINUTES_DB = Path(os.environ.get("DROVER_MINUTES_DB", "minutes.sqlite"))

ADMIN_NOISE = (
    "审批加班申请",
    "审批携程商旅",
    "审批出差申请",
    "审批请假申请",
    "审批补卡申请",
    "审批报销",
    "打卡提醒",
    "考勤异常",
    "e招贷",
    "年化利率已调降",
    "限时优惠",
    "已读回执",
    "Reply ONLY with OK",
    "执行「每日总控台多源巡检」",
    "执行「每日飞书与微信待办",
    "执行「INTACT 消融",
    "Drover 看门狗",
)

DEFAULT_CHANNEL_NOISE = (
    "海底捞", "海大富", "极氪", "吃喝玩乐", "异常人类", "老五这一家",
    "强化学习与运动控制", "claude技术交流", "JEPA&WM", "RBA 社区",
    "Humanoid Party OS", "天南具身公园", "蛐蛐具身", "RoboPartyLab-BFM",
    "羽毛球", "广告", "红包", "快递", "物业",
    "线下活动", "小烟", "Maggie Tong", "仝晓晨", "张童杰",
    "王小猫", "SOUL HOUSE", "鸡尾酒吧", "租房", "红联阿姨",
    "火锅", "福利群", "会员群", "聚餐", "摸鱼", "闲聊",
    "代购", "拼单", "外卖", "奶茶", "桌游", "剧本杀", "狼人杀", "麻将",
    "宠物", "相亲", "旅游", "滑雪", "健身", "团购",
    "系统运维日志", "王樵之的飞书 CLI", "飞书智能顾问", "Feishu Assistant",
    "执行「每日总控台多源巡检」",
)

KIND_TOPIC_FALLBACK = {
    "todo": "待办与推进",
    "decision": "关键决策",
    "question": "待确认问题",
    "announcement": "团队公告与同步",
    "event": "日程与会议",
    "resource": "资料与文档",
    "digest": "集群实验动态",
    "topic": "研发与业务讨论",
    "note": "记录与备忘",
}


def load_skip_substrings(cfg_path: Path) -> tuple[str, ...]:
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            return tuple(cfg.get("wechat_skip_substrings", []))
        except Exception:
            pass
    return ()


def ts_to_iso(ts) -> str:
    if ts is None or ts == "":
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(ts, (int, float)):
        v = ts / 1000.0 if ts > 1e11 else float(ts)
        return datetime.fromtimestamp(v, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(ts).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_CN)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact(text: str | None, limit: int = 180) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return (s[: limit - 1] + "…") if len(s) > limit else s


def is_noise(text: str, channel: str, skip_sub: tuple[str, ...]) -> bool:
    if any(p in text for p in ADMIN_NOISE):
        return True
    ch_low = (channel or "").casefold()
    if ch_low:
        for s in DEFAULT_CHANNEL_NOISE:
            if s.casefold() in ch_low:
                return True
        for s in skip_sub:
            if s and s.casefold() in ch_low:
                return True
    return False


def collect_infohub(hub_db: Path, skip_sub: tuple[str, ...], ai_limit: int, raw_limit: int) -> list[dict]:
    if not hub_db.exists():
        return []
    con = sqlite3.connect(f"file:{hub_db}?mode=ro", uri=True)
    items: list[dict] = []

    # 1. InfoHub AI & Rule high-signal units (prefer origin='ai'/'agent', then P0/P1 rule units)
    ai_rows = con.execute(
        """
        SELECT u.id, u.key, u.kind, u.title, u.summary, u.status, u.priority,
               u.updated_at, u.last_activity_at, u.origin, u.for_me, u.due_at
        FROM units u
        WHERE COALESCE(u.title, '') != ''
          AND (u.origin IN ('ai', 'agent') OR (u.origin = 'rule' AND COALESCE(u.priority, 'P2') IN ('P0', 'P1')))
        ORDER BY CASE WHEN u.origin IN ('ai', 'agent') THEN 0 ELSE 1 END,
                 COALESCE(u.last_activity_at, u.updated_at, u.created_at) DESC
        LIMIT ?
        """,
        (ai_limit * 2,),
    ).fetchall()

    # Prefetch tags & representative messages for these units
    uids = [r[0] for r in ai_rows]
    tags_map: dict[int, list[str]] = {}
    msg_map: dict[int, tuple] = {}
    ev_counts: dict[int, int] = {}
    ev_snippets: dict[int, list[str]] = {}
    if uids:
        placeholders = ",".join("?" for _ in uids)
        for uid, tag in con.execute(f"SELECT unit_id, tag FROM unit_tags WHERE unit_id IN ({placeholders})", uids):
            tags_map.setdefault(uid, []).append(tag)
        for row in con.execute(
            f"""
            SELECT um.unit_id, m.source, COALESCE(m.channel_name, c.channel_name, m.channel) AS ch,
                   m.sender_name, m.link, m.sent_at, m.text
            FROM unit_messages um
            JOIN messages m ON m.id = um.message_id
            LEFT JOIN channels c ON c.source=m.source AND c.account=m.account AND c.channel=m.channel
            WHERE um.unit_id IN ({placeholders})
            ORDER BY m.sent_at DESC
            """,
            uids,
        ):
            uid = row[0]
            ev_counts[uid] = ev_counts.get(uid, 0) + 1
            if uid not in msg_map:
                msg_map[uid] = row[1:]
            snips = ev_snippets.setdefault(uid, [])
            if len(snips) < 4 and row[6]:
                snips.append(f"[{row[3] or '未知'} @ {row[2] or row[1]}] {compact(row[6], 240)}")

    ai_kept = 0
    for uid, ukey, kind, title, summary, status, prio, upd, last_act, origin, for_me, due_at in ai_rows:
        if ai_kept >= ai_limit:
            break
        m = msg_map.get(uid)
        raw_src = m[0] if m else "lark"
        channel = (m[1] if m else "") or "InfoHub 整理"
        sender = (m[2] if m else "") or ("InfoHub AI" if origin in ("ai", "agent") else "InfoHub 规则")
        url = (m[3] if m else "") or ""
        msg_ts = m[4] if m else (last_act or upd)
        msg_text = m[5] if m else ""

        if is_noise(f"{title} {summary or ''}", channel, skip_sub):
            continue

        if raw_src == "wechat":
            src = "wechat"
        elif raw_src == "local_ai":
            src = "local_ai"
        else:
            src = "feishu"
        raw_tags = tags_map.get(uid, [])
        topic = ""
        clean_tags: list[str] = []
        for t in raw_tags:
            if t.startswith("topic:") and not topic:
                topic = t.split(":", 1)[1].strip()
            if not t.startswith(("channel:", "source:")):
                clean_tags.append(t.split(":", 1)[1] if ":" in t else t)
        if not topic:
            topic = KIND_TOPIC_FALLBACK.get(kind, "InfoHub 整理")

        body_parts = []
        if summary:
            body_parts.append(summary.strip())
        if ev_snippets.get(uid):
            body_parts.append("\n— 关联原始消息 —\n" + "\n".join(f"• {s}" for s in ev_snippets[uid]))
        elif msg_text and compact(msg_text, 80) not in (summary or ""):
            body_parts.append(f"\n— 原始消息摘录 ({sender} @ {channel}) —\n{msg_text[:1500]}")
        body = "\n".join(body_parts).strip() or title

        norm_prio = prio if prio in ("P0", "P1", "P2", "P3") else ("P1" if for_me else "P2")
        norm_kind = kind if kind in KIND_TOPIC_FALLBACK else "topic"
        meta = {
            "origin": origin or "ai",
            "unit_status": status or "open",
            "for_me": bool(for_me),
            "evidence_count": ev_counts.get(uid, 0),
        }
        if due_at:
            meta["due_at"] = ts_to_iso(due_at)

        items.append({
            "source": src,
            "source_key": f"infohub:unit:{uid}",
            "channel": channel[:80],
            "sender": sender[:60],
            "title": compact(title, 120),
            "body": body[:3500],
            "url": url,
            "topic": topic[:40],
            "digest": compact(summary or title, 180),
            "kind": norm_kind,
            "priority": norm_prio,
            "ai_organized": 1,
            "tags_json": json.dumps(clean_tags[:6], ensure_ascii=False),
            "meta_json": json.dumps(meta, ensure_ascii=False),
            "occurred_at": ts_to_iso(msg_ts or last_act or upd),
        })
        ai_kept += 1

    # 2. InfoHub INTACT server AI digests (origin='intact-ai')
    for uid, title, summary, upd in con.execute(
        """
        SELECT id, title, summary, COALESCE(last_activity_at, updated_at, created_at)
        FROM units
        WHERE origin = 'intact-ai' AND COALESCE(title, '') != ''
        ORDER BY COALESCE(last_activity_at, updated_at, created_at) DESC
        LIMIT 25
        """
    ).fetchall():
        items.append({
            "source": "github",
            "source_key": f"infohub:intact:{uid}",
            "channel": "INTACT 集群实验流",
            "sender": "intact-servers",
            "title": compact(title, 120),
            "body": (summary or title)[:3500],
            "url": "",
            "topic": "集群实验动态",
            "digest": compact(summary or title, 180),
            "kind": "digest",
            "priority": "P1",
            "ai_organized": 1,
            "tags_json": json.dumps(["INTACT", "集群实验"], ensure_ascii=False),
            "meta_json": json.dumps({"origin": "intact-ai"}, ensure_ascii=False),
            "occurred_at": ts_to_iso(upd),
        })

    # 3. InfoHub Calendar & Interview events
    fallback_ev_ts = int((datetime.now(timezone.utc) - timedelta(days=3)).timestamp())
    for item_key, title, start_at, location, link in con.execute(
        "SELECT item_key, title, start_at, location, link FROM events ORDER BY rowid DESC LIMIT 20"
    ).fetchall():
        if not title:
            continue
        ev_ts = start_at
        if not ev_ts and item_key:
            m_ts = re.search(r"_(\d{10})$", str(item_key))
            if m_ts:
                ev_ts = int(m_ts.group(1))
        items.append({
            "source": "feishu",
            "source_key": f"infohub:event:{item_key}",
            "channel": "飞书日历",
            "sender": "日程同步",
            "title": compact(title, 120),
            "body": f"日程：{title}" + (f"\n地点：{location}" if location else ""),
            "url": link or "",
            "topic": "日程与会议",
            "digest": compact(f"飞书日程 · {title}" + (f" · {location}" if location else ""), 180),
            "kind": "event",
            "priority": "P1",
            "ai_organized": 1,
            "tags_json": json.dumps(["日历日程"], ensure_ascii=False),
            "meta_json": json.dumps({"origin": "calendar"}, ensure_ascii=False),
            "occurred_at": ts_to_iso(ev_ts or fallback_ev_ts),
        })

    # 4. Recent unmuted Lark, WeChat & Local AI raw messages (covering any pending AI queue)
    for raw_src, mapped_src, cap in (("lark", "feishu", raw_limit), ("wechat", "wechat", raw_limit), ("local_ai", "local_ai", min(raw_limit, 25))):
        rows = con.execute(
            """
            SELECT m.id, m.item_key, COALESCE(m.channel_name, c.channel_name, m.channel) AS ch,
                   m.sender_name, m.sent_at, m.text, m.link, m.mentions_me, m.priority
            FROM messages m
            LEFT JOIN channels c ON c.source=m.source AND c.account=m.account AND c.channel=m.channel
            WHERE m.source = ?
              AND COALESCE(c.muted, 0) = 0
              AND COALESCE(c.policy, 'watch') != 'ignore'
              AND COALESCE(m.kind, '') NOT IN ('sticker', 'system', 'image', 'audio', 'video')
              AND LENGTH(TRIM(COALESCE(m.text, ''))) >= 12
            ORDER BY m.sent_at DESC
            LIMIT ?
            """,
            (raw_src, cap * 4),
        ).fetchall()
        kept = 0
        for mid, ikey, ch, sender, sent_at, text, link, ment, prio in rows:
            if kept >= cap:
                break
            txt = (text or "").strip()
            if txt.startswith("[Image:") or txt.startswith("[Sticker:") or txt.startswith("[File:"):
                continue
            if is_noise(txt, ch or "", skip_sub):
                continue
            prefix = "[@我] " if ment else ""
            norm_prio = prio if prio in ("P0", "P1", "P2", "P3") else ("P1" if ment else "P3")
            items.append({
                "source": mapped_src,
                "source_key": f"infohub:msg:{raw_src}:{mid}",
                "channel": (ch or raw_src)[:80],
                "sender": (sender or "未知")[:60],
                "title": compact(f"{prefix}{ch or raw_src}: {txt}", 110),
                "body": txt[:3000],
                "url": link or "",
                "topic": "飞书实时消息" if mapped_src == "feishu" else ("本机 AI 对话" if mapped_src == "local_ai" else "微信实时消息"),
                "digest": compact(txt, 160),
                "kind": "note",
                "priority": norm_prio,
                "ai_organized": 0,
                "tags_json": json.dumps(["@我"] if ment else [], ensure_ascii=False),
                "meta_json": json.dumps({"origin": "raw", "mentions_me": bool(ment)}, ensure_ascii=False),
                "occurred_at": ts_to_iso(sent_at),
            })
            kept += 1

    con.close()
    return items


def collect_minutes(minutes_db: Path, limit: int = 50) -> list[dict]:
    if not minutes_db.exists():
        return []
    con = sqlite3.connect(f"file:{minutes_db}?mode=ro", uri=True)
    rows = con.execute("SELECT digest, audio, minute, doc FROM jobs ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
    con.close()

    items: list[dict] = []
    for digest, audio, minute, doc in rows:
        doc_path = Path(doc) if doc else None
        raw_txt = ""
        if doc_path and doc_path.exists():
            raw_txt = doc_path.read_text(encoding="utf-8", errors="replace")

        # Parse header: "2026-11-27 23:00:18 CST|56min 15s" & Keywords
        lines = [l.strip() for l in raw_txt.splitlines()]
        first = lines[0] if lines else ""
        occ_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        duration = ""
        if "|" in first:
            dt_part, duration = [x.strip() for x in first.split("|", 1)]
            m_dt = re.search(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", dt_part)
            if m_dt:
                occ_iso = ts_to_iso(m_dt.group(1))
        elif audio:
            m_fn = re.search(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", audio)
            if m_fn:
                y, mo, d, h, mi, se = m_fn.groups()
                occ_iso = ts_to_iso(f"{y}-{mo}-{d} {h}:{mi}:{se}")

        keywords = ""
        for i, l in enumerate(lines[:10]):
            if l.lower().startswith("keywords:") and i + 1 < len(lines):
                keywords = lines[i + 1].strip()
                break

        stem = Path(audio).stem if audio else digest[:12]
        m_day = re.search(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})", stem)
        label_time = f"{m_day.group(2)}-{m_day.group(3)} {m_day.group(4)}:{m_day.group(5)}" if m_day else stem[:16]
        kw_short = " · ".join(keywords.split("、")[:5]) if keywords else "现场录音转写"
        title = f"录音妙记 {label_time}" + (f"（{duration}）" if duration else "") + f"：{kw_short}"
        feishu_host = os.environ.get("DROVER_FEISHU_HOST", "feishu.cn").strip().rstrip("/")
        url = f"https://{feishu_host}/minutes/{minute}" if minute else ""
        items.append({
            "source": "recording",
            "source_key": f"minutes:{digest}",
            "channel": "飞书妙记 / 录音笔",
            "sender": "王樵之",
            "title": compact(title, 120),
            "body": raw_txt[:3500] if raw_txt else f"本地音频：{audio}",
            "url": url,
            "topic": "会议录音与妙记",
            "digest": compact(f"关键词：{keywords}" if keywords else f"时长 {duration} · {stem}", 160),
            "occurred_at": occ_iso,
        })
    return items


def main():
    p = parser(__doc__)
    p.add_argument("--config", type=Path, default=DEFAULT_CFG)
    p.add_argument("--hub-db", type=Path, default=DEFAULT_HUB_DB)
    p.add_argument("--minutes-db", type=Path, default=DEFAULT_MINUTES_DB)
    p.add_argument("--ai-limit", type=int, default=180)
    p.add_argument("--raw-limit", type=int, default=40)
    args = p.parse_args()

    skip_sub = load_skip_substrings(args.config)
    items = collect_infohub(args.hub_db, skip_sub, args.ai_limit, args.raw_limit)
    minutes = collect_minutes(args.minutes_db, limit=50)
    all_items = items + minutes

    if args.dry_run:
        print(f"infohub_sync dry-run: infohub={len(items)}, minutes={len(minutes)}, total={len(all_items)}")
        return

    inserted, updated = 0, 0
    batch_size = 50
    for i in range(0, len(all_items), batch_size):
        chunk = all_items[i : i + batch_size]
        res = post(args, "ingest", {"items": chunk})
        if isinstance(res, dict):
            inserted += int(res.get("inserted", 0))
            updated += int(res.get("updated", 0))
    print(f"infohub_sync: total={len(all_items)} (infohub={len(items)}, minutes={len(minutes)}), inserted={inserted}, updated={updated}")


if __name__ == "__main__":
    main()
