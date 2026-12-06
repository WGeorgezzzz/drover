"""Deterministic SQLite evidence ledger, single-shot holdout seal, and Drover /research sync."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import CampaignContract


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def signed_improvement(metric: float, baseline: float, higher_is_better: bool) -> float:
    """Positive always means better than baseline."""
    return (metric - baseline) if higher_is_better else (baseline - metric)


def format_delta(metric: float, baseline: float, higher_is_better: bool) -> str:
    imp = signed_improvement(metric, baseline, higher_is_better)
    raw = metric - baseline
    if higher_is_better:
        return f"{imp:+.4f}"
    return f"{imp:+.4f} (raw {raw:+.4f})"


SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    track_id TEXT NOT NULL DEFAULT '',
    dataset_task TEXT NOT NULL,
    eval_protocol TEXT NOT NULL DEFAULT '',
    baseline_arm TEXT NOT NULL DEFAULT 'baseline',
    baseline_score REAL,
    best_arm TEXT NOT NULL DEFAULT '',
    best_score REAL,
    status TEXT NOT NULL DEFAULT 'idle',
    contract_hash TEXT NOT NULL DEFAULT '',
    locked_contract_hash TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    round_num INTEGER NOT NULL,
    contract_hash TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'init',
    survey_summary TEXT NOT NULL DEFAULT '',
    reflection_decision TEXT NOT NULL DEFAULT '',
    reflection_notes TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    UNIQUE(campaign_id, round_num)
);

CREATE TABLE IF NOT EXISTS arms (
    arm_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    round_num INTEGER NOT NULL,
    parent_arm_id TEXT NOT NULL DEFAULT '',
    arm_name TEXT NOT NULL,
    is_baseline INTEGER NOT NULL DEFAULT 0,
    hypothesis TEXT NOT NULL DEFAULT '',
    single_change TEXT NOT NULL DEFAULT '',
    host_id TEXT NOT NULL DEFAULT '',
    gpu_indices TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    primary_metric REAL,
    aux_metric TEXT NOT NULL DEFAULT '',
    delta_vs_baseline TEXT NOT NULL DEFAULT '',
    code_diff_ref TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    parent_commit TEXT NOT NULL DEFAULT '',
    arm_commit TEXT NOT NULL DEFAULT '',
    worktree_path TEXT NOT NULL DEFAULT '',
    eval_hash_before TEXT NOT NULL DEFAULT '',
    eval_hash_after TEXT NOT NULL DEFAULT '',
    metrics_json TEXT NOT NULL DEFAULT '',
    is_dry_run INTEGER NOT NULL DEFAULT 0,
    disqualified INTEGER NOT NULL DEFAULT 0,
    run_date TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    round_num INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holdout_seals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    holdout_id TEXT NOT NULL,
    arm_id TEXT NOT NULL,
    arm_commit TEXT NOT NULL DEFAULT '',
    eval_hash TEXT NOT NULL DEFAULT '',
    primary_metric REAL,
    metrics_json TEXT NOT NULL DEFAULT '',
    unsealed_at TEXT NOT NULL,
    UNIQUE(campaign_id, holdout_id)
);
"""

MIGRATIONS: list[tuple[str, str, str]] = [
    ("campaigns", "locked_contract_hash", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "parent_commit", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "arm_commit", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "worktree_path", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "eval_hash_before", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "eval_hash_after", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "metrics_json", "TEXT NOT NULL DEFAULT ''"),
    ("arms", "is_dry_run", "INTEGER NOT NULL DEFAULT 0"),
    ("arms", "disqualified", "INTEGER NOT NULL DEFAULT 0"),
]


class HoldoutAlreadyUnsealedError(RuntimeError):
    """Raised when attempting to evaluate a sealed holdout split more than once."""


class ResearchLedger:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.executescript(SCHEMA)
            self._apply_migrations(con)
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    @staticmethod
    def _apply_migrations(con: sqlite3.Connection) -> None:
        existing: dict[str, set[str]] = {}
        for table, col, ddl in MIGRATIONS:
            if table not in existing:
                cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
                existing[table] = cols
            if col not in existing[table]:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                existing[table].add(col)

    def upsert_campaign(
        self,
        c: CampaignContract,
        status: str = "running",
        *,
        lock_contract: bool = False,
    ) -> None:
        with self._lock, self._con() as con:
            locked = c.contract_hash if lock_contract else ""
            con.execute(
                """
                INSERT INTO campaigns (
                    campaign_id, title, track_id, dataset_task, eval_protocol, baseline_arm,
                    baseline_score, status, contract_hash, locked_contract_hash, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO UPDATE SET
                    title=excluded.title, track_id=excluded.track_id, dataset_task=excluded.dataset_task,
                    eval_protocol=excluded.eval_protocol, status=excluded.status,
                    contract_hash=excluded.contract_hash,
                    locked_contract_hash=CASE
                        WHEN campaigns.locked_contract_hash != '' THEN campaigns.locked_contract_hash
                        ELSE excluded.locked_contract_hash
                    END,
                    updated_at=excluded.updated_at,
                    baseline_score=COALESCE(campaigns.baseline_score, excluded.baseline_score)
                """,
                (
                    c.campaign_id, c.title, c.track_id, c.dataset_task, c.eval_protocol,
                    c.baseline_arm, c.baseline_score, status, c.contract_hash, locked, now_iso(),
                ),
            )
            con.commit()

    def get_locked_contract_hash(self, campaign_id: str) -> str:
        with self._lock, self._con() as con:
            row = con.execute(
                "SELECT locked_contract_hash FROM campaigns WHERE campaign_id=?",
                (campaign_id,),
            ).fetchone()
            return str(row["locked_contract_hash"]) if row and row["locked_contract_hash"] else ""

    def log_event(self, campaign_id: str, stage: str, message: str, round_num: int = 0) -> None:
        with self._lock, self._con() as con:
            con.execute(
                "INSERT INTO events (campaign_id, round_num, stage, message, created_at) VALUES (?,?,?,?,?)",
                (campaign_id, round_num, stage, message[:1000], now_iso()),
            )
            con.commit()

    def start_round(self, campaign_id: str, contract_hash: str) -> int:
        with self._lock, self._con() as con:
            row = con.execute("SELECT COALESCE(MAX(round_num), 0) FROM rounds WHERE campaign_id=?", (campaign_id,)).fetchone()
            rnum = int(row[0]) + 1
            con.execute(
                "INSERT INTO rounds (campaign_id, round_num, contract_hash, stage, started_at) VALUES (?,?,?,?,?)",
                (campaign_id, rnum, contract_hash, "survey", now_iso()),
            )
            con.commit()
            return rnum

    def update_round(self, campaign_id: str, round_num: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [campaign_id, round_num]
        with self._lock, self._con() as con:
            con.execute(f"UPDATE rounds SET {cols} WHERE campaign_id=? AND round_num=?", vals)
            con.commit()

    def record_arm(
        self,
        *,
        arm_id: str,
        campaign_id: str,
        round_num: int,
        arm_name: str,
        parent_arm_id: str = "",
        is_baseline: bool = False,
        hypothesis: str = "",
        single_change: str = "",
        host_id: str = "",
        gpu_indices: str = "",
        status: str = "queued",
        primary_metric: float | None = None,
        aux_metric: str = "",
        delta_vs_baseline: str = "",
        code_diff_ref: str = "",
        log_path: str = "",
        failure_reason: str = "",
        parent_commit: str = "",
        arm_commit: str = "",
        worktree_path: str = "",
        eval_hash_before: str = "",
        eval_hash_after: str = "",
        metrics_json: str = "",
        is_dry_run: bool = False,
        disqualified: bool = False,
    ) -> None:
        if primary_metric is not None and (isinstance(primary_metric, bool) or not math.isfinite(float(primary_metric))):
            primary_metric = None
        ts = now_iso()
        with self._lock, self._con() as con:
            con.execute(
                """
                INSERT INTO arms (
                    arm_id, campaign_id, round_num, parent_arm_id, arm_name, is_baseline, hypothesis,
                    single_change, host_id, gpu_indices, status, primary_metric, aux_metric,
                    delta_vs_baseline, code_diff_ref, log_path, failure_reason,
                    parent_commit, arm_commit, worktree_path, eval_hash_before, eval_hash_after,
                    metrics_json, is_dry_run, disqualified, run_date, updated_at
                )
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(arm_id) DO UPDATE SET
                    host_id=COALESCE(NULLIF(excluded.host_id,''), arms.host_id),
                    gpu_indices=COALESCE(NULLIF(excluded.gpu_indices,''), arms.gpu_indices),
                    status=excluded.status,
                    primary_metric=CASE
                        WHEN excluded.disqualified=1 THEN NULL
                        ELSE COALESCE(excluded.primary_metric, arms.primary_metric)
                    END,
                    aux_metric=COALESCE(NULLIF(excluded.aux_metric,''), arms.aux_metric),
                    delta_vs_baseline=CASE
                        WHEN excluded.disqualified=1 THEN ''
                        ELSE COALESCE(NULLIF(excluded.delta_vs_baseline,''), arms.delta_vs_baseline)
                    END,
                    code_diff_ref=COALESCE(NULLIF(excluded.code_diff_ref,''), arms.code_diff_ref),
                    log_path=COALESCE(NULLIF(excluded.log_path,''), arms.log_path),
                    failure_reason=excluded.failure_reason,
                    parent_commit=COALESCE(NULLIF(excluded.parent_commit,''), arms.parent_commit),
                    arm_commit=COALESCE(NULLIF(excluded.arm_commit,''), arms.arm_commit),
                    worktree_path=COALESCE(NULLIF(excluded.worktree_path,''), arms.worktree_path),
                    eval_hash_before=COALESCE(NULLIF(excluded.eval_hash_before,''), arms.eval_hash_before),
                    eval_hash_after=COALESCE(NULLIF(excluded.eval_hash_after,''), arms.eval_hash_after),
                    metrics_json=COALESCE(NULLIF(excluded.metrics_json,''), arms.metrics_json),
                    is_dry_run=MAX(arms.is_dry_run, excluded.is_dry_run),
                    disqualified=MAX(arms.disqualified, excluded.disqualified),
                    updated_at=excluded.updated_at
                """,
                (
                    arm_id, campaign_id, round_num, parent_arm_id, arm_name, int(is_baseline), hypothesis,
                    single_change, host_id, gpu_indices, status, None if disqualified else primary_metric,
                    aux_metric, "" if disqualified else delta_vs_baseline, code_diff_ref, log_path,
                    failure_reason, parent_commit, arm_commit, worktree_path, eval_hash_before,
                    eval_hash_after, metrics_json, int(is_dry_run), int(disqualified), ts[:10], ts,
                ),
            )
            con.commit()

    def get_arm(self, arm_id: str) -> dict | None:
        with self._lock, self._con() as con:
            row = con.execute("SELECT * FROM arms WHERE arm_id=?", (arm_id,)).fetchone()
            return dict(row) if row else None

    def get_holdout_seal(self, campaign_id: str, holdout_id: str) -> dict | None:
        with self._lock, self._con() as con:
            row = con.execute(
                "SELECT * FROM holdout_seals WHERE campaign_id=? AND holdout_id=?",
                (campaign_id, holdout_id),
            ).fetchone()
            return dict(row) if row else None

    def record_holdout_seal(
        self,
        *,
        campaign_id: str,
        holdout_id: str,
        arm_id: str,
        arm_commit: str,
        eval_hash: str,
        primary_metric: float,
        metrics_json: str,
    ) -> dict:
        ts = now_iso()
        with self._lock, self._con() as con:
            try:
                con.execute(
                    """
                    INSERT INTO holdout_seals (
                        campaign_id, holdout_id, arm_id, arm_commit, eval_hash,
                        primary_metric, metrics_json, unsealed_at
                    ) VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (campaign_id, holdout_id, arm_id, arm_commit, eval_hash, primary_metric, metrics_json, ts),
                )
                con.commit()
            except sqlite3.IntegrityError as exc:
                raise HoldoutAlreadyUnsealedError(
                    f"Holdout '{holdout_id}' for campaign '{campaign_id}' was already unsealed; "
                    f"re-evaluation is forbidden to prevent holdout leakage. Use a fresh holdout_id with new blind data."
                ) from exc
            row = con.execute(
                "SELECT * FROM holdout_seals WHERE campaign_id=? AND holdout_id=?",
                (campaign_id, holdout_id),
            ).fetchone()
            return dict(row)

    def get_summary(self, campaign_id: str, *, include_dry_run: bool = False) -> dict:
        with self._lock, self._con() as con:
            camp = con.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            rounds = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM rounds WHERE campaign_id=? ORDER BY round_num DESC LIMIT 100",
                    (campaign_id,),
                ).fetchall()
            ]
            if include_dry_run:
                arms_q = "SELECT * FROM arms WHERE campaign_id=? ORDER BY round_num ASC, updated_at ASC"
            else:
                arms_q = "SELECT * FROM arms WHERE campaign_id=? AND COALESCE(is_dry_run, 0)=0 ORDER BY round_num ASC, updated_at ASC"
            arms = [dict(r) for r in con.execute(arms_q, (campaign_id,)).fetchall()]
            events = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM events WHERE campaign_id=? ORDER BY id DESC LIMIT 15",
                    (campaign_id,),
                ).fetchall()
            ]
            seals = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM holdout_seals WHERE campaign_id=? ORDER BY id DESC",
                    (campaign_id,),
                ).fetchall()
            ]
        return {
            "campaign": dict(camp) if camp else None,
            "rounds": rounds,
            "arms": arms,
            "events": events,
            "holdout_seals": seals,
        }

    def sync_to_drover(self, c: CampaignContract) -> dict:
        """Push deterministic campaign + verified non-dry-run arms snapshot into Drover /api/v1/ablation/sync."""
        snap = self.get_summary(c.campaign_id, include_dry_run=False)
        arms = snap["arms"]
        camp = snap["campaign"] or {}
        scored = [
            a
            for a in arms
            if a["status"] == "done"
            and not a.get("disqualified")
            and a["primary_metric"] is not None
            and math.isfinite(float(a["primary_metric"]))
        ]
        best = None
        if scored:
            best = (
                max(scored, key=lambda a: float(a["primary_metric"]))
                if c.higher_is_better
                else min(scored, key=lambda a: float(a["primary_metric"]))
            )
        base_score = camp.get("baseline_score")
        delta_txt = ""
        if best and base_score is not None:
            delta_txt = format_delta(float(best["primary_metric"]), float(base_score), c.higher_is_better)

        study_id = f"rsi-{c.campaign_id}"
        study_payload = {
            "id": study_id,
            "track_id": c.track_id or None,
            "dataset_task": f"[RSI] {c.dataset_task}",
            "eval_protocol": c.eval_protocol,
            "sota_arm": best["arm_name"] if best else "",
            "sota_score": f"{float(best['primary_metric']):.4f}" if best else "",
            "baseline_arm": c.baseline_arm,
            "baseline_score": f"{float(base_score):.4f}" if base_score is not None else "",
            "delta_text": delta_txt,
            "owner": "RSI Engine",
            "takeaways": f"contract={c.contract_hash} · rounds={len(snap['rounds'])} · arms={len(arms)}",
            "status": camp.get("status") or "active",
            "arms": [
                {
                    "id": a["arm_id"],
                    "study_id": study_id,
                    "parent_arm_id": a["parent_arm_id"] or None,
                    "arm_name": a["arm_name"],
                    "single_change": a["single_change"] or a["hypothesis"],
                    "primary_metric": f"{float(a['primary_metric']):.4f}" if a["primary_metric"] is not None else "",
                    "aux_metric": a["aux_metric"],
                    "delta_vs_baseline": a["delta_vs_baseline"],
                    "seeds_done": 1 if a["status"] == "done" else 0,
                    "seeds_total": 1,
                    "status": a["status"],
                    "host_id": a["host_id"] or None,
                    "data_source": f"rsi:{c.campaign_id}:r{a['round_num']}",
                    "owner": "RSI Engine",
                    "run_date": a["run_date"],
                }
                for a in arms
            ],
        }
        token = os.environ.get("DROVER_TOKEN", "")
        url = c.drover_addr.rstrip("/") + "/api/v1/ablation/sync"
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif "172.29.250.1" in url:
            headers["Host"] = "127.0.0.1:18097"
        req = urllib.request.Request(
            url,
            data=json.dumps({"studies": [study_payload]}, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
