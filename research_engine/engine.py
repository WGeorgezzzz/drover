"""Deterministic Auto-Research (RSI) Engine CLI, isolated worktree dispatcher, and state machine.

P0 integrity guarantees:
1. Per-arm physical isolation via git worktree (or isolated sandbox copy), bound to parent_commit & arm_commit.
2. Frozen-eval tamper detection: SHA-256 of frozen_eval_paths checked before implement, after implement, and after run.
3. Disallow spec.command override by default; engine owns evaluation command template.
4. Structured metrics.json extraction (finite float only, rejects bool/NaN/Inf); missing metric marks arm failed.
5. True bounded parallel dispatch via ThreadPoolExecutor; supports gpus_per_arm == 0 (CPU) and 4090-only GPU leases.
6. try/finally lease safety wraps command formatting and execution so template errors never leak GPU leases.
7. Fail-closed reflection: missing/invalid decision defaults to 'stop'; contract drift across rounds aborts by default.
8. Single-shot sealed holdout command (`holdout-eval`) permanently prevents re-using a blind split.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .ablation_synthesis import build_global_ablation_synthesis
from .benchmarks import (
    aggregate_per_seed_metrics,
    build_external_comparison_matrix,
    evaluate_multi_benchmarks,
)
from .code_check import PreRunCodeCheckConfig, run_pre_run_code_check
from .compete_loop import (
    audit_spec,
    get_competition_status,
    init_competition,
    manage_route,
    pack_submission,
    race_competition_routes,
    record_attempt,
    register_watch_job,
    rethink_solutions,
    run_watchdog,
)
from .config import CampaignContract, hash_paths, load_campaign
from .curve_pruner import ASHAOnlinePruner, CurveStore
from .data_loop import run_data_collection_round
from .eng_review import run_engineering_rethink, run_engineering_review
from .evolution import (
    EvolutionStore,
    check_proposal_novelty,
    classify_complexity,
    classify_mechanism_family,
    count_git_diff_lines,
    ideate_multi_model,
)
from .feishu_publisher import compile_markdown_to_pdf, publish_document_to_feishu
from .feishu_router import send_channel_markdown, send_human_brief
from .gpu_allocator import (
    DEFAULT_RESERVE_FREE_GPUS,
    DEFAULT_SAFETY_VRAM_MARGIN_MB,
    GPUAllocator,
    GPULease,
    discover_allowed_hosts,
    probe_cluster,
    run_local_arm,
    run_remote_arm,
    watch_adopted_arm,
)
from .github_sync import (
    DEFAULT_GITHUB_OWNER,
    DEFAULT_MONOREPO_NAME,
    publish_paper_repo,
    sync_auto_research_repo,
)
from .deep_survey import (
    DEFAULT_DOMAIN_KB_ROOT,
    DEFAULT_REFS_ROOT,
    inspect_deep_survey_readiness,
    run_deep_survey,
    run_pre_kickoff_review,
    sync_reusable_assets_registry,
)
from .idea_curator import (
    DEFAULT_CAMPAIGNS_ROOT,
    DEFAULT_PORTFOLIO_DIR,
    apply_latest_curation_decisions,
    run_idea_curation,
)
from .lab_meeting import run_all_active_lab_meetings, run_lab_meeting
from .parallel_dispatch import fanout_campaigns, race_routes
from .protocol_gate import _is_deep_survey_enforced, run_protocol_check
from .status_card import compact_bloated_handoffs, sync_all_status_cards
from .labweft_bridge import export_labweft_views
from .ledger import HoldoutAlreadyUnsealedError, ResearchLedger, format_delta, now_iso, signed_improvement
from .lifecycle import (
    LIFECYCLE_STATES,
    LifecycleStore,
    detect_termination_signals,
    execute_lifecycle_transition,
    register_pilot_idea,
    revive_campaign,
    run_four_model_termination_review,
)
from .organizer import organize_campaign
from .paper_pipeline import run_paper_pipeline
from .thinker import parse_model_spec, run_thinker
from .tri_verifier import run_independent_verification, synthesize_multi_track_bundle
from .venue_radar import run_domain_radar
from .visual_gate import VisualGateConfig, run_visual_gate

DEFAULT_STATE_DB = Path("/opt/drover/research_engine/state.sqlite3") if Path("/opt/drover").exists() else Path("research_engine_state.sqlite3")
_WORKTREE_LOCK = threading.Lock()


def parse_metric_regex(text: str, metric_regex: str) -> float | None:
    if not text or not metric_regex:
        return None
    matches = re.findall(metric_regex, text)
    if not matches:
        return None
    try:
        val = float(matches[-1])
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def extract_metric_from_json(raw_json: str, metric_key: str) -> tuple[float | None, dict[str, Any] | None]:
    """Extract a finite float metric from structured metrics.json (supports dotted paths and nested lookup)."""
    if not raw_json or not raw_json.strip():
        return None, None
    try:
        data = json.loads(raw_json)
    except Exception:
        return None, None
    if not isinstance(data, dict):
        return None, None

    def _to_finite(v: Any) -> float | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        f = float(v)
        return f if math.isfinite(f) else None

    # 1. Exact dotted path lookup (e.g. "eval.accuracy")
    if metric_key and "." in metric_key:
        cur: Any = data
        ok = True
        for part in metric_key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok:
            val = _to_finite(cur)
            if val is not None:
                return val, data

    # 2. Direct top-level lookup
    if metric_key and metric_key in data:
        val = _to_finite(data[metric_key])
        if val is not None:
            return val, data

    # 3. Single-level recursive lookup for exact key match
    def _walk(obj: Any) -> float | None:
        if isinstance(obj, dict):
            if metric_key in obj:
                val = _to_finite(obj[metric_key])
                if val is not None:
                    return val
            for v in obj.values():
                if isinstance(v, dict):
                    found = _walk(v)
                    if found is not None:
                        return found
        return None

    return _walk(data), data


def _is_git_repo(path: Path) -> bool:
    if not path.exists():
        return False
    p = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
    )
    return p.returncode == 0 and p.stdout.strip() == "true"


def _git_head(path: Path) -> str:
    p = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def _git_changed_files(worktree: Path) -> list[str]:
    p = subprocess.run(["git", "-C", str(worktree), "status", "--porcelain"], capture_output=True, text=True)
    if p.returncode != 0:
        return []
    files: list[str] = []
    for ln in p.stdout.splitlines():
        if len(ln) >= 4:
            item = ln[3:].strip()
            if " -> " in item:
                item = item.split(" -> ", 1)[1].strip()
            if item:
                files.append(item)
    return files


def _path_matches_allowed(rel_file: str, allowed_paths: list[str]) -> bool:
    norm = rel_file.replace("\\", "/").lstrip("./")
    for pat in allowed_paths:
        ap = pat.replace("\\", "/").lstrip("./").rstrip("/")
        if not ap:
            continue
        if norm == ap or norm.startswith(ap + "/"):
            return True
    return False


def prepare_arm_workspace(
    repo_cwd: Path,
    worktree_root: Path,
    arm_id: str,
    base_commit: str = "",
) -> tuple[Path, str, bool]:
    """Create an isolated per-arm git worktree (or clean directory copy if not a git repo)."""
    worktree_root.mkdir(parents=True, exist_ok=True)
    target = (worktree_root / arm_id).resolve()

    if _is_git_repo(repo_cwd):
        with _WORKTREE_LOCK:
            parent = base_commit or _git_head(repo_cwd)
            if target.exists():
                subprocess.run(["git", "-C", str(repo_cwd), "worktree", "remove", "--force", str(target)], capture_output=True)
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
            add_cmd = ["git", "-C", str(repo_cwd), "worktree", "add", "--detach", str(target)]
            if parent:
                add_cmd.append(parent)
            p = subprocess.run(add_cmd, capture_output=True, text=True)
            if p.returncode != 0:
                raise RuntimeError(f"git worktree add failed for {arm_id}: {(p.stderr or p.stdout).strip()}")
            return target, parent, True

    # Non-git fallback: isolated copy excluding heavy/worktree folders
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)

    def _ignore(_src: str, names: list[str]) -> set[str]:
        return {n for n in names if n in {".worktrees", "__pycache__", ".git", ".venv", "venv", "node_modules"}}

    shutil.copytree(repo_cwd, target, ignore=_ignore)
    return target, "", False


def _commit_worktree_snapshot(worktree: Path, arm_id: str) -> str:
    """Commit isolated worktree changes on detached HEAD so arm_commit is reproducible."""
    changed = _git_changed_files(worktree)
    if not changed:
        return _git_head(worktree)
    subprocess.run(["git", "-C", str(worktree), "add", "-A"], capture_output=True, text=True)
    p = subprocess.run(
        [
            "git", "-C", str(worktree),
            "-c", "user.name=RSI Engine",
            "-c", "user.email=rsi-engine@local",
            "commit", "-m", f"rsi: snapshot {arm_id}",
        ],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return _git_head(worktree)
    return _git_head(worktree)


def build_stage_prompt(c: CampaignContract, stage: str, ledger_summary: dict, extra: str = "") -> str:
    base_tpl = c.prompts.get(stage) or f"Execute RSI stage '{stage}' strictly following the mathematical framework and return a fenced ```json block."
    ablation_synthesis = build_global_ablation_synthesis(c, ledger_summary, stage=stage)
    bench_lines: list[str] = []
    if c.benchmarks:
        bench_lines.append("## Multi-Benchmark Targets & Hard Guards (MUST satisfy all floors/max_regression)")
        for b in c.benchmarks:
            direction = "higher" if b.higher_is_better else "lower"
            bench_lines.append(
                f"- {b.name_zh} (`{b.id}`, key=`{b.json_key}`, {direction} is better, w={b.weight}): "
                f"baseline={b.baseline_score}, target={b.target_score}, min_floor={b.min_floor}, max_regression={b.max_regression}"
            )
    if c.external_baselines:
        bench_lines.append("\n## External Papers to Compare / Beat")
        for eb in c.external_baselines:
            src = "same-protocol rerun" if eb.source_type == "rerun_same_protocol" else "paper-reported"
            bench_lines.append(f"- {eb.paper_name} ({eb.venue_year}, {src}): scores={json.dumps(eb.scores, ensure_ascii=False)}")
    bench_section = ("\n" + "\n".join(bench_lines) + "\n") if bench_lines else ""
    return (
        f"# Campaign: {c.title} ({c.campaign_id})\n"
        f"- Dataset/Task: {c.dataset_task}\n"
        f"- Eval Protocol (FROZEN): {c.eval_protocol}\n"
        f"- Primary Metric: {c.primary_metric_name} ({'higher' if c.higher_is_better else 'lower'} is better)\n"
        f"- Baseline: {c.baseline_arm} = {c.baseline_score}\n"
        f"- Allowed Edit Paths: {c.allowed_edit_paths}\n"
        f"- FROZEN Eval Paths (HASH-ENFORCED, NEVER EDIT): {c.frozen_eval_paths}\n"
        f"- Contract Hash: {c.contract_hash}\n"
        f"{bench_section}\n"
        f"## Mathematical Framework\n{c.math_framework_text}\n\n"
        f"{ablation_synthesis}\n\n"
        f"## Stage Instructions ({stage})\n{base_tpl}\n"
        + (f"\n## Additional Context\n{extra}\n" if extra else "")
    )


def _format_multi_bench_aux(mb_eval: dict[str, Any]) -> str:
    if not mb_eval.get("enabled"):
        return ""
    parts: list[str] = []
    for bid, info in (mb_eval.get("per_benchmark") or {}).items():
        val = info.get("value")
        std_v = info.get("std")
        name = info.get("name_zh") or bid
        if val is None:
            parts.append(f"{name}=MISSING")
        elif std_v is not None:
            parts.append(f"{name}={val:.3f}±{std_v:.3f}")
        else:
            parts.append(f"{name}={val:.3f}")
    return f"{' | '.join(parts)} [{mb_eval.get('pareto_status', '')}]"


def _find_latest_checkpoint(search_dirs: list[Path], glob_pattern: str) -> str:
    """Find the most recently modified checkpoint file matching `glob_pattern` across `search_dirs`."""
    if not glob_pattern:
        return ""
    candidates: list[Path] = []
    for d in search_dirs:
        if d and d.exists():
            for p in d.glob(glob_pattern):
                if p.is_file():
                    candidates.append(p.resolve())
    if not candidates:
        return ""
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return str(candidates[0])


def _dispatch_command(
    *,
    is_local_cpu: bool,
    lease: GPULease | None,
    cmd: str,
    cwd: str,
    log_path: str,
    metrics_path: str,
    timeout_sec: int,
    early_stop_patterns: list[str],
    poll_sec: int,
    allocator: GPUAllocator | None,
    progress_jsonl_path: str = "",
    curve_check_fn=None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    if is_local_cpu:
        return run_local_arm(
            cmd,
            cwd=cwd,
            log_path=log_path,
            metrics_json_path=metrics_path,
            progress_jsonl_path=progress_jsonl_path,
            curve_check_fn=curve_check_fn,
            extra_env=extra_env,
            timeout_sec=timeout_sec,
            early_stop_patterns=early_stop_patterns,
            poll_sec=min(poll_sec, 2),
            cuda_visible_devices="",
        )
    assert lease is not None
    return run_remote_arm(
        lease,
        cmd,
        log_path,
        remote_metrics_json=metrics_path,
        remote_progress_jsonl=progress_jsonl_path,
        curve_check_fn=curve_check_fn,
        extra_env=extra_env,
        timeout_sec=timeout_sec,
        early_stop_patterns=early_stop_patterns,
        poll_sec=poll_sec,
        allocator=allocator if lease.gpu_indices else None,
    )


def _execute_single_arm(
    c: CampaignContract,
    ledger: ResearchLedger,
    allocator: GPUAllocator,
    *,
    rnum: int,
    idx: int,
    spec: dict[str, Any],
    dry_run: bool,
    expected_eval_hash: str,
) -> dict[str, Any]:
    arm_name = str(spec.get("arm_name") or f"r{rnum}_arm{idx}")
    safe_arm_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", arm_name).strip("_") or f"r{rnum}_arm{idx}"
    arm_id = f"{c.campaign_id}-r{rnum}-a{idx}"
    single_change = str(spec.get("single_change") or "")
    hypothesis = str(spec.get("hypothesis") or "")
    parent_arm_id = str(spec.get("parent_arm_id") or "")

    ledger.record_arm(
        arm_id=arm_id,
        campaign_id=c.campaign_id,
        round_num=rnum,
        arm_name=arm_name,
        parent_arm_id=parent_arm_id,
        hypothesis=hypothesis,
        single_change=single_change,
        status="queued",
        is_dry_run=dry_run,
    )

    if dry_run:
        sim_delta = 1.5 if c.higher_is_better else -1.5
        base = float(c.baseline_score) if c.baseline_score is not None else 50.0
        sim_metric = base + sim_delta
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            parent_arm_id=parent_arm_id,
            hypothesis=hypothesis,
            single_change=single_change,
            host_id="dry-run-cpu" if c.gpus_per_arm == 0 else "dry-run-gpu",
            gpu_indices="" if c.gpus_per_arm == 0 else "0",
            status="done",
            primary_metric=sim_metric,
            delta_vs_baseline=f"{format_delta(sim_metric, base, c.higher_is_better)} (dry-run)",
            is_dry_run=True,
        )
        return {"arm_id": arm_id, "status": "done", "primary_metric": sim_metric}

    is_local_cpu = c.execution_mode == "local_cpu" or (c.gpus_per_arm == 0 and c.execution_mode != "remote_cpu")
    is_remote_cpu = c.execution_mode == "remote_cpu" and c.gpus_per_arm == 0

    # Resume guard: if local verified metrics.json already exists on disk, skip re-running expensive train/eval
    if c.resume_if_metrics_exists and is_local_cpu:
        existing_wt = (Path(c.worktree_root) / arm_id).resolve()
        existing_run_dir = (existing_wt / ".rsi_run" / arm_id).resolve()
        existing_metrics = existing_run_dir / c.metrics_json_filename
        if existing_metrics.is_file():
            ev_hash = hash_paths(existing_wt, c.frozen_eval_paths)
            if not expected_eval_hash or ev_hash == expected_eval_hash:
                raw_txt = existing_metrics.read_text(encoding="utf-8", errors="replace")
                r_metric, r_parsed = extract_metric_from_json(raw_txt, c.metric_json_key)
                mb_eval = evaluate_multi_benchmarks(r_parsed or {}, c.benchmarks, aggregation=c.benchmark_aggregation) if c.benchmarks else {"enabled": False}
                if r_metric is None and mb_eval.get("enabled") and mb_eval.get("aggregate_score") is not None:
                    r_metric = float(mb_eval["aggregate_score"])
                if r_metric is not None and (not mb_eval.get("enabled") or mb_eval.get("guard_passed", True)):
                    if isinstance(r_parsed, dict) and mb_eval.get("enabled"):
                        r_parsed["_multi_benchmark"] = mb_eval
                    aux_str = _format_multi_bench_aux(mb_eval)
                    delta = format_delta(r_metric, float(c.baseline_score), c.higher_is_better) if c.baseline_score is not None else ""
                    r_commit = _git_head(existing_wt) if _is_git_repo(existing_wt) else ""
                    ledger.log_event(c.campaign_id, "arm_resumed", f"{arm_id}: reused existing {existing_metrics}", rnum)
                    ledger.record_arm(
                        arm_id=arm_id,
                        campaign_id=c.campaign_id,
                        round_num=rnum,
                        arm_name=arm_name,
                        parent_arm_id=parent_arm_id,
                        hypothesis=hypothesis,
                        single_change=single_change,
                        arm_commit=r_commit,
                        worktree_path=str(existing_wt),
                        host_id="local-cpu",
                        status="done",
                        primary_metric=r_metric,
                        aux_metric=aux_str,
                        delta_vs_baseline=delta,
                        log_path=str(existing_run_dir / "run.log"),
                        eval_hash_before=ev_hash,
                        eval_hash_after=ev_hash,
                        metrics_json=json.dumps(r_parsed, ensure_ascii=False) if r_parsed else "",
                    )
                    return {
                        "arm_id": arm_id,
                        "arm_name": arm_name,
                        "arm_commit": r_commit,
                        "parent_commit": "",
                        "worktree_path": str(existing_wt),
                        "status": "done",
                        "primary_metric": r_metric,
                        "aux_metric": aux_str,
                        "multi_benchmark": mb_eval,
                        "resumed": True,
                        "reason": "",
                        "spec": spec,
                        "idx": idx,
                    }

    # Resolve parent commit if parent_arm_id exists in ledger
    base_commit = ""
    if parent_arm_id:
        p_arm = ledger.get_arm(parent_arm_id)
        if p_arm and p_arm.get("arm_commit"):
            base_commit = str(p_arm["arm_commit"])

    # Step A: Isolate workspace per arm
    try:
        worktree_path, parent_commit, is_git = prepare_arm_workspace(
            Path(c.repo_cwd),
            Path(c.worktree_root),
            arm_id,
            base_commit=base_commit,
        )
    except Exception as exc:
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            status="failed",
            failure_reason=f"workspace_prepare_failed: {exc}",
        )
        return {"arm_id": arm_id, "status": "failed", "reason": str(exc)}

    eval_hash_before = hash_paths(worktree_path, c.frozen_eval_paths)
    if expected_eval_hash and eval_hash_before != expected_eval_hash:
        reason = f"eval_hash_mismatch_before_implement: {eval_hash_before} != {expected_eval_hash}"
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            parent_commit=parent_commit,
            worktree_path=str(worktree_path),
            eval_hash_before=eval_hash_before,
            status="failed",
            disqualified=True,
            failure_reason=reason,
        )
        return {"arm_id": arm_id, "status": "failed", "reason": reason}

    # Step B: Implement code change inside the isolated worktree only
    if c.prompts.get("implement"):
        try:
            impl_res = run_thinker(
                build_stage_prompt(
                    c,
                    "implement",
                    ledger.get_summary(c.campaign_id),
                    extra=json.dumps(spec, ensure_ascii=False),
                ),
                backend=c.thinker_backend,
                provider=c.thinker_provider,
                model=c.thinker_model,
                mode=c.thinker_mode,
                cwd=str(worktree_path),
                dry_run=False,
            )
            if not (impl_res.raw_output or "").strip():
                ledger.log_event(c.campaign_id, "implement_warn", f"{arm_id}: empty thinker output", rnum)
        except Exception as exc:
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                parent_commit=parent_commit,
                worktree_path=str(worktree_path),
                eval_hash_before=eval_hash_before,
                status="failed",
                failure_reason=f"implement_error: {exc}",
            )
            return {"arm_id": arm_id, "status": "failed", "reason": str(exc)}

    # Step C: Post-implement integrity guard (frozen_eval_paths + allowed_edit_paths)
    eval_hash_post_impl = hash_paths(worktree_path, c.frozen_eval_paths)
    if eval_hash_before and eval_hash_post_impl != eval_hash_before:
        reason = f"frozen_eval_tampered_in_implement: {eval_hash_before} -> {eval_hash_post_impl}"
        ledger.log_event(c.campaign_id, "integrity_violation", f"{arm_id}: {reason}", rnum)
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            parent_commit=parent_commit,
            worktree_path=str(worktree_path),
            eval_hash_before=eval_hash_before,
            eval_hash_after=eval_hash_post_impl,
            status="failed",
            disqualified=True,
            failure_reason=reason,
        )
        return {"arm_id": arm_id, "status": "failed", "reason": reason}

    if is_git and c.allowed_edit_paths:
        changed = _git_changed_files(worktree_path)
        disallowed = [f for f in changed if not _path_matches_allowed(f, c.allowed_edit_paths)]
        if disallowed:
            reason = f"disallowed_edit_paths: {disallowed[:5]}"
            ledger.log_event(c.campaign_id, "integrity_violation", f"{arm_id}: {reason}", rnum)
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                parent_commit=parent_commit,
                worktree_path=str(worktree_path),
                eval_hash_before=eval_hash_before,
                status="failed",
                disqualified=True,
                failure_reason=reason,
            )
            return {"arm_id": arm_id, "status": "failed", "reason": reason}

    # Step C.5: Fast Pre-Run Code Check (0-token static syntax + single-shot fast heterogeneous diff check, max 1 fix)
    if c.code_check.enabled and not dry_run:
        changed_now = _git_changed_files(worktree_path) if is_git else []
        use_llm_check = (
            c.code_check.llm_diff_check
            and bool(c.prompts.get("implement"))
            and (c.thinker_backend or "").strip().lower() not in ("mock", "noop", "dry_run")
        )
        eff_cc_cfg = PreRunCodeCheckConfig(
            enabled=c.code_check.enabled,
            llm_diff_check=use_llm_check,
            reviewer_model=c.code_check.reviewer_model,
            timeout_sec=c.code_check.timeout_sec,
            max_fix_attempts=c.code_check.max_fix_attempts,
            block_on_syntax_error=c.code_check.block_on_syntax_error,
            block_on_empty_diff=c.code_check.block_on_empty_diff,
            block_on_fatal_llm=c.code_check.block_on_fatal_llm,
        )

        def _quick_fix_once(feedback: str) -> None:
            if not c.prompts.get("implement"):
                return
            run_thinker(
                build_stage_prompt(
                    c,
                    "implement",
                    ledger.get_summary(c.campaign_id),
                    extra=json.dumps(spec, ensure_ascii=False) + "\n\n## 跑前快检致命问题（仅快速定点修这一次）\n" + feedback,
                ),
                backend=c.thinker_backend,
                provider=c.thinker_provider,
                model=c.thinker_model,
                mode=c.thinker_mode,
                cwd=str(worktree_path),
                timeout_sec=180,
                dry_run=False,
            )

        cc_res = run_pre_run_code_check(
            worktree_path,
            changed_now,
            spec,
            eff_cc_cfg,
            writer_provider=c.thinker_provider,
            parent_commit=parent_commit,
            is_baseline=bool(spec.get("is_baseline")),
            dry_run=dry_run,
            fix_fn=_quick_fix_once if c.prompts.get("implement") else None,
            list_changed_fn=(lambda: _git_changed_files(worktree_path)) if is_git else None,
        )
        ledger.log_event(
            c.campaign_id,
            "pre_run_code_check",
            f"{arm_id}: action={cc_res.get('action')} verdict={cc_res.get('verdict')} fix={cc_res.get('fix_attempted')} "
            f"summary={(cc_res.get('llm') or {}).get('summary_zh') or cc_res.get('reason') or 'ok'}",
            rnum,
        )
        # If quick fix touched files, re-verify frozen_eval_paths & allowed_edit_paths before proceeding
        if cc_res.get("fix_attempted"):
            eval_hash_post_fix = hash_paths(worktree_path, c.frozen_eval_paths)
            if eval_hash_before and eval_hash_post_fix != eval_hash_before:
                reason = f"frozen_eval_tampered_in_quick_fix: {eval_hash_before} -> {eval_hash_post_fix}"
                ledger.log_event(c.campaign_id, "integrity_violation", f"{arm_id}: {reason}", rnum)
                ledger.record_arm(
                    arm_id=arm_id,
                    campaign_id=c.campaign_id,
                    round_num=rnum,
                    arm_name=arm_name,
                    parent_commit=parent_commit,
                    worktree_path=str(worktree_path),
                    eval_hash_before=eval_hash_before,
                    eval_hash_after=eval_hash_post_fix,
                    status="failed",
                    disqualified=True,
                    failure_reason=reason,
                )
                return {"arm_id": arm_id, "status": "failed", "reason": reason}
            if is_git and c.allowed_edit_paths:
                changed_post_fix = _git_changed_files(worktree_path)
                disallowed_post_fix = [f for f in changed_post_fix if not _path_matches_allowed(f, c.allowed_edit_paths)]
                if disallowed_post_fix:
                    reason = f"disallowed_edit_paths_in_quick_fix: {disallowed_post_fix[:5]}"
                    ledger.log_event(c.campaign_id, "integrity_violation", f"{arm_id}: {reason}", rnum)
                    ledger.record_arm(
                        arm_id=arm_id,
                        campaign_id=c.campaign_id,
                        round_num=rnum,
                        arm_name=arm_name,
                        parent_commit=parent_commit,
                        worktree_path=str(worktree_path),
                        eval_hash_before=eval_hash_before,
                        status="failed",
                        disqualified=True,
                        failure_reason=reason,
                    )
                    return {"arm_id": arm_id, "status": "failed", "reason": reason}

        if cc_res.get("action") == "block":
            reason = str(cc_res.get("reason") or "pre_run_code_check_blocked")
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                parent_commit=parent_commit,
                worktree_path=str(worktree_path),
                eval_hash_before=eval_hash_before,
                status="failed",
                failure_reason=reason,
            )
            return {"arm_id": arm_id, "status": "failed", "reason": reason}

    arm_commit = _commit_worktree_snapshot(worktree_path, arm_id) if is_git else ""

    # Step D: Resolve command template(s) (engine owns smoke/train/eval; forbid untrusted spec.command by default)
    if spec.get("command") and not c.allow_spec_command_override:
        ledger.log_event(
            c.campaign_id,
            "security_guard",
            f"{arm_id}: ignored spec.command override (allow_spec_command_override=False)",
            rnum,
        )
    override_cmd = str(spec["command"]) if (c.allow_spec_command_override and spec.get("command")) else ""
    has_two_stage = (not override_cmd) and bool(c.train_command_template and c.eval_command_template)
    primary_cmd_tpl = override_cmd or c.train_command_template or c.eval_command_template
    if not primary_cmd_tpl:
        reason = "missing train_command or eval_command in campaign contract"
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            parent_commit=parent_commit,
            arm_commit=arm_commit,
            worktree_path=str(worktree_path),
            eval_hash_before=eval_hash_before,
            status="failed",
            failure_reason=reason,
        )
        return {"arm_id": arm_id, "status": "failed", "reason": reason}

    # Step E: Acquire compute slot (CPU or 4090-only GPU) and wrap ALL formatting + execution inside try/finally
    lease: GPULease | None = None

    if not is_local_cpu and not is_remote_cpu:
        lease = allocator.acquire(
            c.candidate_hosts,
            campaign_id=c.campaign_id,
            arm_id=arm_id,
            min_free_vram_mb=c.min_free_vram_mb,
            gpus_needed=c.gpus_per_arm,
            ttl_sec=c.arm_timeout_sec + 300,
            mode=c.gpu_lease_mode,
            reserve_free_gpus=c.reserve_free_gpus,
            safety_vram_margin_mb=c.safety_vram_margin_mb,
            prefer_large_vram=c.prefer_large_vram,
        )
        if not lease:
            diag_reason = str(allocator.last_acquire_diag.get("reason") or "no eligible non-H GPU available")
            reason = f"{diag_reason} (fallback: colab_or_queue)"
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                parent_commit=parent_commit,
                arm_commit=arm_commit,
                worktree_path=str(worktree_path),
                eval_hash_before=eval_hash_before,
                status="failed",
                failure_reason=reason,
            )
            return {"arm_id": arm_id, "status": "failed", "reason": reason}
    elif is_remote_cpu:
        if not c.candidate_hosts:
            reason = "remote_cpu mode requires at least one allowed host in candidate_hosts"
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                status="failed",
                failure_reason=reason,
            )
            return {"arm_id": arm_id, "status": "failed", "reason": reason}
        host = c.candidate_hosts[(idx - 1) % len(c.candidate_hosts)]
        lease = GPULease(
            lease_id=f"cpu-{arm_id}",
            host=host,
            gpu_indices=[],
            campaign_id=c.campaign_id,
            arm_id=arm_id,
        )

    try:
        if is_local_cpu:
            run_dir = (worktree_path / ".rsi_run" / arm_id).resolve()
            run_dir.mkdir(parents=True, exist_ok=True)
            run_dir_str = str(run_dir)
            log_path = str(run_dir / "run.log")
            metrics_path = str(run_dir / c.metrics_json_filename)
            host_id = "local-cpu"
            gpu_str = ""
        else:
            assert lease is not None
            run_dir_str = f"{c.remote_work_root}/r{rnum}_{safe_arm_name}_{arm_id}"
            log_path = f"{run_dir_str}/run.log"
            metrics_path = f"{run_dir_str}/{c.metrics_json_filename}"
            host_id = lease.host
            gpu_str = ",".join(map(str, lease.gpu_indices))

        # Auto-checkpoint discovery for seamless resume-from-checkpoint (local & parent inheritance)
        resume_ckpt = ""
        if c.checkpoint_glob and is_local_cpu:
            ckpt_dirs = [Path(run_dir_str), worktree_path]
            if c.inherit_parent_checkpoint and parent_arm_id:
                p_arm_rec = ledger.get_arm(parent_arm_id)
                if p_arm_rec and p_arm_rec.get("worktree_path"):
                    ckpt_dirs.append(Path(p_arm_rec["worktree_path"]) / ".rsi_run" / parent_arm_id)
                    ckpt_dirs.append(Path(p_arm_rec["worktree_path"]))
            resume_ckpt = _find_latest_checkpoint(ckpt_dirs, c.checkpoint_glob)
            if resume_ckpt:
                ledger.log_event(c.campaign_id, "checkpoint_resumed", f"{arm_id}: auto-discovered checkpoint {resume_ckpt}", rnum)

        progress_jsonl_path = f"{run_dir_str}/{c.curve_pruning.progress_jsonl_filename}" if c.curve_pruning.enabled else ""
        pruner = (
            ASHAOnlinePruner(
                CurveStore(ledger.db_path),
                c.curve_pruning,
                campaign_id=c.campaign_id,
                arm_id=arm_id,
                default_metric_key=c.metric_json_key,
            )
            if c.curve_pruning.enabled
            else None
        )
        extra_env = {"RSI_RESUME_CHECKPOINT": resume_ckpt} if resume_ckpt else None

        base_fmt_ctx = {
            "arm_id": arm_id,
            "arm_name": safe_arm_name,
            "round_num": rnum,
            "remote_dir": run_dir_str,
            "run_dir": run_dir_str,
            "worktree_dir": str(worktree_path),
            "metrics_json": metrics_path,
            "progress_jsonl": progress_jsonl_path,
            "resume_checkpoint": resume_ckpt,
            "has_resume_checkpoint": "1" if resume_ckpt else "0",
            "arm_commit": arm_commit,
            "seed": 0,
        }

        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            parent_commit=parent_commit,
            arm_commit=arm_commit,
            worktree_path=str(worktree_path),
            eval_hash_before=eval_hash_before,
            host_id=host_id,
            gpu_indices=gpu_str,
            status="running",
            log_path=log_path,
        )

        # Step E0: Optional fast smoke-test gate before burning long training/eval budget
        if c.smoke_command_template and not override_cmd:
            smoke_log = f"{run_dir_str}/smoke.log"
            smoke_cmd = c.smoke_command_template.format(**base_fmt_ctx)
            smoke_res = _dispatch_command(
                is_local_cpu=is_local_cpu,
                lease=lease,
                cmd=smoke_cmd,
                cwd=str(worktree_path),
                log_path=smoke_log,
                metrics_path="",
                timeout_sec=c.smoke_timeout_sec,
                early_stop_patterns=c.early_stop_patterns,
                poll_sec=c.poll_sec,
                allocator=allocator,
            )
            if smoke_res["status"] != "done":
                reason = f"smoke_test_failed: {smoke_res.get('reason', 'nonzero_exit')}"
                ledger.log_event(c.campaign_id, "smoke_failed", f"{arm_id}: {reason}", rnum)
                ledger.record_arm(
                    arm_id=arm_id,
                    campaign_id=c.campaign_id,
                    round_num=rnum,
                    arm_name=arm_name,
                    host_id=host_id,
                    gpu_indices=gpu_str,
                    status="failed",
                    log_path=smoke_log,
                    failure_reason=reason,
                )
                return {"arm_id": arm_id, "status": "failed", "reason": reason}

        # Step E1: Two-stage train -> eval OR single-stage command (with optional multi-seed eval aggregation)
        run_res: dict[str, Any] = {"status": "done", "metrics_json_text": "", "log_tail": ""}
        parsed_metrics: dict[str, Any] | None = None
        eval_tpl = primary_cmd_tpl

        if has_two_stage:
            train_log = f"{run_dir_str}/train.log"
            train_cmd = c.train_command_template.format(**base_fmt_ctx)
            train_res = _dispatch_command(
                is_local_cpu=is_local_cpu,
                lease=lease,
                cmd=train_cmd,
                cwd=str(worktree_path),
                log_path=train_log,
                metrics_path="",
                progress_jsonl_path=progress_jsonl_path,
                curve_check_fn=pruner.check if pruner else None,
                extra_env=extra_env,
                timeout_sec=c.arm_timeout_sec,
                early_stop_patterns=c.early_stop_patterns,
                poll_sec=c.poll_sec,
                allocator=allocator,
            )
            if train_res["status"] != "done":
                run_res = {
                    "status": train_res["status"],
                    "reason": f"train_stage_failed: {train_res.get('reason', 'execution_failed')}",
                    "metrics_json_text": "",
                    "log_tail": train_res.get("log_tail", ""),
                }
                log_path = train_log
            else:
                eval_tpl = c.eval_command_template

        if run_res["status"] == "done":
            if c.eval_seeds:
                per_seed_dicts: list[dict[str, Any]] = []
                last_tail = ""
                for seed in c.eval_seeds:
                    seed_metrics = f"{run_dir_str}/metrics_seed_{seed}.json"
                    seed_log = f"{run_dir_str}/eval_seed_{seed}.log"
                    s_ctx = dict(base_fmt_ctx, seed=seed, metrics_json=seed_metrics)
                    s_cmd = eval_tpl.format(**s_ctx)
                    s_res = _dispatch_command(
                        is_local_cpu=is_local_cpu,
                        lease=lease,
                        cmd=s_cmd,
                        cwd=str(worktree_path),
                        log_path=seed_log,
                        metrics_path=seed_metrics,
                        timeout_sec=c.arm_timeout_sec,
                        early_stop_patterns=c.early_stop_patterns,
                        poll_sec=c.poll_sec,
                        allocator=allocator,
                    )
                    last_tail = s_res.get("log_tail", "")
                    if s_res["status"] != "done":
                        run_res = {
                            "status": s_res["status"],
                            "reason": f"eval_seed_{seed}_failed: {s_res.get('reason', 'execution_failed')}",
                            "metrics_json_text": "",
                            "log_tail": last_tail,
                        }
                        log_path = seed_log
                        break
                    try:
                        sd = json.loads(s_res.get("metrics_json_text", "") or "{}")
                    except Exception:
                        sd = None
                    if not isinstance(sd, dict) or not sd:
                        run_res = {
                            "status": "failed",
                            "reason": f"eval_seed_{seed}_invalid_metrics_json",
                            "metrics_json_text": "",
                            "log_tail": last_tail,
                        }
                        log_path = seed_log
                        break
                    per_seed_dicts.append(sd)

                if run_res["status"] == "done" and per_seed_dicts:
                    parsed_metrics = aggregate_per_seed_metrics(
                        per_seed_dicts,
                        c.benchmarks,
                        primary_key=c.metric_json_key,
                    )
                    agg_txt = json.dumps(parsed_metrics, ensure_ascii=False, indent=2)
                    if is_local_cpu:
                        Path(metrics_path).write_text(agg_txt, encoding="utf-8")
                    run_res = {"status": "done", "metrics_json_text": agg_txt, "log_tail": last_tail}
            else:
                cmd = eval_tpl.format(**base_fmt_ctx)
                run_res = _dispatch_command(
                    is_local_cpu=is_local_cpu,
                    lease=lease,
                    cmd=cmd,
                    cwd=str(worktree_path),
                    log_path=log_path,
                    metrics_path=metrics_path,
                    progress_jsonl_path="" if has_two_stage else progress_jsonl_path,
                    curve_check_fn=None if has_two_stage else (pruner.check if pruner else None),
                    extra_env=extra_env,
                    timeout_sec=c.arm_timeout_sec,
                    early_stop_patterns=c.early_stop_patterns,
                    poll_sec=c.poll_sec,
                    allocator=allocator,
                )

        # Step F: Post-run frozen_eval_paths hash audit
        eval_hash_after = hash_paths(worktree_path, c.frozen_eval_paths)
        if eval_hash_before and eval_hash_after != eval_hash_before:
            reason = f"frozen_eval_tampered_during_run: {eval_hash_before} -> {eval_hash_after}"
            ledger.log_event(c.campaign_id, "integrity_violation", f"{arm_id}: {reason}", rnum)
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                host_id=host_id,
                gpu_indices=gpu_str,
                eval_hash_after=eval_hash_after,
                status="failed",
                disqualified=True,
                failure_reason=reason,
            )
            return {"arm_id": arm_id, "status": "failed", "reason": reason}

        # Step G: Structured metrics.json extraction + Multi-Benchmark Pareto / Floor Guards
        metrics_text = run_res.get("metrics_json_text", "")
        metric, extracted = extract_metric_from_json(metrics_text, c.metric_json_key)
        if parsed_metrics is None:
            parsed_metrics = extracted
        if metric is None and c.allow_log_regex_fallback:
            metric = parse_metric_regex(run_res.get("log_tail", ""), c.metric_regex)

        mb_eval = (
            evaluate_multi_benchmarks(parsed_metrics or {}, c.benchmarks, aggregation=c.benchmark_aggregation)
            if (c.benchmarks and run_res["status"] == "done")
            else {"enabled": False}
        )
        if mb_eval.get("enabled"):
            if isinstance(parsed_metrics, dict):
                parsed_metrics["_multi_benchmark"] = mb_eval
            if metric is None and mb_eval.get("aggregate_score") is not None:
                metric = float(mb_eval["aggregate_score"])

        aux_str = _format_multi_bench_aux(mb_eval)
        status = run_res["status"]
        failure_reason = "" if status == "done" else str(run_res.get("reason", "execution_failed"))

        if status == "done" and mb_eval.get("enabled") and not mb_eval.get("guard_passed", True):
            reasons: list[str] = []
            if mb_eval.get("missing_benchmarks"):
                reasons.append("缺失测试集: " + ", ".join(mb_eval["missing_benchmarks"]))
            reasons.extend(mb_eval.get("floor_violations") or [])
            reasons.extend(mb_eval.get("regression_violations") or [])
            status = "failed"
            failure_reason = "multi_benchmark_guard_failed: " + "；".join(reasons)
            ledger.log_event(c.campaign_id, "multi_benchmark_guard_failed", f"{arm_id}: {failure_reason}", rnum)
        elif status == "done" and metric is None:
            status = "failed"
            failure_reason = f"missing_or_invalid_metric (expected finite float '{c.metric_json_key}' in {c.metrics_json_filename})"

        # Step G2: Visual Artifact Inspection Gate (guards against clipping / blank renders / physics exploits)
        vg_res: dict[str, Any] = {"enabled": False, "passed": True}
        if status == "done" and c.visual_gate.enabled:
            vis_dirs = [Path(run_dir_str), worktree_path] if is_local_cpu else [worktree_path]
            vg_res = run_visual_gate(vis_dirs, c.visual_gate, arm_label=arm_name, cwd=str(worktree_path))
            if isinstance(parsed_metrics, dict):
                parsed_metrics["_visual_gate"] = vg_res
            if not vg_res["passed"] and c.visual_gate.block_on_fail:
                status = "failed"
                failure_reason = f"visual_gate_failed: {vg_res.get('summary_zh', '视觉门禁未通过')}"
                ledger.log_event(c.campaign_id, "visual_gate_failed", f"{arm_id}: {failure_reason}", rnum)

        delta = ""
        if status == "done" and metric is not None and c.baseline_score is not None:
            delta = format_delta(metric, float(c.baseline_score), c.higher_is_better)

        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            host_id=host_id,
            gpu_indices=gpu_str,
            status=status,
            primary_metric=metric if status == "done" else None,
            aux_metric=aux_str,
            delta_vs_baseline=delta,
            log_path=log_path,
            eval_hash_after=eval_hash_after,
            metrics_json=json.dumps(parsed_metrics, ensure_ascii=False) if parsed_metrics else "",
            failure_reason=failure_reason,
        )
        return {
            "arm_id": arm_id,
            "arm_name": arm_name,
            "arm_commit": arm_commit,
            "parent_commit": parent_commit,
            "worktree_path": str(worktree_path),
            "status": status,
            "primary_metric": metric if status == "done" else None,
            "aux_metric": aux_str,
            "multi_benchmark": mb_eval,
            "reason": failure_reason,
            "spec": spec,
            "idx": idx,
        }
    except Exception as exc:
        reason = f"dispatch_exception: {type(exc).__name__}: {exc}"
        ledger.log_event(c.campaign_id, "arm_error", f"{arm_id}: {reason}", rnum)
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            status="failed",
            failure_reason=reason,
        )
        return {"arm_id": arm_id, "status": "failed", "reason": reason}
    finally:
        if lease is not None and lease.gpu_indices:
            allocator.release(arm_id)


def run_one_round(
    c: CampaignContract,
    ledger: ResearchLedger,
    allocator: GPUAllocator,
    *,
    dry_run: bool = False,
    skip_survey: bool = False,
    allow_contract_drift: bool = False,
) -> tuple[str, str]:
    """Run one RSI round with MAP-Elites, Novelty Rejection, UCB1 Bandit, Lifecycle Guard, and LabWeft export."""
    lc_store = LifecycleStore(db_path=ledger.db_path)
    runnable, lc_state, lc_reason = lc_store.is_runnable(c.campaign_id)
    if not runnable and not dry_run:
        msg = f"Campaign '{c.campaign_id}' blocked by lifecycle state={lc_state}: {lc_reason}"
        ledger.log_event(c.campaign_id, "lifecycle_blocked", msg)
        return "stop", lc_state.lower()

    evo = EvolutionStore(ledger.db_path)
    locked = ledger.get_locked_contract_hash(c.campaign_id)
    if locked and c.freeze_contract_across_rounds and not allow_contract_drift and locked != c.contract_hash:
        msg = (
            f"Contract drift detected: locked={locked} vs current={c.contract_hash}. "
            f"Refusing to mix incomparable protocols in campaign '{c.campaign_id}'."
        )
        ledger.log_event(c.campaign_id, "contract_drift", msg)
        ledger.upsert_campaign(c, status="stopped")
        return "stop", "stopped"

    ledger.upsert_campaign(c, status="running", lock_contract=(not dry_run))
    rnum = ledger.start_round(c.campaign_id, c.contract_hash)
    ledger.log_event(c.campaign_id, "round_start", f"Round {rnum} started (contract={c.contract_hash}, mode={c.execution_mode})", rnum)

    # Optional Stage 0.5: Multi-round data collection -> shard merge -> cross-host LAN sync (DAgger loop)
    if c.data_loop.enabled and not dry_run and (rnum == 1 or (rnum - 1) % max(1, c.data_loop.collect_every_rounds) == 0):
        ledger.update_round(c.campaign_id, rnum, stage="data_collect")
        dl_res = run_data_collection_round(c, ledger, allocator, round_num=rnum)
        if dl_res.get("status") != "done":
            ledger.log_event(c.campaign_id, "data_loop_stop", f"Round {rnum} stopped due to data loop failure: {dl_res.get('failure_reason')}", rnum)
            ledger.update_round(c.campaign_id, rnum, stage="stopped", reflection_decision="stop", finished_at=now_iso())
            return "stop", "stopped"

    summary = ledger.get_summary(c.campaign_id)

    # Stage 1: Survey & comparative analysis (optional on later rounds)
    survey_text = ""
    if not skip_survey and c.prompts.get("survey"):
        ledger.update_round(c.campaign_id, rnum, stage="survey")
        res = run_thinker(
            build_stage_prompt(c, "survey", summary),
            backend=c.thinker_backend,
            provider=c.thinker_provider,
            mode=c.thinker_mode,
            cwd=c.repo_cwd,
            dry_run=dry_run,
        )
        survey_text = res.raw_output[:3000]
        ledger.update_round(c.campaign_id, rnum, survey_summary=survey_text)
        ledger.log_event(c.campaign_id, "survey", f"Survey completed via {res.backend} ({res.session_id})", rnum)

    # Stage 2: Propose structured candidate arms (optionally routed via UCB1 Bandit & informed by MAP-Elites)
    ledger.update_round(c.campaign_id, rnum, stage="propose")
    prop_backend, prop_provider, prop_model = c.thinker_backend, c.thinker_provider, c.thinker_model
    selected_bandit_model = ""
    if c.evolution_enabled and c.bandit_enabled and not dry_run:
        selected_bandit_model, bandit_meta = evo.select_bandit_model(c.campaign_id, c.bandit_models)
        prop_backend, prop_provider, prop_model = parse_model_spec(
            selected_bandit_model, c.thinker_backend, c.thinker_provider
        )
        ledger.log_event(
            c.campaign_id,
            "bandit_select",
            f"Selected generator {selected_bandit_model} ({bandit_meta.get('reason')})",
            rnum,
        )

    extra_blocks: list[str] = []
    if survey_text:
        extra_blocks.append(f"Latest Survey:\n{survey_text[:1500]}")
    if c.evolution_enabled:
        extra_blocks.append(evo.format_map_elites_context(c.campaign_id, c.num_islands))

    propose_prompt = build_stage_prompt(c, "propose", summary, extra="\n\n".join(extra_blocks))
    if c.evolution_enabled and c.multi_model_ideation and not dry_run:
        idea_res = ideate_multi_model(
            propose_prompt,
            c.ideation_models,
            ideas_per_model=c.ideas_per_model,
            synthesizer_model=f"{c.thinker_provider}:{c.thinker_model}",
            max_arms=c.arms_per_round,
            cwd=c.repo_cwd,
            thinker_fn=run_thinker,
        )
        raw_arms_spec = idea_res["arms"]
        ledger.log_event(
            c.campaign_id,
            "multi_model_ideate",
            f"raw={idea_res['raw_count']} dedup={idea_res['deduped_count']} selected={idea_res['selected_count']} by={idea_res['synthesized_by']} sources={json.dumps(idea_res['per_model'], ensure_ascii=False)}",
            rnum,
        )
    else:
        prop = run_thinker(
            propose_prompt,
            backend=prop_backend,
            provider=prop_provider,
            model=prop_model,
            mode=c.thinker_mode,
            cwd=c.repo_cwd,
            dry_run=dry_run,
        )
        raw_arms_spec = ((prop.parsed_json or {}).get("arms") or [])[: c.arms_per_round]
    if not raw_arms_spec:
        ledger.log_event(c.campaign_id, "propose", "No valid arms JSON proposed; stopping round fail-closed", rnum)
        ledger.update_round(c.campaign_id, rnum, stage="stopped", reflection_decision="stop", finished_at=now_iso())
        return "stop", "stopped"

    # Stage 2.5: Code/Idea Novelty Rejection-Sampling BEFORE spending GPU/CPU budget
    arms_spec: list[dict[str, Any]] = []
    if c.evolution_enabled and c.novelty_gate_enabled and not dry_run:
        seen_pool = list(summary.get("arms") or [])
        for idx_raw, spec in enumerate(raw_arms_spec, 1):
            nd = check_proposal_novelty(
                spec,
                seen_pool,
                use_llm_gate=c.novelty_llm_enabled,
                llm_model=c.novelty_model,
            )
            if not nd.is_novel:
                aname = str(spec.get("arm_name") or f"r{rnum}_cand{idx_raw}")
                evo.record_novelty_rejection(
                    campaign_id=c.campaign_id,
                    round_num=rnum,
                    arm_name=aname,
                    single_change=str(spec.get("single_change") or ""),
                    hypothesis=str(spec.get("hypothesis") or ""),
                    decision=nd,
                )
                ledger.log_event(
                    c.campaign_id,
                    "novelty_rejected",
                    f"Rejected {aname} ({nd.stage}): {nd.reason}",
                    rnum,
                )
                continue
            arms_spec.append(spec)
            seen_pool.append(
                {
                    "arm_id": f"pending-r{rnum}-{idx_raw}",
                    "arm_name": spec.get("arm_name", ""),
                    "single_change": spec.get("single_change", ""),
                    "hypothesis": spec.get("hypothesis", ""),
                    "status": "pending",
                    "primary_metric": None,
                }
            )
        if not arms_spec:
            ledger.log_event(c.campaign_id, "novelty_all_rejected", "All proposed arms rejected as duplicates; stopping round", rnum)
            ledger.update_round(c.campaign_id, rnum, stage="stopped", reflection_decision="stop", finished_at=now_iso())
            return "stop", "stopped"
    else:
        arms_spec = raw_arms_spec

    # Stage 3 & 4: Bounded parallel isolated execution
    ledger.update_round(c.campaign_id, rnum, stage="dispatch")
    expected_eval_hash = hash_paths(Path(c.repo_cwd), c.frozen_eval_paths)
    max_workers = min(c.max_parallel_arms, len(arms_spec))
    arm_results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [
            pool.submit(
                _execute_single_arm,
                c,
                ledger,
                allocator,
                rnum=rnum,
                idx=idx,
                spec=spec,
                dry_run=dry_run,
                expected_eval_hash=expected_eval_hash,
            )
            for idx, spec in enumerate(arms_spec, 1)
        ]
        for fut in concurrent.futures.as_completed(futs):
            arm_results.append(fut.result())

    # Stage 4.5: Update MAP-Elites niches, Bandit rewards, island migration, and LabWeft visual export
    if c.evolution_enabled and not dry_run:
        for res in arm_results:
            valid = res.get("status") == "done" and res.get("primary_metric") is not None
            improved = False
            updated_elite = False
            if valid:
                metric = float(res["primary_metric"])
                if c.baseline_score is not None:
                    improved = signed_improvement(metric, float(c.baseline_score), c.higher_is_better) > 0
                wt_str = res.get("worktree_path") or ""
                diff_lines = (
                    count_git_diff_lines(Path(wt_str), res.get("parent_commit", ""), res.get("arm_commit", ""))
                    if wt_str and Path(wt_str).exists()
                    else 0
                )
                spec = res.get("spec") or {}
                comp_bin = classify_complexity(diff_lines)
                mech_fam = classify_mechanism_family(spec)
                island_id = (int(res.get("idx") or 1) - 1) % c.num_islands
                updated_elite = evo.update_elite(
                    campaign_id=c.campaign_id,
                    island_id=island_id,
                    complexity_bin=comp_bin,
                    mechanism_family=mech_fam,
                    arm_id=str(res["arm_id"]),
                    arm_name=str(res.get("arm_name") or res["arm_id"]),
                    arm_commit=str(res.get("arm_commit") or ""),
                    primary_metric=metric,
                    higher_is_better=c.higher_is_better,
                    baseline_score=c.baseline_score,
                    diff_lines=diff_lines,
                    single_change=str(spec.get("single_change") or ""),
                )
                if updated_elite:
                    ledger.log_event(
                        c.campaign_id,
                        "map_elites_hit",
                        f"{res['arm_id']} claimed niche (island={island_id}, {comp_bin}, {mech_fam}) metric={metric:.4f} diff={diff_lines}L",
                        rnum,
                    )
            if c.bandit_enabled and selected_bandit_model:
                evo.record_bandit_outcome(
                    campaign_id=c.campaign_id,
                    model_id=selected_bandit_model,
                    valid=valid,
                    improved=improved,
                    updated_elite=updated_elite,
                )

        if c.num_islands >= 2 and rnum % c.migrate_every_rounds == 0:
            mig = evo.migrate_islands(c.campaign_id, c.num_islands, c.higher_is_better)
            if mig:
                ledger.log_event(c.campaign_id, "island_migration", f"Migrated {mig} elites across {c.num_islands} islands", rnum)

    if not dry_run:
        _try_sync_drover(ledger, c)
        if c.auto_export_labweft:
            try:
                exp = export_labweft_views(c, ledger, evo)
                ledger.log_event(c.campaign_id, "labweft_export", f"Updated {exp['evolution_map_html']}", rnum)
            except Exception as exc:
                ledger.log_event(c.campaign_id, "labweft_export_warn", str(exc)[:300], rnum)

    # Stage 5: Fail-closed reflect & decision
    ledger.update_round(c.campaign_id, rnum, stage="reflect")
    refl = run_thinker(
        build_stage_prompt(c, "reflect", ledger.get_summary(c.campaign_id)),
        backend=c.thinker_backend,
        provider=c.thinker_provider,
        mode=c.thinker_mode,
        cwd=c.repo_cwd,
        dry_run=dry_run,
    )
    raw_decision = ((refl.parsed_json or {}).get("decision") or "").strip().lower()
    if raw_decision not in ("continue", "stop"):
        decision = "stop"
        status_hint = "stopped"
        ledger.log_event(
            c.campaign_id,
            "reflect_fail_closed",
            f"Invalid or missing reflect decision ({raw_decision!r}); defaulting to fail-closed 'stop'",
            rnum,
        )
    else:
        decision = raw_decision
        status_hint = "done"

    ledger.update_round(
        c.campaign_id,
        rnum,
        stage="done" if status_hint == "done" else "stopped",
        reflection_decision=decision,
        reflection_notes=refl.raw_output[:3000],
        finished_at=now_iso(),
    )
    if not dry_run:
        _try_sync_drover(ledger, c)
        # Dual-gate idea-level termination check after each completed round
        if c.termination.enabled:
            sig = detect_termination_signals(
                c.campaign_id,
                db_path=ledger.db_path,
                max_stagnant_rounds=c.termination.max_stagnant_rounds,
                max_stagnant_gpu_hours=c.termination.max_stagnant_gpu_hours,
                min_significant_gain=c.termination.min_significant_gain,
                require_fix_attempt=c.termination.require_fix_attempt_before_stagnation_stop,
                higher_is_better=c.higher_is_better,
            )
            if sig.triggered:
                ledger.log_event(
                    c.campaign_id,
                    "termination_signals_triggered",
                    f"Hard signals triggered: {sig.signals}; convening 3-model review panel",
                    rnum,
                )
                tribunal = run_four_model_termination_review(
                    c.campaign_id,
                    sig,
                    quorum_ratio=c.termination.review_quorum_ratio,
                    min_valid_votes=c.termination.min_valid_review_votes,
                )
                if tribunal.get("approved_transition"):
                    target_st = str(tribunal.get("recommended_state") or "TERMINATED_FALSIFIED")
                    execute_lifecycle_transition(
                        c.campaign_id,
                        target_st,
                        title=c.title,
                        reason_zh=str(tribunal.get("summary_reason_zh") or "；".join(sig.signals)),
                        evidence_summary_zh=json.dumps(sig.to_dict(), ensure_ascii=False),
                        reusable_assets=list(tribunal.get("reusable_assets") or []),
                        merged_into=str(tribunal.get("merged_into") or ""),
                        votes=list(tribunal.get("reviews") or []),
                        paseo_schedule_id=c.termination.paseo_schedule_id,
                        keep_running_above_progress=c.termination.keep_running_above_progress,
                        auto_pause_schedule=c.termination.auto_pause_schedule,
                        notify_feishu=c.termination.notify_feishu,
                        db_path=ledger.db_path,
                    )
                    ledger.upsert_campaign(c, status=target_st.lower())
                    return "stop", target_st.lower()
    return decision, status_hint


def run_holdout_eval(
    c: CampaignContract,
    ledger: ResearchLedger,
    *,
    arm_id: str,
    holdout_id: str,
) -> dict[str, Any]:
    """Single-shot sealed holdout evaluation. Permanently refuses re-evaluation of the same holdout_id."""
    existing = ledger.get_holdout_seal(c.campaign_id, holdout_id)
    if existing:
        raise HoldoutAlreadyUnsealedError(
            f"Holdout '{holdout_id}' for campaign '{c.campaign_id}' was already unsealed at {existing['unsealed_at']} "
            f"for arm '{existing['arm_id']}' (metric={existing['primary_metric']}). Refusing second evaluation."
        )
    if not c.holdout_eval_command:
        raise ValueError("holdout_eval_command is not configured in campaign.yaml")

    arm = ledger.get_arm(arm_id)
    if not arm:
        raise ValueError(f"Arm '{arm_id}' not found in ledger")
    if arm.get("disqualified") or arm.get("is_dry_run") or arm.get("status") != "done":
        raise ValueError(f"Arm '{arm_id}' is not eligible for holdout eval (status={arm.get('status')}, disq={arm.get('disqualified')}, dry_run={arm.get('is_dry_run')})")

    worktree_dir = Path(arm["worktree_path"]) if arm.get("worktree_path") else Path(c.repo_cwd)
    if not worktree_dir.exists():
        raise FileNotFoundError(f"Arm worktree directory does not exist: {worktree_dir}")

    eval_hash_before = hash_paths(worktree_dir, c.frozen_eval_paths)
    run_dir = (worktree_dir / ".rsi_holdout" / holdout_id).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = str(run_dir / "holdout.log")
    metrics_path = str(run_dir / c.metrics_json_filename)

    cmd = c.holdout_eval_command.format(
        arm_id=arm_id,
        arm_name=arm["arm_name"],
        holdout_id=holdout_id,
        worktree_dir=str(worktree_dir),
        run_dir=str(run_dir),
        metrics_json=metrics_path,
        arm_commit=arm.get("arm_commit", ""),
    )
    res = run_local_arm(
        cmd,
        cwd=str(worktree_dir),
        log_path=log_path,
        metrics_json_path=metrics_path,
        timeout_sec=c.arm_timeout_sec,
        early_stop_patterns=c.early_stop_patterns,
        poll_sec=min(c.poll_sec, 2),
        cuda_visible_devices="" if c.gpus_per_arm == 0 else os.environ.get("CUDA_VISIBLE_DEVICES", ""),
    )
    eval_hash_after = hash_paths(worktree_dir, c.frozen_eval_paths)
    if eval_hash_before and eval_hash_after != eval_hash_before:
        raise RuntimeError(f"Frozen eval tampered during holdout run: {eval_hash_before} -> {eval_hash_after}")
    if res["status"] != "done":
        raise RuntimeError(f"Holdout eval failed: {res.get('reason')} | tail={res.get('log_tail', '')[-400:]}")

    metric, parsed = extract_metric_from_json(res.get("metrics_json_text", ""), c.metric_json_key)
    if metric is None:
        raise RuntimeError(f"Holdout eval produced no valid finite float '{c.metric_json_key}' in {metrics_path}")

    seal = ledger.record_holdout_seal(
        campaign_id=c.campaign_id,
        holdout_id=holdout_id,
        arm_id=arm_id,
        arm_commit=str(arm.get("arm_commit") or ""),
        eval_hash=eval_hash_after,
        primary_metric=metric,
        metrics_json=json.dumps(parsed, ensure_ascii=False) if parsed else "",
    )
    ledger.log_event(c.campaign_id, "holdout_unsealed", f"holdout={holdout_id} arm={arm_id} metric={metric}")
    return seal


def run_external_baselines(
    c: CampaignContract,
    ledger: ResearchLedger,
    allocator: GPUAllocator,
    *,
    only_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Execute external paper baselines under the identical frozen evaluation protocol and update the ledger/map."""
    ledger.upsert_campaign(c, status="running", lock_contract=False)
    evo = EvolutionStore(ledger.db_path)
    repo_dir = Path(c.repo_cwd).resolve()
    eval_hash_before = hash_paths(repo_dir, c.frozen_eval_paths)
    is_local_cpu = c.execution_mode == "local_cpu" or (c.gpus_per_arm == 0 and c.execution_mode != "remote_cpu")
    is_remote_cpu = c.execution_mode == "remote_cpu" and c.gpus_per_arm == 0

    results: list[dict[str, Any]] = []
    for idx, eb in enumerate(c.external_baselines, 1):
        if only_ids and eb.id not in only_ids:
            continue
        if not eb.command:
            results.append(
                {
                    "id": eb.id,
                    "paper_name": eb.paper_name,
                    "source_type": eb.source_type,
                    "status": "paper_reported",
                    "scores": eb.scores,
                }
            )
            continue

        arm_id = f"{c.campaign_id}-ext-{eb.id}"
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]+", "_", eb.id).strip("_") or f"ext{idx}"
        lease: GPULease | None = None
        if not is_local_cpu and not is_remote_cpu:
            lease = allocator.acquire(
                c.candidate_hosts,
                campaign_id=c.campaign_id,
                arm_id=arm_id,
                min_free_vram_mb=c.min_free_vram_mb,
                gpus_needed=c.gpus_per_arm,
                ttl_sec=c.arm_timeout_sec + 300,
                mode=c.gpu_lease_mode,
                reserve_free_gpus=c.reserve_free_gpus,
                safety_vram_margin_mb=c.safety_vram_margin_mb,
                prefer_large_vram=c.prefer_large_vram,
            )
            if not lease:
                results.append({"id": eb.id, "paper_name": eb.paper_name, "status": "failed", "reason": "no_non_h_gpu_or_reserve_headroom"})
                continue
        elif is_remote_cpu:
            if not c.candidate_hosts:
                results.append({"id": eb.id, "paper_name": eb.paper_name, "status": "failed", "reason": "no_remote_host"})
                continue
            lease = GPULease(
                lease_id=f"cpu-{arm_id}",
                host=c.candidate_hosts[(idx - 1) % len(c.candidate_hosts)],
                gpu_indices=[],
                campaign_id=c.campaign_id,
                arm_id=arm_id,
            )

        try:
            if is_local_cpu:
                run_dir = (Path(c.worktree_root) / ".ext_baselines" / safe_id).resolve()
                run_dir.mkdir(parents=True, exist_ok=True)
                run_dir_str = str(run_dir)
                log_path = str(run_dir / "run.log")
                metrics_path = str(run_dir / c.metrics_json_filename)
                host_id = "local-cpu"
                gpu_str = ""
            else:
                assert lease is not None
                run_dir_str = f"{c.remote_work_root}/ext_{safe_id}"
                log_path = f"{run_dir_str}/run.log"
                metrics_path = f"{run_dir_str}/{c.metrics_json_filename}"
                host_id = lease.host
                gpu_str = ",".join(map(str, lease.gpu_indices))

            fmt_ctx = {
                "arm_id": arm_id,
                "arm_name": safe_id,
                "baseline_id": eb.id,
                "paper_name": eb.paper_name,
                "round_num": 0,
                "remote_dir": run_dir_str,
                "run_dir": run_dir_str,
                "worktree_dir": str(repo_dir),
                "metrics_json": metrics_path,
                "arm_commit": _git_head(repo_dir) if _is_git_repo(repo_dir) else "",
                "seed": 0,
            }

            parsed_metrics: dict[str, Any] | None = None
            run_res: dict[str, Any] = {"status": "done", "metrics_json_text": "", "log_tail": ""}
            if c.resume_if_metrics_exists and is_local_cpu and Path(metrics_path).is_file():
                raw_txt = Path(metrics_path).read_text(encoding="utf-8", errors="replace")
                _, parsed_metrics = extract_metric_from_json(raw_txt, c.metric_json_key)
                if isinstance(parsed_metrics, dict) and parsed_metrics:
                    run_res = {"status": "done", "metrics_json_text": raw_txt, "log_tail": ""}
                    ledger.log_event(c.campaign_id, "ext_baseline_resumed", f"{arm_id}: reused {metrics_path}")

            if parsed_metrics is None:
                if c.eval_seeds:
                    per_seed_dicts: list[dict[str, Any]] = []
                    for seed in c.eval_seeds:
                        s_metrics = f"{run_dir_str}/metrics_seed_{seed}.json"
                        s_log = f"{run_dir_str}/eval_seed_{seed}.log"
                        s_cmd = eb.command.format(**dict(fmt_ctx, seed=seed, metrics_json=s_metrics))
                        s_res = _dispatch_command(
                            is_local_cpu=is_local_cpu,
                            lease=lease,
                            cmd=s_cmd,
                            cwd=str(repo_dir),
                            log_path=s_log,
                            metrics_path=s_metrics,
                            timeout_sec=c.arm_timeout_sec,
                            early_stop_patterns=c.early_stop_patterns,
                            poll_sec=c.poll_sec,
                            allocator=allocator,
                        )
                        if s_res["status"] != "done":
                            run_res = {"status": s_res["status"], "reason": f"seed_{seed}_failed: {s_res.get('reason','')}", "metrics_json_text": ""}
                            break
                        try:
                            sd = json.loads(s_res.get("metrics_json_text", "") or "{}")
                        except Exception:
                            sd = None
                        if not isinstance(sd, dict) or not sd:
                            run_res = {"status": "failed", "reason": f"seed_{seed}_invalid_json", "metrics_json_text": ""}
                            break
                        per_seed_dicts.append(sd)
                    if run_res["status"] == "done" and per_seed_dicts:
                        parsed_metrics = aggregate_per_seed_metrics(per_seed_dicts, c.benchmarks, primary_key=c.metric_json_key)
                        agg_txt = json.dumps(parsed_metrics, ensure_ascii=False, indent=2)
                        if is_local_cpu:
                            Path(metrics_path).write_text(agg_txt, encoding="utf-8")
                        run_res = {"status": "done", "metrics_json_text": agg_txt, "log_tail": ""}
                else:
                    cmd = eb.command.format(**fmt_ctx)
                    run_res = _dispatch_command(
                        is_local_cpu=is_local_cpu,
                        lease=lease,
                        cmd=cmd,
                        cwd=str(repo_dir),
                        log_path=log_path,
                        metrics_path=metrics_path,
                        timeout_sec=c.arm_timeout_sec,
                        early_stop_patterns=c.early_stop_patterns,
                        poll_sec=c.poll_sec,
                        allocator=allocator,
                    )

            eval_hash_after = hash_paths(repo_dir, c.frozen_eval_paths)
            if eval_hash_before and eval_hash_after != eval_hash_before:
                reason = f"frozen_eval_tampered_during_ext_baseline: {eval_hash_before} -> {eval_hash_after}"
                ledger.record_arm(
                    arm_id=arm_id,
                    campaign_id=c.campaign_id,
                    round_num=0,
                    arm_name=eb.paper_name,
                    is_baseline=True,
                    single_change=f"外部对比论文同口径重跑（{eb.venue_year or 'external'}）",
                    status="failed",
                    disqualified=True,
                    failure_reason=reason,
                )
                results.append({"id": eb.id, "paper_name": eb.paper_name, "status": "failed", "reason": reason})
                continue

            metric, extracted = extract_metric_from_json(run_res.get("metrics_json_text", ""), c.metric_json_key)
            if parsed_metrics is None:
                parsed_metrics = extracted if isinstance(extracted, dict) else {}
            if isinstance(parsed_metrics, dict):
                parsed_metrics["_external_baseline_id"] = eb.id
                parsed_metrics["_external_paper_name"] = eb.paper_name

            mb_eval = evaluate_multi_benchmarks(parsed_metrics or {}, c.benchmarks, aggregation=c.benchmark_aggregation) if (c.benchmarks and run_res["status"] == "done") else {"enabled": False}
            if mb_eval.get("enabled") and metric is None and mb_eval.get("aggregate_score") is not None:
                metric = float(mb_eval["aggregate_score"])
            aux_str = _format_multi_bench_aux(mb_eval)
            status = run_res["status"]
            reason = "" if status == "done" else str(run_res.get("reason", "execution_failed"))
            if status == "done" and metric is None and not mb_eval.get("per_benchmark"):
                status = "failed"
                reason = "missing_external_baseline_metrics"

            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=0,
                arm_name=eb.paper_name,
                is_baseline=True,
                single_change=f"外部对比论文同口径重跑（{eb.venue_year or 'external'}）",
                host_id=host_id,
                gpu_indices=gpu_str,
                status=status,
                primary_metric=metric if status == "done" else None,
                aux_metric=aux_str,
                log_path=log_path,
                eval_hash_before=eval_hash_before,
                eval_hash_after=eval_hash_after,
                metrics_json=json.dumps(parsed_metrics, ensure_ascii=False) if parsed_metrics else "",
                failure_reason=reason,
            )
            results.append(
                {
                    "id": eb.id,
                    "arm_id": arm_id,
                    "paper_name": eb.paper_name,
                    "source_type": "rerun_same_protocol",
                    "status": status,
                    "primary_metric": metric if status == "done" else None,
                    "per_benchmark": {k: v.get("value") for k, v in (mb_eval.get("per_benchmark") or {}).items()},
                    "reason": reason,
                }
            )
        finally:
            if lease is not None and lease.gpu_indices:
                allocator.release(arm_id)

    snap = ledger.get_summary(c.campaign_id, include_dry_run=False)
    matrix = build_external_comparison_matrix(
        c.benchmarks,
        c.external_baselines,
        our_baseline_name=c.baseline_arm,
        our_arms=snap["arms"],
        higher_is_better_default=c.higher_is_better,
    )
    if c.auto_export_labweft:
        try:
            export_labweft_views(c, ledger, evo)
        except Exception as exc:
            ledger.log_event(c.campaign_id, "labweft_export_warn", str(exc)[:300])
    return {"campaign_id": c.campaign_id, "results": results, "comparison_matrix": matrix}


def adopt_in_flight_arm(
    c: CampaignContract,
    ledger: ResearchLedger,
    *,
    host: str,
    pid: int,
    log_path: str,
    metrics_json_path: str,
    arm_name: str = "",
    arm_id: str = "",
    single_change: str = "",
    hypothesis: str = "",
    progress_jsonl_path: str = "",
    round_num: int = 0,
    allow_kill: bool = False,
    wait: bool = True,
    timeout_sec: int = 0,
    poll_sec: int = 0,
) -> dict[str, Any]:
    """Attach to an already-running external experiment (local or WAM-4090 SSH) without spawning duplicates."""
    ledger.upsert_campaign(c, status="running", lock_contract=False)
    evo = EvolutionStore(ledger.db_path)
    aid = arm_id or f"{c.campaign_id}-adopted-{int(time.time())}"
    aname = arm_name or f"adopted_{pid}"
    host_label = host or "local-cpu"

    ledger.record_arm(
        arm_id=aid,
        campaign_id=c.campaign_id,
        round_num=round_num,
        arm_name=aname,
        hypothesis=hypothesis,
        single_change=single_change or f"接管外部运行中实验 (host={host_label}, pid={pid})",
        host_id=host_label,
        status="running",
        log_path=log_path,
    )
    ledger.log_event(c.campaign_id, "arm_adopted", f"{aid}: attached to host={host_label} pid={pid} log={log_path}", round_num)

    if not wait:
        return {"arm_id": aid, "arm_name": aname, "status": "running", "adopted": True, "pid": pid, "host": host_label}

    pruner = (
        ASHAOnlinePruner(
            CurveStore(ledger.db_path),
            c.curve_pruning,
            campaign_id=c.campaign_id,
            arm_id=aid,
            default_metric_key=c.metric_json_key,
        )
        if c.curve_pruning.enabled
        else None
    )

    watch_res = watch_adopted_arm(
        host=host,
        pid=pid,
        log_path=log_path,
        metrics_json_path=metrics_json_path,
        progress_jsonl_path=progress_jsonl_path,
        curve_check_fn=pruner.check if pruner else None,
        early_stop_patterns=c.early_stop_patterns,
        timeout_sec=timeout_sec or c.arm_timeout_sec,
        poll_sec=poll_sec or c.poll_sec,
        allow_kill=allow_kill,
    )

    status = watch_res["status"]
    failure_reason = "" if status == "done" else str(watch_res.get("reason") or "")
    metric, parsed_metrics = extract_metric_from_json(watch_res.get("metrics_json_text", ""), c.metric_json_key)
    if metric is None and c.allow_log_regex_fallback:
        metric = parse_metric_regex(watch_res.get("log_tail", ""), c.metric_regex)

    mb_eval = (
        evaluate_multi_benchmarks(parsed_metrics or {}, c.benchmarks, aggregation=c.benchmark_aggregation)
        if (c.benchmarks and status == "done")
        else {"enabled": False}
    )
    if mb_eval.get("enabled"):
        if isinstance(parsed_metrics, dict):
            parsed_metrics["_multi_benchmark"] = mb_eval
        if metric is None and mb_eval.get("aggregate_score") is not None:
            metric = float(mb_eval["aggregate_score"])
        if not mb_eval.get("guard_passed", True):
            reasons = list(mb_eval.get("floor_violations") or []) + list(mb_eval.get("regression_violations") or [])
            if mb_eval.get("missing_benchmarks"):
                reasons.append("缺失测试集: " + ", ".join(mb_eval["missing_benchmarks"]))
            status = "failed"
            failure_reason = "multi_benchmark_guard_failed: " + "；".join(reasons)

    if status == "done" and metric is None:
        status = "failed"
        failure_reason = f"missing_or_invalid_metric (expected '{c.metric_json_key}' in {metrics_json_path})"

    # Visual gate for local adopted jobs
    if status == "done" and c.visual_gate.enabled and host.strip().lower() in ("", "local", "localhost", "local-cpu"):
        search_dirs = [Path(metrics_json_path).resolve().parent, Path(log_path).resolve().parent]
        vg_res = run_visual_gate(search_dirs, c.visual_gate, arm_label=aname, cwd=str(c.repo_cwd))
        if isinstance(parsed_metrics, dict):
            parsed_metrics["_visual_gate"] = vg_res
        if not vg_res["passed"] and c.visual_gate.block_on_fail:
            status = "failed"
            failure_reason = f"visual_gate_failed: {vg_res.get('summary_zh', '视觉门禁未通过')}"

    aux_str = _format_multi_bench_aux(mb_eval)
    delta = format_delta(metric, float(c.baseline_score), c.higher_is_better) if (status == "done" and metric is not None and c.baseline_score is not None) else ""
    ledger.record_arm(
        arm_id=aid,
        campaign_id=c.campaign_id,
        round_num=round_num,
        arm_name=aname,
        hypothesis=hypothesis,
        single_change=single_change or f"接管外部运行中实验 (host={host_label}, pid={pid})",
        host_id=host_label,
        status=status,
        primary_metric=metric if status == "done" else None,
        aux_metric=aux_str,
        delta_vs_baseline=delta,
        log_path=log_path,
        metrics_json=json.dumps(parsed_metrics, ensure_ascii=False) if parsed_metrics else "",
        failure_reason=failure_reason,
    )

    if status == "done" and metric is not None and c.evolution_enabled:
        evo.update_elite(
            campaign_id=c.campaign_id,
            island_id=0,
            complexity_bin="moderate",
            mechanism_family=classify_mechanism_family({"single_change": single_change, "hypothesis": hypothesis}),
            arm_id=aid,
            arm_name=aname,
            arm_commit="",
            primary_metric=metric,
            higher_is_better=c.higher_is_better,
            baseline_score=c.baseline_score,
            diff_lines=0,
            single_change=single_change or aname,
        )
    if c.auto_export_labweft:
        try:
            export_labweft_views(c, ledger, evo)
        except Exception:
            pass
    return {
        "arm_id": aid,
        "arm_name": aname,
        "status": status,
        "primary_metric": metric if status == "done" else None,
        "aux_metric": aux_str,
        "delta_vs_baseline": delta,
        "reason": failure_reason,
    }


def _try_sync_drover(ledger: ResearchLedger, c: CampaignContract) -> None:
    try:
        ledger.sync_to_drover(c)
    except Exception as exc:
        ledger.log_event(c.campaign_id, "drover_sync_warn", str(exc)[:300])


def cmd_gpu_probe(args: argparse.Namespace) -> None:
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] if args.hosts else discover_allowed_hosts()
    gpus = probe_cluster(hosts, timeout=args.timeout)
    if args.json:
        print(json.dumps([g.__dict__ for g in gpus], indent=2))
        return
    if not gpus:
        print("No reachable non-H GPUs.")
        return
    print(f"{'HOST':<12} {'GPU':<4} {'NAME':<26} {'FREE/TOTAL (MB)':<18} {'UTIL':<6} {'SELF/OTHER':<10}")
    for g in gpus:
        print(
            f"{g.host:<12} {g.index:<4} {g.name[:25]:<26} {g.free_mb:>6}/{g.total_mb:<10} "
            f"{g.util_pct:>3}%   {g.self_pids}/{g.other_pids}"
        )


def _enforce_gpu_lease_gates(args: argparse.Namespace) -> None:
    """Code-level hard gate before GPU lease acquisition: blocks stopped/paused campaigns & unverified new campaigns."""
    cid = (args.campaign or "").strip()
    if not cid:
        return
    if not getattr(args, "force_lifecycle", False):
        lc = LifecycleStore(db_path=Path(args.db), portfolio_dir=DEFAULT_PORTFOLIO_DIR)
        runnable, st, reason = lc.is_runnable(cid)
        if not runnable:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "blocked_by": "lifecycle_gate",
                        "campaign_id": cid,
                        "state": st,
                        "reason": f"课题 `{cid}` 当前处于非可运行生命周期 `{st}`（{reason}），硬拦截 GPU 领卡。",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            raise SystemExit(3)

    if not getattr(args, "skip_protocol_gate", False) and not getattr(args, "fast_probe", False):
        cdir = DEFAULT_CAMPAIGNS_ROOT / cid
        if cdir.is_dir():
            cy: dict[str, Any] = {}
            cy_p = cdir / "campaign.yaml"
            if cy_p.is_file():
                try:
                    import yaml as _yaml
                    cy = _yaml.safe_load(cy_p.read_text(encoding="utf-8", errors="ignore")) or {}
                except Exception:
                    cy = {}
            if _is_deep_survey_enforced(cdir, cy):
                pc_p = cdir / "protocol_check.json"
                pc_ok = False
                if pc_p.is_file():
                    try:
                        pc_ok = bool(json.loads(pc_p.read_text(encoding="utf-8")).get("passed"))
                    except Exception:
                        pc_ok = False
                if not pc_ok:
                    readiness = inspect_deep_survey_readiness(cdir)
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "blocked_by": "stage0_protocol_gate",
                                "campaign_id": cid,
                                "survey_ready": readiness.get("survey_ready"),
                                "pre_kickoff_passed": readiness.get("pre_kickoff_passed"),
                                "reason": (
                                    "新课题领卡前必须先通过大调研（≥20篇全文+code_audit）-> pre-kickoff-review -> protocol-check！"
                                    "若仅作极小单卡烟测，可显式传 --fast-probe。"
                                ),
                                "blocks": readiness.get("blocks") or ["缺少 protocol_check.json (passed=true)"],
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    raise SystemExit(3)


def cmd_gpu_lease(args: argparse.Namespace) -> None:
    alloc = GPUAllocator(Path(args.db))
    act = args.action
    if act == "list":
        print(json.dumps({"active_leases": alloc.active_leases()}, ensure_ascii=False, indent=2))
        return
    if act == "release":
        if not args.arm:
            raise SystemExit("--arm is required for release")
        alloc.release(args.arm)
        print(json.dumps({"released": args.arm, "ok": True}, ensure_ascii=False))
        return
    if act == "set-pid":
        if not args.arm or not args.pid:
            raise SystemExit("--arm and --pid are required for set-pid")
        alloc.set_remote_pid(args.arm, int(args.pid))
        print(json.dumps({"ok": True, "arm": args.arm, "remote_pid": int(args.pid)}, ensure_ascii=False))
        return
    if act == "reap":
        res = alloc.reap_dead_leases(check_ssh_pids=(not args.no_ssh_check))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if act == "run":
        if not args.campaign or not args.arm or not args.remote_cmd:
            raise SystemExit("--campaign, --arm, and --remote-cmd are required for run")
        _enforce_gpu_lease_gates(args)
        hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] if args.hosts else discover_allowed_hosts()
        mode = (args.mode or "exclusive").strip().lower().replace("-", "_")
        if args.exclusive:
            mode = "exclusive"
        lease = alloc.acquire(
            hosts,
            campaign_id=args.campaign,
            arm_id=args.arm,
            min_free_vram_mb=args.min_vram,
            gpus_needed=args.gpus,
            ttl_sec=args.ttl,
            mode=mode,
            reserve_free_gpus=args.reserve_free,
            safety_vram_margin_mb=args.safety_vram_margin,
            prefer_large_vram=args.prefer_large_vram,
            max_self_procs_per_gpu=args.max_self_procs_per_gpu,
        )
        if not lease:
            print(json.dumps(alloc.last_acquire_diag or {"ok": False, "reason": "no eligible non-H GPU"}, ensure_ascii=False, indent=2))
            raise SystemExit(2)
        cuda_vis = ",".join(map(str, lease.gpu_indices))
        log_path = args.log_path or f"/tmp/wqz_{args.arm}.log"
        remote_wrap = (
            f"CUDA_VISIBLE_DEVICES={cuda_vis} nohup bash -lc {shlex.quote(args.remote_cmd)} "
            f"> {shlex.quote(log_path)} 2>&1 < /dev/null & echo $!"
        )
        try:
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", lease.host, remote_wrap],
                text=True,
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0:
                alloc.release(args.arm, status="launch_failed")
                raise RuntimeError(f"SSH launch failed on {lease.host}: {proc.stderr.strip()}")
            pid_line = (proc.stdout.strip().splitlines() or [""])[-1].strip()
            pid = int(pid_line) if pid_line.isdigit() else 0
            if pid > 0:
                alloc.set_remote_pid(args.arm, pid)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "lease_id": lease.lease_id,
                        "host": lease.host,
                        "gpu_indices": lease.gpu_indices,
                        "cuda_visible_devices": cuda_vis,
                        "remote_pid": pid,
                        "log_path": log_path,
                        "campaign_id": lease.campaign_id,
                        "arm_id": lease.arm_id,
                        "lease_mode": lease.lease_mode,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        except Exception:
            alloc.release(args.arm, status="launch_failed")
            raise
    if act == "acquire":
        if not args.campaign or not args.arm:
            raise SystemExit("--campaign and --arm are required for acquire")
        _enforce_gpu_lease_gates(args)
        hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] if args.hosts else discover_allowed_hosts()
        mode = (args.mode or "").strip().lower().replace("-", "_")
        if not mode:
            mode = "exclusive"
        if args.exclusive:
            mode = "exclusive"
        lease = alloc.acquire(
            hosts,
            campaign_id=args.campaign,
            arm_id=args.arm,
            min_free_vram_mb=args.min_vram,
            gpus_needed=args.gpus,
            ttl_sec=args.ttl,
            mode=mode,
            reserve_free_gpus=args.reserve_free,
            safety_vram_margin_mb=args.safety_vram_margin,
            prefer_large_vram=args.prefer_large_vram,
            max_self_procs_per_gpu=args.max_self_procs_per_gpu,
        )
        if not lease:
            diag = alloc.last_acquire_diag or {
                "ok": False,
                "reason": "no eligible non-H GPU available",
                "fallback_hint": "colab_or_queue",
            }
            print(json.dumps(diag, ensure_ascii=False, indent=2))
            raise SystemExit(2)
        print(
            json.dumps(
                {
                    "ok": True,
                    "lease_id": lease.lease_id,
                    "host": lease.host,
                    "gpu_indices": lease.gpu_indices,
                    "cuda_visible_devices": ",".join(map(str, lease.gpu_indices)),
                    "campaign_id": lease.campaign_id,
                    "arm_id": lease.arm_id,
                    "lease_mode": lease.lease_mode,
                    "reserved_vram_mb": lease.reserved_vram_mb,
                    "pid_warning": "强烈建议改用 `gpu-lease run --remote-cmd ...` 自动绑定 PID；若手动起进程请在 30 分钟内执行 `gpu-lease set-pid --arm ... --pid ...`，否则将被自动回收。",
                    "diag": alloc.last_acquire_diag,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    raise SystemExit(f"Unsupported gpu-lease action: {act}")


def cmd_status(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    alloc = GPUAllocator(Path(args.db))
    snap = ledger.get_summary(c.campaign_id, include_dry_run=args.include_dry_run)
    out = {
        "campaign_id": c.campaign_id,
        "title": c.title,
        "execution_mode": c.execution_mode,
        "gpus_per_arm": c.gpus_per_arm,
        "max_parallel_arms": c.max_parallel_arms,
        "contract_hash": c.contract_hash,
        "locked_contract_hash": ledger.get_locked_contract_hash(c.campaign_id),
        "fingerprints": c.fingerprints,
        "ledger": snap,
        "active_gpu_leases": alloc.active_leases(),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_run(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    alloc = GPUAllocator(Path(args.db))
    max_r = args.max_rounds or c.max_rounds
    final_status = "done"
    for i in range(max_r):
        c = load_campaign(Path(args.campaign_dir))
        decision, status_hint = run_one_round(
            c,
            ledger,
            alloc,
            dry_run=args.dry_run,
            skip_survey=(i > 0 and not args.survey_every_round),
            allow_contract_drift=args.allow_contract_drift,
        )
        print(f"[RSI] campaign={c.campaign_id} round={i+1}/{max_r} contract={c.contract_hash} decision={decision} status={status_hint}")
        if status_hint == "stopped":
            final_status = "stopped"
        if decision == "stop":
            break
    ledger.upsert_campaign(c, status=final_status)
    if not args.dry_run:
        _try_sync_drover(ledger, c)


def cmd_holdout_eval(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    seal = run_holdout_eval(c, ledger, arm_id=args.arm_id, holdout_id=args.holdout_id)
    print(json.dumps(seal, ensure_ascii=False, indent=2))


def cmd_evolve_status(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    evo = EvolutionStore(Path(args.db))
    out = {
        "campaign_id": c.campaign_id,
        "map_elites": evo.get_map_elites(c.campaign_id),
        "bandit_stats": evo.get_bandit_stats(c.campaign_id),
        "novelty_rejections": evo.get_novelty_rejections(c.campaign_id),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_export_labweft(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    evo = EvolutionStore(Path(args.db))
    out_dir = Path(args.output_dir) if args.output_dir else None
    res = export_labweft_views(c, ledger, evo, output_dir=out_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_radar(args: argparse.Namespace) -> None:
    res = run_domain_radar(
        args.domain,
        Path(args.output_dir),
        model_spec=args.model,
        min_novelty_ratio=args.min_novelty_ratio,
        safety_cap=args.safety_cap,
        offline_only=args.offline,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_verify(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    evo = EvolutionStore(Path(args.db))
    res = run_independent_verification(
        c,
        ledger,
        evo,
        target_arm_id=args.arm_id,
        bundle_dir=Path(args.bundle_dir) if args.bundle_dir else None,
        generator_model=args.generator_model,
        use_llm_verifiers=not args.no_llm,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_write(args: argparse.Namespace) -> None:
    res = run_paper_pipeline(
        Path(args.verified_dir),
        Path(args.output_dir),
        domain_query=args.domain,
        target_venue=args.venue,
        venue_profile=args.venue_profile,
        radar_report_path=Path(args.radar_report) if args.radar_report else None,
        writer_model=args.writer,
        polisher_model=args.polisher,
        language=args.lang,
        compile_pdf=not args.no_pdf,
        publish_feishu=not args.no_feishu,
        publish_github=not args.no_github,
        github_repo_name=args.github_repo,
        campaign_id=args.campaign,
        feishu_folder_token=args.feishu_folder,
        notify_feishu_im=args.notify,
        run_reviewers=not args.no_review,
        max_review_rounds=args.max_review_rounds,
        skip_prewrite_gate=args.skip_prewrite_gate,
        offline_demo=args.offline_demo,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_compile_pdf(args: argparse.Namespace) -> None:
    res = compile_markdown_to_pdf(
        Path(args.md_path),
        Path(args.output) if args.output else None,
        title=args.title,
        figures_dir=Path(args.figures_dir) if args.figures_dir else None,
        layout=args.layout,
        keep_html=args.keep_html,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_publish_feishu(args: argparse.Namespace) -> None:
    res = publish_document_to_feishu(
        Path(args.input_path),
        title=args.title,
        campaign_id=args.campaign,
        folder_token=args.folder_token,
        compile_pdf=not args.no_pdf,
        import_docx=not args.pdf_only,
        layout=args.layout,
        figures_dir=Path(args.figures_dir) if args.figures_dir else None,
        notify_im=args.notify,
        identity=args.identity,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_notify(args: argparse.Namespace) -> None:
    links: list[tuple[str, str]] = []
    for item in args.link or []:
        if "=" in item:
            lbl, url = item.split("=", 1)
            links.append((lbl.strip(), url.strip()))
        elif item.strip().startswith(("http://", "https://")):
            links.append(("查看详情", item.strip()))
    if args.raw_markdown:
        res = send_channel_markdown(
            args.channel,
            args.raw_markdown,
            thread_key=args.thread_key,
            idempotency_key=args.idempotency_key,
            dry_run=args.dry_run,
        )
    else:
        res = send_human_brief(
            channel=args.channel,
            topic=args.topic,
            summary=args.summary,
            reporter=args.reporter,
            badge=args.badge,
            bullets=args.bullet or [],
            action=args.action,
            links=links,
            thread_key=args.thread_key,
            idempotency_key=args.idempotency_key,
            dry_run=args.dry_run,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_github_sync(args: argparse.Namespace) -> None:
    res = sync_auto_research_repo(
        owner=args.owner,
        repo_name=args.repo,
        workspace_root=Path(args.workspace_root),
        campaigns_root=Path(args.campaigns_root) if args.campaigns_root else None,
        commit_message=args.message,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_publish_paper_repo(args: argparse.Namespace) -> None:
    res = publish_paper_repo(
        args.campaign_id,
        paper_dir=Path(args.paper_dir) if args.paper_dir else None,
        code_dir=Path(args.code_dir) if args.code_dir else None,
        title=args.title,
        repo_name=args.repo_name,
        owner=args.owner,
        private=not args.public,
        workspace_root=Path(args.workspace_root),
        campaigns_root=Path(args.campaigns_root) if args.campaigns_root else None,
        sync_monorepo_index=not args.no_sync_index,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_eval_baselines(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    alloc = GPUAllocator(Path(args.db))
    only = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else None
    res = run_external_baselines(c, ledger, alloc, only_ids=only)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_visual_check(args: argparse.Namespace) -> None:
    globs = [g.strip() for g in args.globs.split(",") if g.strip()] if args.globs else ["*.png", "*.jpg", "*.jpeg", "*.webp", "figures/*.png", "rollouts/*.png"]
    vcfg = VisualGateConfig(
        enabled=True,
        artifact_globs=globs,
        min_images=args.min_images,
        vlm_enabled=args.vlm,
        vlm_model=args.vlm_model,
        criteria_zh=args.criteria or VisualGateConfig.criteria_zh,
    )
    res = run_visual_gate([Path(args.target_dir)], vcfg, arm_label=args.label or Path(args.target_dir).name, cwd=args.target_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_collect_data(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    alloc = GPUAllocator(Path(args.db))
    res = run_data_collection_round(c, ledger, alloc, round_num=args.round_num, policy_ckpt=args.policy_ckpt)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_adopt_arm(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    res = adopt_in_flight_arm(
        c,
        ledger,
        host=args.host,
        pid=args.pid,
        log_path=args.log_path,
        metrics_json_path=args.metrics_json,
        arm_name=args.arm_name,
        arm_id=args.arm_id,
        single_change=args.single_change,
        hypothesis=args.hypothesis,
        progress_jsonl_path=args.progress_jsonl,
        round_num=args.round_num,
        allow_kill=args.allow_kill,
        wait=not args.no_wait,
        timeout_sec=args.timeout_sec,
        poll_sec=args.poll_sec,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_merge_tracks(args: argparse.Namespace) -> None:
    res = synthesize_multi_track_bundle(
        [Path(p) for p in args.verified_dirs],
        Path(args.output_dir),
        paper_title=args.title,
        allow_revise_tracks=not args.strict_pass_only,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_write_multi(args: argparse.Namespace) -> None:
    out_dir = Path(args.output_dir).resolve()
    merged_dir = out_dir / "_merged_evidence"
    mres = synthesize_multi_track_bundle(
        [Path(p) for p in args.verified_dirs],
        merged_dir,
        paper_title=args.title,
        allow_revise_tracks=not args.strict_pass_only,
    )
    wres = run_paper_pipeline(
        merged_dir,
        out_dir,
        domain_query=args.domain,
        target_venue=args.venue,
        venue_profile=args.venue_profile,
        radar_report_path=Path(args.radar_report) if args.radar_report else None,
        writer_model=args.writer,
        polisher_model=args.polisher,
        language=args.lang,
        compile_pdf=not args.no_pdf,
        publish_feishu=not args.no_feishu,
        publish_github=not args.no_github,
        github_repo_name=args.github_repo,
        campaign_id=args.campaign,
        feishu_folder_token=args.feishu_folder,
        notify_feishu_im=args.notify,
        run_reviewers=not args.no_review,
        max_review_rounds=args.max_review_rounds,
        skip_prewrite_gate=args.skip_prewrite_gate,
        offline_demo=args.offline_demo,
    )
    print(json.dumps({"merged_bundle": mres, "paper": wres}, ensure_ascii=False, indent=2))


def cmd_ideate(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    evo = EvolutionStore(Path(args.db))
    summary = ledger.get_summary(c.campaign_id)
    extra = evo.format_map_elites_context(c.campaign_id, c.num_islands)
    prompt = build_stage_prompt(c, "propose", summary, extra=extra)
    res = ideate_multi_model(
        prompt,
        c.ideation_models,
        ideas_per_model=args.ideas_per_model or c.ideas_per_model,
        synthesizer_model=f"{c.thinker_provider}:{c.thinker_model}",
        max_arms=args.max_arms or c.arms_per_round,
        cwd=c.repo_cwd,
        thinker_fn=run_thinker,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_synthesize(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    summary = ledger.get_summary(c.campaign_id, include_dry_run=args.include_dry_run)
    print(build_global_ablation_synthesis(c, summary, stage="propose"))


def cmd_code_check(args: argparse.Namespace) -> None:
    wt = Path(args.worktree_dir).resolve()
    changed = _git_changed_files(wt) if _is_git_repo(wt) else [p.relative_to(wt).as_posix() for p in wt.rglob("*.py") if "__pycache__" not in p.parts]
    cfg = PreRunCodeCheckConfig(
        enabled=True,
        llm_diff_check=not args.no_llm,
        reviewer_model=args.reviewer,
        timeout_sec=args.timeout,
        max_fix_attempts=0,  # CLI check is read-only & fast
    )
    res = run_pre_run_code_check(
        wt,
        changed,
        {"single_change": args.change, "hypothesis": args.hypothesis},
        cfg,
        writer_provider=args.writer_provider,
        parent_commit=args.parent_commit,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_compete(args: argparse.Namespace) -> None:
    act = args.compete_action
    cdir = Path(args.campaign_dir)
    if act == "init":
        epaths = [x.strip() for x in (args.eval_path or []) if x.strip()]
        res = init_competition(
            cdir,
            title=args.title,
            metric_name=args.metric,
            higher_is_better=not args.lower_is_better,
            eval_paths=epaths,
            repo_cwd=args.repo_cwd,
            baseline_score=args.baseline_score,
            target_score=args.target_score,
            min_rel_gain_notify=args.min_rel_gain,
            secondary_metric=args.secondary_metric,
            primary_split=args.primary_split,
            min_secondary_for_sota=args.min_secondary_for_sota,
            deadline=args.deadline,
            official_interface=args.official_interface,
        )
    elif act == "audit-spec":
        res = audit_spec(
            cdir,
            legal_observations=[x.strip() for x in (args.legal_obs or []) if x.strip()],
            action_space=args.action_space,
            randomization_bounds=args.randomization_bounds,
            time_budget=args.time_budget,
            phase_strategy=args.phase_strategy,
            official_e2e_cmd=args.official_e2e_cmd,
            forbidden_cheats=[x.strip() for x in (args.forbidden_cheat or []) if x.strip()],
            notes=args.notes,
        )
    elif act == "route":
        res = manage_route(
            cdir,
            route_id=args.route,
            status=args.route_status,
            paradigm=args.paradigm,
            gpu_quota=args.gpu_quota,
            target_buckets=[x.strip() for x in (args.target_bucket or []) if x.strip()],
            entry_cmd=args.entry_cmd,
            notes=args.notes,
        )
    elif act == "record":
        bd = None
        if args.breakdown_json:
            bd = json.loads(args.breakdown_json)
        res = record_attempt(
            cdir,
            name=args.name,
            score=args.score,
            change=args.change,
            route=args.route,
            stage=args.stage,
            eval_split=args.eval_split,
            secondary_score=args.secondary_score,
            breakdown=bd,
            error_bucket=args.bucket,
            artifact_path=args.artifact,
            denominator=args.denominator,
            repro_cmd=args.repro_cmd,
            notes=args.notes,
            notify=args.notify,
        )
    elif act == "watch-add":
        res = register_watch_job(
            cdir,
            arm_id=args.arm,
            host=args.host,
            pid=args.pid,
            log_path=args.log_path,
            gpu_index=args.gpu_index,
            route=args.route,
            zero_score_regex=args.zero_score_regex,
            episode_line_regex=args.episode_line_regex,
            max_zero_streak=args.max_zero_streak,
            max_stale_sec=args.max_stale_sec,
        )
    elif act == "watchdog":
        res = run_watchdog(
            cdir,
            db_path=Path(args.db),
            apply=args.apply,
            max_stale_sec=args.max_stale_sec,
            max_zero_streak=args.max_zero_streak,
        )
    elif act == "rethink":
        res = rethink_solutions(
            cdir,
            focus=args.focus,
            timeout_sec=args.timeout,
            offline_demo=args.offline_demo,
        )
    elif act == "race":
        rids = [x.strip() for x in (args.routes or "").split(",") if x.strip()] if args.routes else None
        res = race_competition_routes(
            cdir,
            route_ids=rids,
            max_workers=args.max_workers,
            model_spec=args.model,
            max_self_procs_per_gpu=args.max_self_procs_per_gpu,
            dry_run=args.dry_run,
        )
    elif act == "pack":
        res = pack_submission(
            cdir,
            source_path=Path(args.source),
            label=args.label,
            repro_cmd=args.repro_cmd,
            denominator=args.denominator,
            require_e2e=args.require_e2e,
            e2e_log=args.e2e_log,
            visual_verified=args.visual_verified,
            notify=args.notify,
        )
    else:
        res = get_competition_status(cdir)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_eng_review(args: argparse.Namespace) -> None:
    files = [x.strip() for x in (args.files or "").split(",") if x.strip()] if args.files else None
    artifact_summary = args.artifacts or ""
    if artifact_summary and Path(artifact_summary).is_file():
        artifact_summary = Path(artifact_summary).read_text(encoding="utf-8", errors="replace")[:4000]
    res = run_engineering_review(
        Path(args.target_dir),
        base_ref=args.base,
        explicit_files=files,
        focus=args.focus,
        requirement=args.requirement,
        output_dir=Path(args.output_dir) if args.output_dir else None,
        timeout_sec=args.timeout,
        offline_demo=args.offline_demo,
        review_round=args.round,
        max_rounds=args.max_rounds,
        artifact_summary=artifact_summary,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("approved"):
        raise SystemExit(2)


def cmd_eng_rethink(args: argparse.Namespace) -> None:
    files = [x.strip() for x in (args.files or "").split(",") if x.strip()] if args.files else None
    res = run_engineering_rethink(
        Path(args.target_dir),
        requirement=args.requirement,
        symptom=args.symptom,
        explicit_files=files,
        output_dir=Path(args.output_dir) if args.output_dir else None,
        timeout_sec=args.timeout,
        offline_demo=args.offline_demo,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_curate_ideas(args: argparse.Namespace) -> None:
    apply_lc = not getattr(args, "no_apply_lifecycle", False)
    res = run_idea_curation(
        Path(args.campaigns_root),
        Path(args.output_dir),
        active_days=args.active_days,
        offline_demo=args.offline_demo,
        auto_apply_lifecycle=apply_lc,
        db_path=Path(args.db),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_apply_curation(args: argparse.Namespace) -> None:
    res = apply_latest_curation_decisions(
        Path(args.campaigns_root),
        Path(args.portfolio_dir),
        db_path=Path(args.db),
        notify_feishu=args.notify_feishu,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_deep_survey(args: argparse.Namespace) -> None:
    repos = [x.strip() for x in (args.repos or "").split(",") if x.strip()]
    res = run_deep_survey(
        args.domain_query,
        domain_slug=args.domain,
        output_dir=Path(args.output_dir) if args.output_dir else None,
        domain_kb_root=Path(args.kb_root),
        refs_root=Path(args.refs_root),
        min_papers=args.min_papers,
        max_papers=args.max_papers,
        max_workers=args.max_workers,
        batch_size=args.batch_size,
        incremental=args.incremental,
        incremental_add=args.incremental_add,
        explicit_repos=repos or None,
        safety_cap=args.safety_cap,
        offline_demo=args.offline_demo,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_pre_kickoff_review(args: argparse.Namespace) -> None:
    res = run_pre_kickoff_review(
        Path(args.campaign_dir),
        proposal_path=Path(args.proposal) if args.proposal else None,
        domain_kb_root=Path(args.kb_root),
        min_papers=args.min_papers,
        offline_demo=args.offline_demo,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("passed"):
        raise SystemExit(2)


def cmd_compact_handoffs(args: argparse.Namespace) -> None:
    res = compact_bloated_handoffs(Path(args.campaigns_root), max_bytes=args.max_bytes)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_sync_reusable_assets(args: argparse.Namespace) -> None:
    res = sync_reusable_assets_registry(db_path=Path(args.db), domain_kb_root=Path(args.kb_root))
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_sync_cards(args: argparse.Namespace) -> None:
    res = sync_all_status_cards(
        Path(args.campaigns_root),
        db_path=Path(args.db),
        portfolio_dir=Path(args.portfolio_dir),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_protocol_check(args: argparse.Namespace) -> None:
    res = run_protocol_check(
        Path(args.campaign_dir),
        proposal_path=Path(args.proposal) if args.proposal else None,
        auditor_model=args.auditor_model,
        stage=args.stage,
        offline_demo=args.offline_demo,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("passed"):
        raise SystemExit(2)


def cmd_lab_meeting(args: argparse.Namespace) -> None:
    if args.all_active:
        res = run_all_active_lab_meetings(
            Path(args.campaigns_root),
            portfolio_dir=Path(args.portfolio_dir),
            db_path=Path(args.db),
            max_campaigns=args.max_campaigns,
            only_updated_since_last=(not args.force_all),
            offline_demo=args.offline_demo,
        )
    else:
        if not args.campaign_dir:
            raise SystemExit("Either provide campaign_dir or pass --all-active")
        res = run_lab_meeting(
            Path(args.campaign_dir),
            brief_path=Path(args.brief) if args.brief else None,
            campaigns_root=Path(args.campaigns_root),
            portfolio_dir=Path(args.portfolio_dir),
            db_path=Path(args.db),
            offline_demo=args.offline_demo,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_fanout(args: argparse.Namespace) -> None:
    campaigns = [x.strip() for x in (args.campaigns or "").split(",") if x.strip()]
    res = fanout_campaigns(
        campaigns=campaigns or None,
        group=args.group,
        include_pilots=args.include_pilots,
        max_concurrent=args.max_concurrent,
        provider=args.provider,
        model=args.model,
        mode=args.mode,
        thinking=args.thinking,
        cwd=args.cwd,
        campaigns_root=Path(args.campaigns_root),
        portfolio_dir=Path(args.portfolio_dir),
        db_path=Path(args.db),
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res.get("errors"):
        raise SystemExit(2)


def cmd_race(args: argparse.Namespace) -> None:
    res = race_routes(
        Path(args.campaign_dir),
        routes_arg=args.routes,
        repo_dir=Path(args.repo_dir) if args.repo_dir else None,
        max_routes=args.max_routes,
        provider=args.provider,
        model=args.model,
        mode=args.mode,
        thinking=args.thinking,
        campaigns_root=Path(args.campaigns_root),
        portfolio_dir=Path(args.portfolio_dir),
        db_path=Path(args.db),
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res.get("errors"):
        raise SystemExit(2)


def cmd_lifecycle(args: argparse.Namespace) -> None:
    db_path = Path(args.db)
    portfolio_dir = Path(args.portfolio_dir)
    store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    act = args.lc_action

    if act == "status":
        if args.campaign_id:
            runnable, st, reason = store.is_runnable(args.campaign_id)
            print(
                json.dumps(
                    {
                        "campaign_id": args.campaign_id,
                        "runnable": runnable,
                        "state": st,
                        "reason": reason,
                        "record": store.get(args.campaign_id),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(json.dumps({"campaigns": store.list_all()}, ensure_ascii=False, indent=2))
        return

    if not args.campaign_id:
        raise SystemExit(f"campaign_id is required for lifecycle {act}")

    if act == "set":
        if not args.state:
            raise SystemExit("--state is required for lifecycle set")
        assets = [x.strip() for x in (args.assets or "").split(";") if x.strip()]
        res = execute_lifecycle_transition(
            args.campaign_id,
            args.state,
            title=args.title or "",
            reason_zh=args.reason or "",
            evidence_summary_zh=args.evidence or "",
            reusable_assets=assets if assets else None,
            merged_into=args.merged_into or "",
            paseo_schedule_id=args.schedule_id or "",
            auto_pause_schedule=not args.no_pause_schedule,
            notify_feishu=not args.no_notify,
            kill_remote_processes=not args.no_kill,
            db_path=db_path,
            portfolio_dir=portfolio_dir,
            actor="cli_set",
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if act == "revive":
        res = revive_campaign(
            args.campaign_id,
            reason_zh=args.reason or "人工或新机理复活恢复推进",
            resume_schedule=not args.no_resume_schedule,
            notify_feishu=args.notify,
            db_path=db_path,
            portfolio_dir=portfolio_dir,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if act == "check":
        sig = detect_termination_signals(
            args.campaign_id,
            db_path=db_path,
            campaigns_root=Path(args.campaigns_root),
            max_stagnant_rounds=args.max_stagnant_rounds,
            max_stagnant_gpu_hours=args.max_stagnant_gpu_hours,
            explicit_falsified=args.falsified,
            explicit_real_bench_failed=args.real_bench_failed,
        )
        out: dict[str, Any] = {"signal_report": sig.to_dict()}
        if args.review or args.apply:
            if not sig.triggered and not args.force_review:
                out["tribunal"] = {"skipped": True, "reason": "no hard termination signal triggered"}
            else:
                trib = run_four_model_termination_review(
                    args.campaign_id,
                    sig,
                    campaigns_root=Path(args.campaigns_root),
                    extra_evidence_zh=args.evidence or "",
                    offline_demo=args.offline_demo,
                )
                out["tribunal"] = trib
                if args.apply and trib.get("approved_transition"):
                    out["transition"] = execute_lifecycle_transition(
                        args.campaign_id,
                        str(trib["recommended_state"]),
                        title=args.title or "",
                        reason_zh=str(trib.get("summary_reason_zh") or "；".join(sig.signals)),
                        evidence_summary_zh=json.dumps(sig.to_dict(), ensure_ascii=False),
                        reusable_assets=list(trib.get("reusable_assets") or []),
                        merged_into=str(trib.get("merged_into") or ""),
                        votes=list(trib.get("reviews") or []),
                        paseo_schedule_id=args.schedule_id or "",
                        auto_pause_schedule=not args.no_pause_schedule,
                        notify_feishu=not args.no_notify,
                        kill_remote_processes=not args.no_kill,
                        db_path=db_path,
                        portfolio_dir=portfolio_dir,
                        actor="three_model_tribunal",
                    )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    if act == "pilot":
        res = register_pilot_idea(
            args.campaign_id,
            title=args.title or args.campaign_id,
            core_question_zh=args.question or "",
            triggered_by_evidence=args.evidence or "",
            minimal_falsifiable_test=args.test or "",
            pilot_rounds_max=args.pilot_rounds,
            campaigns_root=Path(args.campaigns_root),
            db_path=db_path,
            portfolio_dir=portfolio_dir,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    raise SystemExit(f"Unsupported lifecycle action: {act}")


def cmd_organize(args: argparse.Namespace) -> None:
    res = organize_campaign(
        args.source,
        Path(args.campaign_dir),
        title=args.title or "",
        db_path=Path(args.db),
        sync_drover=not args.no_sync,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="research_engine", description="Deterministic Auto-Research (RSI) Engine")
    ap.add_argument("--db", default=str(DEFAULT_STATE_DB), help="SQLite ledger & GPU lease DB path")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_org = sub.add_parser("organize", help="Auto-scan local or HOST:/path experiment dir, build status_map + contract + Drover ledger")
    p_org.add_argument("source", help="Local directory or SSH HOST:/remote/path")
    p_org.add_argument("campaign_dir", help="Target campaign folder")
    p_org.add_argument("--title", default="")
    p_org.add_argument("--no-sync", action="store_true")
    p_org.set_defaults(func=cmd_organize)

    p_probe = sub.add_parser("gpu-probe", help="Probe free non-H GPUs across allowed hosts (4090/5090/Pro6000D)")
    p_probe.add_argument("--hosts", default="", help="Comma-separated hosts (default: auto-discover all non-H hosts from ~/.ssh/config)")
    p_probe.add_argument("--timeout", type=int, default=12)
    p_probe.add_argument("--json", action="store_true")
    p_probe.set_defaults(func=cmd_gpu_probe)

    p_gl = sub.add_parser("gpu-lease", help="Cross-agent atomic non-H GPU lease lock (acquire | release | set-pid | run | reap | list)")
    p_gl.add_argument("action", choices=["acquire", "release", "set-pid", "run", "reap", "list"])
    p_gl.add_argument("--campaign", default="")
    p_gl.add_argument("--arm", default="")
    p_gl.add_argument("--pid", type=int, default=0, help="Remote PID for set-pid")
    p_gl.add_argument("--remote-cmd", default="", help="Remote shell command to launch under nohup for action=run")
    p_gl.add_argument("--log-path", default="", help="Remote log file path for action=run")
    p_gl.add_argument("--no-ssh-check", action="store_true", help="For action=reap, expire TTLs without SSH PID probes")
    p_gl.add_argument("--hosts", default="", help="Comma-separated hosts (default: auto-discover all non-H hosts from ~/.ssh/config)")
    p_gl.add_argument("--gpus", type=int, default=1)
    p_gl.add_argument("--min-vram", type=int, default=18000)
    p_gl.add_argument("--ttl", type=int, default=7200)
    p_gl.add_argument("--mode", choices=["exclusive", "shared-self", "shared_self"], default="exclusive", help="exclusive (default, no sharing) or shared-self (wqz multi-process reuse only, never with others)")
    p_gl.add_argument("--exclusive", action="store_true", help="Alias for --mode exclusive")
    p_gl.add_argument("--reserve-free", type=int, default=DEFAULT_RESERVE_FREE_GPUS, help="Reserve N physically free non-H GPUs cluster-wide for teammates (default: 4)")
    p_gl.add_argument("--safety-vram-margin", type=int, default=DEFAULT_SAFETY_VRAM_MARGIN_MB, help="Safety VRAM buffer in MB when using shared-self mode (default: 4096)")
    p_gl.add_argument("--prefer-large-vram", action="store_true", help="Prefer 48G/96G cards first (e.g. multi-process data collection)")
    p_gl.add_argument("--max-self-procs-per-gpu", type=int, default=0, help="Hard cap on self processes/leases per GPU in shared-self mode (e.g. 2 for Isaac Sim)")
    p_gl.add_argument("--fast-probe", action="store_true", help="Allow minimal single-GPU smoke/fast-probe without blocking on full protocol-check")
    p_gl.add_argument("--skip-protocol-gate", action="store_true", help="Emergency bypass for Stage-0 protocol gate")
    p_gl.add_argument("--force-lifecycle", action="store_true", help="Emergency bypass for lifecycle runnable gate")
    p_gl.set_defaults(func=cmd_gpu_lease)

    p_stat = sub.add_parser("status", help="Show campaign contract fingerprints, ledger, and GPU leases")
    p_stat.add_argument("campaign_dir")
    p_stat.add_argument("--include-dry-run", action="store_true")
    p_stat.set_defaults(func=cmd_status)

    p_run = sub.add_parser("run", help="Run deterministic RSI loop with per-arm worktree isolation and hash-enforced eval")
    p_run.add_argument("campaign_dir")
    p_run.add_argument("--max-rounds", type=int, default=0)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--survey-every-round", action="store_true")
    p_run.add_argument("--allow-contract-drift", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_ho = sub.add_parser("holdout-eval", help="Single-shot sealed holdout evaluation (refuses second evaluation)")
    p_ho.add_argument("campaign_dir")
    p_ho.add_argument("--arm-id", required=True)
    p_ho.add_argument("--holdout-id", default="final-v1")
    p_ho.set_defaults(func=cmd_holdout_eval)

    p_evo = sub.add_parser("evolve-status", help="Show MAP-Elites grid, UCB1 Bandit stats, and Novelty rejections")
    p_evo.add_argument("campaign_dir")
    p_evo.set_defaults(func=cmd_evolve_status)

    p_lw = sub.add_parser("export-labweft", help="Export LabWeft evidence bundle + standalone pure-Chinese evolution_map.html")
    p_lw.add_argument("campaign_dir")
    p_lw.add_argument("--output-dir", default="")
    p_lw.set_defaults(func=cmd_export_labweft)

    p_rad = sub.add_parser("radar", help="Stage 0 saturation-driven comprehensive domain survey & venue matcher")
    p_rad.add_argument("domain", help="Research domain or problem keywords")
    p_rad.add_argument("--output-dir", required=True)
    p_rad.add_argument("--model", default="antigravity:gemini-4-neon")
    p_rad.add_argument("--min-novelty-ratio", type=float, default=0.15, help="Stop paginating a facet when new unique ratio falls below this threshold")
    p_rad.add_argument("--safety-cap", type=int, default=350, help="Upper safety cap for total unique papers (saturation stops naturally earlier)")
    p_rad.add_argument("--offline", action="store_true")
    p_rad.set_defaults(func=cmd_radar)

    p_ver = sub.add_parser("verify", help="Outer-loop independent verification & Frozen Evidence Bundle")
    p_ver.add_argument("campaign_dir")
    p_ver.add_argument("--arm-id", required=True)
    p_ver.add_argument("--bundle-dir", default="")
    p_ver.add_argument("--generator-model", default="")
    p_ver.add_argument("--no-llm", action="store_true")
    p_ver.set_defaults(func=cmd_verify)

    p_wr = sub.add_parser("write", help="Dual-style Clean-Room writing (Chinese first by default), PDF compile, Feishu publish & review")
    p_wr.add_argument("verified_dir", help="Directory containing tables_frozen.json from `verify`")
    p_wr.add_argument("--output-dir", required=True)
    p_wr.add_argument("--domain", required=True)
    p_wr.add_argument("--venue", default="")
    p_wr.add_argument("--venue-profile", choices=["standard", "rss_letter"], default="standard", help="Writing format profile (default: standard full paper; use rss_letter ONLY for RSS 6-page letter)")
    p_wr.add_argument("--max-review-rounds", type=int, default=3, help="Max adversarial review-revision rounds before halting publish")
    p_wr.add_argument("--skip-prewrite-gate", action="store_true", help="Skip Pre-Write Evidence & Significance Gate (not recommended)")
    p_wr.add_argument("--radar-report", default="")
    p_wr.add_argument("--writer", default="antigravity:gemini-4-neon")
    p_wr.add_argument("--polisher", default="antigravity:gemini-4-neon")
    p_wr.add_argument("--lang", choices=["zh", "en", "both"], default="zh", help="Paper language (default: zh Chinese first)")
    p_wr.add_argument("--campaign", default="", help="Campaign ID for Feishu subfolder organization")
    p_wr.add_argument("--feishu-folder", default="", help="Explicit Feishu folder_token override")
    p_wr.add_argument("--no-pdf", action="store_true", help="Skip academic PDF compilation")
    p_wr.add_argument("--no-feishu", action="store_true", help="Skip Feishu Cloud Doc & PDF publishing")
    p_wr.add_argument("--no-github", action="store_true", help="Skip spinning off standalone private GitHub paper repo after all gates pass")
    p_wr.add_argument("--github-repo", default="", help="Override standalone GitHub paper repository name (defaults to paper-<campaign_id>)")
    p_wr.add_argument("--notify", action="store_true", help="Send Feishu IM notification after publishing")
    p_wr.add_argument("--no-review", action="store_true")
    p_wr.add_argument("--offline-demo", action="store_true")
    p_wr.set_defaults(func=cmd_write)

    p_pdf = sub.add_parser("compile-pdf", help="Compile academic Markdown (CJK/EN + LaTeX math + figures) to publication-grade A4 PDF")
    p_pdf.add_argument("md_path", help="Path to Markdown manuscript")
    p_pdf.add_argument("--output", default="", help="Output PDF path (defaults to <md_path>.pdf)")
    p_pdf.add_argument("--title", default="")
    p_pdf.add_argument("--figures-dir", default="")
    p_pdf.add_argument("--layout", choices=["single", "two"], default="single")
    p_pdf.add_argument("--keep-html", action="store_true")
    p_pdf.set_defaults(func=cmd_compile_pdf)

    p_pf = sub.add_parser("publish-feishu", help="Publish Markdown (as Feishu Cloud Doc + compiled PDF) or raw PDF into Feishu Drive")
    p_pf.add_argument("input_path", help="Local Markdown (.md) or PDF (.pdf) path")
    p_pf.add_argument("--title", default="", help="Title in Feishu Drive (defaults to H1 or filename)")
    p_pf.add_argument("--campaign", default="", help="Subfolder name under 自动科研文档与论文库")
    p_pf.add_argument("--folder-token", default="", help="Explicit Feishu folder token")
    p_pf.add_argument("--no-pdf", action="store_true", help="Only import Feishu Cloud Doc, skip PDF")
    p_pf.add_argument("--pdf-only", action="store_true", help="Only compile/upload PDF, skip Feishu Cloud Doc import")
    p_pf.add_argument("--layout", choices=["single", "two"], default="single")
    p_pf.add_argument("--figures-dir", default="")
    p_pf.add_argument("--notify", action="store_true", help="Notify user via Feishu IM after publishing")
    p_pf.add_argument("--identity", choices=["user", "bot"], default="user")
    p_pf.set_defaults(func=cmd_publish_feishu)

    p_nt = sub.add_parser("notify", help="Send a routed, human-readable Feishu brief")
    p_nt.add_argument("--channel", default="research", help="research | engineering | ops | cockpit | blocker")
    p_nt.add_argument("--topic", default="", help="Human-readable project/topic title")
    p_nt.add_argument("--summary", default="", help="One-sentence plain-Chinese conclusion")
    p_nt.add_argument("--reporter", default="", help="Model or script name")
    p_nt.add_argument("--badge", default="", help="Optional header tag")
    p_nt.add_argument("--bullet", action="append", default=[], help="Key point bullet (repeatable, max 4)")
    p_nt.add_argument("--action", default="仅知会，无需操作", help="What the user needs to do")
    p_nt.add_argument("--link", action="append", default=[], help="Named link '中文标题=https://...'")
    p_nt.add_argument("--thread-key", default="", help="Topic thread grouping key for research group")
    p_nt.add_argument("--idempotency-key", default="", help="Dedupe key (max 50 chars)")
    p_nt.add_argument("--raw-markdown", default="", help="Send raw markdown directly")
    p_nt.add_argument("--dry-run", action="store_true")
    p_nt.set_defaults(func=cmd_notify)

    p_eb = sub.add_parser("eval-baselines", help="Run external comparison papers under the same frozen eval protocol")
    p_eb.add_argument("campaign_dir")
    p_eb.add_argument("--only", default="", help="Comma-separated external_baselines IDs to run")
    p_eb.set_defaults(func=cmd_eval_baselines)

    p_vc = sub.add_parser("visual-check", help="Run deterministic + optional VLM visual artifact inspection gate")
    p_vc.add_argument("target_dir")
    p_vc.add_argument("--globs", default="")
    p_vc.add_argument("--min-images", type=int, default=1)
    p_vc.add_argument("--vlm", action="store_true")
    p_vc.add_argument("--vlm-model", default="antigravity:gemini-4-neon")
    p_vc.add_argument("--criteria", default="")
    p_vc.add_argument("--label", default="")
    p_vc.set_defaults(func=cmd_visual_check)

    p_cd = sub.add_parser("collect-data", help="Run parallel sharded data collection, merge, fingerprint, and cross-host rsync")
    p_cd.add_argument("campaign_dir")
    p_cd.add_argument("--round-num", type=int, default=1)
    p_cd.add_argument("--policy-ckpt", default="")
    p_cd.set_defaults(func=cmd_collect_data)

    p_ad = sub.add_parser("adopt-arm", help="Attach to an already-running local or WAM-4090 external process without duplicating it")
    p_ad.add_argument("campaign_dir")
    p_ad.add_argument("--host", default="local")
    p_ad.add_argument("--pid", type=int, required=True)
    p_ad.add_argument("--log-path", required=True)
    p_ad.add_argument("--metrics-json", required=True)
    p_ad.add_argument("--progress-jsonl", default="")
    p_ad.add_argument("--arm-name", default="")
    p_ad.add_argument("--arm-id", default="")
    p_ad.add_argument("--single-change", default="")
    p_ad.add_argument("--hypothesis", default="")
    p_ad.add_argument("--round-num", type=int, default=0)
    p_ad.add_argument("--allow-kill", action="store_true")
    p_ad.add_argument("--no-wait", action="store_true")
    p_ad.add_argument("--timeout-sec", type=int, default=0)
    p_ad.add_argument("--poll-sec", type=int, default=0)
    p_ad.set_defaults(func=cmd_adopt_arm)

    p_mt = sub.add_parser("merge-tracks", help="Synthesize 2+ verified campaign bundles into one tamper-checked Multi-Track bundle")
    p_mt.add_argument("verified_dirs", nargs="+")
    p_mt.add_argument("--output-dir", required=True)
    p_mt.add_argument("--title", default="")
    p_mt.add_argument("--strict-pass-only", action="store_true")
    p_mt.set_defaults(func=cmd_merge_tracks)

    p_wm = sub.add_parser("write-multi", help="Merge 2+ verified tracks and run dual-style Clean-Room writing (Chinese first), PDF + Feishu publish & review")
    p_wm.add_argument("verified_dirs", nargs="+")
    p_wm.add_argument("--output-dir", required=True)
    p_wm.add_argument("--domain", required=True)
    p_wm.add_argument("--venue", default="")
    p_wm.add_argument("--venue-profile", choices=["standard", "rss_letter"], default="standard", help="Writing format profile (default: standard full paper; use rss_letter ONLY for RSS 6-page letter)")
    p_wm.add_argument("--max-review-rounds", type=int, default=3, help="Max adversarial review-revision rounds before halting publish")
    p_wm.add_argument("--skip-prewrite-gate", action="store_true", help="Skip Pre-Write Evidence & Significance Gate (not recommended)")
    p_wm.add_argument("--title", default="")
    p_wm.add_argument("--radar-report", default="")
    p_wm.add_argument("--writer", default="antigravity:gemini-4-neon")
    p_wm.add_argument("--polisher", default="antigravity:gemini-4-neon")
    p_wm.add_argument("--lang", choices=["zh", "en", "both"], default="zh", help="Paper language (default: zh Chinese first)")
    p_wm.add_argument("--campaign", default="", help="Campaign ID for Feishu subfolder organization")
    p_wm.add_argument("--feishu-folder", default="", help="Explicit Feishu folder_token override")
    p_wm.add_argument("--no-pdf", action="store_true")
    p_wm.add_argument("--no-feishu", action="store_true")
    p_wm.add_argument("--no-github", action="store_true")
    p_wm.add_argument("--github-repo", default="")
    p_wm.add_argument("--notify", action="store_true")
    p_wm.add_argument("--strict-pass-only", action="store_true")
    p_wm.add_argument("--no-review", action="store_true")
    p_wm.add_argument("--offline-demo", action="store_true")
    p_wm.set_defaults(func=cmd_write_multi)

    p_id = sub.add_parser("ideate", help="Run 3-model parallel independent ideation (Neon + 6.2 Astra + Antigravity Opus 5.5 [fallback CC]) synthesized by Gemini 4 Neon")
    p_id.add_argument("campaign_dir")
    p_id.add_argument("--ideas-per-model", type=int, default=0)
    p_id.add_argument("--max-arms", type=int, default=0)
    p_id.set_defaults(func=cmd_ideate)

    p_cur = sub.add_parser("curate-ideas", help="Run cross-campaign automated Idea Curation & Portfolio Reorganization (3-model full review + auto lifecycle/freeze execution by default)")
    p_cur.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_cur.add_argument("--output-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_cur.add_argument("--active-days", type=int, default=10)
    p_cur.add_argument("--apply-lifecycle", action="store_true", default=True, help="Auto-apply 3-model-approved FREEZE_PAPER/terminations/demotions/pilots (now default ON)")
    p_cur.add_argument("--no-apply-lifecycle", action="store_true", help="Dry-report only without applying lifecycle transitions or paper freezes")
    p_cur.add_argument("--offline-demo", action="store_true")
    p_cur.set_defaults(func=cmd_curate_ideas)

    p_ac = sub.add_parser("apply-curation", help="Idempotently enforce already-voted decisions in _idea_portfolio/portfolio_decisions.json")
    p_ac.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_ac.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_ac.add_argument("--notify-feishu", action="store_true")
    p_ac.set_defaults(func=cmd_apply_curation)

    p_ds = sub.add_parser("deep-survey", help="Stage 0 Deep Domain Survey: >=20 multi-subdirection full-text Astra reading + code audit + Neon panorama into _domain_kb")
    p_ds.add_argument("domain_query", help="Domain research topic query (English keywords recommended)")
    p_ds.add_argument("--domain", default="", help="Shared _domain_kb/<slug> directory name")
    p_ds.add_argument("--output-dir", default="", help="Override output directory (defaults to _domain_kb/<domain>)")
    p_ds.add_argument("--kb-root", default=str(DEFAULT_DOMAIN_KB_ROOT))
    p_ds.add_argument("--refs-root", default=str(DEFAULT_REFS_ROOT))
    p_ds.add_argument("--min-papers", type=int, default=20, help="Minimum full-text papers to deep-read across subdirections (default 20)")
    p_ds.add_argument("--max-papers", type=int, default=26)
    p_ds.add_argument("--max-workers", type=int, default=5, help="Parallel GPT-6.2 Astra paper-reading workers (default 5)")
    p_ds.add_argument("--batch-size", type=int, default=4, help="Papers per Astra worker batch (default 4)")
    p_ds.add_argument("--incremental", action="store_true", help="Reuse existing >=20 cards in _domain_kb/<domain> and incrementally add new papers")
    p_ds.add_argument("--incremental-add", type=int, default=5)
    p_ds.add_argument("--repos", default="", help="Comma-separated explicit GitHub URLs to shallow-clone and audit")
    p_ds.add_argument("--safety-cap", type=int, default=260)
    p_ds.add_argument("--offline-demo", action="store_true")
    p_ds.set_defaults(func=cmd_deep_survey)

    p_pk = sub.add_parser("pre-kickoff-review", help="Stage 0.25 Pre-Kickoff 3-Model Red-Team Gate BEFORE writing code or leasing GPUs")
    p_pk.add_argument("campaign_dir")
    p_pk.add_argument("--proposal", default="", help="Optional explicit proposal markdown file")
    p_pk.add_argument("--kb-root", default=str(DEFAULT_DOMAIN_KB_ROOT))
    p_pk.add_argument("--min-papers", type=int, default=20)
    p_pk.add_argument("--offline-demo", action="store_true")
    p_pk.set_defaults(func=cmd_pre_kickoff_review)

    p_ch = sub.add_parser("compact-handoffs", help="Archive and slim down oversized handoff.md files (>max-bytes)")
    p_ch.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_ch.add_argument("--max-bytes", type=int, default=8192)
    p_ch.set_defaults(func=cmd_compact_handoffs)

    p_ra = sub.add_parser("sync-reusable-assets", help="Aggregate reusable positive assets from lifecycle DB into _domain_kb/reusable_assets.json")
    p_ra.add_argument("--kb-root", default=str(DEFAULT_DOMAIN_KB_ROOT))
    p_ra.set_defaults(func=cmd_sync_reusable_assets)

    p_lc = sub.add_parser("lifecycle", help="Manage 6-tier campaign lifecycle, 3-model termination review, graveyard & reversible revive")
    p_lc.add_argument("lc_action", choices=["status", "check", "set", "revive", "pilot"])
    p_lc.add_argument("campaign_id", nargs="?", default="")
    p_lc.add_argument("--state", choices=sorted(LIFECYCLE_STATES), default="")
    p_lc.add_argument("--title", default="")
    p_lc.add_argument("--reason", default="")
    p_lc.add_argument("--evidence", default="")
    p_lc.add_argument("--assets", default="", help="Semicolon-separated reusable assets")
    p_lc.add_argument("--merged-into", default="")
    p_lc.add_argument("--schedule-id", default="")
    p_lc.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_lc.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_lc.add_argument("--max-stagnant-rounds", type=int, default=3)
    p_lc.add_argument("--max-stagnant-gpu-hours", type=float, default=24.0)
    p_lc.add_argument("--falsified", action="store_true", help="Flag explicit core-hypothesis falsification signal")
    p_lc.add_argument("--real-bench-failed", action="store_true", help="Flag failure after graduating from toy benchmark")
    p_lc.add_argument("--review", action="store_true", help="Run all-4-model termination review tribunal")
    p_lc.add_argument("--force-review", action="store_true", help="Run 4-model tribunal even if automatic ledger signals did not trigger")
    p_lc.add_argument("--apply", action="store_true", help="Execute transition if 4-model tribunal reaches >=2/3 quorum")
    p_lc.add_argument("--no-pause-schedule", action="store_true")
    p_lc.add_argument("--no-resume-schedule", action="store_true")
    p_lc.add_argument("--no-notify", action="store_true")
    p_lc.add_argument("--notify", action="store_true")
    p_lc.add_argument("--no-kill", action="store_true")
    p_lc.add_argument("--question", default="")
    p_lc.add_argument("--test", default="")
    p_lc.add_argument("--pilot-rounds", type=int, default=2)
    p_lc.add_argument("--offline-demo", action="store_true")
    p_lc.set_defaults(func=cmd_lifecycle)

    p_syn = sub.add_parser("synthesize", help="Print full cross-ablation causal synthesis across all historical arms and rounds")
    p_syn.add_argument("campaign_dir")
    p_syn.add_argument("--include-dry-run", action="store_true")
    p_syn.set_defaults(func=cmd_synthesize)

    p_cc = sub.add_parser("code-check", help="Run fast pre-run static syntax + single-shot heterogeneous diff check (non-looping)")
    p_cc.add_argument("worktree_dir")
    p_cc.add_argument("--parent-commit", default="")
    p_cc.add_argument("--change", default="", help="Declared single_change for empty-shell check")
    p_cc.add_argument("--hypothesis", default="")
    p_cc.add_argument("--writer-provider", default="antigravity")
    p_cc.add_argument("--reviewer", default="", help="Override heterogeneous fast reviewer model")
    p_cc.add_argument("--timeout", type=int, default=45)
    p_cc.add_argument("--no-llm", action="store_true", help="Run 0-token static syntax & red-flag check only")
    p_cc.set_defaults(func=cmd_code_check)

    p_cmp = sub.add_parser("compete", help="Competition score-boosting loop v2 (frozen local/remote eval lock, spec audit, multi-route racing, watchdog, SOTA stacking, E2E submission packing)")
    p_cmp.add_argument("compete_action", choices=["init", "audit-spec", "route", "record", "watch-add", "watchdog", "rethink", "race", "pack", "status"])
    p_cmp.add_argument("campaign_dir")
    p_cmp.add_argument("--title", default="")
    p_cmp.add_argument("--metric", default="score")
    p_cmp.add_argument("--secondary-metric", default="", help="Secondary anti-cheat / physical metric name")
    p_cmp.add_argument("--primary-split", default="official", help="Primary leaderboard eval split (default official)")
    p_cmp.add_argument("--min-secondary-for-sota", type=float, default=None, help="Optional minimum secondary metric required to promote official SOTA")
    p_cmp.add_argument("--deadline", default="", help="Competition deadline (e.g. '2026-12-30 12:00 UTC+8')")
    p_cmp.add_argument("--official-interface", default="", help="Official submission interface (e.g. 'grpc:ecm27.policy.v1.Policy')")
    p_cmp.add_argument("--lower-is-better", action="store_true")
    p_cmp.add_argument("--eval-path", action="append", default=[], help="Official eval path(s) relative to --repo-cwd OR remote 'host:/abs/path' to SHA-256 lock")
    p_cmp.add_argument("--repo-cwd", default=".")
    p_cmp.add_argument("--baseline-score", type=float, default=None)
    p_cmp.add_argument("--target-score", type=float, default=None)
    p_cmp.add_argument("--min-rel-gain", type=float, default=0.01, help="Min relative gain to fire Feishu SOTA alert (default 0.01 = 1%%)")
    # audit-spec args
    p_cmp.add_argument("--legal-obs", action="append", default=[], help="Official legal observation field(s)")
    p_cmp.add_argument("--action-space", default="")
    p_cmp.add_argument("--randomization-bounds", default="")
    p_cmp.add_argument("--time-budget", default="")
    p_cmp.add_argument("--phase-strategy", default="")
    p_cmp.add_argument("--official-e2e-cmd", default="")
    p_cmp.add_argument("--forbidden-cheat", action="append", default=[])
    # route args
    p_cmp.add_argument("--route", default="main", help="Solution route / paradigm branch name (default main)")
    p_cmp.add_argument("--route-status", default="ACTIVE", choices=["ACTIVE", "CHAMPION", "PROBE", "PLATEAU", "PRUNED"])
    p_cmp.add_argument("--paradigm", default="", help="Paradigm description for `compete route`")
    p_cmp.add_argument("--gpu-quota", type=int, default=1)
    p_cmp.add_argument("--target-bucket", action="append", default=[])
    p_cmp.add_argument("--entry-cmd", default="")
    # record args
    p_cmp.add_argument("--name", default="")
    p_cmp.add_argument("--stage", default="full", choices=["probe", "full", "official_e2e"], help="Funnel stage: probe (fast 2-3 ep) | full (10-20 ep) | official_e2e")
    p_cmp.add_argument("--eval-split", default="", help="Evaluation distribution split (e.g. official, wide_dr); non-primary splits never pollute official SOTA/stale streak")
    p_cmp.add_argument("--score", type=float, default=0.0)
    p_cmp.add_argument("--secondary-score", type=float, default=None)
    p_cmp.add_argument("--breakdown-json", default="", help="JSON dict of per-subtask pass rates (e.g. '{\"P05\": 0.4, \"P06\": 0.2}')")
    p_cmp.add_argument("--change", default="")
    p_cmp.add_argument("--bucket", default="", help="Error-analysis bucket name")
    p_cmp.add_argument("--artifact", default="")
    p_cmp.add_argument("--denominator", default="", help="Explicit sample denominator & coverage (e.g. 10/10 official)")
    p_cmp.add_argument("--repro-cmd", default="")
    p_cmp.add_argument("--notes", default="")
    # watch-add & watchdog args
    p_cmp.add_argument("--arm", default="", help="Arm / lease identifier for `watch-add`")
    p_cmp.add_argument("--host", default="", help="Remote host alias for `watch-add`")
    p_cmp.add_argument("--pid", type=int, default=0, help="Remote PID for `watch-add`")
    p_cmp.add_argument("--gpu-index", type=int, default=-1)
    p_cmp.add_argument("--log-path", default="")
    p_cmp.add_argument("--zero-score-regex", default=r"official=0/13")
    p_cmp.add_argument("--episode-line-regex", default="", help="Optional regex selecting per-episode result lines for zero-streak counting")
    p_cmp.add_argument("--max-zero-streak", type=int, default=2)
    p_cmp.add_argument("--max-stale-sec", type=int, default=900)
    p_cmp.add_argument("--apply", action="store_true", help="Actually kill hung/runaway jobs & release leases in `watchdog`")
    # rethink & race args
    p_cmp.add_argument("--focus", default="", help="Extra focus for `compete rethink`")
    p_cmp.add_argument("--timeout", type=int, default=360)
    p_cmp.add_argument("--offline-demo", action="store_true", help="Deterministic offline smoke test for `compete rethink`")
    p_cmp.add_argument("--routes", default="", help="Comma-separated route IDs for `compete race`")
    p_cmp.add_argument("--max-workers", type=int, default=3)
    p_cmp.add_argument("--model", default="codex:gpt-6.2-astra")
    p_cmp.add_argument("--max-self-procs-per-gpu", type=int, default=2)
    p_cmp.add_argument("--dry-run", action="store_true")
    # pack args
    p_cmp.add_argument("--source", default="", help="Submission directory or file to pack")
    p_cmp.add_argument("--label", default="")
    p_cmp.add_argument("--require-e2e", action="store_true", help="Block packing unless official_e2e attempt or --e2e-log is present")
    p_cmp.add_argument("--e2e-log", default="")
    p_cmp.add_argument("--visual-verified", action="store_true")
    p_cmp.add_argument("--notify", action="store_true", help="Send Feishu IM notification ONLY if significant SOTA / submission milestone")
    p_cmp.set_defaults(func=cmd_compete)

    p_er = sub.add_parser("eng-review", help="Run 3-model parallel independent engineering code review gate (Astra + Opus 5.5 + Neon)")
    p_er.add_argument("target_dir")
    p_er.add_argument("--base", default="HEAD", help="Git base ref for diff (default HEAD)")
    p_er.add_argument("--files", default="", help="Comma-separated explicit files to review")
    p_er.add_argument("--focus", default="", help="Engineering change goal & acceptance focus")
    p_er.add_argument("--requirement", default="", help="Core business/physical requirement to check architectural alignment & patch debt")
    p_er.add_argument("--artifacts", default="", help="Summary text or file path of visual renders / empirical E2E metrics for product-substance check")
    p_er.add_argument("--round", type=int, default=1, help="Review round index (default 1)")
    p_er.add_argument("--max-rounds", type=int, default=2, help="Convergence round cap (default 2: round>=max blocks only P0 + consensus P1)")
    p_er.add_argument("--output-dir", default="", help="Where to save eng_review_report.md & eng_review_verdict.json")
    p_er.add_argument("--timeout", type=int, default=480)
    p_er.add_argument("--offline-demo", action="store_true", help="Deterministic offline smoke test without LLM calls")
    p_er.set_defaults(func=cmd_eng_review)

    p_ert = sub.add_parser("eng-rethink", help="Run 3-model first-principles engineering architecture rethink anchored on the core requirement")
    p_ert.add_argument("target_dir")
    p_ert.add_argument("--requirement", required=True, help="Core business/physical requirement (North Star)")
    p_ert.add_argument("--symptom", default="", help="Current pain point, patch debt, or architectural drift")
    p_ert.add_argument("--files", default="", help="Comma-separated explicit files to inspect")
    p_ert.add_argument("--output-dir", default="", help="Where to save eng_rethink_report.md & eng_rethink_verdict.json")
    p_ert.add_argument("--timeout", type=int, default=480)
    p_ert.add_argument("--offline-demo", action="store_true", help="Deterministic offline smoke test without LLM calls")
    p_ert.set_defaults(func=cmd_eng_rethink)

    p_gh = sub.add_parser("github-sync", help="Sync all non-git auto-research projects and docs/research_campaigns into private GitHub monorepo")
    p_gh.add_argument("--owner", default=DEFAULT_GITHUB_OWNER, help="GitHub owner/org (default: WGeorgezzzz)")
    p_gh.add_argument("--repo", default=DEFAULT_MONOREPO_NAME, help="Private monorepo name (default: auto-research)")
    p_gh.add_argument("--workspace-root", default="/home/drover/embodied")
    p_gh.add_argument("--campaigns-root", default="")
    p_gh.add_argument("--message", default="", help="Optional custom git commit message")
    p_gh.add_argument("--dry-run", action="store_true", help="Stage and compute diff/stats without committing or pushing")
    p_gh.set_defaults(func=cmd_github_sync)

    p_ppr = sub.add_parser("publish-paper-repo", help="Spin off a finalized paper into its own clean standalone private GitHub repository")
    p_ppr.add_argument("campaign_id", help="Campaign ID whose finalized paper should get a standalone repo")
    p_ppr.add_argument("--repo-name", default="", help="Custom repo slug (default: paper-<campaign_id>)")
    p_ppr.add_argument("--owner", default=DEFAULT_GITHUB_OWNER, help="GitHub owner (default: WGeorgezzzz)")
    p_ppr.add_argument("--paper-dir", default="", help="Explicit paper output directory")
    p_ppr.add_argument("--code-dir", default="", help="Explicit code directory")
    p_ppr.add_argument("--title", default="", help="Paper title for README and repo description")
    p_ppr.add_argument("--public", action="store_true", help="Create as public repo (default: private)")
    p_ppr.add_argument("--workspace-root", default="/home/drover/embodied")
    p_ppr.add_argument("--campaigns-root", default="")
    p_ppr.add_argument("--no-sync-index", action="store_true", help="Skip updating the monorepo README index")
    p_ppr.set_defaults(func=cmd_publish_paper_repo)

    p_sc = sub.add_parser("sync-cards", help="Refresh compact status_card.json for every research campaign")
    p_sc.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_sc.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_sc.set_defaults(func=cmd_sync_cards)

    p_pc = sub.add_parser("protocol-check", help="Stage-0.5 / Full-Scale empirical protocol audit (deterministic + GPT-6.2 Astra)")
    p_pc.add_argument("campaign_dir")
    p_pc.add_argument("--proposal", default="", help="Optional markdown file describing the upcoming experiment plan")
    p_pc.add_argument("--stage", default="auto", choices=["auto", "fast_probe", "full_scale"], help="Audit strictness tier: auto | fast_probe | full_scale")
    p_pc.add_argument("--auditor-model", default="codex:gpt-6.2-astra")
    p_pc.add_argument("--offline-demo", action="store_true")
    p_pc.set_defaults(func=cmd_protocol_check)

    p_lm = sub.add_parser("lab-meeting", help="Multi-advisor Lab Meeting review (student report -> Opus/Astra/Neon panel -> Neon chair memo & extensions)")
    p_lm.add_argument("campaign_dir", nargs="?", default="", help="Single campaign dir (omit when using --all-active)")
    p_lm.add_argument("--all-active", action="store_true", help="Run lab meetings for recently updated active campaigns")
    p_lm.add_argument("--brief", default="", help="Optional student meeting brief markdown file")
    p_lm.add_argument("--max-campaigns", type=int, default=5)
    p_lm.add_argument("--force-all", action="store_true", help="Review even if unchanged since last lab meeting")
    p_lm.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_lm.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_lm.add_argument("--offline-demo", action="store_true")
    p_lm.set_defaults(func=cmd_lab_meeting)

    p_fo = sub.add_parser("fanout", help="L1 Direction-level parallel fanout: spawn 1 independent Astra worker per runnable ACTIVE/PILOT campaign")
    p_fo.add_argument("--campaigns", default="", help="Comma-separated explicit campaign IDs")
    p_fo.add_argument("--group", default="", help="Preset group: acl | photonics | tri | all-active")
    p_fo.add_argument("--include-pilots", action="store_true", help="Also fan out any lifecycle=PILOT campaigns")
    p_fo.add_argument("--max-concurrent", type=int, default=8, help="Max concurrent parallel campaign workers")
    p_fo.add_argument("--provider", default="codex")
    p_fo.add_argument("--model", default="gpt-6.2-astra")
    p_fo.add_argument("--mode", default="full-access")
    p_fo.add_argument("--thinking", default="high")
    p_fo.add_argument("--cwd", default="/home/drover/embodied")
    p_fo.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_fo.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_fo.add_argument("--dry-run", action="store_true", help="Print parallel fanout plan without spawning Paseo agents")
    p_fo.set_defaults(func=cmd_fanout)

    p_rc = sub.add_parser("race", help="L2 Route-level parallel racing: spawn 2-4 orthogonal route workers for one campaign")
    p_rc.add_argument("campaign_dir", help="Campaign directory under docs/research_campaigns/")
    p_rc.add_argument("--routes", default="", help="Semicolon-separated 'slug:description' specs (omit to load ideation_latest.json)")
    p_rc.add_argument("--repo-dir", default="", help="Optional git repo path to create isolated git worktrees per route")
    p_rc.add_argument("--max-routes", type=int, default=4)
    p_rc.add_argument("--provider", default="codex")
    p_rc.add_argument("--model", default="gpt-6.2-astra")
    p_rc.add_argument("--mode", default="full-access")
    p_rc.add_argument("--thinking", default="high")
    p_rc.add_argument("--campaigns-root", default=str(DEFAULT_CAMPAIGNS_ROOT))
    p_rc.add_argument("--portfolio-dir", default=str(DEFAULT_PORTFOLIO_DIR))
    p_rc.add_argument("--dry-run", action="store_true", help="Print route race plan without spawning Paseo agents")
    p_rc.set_defaults(func=cmd_race)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
