"""Multi-Round Data Collection, Parallel Shard Merge & Cross-Host LAN Sync (多轮数据采集与跨机合片闭环).

Supports DAgger / online rollout workflows:
1. Parallel sharded collection across local CPU or WAM 4090-only GPUs (with strict try/finally leases).
2. Deterministic shard completeness check + merge command + episode floor + SHA-256 dataset fingerprint.
3. Safe cross-host rsync (enforcing WAM 4090-only host policy; never touches H200/H20/5090D/Pro6000D).
4. Persistent provenance in SQLite (`data_collections` table).
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import shlex
import sqlite3
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import DataLoopConfig, DataSyncTarget
from .gpu_allocator import (
    GPUAllocator,
    GPULease,
    assert_host_allowed,
    run_local_arm,
    run_remote_arm,
)
from .ledger import ResearchLedger, now_iso


class DataLoopStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS data_collections (
                    collection_id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    round_num INTEGER NOT NULL,
                    shards_total INTEGER NOT NULL,
                    shards_ok INTEGER NOT NULL,
                    merged_path TEXT NOT NULL DEFAULT '',
                    merged_sha256 TEXT NOT NULL DEFAULT '',
                    episodes_total INTEGER NOT NULL DEFAULT 0,
                    sync_summary_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'running',
                    failure_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def upsert(self, rec: dict[str, Any]) -> None:
        now = now_iso()
        with self._lock, self._con() as con:
            con.execute(
                """
                INSERT INTO data_collections (
                    collection_id, campaign_id, round_num, shards_total, shards_ok,
                    merged_path, merged_sha256, episodes_total, sync_summary_json,
                    status, failure_reason, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(collection_id) DO UPDATE SET
                    shards_ok=excluded.shards_ok,
                    merged_path=excluded.merged_path,
                    merged_sha256=excluded.merged_sha256,
                    episodes_total=excluded.episodes_total,
                    sync_summary_json=excluded.sync_summary_json,
                    status=excluded.status,
                    failure_reason=excluded.failure_reason,
                    updated_at=excluded.updated_at
                """,
                (
                    rec["collection_id"],
                    rec["campaign_id"],
                    int(rec["round_num"]),
                    int(rec["shards_total"]),
                    int(rec["shards_ok"]),
                    str(rec.get("merged_path") or ""),
                    str(rec.get("merged_sha256") or ""),
                    int(rec.get("episodes_total") or 0),
                    json.dumps(rec.get("sync_results") or [], ensure_ascii=False),
                    str(rec.get("status") or "running"),
                    str(rec.get("failure_reason") or ""),
                    now,
                    now,
                ),
            )
            con.commit()

    def list_for_campaign(self, campaign_id: str) -> list[dict[str, Any]]:
        with self._lock, self._con() as con:
            rows = con.execute(
                "SELECT * FROM data_collections WHERE campaign_id=? ORDER BY round_num ASC, created_at ASC",
                (campaign_id,),
            ).fetchall()
            return [dict(r) for r in rows]


def _sha256_file_full(path: Path) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:24]


def _sync_artifact_to_target(local_src: Path, target: DataSyncTarget) -> dict[str, Any]:
    """Sync merged dataset/directory via rsync (local or WAM 4090 SSH host)."""
    host = (target.host or "local").strip()
    if host.lower() == "local":
        dst = Path(target.remote_dir).resolve()
        dst.mkdir(parents=True, exist_ok=True)
        src_arg = f"{local_src}/" if local_src.is_dir() else str(local_src)
        cmd = ["rsync", "-a", *target.rsync_extra_args, src_arg, str(dst)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        return {
            "host": "local",
            "dest": str(dst),
            "ok": p.returncode == 0,
            "error": (p.stderr or p.stdout).strip()[:300] if p.returncode != 0 else "",
        }

    # Enforce WAM 4090-only policy on every cross-host sync destination
    assert_host_allowed(host)
    ssh_parts = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if target.ssh_identity:
        ssh_parts.extend(["-i", target.ssh_identity])
    ssh_e = " ".join(shlex.quote(x) for x in ssh_parts)

    # Ensure remote directory exists first
    mk = subprocess.run([*ssh_parts, host, f"mkdir -p {shlex.quote(target.remote_dir)}"], capture_output=True, text=True, timeout=20)
    if mk.returncode != 0:
        return {"host": host, "dest": target.remote_dir, "ok": False, "error": f"mkdir failed: {mk.stderr.strip()[:250]}"}

    src_arg = f"{local_src}/" if local_src.is_dir() else str(local_src)
    cmd = ["rsync", "-az", "-e", ssh_e, *target.rsync_extra_args, src_arg, f"{host}:{target.remote_dir}"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return {
        "host": host,
        "dest": f"{host}:{target.remote_dir}",
        "ok": p.returncode == 0,
        "error": (p.stderr or p.stdout).strip()[:300] if p.returncode != 0 else "",
    }


def run_data_collection_round(
    c: Any,  # CampaignContract
    ledger: ResearchLedger,
    allocator: GPUAllocator,
    *,
    round_num: int = 1,
    policy_ckpt: str = "",
) -> dict[str, Any]:
    """Run one parallel sharded data collection -> merge -> fingerprint -> cross-host LAN sync cycle."""
    dl: DataLoopConfig = c.data_loop
    if not dl.enabled:
        return {"enabled": False, "status": "skipped"}

    # Validate all configured hosts up front (fail-fast WAM policy guard)
    hosts_pool = dl.candidate_hosts or c.candidate_hosts
    for h in hosts_pool:
        assert_host_allowed(h)
    for tgt in dl.sync_targets:
        if tgt.host.strip().lower() != "local":
            assert_host_allowed(tgt.host)

    store = DataLoopStore(ledger.db_path)
    coll_id = f"{c.campaign_id}-data-r{round_num}"
    out_root = Path(dl.output_root or (c.root / ".data_rounds")).resolve()
    round_dir = (out_root / f"round_{round_num}").resolve()
    shards_dir = round_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)

    merged_path = (round_dir / dl.merged_artifact_relpath).resolve()
    manifest_path = (round_dir / dl.manifest_relpath).resolve()

    rec: dict[str, Any] = {
        "collection_id": coll_id,
        "campaign_id": c.campaign_id,
        "round_num": round_num,
        "shards_total": dl.shards,
        "shards_ok": 0,
        "merged_path": str(merged_path),
        "merged_sha256": "",
        "episodes_total": 0,
        "sync_results": [],
        "status": "running",
        "failure_reason": "",
    }
    store.upsert(rec)

    is_local_cpu = dl.execution_mode == "local_cpu" or (dl.gpus_per_shard == 0 and dl.execution_mode != "remote_cpu")
    is_remote_cpu = dl.execution_mode == "remote_cpu" and dl.gpus_per_shard == 0

    def _run_one_shard(shard_idx: int) -> dict[str, Any]:
        shard_tag = f"{coll_id}-s{shard_idx}"
        shard_out = str((shards_dir / f"shard_{shard_idx}.jsonl").resolve())
        shard_log = str((shards_dir / f"shard_{shard_idx}.log").resolve())
        lease: GPULease | None = None

        if not is_local_cpu and not is_remote_cpu:
            lease = allocator.acquire(
                hosts_pool,
                campaign_id=c.campaign_id,
                arm_id=shard_tag,
                min_free_vram_mb=dl.min_free_vram_mb,
                gpus_needed=dl.gpus_per_shard,
                ttl_sec=dl.shard_timeout_sec + 300,
                mode="shared_self",
                reserve_free_gpus=c.reserve_free_gpus,
                safety_vram_margin_mb=c.safety_vram_margin_mb,
                prefer_large_vram=True,
            )
            if not lease:
                return {"shard_id": shard_idx, "ok": False, "reason": "no_eligible_non_h_gpu_or_reserve_headroom"}
        elif is_remote_cpu:
            if not hosts_pool:
                return {"shard_id": shard_idx, "ok": False, "reason": "no_remote_hosts"}
            lease = GPULease(
                lease_id=f"cpu-{shard_tag}",
                host=hosts_pool[shard_idx % len(hosts_pool)],
                gpu_indices=[],
                campaign_id=c.campaign_id,
                arm_id=shard_tag,
            )

        try:
            fmt_ctx = {
                "campaign_id": c.campaign_id,
                "round_num": round_num,
                "shard_id": shard_idx,
                "num_shards": dl.shards,
                "output_dir": str(round_dir),
                "shards_dir": str(shards_dir),
                "shard_output": shard_out,
                "policy_ckpt": policy_ckpt,
                "repo_cwd": str(c.repo_cwd),
            }
            cmd = dl.collect_command_template.format(**fmt_ctx)
            if is_local_cpu:
                res = run_local_arm(
                    cmd,
                    cwd=str(c.repo_cwd),
                    log_path=shard_log,
                    timeout_sec=dl.shard_timeout_sec,
                    early_stop_patterns=c.early_stop_patterns,
                    poll_sec=min(c.poll_sec, 2),
                )
            else:
                assert lease is not None
                remote_log = f"{c.remote_work_root}/data_r{round_num}_s{shard_idx}.log"
                res = run_remote_arm(
                    lease,
                    cmd,
                    remote_log,
                    timeout_sec=dl.shard_timeout_sec,
                    early_stop_patterns=c.early_stop_patterns,
                    poll_sec=c.poll_sec,
                    allocator=allocator if lease.gpu_indices else None,
                )
            return {
                "shard_id": shard_idx,
                "ok": res["status"] == "done",
                "reason": "" if res["status"] == "done" else str(res.get("reason", "shard_failed")),
                "shard_output": shard_out,
            }
        except Exception as exc:
            return {"shard_id": shard_idx, "ok": False, "reason": f"{type(exc).__name__}: {exc}"}
        finally:
            if lease is not None and lease.gpu_indices:
                allocator.release(shard_tag)

    # Step 1: Parallel shard collection
    shard_results: list[dict[str, Any]] = []
    if dl.collect_command_template:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(dl.shards, 8))) as pool:
            futs = [pool.submit(_run_one_shard, s) for s in range(dl.shards)]
            for f in concurrent.futures.as_completed(futs):
                shard_results.append(f.result())
        shard_results.sort(key=lambda x: x["shard_id"])
        rec["shards_ok"] = sum(1 for r in shard_results if r["ok"])
        failed_shards = [r for r in shard_results if not r["ok"]]
        if failed_shards:
            rec["status"] = "failed"
            rec["failure_reason"] = f"shards_failed: {[(r['shard_id'], r['reason']) for r in failed_shards]}"
            store.upsert(rec)
            ledger.log_event(c.campaign_id, "data_collect_failed", rec["failure_reason"], round_num)
            return {**rec, "shard_results": shard_results}
    else:
        rec["shards_ok"] = dl.shards

    # Step 2: Merge shards
    if dl.merge_command_template:
        merge_log = str((round_dir / "merge.log").resolve())
        merge_cmd = dl.merge_command_template.format(
            campaign_id=c.campaign_id,
            round_num=round_num,
            num_shards=dl.shards,
            output_dir=str(round_dir),
            shards_dir=str(shards_dir),
            merged_output=str(merged_path),
            manifest_json=str(manifest_path),
            policy_ckpt=policy_ckpt,
            repo_cwd=str(c.repo_cwd),
        )
        mres = run_local_arm(
            merge_cmd,
            cwd=str(c.repo_cwd),
            log_path=merge_log,
            timeout_sec=max(300, dl.shard_timeout_sec),
            poll_sec=min(c.poll_sec, 2),
        )
        if mres["status"] != "done":
            rec["status"] = "failed"
            rec["failure_reason"] = f"merge_failed: {mres.get('reason')}"
            store.upsert(rec)
            ledger.log_event(c.campaign_id, "data_merge_failed", rec["failure_reason"], round_num)
            return {**rec, "shard_results": shard_results}

    # Step 3: Validate merged artifact, episode count floor & compute SHA-256 fingerprint
    episodes_total = 0
    if manifest_path.is_file():
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
            episodes_total = int(mdata.get("total_episodes") or mdata.get("episodes") or mdata.get("count") or 0)
        except Exception:
            episodes_total = 0
    elif merged_path.is_file() and merged_path.suffix.lower() == ".jsonl":
        episodes_total = sum(1 for ln in merged_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())

    rec["episodes_total"] = episodes_total
    if merged_path.is_file():
        rec["merged_sha256"] = _sha256_file_full(merged_path)
    elif manifest_path.is_file():
        rec["merged_sha256"] = _sha256_file_full(manifest_path)

    if dl.min_episodes_total > 0 and episodes_total < dl.min_episodes_total:
        rec["status"] = "failed"
        rec["failure_reason"] = f"episodes_below_floor: {episodes_total} < {dl.min_episodes_total}"
        store.upsert(rec)
        ledger.log_event(c.campaign_id, "data_floor_failed", rec["failure_reason"], round_num)
        return {**rec, "shard_results": shard_results}

    # Step 4: Cross-host LAN sync (rsync)
    sync_results: list[dict[str, Any]] = []
    src_for_sync = merged_path if merged_path.exists() else round_dir
    for tgt in dl.sync_targets:
        sres = _sync_artifact_to_target(src_for_sync, tgt)
        sync_results.append(sres)
    rec["sync_results"] = sync_results

    failed_syncs = [s for s in sync_results if not s["ok"]]
    if failed_syncs:
        rec["status"] = "failed"
        rec["failure_reason"] = f"sync_failed: {failed_syncs}"
        store.upsert(rec)
        ledger.log_event(c.campaign_id, "data_sync_failed", rec["failure_reason"], round_num)
        return {**rec, "shard_results": shard_results}

    rec["status"] = "done"
    store.upsert(rec)
    ledger.log_event(
        c.campaign_id,
        "data_collect_done",
        f"round={round_num} shards={rec['shards_ok']}/{dl.shards} episodes={episodes_total} sha256={rec['merged_sha256']} syncs={len(sync_results)}",
        round_num,
    )
    return {**rec, "shard_results": shard_results}
