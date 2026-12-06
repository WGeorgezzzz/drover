"""Auto-Organizer: scan existing code, result JSONs, logs, and notes BEFORE running new experiments.

Produces:
- Structured `status_map.md` (discovered baseline, existing arms, metrics, failure notes, eval entrypoints)
- Auto-populated `campaign.yaml` (zero hand-editing required; preserves user edits if already present)
- Draft `math_framework.md` & stage prompts (never overwrites user-customized framework/prompts)
- Populates SQLite ledger and pushes historical arms straight into Drover `/research`.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import load_campaign
from .gpu_allocator import assert_host_allowed
from .ledger import ResearchLedger

METRIC_KEYS = (
    "success_rate",
    "mean_success",
    "avg_success",
    "sr",
    "primary_metric",
    "accuracy",
    "score",
    "return_mean",
    "r2",
)


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-")
    return s or "auto-campaign"


def _extract_numeric_metric(obj: Any) -> tuple[str, float | None]:
    if isinstance(obj, dict):
        for k in METRIC_KEYS:
            if k in obj and isinstance(obj[k], (int, float)):
                v = float(obj[k])
                # Normalize 0..1 success rates to 0..100 percentage if key suggests rate
                if k in ("success_rate", "mean_success", "avg_success", "sr", "accuracy") and 0.0 <= v <= 1.0:
                    v *= 100.0
                return k, round(v, 3)
        for v in obj.values():
            if isinstance(v, dict):
                mk, mv = _extract_numeric_metric(v)
                if mv is not None:
                    return mk, mv
    return "", None


def _split_arm_and_suffix(stem: str) -> tuple[str, str]:
    low = stem.lower()
    m_ood = re.search(r"_(ood_[a-z0-9_]+)$", low)
    if m_ood:
        sp = m_ood.group(1)
        return stem[: -(len(sp) + 1)], sp
    for sp in ("occluded", "perturb", "appearance", "depth_holes", "geom_shift", "heldout", "clean", "val", "test"):
        if low.endswith("_" + sp):
            return stem[: -(len(sp) + 1)], sp
    return stem, "default"


def _extract_multi_arm_summary(data: Any, rel: str, result_arms: dict[str, dict[str, Any]]) -> bool:
    """Handle summary JSONs like `{"arms": {"A0_...": {...}, ...}}`."""
    if not isinstance(data, dict) or not isinstance(data.get("arms"), dict):
        return False
    added = False
    for arm_name, aobj in data["arms"].items():
        if not isinstance(aobj, dict):
            continue
        splits: dict[str, float] = {}
        mkey = "success_rate"
        # Check nested eval dicts/lists (e.g. heldout16_final, train60_evals, final_eval)
        for k, v in aobj.items():
            if isinstance(v, dict):
                mk, mv = _extract_numeric_metric(v)
                if mv is not None:
                    splits[k.replace("_eval", "").replace("_final", "")] = mv
                    mkey = mk or mkey
            elif isinstance(v, list) and v:
                last_mv = None
                for item in reversed(v):
                    if isinstance(item, dict):
                        mk, mv = _extract_numeric_metric(item)
                        if mv is not None:
                            last_mv = mv
                            mkey = mk or mkey
                            break
                if last_mv is not None:
                    splits[k.replace("_evals", "")] = last_mv
        if not splits:
            mk, mv = _extract_numeric_metric(aobj)
            if mv is not None:
                splits["default"] = mv
                mkey = mk or mkey
        if splits:
            entry = result_arms.setdefault(str(arm_name), {"arm_name": str(arm_name), "splits": {}, "files": [], "metric_key": mkey})
            entry["splits"].update(splits)
            if rel not in entry["files"]:
                entry["files"].append(rel)
            added = True
    return added


def _scan_local_dir(src_dir: Path) -> dict[str, Any]:
    src_dir = src_dir.resolve()
    py_files: list[str] = []
    eval_files: list[str] = []
    train_files: list[str] = []
    launch_files: list[str] = []
    result_arms: dict[str, dict[str, Any]] = {}
    notes: list[str] = []

    for p in sorted(src_dir.rglob("*")):
        if any(part.startswith(".") or part in ("__pycache__", "node_modules", ".venv", "venv") for part in p.parts):
            continue
        if not p.is_file():
            continue
        rel = p.relative_to(src_dir).as_posix()
        low = p.name.lower()
        if p.suffix == ".py":
            py_files.append(rel)
            if "eval" in low or "bench" in low:
                eval_files.append(rel)
            elif "train" in low or "model" in low or "policy" in low or "jepa" in low or "td3" in low or "superufo" in low:
                train_files.append(rel)
        elif p.suffix == ".sh" and ("launch" in low or "run" in low):
            launch_files.append(rel)
        elif p.suffix == ".md" and p.stat().st_size < 100_000:
            notes.append(rel)
        elif p.suffix == ".json" and p.stat().st_size < 2_000_000:
            try:
                data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                continue
            if _extract_multi_arm_summary(data, rel, result_arms):
                continue
            mkey, mval = _extract_numeric_metric(data)
            if mval is None:
                continue
            arm_base, split = _split_arm_and_suffix(p.stem)
            entry = result_arms.setdefault(arm_base, {"arm_name": arm_base, "splits": {}, "files": [], "metric_key": mkey})
            entry["splits"][split] = mval
            entry["files"].append(rel)

    return {
        "source": str(src_dir),
        "py_files": py_files[:40],
        "eval_files": eval_files[:10],
        "train_files": train_files[:15],
        "launch_files": launch_files[:10],
        "notes": notes[:15],
        "arms": list(result_arms.values()),
    }


def _scan_remote_dir(host: str, remote_path: str) -> dict[str, Any]:
    assert_host_allowed(host)
    py_one_liner = (
        "import json, pathlib; root = pathlib.Path(" + repr(remote_path) + "); "
        "py_files, eval_files, train_files, notes, arms = [], [], [], [], {}; "
        "MKEYS = ('success_rate','mean_success','avg_success','sr','primary_metric','accuracy','score','return_mean','r2'); "
        "\ndef ext(o):\n"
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
        "for p in sorted(root.rglob('*')):\n"
        "  if not p.is_file(): continue\n"
        "  rel = p.relative_to(root).as_posix()\n"
        "  low = p.name.lower()\n"
        "  if p.suffix == '.py':\n"
        "    py_files.append(rel)\n"
        "    if 'eval' in low or 'bench' in low: eval_files.append(rel)\n"
        "    elif any(w in low for w in ('train','model','policy','jepa')): train_files.append(rel)\n"
        "  elif p.suffix == '.md' and p.stat().st_size < 100000: notes.append(rel)\n"
        "  elif p.suffix == '.json' and p.stat().st_size < 512000:\n"
        "    try: d = json.loads(p.read_text(encoding='utf-8', errors='ignore'))\n"
        "    except Exception: continue\n"
        "    mk, mv = ext(d)\n"
        "    if mv is None: continue\n"
        "    stem, sp, base = p.stem, 'default', p.stem\n"
        "    for s in ('ood_occluded','ood_perturb','occluded','perturb','clean','val','test'):\n"
        "      if stem.lower().endswith('_'+s): sp, base = s, stem[:-(len(s)+1)]; break\n"
        "    e = arms.setdefault(base, {'arm_name': base, 'splits': {}, 'files': [], 'metric_key': mk})\n"
        "    e['splits'][sp] = mv; e['files'].append(rel)\n"
        "print(json.dumps({'source': f'" + host + ":' + str(root), 'py_files': py_files[:40], 'eval_files': eval_files[:10], 'train_files': train_files[:15], 'notes': notes[:15], 'arms': list(arms.values())}, ensure_ascii=False))\n"
    )
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, f"python3 -c {shlex.quote(py_one_liner)}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if p.returncode != 0:
        raise RuntimeError(f"Remote organize scan failed on {host}:{remote_path}: {(p.stderr or p.stdout).strip()[:300]}")
    return json.loads(p.stdout)


def organize_campaign(
    source_spec: str,
    campaign_dir: Path,
    *,
    title: str = "",
    db_path: Path | None = None,
    sync_drover: bool = True,
) -> dict[str, Any]:
    """Scan local or remote (`HOST:/path`) experiment dir, write status_map + auto-scaffold contract + populate ledger."""
    if ":" in source_spec and not re.match(r"^[a-zA-Z]:[\\/]", source_spec):
        host, rpath = source_spec.split(":", 1)
        scan = _scan_remote_dir(host.strip(), rpath.strip())
        remote_host = host.strip()
        remote_root = rpath.strip()
    else:
        scan = _scan_local_dir(Path(source_spec))
        remote_host = ""
        remote_root = str(Path(source_spec).resolve())

    campaign_dir = campaign_dir.resolve()
    campaign_dir.mkdir(parents=True, exist_ok=True)
    (campaign_dir / "prompts").mkdir(exist_ok=True)

    cid = _slugify(campaign_dir.name)
    ctitle = title or campaign_dir.name
    arms = scan.get("arms") or []

    # Compute mean score across splits for each discovered arm
    enriched_arms: list[dict[str, Any]] = []
    for a in arms:
        splits = a.get("splits") or {}
        vals = [float(v) for v in splits.values() if isinstance(v, (int, float))]
        avg = round(sum(vals) / len(vals), 2) if vals else None
        split_txt = " · ".join(f"{k}={v:.1f}" for k, v in sorted(splits.items()))
        enriched_arms.append({**a, "avg_score": avg, "split_summary": split_txt})
    enriched_arms.sort(key=lambda x: (x["avg_score"] is None, -(x["avg_score"] or 0.0)))

    # Identify likely baseline (name contains baseline/base) or median arm
    base_arm = next((a for a in enriched_arms if "base" in a["arm_name"].lower()), None)
    if not base_arm and enriched_arms:
        base_arm = enriched_arms[-1]
    base_score = base_arm["avg_score"] if base_arm else None
    base_name = base_arm["arm_name"] if base_arm else "baseline"

    # 1. Always refresh auto-organized `status_map.md`
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    md = [
        f"# 自动整理研究地图：{ctitle}",
        f"- 扫描来源：`{scan['source']}`",
        f"- 整理时间：{now_str}",
        f"- 发现代码文件：{len(scan['py_files'])} 个（评测入口：`{', '.join(scan['eval_files']) or '未识别'}`；可改模型/训练：`{', '.join(scan['train_files']) or '未识别'}`）",
        f"- 发现已有实验 Arm：{len(enriched_arms)} 个（识别基线：`{base_name}` = `{base_score}`）",
        "",
        "## 已有实验指标汇总（避免重复跑已有 Arm）",
        "| Arm | 综合均值 | 各 Split 明细 | 相对基线 Δ | 证据文件 |",
        "| :--- | ---: | :--- | ---: | :--- |",
    ]
    for a in enriched_arms:
        delta = f"{a['avg_score'] - base_score:+.2f}" if (a["avg_score"] is not None and base_score is not None) else "-"
        sc = f"{a['avg_score']:.2f}" if a["avg_score"] is not None else "-"
        files = ", ".join(a["files"][:3])
        md.append(f"| `{a['arm_name']}` | **{sc}** | {a['split_summary']} | {delta} | `{files}` |")
    if not enriched_arms:
        md.append("| *(尚未发现 JSON 指标结果，可先跑基线或接入自定义解析正则)* | - | - | - | - |")

    (campaign_dir / "status_map.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # 2. Auto-create `campaign.yaml` if not yet created (never clobber user edits)
    cfg_file = campaign_dir / "campaign.yaml"
    if not cfg_file.exists():
        allowed = scan["train_files"] or [f for f in scan["py_files"] if f not in scan["eval_files"]][:8]
        frozen = scan["eval_files"]
        yaml_lines = [
            f'campaign_id: {cid}',
            f'title: "{ctitle}"',
            f'dataset_task: "{ctitle}"',
            f'eval_protocol: "Auto-discovered from {scan["source"]} (FROZEN)"',
            f'baseline_arm: "{base_name}"',
            f'baseline_score: {base_score if base_score is not None else "null"}',
            'repo_cwd: "/home/drover/embodied"',
            'math_framework_file: "math_framework.md"',
            'max_rounds: 5',
            'arms_per_round: 2',
            'allowed_edit_paths:',
            *([f'  - "{p}"' for p in allowed] or ['  - "model.py"']),
            'frozen_eval_paths:',
            *([f'  - "{p}"' for p in frozen] or ['  - "eval.py"']),
            'gpu:',
            '  candidate_hosts: [4090-48-1, 4090-48-2, 4090-48-3, 4090-48-4, 4090-48-5, 4090-48-6, 4090-1, 4090-2, 4090-3, 4090-4, 4090-5, 4090-6, 4090-7, 4090-8, 4090-11, 4090-12, 4090-14, 4090-16]',
            '  min_free_vram_mb: 24000',
            '  gpus_per_arm: 1',
            'thinker:',
            '  backend: paseo',
            '  provider: codex',
            '  mode: full-access',
            'metric:',
            f'  name: "{(enriched_arms[0]["metric_key"] if enriched_arms else "primary_metric")}"',
            '  higher_is_better: true',
            '  regex: "PRIMARY_METRIC\\\\s*[:=]\\\\s*([0-9]+(?:\\\\.[0-9]+)?)"',
            'execution:',
            f'  remote_work_root: "{remote_root}"',
            '  arm_timeout_sec: 7200',
            '  train_command: ""',
            'drover_addr: "http://172.29.250.1:18097"',
        ]
        cfg_file.write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")

    # 3. Auto-create draft `math_framework.md` if absent
    mf = campaign_dir / "math_framework.md"
    if not mf.exists():
        mf.write_text(
            f"# {ctitle} 数学框架与研究假设（对话随时可改）\n\n"
            f"- 来源目录：`{scan['source']}`\n"
            f"- 已整理基线：`{base_name}`（`{base_score}`），共收录 {len(enriched_arms)} 个历史 Arm（详见同目录 `status_map.md`）。\n\n"
            "## 待补充/对话中动态调整的核心数学框架\n"
            "请在 Paseo 对话中直接说明你要检验的数学假设、目标函数改造或竞品对比方向，Agent 将自动同步到本文件并冻结版本号。\n",
            encoding="utf-8",
        )

    # 4. Populate SQLite ledger with discovered historical arms & sync to Drover /research
    synced = None
    if db_path is not None:
        c = load_campaign(campaign_dir)
        ledger = ResearchLedger(db_path)
        ledger.upsert_campaign(c, status="active")
        for idx, a in enumerate(enriched_arms, 1):
            delta = f"{a['avg_score'] - base_score:+.2f}" if (a["avg_score"] is not None and base_score is not None) else ""
            ledger.record_arm(
                arm_id=f"{c.campaign_id}-hist-{_slugify(a['arm_name'])[:32]}",
                campaign_id=c.campaign_id,
                round_num=0,
                arm_name=a["arm_name"],
                is_baseline=(a["arm_name"] == base_name),
                single_change=f"自动整理导入 ({a['split_summary']})",
                host_id=remote_host,
                status="done",
                primary_metric=a["avg_score"],
                aux_metric=a["split_summary"],
                delta_vs_baseline=delta,
            )
        ledger.log_event(c.campaign_id, "organize", f"Auto-organized {len(enriched_arms)} existing arms from {scan['source']}")
        if sync_drover:
            try:
                synced = ledger.sync_to_drover(c)
            except Exception as exc:
                synced = {"warn": str(exc)}

    return {
        "campaign_dir": str(campaign_dir),
        "source": scan["source"],
        "arms_discovered": len(enriched_arms),
        "baseline": {"arm": base_name, "score": base_score},
        "eval_files": scan["eval_files"],
        "train_files": scan["train_files"],
        "drover_sync": synced,
    }
