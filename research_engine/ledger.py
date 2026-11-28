"""Deterministic SQLite evidence ledger & live Drover /research synchronization."""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import CampaignContract


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
"""


class ResearchLedger:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as con:
            con.executescript(SCHEMA)
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def upsert_campaign(self, c: CampaignContract, status: str = "running") -> None:
        with self._con() as con:
            con.execute(
                """
                INSERT INTO campaigns (campaign_id, title, track_id, dataset_task, eval_protocol, baseline_arm, baseline_score, status, contract_hash, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO UPDATE SET
                    title=excluded.title, track_id=excluded.track_id, dataset_task=excluded.dataset_task,
                    eval_protocol=excluded.eval_protocol, status=excluded.status,
                    contract_hash=excluded.contract_hash, updated_at=excluded.updated_at,
                    baseline_score=COALESCE(campaigns.baseline_score, excluded.baseline_score)
                """,
                (c.campaign_id, c.title, c.track_id, c.dataset_task, c.eval_protocol, c.baseline_arm, c.baseline_score, status, c.contract_hash, now_iso()),
            )
            con.commit()

    def log_event(self, campaign_id: str, stage: str, message: str, round_num: int = 0) -> None:
        with self._con() as con:
            con.execute(
                "INSERT INTO events (campaign_id, round_num, stage, message, created_at) VALUES (?,?,?,?,?)",
                (campaign_id, round_num, stage, message[:1000], now_iso()),
            )
            con.commit()

    def start_round(self, campaign_id: str, contract_hash: str) -> int:
        with self._con() as con:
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
        with self._con() as con:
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
        log_path: str = "",
        failure_reason: str = "",
    ) -> None:
        ts = now_iso()
        with self._con() as con:
            con.execute(
                """
                INSERT INTO arms (arm_id, campaign_id, round_num, parent_arm_id, arm_name, is_baseline, hypothesis,
                                  single_change, host_id, gpu_indices, status, primary_metric, aux_metric,
                                  delta_vs_baseline, log_path, failure_reason, run_date, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(arm_id) DO UPDATE SET
                    host_id=COALESCE(NULLIF(excluded.host_id,''), arms.host_id),
                    gpu_indices=COALESCE(NULLIF(excluded.gpu_indices,''), arms.gpu_indices),
                    status=excluded.status,
                    primary_metric=COALESCE(excluded.primary_metric, arms.primary_metric),
                    aux_metric=COALESCE(NULLIF(excluded.aux_metric,''), arms.aux_metric),
                    delta_vs_baseline=COALESCE(NULLIF(excluded.delta_vs_baseline,''), arms.delta_vs_baseline),
                    log_path=COALESCE(NULLIF(excluded.log_path,''), arms.log_path),
                    failure_reason=excluded.failure_reason,
                    updated_at=excluded.updated_at
                """,
                (
                    arm_id, campaign_id, round_num, parent_arm_id, arm_name, int(is_baseline), hypothesis,
                    single_change, host_id, gpu_indices, status, primary_metric, aux_metric,
                    delta_vs_baseline, log_path, failure_reason, ts[:10], ts,
                ),
            )
            con.commit()

    def get_summary(self, campaign_id: str) -> dict:
        with self._con() as con:
            camp = con.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            rounds = [dict(r) for r in con.execute("SELECT * FROM rounds WHERE campaign_id=? ORDER BY round_num DESC LIMIT 10", (campaign_id,)).fetchall()]
            arms = [dict(r) for r in con.execute("SELECT * FROM arms WHERE campaign_id=? ORDER BY round_num ASC, updated_at ASC", (campaign_id,)).fetchall()]
            events = [dict(r) for r in con.execute("SELECT * FROM events WHERE campaign_id=? ORDER BY id DESC LIMIT 15", (campaign_id,)).fetchall()]
        return {"campaign": dict(camp) if camp else None, "rounds": rounds, "arms": arms, "events": events}

    def sync_to_drover(self, c: CampaignContract) -> dict:
        """Push deterministic campaign + arms snapshot into Drover /api/v1/ablation/sync."""
        snap = self.get_summary(c.campaign_id)
        arms = snap["arms"]
        camp = snap["campaign"] or {}
        scored = [a for a in arms if a["primary_metric"] is not None]
        best = None
        if scored:
            best = max(scored, key=lambda a: a["primary_metric"]) if c.higher_is_better else min(scored, key=lambda a: a["primary_metric"])
        base_score = camp.get("baseline_score")
        delta_txt = ""
        if best and base_score is not None:
            diff = best["primary_metric"] - float(base_score)
            delta_txt = f"{diff:+.2f}"

        study_id = f"rsi-{c.campaign_id}"
        study_payload = {
            "id": study_id,
            "track_id": c.track_id or None,
            "dataset_task": f"[RSI] {c.dataset_task}",
            "eval_protocol": c.eval_protocol,
            "sota_arm": best["arm_name"] if best else "",
            "sota_score": f"{best['primary_metric']:.2f}" if best else "",
            "baseline_arm": c.baseline_arm,
            "baseline_score": f"{float(base_score):.2f}" if base_score is not None else "",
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
                    "primary_metric": f"{a['primary_metric']:.2f}" if a["primary_metric"] is not None else "",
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
