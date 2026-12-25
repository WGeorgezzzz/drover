#!/usr/bin/env python3
"""Auto-organize recent ablation/experiment directories & RSI ledger -> Drover /research.

Works in two modes:
1. Windows edge (`--scan-root <workspace_dir>`): scans recent local ablation/auto-research
   folders (e.g. vt-jepa-*, rgbd-intact-ablation-*, *-auto-2026*), extracts structured
   split metrics from result JSONs, writes `status_map.md` under `docs/research_campaigns/`,
   and syncs all studies & arms to Drover `/api/v1/ablation/sync`.
2. Contabo server (default): reads `/opt/drover/research_engine/state.sqlite3` + synced
   `/home/drover/embodied/docs/research_campaigns/*` and syncs everything to Drover `/research`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ_CN = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import parser, post, request  # noqa: E402
from research_engine.organizer import _scan_local_dir, _slugify  # noqa: E402

DIR_MATCH_RE = re.compile(
    r"(ablation|vt-jepa|omniphys|omnireset|auto-2026|explore|peer-bench|full-suite|upgrade|bench|dagger-rl|vlarl|jepa-ttt|gap-evolve|dex-|superufo|vla-posttrain|vla-flow|flow-rl|rgbd|robotwin|tride|photonics|acl2027)",
    re.I,
)
SKIP_DIRS = {
    "drover-v2",
    "info-hub",
    "LabWeft",
    "docs",
    "deliverables",
    "outputs",
    "sites",
    "node_modules",
    ".git",
    "_tools",
    "录音整理",
    "qiaozhiw-site",
    "HomeParty",
    "roboparty_docs_mcp",
    "roboparty_skills",
}


def discover_planned_arms(src_dir: Path) -> list[str]:
    """Extract declared arm names from ops*.py / launch*.sh for freshly launched studies with 0 JSONs yet."""
    found: list[str] = []
    for p in sorted(src_dir.glob("*.py")) + sorted(src_dir.glob("*.sh")):
        if p.stat().st_size > 120_000:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        # Python ARMS = ["...", "..."] or ALL_MODELS = [("arm_name", ...)]
        for m in re.finditer(r'(?:ARMS|ALL_MODELS)\s*=\s*\[([\s\S]{1,3500}?)\]', txt):
            block = m.group(1)
            for q in re.findall(r'["\']([A-Za-z0-9][A-Za-z0-9_.-]{2,48})["\']', block):
                if q.lower() not in ("none", "true", "false", "clean") and q not in found:
                    found.append(q)
                    if len(found) >= 12:
                        return found
        # Shell --exp-name / --arm / --name flags
        for q in re.findall(r'(?:--arm|--exp[_-]name|--run[_-]name)\s+["\']?([A-Za-z0-9][A-Za-z0-9_.-]{2,48})', txt):
            if q not in found:
                found.append(q)
                if len(found) >= 12:
                    return found
        # Shell launch_arm <gpu> <name> / launch_r4 <gpu> <name> helpers
        for q in re.findall(r'^\s*launch_[a-zA-Z0-9_]+\s+\d+\s+([A-Za-z0-9][A-Za-z0-9_.-]{2,48})', txt, re.M):
            if q not in found:
                found.append(q)
                if len(found) >= 12:
                    return found
    return found


def study_from_scan(name: str, scan: dict, run_date: str, src_dir: Path | None = None, is_recent: bool = True, host_id: str | None = None) -> dict | None:
    arms_raw = scan.get("arms") or []
    running_names = list(scan.get("running_arms") or [])
    planned_names = list(scan.get("planned_arms") or [])
    slug = _slugify(name)[:40]
    study_id = f"rsi-{slug}"

    if not arms_raw:
        # Only register zero-JSON active studies if recently modified (within 48h) or actively running
        if not is_recent and not running_names:
            return None
        code_files = (scan.get("train_files") or []) + (scan.get("eval_files") or []) + (scan.get("launch_files") or [])
        planned = []
        for x in running_names + planned_names + (discover_planned_arms(src_dir) if src_dir else []):
            if x and x not in planned:
                planned.append(x)
        if not planned:
            if not code_files:
                return None
            planned = [f"{slug[:24]}_running"]
        running_set = set(running_names)
        arms_payload = []
        for an in planned[:12]:
            is_live = an in running_set or not running_set
            arm_obj = {
                "id": f"{study_id}-{_slugify(an)[:32]}",
                "study_id": study_id,
                "arm_name": an,
                "single_change": f"{'GPU 实跑中' if an in running_set else '已启动/待出评测 JSON'} · {', '.join(code_files[:3]) or name}"[:240],
                "primary_metric": "",
                "aux_metric": "GPU 运行中" if an in running_set else "运行中 / 待评估",
                "delta_vs_baseline": "",
                "seeds_done": 0,
                "seeds_total": 1,
                "status": "running" if is_live else "queued",
                "data_source": f"remote-active:{name}" if host_id else f"local-active:{name}",
                "owner": "自动科研整理",
                "run_date": run_date,
            }
            if host_id:
                arm_obj["host_id"] = host_id
            arms_payload.append(arm_obj)
        live_cnt = sum(1 for a in arms_payload if a["status"] == "running")
        return {
            "id": study_id,
            "dataset_task": name,
            "eval_protocol": f"进行中 · {', '.join((scan.get('eval_files') or code_files)[:3]) or 'live runs'}",
            "sota_arm": planned[0],
            "sota_score": "运行中",
            "baseline_arm": "",
            "baseline_score": "",
            "delta_text": "",
            "owner": "自动科研整理",
            "takeaways": f"新启动实验（{run_date}）· {live_cnt}/{len(arms_payload)} 个 Arm 运行中，出 JSON 后自动填入指标"[:240],
            "status": "active",
            "arms": arms_payload,
        }

    enriched = []
    for a in arms_raw:
        splits = a.get("splits") or {}
        vals = [float(v) for v in splits.values() if isinstance(v, (int, float))]
        avg = round(sum(vals) / len(vals), 2) if vals else None
        split_txt = " · ".join(f"{k}={v:.1f}" for k, v in sorted(splits.items()))
        enriched.append({**a, "avg": avg, "split_txt": split_txt})
    enriched.sort(key=lambda x: (x["avg"] is None, -(x["avg"] or 0.0)))

    best = enriched[0]
    base = next((a for a in enriched if "base" in a["arm_name"].lower() or "v0" in a["arm_name"].lower() or "m0_" in a["arm_name"].lower() or "a0_" in a["arm_name"].lower()), enriched[-1])
    base_score = base["avg"]
    best_score = best["avg"]
    delta_top = f"{best_score - base_score:+.2f}" if (best_score is not None and base_score is not None) else ""

    seen_arm_ids: set[str] = set()
    arms_payload = []
    for a in enriched:
        dlt = f"{a['avg'] - base_score:+.2f}" if (a["avg"] is not None and base_score is not None) else ""
        aid = f"{study_id}-{_slugify(a['arm_name'])[:32]}"
        seen_arm_ids.add(aid)
        arm_obj = {
            "id": aid,
            "study_id": study_id,
            "arm_name": a["arm_name"],
            "single_change": f"自动扫描整理 · {a['split_txt']}"[:240],
            "primary_metric": f"{a['avg']:.2f}" if a["avg"] is not None else "",
            "aux_metric": a["split_txt"][:200],
            "delta_vs_baseline": dlt,
            "seeds_done": max(1, len(a.get("splits") or {})),
            "seeds_total": max(1, len(a.get("splits") or {})),
            "status": "done",
            "data_source": f"remote-ablation:{name}" if host_id else f"local-ablation:{name}",
            "owner": "自动整理",
            "run_date": run_date,
        }
        if host_id:
            arm_obj["host_id"] = host_id
        arms_payload.append(arm_obj)

    for rn in running_names[:8]:
        aid = f"{study_id}-{_slugify(rn)[:32]}"
        if aid in seen_arm_ids:
            continue
        seen_arm_ids.add(aid)
        arm_obj = {
            "id": aid,
            "study_id": study_id,
            "arm_name": rn,
            "single_change": f"GPU 实跑中 · {name}"[:240],
            "primary_metric": "",
            "aux_metric": "GPU 运行中",
            "delta_vs_baseline": "",
            "seeds_done": 0,
            "seeds_total": 1,
            "status": "running",
            "data_source": f"remote-active:{name}" if host_id else f"local-active:{name}",
            "owner": "自动科研整理",
            "run_date": run_date,
        }
        if host_id:
            arm_obj["host_id"] = host_id
        arms_payload.insert(0, arm_obj)

    evals = ", ".join(scan.get("eval_files") or []) or "JSON metrics"
    return {
        "id": study_id,
        "dataset_task": name,
        "eval_protocol": f"自动整理 · {evals}",
        "sota_arm": best["arm_name"],
        "sota_score": f"{best_score:.2f}" if best_score is not None else "",
        "baseline_arm": base["arm_name"],
        "baseline_score": f"{base_score:.2f}" if base_score is not None else "",
        "delta_text": delta_top,
        "owner": "自动科研整理",
        "takeaways": f"共整理 {len(arms_payload)} 个 Arm · 最优 {best['arm_name']} ({best['split_txt']})"[:240],
        "status": "active",
        "arms": arms_payload,
    }


def reviewed_study(campaigns_root: Path | None, study: dict) -> dict:
    """Apply a campaign's opt-in, protocol-specific study summary to the public card."""
    if not campaigns_root:
        return study
    slug = study["id"].removeprefix("rsi-")
    source = campaigns_root / slug / "reviewed_study.json"
    if not source.is_file():
        return study
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    if data["campaign"] != slug:
        raise ValueError(f"Campaign mismatch in {source}")
    if not isinstance(data["rows"], list) or not data["rows"]:
        raise ValueError(f"Missing protocol-specific rows in {source}")
    fields = ("eval_protocol", "sota_arm", "sota_score", "baseline_arm",
              "baseline_score", "delta_text", "takeaways")
    summary = {key: data[key] for key in fields}
    arms = []
    for row in data["rows"]:
        arms.append({
            "id": f"{study['id']}-reviewed-{row['key']}",
            "study_id": study["id"], "arm_name": row["arm_name"],
            "single_change": row["protocol"], "primary_metric": row["primary_metric"],
            "aux_metric": f"{row['protocol']} · {row['denominator']}",
            "delta_vs_baseline": row["delta_vs_baseline"], "status": "done",
            "seeds_done": row["training_seeds"], "seeds_total": row["training_seeds"],
            "data_source": f"campaign:{slug}/{row['source']}", "owner": study["owner"],
            "run_date": data["reviewed_at_beijing"],
        })
    return {**study, **summary, "arms": arms}


def write_status_map(campaigns_root: Path, name: str, study: dict, run_date: str = "") -> None:
    slug = _slugify(name)[:40]
    reviewed = reviewed_study(campaigns_root, study)
    if reviewed is not study:
        run_date = reviewed["arms"][0]["run_date"]
        study = reviewed
    cdir = campaigns_root / slug
    cdir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 自动整理研究地图：{name}",
        f"- 实验时间：{run_date or datetime.now(TZ_CN).strftime('%Y-%m-%d %H:%M')}",
        f"- 评测协议：{study['eval_protocol']}",
        f"- 最优：`{study['sota_arm']}` = **{study['sota_score']}**（基线 `{study['baseline_arm']}` = `{study['baseline_score']}`，Δ `{study['delta_text']}`）",
        "",
        "| Arm | 综合均值 | 各 Split 明细 | 相对基线 Δ |",
        "| :--- | ---: | :--- | ---: |",
    ]
    for a in study["arms"]:
        lines.append(f"| `{a['arm_name']}` | **{a['primary_metric']}** | {a['aux_metric']} | {a['delta_vs_baseline']} |")
    target = cdir / "status_map.md"
    new_text = "\n".join(lines) + "\n"
    if target.is_file():
        try:
            if target.read_text(encoding="utf-8") == new_text:
                return
        except (OSError, UnicodeError):
            pass
    target.write_text(new_text, encoding="utf-8")


def collect_from_workspace(scan_root: Path, campaigns_root: Path | None) -> list[dict]:
    studies: list[dict] = []
    if not scan_root.exists():
        return studies
    for ent in sorted(scan_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not ent.is_dir() or ent.name in SKIP_DIRS or ent.name.startswith("."):
            continue
        if not DIR_MATCH_RE.search(ent.name):
            continue
        try:
            scan = _scan_local_dir(ent)
        except Exception:
            continue
        mtime = ent.stat().st_mtime
        run_date = datetime.fromtimestamp(mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
        is_recent = (datetime.now(tz=TZ_CN).timestamp() - mtime) < 48 * 3600
        st = study_from_scan(ent.name, scan, run_date, src_dir=ent, is_recent=is_recent)
        if st:
            studies.append(st)
            if campaigns_root is not None:
                try:
                    write_status_map(campaigns_root, ent.name, st, run_date=run_date)
                except Exception:
                    pass
    return studies


def collect_from_rsi_db(db_path: Path) -> list[dict]:
    if not db_path.exists():
        return []
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    studies: list[dict] = []
    for c in con.execute("SELECT * FROM campaigns ORDER BY updated_at DESC").fetchall():
        cid = c["campaign_id"]
        sid = f"rsi-{cid}"
        arms = [dict(r) for r in con.execute("SELECT * FROM arms WHERE campaign_id=? ORDER BY round_num, updated_at", (cid,)).fetchall()]
        scored = [a for a in arms if a["primary_metric"] is not None]
        best = max(scored, key=lambda a: a["primary_metric"]) if scored else None
        base_s = c["baseline_score"]
        delta = f"{best['primary_metric'] - float(base_s):+.2f}" if (best and base_s is not None) else ""
        studies.append({
            "id": sid,
            "track_id": c["track_id"] or None,
            "dataset_task": f"[RSI] {c['dataset_task']}",
            "eval_protocol": c["eval_protocol"],
            "sota_arm": best["arm_name"] if best else "",
            "sota_score": f"{best['primary_metric']:.2f}" if best else "",
            "baseline_arm": c["baseline_arm"],
            "baseline_score": f"{float(base_s):.2f}" if base_s is not None else "",
            "delta_text": delta,
            "owner": "RSI Engine",
            "takeaways": f"contract={c['contract_hash']} · arms={len(arms)}",
            "status": c["status"] or "active",
            "arms": [
                {
                    "id": a["arm_id"],
                    "study_id": sid,
                    "parent_arm_id": a["parent_arm_id"] or None,
                    "arm_name": a["arm_name"],
                    "single_change": a["single_change"] or a["hypothesis"],
                    "primary_metric": f"{a['primary_metric']:.2f}" if a["primary_metric"] is not None else "",
                    "aux_metric": a["aux_metric"],
                    "delta_vs_baseline": a["delta_vs_baseline"],
                    "seeds_done": 1 if a["status"] == "done" else 0,
                    "seeds_total": 1,
                    "status": a["status"],
                    "host_id": (f"host-{a['host_id'].lower()}" if a["host_id"] and not str(a["host_id"]).lower().startswith("host-") else (str(a["host_id"]).lower() if a["host_id"] else None)),
                    "data_source": f"rsi:{cid}:r{a['round_num']}",
                    "owner": "RSI Engine",
                    "run_date": a["run_date"],
                }
                for a in arms
            ],
        })
    con.close()
    return studies


def _collect_stage0_campaign_study(cdir: Path) -> dict | None:
    """Synthesize a Drover study for Stage 0 multi-track auto-research dirs (e.g. newton-solver-auto-20261204)."""
    plan_md = cdir / "research_master_plan.md"
    stage0_json = cdir / "stage0_all_tracks.json"
    if not plan_md.exists() and not stage0_json.exists():
        return None
    slug = cdir.name
    title = slug
    goal = ""
    if plan_md.exists():
        txt = plan_md.read_text(encoding="utf-8", errors="ignore")
        for ln in txt.splitlines():
            if ln.startswith("# "):
                title = ln[2:].strip()
            elif "目标：" in ln and not goal:
                goal = re.sub(r"[>*`]", "", ln.split("目标：", 1)[1]).strip()
    mtime_ts = max(
        (p.stat().st_mtime for p in (plan_md, stage0_json) if p.exists()),
        default=cdir.stat().st_mtime,
    )
    run_dt = datetime.fromtimestamp(mtime_ts, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")

    arms: list[dict] = []
    if stage0_json.exists():
        try:
            tracks = json.loads(stage0_json.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(tracks, dict):
                for tid, tinfo in sorted(tracks.items()):
                    if not isinstance(tinfo, dict):
                        continue
                    cn_name = str(tinfo.get("cn_name") or tid)
                    ideation = tinfo.get("ideation") if isinstance(tinfo.get("ideation"), dict) else {}
                    t_arms = ideation.get("arms") if isinstance(ideation.get("arms"), list) else []
                    for ai, a in enumerate(t_arms):
                        if not isinstance(a, dict):
                            continue
                        aname = str(a.get("arm_name") or f"{cn_name}-方案{ai + 1}")
                        short_name = aname.split("：", 1)[0].strip() if "：" in aname else aname[:32]
                        arms.append({
                            "id": f"rsi-{slug}-{_slugify(f'{tid}_{ai+1}')[:32]}",
                            "study_id": f"rsi-{slug}",
                            "arm_name": f"{cn_name} · {short_name}"[:80],
                            "single_change": str(a.get("single_change") or aname)[:240],
                            "primary_metric": "",
                            "aux_metric": f"Stage 0 已立项 · {a.get('proposed_by') or '多模型协同'}"[:200],
                            "delta_vs_baseline": "Stage 0",
                            "seeds_done": 0,
                            "seeds_total": 1,
                            "status": "running",
                            "data_source": f"stage0:{slug}",
                            "owner": "自动科研整理",
                            "run_date": run_dt,
                        })
        except Exception:
            pass
    if not arms:
        arms.append({
            "id": f"rsi-{slug}-stage0",
            "study_id": f"rsi-{slug}",
            "arm_name": "Stage 0 调研与总方案",
            "single_change": (goal or title)[:240],
            "primary_metric": "",
            "aux_metric": "Stage 0 规划中",
            "delta_vs_baseline": "Stage 0",
            "seeds_done": 0,
            "seeds_total": 1,
            "status": "running",
            "data_source": f"stage0:{slug}",
            "owner": "自动科研整理",
            "run_date": run_dt,
        })
    return {
        "id": f"rsi-{slug}",
        "dataset_task": title,
        "eval_protocol": "Stage 0 文献雷达 + 四模型发散收口 -> 4090 正交实跑",
        "sota_arm": arms[0]["arm_name"],
        "sota_score": "运行中",
        "baseline_arm": "内置对照基线",
        "baseline_score": "",
        "delta_text": f"{len(arms)} 候选方案",
        "owner": "自动科研整理",
        "takeaways": (goal or f"Stage 0 已凝练 {len(arms)} 个候选机制臂，准备进入 4090 实跑对比")[:240],
        "status": "active",
        "arms": arms,
    }


def _overlay_drover_auto_summary(cdir: Path, study: dict) -> dict:
    """Overlay live running arms from drover_auto_summary.json (e.g. dex-lodo-20261203) onto the study."""
    as_path = cdir / "drover_auto_summary.json"
    if not as_path.exists():
        return study
    try:
        data = json.loads(as_path.read_text(encoding="utf-8", errors="ignore"))
        if not isinstance(data, dict):
            return study
    except Exception:
        return study
    slug = cdir.name
    run_dt = str(data.get("updated_at_beijing") or "")[:16].replace("T", " ") or datetime.fromtimestamp(as_path.stat().st_mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
    host = str(data.get("host") or "")
    arms = list(study.get("arms") or [])
    seen = {a.get("arm_name") for a in arms}
    for k, v in data.items():
        if not k.startswith("active_runs") or not isinstance(v, dict):
            continue
        for rname, rinfo in v.items():
            if not isinstance(rinfo, dict) or rname in seen:
                continue
            seen.add(rname)
            st = str(rinfo.get("status") or "running").lower()
            src_step = rinfo.get("source_step")
            tgt_step = rinfo.get("target_total_steps")
            aux = f"{host} GPU{rinfo.get('gpu', '?')} · 步数 {src_step}->{tgt_step}" if src_step is not None else f"{host} 运行中"
            arm_obj = {
                "id": f"rsi-{slug}-{_slugify(rname)[:32]}",
                "study_id": study["id"],
                "arm_name": rname,
                "single_change": f"自动科研在跑 · {aux}"[:240],
                "primary_metric": "",
                "aux_metric": aux[:200],
                "delta_vs_baseline": "在跑",
                "seeds_done": 0,
                "seeds_total": 1,
                "status": "running" if st != "done" else "done",
                "data_source": f"auto-summary:{slug}",
                "owner": "自动科研整理",
                "run_date": run_dt,
            }
            arms.insert(0, arm_obj)
    return {**study, "arms": arms}


def _read_campaign_yaml_zh(cdir: Path) -> dict[str, str]:
    """Read display-friendly Chinese metadata (direction_title, title, summary) from campaign.yaml."""
    yp = cdir / "campaign.yaml"
    if not yp.exists():
        return {}
    out: dict[str, str] = {}
    try:
        for ln in yp.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            for key in ("direction_title", "title", "summary", "domain"):
                if key not in out and s.startswith(f"{key}:"):
                    val = s[len(key) + 1 :].strip()
                    if val and val not in (">", "|", ">-", "|-"):
                        val = val.strip("\"'")
                        if val:
                            out[key] = val
    except Exception:
        return {}
    return out


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _collect_yaml_only_campaign_study(cdir: Path) -> dict | None:
    """Register freshly initialized campaigns that already have campaign.yaml before first report lands."""
    ym = _read_campaign_yaml_zh(cdir)
    if not ym:
        return None
    slug = cdir.name
    if slug.startswith(("_", ".")) or slug.lower().startswith("overleaf_"):
        return None
    title = ym.get("direction_title") or ym.get("title") or slug
    summary = ym.get("summary") or ym.get("title") or title
    run_dt = datetime.fromtimestamp((cdir / "campaign.yaml").stat().st_mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
    return {
        "id": f"rsi-{slug}",
        "dataset_task": title[:140],
        "eval_protocol": (ym.get("title") or title)[:140],
        "sota_arm": title[:140],
        "sota_score": "立项推进中",
        "baseline_arm": "待复现基线",
        "baseline_score": "",
        "delta_text": "Stage 0",
        "owner": "自动科研",
        "takeaways": summary[:240],
        "status": "active",
        "arms": [
            {
                "id": f"rsi-{slug}-init",
                "study_id": f"rsi-{slug}",
                "arm_name": title[:80],
                "single_change": summary[:240],
                "primary_metric": "",
                "aux_metric": "立项调研与首轮基线推进中",
                "delta_vs_baseline": "Stage 0",
                "seeds_done": 0,
                "seeds_total": 1,
                "status": "running",
                "data_source": f"campaign:{slug}/campaign.yaml",
                "owner": "自动科研",
                "run_date": run_dt,
            }
        ],
    }


def collect_from_campaigns_dir(campaigns_root: Path) -> list[dict]:
    """Parse synced status_map.md, Stage 0 plans, and drover_auto_summary.json on Contabo."""
    if not campaigns_root.exists():
        return []
    studies: list[dict] = []
    seen_slugs: set[str] = set()
    for sm in sorted(campaigns_root.glob("*/status_map.md")):
        slug = sm.parent.name
        txt = sm.read_text(encoding="utf-8", errors="ignore")
        title = slug
        proto = "自动整理"
        run_dt = ""
        arms = []
        for ln in txt.splitlines():
            if ln.startswith("# 自动整理研究地图："):
                title = ln.split("：", 1)[1].strip()
            elif ln.startswith("- 实验时间："):
                run_dt = ln.split("：", 1)[1].strip()
            elif ln.startswith("- 评测协议："):
                proto = ln.split("：", 1)[1].strip()
            elif ln.startswith("| `") and ln.count("|") >= 5:
                cols = [c.strip() for c in ln.strip().strip("|").split("|")]
                if len(cols) >= 4:
                    aname = cols[0].strip("` ")
                    score = cols[1].replace("*", "").strip()
                    aux = cols[2]
                    dlt = cols[3]
                    if not run_dt:
                        m8 = re.search(r"(202\d)(\d{2})(\d{2})", title + " " + slug)
                        run_dt = f"{m8.group(1)}-{m8.group(2)}-{m8.group(3)}" if m8 else datetime.fromtimestamp(sm.stat().st_mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
                    arms.append({
                        "id": f"rsi-{slug}-{_slugify(aname)[:32]}",
                        "study_id": f"rsi-{slug}",
                        "arm_name": aname,
                        "single_change": f"自动整理 · {aux}"[:240],
                        "primary_metric": "" if score == "-" else score,
                        "aux_metric": aux[:200],
                        "delta_vs_baseline": "" if dlt == "-" else dlt,
                        "seeds_done": 1,
                        "seeds_total": 1,
                        "status": "running" if aux == "运行中 / 待评估" else "done",
                        "data_source": f"campaign:{slug}",
                        "owner": "自动科研整理",
                        "run_date": run_dt,
                    })
        if not arms:
            continue
        seen_slugs.add(slug)
        best = arms[0]
        base = arms[-1]
        ym = _read_campaign_yaml_zh(sm.parent)
        zh_title = ym.get("direction_title") or ym.get("title") or (title if _has_cjk(title) else slug)
        st = {
            "id": f"rsi-{slug}",
            "dataset_task": zh_title[:140],
            "eval_protocol": proto,
            "sota_arm": best["arm_name"],
            "sota_score": best["primary_metric"],
            "baseline_arm": base["arm_name"],
            "baseline_score": base["primary_metric"],
            "delta_text": best["delta_vs_baseline"],
            "owner": "自动科研整理",
            "takeaways": f"共整理 {len(arms)} 个 Arm · 最优 {best['arm_name']} ({best['aux_metric']})"[:240],
            "status": "active",
            "arms": arms,
        }
        studies.append(_overlay_drover_auto_summary(sm.parent, st))

    # Also discover Stage 0 / report-based campaigns without status_map.md yet
    for ent in sorted(campaigns_root.iterdir()):
        if not ent.is_dir() or ent.name.startswith(".") or ent.name in seen_slugs:
            continue
        st0 = _collect_stage0_campaign_study(ent)
        if st0:
            studies.append(st0)
            seen_slugs.add(ent.name)
            continue
        st_rep = _collect_report_campaign_study(ent)
        if st_rep:
            studies.append(st_rep)
            seen_slugs.add(ent.name)
            continue
        st_yaml = _collect_yaml_only_campaign_study(ent)
        if st_yaml:
            studies.append(st_yaml)
            seen_slugs.add(ent.name)
    return studies


def _extract_markdown_table_arms(slug: str, txt: str, report_name: str, run_dt: str, max_arms: int = 16) -> list[dict]:
    """Extract real comparison/ablation rows from markdown tables in campaign/infra/kickoff reports."""
    arms: list[dict] = []
    lines = txt.splitlines()
    i = 0
    seen_names: set[str] = set()
    while i + 2 < len(lines) and len(arms) < max_arms:
        ln = lines[i].strip()
        sep = lines[i + 1].strip()
        if ln.startswith("|") and sep.startswith("|") and re.match(r"^\|[\s:\-|]+\|$", sep):
            headers = [re.sub(r"[*`]+", "", c).strip() for c in ln.strip("|").split("|")]
            h_low = " ".join(headers).lower()
            if len(headers) >= 3 and any(k in h_low for k in ("方法", "方案", "实验", "对照", "基线", "arm", "method", "model", "metric", "成功率", "cmas", "r²", "r^2", "得分", "精度", "耗时", "指标", "赛道", "版本", "场景", "层")):
                j = i + 2
                while j < len(lines) and lines[j].strip().startswith("|") and len(arms) < max_arms:
                    raw_cols = [re.sub(r"\*\*|`", "", c).strip() for c in lines[j].strip().strip("|").split("|")]
                    j += 1
                    if len(raw_cols) < 2 or not raw_cols[0] or raw_cols[0].startswith("---"):
                        continue
                    aname = raw_cols[0][:80]
                    key = aname.lower()
                    if key in seen_names:
                        continue
                    seen_names.add(key)
                    primary = raw_cols[1][:100] if len(raw_cols) > 1 else ""
                    aux_parts = [f"{headers[k]}: {raw_cols[k]}" for k in range(2, min(len(headers), len(raw_cols), 5)) if raw_cols[k] and raw_cols[k] != "-"]
                    aux = " · ".join(aux_parts)[:200]
                    dlt = raw_cols[-1][:90] if len(raw_cols) >= 4 else ""
                    is_running = any(w in (primary + " " + aux + " " + dlt) for w in ("进行中", "运行中", "待跑", "待补", "running"))
                    arms.append({
                        "id": f"rsi-{slug}-t-{_slugify(aname)[:28]}-{len(arms)+1}",
                        "study_id": f"rsi-{slug}",
                        "arm_name": aname,
                        "single_change": f"{headers[0]} · {aux}"[:240] if aux else f"来源 {report_name}",
                        "primary_metric": primary,
                        "aux_metric": aux,
                        "delta_vs_baseline": dlt,
                        "seeds_done": 0 if is_running else 1,
                        "seeds_total": 1,
                        "status": "running" if is_running else "done",
                        "data_source": f"campaign:{slug}/{report_name}",
                        "owner": "自动科研",
                        "run_date": run_dt,
                    })
                i = j
                continue
        i += 1
    return arms


def _load_campaign_card_and_lc(cdir: Path) -> tuple[dict, dict]:
    """Load real-time status_card.json and lifecycle_state.json entry for a campaign."""
    card: dict = {}
    sc_path = cdir / "status_card.json"
    if sc_path.exists():
        try:
            obj = json.loads(sc_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(obj, dict):
                card = obj
        except Exception:
            pass
    lc_entry: dict = {}
    lc_path = cdir.parent / "_idea_portfolio" / "lifecycle_state.json"
    if lc_path.exists():
        try:
            obj = json.loads(lc_path.read_text(encoding="utf-8", errors="ignore"))
            camps = obj.get("campaigns") if isinstance(obj, dict) else None
            if isinstance(camps, dict):
                lc_entry = camps.get(cdir.name) or camps.get(cdir.name.lower()) or {}
        except Exception:
            pass
    return card, lc_entry


def _map_lifecycle_to_study_status(lc_state: str, default: str = "active") -> str:
    st = str(lc_state or "").strip().upper()
    if st in ("COMPLETED", "MERGED"):
        return "done"
    if st == "PAUSED":
        return "paused"
    if st in ("DEMOTED_INFRA", "TERMINATED_FALSIFIED"):
        return "archived"
    if st in ("ACTIVE", "PILOT"):
        return "active"
    return default


def _collect_report_campaign_study(cdir: Path) -> dict | None:
    """Synthesize a study with real markdown experiment rows & fresh status_card progress."""
    candidates = [
        cdir / "campaign_report.md",
        cdir / "infra_report.md",
        cdir / "kickoff_report.md",
        cdir / "handoff.md",
    ]
    report = next((p for p in candidates if p.exists() and p.stat().st_size > 80), None)
    if report is None:
        return None
    slug = cdir.name
    is_eng_infra = (cdir / "infra_contract.yaml").exists() or slug.lower().startswith("any2sim")
    owner_label = "自动工程" if is_eng_infra else "自动科研"
    card, lc_entry = _load_campaign_card_and_lc(cdir)
    lc_state = str(lc_entry.get("state") or card.get("lifecycle_state") or "").strip().upper()
    study_status = _map_lifecycle_to_study_status(lc_state, default="active")
    live_reason = str(lc_entry.get("reason_zh") or card.get("lifecycle_reason_zh") or card.get("summary_zh") or "").strip()
    latest_heading = str(card.get("latest_section_heading") or "").strip()
    card_upd = str(lc_entry.get("updated_at_cst") or card.get("updated_at_cst") or "").replace(" CST", "").strip()

    txt = report.read_text(encoding="utf-8", errors="ignore")
    title = slug
    summary_line = ""
    for ln in txt.splitlines():
        s = ln.strip()
        if s.startswith("# ") and title == slug:
            title = s[2:].strip()[:140]
        elif not summary_line and s and not s.startswith(("#", "---", "```", "|", "!")):
            cleaned = re.sub(r"[>*`]+", "", s).strip()
            if len(cleaned) >= 12:
                summary_line = cleaned[:220]
    mtime_ts = max(
        (p.stat().st_mtime for p in (*candidates, cdir / "campaign.yaml", cdir / "infra_contract.yaml", cdir / "status_card.json") if p.exists()),
        default=cdir.stat().st_mtime,
    )
    run_dt = card_upd[:16] if re.match(r"^\d{4}-\d{2}-\d{2}", card_upd) else datetime.fromtimestamp(mtime_ts, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
    arms = _extract_markdown_table_arms(slug, txt, report.name, run_dt)
    for a in arms:
        a["owner"] = owner_label
    if not arms:
        arms = [
            {
                "id": f"rsi-{slug}-active",
                "study_id": f"rsi-{slug}",
                "arm_name": (latest_heading or title)[:80],
                "single_change": (live_reason or summary_line or f"来源 {report.name}")[:240],
                "primary_metric": lc_state if lc_state else "",
                "aux_metric": (live_reason[:180] if live_reason else ("已结题" if study_status == "done" else "自动推进中")),
                "delta_vs_baseline": lc_state or "",
                "seeds_done": 1 if study_status != "active" else 0,
                "seeds_total": 1,
                "status": "done" if study_status != "active" else "running",
                "data_source": f"campaign:{slug}/{report.name}",
                "owner": owner_label,
                "run_date": run_dt,
            }
        ]
    best = next((a for a in arms if any(k in a["arm_name"] for k in ("Ours", "本文", "最优", "冠军"))), arms[-1])
    ym = _read_campaign_yaml_zh(cdir)
    zh_name = ym.get("direction_title") or ym.get("title") or (title if _has_cjk(title) else slug)
    fresh_takeaway = live_reason or ym.get("summary") or summary_line or title
    sota_score = best["primary_metric"] or (lc_state or ("已结题" if study_status == "done" else "推进中"))
    return {
        "id": f"rsi-{slug}",
        "dataset_task": zh_name[:140],
        "eval_protocol": (ym.get("title") or title)[:140],
        "sota_arm": best["arm_name"][:140],
        "sota_score": sota_score[:120],
        "baseline_arm": arms[0]["arm_name"][:120],
        "baseline_score": arms[0]["primary_metric"][:80],
        "delta_text": (best["delta_vs_baseline"] or lc_state or report.name)[:100],
        "owner": owner_label,
        "takeaways": fresh_takeaway[:240],
        "status": study_status,
        "arms": arms,
    }


def _discover_wam_ssh_hosts(ssh_config: Path) -> list[str]:
    """Parse ~/.ssh/config and return all WAM-allowed SSH host aliases (5090-12..15, 5090D-1..6 & 4090; never H200-* / H20-* / non-1..6 5090D / 5090-16..19 / Pro6000D-*)."""
    import shlex
    from research_engine.gpu_allocator import assert_host_allowed  # noqa: E402

    allow_re = re.compile(r"^(?:4090-(?:48-)?[0-9]+|5090-(?:12|13|14|15)|5090D-[1-6])$", re.I)
    deny_re = re.compile(r"(?:^|[^a-z0-9])(?:5090D-(?![1-6](?:$|[^a-z0-9]))[a-z0-9-]+|5090-(?:16|17|18|19)|H200-[a-z0-9-]+|H20-(?:96-)?[a-z0-9-]+|Pro6000D-[a-z0-9-]+)(?:$|[^a-z0-9])", re.I)
    if not ssh_config.exists():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for line in ssh_config.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        try:
            words = shlex.split(line, comments=True, posix=False)
        except Exception:
            continue
        if words and words[0].lower() == "host":
            for v in words[1:]:
                if allow_re.fullmatch(v) and not deny_re.search(v):
                    key = v.lower()
                    if key in seen:
                        continue
                    try:
                        assert_host_allowed(v)
                    except Exception:
                        continue
                    seen.add(key)
                    found.append(v)
    return found


def _scan_one_remote_host(host: str, base_paths: list[str], max_dirs: int = 12, ssh_config: Path | None = None) -> tuple[list[dict], list[dict]]:
    """Fast bounded read-only SSH scan of one WAM host across one or more roots (single SSH call, <4s)."""
    host = host.strip()
    roots = [p.strip() for p in base_paths if p and p.strip()]
    if not host or not roots:
        return [], []
    from research_engine.gpu_allocator import assert_host_allowed  # noqa: E402

    assert_host_allowed(host)
    remote_py = (
        "import json, os, pathlib, re, subprocess, time\n"
        f"roots = {roots!r}\n"
        "SKIP_SUB = {'data','checkpoints','ckpt','wandb','.git','__pycache__','videos','frames','logs','cache'}\n"
        "MKEYS = ('success_rate','mean_success','avg_success','sr','primary_metric','accuracy','score','return_mean','r2','heldout_success','mean_return')\n"
        "def ext(o):\n"
        "  if isinstance(o, dict):\n"
        "    for k in MKEYS:\n"
        "      if k in o and isinstance(o[k], (int, float)):\n"
        "        v = float(o[k])\n"
        "        if k in ('success_rate','mean_success','avg_success','sr','accuracy','heldout_success') and 0 <= v <= 1: v *= 100.0\n"
        "        return k, round(v, 3)\n"
        "    for vv in o.values():\n"
        "      if isinstance(vv, dict):\n"
        "        mk, mv = ext(vv)\n"
        "        if mv is not None: return mk, mv\n"
        "  return '', None\n"
        "pid_gpu = {}\n"
        "try:\n"
        "  gmap = {}\n"
        "  gr = subprocess.run(['nvidia-smi','--query-gpu=index,uuid','--format=csv,noheader'], capture_output=True, text=True, timeout=3)\n"
        "  for ln in gr.stdout.splitlines():\n"
        "    cs = [c.strip() for c in ln.split(',')]\n"
        "    if len(cs) >= 2: gmap[cs[1]] = cs[0]\n"
        "  ar = subprocess.run(['nvidia-smi','--query-compute-apps=pid,gpu_uuid','--format=csv,noheader'], capture_output=True, text=True, timeout=3)\n"
        "  for ln in ar.stdout.splitlines():\n"
        "    cs = [c.strip() for c in ln.split(',')]\n"
        "    if len(cs) >= 2 and cs[1] in gmap: pid_gpu[cs[0]] = gmap[cs[1]]\n"
        "except Exception: pass\n"
        "ps_lines = []\n"
        "try:\n"
        "  pr = subprocess.run(['ps','-u',os.environ.get('USER','wqz'),'-o','pid=,etimes=,args='], capture_output=True, text=True, timeout=3)\n"
        "  ps_lines = [ln.strip() for ln in pr.stdout.splitlines() if ln.strip()]\n"
        "except Exception: pass\n"
        "live_jobs = []\n"
        "live_by_dir = {}\n"
        "for ln in ps_lines:\n"
        "  parts = ln.split(None, 2)\n"
        "  if len(parts) < 3: continue\n"
        "  pid, et, cmd = parts\n"
        "  lowc = cmd.lower()\n"
        "  argv0 = os.path.basename((cmd.split(None, 1)[0] if cmd.strip() else '')).lower()\n"
        "  if argv0 in ('ls','find','head','tail','cat','stat','wc','du','df','cp','mv','rm','tar','rsync','scp','ssh','ps','rg','sed','awk','readlink','realpath','grep','tmux'):\n"
        "    continue\n"
        "  if not any(k in lowc for k in ('python','train_','eval_','dexsolve','rgbd','tride','run_arm')):\n"
        "    continue\n"
        "  if any(b in lowc for b in ('grep','telemetry','observer154x','openagents','labweft','http.server','archive_receiver','webui.py','compile_worker','sshd','apport')):\n"
        "    continue\n"
        "  m_sub = re.search(r'/(?:mnt/nas-h/wqz|data/(?:rhg-)?wqz)/intact-releases/([A-Za-z0-9_.-]+)', cmd)\n"
        "  m_dir = m_sub or re.search(r'/(?:mnt/nas-h/wqz|data/(?:rhg-)?wqz)/([A-Za-z0-9_.-]+)', cmd)\n"
        "  dname = m_dir.group(1) if m_dir else ''\n"
        "  m_out = re.search(r'(?:--output|--out)\\s+[^\\s]*/runs/([A-Za-z0-9_.-]+)', cmd)\n"
        "  m_arm = re.search(r'--arm\\s+([A-Za-z0-9_.-]+)', cmd)\n"
        "  m_task = re.search(r'--task\\s+([A-Za-z0-9_.-]+)', cmd)\n"
        "  m_sh = re.search(r'/runs/([A-Za-z0-9_.-]+)/run_arm\\.sh', cmd)\n"
        "  arm_lbl = (m_out and m_out.group(1)) or (m_arm and m_arm.group(1)) or (m_sh and m_sh.group(1)) or (m_task and ('eval_' + m_task.group(1))) or ''\n"
        "  if dname and arm_lbl:\n"
        "    live_by_dir.setdefault(dname, []).append(arm_lbl)\n"
        "  if not (dname or arm_lbl): continue\n"
        "  if 'bash ' in lowc[:8]: continue\n"
        "  gpu_i = pid_gpu.get(pid, '')\n"
        "  if not gpu_i:\n"
        "    try:\n"
        "      envb = pathlib.Path(f'/proc/{pid}/environ').read_bytes().decode('utf-8', 'ignore')\n"
        "      m_cvd = re.search(r'(?:^|\\x00)CUDA_VISIBLE_DEVICES=([0-9,]+)', envb)\n"
        "      if m_cvd: gpu_i = m_cvd.group(1)\n"
        "    except Exception: pass\n"
        "  if not gpu_i:\n"
        "    m_gpu = re.search(r'--device\\s+cuda:(\\d+)', cmd)\n"
        "    if m_gpu: gpu_i = m_gpu.group(1)\n"
        "  job_title = f'{dname} · {arm_lbl}' if (dname and arm_lbl) else (dname or arm_lbl or cmd[:80])\n"
        "  live_jobs.append({'pid': pid, 'etimes': int(et) if et.isdigit() else 0, 'gpu': gpu_i, 'dir': dname, 'arm': arm_lbl, 'job': job_title[:120]})\n"
        "out = []\n"
        "seen_d = set()\n"
        "for bp in roots:\n"
        "  base = pathlib.Path(bp)\n"
        "  if not base.is_dir(): continue\n"
        "  dirs = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)[:%d]\n" % max_dirs
        + "  for d in dirs:\n"
        "    if d.name in seen_d: continue\n"
        "    seen_d.add(d.name)\n"
        "    arms, evals, trains, launches = {}, [], [], []\n"
        "    latest_mt = d.stat().st_mtime\n"
        "    planned = []\n"
        "    runs_dir = d / 'runs'\n"
        "    if runs_dir.is_dir():\n"
        "      for rd in sorted(runs_dir.iterdir()):\n"
        "        if rd.is_dir() and not rd.name.startswith('.'):\n"
        "          planned.append(rd.name)\n"
        "          try: latest_mt = max(latest_mt, rd.stat().st_mtime)\n"
        "          except Exception: pass\n"
        "    for root, subdirs, files in os.walk(d):\n"
        "      depth = len(pathlib.Path(root).relative_to(d).parts)\n"
        "      subdirs[:] = [s for s in subdirs if s not in SKIP_SUB and not s.startswith('.') and not s.startswith('cache_')] if depth < 2 else []\n"
        "      for fn in files:\n"
        "        p = pathlib.Path(root) / fn\n"
        "        low = fn.lower()\n"
        "        if fn.endswith('.sh'):\n"
        "          launches.append(fn)\n"
        "          try:\n"
        "            if p.stat().st_size < 120000:\n"
        "              stxt = p.read_text(encoding='utf-8', errors='ignore')\n"
        "              for q in re.findall(r'^\\s*launch_[a-zA-Z0-9_]+\\s+\\d+\\s+([A-Za-z0-9][A-Za-z0-9_.-]{2,48})', stxt, re.M):\n"
        "                if q not in planned: planned.append(q)\n"
        "          except Exception: pass\n"
        "        elif fn.endswith('.py'):\n"
        "          if 'eval' in low: evals.append(fn)\n"
        "          elif any(w in low for w in ('train','model','jepa','policy','superufo','td3')):\n"
        "            trains.append(fn)\n"
        "        elif fn.endswith('.json') and p.stat().st_size < 1200000:\n"
        "          try:\n"
        "            latest_mt = max(latest_mt, p.stat().st_mtime)\n"
        "            data = json.loads(p.read_text(encoding='utf-8', errors='ignore'))\n"
        "          except Exception: continue\n"
        "          if isinstance(data, dict) and isinstance(data.get('arms'), dict) and data['arms']:\n"
        "            for an, av in data['arms'].items():\n"
        "              mk, mv = ext(av)\n"
        "              if mv is None: continue\n"
        "              e = arms.setdefault(str(an), {'arm_name': str(an), 'splits': {}, 'files': [], 'metric_key': mk})\n"
        "              e['splits'][p.stem] = mv; e['files'].append(fn)\n"
        "            continue\n"
        "          mk, mv = ext(data)\n"
        "          if mv is None: continue\n"
        "          stem = p.stem\n"
        "          if stem in ('config','provenance','supports','grasp_frames','retarget','grasp_seeds','object_grasp_base','constant_grasp'): continue\n"
        "          m = re.search(r'_(ood_[a-z0-9_]+|clean|val|test|heldout|summary)$', stem.lower())\n"
        "          sp, base_arm = (m.group(1), stem[:-(len(m.group(1))+1)]) if m else ('default', stem)\n"
        "          if sp == 'summary': sp = 'overall'\n"
        "          e = arms.setdefault(base_arm, {'arm_name': base_arm, 'splits': {}, 'files': [], 'metric_key': mk})\n"
        "          e['splits'][sp] = mv; e['files'].append(fn)\n"
        "    running_arms = list(dict.fromkeys(live_by_dir.get(d.name, [])))\n"
        "    if running_arms:\n"
        "      latest_mt = max(latest_mt, time.time())\n"
        "    out.append({'name': d.name, 'mtime': latest_mt, 'eval_files': evals[:5], 'train_files': trains[:5], 'launch_files': launches[:5], 'planned_arms': planned[:12], 'running_arms': running_arms[:12], 'arms': list(arms.values())})\n"
        "print(json.dumps({'dirs': out, 'live_jobs': live_jobs[:20]}, ensure_ascii=False))\n"
    )
    import shlex
    ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=accept-new"]
    if ssh_config and ssh_config.exists():
        ssh_cmd.extend(["-F", str(ssh_config)])
    ssh_cmd.extend([host, f"python3 -c {shlex.quote(remote_py)}"])
    try:
        p = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=14)
    except Exception:
        return [], []
    if p.returncode != 0 or not p.stdout.strip():
        return [], []
    try:
        payload = json.loads(p.stdout)
    except Exception:
        return [], []

    studies: list[dict] = []
    now_dt = datetime.now(tz=TZ_CN)
    now_ts = now_dt.timestamp()
    host_id = f"host-{host.lower()}"
    for item in payload.get("dirs") or []:
        name = item["name"]
        if name in SKIP_DIRS or not DIR_MATCH_RE.search(name):
            continue
        mtime = float(item.get("mtime") or now_ts)
        run_date = datetime.fromtimestamp(mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
        is_recent = (now_ts - mtime) < 48 * 3600
        st = study_from_scan(name, item, run_date, is_recent=is_recent, host_id=host_id)
        if st:
            studies.append(st)

    live_jobs_out: list[dict] = []
    seen_jobs: set[str] = set()
    for j in payload.get("live_jobs") or []:
        key = f"{host}:{j.get('job','')}:{j.get('gpu','')}"
        if key in seen_jobs:
            continue
        seen_jobs.add(key)
        started_ts = now_ts - float(j.get("etimes") or 0)
        live_jobs_out.append({
            "id": f"live-{host.lower()}-{j.get('pid','0')}",
            "status": "running",
            "server": host,
            "gpu_indices": str(j.get("gpu") or ""),
            "job": str(j.get("job") or ""),
            "session": str(j.get("dir") or ""),
            "started_at": datetime.fromtimestamp(started_ts, tz=TZ_CN).isoformat(),
            "updated_at": now_dt.isoformat(),
        })
    return studies, live_jobs_out


def collect_from_remote_nas(remote_specs: str, max_dirs: int = 12, all_wam_hosts: bool = False, ssh_config: Path | None = None) -> tuple[list[dict], list[dict]]:
    """Scan all WAM-allowed SSH hosts and/or explicit comma-separated HOST:/path specs in parallel."""
    by_host: dict[str, list[str]] = {}
    for s in str(remote_specs or "").split(","):
        s = s.strip()
        if s and ":" in s:
            h, bp = s.split(":", 1)
            by_host.setdefault(h.strip(), []).append(bp.strip())

    if all_wam_hosts:
        cfg = ssh_config or (Path.home() / ".ssh" / "config")
        for h in _discover_wam_ssh_hosts(cfg):
            paths = by_host.setdefault(h, [])
            for pth in ("/data/wqz", "/data/rhg-wqz"):
                if pth not in paths:
                    paths.append(pth)
            if h.upper() == "H200-1" and "/mnt/nas-h/wqz" not in paths:
                paths.insert(0, "/mnt/nas-h/wqz")

    if not by_host:
        return [], []
    all_studies: list[dict] = []
    all_jobs: list[dict] = []
    items = list(by_host.items())
    with ThreadPoolExecutor(max_workers=min(16, len(items))) as ex:
        for sts, jobs in ex.map(lambda kv: _scan_one_remote_host(kv[0], kv[1], max_dirs=max_dirs, ssh_config=ssh_config), items):
            all_studies.extend(sts)
            all_jobs.extend(jobs)
    return all_studies, all_jobs


def _study_max_date(st: dict) -> str:
    return max((str(a.get("run_date") or "") for a in (st.get("arms") or [])), default="")


def _study_running_count(st: dict) -> int:
    return sum(1 for a in (st.get("arms") or []) if a.get("status") == "running")


def _merge_study(prev: dict | None, cand: dict) -> dict:
    if prev is None:
        return cand
    p_arms = prev.get("arms") or []
    c_arms = cand.get("arms") or []
    p_done = sum(1 for a in p_arms if a.get("primary_metric"))
    c_done = sum(1 for a in c_arms if a.get("primary_metric"))
    p_run = _study_running_count(prev)
    c_run = _study_running_count(cand)
    p_dt = _study_max_date(prev)
    c_dt = _study_max_date(cand)

    # Prefer the richer completed set, or if both have 0 completed arms, prefer more planned/running arms or fresher timestamp
    if c_done > p_done:
        winner, other = cand, prev
    elif p_done > c_done:
        winner, other = prev, cand
    elif c_run > p_run or len(c_arms) > len(p_arms) or c_dt > p_dt:
        winner, other = cand, prev
    else:
        winner, other = prev, cand

    # Overlay any live running arms & fresher timestamp from the other source onto winner
    w_ids = {a.get("id") for a in (winner.get("arms") or [])}
    merged_arms = list(winner.get("arms") or [])
    for a in other.get("arms") or []:
        if a.get("status") == "running" and a.get("id") not in w_ids:
            merged_arms.insert(0, a)
            w_ids.add(a.get("id"))
    if _study_max_date(other) > _study_max_date(winner) and merged_arms:
        freshest = _study_max_date(other)
        if not merged_arms[0].get("run_date") or freshest > str(merged_arms[0].get("run_date")):
            merged_arms[0] = {**merged_arms[0], "run_date": freshest}
    return {**winner, "arms": merged_arms}


def main() -> None:
    p = parser(__doc__)
    p.add_argument("--scan-root", type=Path, default=None, help="Scan local workspace ablation directories")
    p.add_argument("--remote-nas", default=os.environ.get("DROVER_REMOTE_NAS", ""), help="Comma-separated HOST:/path roots to scan in parallel")
    p.add_argument("--all-wam-hosts", action="store_true", help="Scan all WAM-allowed SSH hosts in --ssh-config in parallel")
    p.add_argument("--ssh-config", type=Path, default=Path.home() / ".ssh" / "config", help="SSH config path for --all-wam-hosts")
    p.add_argument("--campaigns-dir", type=Path, default=Path(os.environ.get("DROVER_CAMPAIGNS_DIR", "/home/drover/embodied/docs/research_campaigns")))
    p.add_argument("--rsi-db", type=Path, default=Path(os.environ.get("DROVER_RSI_STATE_DB", "/opt/drover/research_engine/state.sqlite3")))
    p.add_argument("--live-jobs-out", type=Path, default=Path(os.environ.get("DROVER_LIVE_GPU_JOBS_FILE", "/opt/drover/live_gpu_jobs.json")))
    args = p.parse_args()

    by_id: dict[str, dict] = {}
    live_jobs: list[dict] = []
    if args.scan_root:
        for st in collect_from_workspace(args.scan_root, args.campaigns_dir):
            by_id[st["id"]] = _merge_study(by_id.get(st["id"]), st)
    else:
        for st in collect_from_campaigns_dir(args.campaigns_dir):
            by_id[st["id"]] = _merge_study(by_id.get(st["id"]), st)
        if args.remote_nas or args.all_wam_hosts:
            rem_studies, rem_jobs = collect_from_remote_nas(
                args.remote_nas,
                all_wam_hosts=args.all_wam_hosts,
                ssh_config=args.ssh_config,
            )
            live_jobs.extend(rem_jobs)
            for st in rem_studies:
                prev = by_id.get(st["id"])
                merged = _merge_study(prev, st)
                by_id[st["id"]] = merged
                # Write back richer/fresher remote status_map.md so evolution maps auto-iterate as 4090 runs progress
                if not args.dry_run and args.campaigns_dir:
                    prev_done = sum(1 for a in (prev.get("arms") or []) if a.get("primary_metric")) if prev else 0
                    rem_done = sum(1 for a in (st.get("arms") or []) if a.get("primary_metric"))
                    prev_dt = _study_max_date(prev) if prev else ""
                    rem_dt = _study_max_date(st)
                    if rem_done > prev_done or (rem_done > 0 and rem_dt > prev_dt) or (prev is None and len(st.get("arms") or []) > 0):
                        try:
                            write_status_map(args.campaigns_dir, st["dataset_task"], merged, run_date=rem_dt)
                        except Exception:
                            pass
        for st in collect_from_rsi_db(args.rsi_db):
            by_id[st["id"]] = _merge_study(by_id.get(st["id"]), st)

    # Incrementally auto-generate / refresh pure-Chinese evolution maps for all campaigns
    maps_stat = {"updated": 0, "unchanged": 0, "total_maps": 0}
    if not args.dry_run and args.campaigns_dir:
        try:
            from research_engine.labweft_bridge import sync_all_campaign_evolution_maps  # noqa: E402

            maps_stat = sync_all_campaign_evolution_maps(args.campaigns_dir, rsi_db=args.rsi_db)
        except Exception as exc:
            print(f"research_sync: evolution_map sync warning: {exc}", file=sys.stderr)

    if not args.dry_run and not args.scan_root and args.live_jobs_out:
        try:
            args.live_jobs_out.parent.mkdir(parents=True, exist_ok=True)
            args.live_jobs_out.write_text(
                json.dumps({"captured_at": datetime.now(tz=TZ_CN).isoformat(), "jobs": live_jobs}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    studies = []
    for study in by_id.values():
        try:
            studies.append(reviewed_study(args.campaigns_dir, study))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"research_sync: skipped malformed reviewed summary for {study['id']}: {exc}", file=sys.stderr)
    total_arms = sum(len(s.get("arms") or []) for s in studies)
    if args.dry_run:
        print(f"research_sync dry-run: studies={len(studies)}, arms={total_arms}, live_jobs={len(live_jobs)}")
        for s in sorted(studies, key=_study_max_date, reverse=True)[:15]:
            print(f"  - {_study_max_date(s):16} {s['dataset_task']} ({len(s['arms'])} arms, best={s['sota_arm']} {s['sota_score']})")
        for j in live_jobs[:10]:
            print(f"  * LIVE {j['server']} GPU{j['gpu_indices']} {j['job']}")
        return

    if not studies:
        print("research_sync: 0 studies discovered")
        return

    # Sanitize foreign keys (host_id / parent_arm_id / track_id) and deduplicate arm IDs before posting
    known_hosts: set[str] | None = None
    known_tracks: set[str] | None = None
    try:
        known_hosts = {h["id"] for h in request(args.addr, "hosts") if isinstance(h, dict) and h.get("id")}
    except Exception:
        known_hosts = None
    try:
        known_tracks = {t["id"] for t in request(args.addr, "tracks") if isinstance(t, dict) and t.get("id")}
    except Exception:
        known_tracks = None

    for st in studies:
        if args.campaigns_dir:
            slug_key = str(st.get("id") or "").removeprefix("rsi-")
            if slug_key:
                ym = _read_campaign_yaml_zh(args.campaigns_dir / slug_key)
                zh_pref = ym.get("direction_title") or ym.get("title")
                if zh_pref and _has_cjk(zh_pref):
                    st["dataset_task"] = zh_pref[:140]
        if known_tracks is not None and st.get("track_id") and st["track_id"] not in known_tracks:
            st["track_id"] = None
        arms_in = st.get("arms") or []
        deduped: list[dict] = []
        seen_aids: set[str] = set()
        for a in arms_in:
            aid = str(a.get("id") or "").strip()
            if not aid:
                continue
            if aid in seen_aids:
                # Disambiguate truncated slug collisions deterministically
                suffix = 2
                while f"{aid}-{suffix}" in seen_aids:
                    suffix += 1
                aid = f"{aid}-{suffix}"
                a = {**a, "id": aid}
            seen_aids.add(aid)
            hid = a.get("host_id")
            if hid:
                norm_hid = str(hid).strip().lower()
                if not norm_hid.startswith("host-"):
                    norm_hid = f"host-{norm_hid}"
                if known_hosts is not None and norm_hid not in known_hosts:
                    a = {**a, "host_id": None}
                else:
                    a = {**a, "host_id": norm_hid}
            else:
                a = {**a, "host_id": None}
            deduped.append(a)
        valid_ids = {a["id"] for a in deduped}
        for a in deduped:
            pid = a.get("parent_arm_id")
            if pid and pid not in valid_ids:
                a["parent_arm_id"] = None
        st["arms"] = deduped

    for i in range(0, len(studies), 5):
        post(args, "ablation/sync", {"studies": studies[i : i + 5]})
    print(
        f"research_sync: synced studies={len(studies)}, arms={total_arms}, live_jobs={len(live_jobs)}, "
        f"maps_updated={maps_stat.get('updated', 0)}, maps_total={maps_stat.get('total_maps', 0)}"
    )


if __name__ == "__main__":
    main()
