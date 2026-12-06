"""Non-H cluster GPU allocator with user-aware anti-stacking, self multi-process sharing,
VRAM tiering, and cluster-wide free-GPU headroom reservation.

Policy (2026-12-05):
- Forbidden: ALL H-series hosts & GPUs (H20-*, H20-96-*, H200-*, H100/H800) plus other groups'
  locked 5090 nodes (5090-16/17/18/19).
- Allowed: All 4090-*, 4090-48-*, 5090D-1..6, WAM 5090-12..15, Pro6000D-*, and any future non-H GPU.
- Anti-stacking: NEVER share a GPU with any external teammate process (`owner != self_user`).
  - `exclusive` mode (default for heavy training): requires 0 active PIDs, <1GB used VRAM, and no lease.
  - `shared_self` mode (data collection / small multi-process jobs): may share a GPU occupied ONLY
    by `self_user` with no `exclusive` lease, provided live free VRAM and reserved budget leave at
    least `safety_vram_margin_mb` (default 4GB) headroom.
- Headroom guard: Keep at least `reserve_free_gpus` (default 4) physically free GPUs across the
  non-H cluster for teammates. When claiming new empty GPUs would drop free GPUs below 4, refuse
  and advise `colab_or_queue` (never kills running jobs; still allows `shared_self` reuse on cards
  already occupied by `self_user`).
- VRAM tiering: Match from smallest fitting tier upward (24G 4090 -> 32G 5090 -> 48G 4090 -> 96G Pro6000D)
  so small jobs don't consume 96G cards; large-VRAM / multi-process packing prefers 48G/96G.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

FORBIDDEN_HOSTS = {
    "h20-1", "h20-2", "h20-3", "h20-4",
    "h20-96-1", "h20-96-2", "h20-96-3", "h20-96-4",
    "h200-1", "h200-2",
    # Other teams' locked new 5090 nodes (per 2026-12-03 allocation)
    "5090-16", "5090-17", "5090-18", "5090-19",
}
FORBIDDEN_PREFIXES = ("h200", "h20", "h100", "h800")
FORBIDDEN_GPU_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])h(?:200|20|100|800)(?:$|[^a-z0-9])", re.I)
ALLOWED_HOST_RE = re.compile(r"^(?:4090-(?:48-)?[0-9]+|5090-(?:12|13|14|15)|5090D-[1-6]|Pro6000D-[0-9]+)$", re.I)
ALLOWED_5090D_RE = re.compile(r"^5090d-[1-6]$", re.I)

DEFAULT_DROVER_DB = Path("/opt/drover/drover.db")
DEFAULT_SELF_USER = "wqz"
DEFAULT_RESERVE_FREE_GPUS = 4
DEFAULT_SAFETY_VRAM_MARGIN_MB = 4096

FALLBACK_ALLOWED_HOSTS: list[str] = [
    "4090-1", "4090-2", "4090-3", "4090-4", "4090-5", "4090-6", "4090-7", "4090-8",
    "4090-9", "4090-10", "4090-11", "4090-12", "4090-13", "4090-14", "4090-15", "4090-16",
    "5090D-1", "5090D-2", "5090D-3", "5090D-4", "5090D-5", "5090D-6",
    "5090-12", "5090-13", "5090-14", "5090-15",
    "4090-48-1", "4090-48-2", "4090-48-3", "4090-48-4", "4090-48-5", "4090-48-6",
    "Pro6000D-1", "Pro6000D-2", "Pro6000D-3", "Pro6000D-4",
]


class PolicyViolationError(RuntimeError):
    """Raised when a forbidden GPU host or GPU model is requested."""


def is_host_allowed(host: str) -> bool:
    norm = (host or "").strip().lower()
    if not norm:
        return False
    if norm in FORBIDDEN_HOSTS or any(norm.startswith(p) for p in FORBIDDEN_PREFIXES):
        return False
    if norm.startswith("5090d") and not ALLOWED_5090D_RE.fullmatch(norm):
        return False
    return True


def assert_host_allowed(host: str) -> None:
    if not is_host_allowed(host):
        raise PolicyViolationError(f"Host '{host}' is forbidden by non-H / team-lock GPU policy")


def is_gpu_model_allowed(gpu_name: str) -> bool:
    """Forbid H-series hardware (H20 / H200 / H100 / H800); allow all non-H GPUs (4090/5090/Pro6000D)."""
    low = (gpu_name or "").strip().lower()
    if not low:
        return False
    if FORBIDDEN_GPU_MODEL_RE.search(low):
        return False
    return True


def discover_allowed_hosts(ssh_config_path: Path | None = None) -> list[str]:
    """Discover all non-H allowed GPU SSH aliases from ~/.ssh/config (falls back to static list)."""
    cfg = ssh_config_path or (Path.home() / ".ssh" / "config")
    if not cfg.is_file():
        return list(FALLBACK_ALLOWED_HOSTS)
    found: list[str] = []
    seen: set[str] = set()
    try:
        for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split()
            if len(parts) >= 2 and parts[0].lower() == "host":
                for alias in parts[1:]:
                    low = alias.lower()
                    if low in seen:
                        continue
                    if ALLOWED_HOST_RE.match(alias) and is_host_allowed(alias):
                        seen.add(low)
                        found.append(alias)
    except Exception:
        return list(FALLBACK_ALLOWED_HOSTS)
    return found or list(FALLBACK_ALLOWED_HOSTS)


def _vram_tier_rank(total_mb: int, host: str = "") -> int:
    """Smaller number = smaller VRAM tier (24G 4090=0, 32G 5090=1, 48G 4090=2, 96G Pro6000D=3)."""
    if total_mb <= 28000:
        return 0
    if total_mb <= 40000:
        return 1
    if total_mb <= 64000:
        return 2
    return 3


@dataclass
class GPUStatus:
    host: str
    index: int
    name: str
    total_mb: int
    free_mb: int
    used_mb: int
    util_pct: int
    active_pids: int
    self_pids: int = 0
    other_pids: int = 0
    self_used_mb: int = 0
    other_used_mb: int = 0

    @property
    def is_physically_free(self) -> bool:
        return self.active_pids == 0 and self.used_mb < 1024

    @property
    def has_external_process(self) -> bool:
        return self.other_pids > 0 or (self.active_pids == 0 and self.used_mb >= 2048)

    @property
    def vram_tier_rank(self) -> int:
        return _vram_tier_rank(self.total_mb, self.host)


@dataclass
class GPULease:
    lease_id: str
    host: str
    gpu_indices: list[int]
    campaign_id: str
    arm_id: str
    lease_mode: str = "exclusive"
    reserved_vram_mb: int = 0


def probe_host_gpus(host: str, timeout: int = 10, self_user: str = DEFAULT_SELF_USER) -> list[GPUStatus]:
    assert_host_allowed(host)
    remote_cmd = (
        "nvidia-smi --query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,uuid "
        "--format=csv,noheader,nounits && echo '---APPS---' && "
        "(nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits 2>/dev/null || true) && "
        "echo '---OWNERS---' && (ps -eo pid=,user= 2>/dev/null || true)"
    )
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 8)}", host, remote_cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if p.returncode != 0:
        return []
    raw_out = p.stdout or ""
    gpu_section, rest = (raw_out.split("---APPS---", 1) + [""])[:2]
    apps_section, owners_section = (rest.split("---OWNERS---", 1) + [""])[:2]

    pid_owner: dict[str, str] = {}
    for ln in owners_section.splitlines():
        parts = ln.strip().split()
        if len(parts) >= 2:
            pid_owner[parts[0]] = parts[1].strip()

    self_norm = (self_user or DEFAULT_SELF_USER).strip().lower()
    stats_by_uuid: dict[str, dict[str, int]] = {}
    for ln in apps_section.splitlines():
        s = ln.strip()
        if not s:
            continue
        cols = [c.strip() for c in s.split(",")]
        if len(cols) < 2 or not cols[0]:
            continue
        uuid_s, pid_s = cols[0], cols[1]
        mem_mb = 0
        if len(cols) >= 3:
            try:
                mem_mb = int(float(cols[2]))
            except ValueError:
                mem_mb = 0
        owner = pid_owner.get(pid_s, "").lower()
        st = stats_by_uuid.setdefault(
            uuid_s,
            {"active": 0, "self_pids": 0, "other_pids": 0, "self_mb": 0, "other_mb": 0},
        )
        st["active"] += 1
        # Fail-closed: only count as self if owner strictly matches self_user
        if owner and owner == self_norm:
            st["self_pids"] += 1
            st["self_mb"] += mem_mb
        else:
            st["other_pids"] += 1
            st["other_mb"] += mem_mb

    out: list[GPUStatus] = []
    for ln in gpu_section.splitlines():
        s = ln.strip()
        if not s:
            continue
        cols = [c.strip() for c in s.split(",")]
        if len(cols) < 7:
            continue
        try:
            name = cols[1]
            if not is_gpu_model_allowed(name):
                continue
            st = stats_by_uuid.get(cols[6], {})
            out.append(
                GPUStatus(
                    host=host,
                    index=int(cols[0]),
                    name=name,
                    total_mb=int(float(cols[2])),
                    free_mb=int(float(cols[3])),
                    used_mb=int(float(cols[4])),
                    util_pct=int(float(cols[5])),
                    active_pids=st.get("active", 0),
                    self_pids=st.get("self_pids", 0),
                    other_pids=st.get("other_pids", 0),
                    self_used_mb=st.get("self_mb", 0),
                    other_used_mb=st.get("other_mb", 0),
                )
            )
        except ValueError:
            continue
    return out


def probe_cluster(
    hosts: list[str],
    timeout: int = 12,
    self_user: str = DEFAULT_SELF_USER,
) -> list[GPUStatus]:
    allowed: list[str] = []
    for h in hosts:
        assert_host_allowed(h)
        allowed.append(h)
    results: list[GPUStatus] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, max(1, len(allowed)))) as pool:
        futs = {pool.submit(probe_host_gpus, h, timeout, self_user): h for h in allowed}
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.extend(fut.result())
            except Exception:
                continue
    results.sort(
        key=lambda g: (
            g.has_external_process,
            g.active_pids > 0,
            g.vram_tier_rank,
            -g.free_mb,
            g.util_pct,
            g.host,
            g.index,
        )
    )
    return results


def _read_cluster_free_from_drover_db(
    exclude_hosts: set[str],
    drover_db_path: Path = DEFAULT_DROVER_DB,
    max_age_sec: int = 900,
) -> int:
    """Count physically free non-H GPUs on online hosts not covered by the live probe."""
    if not drover_db_path.is_file():
        return 0
    now_ts = time.time()
    excl = {h.strip().lower() for h in exclude_hosts}
    free_cnt = 0
    try:
        con = sqlite3.connect(f"file:{drover_db_path}?mode=ro", uri=True, timeout=5.0)
        rows = con.execute(
            "SELECT ssh_alias, status, gpus_json, last_seen_at FROM hosts WHERE mode='ssh' AND policy='allowed'"
        ).fetchall()
        con.close()
    except Exception:
        return 0

    for alias, status, gpus_json, last_seen_at in rows:
        alias_s = str(alias or "").strip()
        if not alias_s or alias_s.lower() in excl:
            continue
        if status != "online" or not is_host_allowed(alias_s):
            continue
        if last_seen_at:
            try:
                dt = datetime.fromisoformat(str(last_seen_at).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (now_ts - dt.timestamp()) > max_age_sec:
                    continue
            except Exception:
                pass
        try:
            gpus = json.loads(gpus_json or "[]")
        except Exception:
            continue
        for g in gpus:
            if not isinstance(g, dict):
                continue
            if not is_gpu_model_allowed(str(g.get("name") or "")):
                continue
            used = int(g.get("vram_used_mb") or 0)
            jobs = g.get("jobs") or []
            if used < 1024 and not jobs:
                free_cnt += 1
    return free_cnt


class GPUAllocator:
    def __init__(self, db_path: Path, *, drover_db_path: Path = DEFAULT_DROVER_DB):
        self.db_path = db_path
        self.drover_db_path = drover_db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.last_acquire_diag: dict[str, object] = {}
        con = self._con()
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS gpu_leases (
                    lease_id TEXT PRIMARY KEY,
                    host TEXT NOT NULL,
                    gpu_index INTEGER NOT NULL,
                    campaign_id TEXT NOT NULL,
                    arm_id TEXT NOT NULL,
                    remote_pid INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    lease_mode TEXT NOT NULL DEFAULT 'exclusive',
                    reserved_vram_mb INTEGER NOT NULL DEFAULT 0,
                    max_self_procs INTEGER NOT NULL DEFAULT 0,
                    acquired_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            cols = {r[1] for r in con.execute("PRAGMA table_info(gpu_leases)").fetchall()}
            if "lease_mode" not in cols:
                con.execute("ALTER TABLE gpu_leases ADD COLUMN lease_mode TEXT NOT NULL DEFAULT 'exclusive'")
            if "reserved_vram_mb" not in cols:
                con.execute("ALTER TABLE gpu_leases ADD COLUMN reserved_vram_mb INTEGER NOT NULL DEFAULT 0")
            if "max_self_procs" not in cols:
                con.execute("ALTER TABLE gpu_leases ADD COLUMN max_self_procs INTEGER NOT NULL DEFAULT 0")
            con.commit()
        finally:
            con.close()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def _active_lease_map(self, con: sqlite3.Connection) -> dict[tuple[str, int], list[dict]]:
        now = time.time()
        con.execute("UPDATE gpu_leases SET status='expired' WHERE status='active' AND expires_at < ?", (now,))
        rows = con.execute(
            "SELECT host, gpu_index, lease_mode, reserved_vram_mb, campaign_id, arm_id, max_self_procs "
            "FROM gpu_leases WHERE status='active'"
        ).fetchall()
        out: dict[tuple[str, int], list[dict]] = {}
        for r in rows:
            key = (str(r[0]), int(r[1]))
            out.setdefault(key, []).append(
                {
                    "lease_mode": str(r[2] or "exclusive"),
                    "reserved_vram_mb": int(r[3] or 0),
                    "campaign_id": str(r[4] or ""),
                    "arm_id": str(r[5] or ""),
                    "max_self_procs": int(r[6] or 0),
                }
            )
        return out

    def _active_leased_set(self, con: sqlite3.Connection) -> set[tuple[str, int]]:
        return set(self._active_lease_map(con).keys())

    def acquire(
        self,
        hosts: list[str],
        *,
        campaign_id: str,
        arm_id: str,
        min_free_vram_mb: int = 18000,
        gpus_needed: int = 1,
        ttl_sec: int = 7200,
        mode: str = "",
        allow_shared_if_plenty: bool | None = None,
        reserve_free_gpus: int = DEFAULT_RESERVE_FREE_GPUS,
        safety_vram_margin_mb: int = DEFAULT_SAFETY_VRAM_MARGIN_MB,
        self_user: str = DEFAULT_SELF_USER,
        prefer_large_vram: bool = False,
        max_self_procs_per_gpu: int = 0,
        _probe_fn: Callable[[list[str]], list[GPUStatus]] | None = None,
        _recheck_fn: Callable[[str], list[GPUStatus]] | None = None,
        _external_free_fn: Callable[[set[str]], int] | None = None,
    ) -> GPULease | None:
        if gpus_needed <= 0:
            raise ValueError("GPUAllocator.acquire requires gpus_needed >= 1; use CPU mode when gpus_per_arm == 0")

        eff_mode = (mode or "").strip().lower().replace("-", "_")
        if not eff_mode:
            eff_mode = "shared_self" if allow_shared_if_plenty is True else "exclusive"
        if eff_mode not in ("exclusive", "shared_self"):
            raise ValueError(f"Unsupported lease mode: {mode!r} (expected 'exclusive' or 'shared_self')")

        target_hosts = list(hosts) if hosts else discover_allowed_hosts()
        for h in target_hosts:
            assert_host_allowed(h)

        gpus = _probe_fn(target_hosts) if _probe_fn else probe_cluster(target_hosts, self_user=self_user)
        by_host: dict[str, list[GPUStatus]] = {}
        probed_hosts: set[str] = set()
        for g in gpus:
            if not is_host_allowed(g.host) or not is_gpu_model_allowed(g.name):
                continue
            probed_hosts.add(g.host)
            by_host.setdefault(g.host, []).append(g)

        extra_cluster_free = (
            _external_free_fn(probed_hosts)
            if _external_free_fn
            else _read_cluster_free_from_drover_db(probed_hosts, self.drover_db_path)
        )

        with self._lock:
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                lease_map = self._active_lease_map(con)
                leased_keys = set(lease_map.keys())

                # Compute total cluster physically free GPUs BEFORE this allocation
                probed_free = sum(
                    1
                    for h, cards in by_host.items()
                    for c in cards
                    if c.is_physically_free and (h, c.index) not in leased_keys
                )
                # Subtract leases on non-probed hosts so we never overcount cluster headroom
                unprobed_leased = sum(
                    1 for (lh, _) in leased_keys if lh.lower() not in {p.lower() for p in probed_hosts}
                )
                cluster_free_before = max(0, probed_free + max(0, extra_cluster_free - unprobed_leased))

                best_host: str | None = None
                best_cards: list[GPUStatus] = []
                best_sort_key: tuple | None = None
                blocked_by_reserve = False

                for host, cards in by_host.items():
                    eligible: list[tuple[GPUStatus, bool]] = []  # (card, is_newly_claiming_empty)
                    for c in cards:
                        # Hard guard 1: NEVER touch any GPU with external/other-user processes
                        if c.has_external_process:
                            continue
                        existing_leases = lease_map.get((host, c.index), [])
                        if eff_mode == "exclusive":
                            if existing_leases:
                                continue
                            if not c.is_physically_free:
                                continue
                            if c.free_mb < min_free_vram_mb:
                                continue
                            eligible.append((c, True))
                        else:
                            # shared_self mode: allow sharing ONLY with self_user & non-exclusive leases
                            if any(ls["lease_mode"] == "exclusive" for ls in existing_leases):
                                continue
                            # Enforce the strictest card-level concurrency cap across existing leases and caller
                            existing_caps = [
                                int(ls.get("max_self_procs") or 0)
                                for ls in existing_leases
                                if int(ls.get("max_self_procs") or 0) > 0
                            ]
                            caller_cap = int(max_self_procs_per_gpu) if int(max_self_procs_per_gpu) > 0 else 0
                            all_caps = existing_caps + ([caller_cap] if caller_cap > 0 else [])
                            eff_cap = min(all_caps) if all_caps else 0
                            if eff_cap > 0:
                                eff_procs = max(int(c.self_pids), len(existing_leases))
                                if eff_procs >= eff_cap:
                                    continue
                            if c.free_mb < (min_free_vram_mb + safety_vram_margin_mb):
                                continue
                            leased_vram_sum = sum(ls["reserved_vram_mb"] for ls in existing_leases)
                            if (leased_vram_sum + min_free_vram_mb) > (c.total_mb - safety_vram_margin_mb):
                                continue
                            is_reusing_self = (c.self_pids > 0) or bool(existing_leases)
                            newly_empty = (not is_reusing_self) and c.is_physically_free
                            eligible.append((c, newly_empty))

                    if len(eligible) < gpus_needed:
                        continue

                    if eff_mode == "shared_self":
                        # Pack onto already-self-occupied cards FIRST (0 empty-card cost!);
                        # when claiming a brand-new card for multi-process work, prefer large VRAM if requested.
                        eligible.sort(
                            key=lambda item: (
                                item[1],  # False (reuse self card) before True (new empty card)
                                -item[0].vram_tier_rank if (prefer_large_vram or min_free_vram_mb >= 24000) else item[0].vram_tier_rank,
                                -item[0].free_mb,
                                item[0].util_pct,
                                item[0].index,
                            )
                        )
                    else:
                        # Exclusive: smallest VRAM tier that satisfies min_free_vram_mb first
                        eligible.sort(
                            key=lambda item: (
                                -item[0].vram_tier_rank if prefer_large_vram else item[0].vram_tier_rank,
                                -item[0].free_mb,
                                item[0].util_pct,
                                item[0].index,
                            )
                        )

                    picked_pairs = eligible[:gpus_needed]
                    newly_claimed_empty = sum(1 for _, is_new in picked_pairs if is_new)
                    if newly_claimed_empty > 0 and (cluster_free_before - newly_claimed_empty) < max(0, reserve_free_gpus):
                        blocked_by_reserve = True
                        continue

                    picked = [c for c, _ in picked_pairs]
                    max_tier = max(c.vram_tier_rank for c in picked)
                    min_free = min(c.free_mb for c in picked)
                    # Lower sort key is better
                    cand_key = (
                        newly_claimed_empty if eff_mode == "shared_self" else 0,
                        -max_tier if prefer_large_vram else max_tier,
                        -min_free,
                        host,
                    )
                    if best_sort_key is None or cand_key < best_sort_key:
                        best_sort_key = cand_key
                        best_host = host
                        best_cards = picked

                if not best_host or not best_cards:
                    con.execute("ROLLBACK")
                    self.last_acquire_diag = {
                        "ok": False,
                        "mode": eff_mode,
                        "cluster_free_gpus": cluster_free_before,
                        "reserve_free_gpus": reserve_free_gpus,
                        "blocked_by_reserve": blocked_by_reserve,
                        "fallback_hint": "colab_or_queue",
                        "reason": (
                            f"cluster_free_gpus={cluster_free_before} <= reserve_free_gpus={reserve_free_gpus}; "
                            "leaving empty GPUs for teammates — fall back to Colab or queue"
                            if blocked_by_reserve
                            else f"no eligible non-H GPU available (mode={eff_mode}, min_vram={min_free_vram_mb}MB, cluster_free={cluster_free_before})"
                        ),
                    }
                    return None

                # Second-chance live check immediately before committing lease
                recheck_list = (
                    _recheck_fn(best_host)
                    if _recheck_fn
                    else probe_host_gpus(best_host, self_user=self_user)
                )
                recheck = {c.index: c for c in recheck_list}
                for c in best_cards:
                    cur = recheck.get(c.index)
                    if not cur or not is_gpu_model_allowed(cur.name) or cur.has_external_process:
                        con.execute("ROLLBACK")
                        self.last_acquire_diag = {
                            "ok": False,
                            "reason": f"recheck_failed: external process or invalid state on {best_host}:{c.index}",
                            "fallback_hint": "colab_or_queue",
                        }
                        return None
                    if eff_mode == "exclusive" and (not cur.is_physically_free or cur.free_mb < min_free_vram_mb):
                        con.execute("ROLLBACK")
                        self.last_acquire_diag = {
                            "ok": False,
                            "reason": f"recheck_failed: {best_host}:{c.index} no longer physically free",
                            "fallback_hint": "colab_or_queue",
                        }
                        return None
                    if eff_mode == "shared_self":
                        card_leases = lease_map.get((best_host, c.index), [])
                        existing_caps = [
                            int(ls.get("max_self_procs") or 0)
                            for ls in card_leases
                            if int(ls.get("max_self_procs") or 0) > 0
                        ]
                        caller_cap = int(max_self_procs_per_gpu) if int(max_self_procs_per_gpu) > 0 else 0
                        all_caps = existing_caps + ([caller_cap] if caller_cap > 0 else [])
                        eff_cap = min(all_caps) if all_caps else 0
                        eff_procs_now = max(int(cur.self_pids), len(card_leases))
                        if eff_cap > 0 and eff_procs_now >= eff_cap:
                            con.execute("ROLLBACK")
                            self.last_acquire_diag = {
                                "ok": False,
                                "reason": f"recheck_failed: {best_host}:{c.index} eff_procs={eff_procs_now} (self_pids={cur.self_pids}, leases={len(card_leases)}) >= card_cap={eff_cap}",
                                "fallback_hint": "colab_or_queue",
                            }
                            return None
                    if eff_mode == "shared_self" and cur.free_mb < (min_free_vram_mb + safety_vram_margin_mb):
                        con.execute("ROLLBACK")
                        self.last_acquire_diag = {
                            "ok": False,
                            "reason": f"recheck_failed: {best_host}:{c.index} VRAM dropped below safety margin",
                            "fallback_hint": "colab_or_queue",
                        }
                        return None

                now = time.time()
                lease_id = f"lease-{arm_id}-{uuid.uuid4().hex[:8]}"
                stored_max_procs = int(max_self_procs_per_gpu) if int(max_self_procs_per_gpu) > 0 else 0
                for c in best_cards:
                    con.execute(
                        "INSERT INTO gpu_leases "
                        "(lease_id, host, gpu_index, campaign_id, arm_id, status, lease_mode, reserved_vram_mb, max_self_procs, acquired_at, expires_at) "
                        "VALUES (?,?,?,?,?,'active',?,?,?,?,?)",
                        (
                            f"{lease_id}-g{c.index}",
                            best_host,
                            c.index,
                            campaign_id,
                            arm_id,
                            eff_mode,
                            int(min_free_vram_mb),
                            stored_max_procs,
                            now,
                            now + ttl_sec,
                        ),
                    )
                con.execute("COMMIT")
                self.last_acquire_diag = {
                    "ok": True,
                    "mode": eff_mode,
                    "cluster_free_gpus_before": cluster_free_before,
                    "reserve_free_gpus": reserve_free_gpus,
                    "host": best_host,
                    "gpu_indices": [c.index for c in best_cards],
                }
                return GPULease(
                    lease_id=lease_id,
                    host=best_host,
                    gpu_indices=[c.index for c in best_cards],
                    campaign_id=campaign_id,
                    arm_id=arm_id,
                    lease_mode=eff_mode,
                    reserved_vram_mb=int(min_free_vram_mb),
                )
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                con.close()

    def set_remote_pid(self, arm_id: str, remote_pid: int) -> None:
        with self._lock:
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    "UPDATE gpu_leases SET remote_pid=? WHERE arm_id=? AND status='active'",
                    (remote_pid, arm_id),
                )
                con.execute("COMMIT")
            finally:
                con.close()

    def release(self, arm_id: str, status: str = "released") -> None:
        with self._lock:
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    "UPDATE gpu_leases SET status=? WHERE arm_id=? AND status='active'",
                    (status, arm_id),
                )
                con.execute("COMMIT")
            finally:
                con.close()

    def release_campaign(self, campaign_id: str, status: str = "terminated") -> list[dict]:
        """Release all active leases for a campaign and return their records (with host/remote_pid)."""
        with self._lock:
            con = self._con()
            try:
                con.row_factory = sqlite3.Row
                con.execute("BEGIN IMMEDIATE")
                rows = [
                    dict(r)
                    for r in con.execute(
                        "SELECT * FROM gpu_leases WHERE campaign_id=? AND status='active'",
                        (campaign_id,),
                    ).fetchall()
                ]
                con.execute(
                    "UPDATE gpu_leases SET status=? WHERE campaign_id=? AND status='active'",
                    (status, campaign_id),
                )
                con.execute("COMMIT")
                return rows
            finally:
                con.close()

    def active_leases(self, campaign_id: str = "") -> list[dict]:
        with self._lock:
            con = self._con()
            try:
                con.row_factory = sqlite3.Row
                con.execute("BEGIN IMMEDIATE")
                self._active_leased_set(con)
                if campaign_id:
                    rows = con.execute(
                        "SELECT * FROM gpu_leases WHERE status='active' AND campaign_id=? ORDER BY acquired_at DESC",
                        (campaign_id,),
                    ).fetchall()
                else:
                    rows = con.execute(
                        "SELECT * FROM gpu_leases WHERE status='active' ORDER BY acquired_at DESC"
                    ).fetchall()
                con.execute("COMMIT")
                return [dict(r) for r in rows]
            finally:
                con.close()

    def reap_dead_leases(
        self,
        *,
        check_ssh_pids: bool = True,
        timeout_sec: int = 8,
        orphan_no_pid_sec: int = 1800,
    ) -> dict[str, Any]:
        """Expire TTL-elapsed leases, auto-reap orphan remote_pid=0 leases older than orphan_no_pid_sec, and release dead-PID leases."""
        now = time.time()
        expired_count = 0
        orphan_no_pid_reaped = 0
        dead_reaped: list[dict[str, Any]] = []
        missing_pid: list[dict[str, Any]] = []
        alive_verified: list[dict[str, Any]] = []

        with self._lock:
            con = self._con()
            try:
                con.row_factory = sqlite3.Row
                con.execute("BEGIN IMMEDIATE")
                cur = con.execute("UPDATE gpu_leases SET status='expired' WHERE status='active' AND expires_at < ?", (now,))
                expired_count = int(cur.rowcount or 0)
                if orphan_no_pid_sec > 0:
                    cur_np = con.execute(
                        "UPDATE gpu_leases SET status='expired_no_pid' "
                        "WHERE status='active' AND (remote_pid IS NULL OR remote_pid <= 0) AND (? - acquired_at) >= ?",
                        (now, float(orphan_no_pid_sec)),
                    )
                    orphan_no_pid_reaped = int(cur_np.rowcount or 0)
                active_rows = [
                    dict(r)
                    for r in con.execute("SELECT * FROM gpu_leases WHERE status='active' ORDER BY host, gpu_index").fetchall()
                ]
                con.execute("COMMIT")
            finally:
                con.close()

        # Group PIDs by host for batch SSH liveness check
        by_host: dict[str, list[dict[str, Any]]] = {}
        for row in active_rows:
            pid = int(row.get("remote_pid") or 0)
            if pid <= 0:
                missing_pid.append(
                    {
                        "lease_id": row["lease_id"],
                        "host": row["host"],
                        "gpu_index": row["gpu_index"],
                        "campaign_id": row["campaign_id"],
                        "arm_id": row["arm_id"],
                        "age_min": round((now - float(row["acquired_at"])) / 60.0, 1),
                    }
                )
            else:
                by_host.setdefault(str(row["host"]), []).append(row)

        if check_ssh_pids and by_host:
            dead_ids: list[str] = []
            for host, rows in by_host.items():
                pids = sorted({int(r["remote_pid"]) for r in rows})
                check_cmd = " ".join(f"(kill -0 {p} 2>/dev/null && echo ALIVE:{p} || echo DEAD:{p});" for p in pids)
                try:
                    proc = subprocess.run(
                        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout_sec}", host, check_cmd],
                        text=True,
                        capture_output=True,
                        timeout=timeout_sec + 4,
                    )
                    if proc.returncode == 0:
                        dead_pids = set()
                        alive_pids = set()
                        for ln in proc.stdout.splitlines():
                            s = ln.strip()
                            if s.startswith("DEAD:"):
                                dead_pids.add(int(s.split(":", 1)[1]))
                            elif s.startswith("ALIVE:"):
                                alive_pids.add(int(s.split(":", 1)[1]))
                        for r in rows:
                            pid = int(r["remote_pid"])
                            if pid in dead_pids:
                                dead_ids.append(str(r["lease_id"]))
                                dead_reaped.append(
                                    {
                                        "lease_id": r["lease_id"],
                                        "host": host,
                                        "gpu_index": r["gpu_index"],
                                        "campaign_id": r["campaign_id"],
                                        "arm_id": r["arm_id"],
                                        "remote_pid": pid,
                                    }
                                )
                            elif pid in alive_pids:
                                alive_verified.append(
                                    {
                                        "lease_id": r["lease_id"],
                                        "host": host,
                                        "gpu_index": r["gpu_index"],
                                        "arm_id": r["arm_id"],
                                        "remote_pid": pid,
                                    }
                                )
                except Exception:
                    continue

            if dead_ids:
                with self._lock:
                    con = self._con()
                    try:
                        con.execute("BEGIN IMMEDIATE")
                        con.executemany(
                            "UPDATE gpu_leases SET status='reaped_dead_pid' WHERE lease_id=? AND status='active'",
                            [(lid,) for lid in dead_ids],
                        )
                        con.execute("COMMIT")
                    finally:
                        con.close()

        return {
            "ok": True,
            "expired_reaped": expired_count,
            "orphan_no_pid_reaped": orphan_no_pid_reaped,
            "dead_pid_reaped_count": len(dead_reaped),
            "dead_pid_reaped": dead_reaped,
            "alive_verified_count": len(alive_verified),
            "missing_remote_pid_count": len(missing_pid),
            "missing_remote_pid": missing_pid,
        }


def _read_tail(path: Path, max_lines: int = 80) -> str:
    if not path.exists():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


def _kill_local_pgroup(proc: subprocess.Popen) -> None:
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            pass
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_local_arm(
    command: str,
    cwd: str,
    log_path: str,
    *,
    metrics_json_path: str = "",
    progress_jsonl_path: str = "",
    curve_check_fn: Callable[..., str | None] | None = None,
    extra_env: dict[str, str] | None = None,
    timeout_sec: int = 7200,
    early_stop_patterns: list[str] | None = None,
    poll_sec: int = 2,
    cuda_visible_devices: str = "",
) -> dict:
    """Execute a CPU-only (or locally scoped) arm in an isolated process group with early-stop, curve pruning, and timeout cleanup."""
    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    if metrics_json_path:
        mp = Path(metrics_json_path)
        mp.parent.mkdir(parents=True, exist_ok=True)
        if mp.exists():
            mp.unlink()
    prog_file = Path(progress_jsonl_path) if progress_jsonl_path else None
    if prog_file:
        prog_file.parent.mkdir(parents=True, exist_ok=True)
        if prog_file.exists():
            prog_file.unlink()

    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = cuda_visible_devices
    if metrics_json_path:
        env["RSI_METRICS_JSON"] = str(metrics_json_path)
    if progress_jsonl_path:
        env["RSI_PROGRESS_JSONL"] = str(progress_jsonl_path)
    if extra_env:
        env.update({str(k): str(v) for k, v in extra_env.items()})

    patterns = [re.compile(pat, re.I) for pat in (early_stop_patterns or [])]
    started = time.time()

    with log_file.open("w", encoding="utf-8") as lf:
        proc = subprocess.Popen(
            ["bash", "-lc", command],
            cwd=cwd,
            env=env,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            while True:
                rc = proc.poll()
                tail = _read_tail(log_file, max_lines=60)
                prog_text = prog_file.read_text(encoding="utf-8", errors="ignore") if (prog_file and prog_file.is_file()) else ""
                if rc is not None:
                    if curve_check_fn is not None:
                        try:
                            curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                        except Exception:
                            pass
                    metrics_text = ""
                    if metrics_json_path and Path(metrics_json_path).is_file():
                        metrics_text = Path(metrics_json_path).read_text(encoding="utf-8", errors="ignore")
                    return {
                        "status": "done" if rc == 0 else "failed",
                        "reason": f"exit_code={rc}",
                        "log_tail": tail,
                        "metrics_json_text": metrics_text,
                        "elapsed_sec": int(time.time() - started),
                    }
                for rx in patterns:
                    if rx.search(tail):
                        _kill_local_pgroup(proc)
                        return {
                            "status": "failed",
                            "reason": f"early_stop:{rx.pattern}",
                            "log_tail": tail,
                            "metrics_json_text": "",
                            "elapsed_sec": int(time.time() - started),
                        }
                if curve_check_fn is not None:
                    prune_reason = curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                    if prune_reason:
                        _kill_local_pgroup(proc)
                        return {
                            "status": "failed",
                            "reason": prune_reason,
                            "log_tail": tail,
                            "metrics_json_text": "",
                            "elapsed_sec": int(time.time() - started),
                        }
                if time.time() - started > timeout_sec:
                    _kill_local_pgroup(proc)
                    return {
                        "status": "failed",
                        "reason": f"timeout>{timeout_sec}s",
                        "log_tail": tail,
                        "metrics_json_text": "",
                        "elapsed_sec": int(time.time() - started),
                    }
                time.sleep(min(poll_sec, 0.25) if timeout_sec < 60 else poll_sec)
        except KeyboardInterrupt:
            _kill_local_pgroup(proc)
            raise


def run_remote_arm(
    lease: GPULease,
    command: str,
    remote_log: str,
    *,
    remote_metrics_json: str = "",
    remote_progress_jsonl: str = "",
    curve_check_fn: Callable[..., str | None] | None = None,
    extra_env: dict[str, str] | None = None,
    timeout_sec: int = 7200,
    early_stop_patterns: list[str] | None = None,
    poll_sec: int = 15,
    allocator: GPUAllocator | None = None,
) -> dict:
    """Launch command on leased host (GPU or CPU-only when gpu_indices is empty), watch log/curve, collect metrics.json."""
    assert_host_allowed(lease.host)
    cuda_vis = ",".join(str(i) for i in lease.gpu_indices)
    pid_file = f"{remote_log}.pid"
    rc_file = f"{remote_log}.rc"
    log_dir = os.path.dirname(remote_log) or "/tmp"
    metrics_export = f"export RSI_METRICS_JSON={shlex.quote(remote_metrics_json)}; " if remote_metrics_json else ""
    prog_export = f"export RSI_PROGRESS_JSONL={shlex.quote(remote_progress_jsonl)}; " if remote_progress_jsonl else ""
    extra_exports = "".join(
        f"export {k}={shlex.quote(str(v))}; "
        for k, v in (extra_env or {}).items()
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(k))
    )
    rm_metrics = f"rm -f {shlex.quote(remote_metrics_json)}; " if remote_metrics_json else ""
    rm_prog = f"rm -f {shlex.quote(remote_progress_jsonl)}; " if remote_progress_jsonl else ""

    inner = f"export CUDA_VISIBLE_DEVICES={shlex.quote(cuda_vis)}; {metrics_export}{prog_export}{extra_exports}({command}) > {shlex.quote(remote_log)} 2>&1; echo $? > {shlex.quote(rc_file)}"
    launch_script = (
        f"mkdir -p {shlex.quote(log_dir)} && "
        f"{rm_metrics}{rm_prog}rm -f {shlex.quote(rc_file)} {shlex.quote(pid_file)} && "
        f"nohup bash -lc {shlex.quote(inner)} "
        f">/dev/null 2>&1 & echo $! > {shlex.quote(pid_file)} && cat {shlex.quote(pid_file)}"
    )
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", lease.host, launch_script], capture_output=True, text=True, timeout=20)
    if p.returncode != 0:
        return {"status": "failed", "reason": f"ssh launch failed: {p.stderr.strip()}", "log_tail": "", "metrics_json_text": ""}
    remote_pid = p.stdout.strip().splitlines()[-1].strip() if p.stdout.strip() else ""
    if allocator is not None and remote_pid.isdigit():
        allocator.set_remote_pid(lease.arm_id, int(remote_pid))

    patterns = [re.compile(pat, re.I) for pat in (early_stop_patterns or [])]
    started = time.time()

    try:
        while True:
            time.sleep(poll_sec)
            prog_cmd = f"echo '---PROG---'; tail -n 120 {shlex.quote(remote_progress_jsonl)} 2>/dev/null || true" if remote_progress_jsonl else ""
            check_cmd = (
                f"if [ -f {shlex.quote(rc_file)} ]; then echo DONE:$(cat {shlex.quote(rc_file)}); "
                f"elif [ -n {shlex.quote(remote_pid)} ] && kill -0 {shlex.quote(remote_pid)} 2>/dev/null; then echo RUNNING; "
                f"else echo GONE; fi; echo '---TAIL---'; tail -n 60 {shlex.quote(remote_log)} 2>/dev/null || true; {prog_cmd}"
            )
            cp = subprocess.run(["ssh", "-o", "BatchMode=yes", lease.host, check_cmd], capture_output=True, text=True, timeout=20)
            out_s = cp.stdout or ""
            prog_text = ""
            if "---PROG---" in out_s:
                out_s, prog_text = out_s.split("---PROG---", 1)
            parts = out_s.split("---TAIL---", 1)
            state_line = parts[0].strip()
            tail = parts[1].strip() if len(parts) > 1 else ""

            if state_line.startswith("DONE:"):
                if curve_check_fn is not None:
                    try:
                        curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                    except Exception:
                        pass
                rc = int(state_line.split(":", 1)[1].strip() or "1")
                status = "done" if rc == 0 else "failed"
                metrics_text = ""
                if remote_metrics_json:
                    mp = subprocess.run(
                        ["ssh", "-o", "BatchMode=yes", lease.host, f"cat {shlex.quote(remote_metrics_json)} 2>/dev/null || true"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    if mp.returncode == 0:
                        metrics_text = mp.stdout.strip()
                return {
                    "status": status,
                    "reason": f"exit_code={rc}",
                    "log_tail": tail,
                    "metrics_json_text": metrics_text,
                    "elapsed_sec": int(time.time() - started),
                }

            for rx in patterns:
                if rx.search(tail):
                    _kill_remote_tree(lease.host, remote_pid)
                    return {
                        "status": "failed",
                        "reason": f"early_stop:{rx.pattern}",
                        "log_tail": tail,
                        "metrics_json_text": "",
                        "elapsed_sec": int(time.time() - started),
                    }

            if curve_check_fn is not None:
                prune_reason = curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                if prune_reason:
                    _kill_remote_tree(lease.host, remote_pid)
                    return {
                        "status": "failed",
                        "reason": prune_reason,
                        "log_tail": tail,
                        "metrics_json_text": "",
                        "elapsed_sec": int(time.time() - started),
                    }

            if time.time() - started > timeout_sec:
                _kill_remote_tree(lease.host, remote_pid)
                return {
                    "status": "failed",
                    "reason": f"timeout>{timeout_sec}s",
                    "log_tail": tail,
                    "metrics_json_text": "",
                    "elapsed_sec": int(time.time() - started),
                }

            if state_line == "GONE":
                return {
                    "status": "failed",
                    "reason": "remote process exited without rc",
                    "log_tail": tail,
                    "metrics_json_text": "",
                    "elapsed_sec": int(time.time() - started),
                }
    except KeyboardInterrupt:
        _kill_remote_tree(lease.host, remote_pid)
        raise


def watch_adopted_arm(
    *,
    host: str,
    pid: int,
    log_path: str,
    metrics_json_path: str,
    progress_jsonl_path: str = "",
    curve_check_fn: Callable[..., str | None] | None = None,
    early_stop_patterns: list[str] | None = None,
    timeout_sec: int = 7200,
    poll_sec: int = 5,
    allow_kill: bool = False,
) -> dict:
    """Attach to an ALREADY-RUNNING local or remote external process (e.g. nohup) without spawning a duplicate."""
    is_local = host.strip().lower() in ("", "local", "localhost", "local-cpu")
    if not is_local:
        assert_host_allowed(host)

    patterns = [re.compile(pat, re.I) for pat in (early_stop_patterns or [])]
    started = time.time()

    def _is_local_alive(p: int) -> bool:
        try:
            os.kill(p, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        stat_p = Path(f"/proc/{p}/stat")
        if stat_p.is_file():
            try:
                parts = stat_p.read_text(encoding="utf-8", errors="ignore").rsplit(")", 1)
                if len(parts) == 2 and parts[1].strip().startswith("Z"):
                    return False
            except Exception:
                pass
        return True

    while True:
        if is_local:
            alive = _is_local_alive(pid) if pid > 0 else False
            tail = _read_tail(Path(log_path), max_lines=60) if log_path else ""
            prog_text = Path(progress_jsonl_path).read_text(encoding="utf-8", errors="ignore") if (progress_jsonl_path and Path(progress_jsonl_path).is_file()) else ""
            metrics_text = Path(metrics_json_path).read_text(encoding="utf-8", errors="ignore") if (metrics_json_path and Path(metrics_json_path).is_file()) else ""
        else:
            prog_cmd = f"echo '---PROG---'; tail -n 120 {shlex.quote(progress_jsonl_path)} 2>/dev/null || true" if progress_jsonl_path else ""
            check_cmd = (
                f"if kill -0 {pid} 2>/dev/null; then echo RUNNING; else echo DONE; fi; "
                f"echo '---TAIL---'; tail -n 60 {shlex.quote(log_path)} 2>/dev/null || true; {prog_cmd}"
            )
            cp = subprocess.run(["ssh", "-o", "BatchMode=yes", host, check_cmd], capture_output=True, text=True, timeout=20)
            out_s = cp.stdout or ""
            prog_text = ""
            if "---PROG---" in out_s:
                out_s, prog_text = out_s.split("---PROG---", 1)
            parts = out_s.split("---TAIL---", 1)
            alive = parts[0].strip() == "RUNNING"
            tail = parts[1].strip() if len(parts) > 1 else ""
            metrics_text = ""
            if not alive and metrics_json_path:
                mp = subprocess.run(
                    ["ssh", "-o", "BatchMode=yes", host, f"cat {shlex.quote(metrics_json_path)} 2>/dev/null || true"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if mp.returncode == 0:
                    metrics_text = mp.stdout.strip()

        if not alive:
            if curve_check_fn is not None:
                try:
                    curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                except Exception:
                    pass
            has_metrics = bool(metrics_text.strip())
            return {
                "status": "done" if has_metrics else "failed",
                "reason": "adopted_completed" if has_metrics else "adopted_exited_without_metrics",
                "log_tail": tail,
                "metrics_json_text": metrics_text,
                "elapsed_sec": int(time.time() - started),
            }

        if allow_kill:
            for rx in patterns:
                if rx.search(tail):
                    if is_local:
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except Exception:
                            pass
                    else:
                        _kill_remote_tree(host, str(pid))
                    return {"status": "failed", "reason": f"early_stop:{rx.pattern}", "log_tail": tail, "metrics_json_text": "", "elapsed_sec": int(time.time() - started)}

            if curve_check_fn is not None:
                prune_reason = curve_check_fn(progress_jsonl_text=prog_text, log_tail=tail)
                if prune_reason:
                    if is_local:
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except Exception:
                            pass
                    else:
                        _kill_remote_tree(host, str(pid))
                    return {"status": "failed", "reason": prune_reason, "log_tail": tail, "metrics_json_text": "", "elapsed_sec": int(time.time() - started)}

        if time.time() - started > timeout_sec:
            return {
                "status": "running",
                "reason": f"watch_timeout>{timeout_sec}s (process left untouched)",
                "log_tail": tail,
                "metrics_json_text": "",
                "elapsed_sec": int(time.time() - started),
            }

        time.sleep(min(poll_sec, 0.25) if timeout_sec < 60 else poll_sec)


def _kill_remote_tree(host: str, pid: str, *, self_user: str = DEFAULT_SELF_USER) -> None:
    """Gracefully terminate ONLY processes owned by self_user rooted at pid."""
    if not pid or not pid.isdigit():
        return
    user_q = shlex.quote(self_user)
    cmd = (
        f"owner=$(ps -o user= -p {pid} 2>/dev/null | tr -d ' '); "
        f"if [ \"$owner\" = {user_q} ]; then "
        f"  pkill -TERM -u {user_q} -P {pid} 2>/dev/null || true; kill -TERM {pid} 2>/dev/null || true; "
        f"  sleep 2; pkill -KILL -u {user_q} -P {pid} 2>/dev/null || true; kill -KILL {pid} 2>/dev/null || true; "
        f"fi"
    )
    subprocess.run(["ssh", "-o", "BatchMode=yes", host, cmd], capture_output=True, timeout=15)
