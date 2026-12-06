"""Campaign lifecycle state machine, dual-gate 4-model termination review, reversible pause/revive,
pilot graduation, and falsified-idea graveyard.

Key invariants (2026-12-05):
1. NEVER lump paused work, good results, or shared infra tools into the "failed idea graveyard":
   - ACTIVE: normal ongoing research line
   - PILOT: 1-2 round small-budget minimal falsifiable test before creating a long-running cron
   - PAUSED: temporarily paused (code/idea NOT bad; excluded from graveyard; resumable anytime)
   - COMPLETED / MERGED: good results wrapped up or merged into a flagship (positive reusable asset; excluded from graveyard)
   - DEMOTED_INFRA: downgraded to shared engineering/eval/regression tool (useful asset; excluded from graveyard)
   - TERMINATED_FALSIFIED: genuinely falsified / stagnant dead-end idea -> ONLY state written to graveyard.md
2. Dual-gate termination:
   - Hard evidence signals (falsified core hypothesis, >=3 stagnant rounds or >=24 GPU-h without significant gain
     after >=1 fix attempt, or failure after graduating from toy benchmark)
   - Full 3-model independent review panel (Gemini 4 Neon + GPT-6.2 Astra + Claude Opus 5.5)
   - Passes when valid_votes >= 2 and >= 2/3 of valid votes agree to terminate (e.g. 2/3, 3/3, or 2/2).
3. Reversible execution:
   - Running jobs >80% done yielding key negative/control evidence are allowed to drain; others get SIGTERM (wqz-only).
   - Dedicated single-campaign Paseo schedule is paused (never deleted); shared multi-line schedules skip via lifecycle_state.json.
   - Feishu notification sent to 王樵之 with death reason, reusable assets, and one-line revive command.
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .gpu_allocator import DEFAULT_SELF_USER, GPUAllocator, _kill_remote_tree
from .thinker import parse_model_spec, run_thinker

CST = timezone(timedelta(hours=8))
DEFAULT_STATE_DB = Path("/opt/drover/research_engine/state.sqlite3")
DEFAULT_CAMPAIGNS_ROOT = Path("/home/drover/embodied/docs/research_campaigns")
DEFAULT_PORTFOLIO_DIR = DEFAULT_CAMPAIGNS_ROOT / "_idea_portfolio"
DEFAULT_OWNER_OPEN_ID = "ou_6d5c3f4bef3510b36049813bf38848d1"

# Never auto-pause shared / orchestrator schedules
PROTECTED_SCHEDULE_IDS = frozenset({
    "80046ec9",  # INTACT 每日消融汇总
    "7daf9558",  # 总控台每日巡检提案
    "5d41aeb5",  # WAM 知识库每日进展简报
    "4d7505f6",  # 每日飞书与微信待办早报
    "5f3d4600",  # 每日工作日报
    "75f48b3f",  # 四线自动科研与Any2Sim工程永动闭环巡检 (multi-line shared)
    "98da878d",  # Idea 定期整理与跨线命题重组织 (portfolio orchestrator)
})

LIFECYCLE_STATES = frozenset({
    "ACTIVE",
    "PILOT",
    "PAUSED",
    "COMPLETED",
    "MERGED",
    "DEMOTED_INFRA",
    "TERMINATED_FALSIFIED",
})

RUNNABLE_STATES = frozenset({"ACTIVE", "PILOT"})
NON_GRAVEYARD_STOPPED_STATES = frozenset({"PAUSED", "COMPLETED", "MERGED", "DEMOTED_INFRA"})

THREE_MODEL_REVIEW_PANEL: tuple[tuple[str, str, str], ...] = (
    (
        "全局实证与跨线审稿人（Gemini 4 Neon）",
        "antigravity:gemini-4-neon",
        "核对全部实验正反证与跨线关联，区分“真证伪/无增益死路”与“尚未修好的实现 Bug 或好结果待收口”。",
    ),
    (
        "数理机理与实验设计审稿人（GPT-6.2 Astra）",
        "codex:gpt-6.2-astra",
        "从第一性原理与统计显著性出发，判断核心机理是否已被公平强基线/消融证伪，还是仍有清晰可验证的机制修正路径。",
    ),
    (
        "严苛领域主席（Claude Opus 5.5）",
        "antigravity:claude-opus-5-5",
        "扮演顶会 Area Chair，果断止损无望死路，但严禁误杀已有扎实正结果或应降级为共享工具底座的资产。",
    ),
)
# Backward-compatible alias
FOUR_MODEL_REVIEW_PANEL = THREE_MODEL_REVIEW_PANEL


def _now_cst() -> datetime:
    return datetime.now(CST)


def _now_cst_str() -> str:
    return _now_cst().strftime("%Y-%m-%d %H:%M CST")


@dataclass
class TerminationSignalReport:
    campaign_id: str
    triggered: bool
    signals: list[str] = field(default_factory=list)
    stagnant_rounds: int = 0
    estimated_gpu_hours: float = 0.0
    fix_attempts_observed: int = 0
    best_gain_vs_baseline: float | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "campaign_id": self.campaign_id,
            "triggered": self.triggered,
            "signals": list(self.signals),
            "stagnant_rounds": self.stagnant_rounds,
            "estimated_gpu_hours": round(self.estimated_gpu_hours, 2),
            "fix_attempts_observed": self.fix_attempts_observed,
            "best_gain_vs_baseline": self.best_gain_vs_baseline,
            "notes": self.notes,
        }


class LifecycleStore:
    """SQLite + JSON mirror + Graveyard Markdown store for campaign lifecycles."""

    def __init__(
        self,
        db_path: Path = DEFAULT_STATE_DB,
        portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    ):
        self.db_path = Path(db_path)
        self.portfolio_dir = Path(portfolio_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.portfolio_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS campaign_lifecycle (
                    campaign_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'ACTIVE',
                    reason_zh TEXT NOT NULL DEFAULT '',
                    evidence_summary_zh TEXT NOT NULL DEFAULT '',
                    reusable_assets_json TEXT NOT NULL DEFAULT '[]',
                    merged_into TEXT NOT NULL DEFAULT '',
                    paseo_schedule_id TEXT NOT NULL DEFAULT '',
                    paused_by_engine INTEGER NOT NULL DEFAULT 0,
                    pilot_rounds_max INTEGER NOT NULL DEFAULT 2,
                    pilot_rounds_done INTEGER NOT NULL DEFAULT 0,
                    votes_json TEXT NOT NULL DEFAULT '[]',
                    updated_at_cst TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lifecycle_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    from_state TEXT NOT NULL DEFAULT '',
                    to_state TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT 'engine',
                    reason_zh TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at_cst TEXT NOT NULL
                );
                """
            )
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def get(self, campaign_id: str) -> dict[str, Any] | None:
        with self._lock, self._con() as con:
            row = con.execute(
                "SELECT * FROM campaign_lifecycle WHERE campaign_id=?",
                (campaign_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT * FROM campaign_lifecycle ORDER BY updated_at_cst DESC, campaign_id ASC"
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["reusable_assets"] = json.loads(d.pop("reusable_assets_json", "[]") or "[]")
        except Exception:
            d["reusable_assets"] = []
        try:
            d["votes"] = json.loads(d.pop("votes_json", "[]") or "[]")
        except Exception:
            d["votes"] = []
        d["paused_by_engine"] = bool(d.get("paused_by_engine"))
        return d

    def is_runnable(self, campaign_id: str) -> tuple[bool, str, str]:
        rec = self.get(campaign_id)
        if not rec:
            return True, "ACTIVE", "unregistered (default ACTIVE)"
        st = str(rec.get("state") or "ACTIVE").upper()
        if st in RUNNABLE_STATES:
            return True, st, ""
        return False, st, str(rec.get("reason_zh") or f"campaign state is {st}")

    def set_state(
        self,
        campaign_id: str,
        state: str,
        *,
        title: str = "",
        reason_zh: str = "",
        evidence_summary_zh: str = "",
        reusable_assets: list[str] | None = None,
        merged_into: str = "",
        paseo_schedule_id: str = "",
        paused_by_engine: bool | None = None,
        pilot_rounds_max: int | None = None,
        pilot_rounds_done: int | None = None,
        votes: list[dict[str, Any]] | None = None,
        actor: str = "engine",
        extra_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        st = state.strip().upper()
        if st not in LIFECYCLE_STATES:
            raise ValueError(f"Invalid lifecycle state {state!r}; allowed={sorted(LIFECYCLE_STATES)}")

        now_s = _now_cst_str()
        with self._lock, self._con() as con:
            cur_row = con.execute(
                "SELECT * FROM campaign_lifecycle WHERE campaign_id=?",
                (campaign_id,),
            ).fetchone()
            prev = self._row_to_dict(cur_row) if cur_row else {}
            from_state = str(prev.get("state") or "")

            eff_title = title or str(prev.get("title") or campaign_id)
            eff_reason = reason_zh if reason_zh else str(prev.get("reason_zh") or "")
            eff_evidence = evidence_summary_zh if evidence_summary_zh else str(prev.get("evidence_summary_zh") or "")
            eff_assets = reusable_assets if reusable_assets is not None else list(prev.get("reusable_assets") or [])
            eff_merged = merged_into if merged_into else str(prev.get("merged_into") or "")
            eff_sched = paseo_schedule_id if paseo_schedule_id else str(prev.get("paseo_schedule_id") or "")
            eff_paused = int(paused_by_engine) if paused_by_engine is not None else int(bool(prev.get("paused_by_engine")))
            eff_pmax = int(pilot_rounds_max) if pilot_rounds_max is not None else int(prev.get("pilot_rounds_max") or 2)
            eff_pdone = int(pilot_rounds_done) if pilot_rounds_done is not None else int(prev.get("pilot_rounds_done") or 0)
            eff_votes = votes if votes is not None else list(prev.get("votes") or [])

            con.execute(
                """
                INSERT INTO campaign_lifecycle (
                    campaign_id, title, state, reason_zh, evidence_summary_zh,
                    reusable_assets_json, merged_into, paseo_schedule_id, paused_by_engine,
                    pilot_rounds_max, pilot_rounds_done, votes_json, updated_at_cst
                )
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(campaign_id) DO UPDATE SET
                    title=excluded.title,
                    state=excluded.state,
                    reason_zh=excluded.reason_zh,
                    evidence_summary_zh=excluded.evidence_summary_zh,
                    reusable_assets_json=excluded.reusable_assets_json,
                    merged_into=excluded.merged_into,
                    paseo_schedule_id=excluded.paseo_schedule_id,
                    paused_by_engine=excluded.paused_by_engine,
                    pilot_rounds_max=excluded.pilot_rounds_max,
                    pilot_rounds_done=excluded.pilot_rounds_done,
                    votes_json=excluded.votes_json,
                    updated_at_cst=excluded.updated_at_cst
                """,
                (
                    campaign_id,
                    eff_title,
                    st,
                    eff_reason,
                    eff_evidence,
                    json.dumps(eff_assets, ensure_ascii=False),
                    eff_merged,
                    eff_sched,
                    eff_paused,
                    eff_pmax,
                    eff_pdone,
                    json.dumps(eff_votes, ensure_ascii=False),
                    now_s,
                ),
            )
            con.execute(
                """
                INSERT INTO lifecycle_events (campaign_id, from_state, to_state, actor, reason_zh, payload_json, created_at_cst)
                VALUES (?,?,?,?,?,?,?)
                """,
                (
                    campaign_id,
                    from_state,
                    st,
                    actor,
                    eff_reason[:1000],
                    json.dumps(extra_payload or {}, ensure_ascii=False)[:4000],
                    now_s,
                ),
            )
            con.commit()

        self.sync_markdown_and_json()
        return self.get(campaign_id) or {}

    def sync_markdown_and_json(self) -> None:
        """Render lifecycle_state.json and graveyard.md (strictly TERMINATED_FALSIFIED only in graveyard)."""
        records = self.list_all()
        now_s = _now_cst_str()
        state_json = {
            "updated_at_cst": now_s,
            "state_semantics": {
                "ACTIVE": "正常推进中的科研课题",
                "PILOT": "三模型全票通过的新命题，直接基于真实公开官方测评做 1–2 轮最小可证伪验证（严禁自造玩具基准）",
                "PAUSED": "暂时停下（代码与思路未坏，不进失败墓碑，随时可恢复）",
                "COMPLETED": "已跑出好结果阶段收口/待发表（正向可复用资产，绝不进失败墓碑）",
                "MERGED": "已合并升维进更强旗舰线（正向可复用资产，绝不进失败墓碑）",
                "DEMOTED_INFRA": "降级为全组共享工程/评测/回归底座（工具资产，绝不进失败墓碑）",
                "TERMINATED_FALSIFIED": "经硬信号与三模型 ≥2/3 审查确认证伪或停滞的终止分支（唯一进入失败墓碑库）",
            },
            "campaigns": {r["campaign_id"]: r for r in records},
        }
        (self.portfolio_dir / "lifecycle_state.json").write_text(
            json.dumps(state_json, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Render graveyard.md strictly for TERMINATED_FALSIFIED + non-failed asset ledger note
        falsified = [r for r in records if r["state"] == "TERMINATED_FALSIFIED"]
        positive_or_paused = [r for r in records if r["state"] in NON_GRAVEYARD_STOPPED_STATES]

        lines = [
            "# 自动科研负结论墓碑库（Graveyard — 仅收录制约/证伪的失败 Idea）",
            "",
            f"- **更新时间**：{now_s}",
            f"- **已证伪/止损条目数**：{len(falsified)}",
            "- **严禁误伤原则**：以下**仅收录经实证与三模型 ≥2/3 表决确认「Idea 真不行」的 `TERMINATED_FALSIFIED` 分支**。暂时停下（`PAUSED`）、已出好结果（`COMPLETED`）、已合并升维（`MERGED`）或降级为共享工具底座（`DEMOTED_INFRA`）的课题**绝不属于失败 Idea**，见文末正向/暂缓资产索引。",
            "- **防换壳重踩规则**：所有巡检线与 `idea_curator` 启动前必读本文件；严禁对下列已证伪思路换皮重启，除非提出能够正面攻克原死因的新机理并过三模型全票审核。",
            "",
            "## 一、已证伪 / 止损 Idea 清单（`TERMINATED_FALSIFIED`）",
        ]
        if not falsified:
            lines.append("- 当前暂无已证伪止损条目。")
        for r in falsified:
            lines.append(f"### `{r['campaign_id']}` — {r.get('title') or r['campaign_id']}")
            lines.append(f"- **终止时间**：{r.get('updated_at_cst', '')}")
            lines.append(f"- **核心死因**：{r.get('reason_zh') or '（未填写）'}")
            if r.get("evidence_summary_zh"):
                lines.append(f"- **证伪/停滞关键证据**：{r['evidence_summary_zh']}")
            votes = r.get("votes") or []
            if votes:
                v_str = "；".join(
                    f"{v.get('model_used', v.get('role', '?'))}={v.get('verdict', '?')}"
                    for v in votes
                )
                lines.append(f"- **三模型表决记录**：{v_str}")
            assets = r.get("reusable_assets") or []
            if assets:
                lines.append("- **可复用资产（代码/数据/脚本未坏，可供其他线复用）**：")
                for a in assets:
                    lines.append(f"  - {a}")
            lines.append(
                f"- **一键复活命令**（如有新机理可攻克原死因）：`PYTHONPATH=/opt/drover python3 -m research_engine lifecycle revive {r['campaign_id']}`"
            )
            lines.append("")

        lines.append("## 二、非失败的已收口 / 暂停 / 工具底座资产（不属墓碑，切勿当坏 Idea）")
        if not positive_or_paused:
            lines.append("- 当前暂无登记条目。")
        for r in positive_or_paused:
            extra = f" → 并入 `{r['merged_into']}`" if r.get("merged_into") else ""
            lines.append(
                f"- **`{r['campaign_id']}`**（`{r['state']}`{extra}）：{r.get('reason_zh') or r.get('title') or ''}"
            )
        lines.append("")
        (self.portfolio_dir / "graveyard.md").write_text("\n".join(lines), encoding="utf-8")


def detect_termination_signals(
    campaign_id: str,
    *,
    db_path: Path = DEFAULT_STATE_DB,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    max_stagnant_rounds: int = 3,
    max_stagnant_gpu_hours: float = 24.0,
    min_significant_gain: float = 0.01,
    require_fix_attempt: bool = True,
    higher_is_better: bool = True,
    explicit_falsified: bool = False,
    explicit_real_bench_failed: bool = False,
) -> TerminationSignalReport:
    """Compute objective hard evidence signals from SQLite ledger + campaign reports."""
    signals: list[str] = []
    if explicit_falsified:
        signals.append("falsified_core_hypothesis")
    if explicit_real_bench_failed:
        signals.append("failed_real_benchmark")

    stagnant_rounds = 0
    est_gpu_hours = 0.0
    fix_attempts = 0
    best_gain: float | None = None
    notes_parts: list[str] = []

    if Path(db_path).is_file():
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10.0)
            con.row_factory = sqlite3.Row
            camp = con.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            rounds = con.execute(
                "SELECT * FROM rounds WHERE campaign_id=? ORDER BY round_num ASC",
                (campaign_id,),
            ).fetchall()
            arms = con.execute(
                "SELECT * FROM arms WHERE campaign_id=? AND COALESCE(is_dry_run,0)=0 ORDER BY round_num ASC, updated_at ASC",
                (campaign_id,),
            ).fetchall()
            leases = con.execute(
                "SELECT acquired_at, expires_at, status FROM gpu_leases WHERE campaign_id=?",
                (campaign_id,),
            ).fetchall()
            con.close()

            base_score = float(camp["baseline_score"]) if (camp and camp["baseline_score"] is not None) else None
            # Per-round best gain check
            arms_by_round: dict[int, list[sqlite3.Row]] = {}
            for a in arms:
                arms_by_round.setdefault(int(a["round_num"] or 0), []).append(a)
                text_blob = f"{a['hypothesis']} {a['single_change']} {a['failure_reason']}".lower()
                if any(k in text_blob for k in ("fix", "bug", "debug", "repair", "修复", "排错", "重构", "调整")):
                    fix_attempts += 1

            running_best_gain = -math.inf
            for r in rounds:
                rnum = int(r["round_num"] or 0)
                r_arms = arms_by_round.get(rnum, [])
                r_scores = [
                    float(a["primary_metric"])
                    for a in r_arms
                    if a["status"] == "done" and not a["disqualified"] and a["primary_metric"] is not None
                ]
                r_notes = str(r["reflection_notes"] or "").lower()
                if any(k in r_notes for k in ("fix", "bug", "root cause", "修复", "根因", "调整方向")):
                    fix_attempts += 1
                if not r_scores or base_score is None:
                    stagnant_rounds += 1
                    continue
                r_best = max(r_scores) if higher_is_better else min(r_scores)
                gain = (r_best - base_score) if higher_is_better else (base_score - r_best)
                if best_gain is None or gain > best_gain:
                    best_gain = gain
                if gain >= min_significant_gain and gain > (running_best_gain + min_significant_gain * 0.5):
                    running_best_gain = gain
                    stagnant_rounds = 0
                else:
                    stagnant_rounds += 1

            now_ts = time.time()
            for ls in leases:
                acq = float(ls["acquired_at"] or 0)
                exp = float(ls["expires_at"] or 0)
                if acq > 0:
                    end_ts = min(exp, now_ts) if exp > acq else now_ts
                    dur_h = max(0.0, min(end_ts - acq, 12 * 3600)) / 3600.0
                    est_gpu_hours += dur_h
        except Exception as exc:
            notes_parts.append(f"ledger_read_warn: {exc}")

    # Also check campaign directory reports for explicit fix attempts if ledger didn't track external nohup runs
    cdir = Path(campaigns_root) / campaign_id
    if cdir.is_dir():
        for fn in ("handoff.md", "campaign_report.md", "adversarial_review_synthesis.md"):
            fp = cdir / fn
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8", errors="ignore")
                if any(k in txt for k in ("修复", "排错", "修补", "根因", "补丁", "重跑", "bugfix")):
                    fix_attempts = max(fix_attempts, 1)

    no_sig_gain = (best_gain is None) or (best_gain < min_significant_gain)
    fix_ok = (not require_fix_attempt) or (fix_attempts >= 1)
    if no_sig_gain and fix_ok and stagnant_rounds >= max_stagnant_rounds:
        signals.append(f"stagnant_rounds:{stagnant_rounds}>={max_stagnant_rounds}")
    if no_sig_gain and fix_ok and est_gpu_hours >= max_stagnant_gpu_hours:
        signals.append(f"stagnant_gpu_hours:{est_gpu_hours:.1f}h>={max_stagnant_gpu_hours:.1f}h")

    if no_sig_gain and not fix_ok and (stagnant_rounds >= max_stagnant_rounds or est_gpu_hours >= max_stagnant_gpu_hours):
        notes_parts.append("停滞达阈值但尚未观察到至少 1 次根因排错/方向修补尝试，暂缓触发停滞止损。")

    return TerminationSignalReport(
        campaign_id=campaign_id,
        triggered=bool(signals),
        signals=signals,
        stagnant_rounds=stagnant_rounds,
        estimated_gpu_hours=est_gpu_hours,
        fix_attempts_observed=fix_attempts,
        best_gain_vs_baseline=best_gain,
        notes="；".join(notes_parts),
    )


def _read_campaign_evidence_bundle(campaign_id: str, campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT) -> str:
    cdir = Path(campaigns_root) / campaign_id
    chunks: list[str] = []
    if cdir.is_dir():
        for fn, lim in (
            ("campaign_report.md", 5000),
            ("infra_report.md", 3000),
            ("handoff.md", 2500),
            ("adversarial_review_synthesis.md", 3000),
            ("review_4models_zh.md", 2500),
            ("status_map.md", 1500),
        ):
            p = cdir / fn
            if p.is_file():
                txt = p.read_text(encoding="utf-8", errors="ignore").strip()
                if txt:
                    chunks.append(f"### {fn}\n{txt[:lim]}")
    return "\n\n".join(chunks) or "（该课题目录暂无报告文件）"


def run_three_model_termination_review(
    campaign_id: str,
    signal_report: TerminationSignalReport,
    *,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    extra_evidence_zh: str = "",
    quorum_ratio: float = 2.0 / 3.0,
    min_valid_votes: int = 2,
    offline_demo: bool = False,
    thinker_fn: Any = None,
) -> dict[str, Any]:
    """Run all-3-model independent termination tribunal (Neon + 6.2 Astra + Opus 5.5)."""
    runner = thinker_fn or run_thinker
    evidence_text = _read_campaign_evidence_bundle(campaign_id, campaigns_root)
    if extra_evidence_zh:
        evidence_text = f"### 补充实证摘要\n{extra_evidence_zh}\n\n{evidence_text}"

    if offline_demo:
        reviews = [
            {
                "role": role,
                "model_spec": spec,
                "model_used": spec,
                "verdict": "TERMINATE_FALSIFIED" if signal_report.triggered else "CONTINUE",
                "summary_zh": "离线演示模式模拟表决。",
                "reusable_assets": ["实验脚本与评测日志"],
                "key_reason_zh": "；".join(signal_report.signals) or "未触发硬信号",
            }
            for role, spec, _ in THREE_MODEL_REVIEW_PANEL
        ]
    else:
        def _ask_one(item: tuple[str, str, str]) -> dict[str, Any]:
            role_name, mspec, focus = item
            b, p, m = parse_model_spec(mspec, "paseo", "antigravity")
            prompt = (
                f"你现在担任自动科研「Idea 终止审查团」成员：{role_name}。\n"
                f"审查侧重：{focus}\n\n"
                "## 核心裁决任务\n"
                "判断该课题是否真的应该终止，且**严禁把“好结果待收口”、“暂时暂停”或“有价值的工程/评测底座”误判为失败 Idea**！\n"
                "可选裁决（`verdict` 必须且只能是以下 4 个值之一）：\n"
                "- `TERMINATE_FALSIFIED`：核心机理被公平强基线/消融正面证伪，或经排错调整后仍连续停滞无望，确实应止损进负结论墓碑；\n"
                "- `DEMOTE_INFRA`：方法作为独立论文不够格，但产出是有价值的工程/评测/回归底座，应退出论文巡检转为共享工具（不进失败墓碑）；\n"
                "- `COMPLETE_OR_MERGE`：已有扎实正向结果，应阶段收口或并入旗舰主线（绝非失败 Idea，不进失败墓碑）；\n"
                "- `CONTINUE`：尚未证伪（例如仍有明确未修的工程 Bug 或关键对照组尚未跑完），应继续推进。\n\n"
                "重要约束：**严禁调用任何工具、终端命令或浏览文件系统**，仅依据下方证据直接返回唯一 fenced ```json 块。\n\n"
                f"## 课题 ID：{campaign_id}\n"
                f"## 硬证据信号报告\n{json.dumps(signal_report.to_dict(), ensure_ascii=False, indent=2)}\n\n"
                f"## 课题实证材料\n{evidence_text[:28000]}\n\n"
                "请严格返回单一 fenced ```json 块，字段：\n"
                "- `verdict`: `TERMINATE_FALSIFIED` | `DEMOTE_INFRA` | `COMPLETE_OR_MERGE` | `CONTINUE`\n"
                "- `key_reason_zh`: 一句话核心判据（带关键数字）\n"
                "- `summary_zh`: 2–4 句客观中文审查意见\n"
                "- `reusable_assets`: 字符串数组，明确列出该课题中**没坏、可复用**的代码/脚本/数据/评测基准\n"
                "- `suggested_merged_into`: 若选 `COMPLETE_OR_MERGE` 可填目标旗舰 ID，否则空字符串\n"
            )
            try:
                res = runner(prompt, backend=b, provider=p, model=m, mode="full-access", cwd=str(campaigns_root), timeout_sec=240)
                pj = res.parsed_json or {}
                verdict = str(pj.get("verdict") or "").strip().upper()
                if verdict not in ("TERMINATE_FALSIFIED", "DEMOTE_INFRA", "COMPLETE_OR_MERGE", "CONTINUE"):
                    return {
                        "role": role_name,
                        "model_spec": mspec,
                        "model_used": res.model_id or mspec,
                        "verdict": "ERROR",
                        "summary_zh": f"未返回合法裁决 JSON：{(res.raw_output or '')[:260]}",
                        "reusable_assets": [],
                        "key_reason_zh": "",
                        "suggested_merged_into": "",
                    }
                return {
                    "role": role_name,
                    "model_spec": mspec,
                    "model_used": res.model_id or mspec,
                    "verdict": verdict,
                    "summary_zh": str(pj.get("summary_zh") or ""),
                    "reusable_assets": [str(x) for x in (pj.get("reusable_assets") or []) if str(x).strip()],
                    "key_reason_zh": str(pj.get("key_reason_zh") or ""),
                    "suggested_merged_into": str(pj.get("suggested_merged_into") or ""),
                }
            except Exception as exc:
                return {
                    "role": role_name,
                    "model_spec": mspec,
                    "model_used": mspec,
                    "verdict": "ERROR",
                    "summary_zh": str(exc),
                    "reusable_assets": [],
                    "key_reason_zh": "",
                    "suggested_merged_into": "",
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(THREE_MODEL_REVIEW_PANEL)) as pool:
            reviews = list(pool.map(_ask_one, THREE_MODEL_REVIEW_PANEL))

    valid = [r for r in reviews if r["verdict"] != "ERROR"]
    n_valid = len(valid)
    counts = {
        "TERMINATE_FALSIFIED": sum(1 for r in valid if r["verdict"] == "TERMINATE_FALSIFIED"),
        "DEMOTE_INFRA": sum(1 for r in valid if r["verdict"] == "DEMOTE_INFRA"),
        "COMPLETE_OR_MERGE": sum(1 for r in valid if r["verdict"] == "COMPLETE_OR_MERGE"),
        "CONTINUE": sum(1 for r in valid if r["verdict"] == "CONTINUE"),
    }
    # Combined "stop running as independent research line" votes vs falsified votes
    stop_line_votes = counts["TERMINATE_FALSIFIED"] + counts["DEMOTE_INFRA"] + counts["COMPLETE_OR_MERGE"]

    def _meets_quorum(votes_for: int, total_valid: int) -> bool:
        if total_valid < min_valid_votes or total_valid <= 0:
            return False
        # Exact 2/3 handling to avoid float precision edge cases (2/3 = 0.6666...)
        if abs(quorum_ratio - (2.0 / 3.0)) < 1e-6:
            return (votes_for * 3) >= (total_valid * 2)
        return (votes_for / total_valid) >= quorum_ratio

    decision_state = "ACTIVE"
    approved_transition = False
    if _meets_quorum(counts["TERMINATE_FALSIFIED"], n_valid):
        decision_state = "TERMINATED_FALSIFIED"
        approved_transition = True
    elif _meets_quorum(counts["DEMOTE_INFRA"], n_valid):
        decision_state = "DEMOTED_INFRA"
        approved_transition = True
    elif _meets_quorum(counts["COMPLETE_OR_MERGE"], n_valid):
        merged_targets = [r.get("suggested_merged_into") for r in valid if r.get("suggested_merged_into")]
        decision_state = "MERGED" if merged_targets else "COMPLETED"
        approved_transition = True
    elif _meets_quorum(stop_line_votes, n_valid) and counts["CONTINUE"] == 0:
        # Unanimous non-continue split across non-failed vs failed: pick the safest non-graveyard majority
        non_grave = counts["DEMOTE_INFRA"] + counts["COMPLETE_OR_MERGE"]
        if non_grave >= counts["TERMINATE_FALSIFIED"]:
            decision_state = "DEMOTED_INFRA" if counts["DEMOTE_INFRA"] >= counts["COMPLETE_OR_MERGE"] else "COMPLETED"
        else:
            decision_state = "TERMINATED_FALSIFIED"
        approved_transition = True

    # Aggregate reusable assets (deduped)
    reusable: list[str] = []
    seen_a: set[str] = set()
    for r in valid:
        for a in r.get("reusable_assets") or []:
            if a not in seen_a:
                seen_a.add(a)
                reusable.append(a)

    merged_into = next((r.get("suggested_merged_into", "") for r in valid if r.get("suggested_merged_into")), "")
    reasons = [r["key_reason_zh"] for r in valid if r.get("key_reason_zh")]
    return {
        "campaign_id": campaign_id,
        "approved_transition": approved_transition,
        "recommended_state": decision_state,
        "valid_votes": n_valid,
        "min_valid_votes": min_valid_votes,
        "quorum_ratio": quorum_ratio,
        "vote_counts": counts,
        "reusable_assets": reusable,
        "merged_into": merged_into,
        "summary_reason_zh": "；".join(reasons[:3]),
        "reviews": reviews,
    }


# Backward-compatible alias
run_four_model_termination_review = run_three_model_termination_review


def _find_dedicated_paseo_schedule(campaign_id: str) -> str:
    """Locate a single-campaign Paseo schedule whose name uniquely matches campaign_id."""
    try:
        p = subprocess.run(["paseo", "schedule", "ls", "--json"], capture_output=True, text=True, timeout=20)
        if p.returncode != 0 or not p.stdout.strip():
            return ""
        data = json.loads(p.stdout)
        items = data.get("schedules") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        cid_low = campaign_id.strip().lower()
        for sc in items or []:
            if not isinstance(sc, dict):
                continue
            sid = str(sc.get("id") or "")
            if not sid or sid in PROTECTED_SCHEDULE_IDS:
                continue
            name = str(sc.get("name") or "").lower()
            if cid_low in name:
                return sid
    except Exception:
        pass
    return ""


def _pause_paseo_schedule(schedule_id: str) -> tuple[bool, str]:
    if not schedule_id or schedule_id in PROTECTED_SCHEDULE_IDS:
        return False, "skipped (protected or empty schedule_id)"
    try:
        p = subprocess.run(["paseo", "schedule", "pause", schedule_id], capture_output=True, text=True, timeout=20)
        return (p.returncode == 0), (p.stdout or p.stderr or "").strip()[:200]
    except Exception as exc:
        return False, str(exc)


def _resume_paseo_schedule(schedule_id: str) -> tuple[bool, str]:
    if not schedule_id or schedule_id in PROTECTED_SCHEDULE_IDS:
        return False, "skipped (protected or empty schedule_id)"
    try:
        p = subprocess.run(["paseo", "schedule", "resume", schedule_id], capture_output=True, text=True, timeout=20)
        return (p.returncode == 0), (p.stdout or p.stderr or "").strip()[:200]
    except Exception as exc:
        return False, str(exc)


def _format_vote_human(v: dict[str, Any]) -> str:
    from .feishu_router import normalize_reporter

    raw_model = (
        v.get("model_used")
        or v.get("model_spec")
        or v.get("model")
        or v.get("reviewer")
        or v.get("role")
        or "审稿模型"
    )
    raw_verdict = str(
        v.get("verdict") or v.get("vote") or v.get("decision") or ""
    ).strip().upper()
    verdict_map = {
        "TERMINATE_FALSIFIED": "同意止损",
        "DEMOTE_INFRA": "同意降级为底座",
        "COMPLETE_OR_MERGE": "同意收口/合并",
        "CONTINUE": "建议继续",
        "APPROVE": "同意",
        "REVISE": "需修订",
        "HOLD": "暂缓",
        "ERROR": "未返回",
    }
    return f"{normalize_reporter(str(raw_model))}：{verdict_map.get(raw_verdict, raw_verdict or '已参与')}"


def _send_feishu_lifecycle_notice(
    *,
    campaign_id: str,
    title: str,
    state: str,
    reason_zh: str,
    reusable_assets: list[str],
    votes: list[dict[str, Any]],
    schedule_action: str,
    jobs_summary: str,
    open_id: str = DEFAULT_OWNER_OPEN_ID,
) -> tuple[bool, str]:
    from .feishu_router import clean_for_human, humanize_topic, send_human_brief

    state_labels = {
        "TERMINATED_FALSIFIED": "已自动止损暂停（核心假设被证伪，可随时恢复）",
        "DEMOTED_INFRA": "已转为共享工程底座（不再单独发论文，能力持续复用）",
        "COMPLETED": "已阶段收口归档（正向成果）",
        "MERGED": "已合并升维进主线课题",
        "PAUSED": "已暂停推进（随时可恢复）",
        "ACTIVE": "已恢复推进",
    }
    label = state_labels.get(state, state)
    vote_txt = "；".join(_format_vote_human(v) for v in votes if isinstance(v, dict)) if votes else ""
    display_title = humanize_topic(title, campaign_id)

    bullets: list[str] = [f"当前状态：{label}"]
    if reason_zh:
        bullets.append(f"主要原因：{clean_for_human(reason_zh, max_len=170)}")
    if vote_txt:
        bullets.append(f"三模型意见：{vote_txt}")
    if reusable_assets:
        bullets.append(f"保留成果：已完整保留 {len(reusable_assets)} 项代码/数据资产供后续复用")
    else:
        bullets.append("保留成果：全部代码与历史实验记录已完整保留")

    action_hint = (
        "仅知会，无需操作；如需重新启动该课题，直接私聊告诉我课题名即可。"
        if state in ("TERMINATED_FALSIFIED", "DEMOTED_INFRA", "PAUSED")
        else "仅知会，无需操作。"
    )
    try:
        res = send_human_brief(
            channel="research",
            badge="课题状态变更",
            topic=display_title,
            reporter="自动科研引擎",
            summary=f"「{display_title}」{label}。",
            bullets=bullets,
            action=action_hint,
            thread_key=campaign_id or display_title,
        )
        return True, json.dumps(res, ensure_ascii=False)[:300]
    except Exception as exc:
        return False, str(exc)


def execute_lifecycle_transition(
    campaign_id: str,
    target_state: str,
    *,
    title: str = "",
    reason_zh: str = "",
    evidence_summary_zh: str = "",
    reusable_assets: list[str] | None = None,
    merged_into: str = "",
    votes: list[dict[str, Any]] | None = None,
    paseo_schedule_id: str = "",
    running_jobs_progress: dict[str, dict[str, Any]] | None = None,
    keep_running_above_progress: float = 0.80,
    auto_pause_schedule: bool = True,
    notify_feishu: bool = True,
    kill_remote_processes: bool = True,
    db_path: Path = DEFAULT_STATE_DB,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    actor: str = "engine",
) -> dict[str, Any]:
    """Execute a reversible lifecycle transition with >80% job draining, schedule pause, graveyard & Feishu notice."""
    st = target_state.strip().upper()
    if st not in LIFECYCLE_STATES:
        raise ValueError(f"Unsupported target state: {target_state}")

    store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    alloc = GPUAllocator(db_path)

    # 1. Triage active GPU leases/processes for this campaign
    killed_arms: list[str] = []
    drained_arms: list[str] = []
    if st not in RUNNABLE_STATES:
        active = alloc.active_leases(campaign_id=campaign_id)
        prog_map = running_jobs_progress or {}
        for ls in active:
            aid = str(ls.get("arm_id") or "")
            host = str(ls.get("host") or "")
            rpid = int(ls.get("remote_pid") or 0)
            pinfo = prog_map.get(aid) or {}
            prog = float(pinfo.get("progress", 0.0))
            useful_neg = bool(pinfo.get("yields_key_negative_evidence", False))
            if prog > keep_running_above_progress and useful_neg:
                alloc.release(aid, status="draining")
                drained_arms.append(f"{aid}@{host}({int(prog*100)}%)")
            else:
                if kill_remote_processes and host and rpid > 0:
                    try:
                        _kill_remote_tree(host, str(rpid), self_user=DEFAULT_SELF_USER)
                    except Exception:
                        pass
                alloc.release(aid, status=st.lower())
                killed_arms.append(f"{aid}@{host}")

    # 2. Pause dedicated Paseo schedule if applicable (never touch shared/protected schedules)
    sched_id = paseo_schedule_id or (store.get(campaign_id) or {}).get("paseo_schedule_id") or ""
    if not sched_id and st not in RUNNABLE_STATES and auto_pause_schedule:
        sched_id = _find_dedicated_paseo_schedule(campaign_id)

    sched_paused = False
    sched_msg = "未关联独立定时任务（合跑巡检将按 lifecycle_state.json 自动跳过）"
    if st not in RUNNABLE_STATES and auto_pause_schedule and sched_id:
        ok_p, detail_p = _pause_paseo_schedule(sched_id)
        sched_paused = ok_p
        sched_msg = f"已暂停独立定时任务 `{sched_id}`" if ok_p else f"定时任务 `{sched_id}` 暂停未生效：{detail_p}"

    # 3. Persist state + sync lifecycle_state.json & graveyard.md
    rec = store.set_state(
        campaign_id,
        st,
        title=title,
        reason_zh=reason_zh,
        evidence_summary_zh=evidence_summary_zh,
        reusable_assets=reusable_assets,
        merged_into=merged_into,
        paseo_schedule_id=sched_id,
        paused_by_engine=sched_paused if st not in RUNNABLE_STATES else False,
        votes=votes,
        actor=actor,
        extra_payload={"killed_arms": killed_arms, "drained_arms": drained_arms, "schedule_msg": sched_msg},
    )

    # 4. Feishu notice
    jobs_summary = (
        f"放行收尾 {len(drained_arms)} 路、释放止损 {len(killed_arms)} 路"
        if (drained_arms or killed_arms)
        else "无在跑租约进程"
    )
    feishu_ok, feishu_detail = False, "skipped"
    if notify_feishu and st in ("TERMINATED_FALSIFIED", "DEMOTED_INFRA", "COMPLETED", "MERGED"):
        feishu_ok, feishu_detail = _send_feishu_lifecycle_notice(
            campaign_id=campaign_id,
            title=rec.get("title") or campaign_id,
            state=st,
            reason_zh=reason_zh,
            reusable_assets=rec.get("reusable_assets") or [],
            votes=votes or [],
            schedule_action=sched_msg,
            jobs_summary=jobs_summary,
        )

    return {
        "ok": True,
        "campaign_id": campaign_id,
        "state": st,
        "record": rec,
        "killed_arms": killed_arms,
        "drained_arms": drained_arms,
        "schedule_id": sched_id,
        "schedule_paused": sched_paused,
        "schedule_msg": sched_msg,
        "feishu_notified": feishu_ok,
        "feishu_detail": feishu_detail,
    }


def revive_campaign(
    campaign_id: str,
    *,
    reason_zh: str = "人工或新机理复活恢复推进",
    resume_schedule: bool = True,
    notify_feishu: bool = False,
    db_path: Path = DEFAULT_STATE_DB,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
) -> dict[str, Any]:
    """Reversibly revive a terminated/paused campaign back to ACTIVE and resume its paused schedule."""
    store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    prev = store.get(campaign_id) or {}
    sched_id = str(prev.get("paseo_schedule_id") or "")
    was_paused_by_engine = bool(prev.get("paused_by_engine"))

    resumed = False
    sched_msg = "无关联暂停定时任务"
    if resume_schedule and sched_id and was_paused_by_engine:
        ok_r, detail_r = _resume_paseo_schedule(sched_id)
        resumed = ok_r
        sched_msg = f"已恢复独立定时任务 `{sched_id}`" if ok_r else f"定时任务 `{sched_id}` 恢复失败：{detail_r}"

    rec = store.set_state(
        campaign_id,
        "ACTIVE",
        reason_zh=reason_zh,
        paused_by_engine=False,
        actor="revive",
        extra_payload={"previous_state": prev.get("state", ""), "schedule_resumed": resumed},
    )
    if notify_feishu:
        _send_feishu_lifecycle_notice(
            campaign_id=campaign_id,
            title=rec.get("title") or campaign_id,
            state="ACTIVE",
            reason_zh=reason_zh,
            reusable_assets=rec.get("reusable_assets") or [],
            votes=[],
            schedule_action=sched_msg,
            jobs_summary="已解除启动阻止锁",
        )
    return {
        "ok": True,
        "campaign_id": campaign_id,
        "previous_state": prev.get("state", ""),
        "state": "ACTIVE",
        "schedule_id": sched_id,
        "schedule_resumed": resumed,
        "schedule_msg": sched_msg,
    }


def register_pilot_idea(
    campaign_id: str,
    *,
    title: str,
    core_question_zh: str,
    triggered_by_evidence: str,
    minimal_falsifiable_test: str,
    pilot_rounds_max: int = 2,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    db_path: Path = DEFAULT_STATE_DB,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
) -> dict[str, Any]:
    """Register a 4-model-unanimous new idea in PILOT stage (1-2 small-budget rounds before creating a cron)."""
    cdir = Path(campaigns_root) / campaign_id
    cdir.mkdir(parents=True, exist_ok=True)
    pilot_doc = {
        "campaign_id": campaign_id,
        "title": title,
        "core_question_zh": core_question_zh,
        "triggered_by_evidence": triggered_by_evidence,
        "minimal_falsifiable_test": minimal_falsifiable_test,
        "pilot_rounds_max": pilot_rounds_max,
        "created_at_cst": _now_cst_str(),
    }
    (cdir / "pilot_contract.json").write_text(
        json.dumps(pilot_doc, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    handoff_p = cdir / "handoff.md"
    if not handoff_p.exists():
        handoff_p.write_text(
            f"# {title}（PILOT 最小可证伪试水）\n\n"
            f"- **课题 ID**：`{campaign_id}`\n"
            f"- **阶段**：`PILOT`（最多 {pilot_rounds_max} 轮真实公开官方测评最小可证伪验证；直接调用空闲非 H 机群 GPU 并行验证，严禁自造玩具基准；通过转正建定时巡检，失败进墓碑不建 cron）\n"
            f"- **核心科学问题**：{core_question_zh}\n"
            f"- **触发证据**：{triggered_by_evidence}\n"
            f"- **最小可证伪测试**：{minimal_falsifiable_test}\n",
            encoding="utf-8",
        )
    store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    rec = store.set_state(
        campaign_id,
        "PILOT",
        title=title,
        reason_zh=f"三模型全票通过的新命题，进入 {pilot_rounds_max} 轮真实公开官方测评最小可证伪验证",
        evidence_summary_zh=triggered_by_evidence,
        pilot_rounds_max=pilot_rounds_max,
        pilot_rounds_done=0,
        actor="idea_curator_pilot",
    )
    return {"ok": True, "campaign_dir": str(cdir), "record": rec}
