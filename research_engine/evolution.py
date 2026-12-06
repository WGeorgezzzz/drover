"""Evolutionary Auto-Research Engine: MAP-Elites Islands + Novelty Rejection + UCB1 Bandit Router."""
from __future__ import annotations

import concurrent.futures
import json
import math
import re
import sqlite3
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .ledger import signed_improvement
from .thinker import parse_model_spec, run_thinker
from .tokenhub_client import is_tokenhub_configured

COMPLEXITY_BINS = ("minimal", "moderate", "substantial")
MECHANISM_FAMILIES = (
    "loss_objective",
    "architecture",
    "data_sampling",
    "optimization",
    "theory_constraint",
    "ablation_subtraction",
)

# Strict 4-model allowlist policy:
# Neon & 6.2 Astra are primary execution workhorses; Opus 5.5 is ideation & review only; MiniMax M4 is review only.
DEFAULT_BANDIT_MODELS = (
    "antigravity:gemini-4-neon",
    "codex:gpt-6.2-astra",
)

EVOLUTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS map_elites (
    campaign_id TEXT NOT NULL,
    island_id INTEGER NOT NULL DEFAULT 0,
    complexity_bin TEXT NOT NULL,
    mechanism_family TEXT NOT NULL,
    arm_id TEXT NOT NULL,
    arm_name TEXT NOT NULL,
    arm_commit TEXT NOT NULL DEFAULT '',
    primary_metric REAL NOT NULL,
    improvement REAL NOT NULL DEFAULT 0.0,
    diff_lines INTEGER NOT NULL DEFAULT 0,
    single_change TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (campaign_id, island_id, complexity_bin, mechanism_family)
);

CREATE TABLE IF NOT EXISTS bandit_stats (
    campaign_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    pulls INTEGER NOT NULL DEFAULT 0,
    total_reward REAL NOT NULL DEFAULT 0.0,
    valid_count INTEGER NOT NULL DEFAULT 0,
    improved_count INTEGER NOT NULL DEFAULT 0,
    elite_hits INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (campaign_id, model_id)
);

CREATE TABLE IF NOT EXISTS novelty_rejections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    round_num INTEGER NOT NULL,
    arm_name TEXT NOT NULL,
    single_change TEXT NOT NULL DEFAULT '',
    hypothesis TEXT NOT NULL DEFAULT '',
    closest_arm_id TEXT NOT NULL DEFAULT '',
    similarity REAL NOT NULL DEFAULT 0.0,
    stage TEXT NOT NULL DEFAULT 'lexical',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def classify_complexity(diff_lines: int) -> str:
    if diff_lines <= 15:
        return "minimal"
    if diff_lines <= 60:
        return "moderate"
    return "substantial"


def classify_mechanism_family(spec: dict[str, Any]) -> str:
    explicit = str(spec.get("mechanism_family") or spec.get("family") or "").strip().lower()
    if explicit in MECHANISM_FAMILIES:
        return explicit
    text = f"{spec.get('arm_name', '')} {spec.get('single_change', '')} {spec.get('hypothesis', '')}".lower()
    if any(k in text for k in ("remove", "drop", "ablat", "simplif", "prune", "subtract", "删", "去", "减法", "简化")):
        return "ablation_subtraction"
    if any(k in text for k in ("loss", "regulariz", "penalty", "kl", "contrastive", "objective", "margin", "损失", "正则")):
        return "loss_objective"
    if any(k in text for k in ("theorem", "bound", "certif", "constraint", "project", "geometry", "exact", "proof", "约束", "认证", "几何")):
        return "theory_constraint"
    if any(k in text for k in ("optim", "lr", "schedule", "muon", "adam", "warmup", "ema", "grad", "clip", "优化器", "学习率")):
        return "optimization"
    if any(k in text for k in ("data", "sample", "augment", "curriculum", "batch", "mixup", "reweight", "采样", "数据", "课程")):
        return "data_sampling"
    return "architecture"


def count_git_diff_lines(worktree: Path, parent_commit: str, arm_commit: str) -> int:
    if not parent_commit or not arm_commit or parent_commit == arm_commit:
        return 0
    p = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--numstat", parent_commit, arm_commit],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return 0
    total = 0
    for ln in p.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            total += int(parts[0]) + int(parts[1])
    return total


def _tokenize_for_novelty(text: str) -> set[str]:
    norm = re.sub(r"\s+", " ", (text or "").lower()).strip()
    words = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", norm))
    # Add character 3-grams for Chinese/code phrases
    compact = re.sub(r"\s+", "", norm)
    grams = {compact[i : i + 3] for i in range(max(0, len(compact) - 2))}
    return words | grams


def lexical_jaccard(a: str, b: str) -> float:
    sa = _tokenize_for_novelty(a)
    sb = _tokenize_for_novelty(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


@dataclass
class NoveltyDecision:
    is_novel: bool
    similarity: float
    closest_arm_id: str
    stage: str  # lexical | llm | pass
    reason: str


class EvolutionStore:
    """Shared SQLite backend for MAP-Elites archive, UCB1 Bandit router, and Novelty rejections."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.executescript(EVOLUTION_SCHEMA)
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    # --- MAP-Elites + Island Populations ---
    def update_elite(
        self,
        *,
        campaign_id: str,
        island_id: int,
        complexity_bin: str,
        mechanism_family: str,
        arm_id: str,
        arm_name: str,
        arm_commit: str,
        primary_metric: float,
        higher_is_better: bool,
        baseline_score: float | None,
        diff_lines: int,
        single_change: str,
    ) -> bool:
        """Insert or replace niche champion if strictly better. Returns True iff niche updated."""
        if complexity_bin not in COMPLEXITY_BINS:
            complexity_bin = classify_complexity(diff_lines)
        if mechanism_family not in MECHANISM_FAMILIES:
            mechanism_family = "architecture"
        imp = (
            signed_improvement(primary_metric, float(baseline_score), higher_is_better)
            if baseline_score is not None
            else (primary_metric if higher_is_better else -primary_metric)
        )
        with self._lock, self._con() as con:
            cur = con.execute(
                """
                SELECT arm_id, primary_metric FROM map_elites
                WHERE campaign_id=? AND island_id=? AND complexity_bin=? AND mechanism_family=?
                """,
                (campaign_id, island_id, complexity_bin, mechanism_family),
            ).fetchone()
            if cur is not None:
                cur_m = float(cur["primary_metric"])
                is_better = (primary_metric > cur_m) if higher_is_better else (primary_metric < cur_m)
                if not is_better:
                    return False
            con.execute(
                """
                INSERT INTO map_elites (
                    campaign_id, island_id, complexity_bin, mechanism_family,
                    arm_id, arm_name, arm_commit, primary_metric, improvement,
                    diff_lines, single_change, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(campaign_id, island_id, complexity_bin, mechanism_family) DO UPDATE SET
                    arm_id=excluded.arm_id,
                    arm_name=excluded.arm_name,
                    arm_commit=excluded.arm_commit,
                    primary_metric=excluded.primary_metric,
                    improvement=excluded.improvement,
                    diff_lines=excluded.diff_lines,
                    single_change=excluded.single_change,
                    updated_at=excluded.updated_at
                """,
                (
                    campaign_id, island_id, complexity_bin, mechanism_family,
                    arm_id, arm_name, arm_commit, primary_metric, imp,
                    int(diff_lines), single_change[:400], _now_iso(),
                ),
            )
            con.commit()
            return True

    def migrate_islands(self, campaign_id: str, num_islands: int, higher_is_better: bool) -> int:
        """Ring-migrate the top elite from island i into island (i+1) % num_islands."""
        if num_islands < 2:
            return 0
        migrated = 0
        with self._lock, self._con() as con:
            rows = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM map_elites WHERE campaign_id=?",
                    (campaign_id,),
                ).fetchall()
            ]
        by_island: dict[int, list[dict]] = {}
        for r in rows:
            by_island.setdefault(int(r["island_id"]), []).append(r)
        for src in range(num_islands):
            pool = by_island.get(src) or []
            if not pool:
                continue
            best = max(pool, key=lambda r: float(r["primary_metric"])) if higher_is_better else min(pool, key=lambda r: float(r["primary_metric"]))
            dst = (src + 1) % num_islands
            updated = self.update_elite(
                campaign_id=campaign_id,
                island_id=dst,
                complexity_bin=best["complexity_bin"],
                mechanism_family=best["mechanism_family"],
                arm_id=best["arm_id"],
                arm_name=best["arm_name"],
                arm_commit=best["arm_commit"],
                primary_metric=float(best["primary_metric"]),
                higher_is_better=higher_is_better,
                baseline_score=None,
                diff_lines=int(best["diff_lines"]),
                single_change=best["single_change"],
            )
            if updated:
                migrated += 1
        return migrated

    def get_map_elites(self, campaign_id: str) -> list[dict]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT * FROM map_elites WHERE campaign_id=? ORDER BY island_id ASC, improvement DESC",
                (campaign_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def format_map_elites_context(self, campaign_id: str, num_islands: int = 2) -> str:
        elites = self.get_map_elites(campaign_id)
        if not elites:
            return "(MAP-Elites archive is empty; seed diverse initial hypotheses across families & minimal complexity.)"
        lines = [
            f"MAP-Elites Archive ({len(elites)} occupied niches across {num_islands} islands; total grid cells={num_islands * len(COMPLEXITY_BINS) * len(MECHANISM_FAMILIES)}):"
        ]
        occupied_fams = set()
        for e in elites[:18]:
            occupied_fams.add(e["mechanism_family"])
            lines.append(
                f"- [Island {e['island_id']} | {e['complexity_bin']} | {e['mechanism_family']}] "
                f"{e['arm_id']} ({e['arm_name']}) metric={e['primary_metric']:.4f} imp={e['improvement']:+.4f} "
                f"diff={e['diff_lines']}L change={e['single_change']}"
            )
        empty_fams = [f for f in MECHANISM_FAMILIES if f not in occupied_fams]
        if empty_fams:
            lines.append(f"Unexplored mechanism families (prioritize diversity/subtraction): {', '.join(empty_fams)}")
        return "\n".join(lines)

    # --- UCB1 Multi-Model Bandit Router ---
    def select_bandit_model(
        self,
        campaign_id: str,
        model_pool: list[str] | tuple[str, ...] = DEFAULT_BANDIT_MODELS,
        *,
        exploration_c: float = 1.2,
    ) -> tuple[str, dict[str, Any]]:
        """Choose next generator model using UCB1 over real verified rewards."""
        pool = [m.strip() for m in model_pool if m.strip()]
        if not pool:
            pool = list(DEFAULT_BANDIT_MODELS)
        with self._lock, self._con() as con:
            rows = {
                r["model_id"]: dict(r)
                for r in con.execute(
                    "SELECT * FROM bandit_stats WHERE campaign_id=?",
                    (campaign_id,),
                ).fetchall()
            }
        total_pulls = sum(int(rows.get(m, {}).get("pulls", 0)) for m in pool)
        scores: dict[str, float] = {}
        for m in pool:
            st = rows.get(m)
            pulls = int(st["pulls"]) if st else 0
            if pulls == 0:
                return m, {"reason": "cold_start_exploration", "total_pulls": total_pulls, "pool": pool}
            mean_r = float(st["total_reward"]) / pulls
            ucb = mean_r + exploration_c * math.sqrt(math.log(max(total_pulls, 1) + 1.0) / pulls)
            scores[m] = round(ucb, 4)
        best_model = max(pool, key=lambda m: scores[m])
        return best_model, {"reason": "ucb1", "total_pulls": total_pulls, "ucb_scores": scores}

    def record_bandit_outcome(
        self,
        *,
        campaign_id: str,
        model_id: str,
        valid: bool,
        improved: bool,
        updated_elite: bool,
    ) -> float:
        reward = 0.0
        if valid:
            reward = 0.05
            if improved:
                reward = 0.45
            if updated_elite:
                reward = 1.0
        with self._lock, self._con() as con:
            con.execute(
                """
                INSERT INTO bandit_stats (
                    campaign_id, model_id, pulls, total_reward, valid_count, improved_count, elite_hits, last_used_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id, model_id) DO UPDATE SET
                    pulls = bandit_stats.pulls + 1,
                    total_reward = bandit_stats.total_reward + excluded.total_reward,
                    valid_count = bandit_stats.valid_count + excluded.valid_count,
                    improved_count = bandit_stats.improved_count + excluded.improved_count,
                    elite_hits = bandit_stats.elite_hits + excluded.elite_hits,
                    last_used_at = excluded.last_used_at
                """,
                (
                    campaign_id, model_id, reward,
                    1 if valid else 0,
                    1 if improved else 0,
                    1 if updated_elite else 0,
                    _now_iso(),
                ),
            )
            con.commit()
        return reward

    def get_bandit_stats(self, campaign_id: str) -> list[dict]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT * FROM bandit_stats WHERE campaign_id=? ORDER BY (CASE WHEN pulls>0 THEN total_reward/pulls ELSE 0 END) DESC",
                (campaign_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                p = int(d["pulls"])
                d["mean_reward"] = round(float(d["total_reward"]) / p, 4) if p > 0 else 0.0
                d["valid_rate"] = round(int(d["valid_count"]) / p, 4) if p > 0 else 0.0
                out.append(d)
            return out

    # --- Novelty Rejection-Sampling ---
    def record_novelty_rejection(
        self,
        *,
        campaign_id: str,
        round_num: int,
        arm_name: str,
        single_change: str,
        hypothesis: str,
        decision: NoveltyDecision,
    ) -> None:
        with self._lock, self._con() as con:
            con.execute(
                """
                INSERT INTO novelty_rejections (
                    campaign_id, round_num, arm_name, single_change, hypothesis,
                    closest_arm_id, similarity, stage, reason, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    campaign_id, round_num, arm_name, single_change[:400], hypothesis[:400],
                    decision.closest_arm_id, float(decision.similarity),
                    decision.stage, decision.reason[:400], _now_iso(),
                ),
            )
            con.commit()

    def get_novelty_rejections(self, campaign_id: str) -> list[dict]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT * FROM novelty_rejections WHERE campaign_id=? ORDER BY id DESC LIMIT 50",
                (campaign_id,),
            ).fetchall()
            return [dict(r) for r in rows]


def check_proposal_novelty(
    spec: dict[str, Any],
    historical_arms: list[dict[str, Any]],
    *,
    lexical_reject_threshold: float = 0.72,
    use_llm_gate: bool = True,
    llm_model: str = "antigravity:gemini-4-neon",
) -> NoveltyDecision:
    """Two-stage Code/Idea Novelty Rejection-Sampling (0-token lexical + main model semantic gate)."""
    cand_text = f"{spec.get('arm_name', '')} | {spec.get('single_change', '')} | {spec.get('hypothesis', '')}".strip()
    if not historical_arms:
        return NoveltyDecision(True, 0.0, "", "pass", "no historical arms yet")

    best_sim = 0.0
    closest_id = ""
    for arm in historical_arms:
        hist_text = f"{arm.get('arm_name', '')} | {arm.get('single_change', '')} | {arm.get('hypothesis', '')}".strip()
        sim = lexical_jaccard(cand_text, hist_text)
        if sim > best_sim:
            best_sim = sim
            closest_id = str(arm.get("arm_id") or arm.get("arm_name") or "")

    if best_sim >= lexical_reject_threshold:
        return NoveltyDecision(
            is_novel=False,
            similarity=round(best_sim, 4),
            closest_arm_id=closest_id,
            stage="lexical",
            reason=f"Lexical Jaccard {best_sim:.2f} >= {lexical_reject_threshold:.2f} vs {closest_id}",
        )

    # Layer 2: Semantic duplicate / trivial hyperparameter-tweak rejection via main model (default Gemini 4 Neon)
    if use_llm_gate:
        backend, provider, model = parse_model_spec(llm_model, "paseo", "antigravity")
        if not model:
            model = "gemini-4-neon"
        if backend == "tokenhub" and not is_tokenhub_configured():
            return NoveltyDecision(True, round(best_sim, 4), closest_id, "pass", f"Passed lexical gate ({best_sim:.2f})")
        recent = historical_arms[-15:]
        hist_lines = "\n".join(
            f"- {a.get('arm_id', '?')}: change={a.get('single_change', '')} | hyp={a.get('hypothesis', '')} | status={a.get('status', '')} | metric={a.get('primary_metric')}"
            for a in recent
        )
        prompt = (
            "You are a strict research novelty gate preventing wasted runs.\n"
            "Compare the PROPOSED candidate against PREVIOUSLY TESTED arms.\n"
            "Mark `is_novel: false` ONLY if the proposal is semantically equivalent to a tested arm, "
            "or merely rewords/tweaks a tiny hyperparameter of a previously tried idea without a distinct mechanism.\n"
            "Mark `is_novel: true` if it tests a meaningfully distinct mechanism, ablation/subtraction, or structural change.\n\n"
            f"PROPOSED:\n{json.dumps(spec, ensure_ascii=False)}\n\n"
            f"PREVIOUSLY TESTED ARMS:\n{hist_lines}\n\n"
            'Return ONLY a compact JSON object: {"is_novel": true/false, "closest_arm_id": "...", "reason": "one short sentence"}'
        )
        try:
            res = run_thinker(
                prompt,
                backend=backend,
                provider=provider,
                model=model,
                mode="plan",
                timeout_sec=60,
            )
            parsed = res.parsed_json
            if parsed is None:
                m = re.search(r"\{.*\}", res.raw_output, re.S)
                if m:
                    parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                is_nov = bool(parsed.get("is_novel", True))
                return NoveltyDecision(
                    is_novel=is_nov,
                    similarity=round(best_sim, 4),
                    closest_arm_id=str(parsed.get("closest_arm_id") or closest_id),
                    stage=f"llm:{model or llm_model}",
                    reason=str(parsed.get("reason") or ("novel" if is_nov else "semantic duplicate")),
                )
        except Exception as exc:
            return NoveltyDecision(
                is_novel=True,
                similarity=round(best_sim, 4),
                closest_arm_id=closest_id,
                stage="lexical_fallback",
                reason=f"LLM novelty gate fallback ({type(exc).__name__}); lexical={best_sim:.2f}",
            )

    return NoveltyDecision(
        is_novel=True,
        similarity=round(best_sim, 4),
        closest_arm_id=closest_id,
        stage="pass",
        reason=f"Passed lexical gate ({best_sim:.2f})",
    )


IDEATION_ROLE_HINTS: dict[str, str] = {
    "antigravity:gemini-4-neon": "视角侧重：全局视角与跨领域机制迁移，提出结构清晰的原创方案。",
    "codex:gpt-6.2-astra": "视角侧重：数理建模、紧致理论边界、精确算法与优化器重构。",
    "antigravity:claude-opus-5-5": "视角侧重：逆向质疑现有假设、找反例与做减法简化（删冗余组件看本质）。",
    "claude:claude-opus-5-5": "视角侧重：逆向质疑现有假设、找反例与做减法简化（删冗余组件看本质）。",
}


def ideate_multi_model(
    base_propose_prompt: str,
    ideation_models: list[str],
    *,
    ideas_per_model: int = 2,
    synthesizer_model: str = "antigravity:gemini-4-neon",
    max_arms: int = 6,
    cwd: str = ".",
    thinker_fn: Any = None,
) -> dict[str, Any]:
    """Three-model parallel independent ideation (Neon + 6.2 Astra + Antigravity Opus 5.5 [fallback CC]) -> Neon synthesis.

    MiniMax M4 is strictly reserved for review/verification and excluded from ideation.
    """
    runner = thinker_fn or run_thinker
    # Enforce role separation: exclude MiniMax M4 (review-only) and upgrade direct CC Opus to Antigravity-first Opus.
    models: list[str] = []
    for m in ideation_models:
        ms = m.strip()
        if not ms or "minimax" in ms.lower():
            continue
        if ms.lower() == "claude:claude-opus-5-5":
            ms = "antigravity:claude-opus-5-5"
        if ms not in models:
            models.append(ms)
    if not models:
        models = [synthesizer_model]

    def _ask_one(mspec: str) -> tuple[str, list[dict[str, Any]], str]:
        backend, provider, model = parse_model_spec(mspec, "paseo", "antigravity")
        if backend == "tokenhub" and not is_tokenhub_configured():
            return mspec, [], "tokenhub_not_configured"
        hint = IDEATION_ROLE_HINTS.get(mspec.lower(), "视角侧重：提出具有清晰机理、可独立验证的研究思路。")
        p = (
            f"{base_propose_prompt}\n\n"
            f"## 独立构思指令（{mspec}）\n"
            f"- {hint}\n"
            f"- 请通盘综合上方**全部历史消融的正反证据、失败根因与木桶短板**进行思考（不局限于对上一轮单点做遗传微调），独立提出恰好 {ideas_per_model} 个差异明显、可证伪的候选方案（可以是跨消融正交机理综合 `cross_ablation_synthesis`、针对失败根因的第一性原理重构 `first_principles`、木桶短板突破 `bottleneck_fix` 或减法归因 `simplification`；严禁微调小超参）。\n"
            f"- 严格返回 fenced ```json 块，格式：`{{\"arms\": [{{\"arm_name\": \"...\", \"synthesis_mode\": \"cross_ablation_synthesis|first_principles|bottleneck_fix|simplification|mutation\", \"source_arms\": [\"...\"], \"mechanism_family\": \"...\", \"single_change\": \"...\", \"hypothesis\": \"...\"}}]}}`。"
        )
        try:
            res = runner(
                p,
                backend=backend,
                provider=provider,
                model=model,
                mode="plan",
                cwd=cwd,
                timeout_sec=180,
                dry_run=False,
            )
            arms = list((res.parsed_json or {}).get("arms") or [])[:ideas_per_model]
            tagged: list[dict[str, Any]] = []
            for a in arms:
                if isinstance(a, dict):
                    item = dict(a)
                    item["proposed_by"] = mspec
                    tagged.append(item)
            return mspec, tagged, "ok" if tagged else "empty_json"
        except Exception as exc:
            return mspec, [], f"error:{type(exc).__name__}:{exc}"

    raw_candidates: list[dict[str, Any]] = []
    per_model_status: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(models))) as pool:
        futs = [pool.submit(_ask_one, m) for m in models]
        for fut in concurrent.futures.as_completed(futs):
            mspec, items, st = fut.result()
            per_model_status[mspec] = {"status": st, "count": len(items)}
            raw_candidates.extend(items)

    # Lexical pre-dedup across the 4 models before synthesis
    deduped: list[dict[str, Any]] = []
    for cand in raw_candidates:
        ctext = f"{cand.get('arm_name', '')} | {cand.get('single_change', '')} | {cand.get('hypothesis', '')}"
        if any(
            lexical_jaccard(ctext, f"{k.get('arm_name', '')} | {k.get('single_change', '')} | {k.get('hypothesis', '')}") >= 0.72
            for k in deduped
        ):
            continue
        deduped.append(cand)

    selected = deduped
    synthesized = False
    if len(deduped) > max_arms:
        sb, sp, sm = parse_model_spec(synthesizer_model, "paseo", "antigravity")
        syn_prompt = (
            "你是主研究控制器（Gemini 4 Neon）。四个异构模型刚基于全部历史消融各自独立提出了以下候选研究思路。\n"
            f"请去重、剔除同质化或空泛想法，优先保留真正体现**跨消融正交综合、针对失败根因的第一性原理重构、木桶短板突破或极简减法归因**且彼此区分度最大的 {max_arms} 个方案（不要全选局部微调），保留 `proposed_by`、`synthesis_mode` 与 `source_arms` 标注。\n\n"
            f"全部原始候选：\n{json.dumps(deduped, ensure_ascii=False, indent=2)}\n\n"
            '严格返回 fenced ```json 块：`{"arms": [...]}`。'
        )
        try:
            sres = runner(
                syn_prompt,
                backend=sb,
                provider=sp,
                model=sm,
                mode="plan",
                cwd=cwd,
                timeout_sec=120,
                dry_run=False,
            )
            s_arms = list((sres.parsed_json or {}).get("arms") or [])[:max_arms]
            if s_arms:
                selected = [a for a in s_arms if isinstance(a, dict)]
                synthesized = True
        except Exception:
            selected = deduped[:max_arms]
    else:
        selected = deduped[:max_arms]

    return {
        "arms": selected,
        "raw_count": len(raw_candidates),
        "deduped_count": len(deduped),
        "selected_count": len(selected),
        "synthesized_by": synthesizer_model if synthesized else "lexical_dedup",
        "per_model": per_model_status,
    }
