#!/usr/bin/env python3
"""Read-only periodic digest of team-led (non-autonomous) engineering projects.

Reads active internal engineering tracks synced from Feishu Base into Drover SQLite
(`tracks` table) plus recent 24h git commits on non-autonomous local repos, and sends
a concise private summary strictly to the owner's engineering report channel via
`research_engine.feishu_router` (NEVER messages colleagues or external parties).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TZ_CN = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _is_team_engineering_track(title: str, domain: str, excluded_slugs: set[str]) -> bool:
    low_t = title.lower()
    if (
        "ecm2027" in low_t
        or "比赛线" in title
        or "intact / sadl" in low_t
        or "招聘" in domain
        or "招聘" in title
        or "宣发转化复盘" in title
    ):
        return False
    for sl in excluded_slugs:
        if len(sl) >= 4 and sl in low_t:
            return False
    return True


def _discover_autonomous_slugs(workspace_root: Path) -> set[str]:
    slugs: set[str] = set()
    if not workspace_root.exists():
        return slugs
    for ent in workspace_root.iterdir():
        if not ent.is_dir() or ent.name.startswith("."):
            continue
        rm = ent / "docs" / "core_roadmap.yaml"
        if rm.exists() and (ent / ".git").is_dir():
            slugs.add(ent.name.lower())
    return slugs


def collect_team_projects(db_path: Path, workspace_root: Path) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    excluded = _discover_autonomous_slugs(workspace_root)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = con.execute(
        """
        SELECT id, domain, title, status, priority, owner, summary_metric, blocker, ddl, repo_path, meta_json, updated_at
        FROM tracks
        WHERE id LIKE 'fs-int-%' AND status NOT IN ('archived', 'done')
        ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, updated_at DESC
        """
    ).fetchall()
    con.close()

    projects: list[dict[str, Any]] = []
    for r in rows:
        tid, domain, title, status, prio, owner, summary, blocker, ddl, repo_path, meta_json, updated_at = r
        if not _is_team_engineering_track(title or "", domain or "", excluded):
            continue
        meta = {}
        try:
            meta = json.loads(meta_json or "{}")
        except Exception:
            pass
        projects.append(
            {
                "id": tid,
                "title": title,
                "category": meta.get("feishu_domain") or (domain or "").removeprefix("内部 · "),
                "priority": prio or "P1",
                "status": status,
                "status_label": meta.get("feishu_status") or ("受阻/暂停" if status == "paused" else "推进中"),
                "owner": owner or "团队",
                "summary": (summary or "").strip(),
                "blocker": (blocker or "").strip(),
                "ddl": (ddl or "").strip(),
                "last_active": (meta.get("last_active") or updated_at or "")[:10],
                "repo_path": (repo_path or "").strip(),
            }
        )
    return projects


def collect_recent_repo_commits(workspace_root: Path, hours: int = 24) -> list[dict[str, str]]:
    """Collect recent commits on non-autonomous shared repos (e.g. rp-simkit) for visibility."""
    if not workspace_root.exists():
        return []
    autonomous = _discover_autonomous_slugs(workspace_root)
    since_arg = f"--since={hours} hours ago"
    out: list[dict[str, str]] = []
    for ent in sorted(workspace_root.iterdir()):
        if not ent.is_dir() or ent.name.startswith(".") or ent.name.lower() in autonomous:
            continue
        if not (ent / ".git").is_dir():
            continue
        if ent.name.lower().startswith(("contact-impulse", "vt-jepa", "omniphys")):
            continue
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(ent), "log", since_arg, "-n", "5", "--format=%h|%an|%s"],
            capture_output=True,
            text=True,
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if lines:
            out.append({"repo": ent.name, "commits": "; ".join(lines[:3])})
    return out


def format_digest(projects: list[dict[str, Any]], repo_updates: list[dict[str, str]]) -> tuple[str, list[str]]:
    now_cst = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M")
    p0_cnt = sum(1 for p in projects if p["priority"] == "P0")
    blocked = [p for p in projects if p["blocker"] or p["status"] == "paused"]
    conclusion = (
        f"共纳管 {len(projects)} 项团队人工推进工程主线（P0 {p0_cnt} 项、当前带卡点/暂停 {len(blocked)} 项），"
        f"均已按非自动项目纳入 Drover 工程看板（统计时间 {now_cst} CST）。"
    )
    bullets: list[str] = []
    for p in projects[:10]:
        tag = f"[{p['priority']}·{p['status_label']}]"
        head = f"{tag} **{p['title']}**（负责：{p['owner'][:24]}，活跃：{p['last_active'] or '-'}）"
        detail = p["summary"][:90] if p["summary"] else "暂无新指标摘要"
        if p["blocker"]:
            detail += f"；卡点：{p['blocker'][:60]}"
        bullets.append(f"{head}：{detail}")
    for ru in repo_updates[:4]:
        bullets.append(f"[仓库近 24h 提交] **{ru['repo']}**：{ru['commits'][:140]}")
    return conclusion, bullets


def main() -> None:
    p = argparse.ArgumentParser(description="Periodic read-only digest for team-led engineering projects.")
    p.add_argument("--db", type=Path, default=Path(os.getenv("DROVER_DB", "/opt/drover/drover.db")))
    p.add_argument("--workspace-root", type=Path, default=Path(os.getenv("DROVER_WORKSPACE_ROOT", "/home/drover/embodied")))
    p.add_argument("--dry-run", action="store_true", help="Print digest without sending Feishu notification")
    args = p.parse_args()

    projects = collect_team_projects(args.db, args.workspace_root)
    repo_updates = collect_recent_repo_commits(args.workspace_root, hours=24)
    conclusion, bullets = format_digest(projects, repo_updates)

    if args.dry_run:
        print("=== TEAM ENGINEERING DIGEST (DRY RUN) ===")
        print(conclusion)
        for b in bullets:
            print(" -", b)
        return

    if not projects and not repo_updates:
        print("team_eng_digest: no team engineering tracks found, skipping notify")
        return

    from research_engine.feishu_router import send_routed_feishu

    res = send_routed_feishu(
        channel="engineering",
        title="【团队工程周/日进展同步】非自动工程项目汇总",
        conclusion=conclusion,
        bullets=bullets,
        action_needed="仅知会（团队成员主导推进，Drover 工程看板已按非自动模式纳管）",
        reporter="Drover 工程看板定时巡检",
    )
    print(f"team_eng_digest: sent={res.get('ok')} projects={len(projects)} repos={len(repo_updates)}")


if __name__ == "__main__":
    main()
