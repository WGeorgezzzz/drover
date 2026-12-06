"""Global Cross-Ablation Synthesis Builder (全局消融综合思考上下文构建器).

Replaces truncated 16-arm lists and single-parent genetic mutation bias with a complete,
0-token structured synthesis across ALL historical ablations, negative results, multi-benchmark
bottlenecks, and all-round reflection takeaways.
"""
from __future__ import annotations

import json
import math
from typing import Any

from .config import CampaignContract
from .ledger import signed_improvement


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _compact_text(text: Any, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


def _extract_benchmark_bottlenecks(c: CampaignContract, valid_arms: list[dict[str, Any]]) -> list[str]:
    """Identify per-benchmark gaps vs targets and external papers for the current best arm."""
    if not c.benchmarks or not valid_arms:
        return []
    best = (
        max(valid_arms, key=lambda a: float(a["primary_metric"]))
        if c.higher_is_better
        else min(valid_arms, key=lambda a: float(a["primary_metric"]))
    )
    raw_metrics: dict[str, Any] = {}
    if best.get("metrics_json"):
        try:
            raw_metrics = json.loads(best["metrics_json"])
        except Exception:
            raw_metrics = {}

    lines: list[str] = []
    for b in c.benchmarks:
        cur = _safe_float(raw_metrics.get(b.json_key))
        if cur is None:
            cur = _safe_float((raw_metrics.get("_multi_benchmark_eval") or {}).get("per_benchmark", {}).get(b.id, {}).get("value"))
        gaps: list[str] = []
        if cur is None:
            gaps.append("当前最优方案缺失该测试集指标")
        else:
            if b.target_score is not None:
                diff = signed_improvement(cur, float(b.target_score), b.higher_is_better)
                if diff < 0:
                    gaps.append(f"距目标 {b.target_score:g} 尚差 {abs(diff):.4g}")
                else:
                    gaps.append(f"已达标（超目标 {diff:+.4g}）")
            if b.min_floor is not None:
                margin = signed_improvement(cur, float(b.min_floor), b.higher_is_better)
                if margin < 0:
                    gaps.append(f"跌破底线 {b.min_floor:g}（差 {abs(margin):.4g}）")
            # Compare against strongest external paper on this benchmark
            best_ext_name = ""
            best_ext_val: float | None = None
            for eb in c.external_baselines:
                ev = _safe_float((eb.scores or {}).get(b.id))
                if ev is None:
                    continue
                if best_ext_val is None or (
                    (ev > best_ext_val) if b.higher_is_better else (ev < best_ext_val)
                ):
                    best_ext_val = ev
                    best_ext_name = eb.paper_name
            if best_ext_val is not None:
                ediff = signed_improvement(cur, best_ext_val, b.higher_is_better)
                if ediff < 0:
                    gaps.append(f"落后最强外部对照 {best_ext_name} ({best_ext_val:g}) {abs(ediff):.4g}")
                else:
                    gaps.append(f"领先最强外部对照 {best_ext_name} ({best_ext_val:g}) {ediff:+.4g}")
        cur_str = f"{cur:.4f}" if cur is not None else "N/A"
        lines.append(f"- **{b.name_zh}** (`{b.id}`): 当前最优={cur_str} | " + ("；".join(gaps) if gaps else "正常"))
    return lines


def build_global_ablation_synthesis(
    c: CampaignContract,
    ledger_summary: dict[str, Any],
    *,
    stage: str = "propose",
    max_positive: int = 40,
    max_negative: int = 40,
    max_reflections: int = 12,
) -> str:
    """Synthesize ALL historical ablations into a causal, non-genetic-only reasoning brief."""
    arms = list(ledger_summary.get("arms") or [])
    rounds = list(ledger_summary.get("rounds") or [])

    valid_arms: list[dict[str, Any]] = []
    failed_arms: list[dict[str, Any]] = []
    for a in arms:
        m = _safe_float(a.get("primary_metric"))
        if a.get("status") == "done" and not a.get("disqualified") and m is not None:
            valid_arms.append(a)
        else:
            failed_arms.append(a)

    # Sort valid arms best-first
    valid_sorted = sorted(
        valid_arms,
        key=lambda a: float(a["primary_metric"]),
        reverse=c.higher_is_better,
    )

    base = _safe_float(c.baseline_score)
    positive_arms: list[dict[str, Any]] = []
    neutral_or_regressed: list[dict[str, Any]] = []
    for a in valid_sorted:
        m = float(a["primary_metric"])
        if base is None:
            positive_arms.append(a)
        else:
            imp = signed_improvement(m, base, c.higher_is_better)
            if imp > 1e-12:
                positive_arms.append(a)
            else:
                neutral_or_regressed.append(a)

    lines: list[str] = [
        f"## 全局消融综合账本（覆盖全部 {len(arms)} 次历史实验，不截断）",
        f"- **全局概况**：有效完赛 `{len(valid_arms)}` | 优于基线 `{len(positive_arms)}` | 持平或退化 `{len(neutral_or_regressed)}` | 失败/止损/违规 `{len(failed_arms)}`",
    ]
    if valid_sorted:
        top = valid_sorted[0]
        lines.append(
            f"- **当前全局最佳**：`{top['arm_id']}`（{top['arm_name']}）= `{float(top['primary_metric']):.4f}`"
            + (f"（vs 基线 {c.baseline_score}: {top.get('delta_vs_baseline') or '已提升'}）" if c.baseline_score is not None else "")
        )
    else:
        lines.append("- **当前全局最佳**：暂无有效完赛记录（可先建立基线或探索首轮正交机制）。")

    # 1. Positive / Effective mechanisms
    lines.append("")
    lines.append("### 1. 已证实有效机制（按主指标增益降序，供跨消融正交组合与归因分析）")
    if positive_arms:
        for a in positive_arms[:max_positive]:
            parent = f"parent={a['parent_arm_id']}" if a.get("parent_arm_id") else "parent=base"
            aux = f" | aux={_compact_text(a.get('aux_metric'), 90)}" if a.get("aux_metric") else ""
            hyp = f" | 假设={_compact_text(a.get('hypothesis'), 110)}" if a.get("hypothesis") else ""
            lines.append(
                f"- [{a['arm_id']} · r{a.get('round_num', '?')}] {a['arm_name']} ({parent}) | "
                f"metric={float(a['primary_metric']):.4f} ({a.get('delta_vs_baseline') or '-'}){aux} | "
                f"改动={_compact_text(a.get('single_change'), 120)}{hyp}"
            )
        if len(positive_arms) > max_positive:
            lines.append(f"- （其余 {len(positive_arms) - max_positive} 条较弱正向记录已省略）")
    else:
        lines.append("- 暂无优于基线的实验记录。")

    # 2. Negative / Regressed / Failed routes (causal counter-evidence)
    neg_all = neutral_or_regressed + failed_arms
    lines.append("")
    lines.append("### 2. 已证伪 / 无增益 / 失败与止损路线（用于因果排错与防重踩坑）")
    if neg_all:
        for a in neg_all[:max_negative]:
            m = _safe_float(a.get("primary_metric"))
            m_str = f"metric={m:.4f} ({a.get('delta_vs_baseline') or '-'})" if m is not None else f"status={a.get('status')}"
            reason = _compact_text(a.get("failure_reason"), 120) if a.get("failure_reason") else ""
            hyp = _compact_text(a.get("hypothesis"), 100) if a.get("hypothesis") else ""
            disq = " [违规剔除]" if a.get("disqualified") else ""
            detail_parts = [f"改动={_compact_text(a.get('single_change'), 110)}"]
            if hyp:
                detail_parts.append(f"假设={hyp}")
            if reason:
                detail_parts.append(f"失败/退化原因={reason}")
            lines.append(
                f"- [{a['arm_id']} · r{a.get('round_num', '?')}] {a['arm_name']}{disq} | {m_str} | " + " | ".join(detail_parts)
            )
        if len(neg_all) > max_negative:
            lines.append(f"- （其余 {len(neg_all) - max_negative} 条负向/失败记录已省略）")
    else:
        lines.append("- 暂无失败或退化路线。")

    # 3. Multi-benchmark bottlenecks
    b_lines = _extract_benchmark_bottlenecks(c, valid_sorted)
    if b_lines:
        lines.append("")
        lines.append("### 3. 跨测试集与外部对照木桶短板")
        lines.extend(b_lines)

    # 4. Cross-round reflection memory (chronological)
    refl_rounds = [r for r in sorted(rounds, key=lambda x: int(x.get("round_num") or 0)) if (r.get("reflection_notes") or "").strip()]
    if refl_rounds:
        lines.append("")
        lines.append("### 4. 历轮机理复盘记忆")
        for r in refl_rounds[-max_reflections:]:
            lines.append(
                f"- **Round {r.get('round_num')}** (`{r.get('reflection_decision') or ''}`): "
                f"{_compact_text(r.get('reflection_notes'), 240)}"
            )

    # 5. Reasoning directive for propose / ideate / reflect
    if stage in ("propose", "ideate", "reflect"):
        lines.extend(
            [
                "",
                "### 5. 全局综合思考指令（严禁局限于单亲遗传微调！）",
                "- **先做全局因果综合，再提下一步方案**：不要只盯着上一轮单个最优节点做小幅变异；请通盘对照上方「已证实有效机制」「已证伪/失败原因」与「木桶短板」进行综合推理。",
                "- **明确鼓励四类高价值科研思路**（在 JSON 中可用 `synthesis_mode` 与 `source_arms` 标注来源）：",
                "  1. `cross_ablation_synthesis`（跨消融正交综合）：把不同历史分支中各自被证实有效且机理互补的因子融合起来（填 `source_arms: [\"arm_a\", \"arm_b\"]`）；",
                "  2. `first_principles`（第一性原理重构）：结合多个失败案例的共同根因，跳出旧实现做数学/物理/架构级重构；",
                "  3. `bottleneck_fix`（木桶短板定向突破）：直指落后测试集或弱于外部论文的具体失分场景；",
                "  4. `simplification`（减法归因验证）：剥离复合方案中可能冗余的模块，检验真正的最小充分核心机制。",
                "- MAP-Elites 仅作多样性防塌缩参考底册，不是必须遵守的遗传算法模板。",
            ]
        )

    return "\n".join(lines)
