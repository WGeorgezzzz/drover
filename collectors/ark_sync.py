"""Read-only sync from ARK Studio (wam.ark & project.ark) into Drover v2 Research & Tasks."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

from common import parser, post, request

ARK_ROOT = Path(os.environ.get("DROVER_ARK_ROOT", str(Path.home() / "ARK Studio" / "projects")))
ARK_QUEUE_DB = Path(os.environ.get("DROVER_ARK_QUEUE_DB", str(Path.home() / ".ark" / "gpu_servers.yaml.queue.sqlite3")))
HOST_RE = re.compile(r"\b(H200-[12]|H20-(?:96-)?[123]|4090-(?:48-)?[0-9]+)\b", re.I)
METRIC_RE = re.compile(r"(\d+(?:\.\d+)?%|\d+/\d{2,3}|R[²2]\s*=\s*0\.\d+)")


def compact(text: str | None, limit: int = 180) -> str:
    s = re.sub(r"[#*_`>]+", " ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return (s[: limit - 1] + "…") if len(s) > limit else s


def extract_metric(title: str, body: str) -> str:
    m = METRIC_RE.findall(title)
    if m:
        return " / ".join(m[:2])
    m2 = METRIC_RE.findall(body[:400])
    if m2:
        return " / ".join(m2[:2])
    return ""


def map_ark_arm_status(status: str) -> str:
    s = (status or "").lower()
    if s in ("active", "running", "review"):
        return "running" if s == "active" else "done"
    if s in ("open", "draft"):
        return "queued"
    if s == "blocked":
        return "failed"
    if s == "archived":
        return "discarded"
    return "done"


def map_ark_task_status(status: str) -> str:
    s = (status or "").lower()
    if s == "done":
        return "done"
    if s in ("active", "review"):
        return "in_progress"
    if s == "blocked":
        return "waiting"
    if s == "archived":
        return "cancelled"
    return "todo"


def map_priority(imp: str) -> str:
    s = (imp or "").upper()
    if "P0" in s:
        return "P0"
    if "P2" in s:
        return "P2"
    return "P1"


def load_active_gpu_jobs() -> dict[str, list[str]]:
    """Map task uid prefix (e.g. T-0020) -> running GPU job labels."""
    out: dict[str, list[str]] = {}
    if not ARK_QUEUE_DB.exists():
        return out
    con = sqlite3.connect(f"file:{ARK_QUEUE_DB}?mode=ro", uri=True)
    for status, server, idxs, job in con.execute(
        "SELECT status, server, gpu_indices, job FROM gpu_jobs WHERE status IN ('running', 'queued')"
    ).fetchall():
        m = re.match(r"(T-\d+)", str(job or ""))
        if m:
            out.setdefault(m.group(1), []).append(f"{job} @ {server} GPU{idxs} ({status})")
    con.close()
    return out


def sync_wam_ark(known_hosts: set[str], active_jobs: dict[str, list[str]]) -> tuple[list[dict], list[dict]]:
    db = ARK_ROOT / "wam.ark" / "ark.sqlite3"
    if not db.exists():
        return [], []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    units = {}
    for row in con.execute(
        "SELECT id, uid, type, title, body, status, importance, start_at, updated_at, assignee, meta_json FROM units WHERE archived=0 AND status!='archived' ORDER BY id ASC"
    ).fetchall():
        units[row[0]] = {
            "id": row[0],
            "uid": row[1],
            "type": row[2],
            "title": row[3] or "",
            "body": row[4] or "",
            "status": row[5] or "open",
            "importance": row[6] or "p1",
            "start_at": row[7] or "",
            "updated_at": row[8] or "",
            "assignee": row[9] or "王樵之",
            "meta_json": row[10] or "{}",
        }
    links = con.execute("SELECT source_id, target_id, relation FROM unit_links").fetchall()
    tags_by_uid: dict[int, list[str]] = {}
    for uid, tag in con.execute("SELECT unit_id, tag FROM unit_tags").fetchall():
        tags_by_uid.setdefault(uid, []).append(tag)
    con.close()

    # Group experiments/artifacts/decisions/etc. under their parent task or topic
    parent_of: dict[int, int] = {}
    for src, dst, rel in links:
        if src in units and dst in units:
            if units[dst]["type"] == "task":
                parent_of[src] = dst
            elif src not in parent_of and units[dst]["type"] == "topic":
                parent_of[src] = dst

    # Create studies for tasks that have children (Auto-Research threads!) + domain topics for remaining nodes
    study_buckets: dict[int, list[dict]] = {}
    orphan_nodes: list[dict] = []

    task_children_count: dict[int, int] = {}
    for u in units.values():
        p = parent_of.get(u["id"])
        if p and units[p]["type"] == "task":
            task_children_count[p] = task_children_count.get(p, 0) + 1

    # Named domain topics (exclude generic TP-0001..TP-0004 and umbrella TP-0012)
    domain_topics = [u for u in units.values() if u["type"] == "topic" and u["uid"] not in ("TP-0001", "TP-0002", "TP-0003", "TP-0004", "TP-0012")]
    topic_by_tag: dict[str, int] = {}
    for t in domain_topics:
        try:
            meta = json.loads(t.get("meta_json") or "{}")
            for rt in (((meta.get("subgraph") or {}).get("rule") or {}).get("tags") or []):
                topic_by_tag[rt] = t["id"]
        except Exception:
            pass
        for tag in tags_by_uid.get(t["id"], []):
            if tag.startswith("line:") or tag.startswith("track:"):
                topic_by_tag[tag] = t["id"]

    for u in units.values():
        if u["type"] == "topic":
            continue
        if u["type"] == "task" and task_children_count.get(u["id"], 0) >= 2:
            study_buckets.setdefault(u["id"], [])
            continue
        p = parent_of.get(u["id"])
        if p and p in units and (units[p]["type"] == "task" and task_children_count.get(p, 0) >= 2):
            study_buckets.setdefault(p, []).append(u)
            continue
        # Otherwise assign to domain topic by link or tag
        matched_topic = p if (p and p in units and units[p]["type"] == "topic" and units[p]["uid"] not in ("TP-0001", "TP-0002", "TP-0003", "TP-0004")) else None
        if not matched_topic:
            for tag in tags_by_uid.get(u["id"], []):
                if tag in topic_by_tag:
                    matched_topic = topic_by_tag[tag]
                    break
        if matched_topic:
            study_buckets.setdefault(matched_topic, []).append(u)
        else:
            orphan_nodes.append(u)

    studies: list[dict] = []
    # Sort studies by latest child updated_at DESC so active T-0020 appears at the top!
    def bucket_latest(pid: int) -> str:
        children = study_buckets.get(pid, [])
        dates = [units[pid]["updated_at"]] + [c["updated_at"] for c in children]
        return max(dates) if dates else ""

    for pid in sorted(study_buckets.keys(), key=bucket_latest, reverse=True):
        parent = units[pid]
        children = sorted(study_buckets[pid], key=lambda x: x["updated_at"], reverse=True)
        if not children and parent["type"] == "topic":
            continue
        study_id = f"ark-wam-study-{parent['uid'].lower()}"
        running_jobs = active_jobs.get(parent["uid"], [])

        arms: list[dict] = []
        for c in children:
            host_id = ""
            m_host = HOST_RE.search(c["title"] + " " + c["body"][:400])
            if m_host:
                cand = f"host-{m_host.group(1).lower()}"
                if cand in known_hosts:
                    host_id = cand
            metric = extract_metric(c["title"], c["body"]) or c["type"]
            arms.append({
                "id": f"ark-wam-{c['uid'].lower()}",
                "study_id": study_id,
                "arm_name": f"[{c['uid']}] {compact(c['title'], 90)}",
                "single_change": compact(c["body"], 220),
                "primary_metric": metric[:60],
                "aux_metric": f"{c['type']} · {c['status']} · {c['importance'].upper()}",
                "delta_vs_baseline": c["status"],
                "seeds_done": 1 if c["status"] in ("done", "review") else 0,
                "seeds_total": 1,
                "status": map_ark_arm_status(c["status"]),
                "host_id": host_id,
                "data_source": f"ARK wam.ark · {c['uid']}",
                "owner": "Auto-Research" if c["assignee"] == "local" else c["assignee"],
                "run_date": c["updated_at"][:10],
            })

        latest_summary = compact(children[0]["title"] + " — " + children[0]["body"], 220) if children else compact(parent["body"], 220)
        studies.append({
            "id": study_id,
            "dataset_task": f"[ARK·WAM] {parent['uid']} {compact(parent['title'], 90)}",
            "eval_protocol": f"ARK Studio wam.ark · {len(children)} 个研究节点" + (f" · GPU 运行中: {running_jobs[0]}" if running_jobs else ""),
            "sota_arm": compact(children[0]["title"], 90) if children else parent["uid"],
            "sota_score": extract_metric(children[0]["title"], children[0]["body"]) if children else parent["status"],
            "baseline_arm": f"{parent['type']} · {parent['importance'].upper()}",
            "baseline_score": parent["updated_at"][:10],
            "delta_text": f"{len(children)} 节点",
            "owner": "Auto-Research / 王樵之",
            "takeaways": latest_summary,
            "status": "done" if parent["status"] == "done" else "active",
            "arms": arms,
        })

    if orphan_nodes:
        orphan_nodes.sort(key=lambda x: x["updated_at"], reverse=True)
        study_id = "ark-wam-study-general"
        studies.append({
            "id": study_id,
            "dataset_task": "[ARK·WAM] 其他活跃科研记录与方法论",
            "eval_protocol": f"ARK Studio wam.ark · {len(orphan_nodes)} 个节点",
            "sota_arm": compact(orphan_nodes[0]["title"], 80),
            "sota_score": extract_metric(orphan_nodes[0]["title"], orphan_nodes[0]["body"]) or orphan_nodes[0]["type"],
            "baseline_arm": "wam.ark 综合",
            "baseline_score": orphan_nodes[0]["updated_at"][:10],
            "delta_text": f"{len(orphan_nodes)} 节点",
            "owner": "王樵之",
            "takeaways": compact(orphan_nodes[0]["body"], 200),
            "status": "active",
            "arms": [
                {
                    "id": f"ark-wam-{c['uid'].lower()}",
                    "study_id": study_id,
                    "arm_name": f"[{c['uid']}] {compact(c['title'], 90)}",
                    "single_change": compact(c["body"], 220),
                    "primary_metric": extract_metric(c["title"], c["body"]) or c["type"],
                    "aux_metric": f"{c['type']} · {c['status']}",
                    "delta_vs_baseline": c["status"],
                    "seeds_done": 1 if c["status"] in ("done", "review") else 0,
                    "seeds_total": 1,
                    "status": map_ark_arm_status(c["status"]),
                    "data_source": f"ARK wam.ark · {c['uid']}",
                    "owner": "王樵之",
                    "run_date": c["updated_at"][:10],
                }
                for c in orphan_nodes
            ],
        })

    # Convert active wam.ark tasks into Drover tasks
    tasks: list[dict] = []
    for u in units.values():
        if u["type"] != "task":
            continue
        is_auto = "[Auto-Research]" in u["title"]
        running = active_jobs.get(u["uid"], [])
        next_step = compact(u["body"], 240)
        if running:
            next_step = f"[GPU 运行中: {'; '.join(running)}] " + next_step
        tasks.append({
            "id": f"ark-wam-task-{u['uid'].lower()}",
            "title": f"[ARK·{u['uid']}] {u['title']}",
            "status": map_ark_task_status(u["status"]),
            "priority": map_priority(u["importance"]),
            "ball_owner": "agent" if (is_auto and u["status"] in ("active", "open")) else "me",
            "assignee": "Auto-Research Agent" if is_auto else "王樵之",
            "category": "research",
            "next_step": next_step,
            "due_date": u["start_at"][:10] if u["start_at"] else "",
            "source_type": "ark",
            "source_ref": f"ark:wam:{u['uid']}",
            "source_url": "http://127.0.0.1:18890",
        })

    return studies, tasks


def sync_project_ark() -> tuple[list[dict], list[dict]]:
    db = ARK_ROOT / "project.ark" / "ark.sqlite3"
    if not db.exists():
        return [], []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    units = {}
    for row in con.execute(
        "SELECT id, uid, type, title, body, status, importance, start_at, updated_at, meta_json FROM units WHERE archived=0 ORDER BY id ASC"
    ).fetchall():
        units[row[0]] = {
            "id": row[0],
            "uid": row[1],
            "type": row[2],
            "title": row[3] or "",
            "body": row[4] or "",
            "status": row[5] or "active",
            "importance": row[6] or "p1",
            "start_at": row[7] or "",
            "updated_at": row[8] or "",
            "meta_json": row[9] or "{}",
        }
    tags_by_uid: dict[int, set[str]] = {}
    for uid, tag in con.execute("SELECT unit_id, tag FROM unit_tags").fetchall():
        tags_by_uid.setdefault(uid, set()).add(tag)
    con.close()

    topics = [u for u in units.values() if u["type"] == "topic" and u["uid"] not in ("TP-0001", "TP-0002", "TP-0003", "TP-0004")]
    topic_rules: dict[int, set[str]] = {}
    for t in topics:
        try:
            meta = json.loads(t["meta_json"] or "{}")
            rule_tags = set(((meta.get("subgraph") or {}).get("rule") or {}).get("tags") or [])
        except Exception:
            rule_tags = set()
        topic_rules[t["id"]] = rule_tags

    buckets: dict[int, list[dict]] = {t["id"]: [] for t in topics}
    others: list[dict] = []
    for u in units.values():
        if u["type"] == "topic":
            continue
        utags = tags_by_uid.get(u["id"], set())
        matched = None
        for t in topics:
            if topic_rules[t["id"]] and (utags & topic_rules[t["id"]]):
                matched = t["id"]
                break
        if matched is not None:
            buckets[matched].append(u)
        else:
            others.append(u)

    # Only keep technical industrial research benchmarks in /research; pure commercial/org topics live in /board
    studies: list[dict] = []
    for t in topics:
        if t["uid"] != "TP-0007" and "Benchmark" not in t["title"] and "仿真" not in t["title"]:
            continue
        children = buckets[t["id"]]
        study_id = f"ark-prj-study-{t['uid'].lower()}"
        arms = [
            {
                "id": f"ark-prj-{c['uid'].lower()}",
                "study_id": study_id,
                "arm_name": f"[{c['uid']}] {compact(c['title'], 90)}",
                "single_change": compact(c["body"], 240),
                "primary_metric": c["type"],
                "aux_metric": f"{c['importance'].upper()} · {c['status']}",
                "delta_vs_baseline": c["status"],
                "seeds_done": 1 if c["status"] == "done" else 0,
                "seeds_total": 1,
                "status": map_ark_arm_status(c["status"]),
                "data_source": f"ARK project.ark · {c['uid']}",
                "owner": "工业组 / 王樵之",
                "run_date": c["updated_at"][:10],
            }
            for c in children
        ]
        studies.append({
            "id": study_id,
            "dataset_task": f"[ARK·工业研究] {t['title']}",
            "eval_protocol": f"ARK Studio project.ark · {len(children)} 个工程/Benchmark 节点",
            "sota_arm": compact(children[0]["title"], 80) if children else t["uid"],
            "sota_score": f"{t['importance'].upper()} · {t['status']}",
            "baseline_arm": "工业具身 Benchmark",
            "baseline_score": t["updated_at"][:10],
            "delta_text": f"{len(children)} 节点",
            "owner": "工业组 / 王樵之",
            "takeaways": compact(t["body"], 260),
            "status": "active",
            "arms": arms,
        })

    tasks: list[dict] = []
    for u in units.values():
        if u["type"] not in ("task", "milestone"):
            continue
        tasks.append({
            "id": f"ark-prj-task-{u['uid'].lower()}",
            "title": f"[ARK·工业·{u['uid']}] {u['title']}",
            "status": map_ark_task_status(u["status"]),
            "priority": map_priority(u["importance"]),
            "ball_owner": "me",
            "assignee": "王樵之 / 工业组",
            "category": "internal",
            "next_step": compact(u["body"], 240),
            "due_date": u["start_at"][:10] if u["start_at"] else "",
            "source_type": "ark",
            "source_ref": f"ark:project:{u['uid']}",
            "source_url": "http://127.0.0.1:18890",
        })

    return studies, tasks


def main():
    p = parser(__doc__)
    args = p.parse_args()

    known_hosts: set[str] = set()
    if not args.dry_run:
        try:
            known_hosts = {h["id"] for h in request(args.addr, "hosts")}
        except Exception:
            known_hosts = set()

    active_jobs = load_active_gpu_jobs()
    wam_studies, wam_tasks = sync_wam_ark(known_hosts, active_jobs)
    prj_studies, prj_tasks = sync_project_ark()
    all_studies = wam_studies + prj_studies
    all_tasks = wam_tasks + prj_tasks

    if args.dry_run:
        arms_cnt = sum(len(s["arms"]) for s in all_studies)
        print(f"ark_sync dry-run: studies={len(all_studies)}, arms={arms_cnt}, tasks={len(all_tasks)}")
        return

    synced_studies = 0
    for i in range(0, len(all_studies), 8):
        res = post(args, "ablation/sync", {"studies": all_studies[i : i + 8]})
        if isinstance(res, dict):
            synced_studies += int(res.get("synced", 0))
    task_res = post(args, "board/sync", {"tracks": [], "tasks": all_tasks})
    arms_cnt = sum(len(s["arms"]) for s in all_studies)
    print(f"ark_sync: studies={len(all_studies)}, arms={arms_cnt}, tasks={len(all_tasks)}, synced={synced_studies}, tasks_res={task_res}")


if __name__ == "__main__":
    main()
