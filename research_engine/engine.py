"""Deterministic Auto-Research (RSI) Engine CLI and state machine."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .config import CampaignContract, load_campaign
from .gpu_allocator import GPUAllocator, probe_cluster, run_remote_arm
from .ledger import ResearchLedger
from .organizer import organize_campaign
from .thinker import run_thinker

DEFAULT_STATE_DB = Path("/opt/drover/research_engine/state.sqlite3") if Path("/opt/drover").exists() else Path("research_engine_state.sqlite3")


def parse_metric(text: str, metric_regex: str) -> float | None:
    if not text:
        return None
    matches = re.findall(metric_regex, text)
    if not matches:
        return None
    try:
        return float(matches[-1])
    except ValueError:
        return None


def build_stage_prompt(c: CampaignContract, stage: str, ledger_summary: dict, extra: str = "") -> str:
    base_tpl = c.prompts.get(stage) or f"Execute RSI stage '{stage}' strictly following the mathematical framework and return a fenced ```json block."
    arms_brief = "\n".join(
        f"- [{a['arm_id']}] {a['arm_name']} | status={a['status']} | metric={a['primary_metric']} | delta={a['delta_vs_baseline']} | change={a['single_change']}"
        for a in ledger_summary.get("arms", [])[-12:]
    ) or "(no arms yet)"
    return (
        f"# Campaign: {c.title} ({c.campaign_id})\n"
        f"- Dataset/Task: {c.dataset_task}\n"
        f"- Eval Protocol (FROZEN): {c.eval_protocol}\n"
        f"- Primary Metric: {c.primary_metric_name} ({'higher' if c.higher_is_better else 'lower'} is better)\n"
        f"- Baseline: {c.baseline_arm} = {c.baseline_score}\n"
        f"- Allowed Edit Paths: {c.allowed_edit_paths}\n"
        f"- FROZEN Eval Paths (NEVER EDIT): {c.frozen_eval_paths}\n"
        f"- Contract Hash: {c.contract_hash}\n\n"
        f"## Mathematical Framework (Hot-Editable)\n{c.math_framework_text}\n\n"
        f"## Verified Experiment Ledger (Do NOT alter past rows)\n{arms_brief}\n\n"
        f"## Stage Instructions ({stage})\n{base_tpl}\n"
        + (f"\n## Additional Context\n{extra}\n" if extra else "")
    )


def run_one_round(
    c: CampaignContract,
    ledger: ResearchLedger,
    allocator: GPUAllocator,
    *,
    dry_run: bool = False,
    skip_survey: bool = False,
) -> str:
    ledger.upsert_campaign(c, status="running")
    rnum = ledger.start_round(c.campaign_id, c.contract_hash)
    ledger.log_event(c.campaign_id, "round_start", f"Round {rnum} started (contract={c.contract_hash})", rnum)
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

    # Stage 2: Propose structured single-change arms grounded in math_framework.md
    ledger.update_round(c.campaign_id, rnum, stage="propose")
    prop = run_thinker(
        build_stage_prompt(c, "propose", summary, extra=f"Latest Survey:\n{survey_text[:1500]}" if survey_text else ""),
        backend=c.thinker_backend,
        provider=c.thinker_provider,
        mode=c.thinker_mode,
        cwd=c.repo_cwd,
        dry_run=dry_run,
    )
    arms_spec = ((prop.parsed_json or {}).get("arms") or [])[: c.arms_per_round]
    if not arms_spec:
        ledger.log_event(c.campaign_id, "propose", "No valid arms JSON proposed; stopping round", rnum)
        ledger.update_round(c.campaign_id, rnum, stage="stopped", reflection_decision="stop")
        return "stop"

    # Stage 3 & 4: Implement & Dispatch each arm on a WAM-safe leased GPU
    ledger.update_round(c.campaign_id, rnum, stage="dispatch")
    for idx, spec in enumerate(arms_spec, 1):
        arm_name = str(spec.get("arm_name") or f"r{rnum}_arm{idx}")
        arm_id = f"{c.campaign_id}-r{rnum}-a{idx}"
        single_change = str(spec.get("single_change") or "")
        hypothesis = str(spec.get("hypothesis") or "")
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            hypothesis=hypothesis,
            single_change=single_change,
            status="queued",
        )
        if dry_run:
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                hypothesis=hypothesis,
                single_change=single_change,
                host_id="dry-run-gpu",
                gpu_indices="0",
                status="done",
                primary_metric=(c.baseline_score or 50.0) + 1.5,
                delta_vs_baseline="+1.50 (dry-run)",
            )
            continue

        # Implement code change in isolated branch/dir via thinker
        if c.prompts.get("implement"):
            run_thinker(
                build_stage_prompt(c, "implement", ledger.get_summary(c.campaign_id), extra=json.dumps(spec, ensure_ascii=False)),
                backend=c.thinker_backend,
                provider=c.thinker_provider,
                mode=c.thinker_mode,
                cwd=c.repo_cwd,
                dry_run=False,
            )

        # Acquire WAM-safe GPU lease
        lease = allocator.acquire(
            c.candidate_hosts,
            campaign_id=c.campaign_id,
            arm_id=arm_id,
            min_free_vram_mb=c.min_free_vram_mb,
            gpus_needed=c.gpus_per_arm,
            ttl_sec=c.arm_timeout_sec + 300,
        )
        if not lease:
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                status="failed",
                failure_reason="no eligible WAM GPU with enough free VRAM",
            )
            continue

        cmd_tpl = str(spec.get("command") or c.train_command_template or c.eval_command_template)
        remote_dir = f"{c.remote_work_root}/r{rnum}_{arm_name}"
        remote_log = f"{remote_dir}/run.log"
        cmd = cmd_tpl.format(arm_id=arm_id, arm_name=arm_name, round_num=rnum, remote_dir=remote_dir)
        ledger.record_arm(
            arm_id=arm_id,
            campaign_id=c.campaign_id,
            round_num=rnum,
            arm_name=arm_name,
            host_id=lease.host,
            gpu_indices=",".join(map(str, lease.gpu_indices)),
            status="running",
            log_path=remote_log,
        )
        try:
            _try_sync_drover(ledger, c)
            run_res = run_remote_arm(
                lease,
                cmd,
                remote_log,
                timeout_sec=c.arm_timeout_sec,
                early_stop_patterns=c.early_stop_patterns,
            )
            metric = parse_metric(run_res.get("log_tail", ""), c.metric_regex)
            delta = ""
            if metric is not None and c.baseline_score is not None:
                delta = f"{metric - float(c.baseline_score):+.2f}"
            ledger.record_arm(
                arm_id=arm_id,
                campaign_id=c.campaign_id,
                round_num=rnum,
                arm_name=arm_name,
                host_id=lease.host,
                gpu_indices=",".join(map(str, lease.gpu_indices)),
                status=run_res["status"],
                primary_metric=metric,
                delta_vs_baseline=delta,
                log_path=remote_log,
                failure_reason="" if run_res["status"] == "done" else run_res.get("reason", ""),
            )
        finally:
            allocator.release(arm_id)

    # Stage 5: Deterministic reflect & decision
    ledger.update_round(c.campaign_id, rnum, stage="reflect")
    refl = run_thinker(
        build_stage_prompt(c, "reflect", ledger.get_summary(c.campaign_id)),
        backend=c.thinker_backend,
        provider=c.thinker_provider,
        mode=c.thinker_mode,
        cwd=c.repo_cwd,
        dry_run=dry_run,
    )
    decision = str((refl.parsed_json or {}).get("decision") or "continue").lower()
    ledger.update_round(
        c.campaign_id,
        rnum,
        stage="done",
        reflection_decision=decision,
        reflection_notes=refl.raw_output[:3000],
    )
    _try_sync_drover(ledger, c)
    return decision


def _try_sync_drover(ledger: ResearchLedger, c: CampaignContract) -> None:
    try:
        ledger.sync_to_drover(c)
    except Exception as exc:
        ledger.log_event(c.campaign_id, "drover_sync_warn", str(exc)[:300])


def cmd_gpu_probe(args: argparse.Namespace) -> None:
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    gpus = probe_cluster(hosts, timeout=args.timeout)
    if args.json:
        print(json.dumps([g.__dict__ for g in gpus], indent=2))
        return
    if not gpus:
        print("No reachable GPUs.")
        return
    print(f"{'HOST':<12} {'GPU':<4} {'NAME':<26} {'FREE/TOTAL (MB)':<18} {'UTIL':<6} {'PIDS':<5}")
    for g in gpus:
        print(f"{g.host:<12} {g.index:<4} {g.name[:25]:<26} {g.free_mb:>6}/{g.total_mb:<10} {g.util_pct:>3}%   {g.active_pids:<5}")


def cmd_status(args: argparse.Namespace) -> None:
    c = load_campaign(Path(args.campaign_dir))
    ledger = ResearchLedger(Path(args.db))
    alloc = GPUAllocator(Path(args.db))
    snap = ledger.get_summary(c.campaign_id)
    out = {
        "campaign_id": c.campaign_id,
        "title": c.title,
        "contract_hash": c.contract_hash,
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
    for i in range(max_r):
        # Hot-reload contract before EVERY round so edits to math_framework.md / prompts/ take effect live!
        c = load_campaign(Path(args.campaign_dir))
        decision = run_one_round(c, ledger, alloc, dry_run=args.dry_run, skip_survey=(i > 0 and not args.survey_every_round))
        print(f"[RSI] campaign={c.campaign_id} round={i+1}/{max_r} contract={c.contract_hash} decision={decision}")
        if decision == "stop":
            break
    ledger.upsert_campaign(c, status="done")
    _try_sync_drover(ledger, c)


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
    p_org.add_argument("campaign_dir", help="Target campaign folder (e.g. /home/drover/embodied/docs/research_campaigns/<name>)")
    p_org.add_argument("--title", default="")
    p_org.add_argument("--no-sync", action="store_true")
    p_org.set_defaults(func=cmd_organize)

    p_probe = sub.add_parser("gpu-probe", help="Probe free GPUs across WAM-allowed hosts")
    p_probe.add_argument("--hosts", default="H200-1,H200-2,H20-96-1,H20-96-2,H20-96-3,H20-1,H20-2,H20-3")
    p_probe.add_argument("--timeout", type=int, default=12)
    p_probe.add_argument("--json", action="store_true")
    p_probe.set_defaults(func=cmd_gpu_probe)

    p_stat = sub.add_parser("status", help="Show campaign contract fingerprints, ledger, and GPU leases")
    p_stat.add_argument("campaign_dir")
    p_stat.set_defaults(func=cmd_status)

    p_run = sub.add_parser("run", help="Run deterministic RSI loop (hot-reloads math_framework.md each round)")
    p_run.add_argument("campaign_dir")
    p_run.add_argument("--max-rounds", type=int, default=0)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--survey-every-round", action="store_true")
    p_run.set_defaults(func=cmd_run)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
