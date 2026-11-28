"""Campaign contract, hot-editable mathematical framework, and prompt fingerprinting."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

STAGES = ("survey", "propose", "implement", "reflect")


def sha256_file(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_yaml_or_json(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(raw)
    if yaml is not None:
        return yaml.safe_load(raw) or {}
    # Minimal fallback if PyYAML isn't installed
    return json.loads(raw)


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
    thinker_backend: str  # paseo | codex | claude
    thinker_provider: str  # codex | claude
    thinker_mode: str
    eval_command_template: str
    train_command_template: str
    metric_json_key: str
    metric_regex: str
    early_stop_patterns: list[str]
    drover_addr: str
    math_framework_text: str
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

    prompts: dict[str, str] = {}
    fps: dict[str, str] = {
        "campaign": sha256_file(cfg_path),
        "math_framework": sha256_file(math_path),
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
        baseline_score=cfg.get("baseline_score"),
        repo_cwd=str(cfg.get("repo_cwd") or str(campaign_dir)),
        remote_work_root=str(exec_cfg.get("remote_work_root") or f"/tmp/rsi_{campaign_dir.name}"),
        allowed_edit_paths=list(cfg.get("allowed_edit_paths") or []),
        frozen_eval_paths=list(cfg.get("frozen_eval_paths") or []),
        candidate_hosts=list(gpu.get("candidate_hosts") or ["H200-1", "H200-2", "H20-96-1", "H20-96-2", "H20-96-3", "H20-1", "H20-2", "H20-3"]),
        min_free_vram_mb=int(gpu.get("min_free_vram_mb") or 22000),
        gpus_per_arm=int(gpu.get("gpus_per_arm") or 1),
        max_rounds=int(cfg.get("max_rounds") or 5),
        arms_per_round=int(cfg.get("arms_per_round") or 2),
        arm_timeout_sec=int(exec_cfg.get("arm_timeout_sec") or 7200),
        thinker_backend=str(thinker.get("backend") or "paseo"),
        thinker_provider=str(thinker.get("provider") or "codex"),
        thinker_mode=str(thinker.get("mode") or "full-access"),
        eval_command_template=str(exec_cfg.get("eval_command") or ""),
        train_command_template=str(exec_cfg.get("train_command") or ""),
        metric_json_key=str(metric_cfg.get("json_key") or "success_rate"),
        metric_regex=str(metric_cfg.get("regex") or r"primary_metric\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)"),
        early_stop_patterns=list(exec_cfg.get("early_stop_patterns") or [
            "CUDA out of memory",
            "OutOfMemoryError",
            "loss=nan",
            "loss: nan",
            "RuntimeError: NaN",
        ]),
        drover_addr=str(cfg.get("drover_addr") or "http://172.29.250.1:18097"),
        math_framework_text=math_text,
        prompts=prompts,
        fingerprints=fps,
    )
