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
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ_CN = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import parser, post  # noqa: E402
from research_engine.organizer import _scan_local_dir, _slugify  # noqa: E402

DIR_MATCH_RE = re.compile(
    r"(ablation|vt-jepa|auto-2026|explore|peer-bench|full-suite|upgrade|bench|dagger-rl|vlarl|jepa-ttt|gap-evolve|dex-|superufo|vla-posttrain)",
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
    return found


def study_from_scan(name: str, scan: dict, run_date: str, src_dir: Path | None = None, is_recent: bool = True) -> dict | None:
    arms_raw = scan.get("arms") or []
    slug = _slugify(name)[:40]
    study_id = f"rsi-{slug}"

    if not arms_raw:
        # Only register zero-JSON active studies if recently modified (within 48h), avoiding stale code-only folders
        if not is_recent:
            return None
        code_files = (scan.get("train_files") or []) + (scan.get("eval_files") or []) + (scan.get("launch_files") or [])
        if not code_files:
            return None
        planned = discover_planned_arms(src_dir) if src_dir else []
        if not planned:
            planned = [f"{slug[:24]}_running"]
        arms_payload = [
            {
                "id": f"{study_id}-{_slugify(an)[:32]}",
                "study_id": study_id,
                "arm_name": an,
                "single_change": f"已启动/待出评测 JSON · {', '.join(code_files[:3])}"[:240],
                "primary_metric": "",
                "aux_metric": "运行中 / 待评估",
                "delta_vs_baseline": "",
                "seeds_done": 0,
                "seeds_total": 1,
                "status": "running",
                "data_source": f"local-active:{name}",
                "owner": "自动科研整理",
                "run_date": run_date,
            }
            for an in planned[:10]
        ]
        return {
            "id": study_id,
            "dataset_task": name,
            "eval_protocol": f"进行中 · {', '.join((scan.get('eval_files') or code_files)[:3])}",
            "sota_arm": planned[0],
            "sota_score": "运行中",
            "baseline_arm": "",
            "baseline_score": "",
            "delta_text": "",
            "owner": "自动科研整理",
            "takeaways": f"新启动实验（{run_date}）· 识别到 {len(arms_payload)} 个待测/运行中 Arm，出 JSON 后自动填入指标"[:240],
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

    arms_payload = []
    for a in enriched:
        dlt = f"{a['avg'] - base_score:+.2f}" if (a["avg"] is not None and base_score is not None) else ""
        arms_payload.append({
            "id": f"{study_id}-{_slugify(a['arm_name'])[:32]}",
            "study_id": study_id,
            "arm_name": a["arm_name"],
            "single_change": f"自动扫描整理 · {a['split_txt']}"[:240],
            "primary_metric": f"{a['avg']:.2f}" if a["avg"] is not None else "",
            "aux_metric": a["split_txt"][:200],
            "delta_vs_baseline": dlt,
            "seeds_done": max(1, len(a.get("splits") or {})),
            "seeds_total": max(1, len(a.get("splits") or {})),
            "status": "done",
            "data_source": f"local-ablation:{name}",
            "owner": "自动整理",
            "run_date": run_date,
        })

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


def write_status_map(campaigns_root: Path, name: str, study: dict, run_date: str = "") -> None:
    slug = _slugify(name)[:40]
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
    (cdir / "status_map.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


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
                    "host_id": a["host_id"] or None,
                    "data_source": f"rsi:{cid}:r{a['round_num']}",
                    "owner": "RSI Engine",
                    "run_date": a["run_date"],
                }
                for a in arms
            ],
        })
    con.close()
    return studies


def collect_from_campaigns_dir(campaigns_root: Path) -> list[dict]:
    """Parse synced status_map.md files on Contabo so clicking refresh on Contabo also re-syncs them."""
    if not campaigns_root.exists():
        return []
    studies: list[dict] = []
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
        best = arms[0]
        base = arms[-1]
        studies.append({
            "id": f"rsi-{slug}",
            "dataset_task": title,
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
        })
    return studies


def collect_from_remote_nas(remote_spec: str, max_dirs: int = 8) -> list[dict]:
    """Fast bounded read-only SSH scan of recent experiment dirs on shared WAM NAS (single SSH call, <4s)."""
    if not remote_spec or ":" not in remote_spec:
        return []
    host, base_path = remote_spec.split(":", 1)
    from research_engine.gpu_allocator import assert_host_allowed  # noqa: E402

    assert_host_allowed(host)
    remote_py = (
        "import json, os, pathlib, re, time\n"
        f"base = pathlib.Path({base_path!r})\n"
        "SKIP_SUB = {'data','checkpoints','ckpt','wandb','.git','__pycache__','videos','frames','logs'}\n"
        "MKEYS = ('success_rate','mean_success','avg_success','sr','primary_metric','accuracy','score','return_mean','r2')\n"
        "def ext(o):\n"
        "  if isinstance(o, dict):\n"
        "    for k in MKEYS:\n"
        "      if k in o and isinstance(o[k], (int, float)):\n"
        "        v = float(o[k])\n"
        "        if k in ('success_rate','mean_success','avg_success','sr','accuracy') and 0 <= v <= 1: v *= 100.0\n"
        "        return k, round(v, 3)\n"
        "    for vv in o.values():\n"
        "      if isinstance(vv, dict):\n"
        "        mk, mv = ext(vv)\n"
        "        if mv is not None: return mk, mv\n"
        "  return '', None\n"
        "dirs = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)[:%d]\n" % max_dirs
        + "out = []\n"
        "for d in dirs:\n"
        "  arms, evals, trains = {}, [], []\n"
        "  for root, subdirs, files in os.walk(d):\n"
        "    depth = len(pathlib.Path(root).relative_to(d).parts)\n"
        "    subdirs[:] = [s for s in subdirs if s not in SKIP_SUB and not s.startswith('.')] if depth < 2 else []\n"
        "    for fn in files:\n"
        "      p = pathlib.Path(root) / fn\n"
        "      low = fn.lower()\n"
        "      if fn.endswith('.py'):\n"
        "        if 'eval' in low: evals.append(fn)\n"
        "        elif any(w in low for w in ('train','model','jepa','policy')): trains.append(fn)\n"
        "      elif fn.endswith('.json') and p.stat().st_size < 1000000:\n"
        "        try: data = json.loads(p.read_text(encoding='utf-8', errors='ignore'))\n"
        "        except Exception: continue\n"
        "        mk, mv = ext(data)\n"
        "        if mv is None: continue\n"
        "        stem = p.stem\n"
        "        m = re.search(r'_(ood_[a-z0-9_]+|clean|val|test|heldout)$', stem.lower())\n"
        "        sp, base_arm = (m.group(1), stem[:-(len(m.group(1))+1)]) if m else ('default', stem)\n"
        "        e = arms.setdefault(base_arm, {'arm_name': base_arm, 'splits': {}, 'files': [], 'metric_key': mk})\n"
        "        e['splits'][sp] = mv; e['files'].append(fn)\n"
        "  out.append({'name': d.name, 'mtime': d.stat().st_mtime, 'eval_files': evals[:5], 'train_files': trains[:5], 'arms': list(arms.values())})\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    import shlex
    try:
        p = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, f"python3 -c {shlex.quote(remote_py)}"],
            capture_output=True,
            text=True,
            timeout=25,
        )
    except Exception:
        return []
    if p.returncode != 0 or not p.stdout.strip():
        return []
    studies: list[dict] = []
    now_ts = datetime.now(tz=TZ_CN).timestamp()
    for item in json.loads(p.stdout):
        name = item["name"]
        if name in SKIP_DIRS or not DIR_MATCH_RE.search(name):
            continue
        mtime = float(item.get("mtime") or now_ts)
        run_date = datetime.fromtimestamp(mtime, tz=TZ_CN).strftime("%Y-%m-%d %H:%M")
        is_recent = (now_ts - mtime) < 48 * 3600
        st = study_from_scan(name, item, run_date, is_recent=is_recent)
        if st:
            for a in st.get("arms") or []:
                a["host_id"] = f"host-{host.lower()}"
            studies.append(st)
    return studies


def main() -> None:
    p = parser(__doc__)
    p.add_argument("--scan-root", type=Path, default=None, help="Scan local workspace ablation directories")
    p.add_argument("--remote-nas", default=os.environ.get("DROVER_REMOTE_NAS", ""), help="Optional HOST:/mnt/nas-h/wqz scan")
    p.add_argument("--campaigns-dir", type=Path, default=Path(os.environ.get("DROVER_CAMPAIGNS_DIR", "/home/drover/embodied/docs/research_campaigns")))
    p.add_argument("--rsi-db", type=Path, default=Path(os.environ.get("DROVER_RSI_STATE_DB", "/opt/drover/research_engine/state.sqlite3")))
    args = p.parse_args()

    by_id: dict[str, dict] = {}
    if args.scan_root:
        for st in collect_from_workspace(args.scan_root, args.campaigns_dir):
            by_id[st["id"]] = st
    else:
        for st in collect_from_campaigns_dir(args.campaigns_dir):
            by_id[st["id"]] = st
        if args.remote_nas:
            for st in collect_from_remote_nas(args.remote_nas):
                # Prefer remote NAS scan if it found more arms or fresher data
                prev = by_id.get(st["id"])
                if not prev or len(st.get("arms") or []) >= len(prev.get("arms") or []):
                    by_id[st["id"]] = st
        for st in collect_from_rsi_db(args.rsi_db):
            prev = by_id.get(st["id"])
            if not prev or len(st.get("arms") or []) > len(prev.get("arms") or []):
                by_id[st["id"]] = st

    studies = list(by_id.values())
    total_arms = sum(len(s.get("arms") or []) for s in studies)
    if args.dry_run:
        print(f"research_sync dry-run: studies={len(studies)}, arms={total_arms}")
        for s in studies:
            print(f"  - {s['dataset_task']} ({len(s['arms'])} arms, best={s['sota_arm']} {s['sota_score']})")
        return

    if not studies:
        print("research_sync: 0 studies discovered")
        return
    for i in range(0, len(studies), 5):
        post(args, "ablation/sync", {"studies": studies[i : i + 5]})
    print(f"research_sync: synced studies={len(studies)}, arms={total_arms}")


if __name__ == "__main__":
    main()
