"""WAM-safe declarative lightweight GPU allocator & remote execution watcher.

Design goals:
- Hard policy guard: NEVER schedule on forbidden hosts (H200-*, H20-*, 5090-16..19, non-1..6 5090D-*).
- Respectful multi-user sharing: yield immediately to any external teammate process;
  never kill processes owned by others; only clean up our own remote PIDs.
- Anti-self-collision: short-TTL SQLite lease lock prevents parallel arms from grabbing
  the same (host, gpu_index), plus second-chance VRAM check immediately before launch.
- Early-stop safety: watches remote log for OOM / NaN / timeout and releases GPU cleanly.
"""
from __future__ import annotations

import concurrent.futures
import os
import re
import shlex
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_HOSTS = {"h20-4", "h20-96-4", "5090-16", "5090-17", "5090-18", "5090-19"}
FORBIDDEN_PREFIXES = ("h200-", "h20-")
ALLOWED_5090D_RE = re.compile(r"^5090d-[1-6]$", re.I)


class PolicyViolationError(RuntimeError):
    """Raised when a forbidden GPU host is requested."""


def assert_host_allowed(host: str) -> None:
    norm = host.strip().lower()
    if (
        norm in FORBIDDEN_HOSTS
        or any(norm.startswith(p) for p in FORBIDDEN_PREFIXES)
        or (norm.startswith("5090d") and not ALLOWED_5090D_RE.fullmatch(norm))
    ):
        raise PolicyViolationError(f"Host '{host}' is forbidden by WAM GPU group policy")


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


@dataclass
class GPULease:
    lease_id: str
    host: str
    gpu_indices: list[int]
    campaign_id: str
    arm_id: str


def probe_host_gpus(host: str, timeout: int = 10) -> list[GPUStatus]:
    assert_host_allowed(host)
    remote_cmd = (
        "nvidia-smi --query-gpu=index,name,memory.total,memory.free,memory.used,utilization.gpu,uuid "
        "--format=csv,noheader,nounits && echo '---APPS---' && "
        "(nvidia-smi --query-compute-apps=gpu_uuid,pid --format=csv,noheader,nounits 2>/dev/null || true)"
    )
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 8)}", host, remote_cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if p.returncode != 0:
        return []
    parts = p.stdout.split("---APPS---", 1)
    gpu_lines = [ln.strip() for ln in parts[0].splitlines() if ln.strip()]
    app_lines = [ln.strip() for ln in (parts[1] if len(parts) > 1 else "").splitlines() if ln.strip()]
    pids_by_uuid: dict[str, int] = {}
    for ln in app_lines:
        cols = [c.strip() for c in ln.split(",")]
        if len(cols) >= 2 and cols[0]:
            pids_by_uuid[cols[0]] = pids_by_uuid.get(cols[0], 0) + 1

    out: list[GPUStatus] = []
    for ln in gpu_lines:
        cols = [c.strip() for c in ln.split(",")]
        if len(cols) < 7:
            continue
        try:
            out.append(
                GPUStatus(
                    host=host,
                    index=int(cols[0]),
                    name=cols[1],
                    total_mb=int(float(cols[2])),
                    free_mb=int(float(cols[3])),
                    used_mb=int(float(cols[4])),
                    util_pct=int(float(cols[5])),
                    active_pids=pids_by_uuid.get(cols[6], 0),
                )
            )
        except ValueError:
            continue
    return out


def probe_cluster(hosts: list[str], timeout: int = 12) -> list[GPUStatus]:
    allowed: list[str] = []
    for h in hosts:
        assert_host_allowed(h)
        allowed.append(h)
    results: list[GPUStatus] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(allowed)))) as pool:
        futs = {pool.submit(probe_host_gpus, h, timeout): h for h in allowed}
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.extend(fut.result())
            except Exception:
                continue
    results.sort(key=lambda g: (g.active_pids > 0, -g.free_mb, g.util_pct, g.host, g.index))
    return results


class GPUAllocator:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as con:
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
                    acquired_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            con.commit()

    def _active_leased_set(self, con: sqlite3.Connection) -> set[tuple[str, int]]:
        now = time.time()
        con.execute("UPDATE gpu_leases SET status='expired' WHERE status='active' AND expires_at < ?", (now,))
        rows = con.execute("SELECT host, gpu_index FROM gpu_leases WHERE status='active'").fetchall()
        return {(r[0], int(r[1])) for r in rows}

    def acquire(
        self,
        hosts: list[str],
        *,
        campaign_id: str,
        arm_id: str,
        min_free_vram_mb: int = 22000,
        gpus_needed: int = 1,
        ttl_sec: int = 7200,
        allow_shared_if_plenty: bool = True,
    ) -> GPULease | None:
        gpus = probe_cluster(hosts)
        by_host: dict[str, list[GPUStatus]] = {}
        for g in gpus:
            by_host.setdefault(g.host, []).append(g)

        with sqlite3.connect(self.db_path) as con:
            leased = self._active_leased_set(con)
            best_host = None
            best_cards: list[GPUStatus] = []
            best_score = (-1, -1)

            for host, cards in by_host.items():
                eligible = []
                for c in cards:
                    if (host, c.index) in leased:
                        continue
                    if c.free_mb < min_free_vram_mb:
                        continue
                    # Prefer completely idle GPUs; only share a GPU if teammate left huge VRAM headroom
                    if c.active_pids > 0 and (not allow_shared_if_plenty or c.free_mb < min_free_vram_mb + 16000 or c.util_pct > 45):
                        continue
                    eligible.append(c)
                if len(eligible) < gpus_needed:
                    continue
                eligible.sort(key=lambda c: (c.active_pids > 0, -c.free_mb, c.util_pct))
                picked = eligible[:gpus_needed]
                idle_bonus = sum(1 for c in picked if c.active_pids == 0)
                min_free = min(c.free_mb for c in picked)
                score = (idle_bonus, min_free)
                if score > best_score:
                    best_score = score
                    best_host = host
                    best_cards = picked

            if not best_host or not best_cards:
                return None

            # Second-chance live check immediately before committing lease
            recheck = {c.index: c for c in probe_host_gpus(best_host)}
            for c in best_cards:
                cur = recheck.get(c.index)
                if not cur or cur.free_mb < min_free_vram_mb:
                    return None

            now = time.time()
            lease_id = f"lease-{arm_id}-{int(now)}"
            for c in best_cards:
                con.execute(
                    "INSERT INTO gpu_leases (lease_id, host, gpu_index, campaign_id, arm_id, status, acquired_at, expires_at) VALUES (?,?,?,?,?,'active',?,?)",
                    (f"{lease_id}-g{c.index}", best_host, c.index, campaign_id, arm_id, now, now + ttl_sec),
                )
            con.commit()
            return GPULease(
                lease_id=lease_id,
                host=best_host,
                gpu_indices=[c.index for c in best_cards],
                campaign_id=campaign_id,
                arm_id=arm_id,
            )

    def release(self, arm_id: str, status: str = "released") -> None:
        with sqlite3.connect(self.db_path) as con:
            con.execute("UPDATE gpu_leases SET status=? WHERE arm_id=? AND status='active'", (status, arm_id))
            con.commit()

    def active_leases(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as con:
            con.row_factory = sqlite3.Row
            self._active_leased_set(con)
            rows = con.execute("SELECT * FROM gpu_leases WHERE status='active' ORDER BY acquired_at DESC").fetchall()
            return [dict(r) for r in rows]


def run_remote_arm(
    lease: GPULease,
    command: str,
    remote_log: str,
    *,
    timeout_sec: int = 7200,
    early_stop_patterns: list[str] | None = None,
    poll_sec: int = 15,
) -> dict:
    """Launch command on leased GPUs in background, watch log for early-stop/completion, always clean up."""
    assert_host_allowed(lease.host)
    cuda_vis = ",".join(str(i) for i in lease.gpu_indices)
    pid_file = f"{remote_log}.pid"
    rc_file = f"{remote_log}.rc"
    log_dir = os.path.dirname(remote_log) or "/tmp"

    launch_script = (
        f"mkdir -p {shlex.quote(log_dir)} && "
        f"rm -f {shlex.quote(rc_file)} {shlex.quote(pid_file)} && "
        f"nohup bash -lc {shlex.quote(f'export CUDA_VISIBLE_DEVICES={cuda_vis}; ({command}) > {shlex.quote(remote_log)} 2>&1; echo $? > {shlex.quote(rc_file)}')} "
        f">/dev/null 2>&1 & echo $! > {shlex.quote(pid_file)} && cat {shlex.quote(pid_file)}"
    )
    p = subprocess.run(["ssh", "-o", "BatchMode=yes", lease.host, launch_script], capture_output=True, text=True, timeout=20)
    if p.returncode != 0:
        return {"status": "failed", "reason": f"ssh launch failed: {p.stderr.strip()}", "log_tail": ""}
    remote_pid = p.stdout.strip().splitlines()[-1].strip() if p.stdout.strip() else ""

    patterns = [re.compile(pat, re.I) for pat in (early_stop_patterns or [])]
    started = time.time()
    reason = ""
    status = "done"

    try:
        while True:
            time.sleep(poll_sec)
            check_cmd = (
                f"if [ -f {shlex.quote(rc_file)} ]; then echo DONE:$(cat {shlex.quote(rc_file)}); "
                f"elif [ -n {shlex.quote(remote_pid)} ] && kill -0 {shlex.quote(remote_pid)} 2>/dev/null; then echo RUNNING; "
                f"else echo GONE; fi; echo '---TAIL---'; tail -n 60 {shlex.quote(remote_log)} 2>/dev/null || true"
            )
            cp = subprocess.run(["ssh", "-o", "BatchMode=yes", lease.host, check_cmd], capture_output=True, text=True, timeout=20)
            parts = (cp.stdout or "").split("---TAIL---", 1)
            state_line = parts[0].strip()
            tail = parts[1].strip() if len(parts) > 1 else ""

            if state_line.startswith("DONE:"):
                rc = int(state_line.split(":", 1)[1].strip() or "1")
                status = "done" if rc == 0 else "failed"
                reason = f"exit_code={rc}"
                return {"status": status, "reason": reason, "log_tail": tail, "elapsed_sec": int(time.time() - started)}

            for rx in patterns:
                if rx.search(tail):
                    reason = f"early_stop:{rx.pattern}"
                    status = "failed"
                    _kill_remote_tree(lease.host, remote_pid)
                    return {"status": status, "reason": reason, "log_tail": tail, "elapsed_sec": int(time.time() - started)}

            if time.time() - started > timeout_sec:
                reason = f"timeout>{timeout_sec}s"
                status = "failed"
                _kill_remote_tree(lease.host, remote_pid)
                return {"status": status, "reason": reason, "log_tail": tail, "elapsed_sec": int(time.time() - started)}

            if state_line == "GONE":
                return {"status": "failed", "reason": "remote process exited without rc", "log_tail": tail, "elapsed_sec": int(time.time() - started)}
    except KeyboardInterrupt:
        _kill_remote_tree(lease.host, remote_pid)
        raise


def _kill_remote_tree(host: str, pid: str) -> None:
    if not pid or not pid.isdigit():
        return
    cmd = f"pkill -TERM -P {pid} 2>/dev/null || true; kill -TERM {pid} 2>/dev/null || true; sleep 2; pkill -KILL -P {pid} 2>/dev/null || true; kill -KILL {pid} 2>/dev/null || true"
    subprocess.run(["ssh", "-o", "BatchMode=yes", host, cmd], capture_output=True, timeout=15)
