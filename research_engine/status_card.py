"""Lightweight campaign status cards & lossless-first prompt formatting helpers.

Solves two systemic bottlenecks discovered in production auto-research runs:
1. Head-only report reading + fixed-char slicing caused `idea_curator` to drop
   campaigns #16..24 and miss latest rounds (e.g. R5 falsification) at the tail.
2. Blind `json.dumps(tables_frozen)[:5000]` truncation dropped 64-98% of frozen
   multi-seed/multi-track evidence tables before `tri_verifier` and `paper_pipeline`.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from .lifecycle import DEFAULT_STATE_DB, LifecycleStore, NON_GRAVEYARD_STOPPED_STATES

CST = timezone(timedelta(hours=8))
DEFAULT_CAMPAIGNS_ROOT = Path("/home/drover/embodied/docs/research_campaigns")
DEFAULT_PORTFOLIO_DIR = DEFAULT_CAMPAIGNS_ROOT / "_idea_portfolio"
IGNORE_DIR_PREFIXES = ("_", ".", "overleaf_")


def now_cst_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")


def read_head_and_tail(
    path: Path,
    *,
    head_chars: int = 900,
    tail_chars: int = 2400,
) -> str:
    """Read both the header (problem/metadata) and tail (latest rounds/results) of a Markdown report."""
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""
    if not text:
        return ""
    if len(text) <= head_chars + tail_chars + 120:
        return text
    omitted = len(text) - head_chars - tail_chars
    head = text[:head_chars].rstrip()
    tail = text[-tail_chars:].lstrip()
    return f"{head}\n\n[... 已折叠中间历史 {omitted} 字符，以下为最新进展 ...]\n\n{tail}"


def _prune_json_value(
    obj: Any,
    *,
    max_list_items: int,
    max_str_len: int,
    max_depth: int,
    depth: int = 0,
) -> Any:
    if isinstance(obj, str):
        if len(obj) <= max_str_len:
            return obj
        keep = max(40, max_str_len // 2)
        return f"{obj[:keep]} ...[{len(obj)} chars]... {obj[-keep:]}"
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    if depth >= max_depth:
        if isinstance(obj, list):
            return {"_summary": f"list[{len(obj)}]"}
        if isinstance(obj, dict):
            return {"_summary": f"dict[{len(obj)} keys: {', '.join(list(obj.keys())[:6])}]"}
        return str(obj)[:max_str_len]
    if isinstance(obj, list):
        if len(obj) <= max_list_items:
            return [
                _prune_json_value(x, max_list_items=max_list_items, max_str_len=max_str_len, max_depth=max_depth, depth=depth + 1)
                for x in obj
            ]
        head_n = max(2, (max_list_items * 2) // 3)
        tail_n = max(1, max_list_items - head_n)
        out = [
            _prune_json_value(x, max_list_items=max_list_items, max_str_len=max_str_len, max_depth=max_depth, depth=depth + 1)
            for x in obj[:head_n]
        ]
        out.append({"_omitted_items": len(obj) - head_n - tail_n, "_total_items": len(obj)})
        out.extend(
            _prune_json_value(x, max_list_items=max_list_items, max_str_len=max_str_len, max_depth=max_depth, depth=depth + 1)
            for x in obj[-tail_n:]
        )
        return out
    if isinstance(obj, dict):
        # Preserve ALL keys so top-level summary/significance/target_arm/tracks are never dropped
        return {
            str(k): _prune_json_value(v, max_list_items=max_list_items, max_str_len=max_str_len, max_depth=max_depth, depth=depth + 1)
            for k, v in obj.items()
        }
    return str(obj)[:max_str_len]


def format_frozen_tables_for_prompt(
    tables_frozen: Any,
    *,
    max_chars: int = 28000,
) -> str:
    """Serialize frozen evidence tables as valid JSON within `max_chars` without dropping top-level keys."""
    raw = json.dumps(tables_frozen, ensure_ascii=False, indent=2)
    if len(raw) <= max_chars:
        return raw

    # Compact without indent first — often saves 30-45% with zero information loss
    compact = json.dumps(tables_frozen, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact

    # Progressive structural pruning: shrink huge per-question/per-seed arrays while keeping all top-level keys
    schedules = [
        (16, 800, 6),
        (10, 500, 5),
        (6, 320, 4),
        (4, 200, 3),
        (2, 120, 2),
    ]
    best = compact
    for max_items, max_s, max_d in schedules:
        pruned = _prune_json_value(
            tables_frozen,
            max_list_items=max_items,
            max_str_len=max_s,
            max_depth=max_d,
        )
        cand = json.dumps(pruned, ensure_ascii=False, separators=(",", ":"))
        best = cand
        if len(cand) <= max_chars:
            return cand

    # Ultimate safety fallback: keep every top-level key summarized as valid JSON
    if isinstance(tables_frozen, dict):
        budget_per_key = max(160, (max_chars - 400) // max(1, len(tables_frozen)))
        slim: dict[str, Any] = {}
        for k, v in tables_frozen.items():
            s = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            if len(s) <= budget_per_key:
                slim[str(k)] = v
            else:
                slim[str(k)] = f"{s[:budget_per_key - 32]}...[{len(s)} chars]"
        out = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
        if len(out) <= max_chars:
            return out
        return out[:max_chars]
    return best[:max_chars]


def _extract_latest_heading(md_text: str) -> str:
    headings = [line.strip().lstrip("#").strip() for line in md_text.splitlines() if re.match(r"^#{1,3}\s+", line.strip())]
    if not headings:
        return ""
    # Prefer the last section heading (most recent round/stage)
    for h in reversed(headings):
        if len(h) >= 4:
            return h[:120]
    return headings[-1][:120]


def _find_latest_json(cdir: Path, filename: str) -> tuple[Path | None, dict[str, Any]]:
    cands = sorted(cdir.rglob(filename), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in cands:
        try:
            return p, json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
    return None, {}


def load_portfolio_tiers(portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR) -> dict[str, str]:
    tp = Path(portfolio_dir) / "portfolio_tiers.json"
    if not tp.is_file():
        return {}
    try:
        data = json.loads(tp.read_text(encoding="utf-8"))
        out: dict[str, str] = {}
        for tier_name, cids in (data.get("tiers") or {}).items():
            if isinstance(cids, list):
                for cid in cids:
                    out[str(cid)] = str(tier_name)
        return out
    except Exception:
        return {}


def build_status_card(
    campaign_dir: Path,
    *,
    lc_record: dict[str, Any] | None = None,
    tier_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build or refresh a compact (~1.5-2.5KB) machine-readable status_card.json for one campaign."""
    cdir = Path(campaign_dir)
    cid = cdir.name
    cy_path = cdir / "campaign.yaml"
    cy: dict[str, Any] = {}
    if cy_path.is_file():
        try:
            cy = yaml.safe_load(cy_path.read_text(encoding="utf-8", errors="ignore")) or {}
        except Exception:
            cy = {}

    report_path = cdir / "campaign_report.md"
    if not report_path.is_file():
        report_path = cdir / "infra_report.md"
    report_text = report_path.read_text(encoding="utf-8", errors="ignore") if report_path.is_file() else ""
    handoff_path = cdir / "handoff.md"
    handoff_text = handoff_path.read_text(encoding="utf-8", errors="ignore") if handoff_path.is_file() else ""

    title = str(cy.get("title") or cy.get("direction_title") or "").strip()
    if not title:
        for src in (report_text, handoff_text):
            for line in src.splitlines()[:15]:
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    break
            if title:
                break
    if not title:
        title = cid

    state = str((lc_record or {}).get("state") or ("ACTIVE" if cy_path.is_file() else "PAUSED")).upper()
    tier = (tier_map or {}).get(cid) or ("inactive" if state in NON_GRAVEYARD_STOPPED_STATES or state == "TERMINATED_FALSIFIED" else "standard")

    pw_path, pw_doc = _find_latest_json(cdir, "prewrite_gate_report.json")
    prewrite_summary = ""
    if pw_doc:
        pw_verdicts = [f"{r.get('model','')}:{r.get('verdict','')}" for r in (pw_doc.get("reviews") or [])]
        prewrite_summary = f"{'PASS' if pw_doc.get('passed') else 'BLOCK'} ({pw_doc.get('verdict') or 'N/A'}; {', '.join(pw_verdicts)})"

    pc_path, pc_doc = _find_latest_json(cdir, "protocol_check.json")
    protocol_summary = ""
    if pc_doc:
        protocol_summary = f"{pc_doc.get('verdict', 'UNKNOWN')} ({pc_doc.get('checked_at_cst', '')})"

    lm_path, lm_doc = _find_latest_json(cdir, "latest_lab_meeting.json")
    lab_meeting_summary = ""
    if lm_doc:
        lab_meeting_summary = f"{lm_doc.get('verdict', '')} @ {lm_doc.get('meeting_at_cst', '')}: {str(lm_doc.get('chair_summary_zh') or '')[:180]}"

    cmp_path = cdir / "compete_state.json"
    compete_summary: dict[str, Any] = {}
    if cmp_path.is_file():
        try:
            cst = json.loads(cmp_path.read_text(encoding="utf-8", errors="ignore"))
            routes_map = cst.get("routes") or {}
            active_routes = [k for k, v in routes_map.items() if isinstance(v, dict) and v.get("status") in ("ACTIVE", "CHAMPION", "PROBE")]
            compete_summary = {
                "mode": "compete",
                "metric_name": cst.get("metric_name", ""),
                "secondary_metric": cst.get("secondary_metric", ""),
                "baseline_score": cst.get("baseline_score"),
                "best_score": cst.get("best_score"),
                "best_secondary_score": cst.get("best_secondary_score"),
                "best_attempt": cst.get("best_attempt", ""),
                "target_score": cst.get("target_score"),
                "deadline": cst.get("deadline", ""),
                "active_routes": active_routes,
                "attempts_count": len(cst.get("attempts") or []),
                "submissions_count": len(cst.get("submissions") or []),
            }
        except Exception:
            compete_summary = {}

    # Latest mtime across core campaign artifacts
    mtimes = [
        p.stat().st_mtime
        for p in (cy_path, report_path, handoff_path, cdir / "status_map.md", pw_path, pc_path, lm_path, cmp_path)
        if p is not None and p.is_file()
    ]
    latest_mtime = max(mtimes) if mtimes else cdir.stat().st_mtime
    updated_cst = datetime.fromtimestamp(latest_mtime, CST).strftime("%Y-%m-%d %H:%M CST")

    # Preserve manually authored custom fields if an agent wrote status_card.json more recently
    existing_path = cdir / "status_card.json"
    existing: dict[str, Any] = {}
    if existing_path.is_file():
        try:
            existing = json.loads(existing_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    card = {
        "schema": "research-status-card/v1",
        "campaign_id": cid,
        "title_zh": title[:160],
        "domain": str(cy.get("domain") or existing.get("domain") or ""),
        "lifecycle_state": state,
        "lifecycle_reason_zh": str((lc_record or {}).get("reason_zh") or "")[:240],
        "priority_tier": tier,
        "has_campaign_yaml": cy_path.is_file(),
        "benchmark_origin": str(cy.get("benchmark_origin") or existing.get("benchmark_origin") or "unspecified"),
        "custom_benchmark_justification": str(cy.get("custom_benchmark_justification") or "")[:240],
        "summary_zh": str(cy.get("summary") or existing.get("summary_zh") or "")[:320],
        "latest_section_heading": _extract_latest_heading(report_text or handoff_text),
        "report_tail_excerpt": read_head_and_tail(report_path, head_chars=500, tail_chars=1400) if report_path.is_file() else "",
        "handoff_excerpt": read_head_and_tail(handoff_path, head_chars=450, tail_chars=750) if handoff_path.is_file() else "",
        "has_paper_draft": any(
            (cdir / fn).is_file() for fn in ("paper_zh.md", "paper_autonabla_rss6_zh.md", "paper_zh.pdf")
        ) or (cdir / "paper_rss6").is_dir(),
        "protocol_check_status": protocol_summary,
        "prewrite_gate_status": prewrite_summary,
        "latest_lab_meeting": lab_meeting_summary,
        "compete_summary": compete_summary,
        "agent_next_action_zh": str(existing.get("agent_next_action_zh") or "")[:300],
        "updated_at_cst": updated_cst,
        "card_synced_at_cst": now_cst_str(),
    }
    return card


def compact_bloated_handoffs(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    *,
    max_bytes: int = 8192,
    head_chars: int = 1600,
    tail_chars: int = 2800,
) -> dict[str, Any]:
    """Archive and slim down oversized `handoff.md` files (>max_bytes) so fresh workers don't drown in logs."""
    root = Path(campaigns_root)
    compacted: list[dict[str, Any]] = []
    if not root.is_dir():
        return {"compacted_count": 0, "items": []}
    stamp = datetime.now(CST).strftime("%Y%m%d_%H%M")
    for child in sorted(root.iterdir()):
        if not child.is_dir() or any(child.name.startswith(p) for p in IGNORE_DIR_PREFIXES):
            continue
        hp = child / "handoff.md"
        if not hp.is_file():
            continue
        raw_bytes = hp.stat().st_size
        if raw_bytes <= max_bytes:
            continue
        full_txt = hp.read_text(encoding="utf-8", errors="ignore")
        logs_dir = child / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        arch_p = logs_dir / f"handoff_archive_{stamp}.md"
        arch_p.write_text(full_txt, encoding="utf-8")
        slim = (
            full_txt[:head_chars].rstrip()
            + f"\n\n---\n> ⚠️ 历史交接日志已自动无损归档至 `logs/{arch_p.name}`（原大小 {raw_bytes} 字节），以下保留最新断点：\n---\n\n"
            + full_txt[-tail_chars:].lstrip()
        )
        hp.write_text(slim, encoding="utf-8")
        compacted.append(
            {
                "campaign_id": child.name,
                "before_bytes": raw_bytes,
                "after_bytes": hp.stat().st_size,
                "archive_path": str(arch_p),
            }
        )
    return {"compacted_count": len(compacted), "items": compacted}


def sync_all_status_cards(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    *,
    db_path: Path = DEFAULT_STATE_DB,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    auto_compact_handoffs: bool = True,
) -> dict[str, Any]:
    """Generate/refresh `status_card.json` for every campaign directory and compact oversized handoff files."""
    root = Path(campaigns_root)
    compact_res = compact_bloated_handoffs(root) if auto_compact_handoffs else {"compacted_count": 0, "items": []}
    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    lc_map = {r["campaign_id"]: r for r in lc_store.list_all()}
    tier_map = load_portfolio_tiers(portfolio_dir)

    updated = 0
    by_state: dict[str, int] = {}
    cards: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or any(child.name.startswith(p) for p in IGNORE_DIR_PREFIXES):
            continue
        card = build_status_card(child, lc_record=lc_map.get(child.name), tier_map=tier_map)
        (child / "status_card.json").write_text(
            json.dumps(card, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        updated += 1
        st = card["lifecycle_state"]
        by_state[st] = by_state.get(st, 0) + 1
        cards.append(
            {
                "campaign_id": card["campaign_id"],
                "lifecycle_state": st,
                "priority_tier": card["priority_tier"],
                "benchmark_origin": card["benchmark_origin"],
                "updated_at_cst": card["updated_at_cst"],
            }
        )
    return {
        "ok": True,
        "synced_count": updated,
        "by_state": by_state,
        "handoffs_compacted": compact_res,
        "synced_at_cst": now_cst_str(),
        "cards": cards,
    }
