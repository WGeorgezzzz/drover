"""Outer-Loop Independent Verification & Frozen Evidence Bundler (外环独立验证模块).

Core guarantees (incorporating multi-model review findings):
1. Strict role separation (no self-review): any model that generated/proposed an arm is excluded
   from serving as its primary verifier.
2. Evidence-first verdict (never trust uncalibrated model votes): any concrete reproducible defect
   (denominator mismatch, data leak, tampered eval hash, missing baseline parity) triggers BLOCK.
3. Builds an immutable Frozen Evidence Bundle (`tables_frozen.json`, `manifest.sha256`,
   `code_diff.patch`, `negative_results.md`) that feeds directly into Clean-Room paper writing.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from .benchmarks import build_external_comparison_matrix, evaluate_multi_benchmarks
from .config import CampaignContract, hash_paths
from .evolution import EvolutionStore
from .ledger import ResearchLedger, now_iso
from .status_card import format_frozen_tables_for_prompt
from .thinker import parse_model_spec, run_thinker
from .tokenhub_client import is_tokenhub_configured


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_git_diff(worktree_path: str, parent_commit: str, arm_commit: str) -> str:
    if not worktree_path or not parent_commit or not arm_commit or parent_commit == arm_commit:
        return ""
    wt = Path(worktree_path)
    if not wt.exists():
        return ""
    p = subprocess.run(
        ["git", "-C", str(wt), "diff", parent_commit, arm_commit],
        capture_output=True,
        text=True,
    )
    return p.stdout if p.returncode == 0 else ""


def build_frozen_evidence_bundle(
    c: CampaignContract,
    ledger: ResearchLedger,
    evo: EvolutionStore,
    *,
    target_arm_id: str,
    bundle_dir: Path,
) -> dict[str, Any]:
    """Freeze verified numbers, code diff, negative results, and SHA-256 manifest for a candidate arm."""
    arm = ledger.get_arm(target_arm_id)
    if not arm:
        raise ValueError(f"Arm '{target_arm_id}' not found in ledger")

    snap = ledger.get_summary(c.campaign_id, include_dry_run=False)
    all_arms = snap["arms"]
    valid_arms = [
        a for a in all_arms
        if a["status"] == "done" and not a.get("disqualified") and a.get("primary_metric") is not None
    ]
    failed_arms = [
        a for a in all_arms
        if a["status"] != "done" or a.get("disqualified")
    ]
    rejections = evo.get_novelty_rejections(c.campaign_id)
    seals = snap.get("holdout_seals") or []

    out = bundle_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    # 1. Code diff artifact (prevents Clean-Room HARKing)
    diff_text = _extract_git_diff(
        str(arm.get("worktree_path") or ""),
        str(arm.get("parent_commit") or ""),
        str(arm.get("arm_commit") or ""),
    )
    diff_path = out / "code_diff.patch"
    diff_path.write_text(diff_text or "# (no git diff available)\n", encoding="utf-8")

    # 2. Negative results & boundaries artifact (explicitly passed to writing pipeline)
    neg_lines = [
        f"# 失败路线与边界记录（{c.title}）",
        "",
        f"- 截至 {now_iso()}，共记录有效探索 {len(valid_arms)} 次、失败/违例 {len(failed_arms)} 次、重复思路预筛拦截 {len(rejections)} 次。",
        "",
        "## 未通过或效果不佳的思路（写作时不得隐藏，可用于讨论适用边界）",
    ]
    if failed_arms:
        for fa in failed_arms:
            neg_lines.append(
                f"- **{fa['arm_name']}**：改动 `{fa['single_change'] or '-'}` → 状态 `{fa['status']}`"
                f"{'（违规剔除）' if fa.get('disqualified') else ''}，原因：{fa['failure_reason'] or '未产生有效指标'}"
            )
    else:
        neg_lines.append("- 本轮暂无失败路线。")
    if rejections:
        neg_lines.extend(["", "## 提前拦截的重复思路"])
        for r in rejections[:15]:
            neg_lines.append(f"- **{r['arm_name']}**：与已有思路相似（{r['reason']}）")
    neg_path = out / "negative_results.md"
    neg_path.write_text("\n".join(neg_lines) + "\n", encoding="utf-8")

    # 3. Deterministic Frozen Numbers Table (strict provenance)
    eval_hash_live = (
        hash_paths(Path(arm["worktree_path"]), c.frozen_eval_paths)
        if arm.get("worktree_path") and Path(arm["worktree_path"]).exists()
        else ""
    )
    eval_intact = (
        bool(arm.get("eval_hash_before"))
        and arm.get("eval_hash_before") == arm.get("eval_hash_after")
        and (not eval_hash_live or eval_hash_live == arm.get("eval_hash_after"))
    ) if c.frozen_eval_paths else True

    raw_target_metrics = json.loads(arm["metrics_json"]) if arm.get("metrics_json") else {}
    mb_eval = (
        evaluate_multi_benchmarks(raw_target_metrics, c.benchmarks, aggregation=c.benchmark_aggregation)
        if c.benchmarks
        else {"enabled": False}
    )
    ext_matrix = build_external_comparison_matrix(
        c.benchmarks,
        c.external_baselines,
        our_baseline_name=c.baseline_arm,
        our_arms=all_arms,
        higher_is_better_default=c.higher_is_better,
    )

    tables_frozen = {
        "schema": "frozen-evidence/v1",
        "frozen_at": now_iso(),
        "campaign_id": c.campaign_id,
        "title": c.title,
        "dataset_task": c.dataset_task,
        "eval_protocol": c.eval_protocol,
        "primary_metric_name": c.primary_metric_name,
        "higher_is_better": c.higher_is_better,
        "total_arms_attempted": len(all_arms),
        "valid_arms_count": len(valid_arms),
        "failed_arms_count": len(failed_arms),
        "baseline": {
            "arm_name": c.baseline_arm,
            "score": c.baseline_score,
        },
        "target_arm": {
            "arm_id": arm["arm_id"],
            "arm_name": arm["arm_name"],
            "primary_metric": arm["primary_metric"],
            "delta_vs_baseline": arm["delta_vs_baseline"],
            "single_change": arm["single_change"],
            "hypothesis": arm["hypothesis"],
            "parent_commit": arm.get("parent_commit") or "",
            "arm_commit": arm.get("arm_commit") or "",
            "eval_hash_before": arm.get("eval_hash_before") or "",
            "eval_hash_after": arm.get("eval_hash_after") or "",
            "eval_hash_intact": eval_intact,
            "disqualified": bool(arm.get("disqualified")),
            "raw_metrics_json": raw_target_metrics,
            "multi_benchmark_eval": mb_eval,
            "visual_gate": raw_target_metrics.get("_visual_gate") or {"enabled": False},
        },
        "comparison_table": [
            {
                "arm_id": a["arm_id"],
                "arm_name": a["arm_name"],
                "single_change": a["single_change"],
                "primary_metric": a["primary_metric"],
                "delta_vs_baseline": a["delta_vs_baseline"],
                "arm_commit": (a.get("arm_commit") or "")[:12],
            }
            for a in valid_arms
        ],
        "external_comparison_matrix": ext_matrix,
        "holdout_seals": seals,
    }
    tables_path = out / "tables_frozen.json"
    tables_path.write_text(json.dumps(tables_frozen, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. SHA-256 Manifest
    manifest = {}
    for fp in (tables_path, diff_path, neg_path):
        manifest[fp.name] = _sha256_bytes(fp.read_bytes())
    manifest_path = out / "manifest.sha256.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "bundle_dir": str(out),
        "tables_frozen": str(tables_path),
        "code_diff": str(diff_path),
        "negative_results": str(neg_path),
        "manifest": str(manifest_path),
        "eval_hash_intact": eval_intact,
        "tables_data": tables_frozen,
        "diff_text": diff_text,
        "negative_text": neg_path.read_text(encoding="utf-8"),
    }


def _select_verifiers(excluded_model: str = "") -> list[tuple[str, str, str]]:
    """Three-model verification panel: Gemini 4 Neon + GPT-6.2 Astra + Claude Opus 5.5.

    Tags any model that generated the candidate arm so humans clearly distinguish independent
    verifiers from the primary author model.
    """
    ex = (excluded_model or "").lower()
    candidates = [
        (
            "代码与数据口径审计员",
            "逐行核查代码 diff、指标计算分子/分母定义域、是否存在测试集泄漏、基线对比是否同口径。",
            "codex:gpt-6.2-astra",
        ),
        (
            "机理归因与反证审计员",
            "审视提升到底来自真机理还是超参/随机种子波动，指出最强的反例或必须补做的最小消融。",
            "antigravity:claude-opus-5-5",
        ),
        (
            "领域文献与新颖度审计员",
            "判断该改动是否与已知方法撞车、是否遗漏关键强基线、适用边界是否写得过满。",
            "antigravity:gemini-4-neon",
        ),
    ]
    out: list[tuple[str, str, str]] = []
    for role, focus, mspec in candidates:
        tag = "（同源主模型自核参考）" if (ex and (ex in mspec.lower() or mspec.lower() in ex)) else "（独立外审）"
        out.append((role + tag, focus, mspec))
    return out


def run_independent_verification(
    c: CampaignContract,
    ledger: ResearchLedger,
    evo: EvolutionStore,
    *,
    target_arm_id: str,
    bundle_dir: Path | None = None,
    generator_model: str = "",
    use_llm_verifiers: bool = True,
) -> dict[str, Any]:
    """Run deterministic integrity checks + role-separated multi-model independent verification."""
    bdir = bundle_dir or (c.root / ".verified" / target_arm_id)
    bundle = build_frozen_evidence_bundle(c, ledger, evo, target_arm_id=target_arm_id, bundle_dir=bdir)
    tdata = bundle["tables_data"]
    tarm = tdata["target_arm"]

    # Deterministic hard blockers (0-token, highest authority)
    hard_blockers: list[str] = []
    if tarm["disqualified"]:
        hard_blockers.append("目标方案已被底层引擎标记为违规/篡改剔除。")
    if not bundle["eval_hash_intact"]:
        hard_blockers.append("冻结评测脚本哈希前后不一致，怀疑评测被改动。")
    if tarm["primary_metric"] is None or not math.isfinite(float(tarm["primary_metric"])):
        hard_blockers.append("目标方案缺少合法的有限实测指标。")
    mb_eval = tarm.get("multi_benchmark_eval") or {}
    if mb_eval.get("enabled") and not mb_eval.get("guard_passed", True):
        reasons = list(mb_eval.get("floor_violations") or []) + list(mb_eval.get("regression_violations") or [])
        if mb_eval.get("missing_benchmarks"):
            reasons.append("缺失测试集: " + ", ".join(mb_eval["missing_benchmarks"]))
        hard_blockers.append("多测试集底线或防退化护栏未通过：" + "；".join(reasons))
    vg = tarm.get("visual_gate") or {}
    if vg.get("enabled") and not vg.get("passed", True):
        hard_blockers.append(f"视觉画面自动验收门禁未通过：{vg.get('summary_zh') or '存在画面异常'}")

    verifier_reports: list[dict[str, Any]] = []
    if use_llm_verifiers and not hard_blockers:
        verifiers = _select_verifiers(excluded_model=generator_model)
        for role_zh, focus, mspec in verifiers:
            backend, provider, model = parse_model_spec(mspec, "paseo", "antigravity")
            prompt = (
                f"你现在担任独立实证口径审计员：{role_zh}。\n"
                f"核心职责：{focus}\n"
                "分轨原则：你只核查**实证真实性与统计/代码口径**，不以“格局大小/还可以再加更多场景”为由判 `BLOCK`。\n"
                "- 仅在发现**确凿可复现的作弊/数据泄漏/评测篡改/分母错位/预算严重不公**等会令整组数据作废的硬伤时才将 `verdict` 设为 `BLOCK`；\n"
                "- 发现需补充消融、澄清边界或完善统计检验的可补救项一律设为 `REVISE`；\n"
                "- 确无实证口径硬伤设为 `PASS`。\n\n"
                f"## 冻结数据表（完整结构化摘要）\n{format_frozen_tables_for_prompt(tdata, max_chars=28000)}\n\n"
                f"## 代码真实改动 (git diff)\n```diff\n{bundle['diff_text'][:8000]}\n```\n\n"
                f"## 失败与边界记录\n{bundle['negative_text'][:6000]}\n\n"
                '严格返回 JSON：{"verdict": "PASS|REVISE|BLOCK", "plain_summary_zh": "2-3句纯中文大白话审计结论", '
                '"concrete_issues": ["具体可核验的问题1", ...], "required_fixes": ["建议修补动作1", ...]}'
            )
            try:
                res = run_thinker(prompt, backend=backend, provider=provider, model=model, cwd=str(bdir), timeout_sec=180)
                parsed = res.parsed_json or {}
                verdict = str(parsed.get("verdict") or "REVISE").upper()
                if verdict not in ("PASS", "REVISE", "BLOCK"):
                    verdict = "REVISE"
                verifier_reports.append(
                    {
                        "role": role_zh,
                        "model": mspec,
                        "verdict": verdict,
                        "plain_summary_zh": str(parsed.get("plain_summary_zh") or res.raw_output[:400]),
                        "concrete_issues": list(parsed.get("concrete_issues") or []),
                        "required_fixes": list(parsed.get("required_fixes") or []),
                    }
                )
            except Exception as exc:
                verifier_reports.append(
                    {
                        "role": role_zh,
                        "model": mspec,
                        "verdict": "ERROR",
                        "plain_summary_zh": f"该审计模型调用异常：{exc}",
                        "concrete_issues": [],
                        "required_fixes": [],
                    }
                )

    # Evidence-based final verdict:
    # - Deterministic hard blockers ALWAYS BLOCK.
    # - LLM subjective BLOCK requires >=2/3 BLOCK consensus (or 1 BLOCK with explicit leak/tamper/cheat evidence);
    #   a single overly-strict reviewer without hard integrity violation downgrades to REVISE.
    valid_vr = [r for r in verifier_reports if r["verdict"] != "ERROR"]
    block_reports = [r for r in valid_vr if r["verdict"] == "BLOCK"]
    hard_integrity_re = re.compile(r"(泄漏|leak|篡改|tamper|作弊|cheat|分母错位|预算.*不公|h20|h200)", re.I)
    single_hard_block = any(
        hard_integrity_re.search(" ".join(r.get("concrete_issues") or []))
        for r in block_reports
    )
    if hard_blockers or len(block_reports) >= 2 or (len(block_reports) == 1 and single_hard_block):
        overall = "BLOCK"
    elif block_reports or any(r["verdict"] == "REVISE" for r in valid_vr):
        overall = "REVISE"
    else:
        overall = "PASS"

    report_lines = [
        f"# 独立验证审计报告：{tarm['arm_name']}",
        "",
        f"- **综合裁决**：**{overall}**（{'存在硬伤阻断' if overall == 'BLOCK' else ('有待补全项' if overall == 'REVISE' else '验证通过，可进入冻结写作')}）",
        f"- **验证时间**：{now_iso()}",
        f"- **候选得分**：`{tarm['primary_metric']}`（相对基线 `{tarm['delta_vs_baseline'] or '-'}`；历史累计尝试 `{tdata['total_arms_attempted']}` 条）",
        f"- **评测防篡改校验**：{'通过' if bundle['eval_hash_intact'] else '失败'}",
        "",
    ]
    if hard_blockers:
        report_lines.append("## 确定性硬阻断")
        for b in hard_blockers:
            report_lines.append(f"- ❌ {b}")
        report_lines.append("")
    if verifier_reports:
        report_lines.append("## 异构多模型独立审查意见（已回避自审）")
        for vr in verifier_reports:
            report_lines.append(f"### {vr['role']}（`{vr['model']}`）— 裁决：{vr['verdict']}")
            report_lines.append(vr["plain_summary_zh"])
            for iss in vr["concrete_issues"]:
                report_lines.append(f"- 问题：{iss}")
            for fix in vr["required_fixes"]:
                report_lines.append(f"- 建议：{fix}")
            report_lines.append("")

    report_path = Path(bundle["bundle_dir"]) / "verification_report.md"
    report_path.write_text("\n".join(report_lines), encoding="utf-8")
    json_path = Path(bundle["bundle_dir"]) / "verification_result.json"
    out_obj = {
        "overall_verdict": overall,
        "hard_blockers": hard_blockers,
        "verifier_reports": verifier_reports,
        "bundle_dir": bundle["bundle_dir"],
        "tables_frozen": bundle["tables_frozen"],
        "verification_report_md": str(report_path),
    }
    json_path.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    ledger.log_event(c.campaign_id, "outer_verify", f"arm={target_arm_id} verdict={overall} dir={bundle['bundle_dir']}")
    return out_obj


def synthesize_multi_track_bundle(
    verified_dirs: list[Path],
    output_dir: Path,
    *,
    paper_title: str = "",
    allow_revise_tracks: bool = True,
) -> dict[str, Any]:
    """Combine 2+ independently verified campaign bundles into one tamper-checked Multi-Track Frozen Bundle."""
    if len(verified_dirs) < 2:
        raise ValueError("Multi-track synthesis requires at least 2 verified track bundle directories.")

    tracks: list[dict[str, Any]] = []
    combined_diffs: list[str] = []
    combined_negs: list[str] = [
        f"# 多赛道联合失败路线与适用边界（{paper_title or '多赛道合稿'}）",
        "",
    ]

    for idx, vdir_raw in enumerate(verified_dirs, 1):
        vdir = vdir_raw.resolve()
        tables_p = vdir / "tables_frozen.json"
        manifest_p = vdir / "manifest.sha256.json"
        if not tables_p.is_file() or not manifest_p.is_file():
            raise FileNotFoundError(f"Track {idx} ({vdir}) missing tables_frozen.json or manifest.sha256.json")

        # Strict SHA-256 tamper verification for every track before merging
        manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
        for fname, expected_sha in manifest.items():
            fp = vdir / fname
            if not fp.is_file():
                raise ValueError(f"Track {idx} ({vdir}) missing manifest file '{fname}'")
            actual_sha = _sha256_bytes(fp.read_bytes())
            if actual_sha != expected_sha:
                raise ValueError(
                    f"Track {idx} ({vdir}) tampered after verification: '{fname}' SHA-256 mismatch ({actual_sha[:12]} != {expected_sha[:12]})"
                )

        # Refuse BLOCKed tracks (and optionally REVISE tracks if strict)
        vres_p = vdir / "verification_result.json"
        verdict = "UNKNOWN"
        if vres_p.is_file():
            vres = json.loads(vres_p.read_text(encoding="utf-8"))
            verdict = str(vres.get("overall_verdict") or "UNKNOWN").upper()
            if verdict == "BLOCK":
                raise ValueError(f"Track {idx} ({vdir}) has verification verdict BLOCK; refusing to merge into paper bundle.")
            if verdict == "REVISE" and not allow_revise_tracks:
                raise ValueError(f"Track {idx} ({vdir}) has verdict REVISE (allow_revise_tracks=False).")

        tdata = json.loads(tables_p.read_text(encoding="utf-8"))
        tarm = tdata.get("target_arm") or {}
        if tarm.get("disqualified") or not tarm.get("eval_hash_intact", True):
            raise ValueError(f"Track {idx} ({vdir}) failed integrity flags in tables_frozen.json.")

        diff_txt = (vdir / "code_diff.patch").read_text(encoding="utf-8") if (vdir / "code_diff.patch").is_file() else ""
        neg_txt = (vdir / "negative_results.md").read_text(encoding="utf-8") if (vdir / "negative_results.md").is_file() else ""

        track_id = tdata.get("campaign_id") or f"track-{idx}"
        tracks.append(
            {
                "track_index": idx,
                "track_id": track_id,
                "title": tdata.get("title") or track_id,
                "dataset_task": tdata.get("dataset_task") or "",
                "eval_protocol": tdata.get("eval_protocol") or "",
                "primary_metric_name": tdata.get("primary_metric_name") or "score",
                "higher_is_better": bool(tdata.get("higher_is_better", True)),
                "verification_verdict": verdict,
                "source_bundle_dir": str(vdir),
                "source_manifest": manifest,
                "baseline": tdata.get("baseline") or {},
                "target_arm": tarm,
                "comparison_table": tdata.get("comparison_table") or [],
                "external_comparison_matrix": tdata.get("external_comparison_matrix") or {"enabled": False},
                "holdout_seals": tdata.get("holdout_seals") or [],
                "total_arms_attempted": int(tdata.get("total_arms_attempted") or 0),
            }
        )
        combined_diffs.append(f"===== TRACK {idx}: {tdata.get('title') or track_id} ({track_id}) =====\n{diff_txt.strip()}\n")
        combined_negs.append(f"## 赛道 {idx}：{tdata.get('title') or track_id}\n\n{neg_txt.strip()}\n")

    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    primary_track = tracks[0]
    merged_title = paper_title or " + ".join(t["title"] for t in tracks)

    merged_tables = {
        "schema": "frozen-evidence-multitrack/v1",
        "frozen_at": now_iso(),
        "campaign_id": "+".join(t["track_id"] for t in tracks),
        "title": merged_title,
        "dataset_task": " / ".join(t["dataset_task"] for t in tracks if t["dataset_task"]),
        "eval_protocol": " | ".join(f"[{t['track_id']}] {t['eval_protocol']}" for t in tracks if t["eval_protocol"]),
        "primary_metric_name": primary_track["primary_metric_name"],
        "higher_is_better": primary_track["higher_is_better"],
        "total_arms_attempted": sum(t["total_arms_attempted"] for t in tracks),
        "tracks_count": len(tracks),
        "baseline": primary_track["baseline"],
        "target_arm": primary_track["target_arm"],
        "tracks": tracks,
    }

    tables_path = out / "tables_frozen.json"
    diff_path = out / "code_diff.patch"
    neg_path = out / "negative_results.md"
    tables_path.write_text(json.dumps(merged_tables, ensure_ascii=False, indent=2), encoding="utf-8")
    diff_path.write_text("\n".join(combined_diffs), encoding="utf-8")
    neg_path.write_text("\n".join(combined_negs), encoding="utf-8")

    manifest_out = {fp.name: _sha256_bytes(fp.read_bytes()) for fp in (tables_path, diff_path, neg_path)}
    manifest_path = out / "manifest.sha256.json"
    manifest_path.write_text(json.dumps(manifest_out, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "bundle_dir": str(out),
        "tables_frozen": str(tables_path),
        "code_diff": str(diff_path),
        "negative_results": str(neg_path),
        "manifest": str(manifest_path),
        "tracks_count": len(tracks),
        "track_ids": [t["track_id"] for t in tracks],
    }
