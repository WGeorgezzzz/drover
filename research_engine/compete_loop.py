"""Deterministic Competition Score-Boosting Loop v2 (自动打比赛提分闭环后端 v2).

Clear separation from academic research (`research-loop`):
1. Locks official evaluation script/protocol via local + remote SSH SHA-256 (`frozen_eval_hash`) — fail-closed.
2. Locks competition problem & official metric (`allow_problem_pivot = False`, `allow_paper_writing = False`),
   while enforcing first-principles official interface audit (`audit-spec`) and multi-route orthogonal racing
   (`route`, `race`, `rethink` with Opus 5.5 CC auto-fallback).
3. Enforces a 3-stage evaluation funnel (`probe` -> `full` -> `official_e2e`), dual-metric tracking
   (primary + secondary/anti-cheat physical metric), structured per-subtask bottleneck aggregation,
   and per-route + global plateau detection.
4. Provides an automated remote job health watchdog (`watchdog`) that reaps dead-PID orphan leases,
   detects RTX/process deadlocks (`log_age > max_stale_sec` or `0.0 sim_fps`), stops runaway consecutive-zero
   evaluations, and prevents single-GPU overloading.
5. Packs verified reproducible submission archives (`pack`) with official E2E & visual-check provenance,
   and sends silent-by-default Feishu milestone alerts via `feishu_router`.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None

from .config import hash_paths
from .feishu_router import send_human_brief
from .gpu_allocator import GPUAllocator, is_host_allowed
from .lifecycle import DEFAULT_STATE_DB
from .thinker import extract_json_block, parse_model_spec, run_thinker

BJ_TZ = timezone(timedelta(hours=8))
STATE_FILENAME = "compete_state.json"
LEADERBOARD_FILENAME = "leaderboard.md"
SPEC_AUDIT_JSON = "spec_audit.json"
SPEC_AUDIT_MD = "spec_audit.md"
WATCHDOG_JOBS_FILE = "watchdog_jobs.json"
WATCHDOG_HISTORY_FILE = "watchdog_history.jsonl"

VALID_STAGES = ("probe", "full", "official_e2e")
VALID_ROUTE_STATUSES = ("ACTIVE", "CHAMPION", "PROBE", "PLATEAU", "PRUNED")

# Each entry: (preferred_specs_tuple_with_fallback, lens_description)
DEFAULT_COMPETE_RETHINK_MODELS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("antigravity:claude-opus-5-5", "claude:claude-opus-5-5"),
        "跳出局部范式、基于官方合法接口提出高上限新架构与跨路线重构",
    ),
    (
        ("codex:gpt-6.2-astra",),
        "数学建模、物理/控制/算法重构与 Top 瓶颈失败桶根因突破",
    ),
    (
        ("antigravity:gemini-4-neon",),
        "感知/数据/推理漏斗优化、Test-Time Compute 与跨范式集成落地方案",
    ),
)

_REMOTE_PATH_RE = re.compile(r"^([A-Za-z0-9_.-]+):(/.*)$")


def _now_bj() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")


def _slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "").strip()).strip("_")
    return s[:48] or "submission"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _state_lock(campaign_dir: Path, timeout_sec: float = 30.0) -> Iterator[None]:
    """Cross-process exclusive file lock guarding read-modify-write on compete_state/watchdog_jobs."""
    if fcntl is None:
        yield
        return
    cdir = Path(campaign_dir).resolve()
    cdir.mkdir(parents=True, exist_ok=True)
    lock_path = cdir / ".compete.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    deadline = time.monotonic() + max(5.0, float(timeout_sec))
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out acquiring lock {lock_path}")
                time.sleep(0.1)
        yield
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def _load_state(campaign_dir: Path) -> dict[str, Any]:
    sp = campaign_dir / STATE_FILENAME
    if not sp.is_file():
        raise FileNotFoundError(f"Competition state not found: {sp} (run `compete init` first)")
    state = json.loads(sp.read_text(encoding="utf-8"))
    # Backward-compatible upgrades for v2/v3 states
    state.setdefault("routes", {})
    state.setdefault("secondary_metric", "")
    state.setdefault("primary_split", "official")
    state.setdefault("min_secondary_for_sota", None)
    state.setdefault("deadline", "")
    state.setdefault("official_interface", "")
    state.setdefault("route_stale_threshold", 2)
    state.setdefault("stale_rethink_threshold", 3)
    state.setdefault("best_secondary_score", None)
    state.setdefault("official_e2e_verified", False)
    return state


def _save_state(campaign_dir: Path, state: dict[str, Any]) -> None:
    campaign_dir.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now_bj()
    _atomic_write_text(
        campaign_dir / STATE_FILENAME,
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    )
    _render_leaderboard(campaign_dir, state)


def _hash_remote_paths(remote_specs: list[tuple[str, str]], timeout_sec: int = 12) -> dict[str, str]:
    """Compute SHA-256 of remote eval files via SSH (grouped by host, fail-closed on error)."""
    by_host: dict[str, list[str]] = {}
    for host, rpath in remote_specs:
        if not is_host_allowed(host):
            raise RuntimeError(f"Blocked forbidden host in eval_paths: {host}")
        by_host.setdefault(host, []).append(rpath)

    out: dict[str, str] = {}
    for host, paths in sorted(by_host.items()):
        cmd = "sha256sum " + " ".join(shlex.quote(p) for p in paths)
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout_sec}", host, cmd],
            capture_output=True,
            text=True,
            timeout=timeout_sec + 6,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Remote eval hash check failed on {host}: {(proc.stderr or proc.stdout).strip()[:240]}")
        for line in proc.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and len(parts[0]) == 64:
                out[f"{host}:{parts[1].strip()}"] = parts[0]
        for p in paths:
            key = f"{host}:{p}"
            if key not in out:
                raise RuntimeError(f"Missing remote SHA-256 entry for {key}")
    return out


def _compute_eval_hash(state: dict[str, Any], *, allow_remote_error: bool = False) -> str:
    """Compute combined SHA-256 over local and/or remote (`host:/abs/path`) official eval paths."""
    eval_paths = list(state.get("eval_paths") or [])
    if not eval_paths:
        return ""
    local_paths: list[str] = []
    remote_specs: list[tuple[str, str]] = []
    for item in eval_paths:
        m = _REMOTE_PATH_RE.match(item.strip())
        if m:
            remote_specs.append((m.group(1), m.group(2)))
        else:
            local_paths.append(item.strip())

    # Preserve exact v2 local-only hash compatibility when no remote paths are present
    if not remote_specs:
        repo_cwd = Path(str(state.get("repo_cwd") or ".")).resolve()
        return hash_paths(repo_cwd, local_paths)

    h = hashlib.sha256()
    if local_paths:
        repo_cwd = Path(str(state.get("repo_cwd") or ".")).resolve()
        lhash = hash_paths(repo_cwd, local_paths)
        h.update(f"local:{lhash}\n".encode("utf-8"))
    try:
        r_hashes = _hash_remote_paths(remote_specs)
    except Exception:
        if allow_remote_error:
            return "REMOTE_UNREACHABLE"
        raise
    for k in sorted(r_hashes.keys()):
        h.update(f"{k}={r_hashes[k]}\n".encode("utf-8"))
    return h.hexdigest()


def _is_better(new_val: float, ref_val: float, higher_is_better: bool) -> bool:
    return (new_val > ref_val) if higher_is_better else (new_val < ref_val)


def _signed_gain(new_val: float, ref_val: float, higher_is_better: bool) -> tuple[float, float]:
    abs_gain = (new_val - ref_val) if higher_is_better else (ref_val - new_val)
    denom = abs(ref_val) if abs(ref_val) > 1e-12 else 1.0
    rel_gain = abs_gain / denom
    return abs_gain, rel_gain


def _attempt_split(attempt: dict[str, Any], primary_split: str = "official") -> str:
    sp = str(attempt.get("eval_split") or "").strip().lower()
    return sp or primary_split.lower()


def _full_attempts(attempts: list[dict[str, Any]], primary_split: str = "official") -> list[dict[str, Any]]:
    ps = (primary_split or "official").strip().lower()
    return [
        a
        for a in attempts
        if str(a.get("stage") or "full") in ("full", "official_e2e")
        and _attempt_split(a, ps) == ps
    ]


def _stale_streak(attempts: list[dict[str, Any]], primary_split: str = "official") -> int:
    streak = 0
    for a in reversed(_full_attempts(attempts, primary_split=primary_split)):
        if a.get("is_sota"):
            break
        streak += 1
    return streak


def _route_stale_streak(
    attempts: list[dict[str, Any]],
    route: str,
    hib: bool,
    min_delta: float = 1e-6,
    primary_split: str = "official",
) -> int:
    """Count consecutive primary-split full attempts on `route` that failed to improve that route's own best."""
    rt_full = [a for a in _full_attempts(attempts, primary_split=primary_split) if (a.get("route") or "main") == route]
    if not rt_full:
        return 0
    best_so_far: float | None = None
    improved_flags: list[bool] = []
    for a in rt_full:
        sc = float(a["score"])
        if best_so_far is None:
            best_so_far = sc
            improved_flags.append(True)
        elif (sc > best_so_far + min_delta) if hib else (sc < best_so_far - min_delta):
            best_so_far = sc
            improved_flags.append(True)
        else:
            improved_flags.append(False)
    streak = 0
    for imp in reversed(improved_flags):
        if imp:
            break
        streak += 1
    return streak


def _aggregate_bottlenecks(attempts: list[dict[str, Any]], primary_split: str = "official") -> list[tuple[str, float, int]]:
    """Aggregate structured sub-stage breakdown metrics across recent primary-split full attempts (lowest pass rate first)."""
    recent = _full_attempts(attempts, primary_split=primary_split)[-12:]
    sums: dict[str, float] = {}
    cnts: dict[str, int] = {}
    for a in recent:
        bd = a.get("breakdown")
        if not isinstance(bd, dict):
            continue
        for k, v in bd.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                sums[str(k)] = sums.get(str(k), 0.0) + float(v)
                cnts[str(k)] = cnts.get(str(k), 0) + 1
    rows = [(k, sums[k] / cnts[k], cnts[k]) for k in sums if cnts[k] > 0]
    rows.sort(key=lambda x: (x[1], -x[2], x[0]))
    return rows


def _days_until_deadline(deadline_str: str) -> str:
    if not deadline_str:
        return ""
    m = re.search(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?", deadline_str)
    if not m:
        return ""
    try:
        dpart = m.group(1)
        tpart = m.group(2) or "23:59"
        dt = datetime.strptime(f"{dpart} {tpart}", "%Y-%m-%d %H:%M").replace(tzinfo=BJ_TZ)
        rem_h = (dt - datetime.now(BJ_TZ)).total_seconds() / 3600.0
        if rem_h < 0:
            return "已过 DDL"
        return f"距 DDL 约 {rem_h / 24.0:.1f} 天（{rem_h:.0f}h）"
    except Exception:
        return ""


def _render_leaderboard(campaign_dir: Path, state: dict[str, Any]) -> None:
    hib = bool(state.get("higher_is_better", True))
    metric = str(state.get("metric_name") or "score")
    sec_metric = str(state.get("secondary_metric") or "")
    primary_split = str(state.get("primary_split") or "official").strip().lower() or "official"
    attempts = list(state.get("attempts") or [])
    subs = list(state.get("submissions") or [])
    reorgs = list(state.get("solution_reorgs") or [])
    routes_reg = dict(state.get("routes") or {})
    best = state.get("best_score")
    best_sec = state.get("best_secondary_score")
    base = state.get("baseline_score")
    target = state.get("target_score")
    stale = _stale_streak(attempts, primary_split=primary_split)
    stale_thresh = int(state.get("stale_rethink_threshold", 3) or 3)
    route_stale_thresh = int(state.get("route_stale_threshold", 2) or 2)
    ddl_str = str(state.get("deadline") or "")
    ddl_rem = _days_until_deadline(ddl_str)

    lines = [
        f"# 比赛提分看板：{state.get('title', campaign_dir.name)}",
        "",
        "- **模式**：`compete v2`（锁死赛题目标与官方评测口径、严禁进论文流；**强制第一性原理协议审计 + 多路线正交并行赛马 + Fast-Probe→Full→Official-E2E 漏斗 + 停滞自动范式切换**）",
        f"- **核心指标**：`{metric}`（{'越大越好' if hib else '越小越好'}）"
        + (f" ｜ **双口径副指标**：`{sec_metric}`" if sec_metric else ""),
        f"- **官方封存基线**：`{base if base is not None else '待登记'}` ｜ **当前正式 SOTA**：`{best if best is not None else '暂无'}`"
        + (f"（副指标 `{best_sec}`）" if best_sec is not None else "")
        + (f" ｜ **目标分数线**：`{target}`" if target is not None else ""),
        f"- **官方交付接口**：`{state.get('official_interface') or '待 audit-spec 登记'}` ｜ **官方 E2E 实测通过**：`{'是' if state.get('official_e2e_verified') else '否'}`"
        + (f" ｜ **截止时间**：`{ddl_str}`（{ddl_rem}）" if ddl_str else ""),
        f"- **连续未刷新正式 SOTA**：`{stale}` 次"
        + ("（⚠️ 已触达阈值，强制执行 `compete rethink` 跳出低上限范式）" if stale >= stale_thresh else ""),
        f"- **官方评测锁（SHA-256）**：`{state.get('frozen_eval_hash') or '未配置'}`",
        f"- **最近更新**：{state.get('updated_at', _now_bj())}",
        "",
        "## 一、分技术路线战绩、状态与天花板对比（正交赛马表）",
        "",
    ]

    # Merge registered routes + observed attempt routes
    route_stats: dict[str, dict[str, Any]] = {}
    for rt_id, meta in routes_reg.items():
        if isinstance(meta, dict):
            route_stats[rt_id] = {
                "status": str(meta.get("status") or "ACTIVE"),
                "paradigm": str(meta.get("paradigm") or "-"),
                "gpu_quota": int(meta["gpu_quota"]) if meta.get("gpu_quota") is not None else 1,
                "count_full": 0,
                "count_probe": 0,
                "sota_hits": 0,
                "best": None,
                "best_sec": None,
                "last_name": "-",
                "route_stale": 0,
            }
    for a in attempts:
        rt = str(a.get("route") or "main").strip() or "main"
        info = route_stats.setdefault(
            rt,
            {
                "status": "ACTIVE",
                "paradigm": "-",
                "gpu_quota": 1,
                "count_full": 0,
                "count_probe": 0,
                "sota_hits": 0,
                "best": None,
                "best_sec": None,
                "last_name": "-",
                "route_stale": 0,
            },
        )
        stg = str(a.get("stage") or "full")
        a_split = _attempt_split(a, primary_split)
        if stg == "probe" or a_split != primary_split:
            info["count_probe"] += 1
        else:
            info["count_full"] += 1
            sc = float(a["score"])
            if info["best"] is None or _is_better(sc, float(info["best"]), hib):
                info["best"] = sc
                if a.get("secondary_score") is not None:
                    info["best_sec"] = float(a["secondary_score"])
        info["last_name"] = a.get("name") or "-"
        if a.get("is_sota"):
            info["sota_hits"] += 1

    for rt, info in route_stats.items():
        info["route_stale"] = _route_stale_streak(attempts, rt, hib, primary_split=primary_split)

    if route_stats:
        lines.append("| 技术路线 | 状态 | 范式说明 | 正式/探针次数 | 路线最高分 | 副指标 | 路线连续停滞 | GPU配额 | 最近尝试 |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---|")

        def _rt_sort_key(kv: tuple[str, dict[str, Any]]) -> tuple[int, float]:
            st_rank = {"CHAMPION": 0, "ACTIVE": 1, "PROBE": 2, "PLATEAU": 3, "PRUNED": 4}.get(kv[1]["status"], 5)
            b = kv[1]["best"]
            if b is None:
                return (st_rank, 1e9)
            return (st_rank, -float(b) if hib else float(b))

        for rt, info in sorted(route_stats.items(), key=_rt_sort_key):
            b_s = f"`{info['best']:.4f}`" if info["best"] is not None else "-"
            bs_s = f"`{info['best_sec']:.4f}`" if info["best_sec"] is not None else "-"
            warn = " ⚠️" if info["route_stale"] >= route_stale_thresh and info["status"] in ("ACTIVE", "PROBE") else ""
            lines.append(
                f"| `{rt}` | `{info['status']}` | {info['paradigm']} | {info['count_full']}/{info['count_probe']} | "
                f"{b_s} | {bs_s} | {info['route_stale']}{warn} | {info['gpu_quota']} | `{info['last_name']}` |"
            )
    else:
        lines.append("暂无路线记录。")

    # Structured Top-5 subtask bottlenecks
    b_rows = _aggregate_bottlenecks(attempts, primary_split=primary_split)
    if b_rows:
        lines.extend(["", "## 二、近期正式评测 Top-5 致命子项瓶颈（按均值从低到高）", ""])
        lines.append("| 子任务/计分点 | 近期平均通过率/值 | 样本组数 |")
        lines.append("|---|---:|---:|")
        for k, avg_v, cnt in b_rows[:8]:
            lines.append(f"| `{k}` | `{avg_v:.3f}` | {cnt} |")

    lines.extend(["", "## 三、失败样本归因桶统计", ""])
    buckets: dict[str, dict[str, Any]] = {}
    for a in attempts:
        b = str(a.get("error_bucket") or "未分类").strip() or "未分类"
        info = buckets.setdefault(b, {"count": 0, "sota_hits": 0, "best_gain": 0.0})
        info["count"] += 1
        if a.get("is_sota"):
            info["sota_hits"] += 1
        g = float(a.get("abs_gain_vs_prev_best") or 0.0)
        if g > info["best_gain"]:
            info["best_gain"] = g
    if buckets:
        lines.append("| 归因桶 | 尝试次数 | 刷新 SOTA 次数 | 单次最大净增 |")
        lines.append("|---|---:|---:|---:|")
        for b, info in sorted(buckets.items(), key=lambda kv: (-kv[1]["sota_hits"], -kv[1]["best_gain"], kv[0])):
            lines.append(f"| {b} | {info['count']} | {info['sota_hits']} | {info['best_gain']:+.4f} |")
    else:
        lines.append("暂无尝试记录。")

    lines.extend(["", "## 四、全量提分尝试记录（含探针与失败尝试，防重复踩坑）", ""])
    if attempts:
        lines.append("| # | 阶段/分布 | 路线 | 尝试名 | 主分 | 副分 | 相对基线 | SOTA | 归因桶 | 分母/覆盖 | 核心改动 |")
        lines.append("|---:|---|---|---|---:|---:|---:|:---:|---|---|---|")
        for idx, a in enumerate(attempts, 1):
            db = a.get("abs_gain_vs_baseline")
            db_s = f"{db:+.4f}" if isinstance(db, (int, float)) else "-"
            sec_v = a.get("secondary_score")
            sec_s = f"`{float(sec_v):.4f}`" if isinstance(sec_v, (int, float)) else "-"
            sota_s = "是" if a.get("is_sota") else "否"
            stg = str(a.get("stage") or "full")
            sp = _attempt_split(a, primary_split)
            stg_disp = f"`{stg}`" if sp == primary_split else f"`{stg}/{sp}`"
            lines.append(
                f"| {idx} | {stg_disp} | `{a.get('route') or 'main'}` | `{a['name']}` | `{a['score']:.4f}` | {sec_s} | {db_s} | {sota_s} | "
                f"{a.get('error_bucket') or '-'} | {a.get('denominator') or '-'} | {a.get('change') or '-'} |"
            )
    else:
        lines.append("尚无实测尝试。")

    lines.extend(["", "## 五、解法 Idea 重组织记录（跨路线新想法 / 范式切换）", ""])
    if reorgs:
        for r in reorgs[-6:]:
            lines.append(
                f"- `{r['created_at']}` 有效模型 `{r['valid_models']}/{r['total_models']}` ｜ "
                f"提出新路线 `{r['new_routes_count']}` 条 → `{r['report_path']}`"
            )
    else:
        lines.append("尚未执行解法重组织（遇停滞或结构性硬骨头桶时运行 `compete rethink`）。")

    lines.extend(["", "## 六、已打包可复现提交物", ""])
    if subs:
        for s in subs[-10:]:
            e2e_tag = "E2E已验" if s.get("official_e2e_verified") else "未E2E"
            vis_tag = "看图已验" if s.get("visual_verified") else "未看图"
            lines.append(
                f"- `{s['created_at']}` **{s['label']}**（分数 `{s['score']}`，`{e2e_tag}/{vis_tag}`）→ `{s['zip_path']}` "
                f"（SHA-256: `{s['zip_sha256'][:16]}`）"
            )
    else:
        lines.append("尚未打包提交物。")

    _atomic_write_text(campaign_dir / LEADERBOARD_FILENAME, "\n".join(lines) + "\n")


def init_competition(
    campaign_dir: Path,
    *,
    title: str,
    metric_name: str,
    higher_is_better: bool = True,
    eval_paths: list[str] | None = None,
    repo_cwd: str = ".",
    baseline_score: float | None = None,
    target_score: float | None = None,
    min_rel_gain_notify: float = 0.01,
    secondary_metric: str = "",
    primary_split: str = "official",
    min_secondary_for_sota: float | None = None,
    deadline: str = "",
    official_interface: str = "",
) -> dict[str, Any]:
    cdir = Path(campaign_dir).resolve()
    cdir.mkdir(parents=True, exist_ok=True)
    rcwd = str(Path(repo_cwd).resolve())
    epaths = [p.strip() for p in (eval_paths or []) if p.strip()]
    tmp_state = {"repo_cwd": rcwd, "eval_paths": epaths}
    frozen_hash = _compute_eval_hash(tmp_state) if epaths else ""
    state: dict[str, Any] = {
        "schema_version": 3,
        "mode": "compete",
        "allow_paper_writing": False,
        "allow_problem_pivot": False,
        "allow_solution_reorg": True,
        "stale_rethink_threshold": 3,
        "route_stale_threshold": 2,
        "title": title.strip() or cdir.name,
        "metric_name": metric_name.strip() or "score",
        "secondary_metric": secondary_metric.strip(),
        "primary_split": (primary_split or "official").strip().lower() or "official",
        "min_secondary_for_sota": float(min_secondary_for_sota) if min_secondary_for_sota is not None else None,
        "higher_is_better": bool(higher_is_better),
        "deadline": deadline.strip(),
        "official_interface": official_interface.strip(),
        "repo_cwd": rcwd,
        "eval_paths": epaths,
        "frozen_eval_hash": frozen_hash,
        "baseline_score": float(baseline_score) if baseline_score is not None else None,
        "best_score": float(baseline_score) if baseline_score is not None else None,
        "best_secondary_score": None,
        "best_attempt": "baseline" if baseline_score is not None else "",
        "target_score": float(target_score) if target_score is not None else None,
        "target_crossed": False,
        "official_e2e_verified": False,
        "min_rel_gain_notify": float(min_rel_gain_notify),
        "routes": {},
        "attempts": [],
        "solution_reorgs": [],
        "submissions": [],
        "created_at": _now_bj(),
        "updated_at": _now_bj(),
    }
    with _state_lock(cdir):
        _save_state(cdir, state)
    return {
        "ok": True,
        "campaign_dir": str(cdir),
        "frozen_eval_hash": frozen_hash,
        "leaderboard": str(cdir / LEADERBOARD_FILENAME),
    }


def audit_spec(
    campaign_dir: Path,
    *,
    legal_observations: list[str] | None = None,
    action_space: str = "",
    randomization_bounds: str = "",
    time_budget: str = "",
    phase_strategy: str = "",
    official_e2e_cmd: str = "",
    forbidden_cheats: list[str] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Record and freeze first-principles official protocol/interface audit (prevents self-handicapping & leaks)."""
    cdir = Path(campaign_dir).resolve()
    with _state_lock(cdir):
        state = _load_state(cdir)
        spec = {
            "title": state["title"],
            "deadline": state.get("deadline", ""),
            "official_interface": state.get("official_interface", ""),
            "frozen_eval_hash": state.get("frozen_eval_hash", ""),
            "legal_observations": [x.strip() for x in (legal_observations or []) if x.strip()],
            "action_space": action_space.strip(),
            "randomization_bounds": randomization_bounds.strip(),
            "time_budget": time_budget.strip(),
            "phase_strategy": phase_strategy.strip(),
            "official_e2e_cmd": official_e2e_cmd.strip(),
            "forbidden_cheats": [x.strip() for x in (forbidden_cheats or []) if x.strip()],
            "notes": notes.strip(),
            "audited_at": _now_bj(),
        }
        _atomic_write_text(cdir / SPEC_AUDIT_JSON, json.dumps(spec, ensure_ascii=False, indent=2) + "\n")

        md = [
            f"# 官方赛题与接口第一性原理审计：{state['title']}",
            "",
            f"- **审计时间**：{spec['audited_at']}",
            f"- **官方评测锁**：`{spec['frozen_eval_hash'] or '未配置'}`",
            f"- **官方交付接口**：`{spec['official_interface'] or '未填写'}`",
            f"- **截止时间**：`{spec['deadline'] or '未填写'}`",
            "",
            "## 1. 官方合法观测字段（严禁遗漏高精度合法信号）",
            *([f"- `{x}`" for x in spec["legal_observations"]] or ["- （待补充）"]),
            "",
            "## 2. 动作空间与物理约束",
            f"- {spec['action_space'] or '（待补充）'}",
            "",
            "## 3. 随机化边界（Official vs 强化压力测试）",
            f"- {spec['randomization_bounds'] or '（待补充）'}",
            "",
            "## 4. 推理时延与 Wall-Clock 预算（Test-Time Compute 空间）",
            f"- {spec['time_budget'] or '（待补充）'}",
            "",
            "## 5. 分阶段冲榜策略（Phase 1 线上排名 vs Phase 2 决赛/泛化）",
            f"- {spec['phase_strategy'] or '（待补充）'}",
            "",
            "## 6. 官方端到端接口验收命令",
            f"```bash\n{spec['official_e2e_cmd'] or '# 待填写'}\n```",
            "",
            "## 7. 硬禁止作弊红线（零特权状态 / 零篡改评测）",
            *([f"- {x}" for x in spec["forbidden_cheats"]] or ["- 严禁读取特权仿真状态、严禁篡改官方评测脚本"]),
        ]
        if spec["notes"]:
            md.extend(["", "## 备注", spec["notes"]])
        _atomic_write_text(cdir / SPEC_AUDIT_MD, "\n".join(md) + "\n")

        state["spec_audited_at"] = spec["audited_at"]
        _save_state(cdir, state)
    return {"ok": True, "spec_json": str(cdir / SPEC_AUDIT_JSON), "spec_md": str(cdir / SPEC_AUDIT_MD), "spec": spec}


def manage_route(
    campaign_dir: Path,
    *,
    route_id: str,
    status: str = "ACTIVE",
    paradigm: str = "",
    gpu_quota: int = 1,
    target_buckets: list[str] | None = None,
    entry_cmd: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Register or update an orthogonal solution route in `compete_state.json`."""
    cdir = Path(campaign_dir).resolve()
    with _state_lock(cdir):
        state = _load_state(cdir)
        rt = (route_id or "").strip()
        if not rt:
            raise ValueError("--route is required")
        st = (status or "ACTIVE").strip().upper()
        if st not in VALID_ROUTE_STATUSES:
            raise ValueError(f"Invalid route status {st!r}; expected one of {VALID_ROUTE_STATUSES}")
        routes = state.setdefault("routes", {})
        prev = dict(routes.get(rt) or {})
        rec = {
            "route_id": rt,
            "status": st,
            "paradigm": paradigm.strip() or str(prev.get("paradigm") or ""),
            "gpu_quota": int(gpu_quota) if gpu_quota >= 0 else int(prev.get("gpu_quota") or 1),
            "target_buckets": [x.strip() for x in (target_buckets or prev.get("target_buckets") or []) if str(x).strip()],
            "entry_cmd": entry_cmd.strip() or str(prev.get("entry_cmd") or ""),
            "notes": notes.strip() or str(prev.get("notes") or ""),
            "updated_at": _now_bj(),
        }
        routes[rt] = rec
        _save_state(cdir, state)
    return {"ok": True, "route": rec, "leaderboard": str(cdir / LEADERBOARD_FILENAME)}


def record_attempt(
    campaign_dir: Path,
    *,
    name: str,
    score: float,
    change: str,
    route: str = "main",
    stage: str = "full",
    eval_split: str = "",
    secondary_score: float | None = None,
    breakdown: dict[str, float] | None = None,
    error_bucket: str = "",
    artifact_path: str = "",
    denominator: str = "",
    repro_cmd: str = "",
    notes: str = "",
    notify: bool = False,
) -> dict[str, Any]:
    cdir = Path(campaign_dir).resolve()
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not math.isfinite(float(score)):
        raise ValueError(f"Invalid non-finite score: {score!r}")
    stg = (stage or "full").strip().lower()
    if stg not in VALID_STAGES:
        raise ValueError(f"Invalid stage {stg!r}; expected one of {VALID_STAGES}")
    val = float(score)
    sec_val: float | None = None
    if secondary_score is not None:
        if isinstance(secondary_score, bool) or not math.isfinite(float(secondary_score)):
            raise ValueError(f"Invalid non-finite secondary_score: {secondary_score!r}")
        sec_val = float(secondary_score)

    # Hard fail-closed frozen eval tamper check (outside file lock so SSH doesn't stall concurrent writers)
    state_snapshot = _load_state(cdir)
    expected_hash = str(state_snapshot.get("frozen_eval_hash") or "")
    live_hash = _compute_eval_hash(state_snapshot)
    if expected_hash and live_hash != expected_hash:
        raise RuntimeError(
            f"BLOCKED: Official eval files modified! expected_hash={expected_hash} live_hash={live_hash}. "
            "Competition mode forbids modifying official eval protocol."
        )

    with _state_lock(cdir):
        state = _load_state(cdir)
        hib = bool(state.get("higher_is_better", True))
        primary_split = str(state.get("primary_split") or "official").strip().lower() or "official"
        eff_split = (eval_split or "").strip().lower() or primary_split
        prev_best = state.get("best_score")
        base = state.get("baseline_score")
        target = state.get("target_score")
        min_sec_gate = state.get("min_secondary_for_sota")
        is_official_grade = stg in ("full", "official_e2e") and (eff_split == primary_split)
        sota_blocked_reason = ""

        if not is_official_grade:
            # Fast-Probe or non-primary stress split (e.g. wide_dr) records signal without polluting official SOTA
            is_sota = False
            abs_gain_prev, rel_gain_prev = (
                _signed_gain(val, float(prev_best), hib) if prev_best is not None else (0.0, 0.0)
            )
        elif prev_best is None:
            is_sota = True
            abs_gain_prev, rel_gain_prev = 0.0, 0.0
        else:
            is_sota = _is_better(val, float(prev_best), hib)
            abs_gain_prev, rel_gain_prev = _signed_gain(val, float(prev_best), hib)

        if is_sota and min_sec_gate is not None:
            if sec_val is None or sec_val < float(min_sec_gate):
                is_sota = False
                sota_blocked_reason = (
                    f"secondary_score={sec_val} < min_secondary_for_sota={min_sec_gate}"
                )

        abs_gain_base: float | None = None
        if base is not None:
            abs_gain_base, _ = _signed_gain(val, float(base), hib)

        newly_crossed_target = False
        if is_official_grade and target is not None and not state.get("target_crossed") and not sota_blocked_reason:
            if (val >= float(target)) if hib else (val <= float(target)):
                newly_crossed_target = True
                state["target_crossed"] = True

        clean_bd: dict[str, float] = {}
        if isinstance(breakdown, dict):
            for k, v in breakdown.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    clean_bd[str(k)] = round(float(v), 4)

        rt_name = (route or "main").strip() or "main"
        entry = {
            "name": name.strip(),
            "route": rt_name,
            "stage": stg,
            "eval_split": eff_split,
            "score": val,
            "secondary_score": sec_val,
            "breakdown": clean_bd,
            "change": change.strip(),
            "error_bucket": error_bucket.strip(),
            "artifact_path": artifact_path.strip(),
            "denominator": denominator.strip(),
            "repro_cmd": repro_cmd.strip(),
            "notes": notes.strip(),
            "is_sota": is_sota,
            "sota_blocked_reason": sota_blocked_reason,
            "prev_best_score": prev_best,
            "abs_gain_vs_prev_best": round(abs_gain_prev, 6),
            "rel_gain_vs_prev_best": round(rel_gain_prev, 6),
            "abs_gain_vs_baseline": round(abs_gain_base, 6) if abs_gain_base is not None else None,
            "eval_hash": live_hash,
            "recorded_at": _now_bj(),
        }
        state.setdefault("attempts", []).append(entry)
        if stg == "official_e2e" and eff_split == primary_split:
            state["official_e2e_verified"] = True
        if is_sota:
            state["best_score"] = val
            state["best_attempt"] = entry["name"]
            if sec_val is not None:
                state["best_secondary_score"] = sec_val
            if rt_name in state.get("routes", {}):
                if state["routes"][rt_name].get("status") in ("ACTIVE", "PROBE", "CHAMPION"):
                    for other_k, other_v in state["routes"].items():
                        if isinstance(other_v, dict) and other_v.get("status") == "CHAMPION" and other_k != rt_name:
                            other_v["status"] = "ACTIVE"
                    state["routes"][rt_name]["status"] = "CHAMPION"
        if is_official_grade and state.get("baseline_score") is None:
            state["baseline_score"] = val

        stale = _stale_streak(state.get("attempts") or [], primary_split=primary_split)
        stale_thresh = int(state.get("stale_rethink_threshold", 3) or 3)
        route_stale = _route_stale_streak(state.get("attempts") or [], rt_name, hib, primary_split=primary_split)
        route_stale_thresh = int(state.get("route_stale_threshold", 2) or 2)
        route_plateau = is_official_grade and (route_stale >= route_stale_thresh)
        if route_plateau and rt_name in state.get("routes", {}):
            if state["routes"][rt_name].get("status") in ("ACTIVE", "PROBE"):
                state["routes"][rt_name]["status"] = "PLATEAU"

        _save_state(cdir, state)
        best_score_after = state["best_score"]
        title_str = state["title"]
        metric_name_str = state["metric_name"]
        sec_metric_str = state.get("secondary_metric", "")
        min_rel = float(state.get("min_rel_gain_notify", 0.01))

    rethink_recommended = stale >= stale_thresh
    significant = is_official_grade and is_sota and (
        newly_crossed_target
        or (prev_best is not None and rel_gain_prev >= min_rel)
    )
    feishu_sent = False
    feishu_error = ""
    if notify and significant:
        prev_txt = f"{prev_best:.4f}" if isinstance(prev_best, (int, float)) else str(prev_best)
        sec_txt = (
            f"；{sec_metric_str} = {sec_val:.4f}"
            if (sec_val is not None and sec_metric_str)
            else ""
        )
        try:
            send_human_brief(
                channel="engineering",
                badge="比赛提分突破",
                topic=title_str,
                reporter="自动刷榜引擎",
                summary=f"路线 `{rt_name}` 刷新最高分（{metric_name_str}：{prev_txt} → {val:.4f}，提升 {rel_gain_prev*100:+.2f}%{sec_txt}）。",
                bullets=[
                    f"有效改动：{entry['change']}",
                    f"评测阶段与分母：{stg}/{eff_split} ｜ {entry['denominator'] or '全量官方评测集'}",
                ],
                action="仅知会，无需操作；已自动留档，后续继续冲更高分",
            )
            feishu_sent = True
        except Exception as exc:
            feishu_error = str(exc)

    return {
        "ok": True,
        "stage": stg,
        "eval_split": eff_split,
        "is_sota": is_sota,
        "sota_blocked_reason": sota_blocked_reason,
        "significant_breakthrough": significant,
        "stale_streak": stale,
        "route_stale_streak": route_stale,
        "route_plateau": route_plateau,
        "rethink_recommended": rethink_recommended,
        "feishu_notified": feishu_sent,
        "feishu_error": feishu_error,
        "best_score": best_score_after,
        "entry": entry,
        "leaderboard": str(cdir / LEADERBOARD_FILENAME),
    }


def _load_watch_jobs(campaign_dir: Path) -> list[dict[str, Any]]:
    p = campaign_dir / WATCHDOG_JOBS_FILE
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return list(data) if isinstance(data, list) else list(data.get("jobs") or [])
    except Exception:
        return []


def _save_watch_jobs(campaign_dir: Path, jobs: list[dict[str, Any]]) -> None:
    _atomic_write_text(
        campaign_dir / WATCHDOG_JOBS_FILE,
        json.dumps({"updated_at": _now_bj(), "jobs": jobs}, ensure_ascii=False, indent=2) + "\n",
    )


def register_watch_job(
    campaign_dir: Path,
    *,
    arm_id: str,
    host: str,
    pid: int,
    log_path: str,
    gpu_index: int = -1,
    route: str = "",
    zero_score_regex: str = r"official=0/13",
    episode_line_regex: str = "",
    max_zero_streak: int = 2,
    max_stale_sec: int = 900,
) -> dict[str, Any]:
    """Register a remote background eval/train job for automated health watchdog inspection."""
    cdir = Path(campaign_dir).resolve()
    if not is_host_allowed(host):
        raise ValueError(f"Host not allowed: {host}")
    rec = {
        "arm_id": arm_id.strip(),
        "host": host.strip(),
        "pid": int(pid),
        "gpu_index": int(gpu_index),
        "route": route.strip(),
        "log_path": log_path.strip(),
        "zero_score_regex": zero_score_regex,
        "episode_line_regex": episode_line_regex.strip(),
        "max_zero_streak": int(max_zero_streak),
        "max_stale_sec": int(max_stale_sec),
        "registered_at": _now_bj(),
    }
    with _state_lock(cdir):
        jobs = [j for j in _load_watch_jobs(cdir) if not (j.get("arm_id") == arm_id and j.get("host") == host)]
        jobs.append(rec)
        _save_watch_jobs(cdir, jobs)
        total = len(jobs)
    return {"ok": True, "registered": rec, "total_watched": total}


def run_watchdog(
    campaign_dir: Path,
    *,
    db_path: Path = DEFAULT_STATE_DB,
    apply: bool = False,
    max_stale_sec: int = 900,
    max_zero_streak: int = 2,
    timeout_sec: int = 10,
) -> dict[str, Any]:
    """Audit remote competition jobs & GPU leases: reap dead PIDs, detect/kill deadlocks & consecutive-zero runaways."""
    cdir = Path(campaign_dir).resolve()
    cid = cdir.name
    alloc = GPUAllocator(db_path)

    # 1. Reap dead-PID & expired GPU leases first
    reap_res = alloc.reap_dead_leases(check_ssh_pids=True, timeout_sec=timeout_sec)
    active_leases = alloc.active_leases(campaign_id=cid)
    jobs = _load_watch_jobs(cdir)

    # Include any active campaign leases with remote_pid even if not explicitly in watchdog_jobs.json
    watched_keys = {(j["host"], int(j["pid"])) for j in jobs if int(j.get("pid") or 0) > 0}
    for ls in active_leases:
        pid = int(ls.get("remote_pid") or 0)
        if pid > 0 and (ls["host"], pid) not in watched_keys:
            jobs.append({
                "arm_id": ls["arm_id"],
                "host": ls["host"],
                "pid": pid,
                "gpu_index": int(ls["gpu_index"]),
                "route": "",
                "log_path": "",
                "zero_score_regex": r"official=0/13",
                "max_zero_streak": max_zero_streak,
                "max_stale_sec": max_stale_sec,
                "from_lease_only": True,
            })

    by_host: dict[str, list[dict[str, Any]]] = {}
    for j in jobs:
        if is_host_allowed(str(j.get("host") or "")):
            by_host.setdefault(str(j["host"]), []).append(j)

    findings: list[dict[str, Any]] = []
    actions_taken: list[dict[str, Any]] = []
    remaining_jobs: list[dict[str, Any]] = []

    for host, hjobs in by_host.items():
        # Batch probe PID liveness, elapsed seconds, log mtime age, and tail zero-score matches in 1 SSH call per host
        probe_py = (
            "import json, os, re, subprocess, sys, time\n"
            "jobs = json.loads(sys.argv[1])\n"
            "now = time.time()\n"
            "out = []\n"
            "for j in jobs:\n"
            "  pid = int(j.get('pid') or 0)\n"
            "  alive = False; etime = 0; pcpu = 0.0\n"
            "  if pid > 0:\n"
            "    p = subprocess.run(['ps', '-p', str(pid), '-o', 'etimes=,pcpu='], capture_output=True, text=True)\n"
            "    if p.returncode == 0 and p.stdout.strip():\n"
            "      parts = p.stdout.strip().split()\n"
            "      alive = True; etime = int(parts[0]); pcpu = float(parts[1]) if len(parts)>1 else 0.0\n"
            "  lp = j.get('log_path') or ''\n"
            "  log_age = -1; zero_streak = 0; stuck_zero_fps = False\n"
            "  if lp and os.path.isfile(lp):\n"
            "    log_age = int(now - os.path.getmtime(lp))\n"
            "    try:\n"
            "      txt = open(lp, errors='ignore').read()\n"
            "      lines = txt.splitlines()\n"
            "      tail_lines = [l for l in lines[-25:] if l.strip()]\n"
            "      if tail_lines and any('0.0 sim_fps' in l for l in tail_lines[-10:]) and log_age > 300:\n"
            "        stuck_zero_fps = True\n"
            "      rx = (j.get('zero_score_regex') or '').strip()\n"
            "      ep_rx = (j.get('episode_line_regex') or '').strip()\n"
            "      if rx:\n"
            "        if ep_rx:\n"
            "          ep_lines = [l for l in lines if re.search(ep_rx, l)]\n"
            "        elif 'official=' in rx:\n"
            "          ep_lines = [l for l in lines if 'official=' in l]\n"
            "        else:\n"
            "          ep_lines = [l for l in lines if re.search(r'(?:official=|score=|reward=|success=|episode\\b|ep\\s*\\d+)', l, re.I) or re.search(rx, l)]\n"
            "        for l in reversed(ep_lines):\n"
            "          if re.search(rx, l): zero_streak += 1\n"
            "          else: break\n"
            "    except Exception:\n"
            "      pass\n"
            "  out.append({'arm_id': j.get('arm_id'), 'pid': pid, 'alive': alive, 'etime': etime, 'pcpu': pcpu, "
            "'log_age': log_age, 'zero_streak': zero_streak, 'stuck_zero_fps': stuck_zero_fps})\n"
            "print(json.dumps(out))\n"
        )
        proc = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                f"ConnectTimeout={timeout_sec}",
                host,
                f"python3 - {shlex.quote(json.dumps(hjobs))}",
            ],
            input=probe_py,
            capture_output=True,
            text=True,
            timeout=timeout_sec + 10,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            for j in hjobs:
                findings.append({"host": host, "arm_id": j["arm_id"], "status": "ssh_probe_failed", "detail": proc.stderr.strip()[:160]})
                if not j.get("from_lease_only"):
                    remaining_jobs.append(j)
            continue

        probed = json.loads(proc.stdout.strip().splitlines()[-1])
        kill_pids: list[tuple[int, str, str]] = []
        for j, st in zip(hjobs, probed):
            arm_id = str(j["arm_id"])
            pid = int(st["pid"])
            stale_lim = int(j.get("max_stale_sec") or max_stale_sec)
            z_lim = int(j.get("max_zero_streak") or max_zero_streak)
            reason = ""
            if not st["alive"]:
                reason = "exited_or_dead"
            elif st["stuck_zero_fps"]:
                reason = f"rtx_deadlock_0fps_log_age_{st['log_age']}s"
            elif st["log_age"] >= stale_lim and st["etime"] >= stale_lim:
                reason = f"log_stalled_{st['log_age']}s"
            elif st["zero_streak"] >= z_lim:
                reason = f"consecutive_zero_score_{st['zero_streak']}"

            row = {
                "host": host,
                "arm_id": arm_id,
                "pid": pid,
                "alive": st["alive"],
                "etime_s": st["etime"],
                "log_age_s": st["log_age"],
                "zero_streak": st["zero_streak"],
                "verdict": "HEALTHY" if not reason else f"ACTION_NEEDED:{reason}",
            }
            findings.append(row)
            if not reason:
                if not j.get("from_lease_only"):
                    remaining_jobs.append(j)
            elif reason == "exited_or_dead":
                if apply:
                    alloc.release(arm_id, status="watchdog_reaped_dead")
                    actions_taken.append({"action": "release_lease", "host": host, "arm_id": arm_id, "pid": pid, "reason": reason})
            else:
                if apply:
                    kill_pids.append((pid, arm_id, reason))
                elif not j.get("from_lease_only"):
                    remaining_jobs.append(j)

        if apply and kill_pids:
            kill_tree_py = (
                "import json, os, signal, subprocess, sys, time\n"
                "roots = [int(x) for x in json.loads(sys.argv[1]) if int(x) > 1]\n"
                "me = os.getpid()\n"
                "p = subprocess.run(['ps', '-eo', 'pid=,ppid=,pgid='], capture_output=True, text=True)\n"
                "children = {}; pgids = {}\n"
                "for ln in (p.stdout or '').splitlines():\n"
                "  parts = ln.split()\n"
                "  if len(parts) < 3: continue\n"
                "  try:\n"
                "    pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])\n"
                "  except ValueError:\n"
                "    continue\n"
                "  children.setdefault(ppid, []).append(pid)\n"
                "  pgids[pid] = pgid\n"
                "targets = set(); target_pgids = set()\n"
                "stack = list(roots)\n"
                "while stack:\n"
                "  cur = stack.pop()\n"
                "  if cur in targets or cur <= 1 or cur == me: continue\n"
                "  targets.add(cur)\n"
                "  if cur in pgids and pgids[cur] > 1 and pgids[cur] != os.getpgrp():\n"
                "    target_pgids.add(pgids[cur])\n"
                "  stack.extend(children.get(cur, []))\n"
                "for pg in target_pgids:\n"
                "  try: os.killpg(pg, signal.SIGTERM)\n"
                "  except Exception: pass\n"
                "for pid in targets:\n"
                "  try: os.kill(pid, signal.SIGTERM)\n"
                "  except Exception: pass\n"
                "time.sleep(2)\n"
                "for pg in target_pgids:\n"
                "  try: os.killpg(pg, signal.SIGKILL)\n"
                "  except Exception: pass\n"
                "for pid in targets:\n"
                "  try: os.kill(pid, signal.SIGKILL)\n"
                "  except Exception: pass\n"
            )
            root_pids_json = json.dumps([p for p, _, _ in kill_pids])
            subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    f"ConnectTimeout={timeout_sec}",
                    host,
                    f"python3 - {shlex.quote(root_pids_json)}",
                ],
                input=kill_tree_py,
                capture_output=True,
                text=True,
                timeout=timeout_sec + 12,
            )
            for p, arm_id, reason in kill_pids:
                alloc.release(arm_id, status=f"watchdog_killed:{reason[:32]}")
                actions_taken.append({"action": "kill_tree_and_release", "host": host, "arm_id": arm_id, "pid": p, "reason": reason})

    if apply:
        removed_keys = {(a["host"], a["arm_id"]) for a in actions_taken}
        with _state_lock(cdir):
            # Merge with any jobs registered concurrently while watchdog was probing
            latest_jobs = _load_watch_jobs(cdir)
            merged = [j for j in latest_jobs if (str(j.get("host") or ""), str(j.get("arm_id") or "")) not in removed_keys]
            _save_watch_jobs(cdir, merged)
            if actions_taken:
                with (cdir / WATCHDOG_HISTORY_FILE).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"ts": _now_bj(), "actions": actions_taken}, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "apply": apply,
        "reap_leases": {
            "expired_reaped": reap_res.get("expired_reaped", 0),
            "dead_pid_reaped_count": reap_res.get("dead_pid_reaped_count", 0),
            "missing_remote_pid_count": reap_res.get("missing_remote_pid_count", 0),
        },
        "checked_jobs": len(findings),
        "findings": findings,
        "actions_taken": actions_taken,
    }


def pack_submission(
    campaign_dir: Path,
    *,
    source_path: Path,
    label: str = "",
    repro_cmd: str = "",
    denominator: str = "",
    require_e2e: bool = False,
    e2e_log: str = "",
    visual_verified: bool = False,
    notify: bool = False,
) -> dict[str, Any]:
    cdir = Path(campaign_dir).resolve()
    state = _load_state(cdir)
    expected_hash = str(state.get("frozen_eval_hash") or "")
    live_hash = _compute_eval_hash(state)
    if expected_hash and live_hash != expected_hash:
        raise RuntimeError(
            f"BLOCKED: Official eval hash drift before packing! expected={expected_hash} live={live_hash}"
        )
    e2e_ok = bool(state.get("official_e2e_verified")) or bool(e2e_log.strip())
    if require_e2e and not e2e_ok:
        raise RuntimeError(
            "BLOCKED: `--require-e2e` enabled but no `official_e2e` attempt or `--e2e-log` evidence found. "
            "Run official interface end-to-end verification before packing submission."
        )

    src = Path(source_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"Submission source not found: {src}")

    sub_dir = cdir / "submissions"
    sub_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(BJ_TZ).strftime("%Y%m%d_%H%M%S")
    lbl = _slug(label or state.get("best_attempt") or "sota")
    zip_path = sub_dir / f"{ts}_{lbl}.zip"

    included: list[dict[str, Any]] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if src.is_file():
            zf.write(src, arcname=src.name)
            included.append({"arcname": src.name, "size": src.stat().st_size, "sha256": _sha256_file(src)})
        else:
            for fp in sorted(p for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
                arc = fp.relative_to(src).as_posix()
                zf.write(fp, arcname=arc)
                included.append({"arcname": arc, "size": fp.stat().st_size, "sha256": _sha256_file(fp)})

        manifest = {
            "title": state["title"],
            "metric_name": state["metric_name"],
            "secondary_metric": state.get("secondary_metric", ""),
            "best_score": state["best_score"],
            "best_secondary_score": state.get("best_secondary_score"),
            "best_attempt": state["best_attempt"],
            "frozen_eval_hash": live_hash,
            "official_e2e_verified": e2e_ok,
            "e2e_log": e2e_log.strip(),
            "visual_verified": bool(visual_verified),
            "denominator": denominator,
            "repro_cmd": repro_cmd,
            "packed_at": _now_bj(),
            "files": included,
        }
        zf.writestr("submission_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    zip_sha = _sha256_file(zip_path)
    sub_rec = {
        "label": lbl,
        "score": state["best_score"],
        "secondary_score": state.get("best_secondary_score"),
        "best_attempt": state["best_attempt"],
        "zip_path": str(zip_path),
        "zip_sha256": zip_sha,
        "file_count": len(included),
        "official_e2e_verified": e2e_ok,
        "visual_verified": bool(visual_verified),
        "denominator": denominator,
        "repro_cmd": repro_cmd,
        "created_at": _now_bj(),
    }
    with _state_lock(cdir):
        latest_state = _load_state(cdir)
        latest_state.setdefault("submissions", []).append(sub_rec)
        _save_state(cdir, latest_state)

    feishu_sent = False
    if notify:
        try:
            send_human_brief(
                channel="engineering",
                badge="比赛提交包就绪",
                topic=state["title"],
                reporter="自动刷榜引擎",
                summary=f"最新高分提交包已打包并完成官方评测一致性校验，当前最高分 {state['metric_name']} = {state['best_score']}。",
                bullets=[
                    f"包含 {len(included)} 个文件｜官方接口 E2E：{'已验证' if e2e_ok else '待验证'}｜视觉看图：{'已验收' if visual_verified else '待验收'}",
                    f"评测范围：{denominator or '官方评测集'}",
                ],
                action="可按需提交至官方榜单；若等更高分可暂不处理",
            )
            feishu_sent = True
        except Exception:
            pass

    return {"ok": True, "submission": sub_rec, "feishu_notified": feishu_sent}


def rethink_solutions(
    campaign_dir: Path,
    *,
    focus: str = "",
    timeout_sec: int = 240,
    offline_demo: bool = False,
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """3-model first-principles solution reorganization with Opus 5.5 CC auto-fallback & spec_audit grounding."""
    cdir = Path(campaign_dir).resolve()
    state = _load_state(cdir)
    attempts = list(state.get("attempts") or [])
    lb_text = (cdir / LEADERBOARD_FILENAME).read_text(encoding="utf-8") if (cdir / LEADERBOARD_FILENAME).is_file() else ""
    spec_text = (cdir / SPEC_AUDIT_MD).read_text(encoding="utf-8")[:5000] if (cdir / SPEC_AUDIT_MD).is_file() else "（未执行 `compete audit-spec`，请特别核查官方合法观测与时间预算）"

    def _build_prompt(mspec: str, lens: str) -> str:
        return (
            f"你正在参与比赛提分闭环 v2 的「第一性原理多路线重思考」（模型：`{mspec}`，专长：**{lens}**）。\n"
            "## 硬边界（绝不违反）\n"
            "- 赛题目标与官方评测指标严格锁死，严禁换题、严禁改评测脚本、严禁转向写学术论文。\n"
            "- **严禁只在已有低上限路线上微调超参或堆推理补丁**！必须先对照官方合法接口与时间预算，思考是否可以换完全更高上限的解法范式（例如：显式视觉位姿+闭环伺服/导纳控制 vs 分技能专精 vs 在线 RL/DAgger vs 跨范式异构集成）。\n\n"
            f"## 比赛信息\n- 赛题：{state['title']}\n- 指标：`{state['metric_name']}`（{'越大越好' if state.get('higher_is_better', True) else '越小越好'}）"
            + (f" ｜ 副指标：`{state['secondary_metric']}`" if state.get("secondary_metric") else "")
            + f"\n- 基线：`{state.get('baseline_score')}` ｜ 当前正式 SOTA：`{state.get('best_score')}`（`{state.get('best_attempt')}`）\n"
            f"- 截止时间：`{state.get('deadline') or '未设'}` ｜ 额外聚焦：{focus or '突破当前 Top 致命瓶颈与低上限范式天花板'}\n\n"
            f"## 官方赛题与接口审计（合法可用能力边界）\n{spec_text}\n\n"
            f"## 当前提分看板（含分路线战绩、Top 瓶颈与全量尝试）\n{lb_text[:14000]}\n\n"
            "## 输出格式（严格返回纯中文 JSON 代码块）\n"
            "```json\n"
            "{\n"
            '  "diagnosis_zh": "当前路线的核心天花板诊断与为何微调无效（2-3句）",\n'
            '  "new_routes": [\n'
            '    {"route_id": "新路线短英文标识", "paradigm": "与现有路线本质区别的范式/架构", "target_buckets": ["主攻瓶颈桶"], "why_higher_ceiling": "为何物理/数学上限显著更高", "fast_probe_test": "2-3局/15分钟级最小快速验证实验"}\n'
            "  ],\n"
            '  "reorg_actions": [\n'
            '    {"action": "PRUNE_ROUTE | DEMOTE_ROUTE | MERGE_ROUTES | ENSEMBLE_ROUTES | PIVOT_PARADIGM", "target": "路线名", "reason": "依据"}\n'
            "  ]\n"
            "}\n"
            "```\n"
        )

    def _run_one(spec_chain: tuple[str, ...], lens: str) -> dict[str, Any]:
        primary_spec = spec_chain[0]
        if offline_demo:
            return {
                "model": primary_spec,
                "lens": lens,
                "ok": True,
                "diagnosis_zh": f"[offline-demo] `{primary_spec}` 诊断：单一范式在长尾瓶颈桶撞天花板，需并行开辟异构高上限路线并淘汰低效补丁。",
                "new_routes": [
                    {
                        "route_id": f"route_{_slug(primary_spec.split(':')[-1])[:12]}",
                        "paradigm": f"基于 {lens} 的异构高上限新路线",
                        "target_buckets": ["hard_tail"],
                        "why_higher_ceiling": "直接利用官方合法信号消除误差累积",
                        "fast_probe_test": "在锁定验证集上跑 3 局 Fast-Probe 对比基线与 SOTA",
                    }
                ],
                "reorg_actions": [
                    {"action": "ENSEMBLE_ROUTES", "target": "champion + new_route", "reason": "跨范式互补提分"}
                ],
                "error": "",
            }
        runner = thinker_fn or run_thinker
        last_err = ""
        for idx, mspec in enumerate(spec_chain):
            backend, provider, model = parse_model_spec(mspec, "paseo", "antigravity")
            try:
                res = runner(
                    _build_prompt(mspec, lens),
                    backend=backend,
                    provider=provider,
                    model=model,
                    mode="full-access",
                    cwd=str(state.get("repo_cwd") or cdir),
                    timeout_sec=timeout_sec,
                )
                parsed = res.parsed_json or extract_json_block(res.raw_output or "")
                if not isinstance(parsed, dict):
                    last_err = f"{mspec}: invalid json"
                    continue
                used_model = res.model_id or mspec
                if idx > 0:
                    used_model = f"{used_model} (fallback from {primary_spec})"
                return {
                    "model": used_model,
                    "lens": lens,
                    "ok": True,
                    "diagnosis_zh": str(parsed.get("diagnosis_zh") or "").strip(),
                    "new_routes": list(parsed.get("new_routes") or []),
                    "reorg_actions": list(parsed.get("reorg_actions") or []),
                    "error": "",
                }
            except Exception as exc:
                last_err = f"{mspec}: {str(exc)[:220]}"
                continue
        return {
            "model": primary_spec,
            "lens": lens,
            "ok": False,
            "diagnosis_zh": "",
            "new_routes": [],
            "reorg_actions": [],
            "error": last_err,
        }

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(DEFAULT_COMPETE_RETHINK_MODELS)) as pool:
        futs = [pool.submit(_run_one, chain, lens) for chain, lens in DEFAULT_COMPETE_RETHINK_MODELS]
        for fut in futs:
            results.append(fut.result())

    valid = [r for r in results if r["ok"]]
    all_routes = [rt for r in valid for rt in r["new_routes"]]
    ts = datetime.now(BJ_TZ).strftime("%Y%m%d_%H%M%S")
    report_path = cdir / f"solution_rethink_{ts}.md"

    md = [
        f"# 比赛解法 Idea 重组织报告：{state['title']}",
        "",
        f"- **时间**：{_now_bj()} ｜ **有效模型**：`{len(valid)}/{len(results)}`",
        f"- **当前正式 SOTA**：`{state['metric_name']} = {state.get('best_score')}`（`{state.get('best_attempt')}`，连续未突破 `{_stale_streak(attempts)}` 次）",
        f"- **聚焦问题**：{focus or '突破单一范式天花板与 Top 致命瓶颈'}",
        "",
    ]
    for r in results:
        md.append(f"## 模型视角：`{r['model']}`（{r['lens']}）")
        if not r["ok"]:
            md.append(f"- 调用失败：`{r['error']}`\n")
            continue
        md.append(f"- **瓶颈诊断**：{r['diagnosis_zh']}")
        for rt in r["new_routes"]:
            if isinstance(rt, dict):
                probe = rt.get("fast_probe_test") or rt.get("mvp_test") or ""
                md.append(
                    f"- **新路线 `{rt.get('route_id', '-')}`**：{rt.get('paradigm', '')} "
                    f"｜ 主攻桶：{rt.get('target_buckets', [])} ｜ 更高上限依据：{rt.get('why_higher_ceiling', '')} "
                    f"｜ 快速探针：{probe}"
                )
        for act in r["reorg_actions"]:
            if isinstance(act, dict):
                md.append(f"- **重组织动作 `{act.get('action', '-')}`** → `{act.get('target', '-')}`：{act.get('reason', '')}")
        md.append("")
    report_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    rec = {
        "created_at": _now_bj(),
        "focus": focus,
        "valid_models": len(valid),
        "total_models": len(results),
        "new_routes_count": len(all_routes),
        "report_path": str(report_path),
    }
    with _state_lock(cdir):
        latest_state = _load_state(cdir)
        latest_state.setdefault("solution_reorgs", []).append(rec)
        _save_state(cdir, latest_state)
    return {
        "ok": len(valid) >= 1,
        "report_path": str(report_path),
        "valid_models": len(valid),
        "new_routes_count": len(all_routes),
        "results": results,
    }


def race_competition_routes(
    campaign_dir: Path,
    *,
    route_ids: list[str] | None = None,
    max_workers: int = 3,
    model_spec: str = "codex:gpt-6.2-astra",
    max_self_procs_per_gpu: int = 2,
    thinking: str = "high",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Spawn independent parallel Paseo workers (one per orthogonal ACTIVE/PROBE route) with strict dedup."""
    from .parallel_dispatch import (
        _find_running_for_campaign,
        _list_running_paseo_agents,
        _slugify,
        _spawn_paseo_worker,
    )

    cdir = Path(campaign_dir).resolve()
    cid = cdir.name
    state = _load_state(cdir)
    routes_map = dict(state.get("routes") or {})
    if route_ids:
        chosen = [r for r in route_ids if r in routes_map]
    else:
        chosen = [
            k for k, v in routes_map.items()
            if isinstance(v, dict) and str(v.get("status") or "").upper() in ("ACTIVE", "PROBE", "CHAMPION")
        ]
    chosen = chosen[: max(1, int(max_workers))]
    if not chosen:
        return {"ok": False, "reason": "No ACTIVE/PROBE routes registered in compete_state.json (use `compete route` first)"}

    _, provider, model = parse_model_spec(model_spec, "paseo", "codex")
    running = _list_running_paseo_agents()
    spawned: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for rt_id in chosen:
        rt_slug = _slugify(rt_id)
        existing = _find_running_for_campaign(running, cid, route_slug=rt_slug)
        if existing is not None:
            skipped.append({"route_id": rt_id, "reason": f"already_running:{existing.get('shortId') or existing.get('id')}"})
            continue
        meta = routes_map[rt_id]
        prompt = (
            f"你是比赛线 `{cid}`（{state['title']}）的独立并行路线执行官，专责正交路线 **`{rt_id}`**。\n\n"
            f"## 你的路线定位与硬边界\n"
            f"- **范式**：{meta.get('paradigm') or '正交突破路线'}\n"
            f"- **主攻瓶颈**：{meta.get('target_buckets') or []}\n"
            f"- **入口/参考命令**：`{meta.get('entry_cmd') or '见 handoff.md'}`\n"
            f"- **硬边界**：严禁写论文、严禁篡改官方评测协议、严禁覆盖其他路线文件与冻结基线；若检查防重入请**务必排除当前自身会话 ID**。\n\n"
            f"## 标准执行闭环（compete-loop v2）\n"
            f"1. 先读 `{cdir / SPEC_AUDIT_MD}`、`{cdir / LEADERBOARD_FILENAME}` 与 `{cdir / 'handoff.md'}`。\n"
            f"2. 申请 GPU 锁必须带 `--max-self-procs-per-gpu {max_self_procs_per_gpu}`，启动后立刻 `gpu-lease set-pid` 并用 `compete watch-add` 登记进看门狗。\n"
            f"3. 严格执行 **Fast-Probe（2–3 局快速探针，15 分钟出信号）→ Full-Eval（10–20 局双口径+看图验收）→ Official E2E** 漏斗。\n"
            f"4. 每次完成探针或正式评测后，立刻运行 `PYTHONPATH=/opt/drover python3 -m research_engine compete record {cdir} --route {rt_id} --stage <probe|full|official_e2e> --eval-split <official|wide_dr> ...` 登记结构化成绩与子项 breakdown。\n"
            f"5. 单次运行不超过 90 分钟；结束前释放已完结 GPU 租约、更新 `handoff.md` 并优雅退出。\n"
        )
        title = f"[竞速:{rt_id[:16]}] {cid[:16]} {state['title'][:20]}"[:60]
        labels = {
            "research.campaign": cid,
            "research.route": rt_slug,
            "research.mode": "compete",
        }
        worker_cwd = str(state.get("repo_cwd") or "/home/drover/embodied")
        if dry_run:
            spawned.append({"route_id": rt_id, "ok": True, "dry_run": True, "title": title, "provider": provider, "model": model})
            continue
        try:
            res_meta = _spawn_paseo_worker(
                prompt=prompt,
                title=title,
                provider=provider,
                model=model,
                mode="full-access",
                thinking=thinking,
                cwd=worker_cwd,
                labels=labels,
            )
            res_meta.update({"route_id": rt_id, "ok": True})
            spawned.append(res_meta)
        except Exception as exc:
            err_rec = {"route_id": rt_id, "ok": False, "error": str(exc)[:300]}
            spawned.append(err_rec)
            failed.append(err_rec)

    ok_flag = (len(failed) == 0) or (len([s for s in spawned if s.get("ok")]) > 0)
    return {
        "ok": ok_flag,
        "campaign_id": cid,
        "dry_run": dry_run,
        "launched_count": len([s for s in spawned if s.get("ok")]),
        "failed_count": len(failed),
        "spawned": spawned,
        "skipped": skipped,
    }


def get_competition_status(campaign_dir: Path) -> dict[str, Any]:
    cdir = Path(campaign_dir).resolve()
    state = _load_state(cdir)
    expected_hash = str(state.get("frozen_eval_hash") or "")
    live_hash = _compute_eval_hash(state, allow_remote_error=True)
    eval_intact = (not expected_hash) or (live_hash == expected_hash)
    attempts = list(state.get("attempts") or [])
    hib = bool(state.get("higher_is_better", True))
    primary_split = str(state.get("primary_split") or "official").strip().lower() or "official"
    stale = _stale_streak(attempts, primary_split=primary_split)
    stale_thresh = int(state.get("stale_rethink_threshold", 3) or 3)
    route_stale_map = {
        rt: _route_stale_streak(attempts, rt, hib, primary_split=primary_split)
        for rt in sorted(set(list((state.get("routes") or {}).keys()) + [(a.get("route") or "main") for a in attempts]))
    }
    return {
        "schema_version": state.get("schema_version", 3),
        "title": state["title"],
        "mode": state["mode"],
        "primary_split": primary_split,
        "min_secondary_for_sota": state.get("min_secondary_for_sota"),
        "deadline": state.get("deadline", ""),
        "deadline_remaining": _days_until_deadline(str(state.get("deadline") or "")),
        "official_interface": state.get("official_interface", ""),
        "official_e2e_verified": bool(state.get("official_e2e_verified", False)),
        "spec_audited": (cdir / SPEC_AUDIT_JSON).is_file(),
        "allow_problem_pivot": bool(state.get("allow_problem_pivot", False)),
        "allow_solution_reorg": bool(state.get("allow_solution_reorg", True)),
        "allow_paper_writing": bool(state.get("allow_paper_writing", False)),
        "metric_name": state["metric_name"],
        "secondary_metric": state.get("secondary_metric", ""),
        "higher_is_better": hib,
        "baseline_score": state["baseline_score"],
        "best_score": state["best_score"],
        "best_secondary_score": state.get("best_secondary_score"),
        "best_attempt": state["best_attempt"],
        "target_score": state["target_score"],
        "target_crossed": state["target_crossed"],
        "attempts_count": len(attempts),
        "full_attempts_count": len(_full_attempts(attempts, primary_split=primary_split)),
        "routes": state.get("routes") or {},
        "route_stale_streaks": route_stale_map,
        "top_bottlenecks": [
            {"item": k, "mean_rate": round(v, 4), "n": n}
            for k, v, n in _aggregate_bottlenecks(attempts, primary_split=primary_split)[:5]
        ],
        "stale_streak": stale,
        "rethink_recommended": stale >= stale_thresh,
        "reorgs_count": len(state.get("solution_reorgs") or []),
        "submissions_count": len(state.get("submissions") or []),
        "eval_intact": eval_intact,
        "frozen_eval_hash": expected_hash,
        "live_eval_hash": live_hash,
        "leaderboard": str(cdir / LEADERBOARD_FILENAME),
    }
