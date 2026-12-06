"""Campaign contract, hot-editable mathematical framework, and integrity fingerprinting."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .benchmarks import BenchmarkSpec, ExternalBaselineSpec
from .code_check import PreRunCodeCheckConfig
from .curve_pruner import CurvePruningConfig
from .gpu_allocator import DEFAULT_RESERVE_FREE_GPUS, DEFAULT_SAFETY_VRAM_MARGIN_MB, discover_allowed_hosts
from .visual_gate import VisualGateConfig

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

STAGES = ("survey", "propose", "implement", "reflect")


def sha256_file(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def hash_paths(base_dir: Path, rel_paths: list[str]) -> str:
    """Compute a deterministic SHA-256 digest over a list of relative files or directories."""
    if not rel_paths:
        return ""
    base = base_dir.resolve()
    h = hashlib.sha256()
    for rel in sorted(set(str(p).strip() for p in rel_paths if str(p).strip())):
        target = (base / rel).resolve()
        h.update(f"ENTRY:{rel}\n".encode("utf-8"))
        if not target.exists():
            h.update(b"MISSING\n")
            continue
        if target.is_file():
            h.update(hashlib.sha256(target.read_bytes()).hexdigest().encode("utf-8"))
            h.update(b"\n")
        elif target.is_dir():
            for fp in sorted(p for p in target.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
                sub_rel = fp.relative_to(base).as_posix()
                h.update(f"FILE:{sub_rel}:".encode("utf-8"))
                h.update(hashlib.sha256(fp.read_bytes()).hexdigest().encode("utf-8"))
                h.update(b"\n")
    return h.hexdigest()[:24]


def load_yaml_or_json(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(raw)
    if yaml is not None:
        return yaml.safe_load(raw) or {}
    # Minimal fallback if PyYAML isn't installed
    return json.loads(raw)


def _int_or_default(val: Any, default: int) -> int:
    """Preserve explicit 0 instead of falling back via `val or default`."""
    if val is None or val == "":
        return default
    return int(val)


@dataclass
class DataSyncTarget:
    host: str
    remote_dir: str
    ssh_identity: str = ""
    rsync_extra_args: list[str] = field(default_factory=list)


@dataclass
class TerminationConfig:
    """Idea-level termination policy (hard evidence signals + 4-model majority review)."""

    enabled: bool = True
    max_stagnant_rounds: int = 3
    max_stagnant_gpu_hours: float = 24.0
    min_significant_gain: float = 0.01
    require_fix_attempt_before_stagnation_stop: bool = True
    review_quorum_ratio: float = 2.0 / 3.0  # >= 2/3 valid votes (i.e. 2/3, 3/3, or 2/2)
    min_valid_review_votes: int = 2
    keep_running_above_progress: float = 0.80  # >80% finished useful negative evidence runs finish naturally
    paseo_schedule_id: str = ""
    auto_pause_schedule: bool = True
    notify_feishu: bool = True


@dataclass
class DataLoopConfig:
    enabled: bool = False
    collect_every_rounds: int = 1
    shards: int = 2
    gpus_per_shard: int = 0
    execution_mode: str = "local_cpu"
    candidate_hosts: list[str] = field(default_factory=list)
    min_free_vram_mb: int = 16000
    collect_command_template: str = ""
    merge_command_template: str = ""
    output_root: str = ""
    merged_artifact_relpath: str = "merged_dataset.jsonl"
    manifest_relpath: str = "manifest.json"
    min_episodes_total: int = 0
    shard_timeout_sec: int = 3600
    sync_targets: list[DataSyncTarget] = field(default_factory=list)


@dataclass
class CampaignContract:
    root: Path
    campaign_id: str
    title: str
    track_id: str
    dataset_task: str
    eval_protocol: str
    primary_metric_name: str
    higher_is_better: bool
    baseline_arm: str
    baseline_score: float | None
    repo_cwd: str
    remote_work_root: str
    allowed_edit_paths: list[str]
    frozen_eval_paths: list[str]
    candidate_hosts: list[str]
    min_free_vram_mb: int
    gpus_per_arm: int
    max_rounds: int
    arms_per_round: int
    arm_timeout_sec: int
    thinker_backend: str  # paseo | codex | claude | tokenhub
    thinker_provider: str  # antigravity | codex | claude | tokenhub
    thinker_mode: str
    eval_command_template: str
    train_command_template: str
    metric_json_key: str
    metric_regex: str
    early_stop_patterns: list[str]
    drover_addr: str
    math_framework_text: str
    # P0 integrity, concurrency, CPU/GPU, and holdout guards
    thinker_model: str = "gemini-4-neon"
    max_parallel_arms: int = 4
    execution_mode: str = "remote_gpu"  # remote_gpu | local_cpu | remote_cpu
    benchmark_origin: str = "public_official"  # public_official | custom_justified
    custom_benchmark_justification: str = ""
    metrics_json_filename: str = "metrics.json"
    allow_log_regex_fallback: bool = False
    allow_spec_command_override: bool = False
    freeze_contract_across_rounds: bool = True
    worktree_root: str = ""
    holdout_eval_command: str = ""
    poll_sec: int = 15
    # Two-stage train/eval, smoke gate, multi-seed, resume, multi-benchmark & external papers
    smoke_command_template: str = ""
    smoke_timeout_sec: int = 180
    eval_seeds: list[int] = field(default_factory=list)
    resume_if_metrics_exists: bool = False
    checkpoint_glob: str = ""
    inherit_parent_checkpoint: bool = False
    benchmark_aggregation: str = "weighted_mean"  # weighted_mean | worst_improvement
    benchmarks: list[BenchmarkSpec] = field(default_factory=list)
    external_baselines: list[ExternalBaselineSpec] = field(default_factory=list)
    visual_gate: VisualGateConfig = field(default_factory=VisualGateConfig)
    curve_pruning: CurvePruningConfig = field(default_factory=CurvePruningConfig)
    data_loop: DataLoopConfig = field(default_factory=DataLoopConfig)
    code_check: PreRunCodeCheckConfig = field(default_factory=PreRunCodeCheckConfig)
    termination: TerminationConfig = field(default_factory=TerminationConfig)
    gpu_lease_mode: str = "exclusive"  # exclusive | shared_self
    reserve_free_gpus: int = DEFAULT_RESERVE_FREE_GPUS
    safety_vram_margin_mb: int = DEFAULT_SAFETY_VRAM_MARGIN_MB
    prefer_large_vram: bool = False
    # Evolution (MAP-Elites + Novelty Rejection + UCB1 Bandit + LabWeft export)
    evolution_enabled: bool = True
    num_islands: int = 2
    migrate_every_rounds: int = 2
    novelty_gate_enabled: bool = True
    novelty_llm_enabled: bool = True
    novelty_model: str = "antigravity:gemini-4-neon"
    bandit_enabled: bool = False
    bandit_models: list[str] = field(default_factory=list)
    multi_model_ideation: bool = True
    ideation_models: list[str] = field(default_factory=list)
    ideas_per_model: int = 2
    auto_export_labweft: bool = True
    prompts: dict[str, str] = field(default_factory=dict)
    fingerprints: dict[str, str] = field(default_factory=dict)

    @property
    def contract_hash(self) -> str:
        payload = json.dumps(self.fingerprints, sort_keys=True).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]


def load_campaign(campaign_dir: Path) -> CampaignContract:
    campaign_dir = campaign_dir.resolve()
    cfg_path = campaign_dir / "campaign.yaml"
    if not cfg_path.exists():
        cfg_path = campaign_dir / "campaign.json"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Missing campaign.yaml in {campaign_dir}")

    cfg = load_yaml_or_json(cfg_path)
    math_path = campaign_dir / cfg.get("math_framework_file", "math_framework.md")
    math_text = math_path.read_text(encoding="utf-8") if math_path.exists() else ""

    repo_cwd = str(cfg.get("repo_cwd") or str(campaign_dir))
    frozen_eval_paths = list(cfg.get("frozen_eval_paths") or [])

    prompts: dict[str, str] = {}
    fps: dict[str, str] = {
        "campaign": sha256_file(cfg_path),
        "math_framework": sha256_file(math_path),
        "frozen_eval": hash_paths(Path(repo_cwd), frozen_eval_paths),
    }
    pdir = campaign_dir / "prompts"
    for stage in STAGES:
        p = pdir / f"{stage}.md"
        prompts[stage] = p.read_text(encoding="utf-8") if p.exists() else ""
        fps[f"prompt_{stage}"] = sha256_file(p)

    gpu = cfg.get("gpu") or {}
    thinker = cfg.get("thinker") or {}
    exec_cfg = cfg.get("execution") or {}
    metric_cfg = cfg.get("metric") or {}
    evo_cfg = cfg.get("evolution") or {}

    benchmarks: list[BenchmarkSpec] = []
    for raw_b in cfg.get("benchmarks") or []:
        if not isinstance(raw_b, dict) or not raw_b.get("id"):
            continue
        benchmarks.append(
            BenchmarkSpec(
                id=str(raw_b["id"]),
                name_zh=str(raw_b.get("name_zh") or raw_b.get("name") or raw_b["id"]),
                json_key=str(raw_b.get("json_key") or raw_b["id"]),
                higher_is_better=bool(raw_b.get("higher_is_better", metric_cfg.get("higher_is_better", True))),
                weight=float(raw_b.get("weight", 1.0)),
                baseline_score=float(raw_b["baseline_score"]) if raw_b.get("baseline_score") is not None else None,
                target_score=float(raw_b["target_score"]) if raw_b.get("target_score") is not None else None,
                min_floor=float(raw_b["min_floor"]) if raw_b.get("min_floor") is not None else None,
                max_regression=float(raw_b["max_regression"]) if raw_b.get("max_regression") is not None else None,
            )
        )

    external_baselines: list[ExternalBaselineSpec] = []
    for raw_eb in cfg.get("external_baselines") or []:
        if not isinstance(raw_eb, dict) or not (raw_eb.get("id") or raw_eb.get("paper_name")):
            continue
        raw_scores = raw_eb.get("scores") or {}
        clean_scores = {
            str(k): float(v)
            for k, v in raw_scores.items()
            if v is not None and not isinstance(v, bool)
        }
        external_baselines.append(
            ExternalBaselineSpec(
                id=str(raw_eb.get("id") or raw_eb["paper_name"]),
                paper_name=str(raw_eb.get("paper_name") or raw_eb["id"]),
                venue_year=str(raw_eb.get("venue_year") or ""),
                source_type=str(raw_eb.get("source_type") or ("rerun_same_protocol" if raw_eb.get("command") else "paper_reported")),
                command=str(raw_eb.get("command") or ""),
                scores=clean_scores,
                notes=str(raw_eb.get("notes") or ""),
            )
        )

    eval_seeds = [int(s) for s in (exec_cfg.get("eval_seeds") or [])]

    vg_raw = cfg.get("visual_gate") or {}
    visual_gate = VisualGateConfig(
        enabled=bool(vg_raw.get("enabled", False)),
        artifact_globs=list(vg_raw.get("artifact_globs") or ["*.png", "*.jpg", "*.jpeg", "*.webp", "figures/*.png", "rollouts/*.png"]),
        min_images=max(0, _int_or_default(vg_raw.get("min_images"), 1)),
        require_non_blank=bool(vg_raw.get("require_non_blank", True)),
        min_width=max(1, _int_or_default(vg_raw.get("min_width"), 64)),
        min_height=max(1, _int_or_default(vg_raw.get("min_height"), 64)),
        vlm_enabled=bool(vg_raw.get("vlm_enabled", False)),
        vlm_model=str(vg_raw.get("vlm_model") or "antigravity:gemini-4-neon"),
        criteria_zh=str(vg_raw.get("criteria_zh") or "检查画面是否存在穿模、贴图错乱、纯黑/纯白坏帧、物理作弊异常或图表文字截断重叠。"),
        block_on_fail=bool(vg_raw.get("block_on_fail", True)),
    )

    cp_raw = cfg.get("curve_pruning") or {}
    raw_floor_curve = cp_raw.get("floor_curve") or {}
    floor_curve = {int(k): float(v) for k, v in raw_floor_curve.items() if v is not None}
    curve_pruning = CurvePruningConfig(
        enabled=bool(cp_raw.get("enabled", False)),
        progress_jsonl_filename=str(cp_raw.get("progress_jsonl_filename") or "progress.jsonl"),
        progress_regex=str(cp_raw.get("progress_regex") or ""),
        step_key=str(cp_raw.get("step_key") or "step"),
        metric_key=str(cp_raw.get("metric_key") or metric_cfg.get("json_key") or "success_rate"),
        higher_is_better=bool(cp_raw.get("higher_is_better", metric_cfg.get("higher_is_better", True))),
        min_steps=max(0, _int_or_default(cp_raw.get("min_steps"), 100)),
        check_milestones=[int(x) for x in (cp_raw.get("check_milestones") or [])],
        min_completed_history=max(1, _int_or_default(cp_raw.get("min_completed_history"), 2)),
        keep_top_fraction=float(cp_raw.get("keep_top_fraction", 0.5)),
        margin=float(cp_raw.get("margin", 0.0)),
        patience_checks=max(1, _int_or_default(cp_raw.get("patience_checks"), 2)),
        floor_curve=floor_curve,
    )

    dl_raw = cfg.get("data_loop") or {}
    sync_targets: list[DataSyncTarget] = []
    for raw_st in dl_raw.get("sync_targets") or []:
        if isinstance(raw_st, dict) and raw_st.get("remote_dir"):
            sync_targets.append(
                DataSyncTarget(
                    host=str(raw_st.get("host") or "local"),
                    remote_dir=str(raw_st["remote_dir"]),
                    ssh_identity=str(raw_st.get("ssh_identity") or ""),
                    rsync_extra_args=list(raw_st.get("rsync_extra_args") or []),
                )
            )
    dl_gpus = _int_or_default(dl_raw.get("gpus_per_shard"), 0)
    dl_mode = str(dl_raw.get("execution_mode") or ("local_cpu" if dl_gpus == 0 else "remote_gpu")).strip().lower()
    data_loop = DataLoopConfig(
        enabled=bool(dl_raw.get("enabled", False)),
        collect_every_rounds=max(1, _int_or_default(dl_raw.get("collect_every_rounds"), 1)),
        shards=max(1, _int_or_default(dl_raw.get("shards"), 2)),
        gpus_per_shard=max(0, dl_gpus),
        execution_mode=dl_mode,
        candidate_hosts=list(dl_raw.get("candidate_hosts") or []),
        min_free_vram_mb=_int_or_default(dl_raw.get("min_free_vram_mb"), 16000),
        collect_command_template=str(dl_raw.get("collect_command") or dl_raw.get("collect_command_template") or ""),
        merge_command_template=str(dl_raw.get("merge_command") or dl_raw.get("merge_command_template") or ""),
        output_root=str(dl_raw.get("output_root") or ""),
        merged_artifact_relpath=str(dl_raw.get("merged_artifact_relpath") or "merged_dataset.jsonl"),
        manifest_relpath=str(dl_raw.get("manifest_relpath") or "manifest.json"),
        min_episodes_total=max(0, _int_or_default(dl_raw.get("min_episodes_total"), 0)),
        shard_timeout_sec=max(30, _int_or_default(dl_raw.get("shard_timeout_sec"), 3600)),
        sync_targets=sync_targets,
    )

    cc_raw = cfg.get("code_check") or {}
    code_check = PreRunCodeCheckConfig(
        enabled=bool(cc_raw.get("enabled", True)),
        llm_diff_check=bool(cc_raw.get("llm_diff_check", True)),
        reviewer_model=str(cc_raw.get("reviewer_model") or ""),
        timeout_sec=max(10, _int_or_default(cc_raw.get("timeout_sec"), 45)),
        max_fix_attempts=min(1, max(0, _int_or_default(cc_raw.get("max_fix_attempts"), 1))),
        block_on_syntax_error=bool(cc_raw.get("block_on_syntax_error", True)),
        block_on_empty_diff=bool(cc_raw.get("block_on_empty_diff", False)),
        block_on_fatal_llm=bool(cc_raw.get("block_on_fatal_llm", True)),
    )

    term_raw = cfg.get("termination") or {}
    termination = TerminationConfig(
        enabled=bool(term_raw.get("enabled", True)),
        max_stagnant_rounds=max(1, _int_or_default(term_raw.get("max_stagnant_rounds"), 3)),
        max_stagnant_gpu_hours=float(term_raw.get("max_stagnant_gpu_hours", 24.0)),
        min_significant_gain=float(term_raw.get("min_significant_gain", 0.01)),
        require_fix_attempt_before_stagnation_stop=bool(
            term_raw.get("require_fix_attempt_before_stagnation_stop", True)
        ),
        review_quorum_ratio=float(term_raw.get("review_quorum_ratio", 2.0 / 3.0)),
        min_valid_review_votes=max(2, _int_or_default(term_raw.get("min_valid_review_votes"), 2)),
        keep_running_above_progress=float(term_raw.get("keep_running_above_progress", 0.80)),
        paseo_schedule_id=str(term_raw.get("paseo_schedule_id") or cfg.get("paseo_schedule_id") or ""),
        auto_pause_schedule=bool(term_raw.get("auto_pause_schedule", True)),
        notify_feishu=bool(term_raw.get("notify_feishu", True)),
    )

    gpu_lease_mode = str(gpu.get("lease_mode") or gpu.get("mode") or "exclusive").strip().lower().replace("-", "_")
    if gpu_lease_mode not in ("exclusive", "shared_self"):
        gpu_lease_mode = "exclusive"
    reserve_free_gpus = max(0, _int_or_default(gpu.get("reserve_free_gpus"), DEFAULT_RESERVE_FREE_GPUS))
    safety_vram_margin_mb = max(0, _int_or_default(gpu.get("safety_vram_margin_mb"), DEFAULT_SAFETY_VRAM_MARGIN_MB))
    prefer_large_vram = bool(gpu.get("prefer_large_vram", False))

    gpus_per_arm = _int_or_default(gpu.get("gpus_per_arm"), 1)
    if gpus_per_arm < 0:
        raise ValueError(f"gpus_per_arm must be >= 0, got {gpus_per_arm}")

    arms_per_round = max(1, _int_or_default(cfg.get("arms_per_round"), 4))
    default_parallel = min(arms_per_round, 6)
    max_parallel_arms = max(1, _int_or_default(exec_cfg.get("max_parallel_arms"), default_parallel))

    raw_hosts = gpu.get("candidate_hosts")
    if not raw_hosts or raw_hosts == "auto" or raw_hosts == ["auto"]:
        resolved_hosts = discover_allowed_hosts()
    else:
        resolved_hosts = list(raw_hosts)

    benchmark_origin = str(cfg.get("benchmark_origin") or "public_official").strip().lower()
    if benchmark_origin not in ("public_official", "custom_justified"):
        benchmark_origin = "public_official"
    custom_benchmark_justification = str(cfg.get("custom_benchmark_justification") or "").strip()

    default_exec_mode = "local_cpu" if gpus_per_arm == 0 else "remote_gpu"
    execution_mode = str(exec_cfg.get("mode") or default_exec_mode).strip().lower()
    if execution_mode not in ("remote_gpu", "local_cpu", "remote_cpu"):
        raise ValueError(f"Unsupported execution.mode: {execution_mode}")
    if gpus_per_arm == 0 and execution_mode == "remote_gpu":
        execution_mode = "local_cpu"

    return CampaignContract(
        root=campaign_dir,
        campaign_id=str(cfg.get("campaign_id") or campaign_dir.name),
        title=str(cfg.get("title") or campaign_dir.name),
        track_id=str(cfg.get("track_id") or ""),
        dataset_task=str(cfg.get("dataset_task") or cfg.get("title") or campaign_dir.name),
        eval_protocol=str(cfg.get("eval_protocol") or ""),
        primary_metric_name=str(metric_cfg.get("name") or "primary_score"),
        higher_is_better=bool(metric_cfg.get("higher_is_better", True)),
        baseline_arm=str(cfg.get("baseline_arm") or "baseline"),
        baseline_score=float(cfg["baseline_score"]) if cfg.get("baseline_score") is not None else None,
        repo_cwd=repo_cwd,
        remote_work_root=str(exec_cfg.get("remote_work_root") or f"/tmp/rsi_{campaign_dir.name}"),
        allowed_edit_paths=list(cfg.get("allowed_edit_paths") or []),
        frozen_eval_paths=frozen_eval_paths,
        candidate_hosts=resolved_hosts,
        min_free_vram_mb=_int_or_default(gpu.get("min_free_vram_mb"), 18000),
        gpus_per_arm=gpus_per_arm,
        max_rounds=max(1, _int_or_default(cfg.get("max_rounds"), 5)),
        arms_per_round=arms_per_round,
        arm_timeout_sec=max(1, _int_or_default(exec_cfg.get("arm_timeout_sec"), 7200)),
        thinker_backend=str(thinker.get("backend") or "paseo"),
        thinker_provider=str(thinker.get("provider") or "antigravity"),
        thinker_mode=str(thinker.get("mode") or "full-access"),
        thinker_model=str(thinker.get("model") or "gemini-4-neon"),
        eval_command_template=str(exec_cfg.get("eval_command") or ""),
        train_command_template=str(exec_cfg.get("train_command") or ""),
        metric_json_key=str(metric_cfg.get("json_key") or "success_rate"),
        metric_regex=str(metric_cfg.get("regex") or r"primary_metric\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)"),
        early_stop_patterns=list(
            exec_cfg.get("early_stop_patterns")
            or [
                "CUDA out of memory",
                "OutOfMemoryError",
                "loss=nan",
                "loss: nan",
                "RuntimeError: NaN",
            ]
        ),
        drover_addr=str(cfg.get("drover_addr") or "http://172.29.250.1:18097"),
        math_framework_text=math_text,
        max_parallel_arms=max_parallel_arms,
        execution_mode=execution_mode,
        benchmark_origin=benchmark_origin,
        custom_benchmark_justification=custom_benchmark_justification,
        metrics_json_filename=str(metric_cfg.get("json_file") or "metrics.json"),
        allow_log_regex_fallback=bool(metric_cfg.get("allow_log_regex_fallback", False)),
        allow_spec_command_override=bool(exec_cfg.get("allow_spec_command_override", False)),
        freeze_contract_across_rounds=bool(cfg.get("freeze_contract_across_rounds", True)),
        worktree_root=str(exec_cfg.get("worktree_root") or str(campaign_dir / ".worktrees")),
        holdout_eval_command=str(exec_cfg.get("holdout_eval_command") or ""),
        poll_sec=max(1, _int_or_default(exec_cfg.get("poll_sec"), 15)),
        smoke_command_template=str(exec_cfg.get("smoke_command") or ""),
        smoke_timeout_sec=max(10, _int_or_default(exec_cfg.get("smoke_timeout_sec"), 180)),
        eval_seeds=eval_seeds,
        resume_if_metrics_exists=bool(exec_cfg.get("resume_if_metrics_exists", False)),
        checkpoint_glob=str(exec_cfg.get("checkpoint_glob") or ""),
        inherit_parent_checkpoint=bool(exec_cfg.get("inherit_parent_checkpoint", False)),
        benchmark_aggregation=str(metric_cfg.get("benchmark_aggregation") or "weighted_mean"),
        benchmarks=benchmarks,
        external_baselines=external_baselines,
        visual_gate=visual_gate,
        curve_pruning=curve_pruning,
        data_loop=data_loop,
        code_check=code_check,
        termination=termination,
        gpu_lease_mode=gpu_lease_mode,
        reserve_free_gpus=reserve_free_gpus,
        safety_vram_margin_mb=safety_vram_margin_mb,
        prefer_large_vram=prefer_large_vram,
        evolution_enabled=bool(evo_cfg.get("enabled", True)),
        num_islands=max(1, _int_or_default(evo_cfg.get("num_islands"), 2)),
        migrate_every_rounds=max(1, _int_or_default(evo_cfg.get("migrate_every_rounds"), 2)),
        novelty_gate_enabled=bool(evo_cfg.get("novelty_gate", True)),
        novelty_llm_enabled=bool(evo_cfg.get("novelty_llm_gate", True)),
        novelty_model=str(evo_cfg.get("novelty_model") or "antigravity:gemini-4-neon"),
        bandit_enabled=bool(evo_cfg.get("bandit_enabled", False)),
        bandit_models=list(
            evo_cfg.get("bandit_models")
            or ["antigravity:gemini-4-neon", "codex:gpt-6.2-astra"]
        ),
        multi_model_ideation=bool(
            evo_cfg.get("multi_model_ideation", not bool(evo_cfg.get("bandit_enabled", False)))
        ),
        ideation_models=list(
            evo_cfg.get("ideation_models")
            or [
                "antigravity:gemini-4-neon",
                "codex:gpt-6.2-astra",
                "antigravity:claude-opus-5-5",
            ]
        ),
        ideas_per_model=max(1, _int_or_default(evo_cfg.get("ideas_per_model"), 2)),
        auto_export_labweft=bool(evo_cfg.get("auto_export_labweft", True)),
        prompts=prompts,
        fingerprints=fps,
    )
