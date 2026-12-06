"""Multi-benchmark evaluation, Pareto/floor regression guards, multi-seed stats, and external-paper comparison matrix."""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

def signed_improvement(val: float, base: float, higher_is_better: bool) -> float:
    return (val - base) if higher_is_better else (base - val)


@dataclass
class BenchmarkSpec:
    id: str
    name_zh: str
    json_key: str
    higher_is_better: bool = True
    weight: float = 1.0
    baseline_score: float | None = None
    target_score: float | None = None
    min_floor: float | None = None  # hard minimum (if higher_is_better) or hard maximum (if lower_is_better)
    max_regression: float | None = None  # max allowed drop vs baseline_score (positive magnitude)


@dataclass
class ExternalBaselineSpec:
    id: str
    paper_name: str
    venue_year: str = ""
    source_type: str = "paper_reported"  # rerun_same_protocol | paper_reported
    command: str = ""
    scores: dict[str, float] = field(default_factory=dict)  # benchmark_id -> numeric score
    notes: str = ""


def _lookup_finite(data: dict[str, Any], key: str) -> float | None:
    if not isinstance(data, dict) or not key:
        return None

    def _to_f(v: Any) -> float | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        f = float(v)
        return f if math.isfinite(f) else None

    if "." in key:
        cur: Any = data
        ok = True
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok:
            val = _to_f(cur)
            if val is not None:
                return val

    if key in data:
        val = _to_f(data[key])
        if val is not None:
            return val

    for v in data.values():
        if isinstance(v, dict):
            found = _lookup_finite(v, key)
            if found is not None:
                return found
    return None


def aggregate_per_seed_metrics(
    per_seed_list: list[dict[str, Any]],
    benchmarks: list[BenchmarkSpec],
    primary_key: str = "",
) -> dict[str, Any]:
    """Aggregate multiple seed metrics.json objects into mean, sample std, and per-seed breakdown."""
    if not per_seed_list:
        return {}
    if len(per_seed_list) == 1:
        out = dict(per_seed_list[0])
        out.setdefault("_seeds_count", 1)
        return out

    keys_to_agg: list[tuple[str, str]] = [(b.id, b.json_key) for b in benchmarks]
    if primary_key and all(k != primary_key for _, k in keys_to_agg):
        keys_to_agg.append((primary_key, primary_key))

    agg: dict[str, Any] = {"_seeds_count": len(per_seed_list), "_per_seed": per_seed_list, "_std": {}}
    for bid, jkey in keys_to_agg:
        vals = [v for d in per_seed_list if (v := _lookup_finite(d, jkey)) is not None]
        if not vals:
            continue
        mean_v = statistics.mean(vals)
        std_v = statistics.stdev(vals) if len(vals) >= 2 else 0.0
        agg[jkey] = round(mean_v, 6)
        if bid != jkey:
            agg[bid] = round(mean_v, 6)
        agg["_std"][bid] = round(std_v, 6)
    return agg


def evaluate_multi_benchmarks(
    raw_metrics: dict[str, Any],
    benchmarks: list[BenchmarkSpec],
    *,
    aggregation: str = "weighted_mean",  # weighted_mean | worst_improvement
) -> dict[str, Any]:
    """Evaluate a candidate across all configured benchmarks, checking floors, regressions, and Pareto status."""
    if not benchmarks:
        return {"enabled": False}

    per_bench: dict[str, dict[str, Any]] = {}
    floor_violations: list[str] = []
    regression_violations: list[str] = []
    missing_benchmarks: list[str] = []

    weighted_sum = 0.0
    weight_total = 0.0
    improvements: list[float] = []
    improved_count = 0
    regressed_count = 0
    targets_met = 0
    targets_total = 0

    for b in benchmarks:
        val = _lookup_finite(raw_metrics, b.json_key)
        if val is None:
            val = _lookup_finite(raw_metrics, b.id)
        if val is None:
            missing_benchmarks.append(b.name_zh or b.id)
            per_bench[b.id] = {
                "id": b.id,
                "name_zh": b.name_zh or b.id,
                "value": None,
                "status": "missing",
            }
            continue

        imp: float | None = None
        if b.baseline_score is not None:
            imp = signed_improvement(val, float(b.baseline_score), b.higher_is_better)
            improvements.append(imp)
            if imp > 1e-9:
                improved_count += 1
            elif imp < -1e-9:
                regressed_count += 1

        # Hard floor guard
        floor_ok = True
        if b.min_floor is not None:
            floor_ok = (val >= b.min_floor) if b.higher_is_better else (val <= b.min_floor)
            if not floor_ok:
                op = ">=" if b.higher_is_better else "<="
                floor_violations.append(f"{b.name_zh or b.id}: {val:.4f} 未达到底线 {op} {b.min_floor}")

        # Max regression guard (prevents Rob-Peter-to-Pay-Paul across test sets)
        reg_ok = True
        if b.max_regression is not None and imp is not None and imp < -abs(b.max_regression):
            reg_ok = False
            regression_violations.append(
                f"{b.name_zh or b.id}: 相对基线退化 {imp:+.4f}，超过最大允许退化 {b.max_regression}"
            )

        target_hit: bool | None = None
        if b.target_score is not None:
            targets_total += 1
            target_hit = (val >= b.target_score) if b.higher_is_better else (val <= b.target_score)
            if target_hit:
                targets_met += 1

        # Weighted aggregation score (if baseline known, aggregate signed improvement; else raw direction-aligned score)
        score_term = imp if imp is not None else (val if b.higher_is_better else -val)
        w = max(0.0, float(b.weight))
        weighted_sum += w * score_term
        weight_total += w

        per_bench[b.id] = {
            "id": b.id,
            "name_zh": b.name_zh or b.id,
            "value": val,
            "std": (raw_metrics.get("_std") or {}).get(b.id),
            "baseline": b.baseline_score,
            "improvement": round(imp, 6) if imp is not None else None,
            "target": b.target_score,
            "target_hit": target_hit,
            "floor_ok": floor_ok,
            "regression_ok": reg_ok,
            "higher_is_better": b.higher_is_better,
            "status": "ok" if (floor_ok and reg_ok) else "guard_failed",
        }

    guard_passed = not missing_benchmarks and not floor_violations and not regression_violations
    if not guard_passed:
        pareto_status = "guard_violated"
    elif improved_count == len(benchmarks) and regressed_count == 0:
        pareto_status = "all_improved"
    elif improved_count > 0 and regressed_count > 0:
        pareto_status = "mixed_tradeoff"
    elif improved_count > 0:
        pareto_status = "partial_improved"
    else:
        pareto_status = "no_gain"

    agg_score: float | None = None
    if not missing_benchmarks:
        if aggregation == "worst_improvement" and improvements:
            agg_score = round(min(improvements), 6)
        elif weight_total > 0:
            agg_score = round(weighted_sum / weight_total, 6)

    return {
        "enabled": True,
        "guard_passed": guard_passed,
        "pareto_status": pareto_status,
        "aggregate_score": agg_score,
        "improved_count": improved_count,
        "regressed_count": regressed_count,
        "targets_met": targets_met,
        "targets_total": targets_total,
        "missing_benchmarks": missing_benchmarks,
        "floor_violations": floor_violations,
        "regression_violations": regression_violations,
        "per_benchmark": per_bench,
    }


def build_external_comparison_matrix(
    benchmarks: list[BenchmarkSpec],
    external_baselines: list[ExternalBaselineSpec],
    *,
    our_baseline_name: str,
    our_arms: list[dict[str, Any]],
    higher_is_better_default: bool = True,
) -> dict[str, Any]:
    """Build a unified Table-1 style matrix comparing external papers vs our baseline & best candidate."""
    if not benchmarks and not external_baselines:
        return {"enabled": False}

    cols = [
        {
            "id": b.id,
            "name_zh": b.name_zh or b.id,
            "higher_is_better": b.higher_is_better,
            "target": b.target_score,
            "min_floor": b.min_floor,
        }
        for b in benchmarks
    ]

    rows: list[dict[str, Any]] = []

    # 0. Separate live-rerun external baseline arms from our candidate arms
    ext_live_metrics: dict[str, dict[str, Any]] = {}
    candidate_arms: list[dict[str, Any]] = []
    ext_ids = {eb.id for eb in external_baselines}
    for a in our_arms:
        raw_m: dict[str, Any] = a.get("metrics_dict") or {}
        if not raw_m and a.get("metrics_json"):
            try:
                import json as _json
                raw_m = _json.loads(a["metrics_json"])
            except Exception:
                raw_m = {}
        ext_tag = str(raw_m.get("_external_baseline_id") or "")
        if not ext_tag:
            aid = str(a.get("arm_id") or "")
            for eid in ext_ids:
                if aid.endswith(f"-ext-{eid}"):
                    ext_tag = eid
                    break
        if ext_tag:
            if a.get("status") == "done" and not a.get("disqualified") and raw_m:
                ext_live_metrics[ext_tag] = raw_m
            continue
        candidate_arms.append((a, raw_m))

    # 1. External papers (overlay live same-protocol rerun scores if available)
    effective_externals: list[tuple[ExternalBaselineSpec, dict[str, float | None], dict[str, float | None], str]] = []
    for eb in external_baselines:
        live_m = ext_live_metrics.get(eb.id)
        merged_scores: dict[str, float | None] = {}
        merged_stds: dict[str, float | None] = {}
        eff_source = eb.source_type
        for b in benchmarks:
            val = eb.scores.get(b.id)
            std_v = None
            if live_m:
                lv = _lookup_finite(live_m, b.json_key)
                if lv is None:
                    lv = _lookup_finite(live_m, b.id)
                if lv is not None:
                    val = lv
                    eff_source = "rerun_same_protocol"
                std_v = (live_m.get("_std") or {}).get(b.id)
            merged_scores[b.id] = val
            merged_stds[b.id] = std_v
        effective_externals.append((eb, merged_scores, merged_stds, eff_source))
        rows.append(
            {
                "id": f"ext:{eb.id}",
                "name": eb.paper_name,
                "venue_year": eb.venue_year,
                "kind": "external",
                "source_type": eff_source,
                "source_label_zh": "同口径重跑" if eff_source == "rerun_same_protocol" else "原论文报告",
                "scores": merged_scores,
                "stds": merged_stds,
                "notes": eb.notes,
            }
        )

    # 2. Our baseline row (if per-benchmark baselines are given)
    if any(b.baseline_score is not None for b in benchmarks):
        rows.append(
            {
                "id": "ours:baseline",
                "name": our_baseline_name or "我方基线",
                "venue_year": "基线",
                "kind": "our_baseline",
                "source_type": "rerun_same_protocol",
                "source_label_zh": "同口径基线",
                "scores": {b.id: b.baseline_score for b in benchmarks},
                "stds": {b.id: None for b in benchmarks},
                "notes": "",
            }
        )

    # 3. Valid candidate arms (show top 4, guard-passed always ranked ahead)
    scored_candidates: list[tuple[int, float, dict[str, Any], dict[str, Any]]] = []
    for a, raw_m in candidate_arms:
        if a.get("status") != "done" or a.get("disqualified") or a.get("primary_metric") is None:
            continue
        ev = evaluate_multi_benchmarks(raw_m, benchmarks) if benchmarks else {"enabled": False}
        sort_key = (
            float(ev["aggregate_score"])
            if ev.get("enabled") and ev.get("aggregate_score") is not None
            else (float(a["primary_metric"]) if higher_is_better_default else -float(a["primary_metric"]))
        )
        passed_flag = 1 if (not ev.get("enabled") or ev.get("guard_passed", True)) else 0
        scored_candidates.append((passed_flag, sort_key, a, ev))

    scored_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best_beats_all_ext = False
    best_vs_ext_gaps: list[dict[str, Any]] = []

    for rank_idx, (_, _, arm, ev) in enumerate(scored_candidates[:4]):
        pb = ev.get("per_benchmark") or {}
        scores_map = {b.id: (pb.get(b.id) or {}).get("value") for b in benchmarks}
        stds_map = {b.id: (pb.get(b.id) or {}).get("std") for b in benchmarks}
        row = {
            "id": arm["arm_id"],
            "name": arm["arm_name"],
            "venue_year": "我方最优" if rank_idx == 0 else "我方候选",
            "kind": "our_best" if rank_idx == 0 else "our_arm",
            "source_type": "rerun_same_protocol",
            "source_label_zh": "同口径实测",
            "pareto_status": ev.get("pareto_status", ""),
            "guard_passed": ev.get("guard_passed", True),
            "scores": scores_map,
            "stds": stds_map,
            "notes": arm.get("single_change") or "",
        }
        rows.append(row)

        if rank_idx == 0 and effective_externals and benchmarks:
            all_beaten = True
            for eb, ext_scores, _, eff_source in effective_externals:
                for b in benchmarks:
                    ours = scores_map.get(b.id)
                    theirs = ext_scores.get(b.id)
                    if ours is None or theirs is None:
                        continue
                    diff = signed_improvement(float(ours), float(theirs), b.higher_is_better)
                    if diff <= 0:
                        all_beaten = False
                    best_vs_ext_gaps.append(
                        {
                            "external_paper": eb.paper_name,
                            "source_type": eff_source,
                            "benchmark_id": b.id,
                            "benchmark_zh": b.name_zh or b.id,
                            "ours": ours,
                            "theirs": theirs,
                            "margin": round(diff, 4),
                            "beats": diff > 0,
                        }
                    )
            best_beats_all_ext = all_beaten and bool(best_vs_ext_gaps) and bool(ev.get("guard_passed", True))

    return {
        "enabled": True,
        "benchmarks": cols,
        "rows": rows,
        "best_beats_all_external": best_beats_all_ext,
        "best_vs_external_margins": best_vs_ext_gaps,
    }
