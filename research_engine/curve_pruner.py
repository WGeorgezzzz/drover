"""Dynamic Learning-Curve Early Stopping / ASHA-style Online Pruner (训练中途看曲线提前止损).

Monitors live progress points (from progress.jsonl or structured log regex) during training/eval.
Compares intermediate step-vs-metric readings against:
1. Explicit milestone floor curves (`floor_curve: {step: threshold}`), and/or
2. Historical arms in SQLite (`arm_progress_curves`) using an ASHA top-fraction rung rule.
Requires `patience_checks` consecutive violations past `min_steps` before pruning to avoid killing
noisy but promising runs.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CurvePruningConfig:
    enabled: bool = False
    progress_jsonl_filename: str = "progress.jsonl"
    progress_regex: str = ""  # Optional regex with 2 groups: (step, metric), e.g. r"step=(\d+).*?val=([0-9.]+)"
    step_key: str = "step"
    metric_key: str = ""  # Defaults to campaign metric_json_key
    higher_is_better: bool = True
    min_steps: int = 100
    check_milestones: list[int] = field(default_factory=list)
    min_completed_history: int = 2
    keep_top_fraction: float = 0.5
    margin: float = 0.0
    patience_checks: int = 2
    floor_curve: dict[int, float] = field(default_factory=dict)  # step -> hard min (or max if lower_is_better)


def extract_progress_points(
    progress_jsonl_text: str = "",
    log_tail: str = "",
    *,
    step_key: str = "step",
    metric_key: str = "metric",
    progress_regex: str = "",
) -> list[tuple[int, float]]:
    """Parse finite (step, metric) points from progress.jsonl and/or log lines."""
    by_step: dict[int, float] = {}

    if progress_jsonl_text:
        for line in progress_jsonl_text.splitlines():
            s = line.strip()
            if not s or not s.startswith("{"):
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            raw_step = obj.get(step_key)
            raw_val = obj.get(metric_key)
            if raw_step is None or raw_val is None or isinstance(raw_step, bool) or isinstance(raw_val, bool):
                continue
            try:
                st = int(float(raw_step))
                val = float(raw_val)
                if math.isfinite(val):
                    by_step[st] = val
            except (TypeError, ValueError):
                continue

    if progress_regex and log_tail:
        try:
            rx = re.compile(progress_regex)
            for m in rx.finditer(log_tail):
                if m.lastindex and m.lastindex >= 2:
                    st = int(float(m.group(1)))
                    val = float(m.group(2))
                    if math.isfinite(val):
                        by_step[st] = val
        except Exception:
            pass

    return sorted(by_step.items(), key=lambda x: x[0])


class CurveStore:
    """SQLite persistence for arm training curves used by ASHA rung comparison."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS arm_progress_curves (
                    campaign_id TEXT NOT NULL,
                    arm_id TEXT NOT NULL,
                    step INTEGER NOT NULL,
                    metric REAL NOT NULL,
                    recorded_at REAL NOT NULL,
                    PRIMARY KEY (campaign_id, arm_id, step)
                )
                """
            )
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def record_points(self, campaign_id: str, arm_id: str, points: list[tuple[int, float]]) -> None:
        if not points:
            return
        now = time.time()
        with self._lock, self._con() as con:
            con.executemany(
                """
                INSERT INTO arm_progress_curves (campaign_id, arm_id, step, metric, recorded_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id, arm_id, step) DO UPDATE SET
                    metric=excluded.metric, recorded_at=excluded.recorded_at
                """,
                [(campaign_id, arm_id, int(st), float(val), now) for st, val in points],
            )
            con.commit()

    def get_arm_curve(self, campaign_id: str, arm_id: str) -> list[tuple[int, float]]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT step, metric FROM arm_progress_curves WHERE campaign_id=? AND arm_id=? ORDER BY step ASC",
                (campaign_id, arm_id),
            ).fetchall()
            return [(int(r[0]), float(r[1])) for r in rows]

    def get_reference_metrics_at_step(
        self,
        campaign_id: str,
        step: int,
        *,
        exclude_arm_id: str = "",
        tolerance_ratio: float = 0.15,
    ) -> list[float]:
        """Collect one closest metric reading per historical arm near `step`."""
        lo = int(math.floor(step * (1.0 - tolerance_ratio)))
        hi = int(math.ceil(step * (1.0 + tolerance_ratio)))
        with self._lock, self._con() as con:
            rows = con.execute(
                """
                SELECT arm_id, step, metric FROM arm_progress_curves
                WHERE campaign_id=? AND arm_id != ? AND step BETWEEN ? AND ?
                """,
                (campaign_id, exclude_arm_id, lo, hi),
            ).fetchall()
        closest_by_arm: dict[str, tuple[int, float]] = {}
        for aid, st, val in rows:
            dist = abs(int(st) - step)
            prev = closest_by_arm.get(str(aid))
            if prev is None or dist < prev[0]:
                closest_by_arm[str(aid)] = (dist, float(val))
        return [v for _, v in closest_by_arm.values()]


class ASHAOnlinePruner:
    """Stateful per-arm online curve evaluator passed into local/remote execution watch loops."""

    def __init__(
        self,
        store: CurveStore,
        cfg: CurvePruningConfig,
        *,
        campaign_id: str,
        arm_id: str,
        default_metric_key: str,
    ):
        self.store = store
        self.cfg = cfg
        self.campaign_id = campaign_id
        self.arm_id = arm_id
        self.metric_key = cfg.metric_key or default_metric_key
        self._last_checked_step: int = -1
        self._bad_streak: int = 0
        self.recorded_points: list[tuple[int, float]] = []

    def _is_worse(self, val: float, threshold: float) -> bool:
        if self.cfg.higher_is_better:
            return val < (threshold - abs(self.cfg.margin))
        return val > (threshold + abs(self.cfg.margin))

    def _compute_asha_threshold(self, ref_vals: list[float]) -> float:
        # Sort best-first: descending if higher_is_better else ascending
        ordered = sorted(ref_vals, reverse=self.cfg.higher_is_better)
        keep_n = max(1, int(math.ceil(len(ordered) * min(1.0, max(0.05, self.cfg.keep_top_fraction)))))
        return ordered[keep_n - 1]

    def check(self, *, progress_jsonl_text: str = "", log_tail: str = "") -> str | None:
        """Inspect latest training progress; return prune reason string to kill, or None to continue."""
        if not self.cfg.enabled:
            return None
        pts = extract_progress_points(
            progress_jsonl_text,
            log_tail,
            step_key=self.cfg.step_key,
            metric_key=self.metric_key,
            progress_regex=self.cfg.progress_regex,
        )
        if not pts:
            return None
        self.store.record_points(self.campaign_id, self.arm_id, pts)
        self.recorded_points = pts

        # Evaluate only newly observed steps strictly beyond the last evaluated step
        new_pts = [(st, val) for st, val in pts if st > self._last_checked_step]
        if not new_pts:
            return None

        for step, val in new_pts:
            self._last_checked_step = step
            if step < self.cfg.min_steps:
                continue

            violation_reason: str | None = None

            # 1. Explicit milestone floor curve check
            if self.cfg.floor_curve:
                reached = [ms for ms in sorted(self.cfg.floor_curve.keys()) if step >= ms]
                if reached:
                    ms = reached[-1]
                    floor_val = float(self.cfg.floor_curve[ms])
                    if self._is_worse(val, floor_val):
                        op = "<" if self.cfg.higher_is_better else ">"
                        violation_reason = (
                            f"step={step} 指标={val:.4f} {op} 预设进度底线 {floor_val:.4f} (里程碑≥{ms})"
                        )

            # 2. Historical ASHA rung check
            if violation_reason is None:
                milestone_ok = (not self.cfg.check_milestones) or any(
                    abs(step - ms) <= max(1, int(ms * 0.15)) or step >= ms for ms in self.cfg.check_milestones
                )
                if milestone_ok:
                    refs = self.store.get_reference_metrics_at_step(
                        self.campaign_id,
                        step,
                        exclude_arm_id=self.arm_id,
                    )
                    if len(refs) >= self.cfg.min_completed_history:
                        thresh = self._compute_asha_threshold(refs)
                        if self._is_worse(val, thresh):
                            op = "<" if self.cfg.higher_is_better else ">"
                            violation_reason = (
                                f"step={step} 指标={val:.4f} {op} 历史前{int(self.cfg.keep_top_fraction*100)}%门槛 "
                                f"{thresh:.4f} (参考历史={len(refs)}路)"
                            )

            if violation_reason:
                self._bad_streak += 1
                if self._bad_streak >= max(1, self.cfg.patience_checks):
                    return f"curve_pruned: {violation_reason} (连续{self._bad_streak}次不达标，提前止损)"
            else:
                self._bad_streak = 0

        return None
