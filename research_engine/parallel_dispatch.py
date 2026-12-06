"""Deterministic parallel fan-out & multi-route racing dispatcher for research_engine.

Implements two layers of true parallel research execution on top of Paseo CLI:
1. L1 Direction-level parallel fanout (`fanout_campaigns`):
   Instead of cramming 3-5 campaigns into one serial cron agent, spawns one independent
   parallel worker (`codex:gpt-6.2-astra`) per runnable ACTIVE/PILOT campaign with strict
   running-agent deduplication, Tier-1 prioritization, and lifecycle filtering.
2. L2 Route-level parallel racing (`race_routes`):
   Inside a single campaign, spawns 2-4 parallel orthogonal route workers in isolated
   route directories (and optional git worktrees) under the Fast-Probe -> Full-Scale
   and Anti-Fake-Score contract.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .lifecycle import LifecycleStore
from .thinker import validate_allowed_model

CST = timezone(timedelta(hours=8))

DEFAULT_CAMPAIGNS_ROOT = Path("/home/drover/embodied/docs/research_campaigns")
DEFAULT_PORTFOLIO_DIR = DEFAULT_CAMPAIGNS_ROOT / "_idea_portfolio"
DEFAULT_DB_PATH = Path("/opt/drover/research_engine/state.sqlite3")
DEFAULT_WORKSPACE_CWD = "/home/drover/embodied"

CAMPAIGN_GROUPS: dict[str, list[str]] = {
    "acl": [
        "acl2027-research-memory-graph-20261205",
        "acl2027-vlm-shortcut-20261205",
        "acl2027-tts-homogenization-20261205",
        "acl2027-agent-homogenization-20261205",
        "acl2027-skill-contract-agent-20261205",
    ],
    "photonics": [
        "photonics-nonlocal-diff-20261205",
        "photonics-topo-singularity-20261205",
        "photonics-qbic-rcwa-20261205",
    ],
    "tri": [
        "phys-graph-jepa-20261205",
        "modality-shortcut-theory-20261205",
        "wm-jacobian-align-20261205",
    ],
}


def _now_cst_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "").strip().lower()).strip("_")
    return s[:40] or "route"


def _load_tier1_set(portfolio_dir: Path) -> set[str]:
    p = portfolio_dir / "portfolio_tiers.json"
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return set(data.get("tiers", {}).get("tier1_priority") or [])
    except Exception:
        return set()


def _load_campaign_title(cdir: Path) -> str:
    yaml_path = cdir / "campaign.yaml"
    if yaml_path.exists():
        try:
            for line in yaml_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                m = re.match(r"^\s*(?:title|direction_title)\s*:\s*(.+)$", line)
                if m:
                    val = m.group(1).strip().strip('"').strip("'")
                    if val:
                        return val[:44]
        except Exception:
            pass
    return cdir.name


def _list_running_paseo_agents() -> list[dict[str, Any]]:
    try:
        p = subprocess.run(
            ["paseo", "ls", "--global", "--json"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if p.returncode != 0 or not (p.stdout or "").strip():
            return []
        agents = json.loads(p.stdout)
        if not isinstance(agents, list):
            return []
        return [
            a
            for a in agents
            if isinstance(a, dict)
            and str(a.get("status") or "").lower() in ("running", "initializing")
        ]
    except Exception:
        return []


def _find_running_for_campaign(
    running_agents: list[dict[str, Any]],
    campaign_id: str,
    route_slug: str = "",
) -> dict[str, Any] | None:
    for a in running_agents:
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        lbl_cid = str(labels.get("research.campaign") or "")
        lbl_route = str(labels.get("research.route") or "")
        name = str(a.get("name") or "")
        if route_slug:
            if lbl_cid == campaign_id and lbl_route == route_slug:
                return a
            if campaign_id in name and route_slug in name:
                return a
        else:
            if lbl_cid == campaign_id and not lbl_route:
                return a
            if campaign_id in name and "组会" not in name and "终止审查" not in name:
                return a
    return None


def _discover_group_campaigns(
    *,
    campaigns: list[str] | None,
    group: str,
    include_pilots: bool,
    campaigns_root: Path,
    lc_store: LifecycleStore,
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(cid: str) -> None:
        cid = cid.strip()
        if cid and cid not in seen:
            seen.add(cid)
            ordered.append(cid)

    if campaigns:
        for cid in campaigns:
            _add(cid)

    g = (group or "").strip().lower()
    if g in CAMPAIGN_GROUPS:
        for cid in CAMPAIGN_GROUPS[g]:
            _add(cid)
    elif g == "all-active":
        if campaigns_root.exists():
            for child in sorted(campaigns_root.iterdir()):
                if not child.is_dir() or child.name.startswith("_") or child.name == "overleaf_rss2027":
                    continue
                runnable, st, _ = lc_store.is_runnable(child.name)
                if runnable:
                    _add(child.name)

    if include_pilots and campaigns_root.exists():
        for child in sorted(campaigns_root.iterdir()):
            if not child.is_dir() or child.name.startswith("_"):
                continue
            runnable, st, _ = lc_store.is_runnable(child.name)
            if runnable and st == "PILOT":
                _add(child.name)

    return ordered


def _build_single_campaign_worker_prompt(
    *,
    campaign_id: str,
    title: str,
    is_tier1: bool,
    lc_state: str,
    campaigns_root: Path,
) -> str:
    cdir = campaigns_root / campaign_id
    tier_tag = "Tier-1 优先冲门禁线（优先保障 GPU 算力）" if is_tier1 else "常规活跃科研线"
    pilot_note = (
        "\n- **PILOT 试水模式**：本课题处于 `PILOT` 状态，直接在真实公开官方测评上做 1–2 轮最小可证伪 Fast-Probe 验证（单 seed + 代表任务）；通过则报告建议转 `ACTIVE`，证伪则跑 `lifecycle check --review --apply`。"
        if lc_state == "PILOT"
        else ""
    )
    return f"""【真·并行科研独立 Worker｜{title}（`{campaign_id}`）】
- **身份与优先级**：你是 `GPT-6.2 Astra` 独立单课题并行执行官（{tier_tag}）。你只负责 `{campaign_id}` 这一条课题，**严禁涉足论文写作/润色/翻译**（写作与汇报均由 Gemini 4 Neon 负责）。{pilot_note}
- **核心规范**：严格遵守 `/home/drover/.agents/synced-user-skills/research-loop/SKILL.md`（v2）、`/home/drover/embodied/_docs/ops_rules.md` 与 `/home/drover/.claude/projects/-home-drover-embodied/memory/auto-research-preferences.md`。

### 0. 起手防重入与状态检查
1. 核对 `PYTHONPATH=/opt/drover python3 -m research_engine lifecycle status {campaign_id}`；若 `runnable == false`，立即只读退出。
2. 读取 `{cdir}/handoff.md`、`{cdir}/campaign_report.md`、`{cdir}/math_framework.md`（若存在）、`{cdir}/lab_meeting_action_items.md`（参考项，不阻塞推进）与 `_idea_portfolio/latest_idea_curation.md`、`graveyard.md`。
3. 查 `PYTHONPATH=/opt/drover python3 -m research_engine gpu-lease list`，绝不重复提交本课题已在跑的同配置实验；清理已完成租约。

### 1. 王樵之核心科研打法（硬卡扣落地，不要浅度调研或单线小修）
1. **先盘内部资产 + 真·大调研底座（Stage 0）**：先查 `PROJECT_INDEX.md`、`_domain_kb/reusable_assets.json` 与已挂载的 `_domain_kb/<domain_slug>/`；若是新课题/新方向，必须先跑 `research_engine deep-survey "<主题>" --domain <slug> --min-papers 20`（Astra 并发精读 ≥20 篇跨小方向全文 + 克隆审计官方/SOTA 源码写 `code_audit.md` + Neon 汇总全景）并过 `research_engine pre-kickoff-review {cdir}` 三模型立项前红队拷问，绝不凭记忆手搓弱化版基线。
2. **倒置第 1 轮实验：先打齐「官方原版强基线 + 极简反杀基线」**：首轮必须同步跑齐官方原版基线（优先直调 `_refs/` 源码）+ 去掉核心创新壳子的极简对照（如无图/去门控/去 JVP/纯贪心/官方 SAC）；打不赢极简对照绝不进入调参泥潭，立刻证伪或换路。
3. **多路线并行赛马（L2 Parallel Racing）**：若当前处于探索分岔点或单一路径连续 ≥2 轮停滞，**禁止继续单线微调**——调用 `research_engine ideate {cdir}` 并在独立实验目录/worktree 或用 `research_engine race {cdir} --routes ...` 拉起 2–3 条本质不同的路线并行赛马。
4. **先快后全漏斗（Fast-Probe → Full-Scale）**：
   - 探索筛路期：在真实公开官方测评内，先用 1–2 个高区分度代表任务 + **单 seed** + 热启动/单卡多进程（`--mode shared-self`）快速打穿上限、淘汰弱路线；
   - 胜出冲门禁期：代表任务正面打赢极简反杀基线与同口径强外部基线后，全非 H 池多卡并发（`--mode exclusive`，单课题可占 4–8 卡）补齐全任务套件 + ≥3–5 独立种子 + 完整消融。
5. **异常分自动样本级验真（Anti-Fake-Score）**：首轮出分或出现异常高/低分时，先查独立样本分母、单帧可见性/数据泄漏、失败样本分桶，仿真/视觉任务必须跑 `research_engine visual-check` 或渲染截帧并用 `read_file` 看图核查真实动力学与穿模。

### 2. 算力合规、代码级硬卡扣与 90–110 分钟优雅接力
- **Stage-0.5 协议硬门禁 & 论文冻结锁**：开跑大规模多卡实验前跑 `PYTHONPATH=/opt/drover python3 -m research_engine protocol-check {cdir}`（代码级拦截无大调研/缺极简基线的新课题）；改代码后跑单轮 `research_engine code-check`。若存在 `{cdir}/paper_freeze.json`，**绝对禁止启动任何写稿或生成 `paper_out`**。
- **全非 H 池租卡 + 强制优先 `gpu-lease run` 自动绑 PID**：仅禁 H 卡（`H20*`/`H200*`）、`5090-16..19` 与非 `1–6` `5090D`；绝不与非 `wqz` 他人叠卡；全池留 4 空卡给同事。**优先使用 `research_engine gpu-lease run --campaign {campaign_id} --arm <arm_id> --remote-cmd "..."`** 自动绑定远端 PID；若手动 `acquire` 必须在 30 分钟内 `set-pid`，否则将被看门狗自动回收。编译缓存指向 `/dev/shm/wqz_cache`，`4090-2` 禁扫 `/mnt/*`。
- **双重门控止损**：若核心假设正面证伪或连续 3 轮无显著增益且已排错，跑 `research_engine lifecycle check {campaign_id} --review --apply`。
- **优雅收口（≤90–110 min 或上下文 ≤250k）**：更新纯中文大白话 `campaign_report.md` 与精简版 `handoff.md`（**控制在 ≤4 KB**，只留当前冻结最优分、在跑 PID 与下一步断点），执行 `PYTHONPATH=/opt/drover python3 -m research_engine sync-cards` 后优雅退出。平时静默不发飞书，严禁把未过门禁的半成品写进论文或发私聊。
"""


def _build_route_worker_prompt(
    *,
    campaign_id: str,
    title: str,
    route_slug: str,
    route_desc: str,
    route_dir: Path,
    campaigns_root: Path,
    worktree_dir: Path | None,
) -> str:
    cdir = campaigns_root / campaign_id
    wt_note = (
        f"\n- **隔离代码工作区（git worktree）**：`{worktree_dir}`（请仅在此目录内修改实验代码，严禁覆盖主分支或他路代码）。"
        if worktree_dir
        else f"\n- **隔离实验输出目录**：`{route_dir}`（请所有新脚本、日志、checkpoint 与 JSON 均写入此隔离目录，绝不覆盖主线基线）。"
    )
    return f"""【单课题多路线并行赛马 Worker｜{title}（`{campaign_id}`）· 路线 `{route_slug}`】
- **路线命题**：{route_desc}{wt_note}
- **执行角色**：`GPT-6.2 Astra`（纯 Fast-Probe 路线冲锋与实证验证，严禁写论文）。

### 本路线的硬性执行合同（Fast-Probe → Anti-Fake-Score）
1. **先读上下文**：读取 `{cdir}/campaign.yaml`、`{cdir}/campaign_report.md`、`handoff.md`（以及可选的 `{cdir}/math_framework.md`），锁定官方评测脚本、封存基线 A（严禁修改原版评测口径）。
2. **Fast-Probe 快筛打法**：
   - 在真实公开官方测评中选取 1–2 个高区分度代表任务 + **单随机种子** + 热启动（复用已有数据集与公共预训练缓存），优先在全非 H 池抢卡并发（`gpu-lease acquire --campaign {campaign_id} --arm race_{route_slug}`，拿锁后立即 `set-pid`，结束 `release`）；
   - 改代码后仅做单轮 `research_engine code-check` 防低级必炸 bug，不循环修代码拖延跑实验。
3. **异常分样本级验真（Anti-Fake-Score）**：出分后立刻核查独立分母、标签/状态泄漏、失败样本分桶；涉及物理/仿真/渲染必须拉截帧 `read_file` 看图。
4. **交付结构化赛马结果**：将本路线实测指标、与封存基线 A / 强外部基线的同口径对比、失败分桶、耗时与明确建议（`PROMOTE_FULL_SCALE` / `ITERATE` / `DROP`）写入 `{route_dir}/route_report.md` 与 `{route_dir}/route_metrics.json`，随后优雅退出（≤90 分钟）。
"""


def _spawn_paseo_worker(
    *,
    prompt: str,
    title: str,
    provider: str,
    model: str,
    mode: str,
    thinking: str,
    cwd: str,
    labels: dict[str, str],
) -> dict[str, Any]:
    cmd = [
        "paseo",
        "run",
        "--no-wait",
        "--provider",
        provider,
        "--model",
        model,
        "--cwd",
        cwd,
        "--title",
        title[:60],
        "--json",
    ]
    if mode:
        cmd.extend(["--mode", mode])
    if thinking:
        cmd.extend(["--thinking", thinking])
    for k, v in labels.items():
        cmd.extend(["--label", f"{k}={v}"])
    cmd.append(prompt)

    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"paseo run failed (rc={p.returncode}): {(p.stderr or p.stdout).strip()[:400]}")
    meta = json.loads(p.stdout)
    return {
        "agent_id": meta.get("id") or meta.get("agentId") or "",
        "short_id": meta.get("shortId") or "",
        "title": title[:60],
        "provider": f"{provider}/{model}",
        "cwd": cwd,
    }


def fanout_campaigns(
    *,
    campaigns: list[str] | None = None,
    group: str = "",
    include_pilots: bool = True,
    max_concurrent: int = 8,
    provider: str = "codex",
    model: str = "gpt-6.2-astra",
    mode: str = "full-access",
    thinking: str = "high",
    cwd: str = DEFAULT_WORKSPACE_CWD,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fan out independent parallel Paseo workers (1 worker per runnable campaign)."""
    _, norm_provider, norm_model = validate_allowed_model("paseo", provider, model)
    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    tier1 = _load_tier1_set(portfolio_dir)

    candidates = _discover_group_campaigns(
        campaigns=campaigns,
        group=group,
        include_pilots=include_pilots,
        campaigns_root=campaigns_root,
        lc_store=lc_store,
    )
    # Sort Tier-1 first, then PILOT, then standard ACTIVE
    def _sort_key(cid: str) -> tuple[int, str]:
        _, st, _ = lc_store.is_runnable(cid)
        if cid in tier1:
            return (0, cid)
        if st == "PILOT":
            return (1, cid)
        return (2, cid)

    candidates.sort(key=_sort_key)
    running_agents = _list_running_paseo_agents()

    launched: list[dict[str, Any]] = []
    skipped_lifecycle: list[dict[str, Any]] = []
    skipped_running: list[dict[str, Any]] = []
    skipped_cap: list[str] = []
    errors: list[dict[str, Any]] = []

    active_campaign_workers = sum(
        1
        for a in running_agents
        if isinstance(a.get("labels"), dict) and a["labels"].get("research.campaign")
    )

    for cid in candidates:
        cdir = campaigns_root / cid
        if not cdir.exists():
            skipped_lifecycle.append({"campaign_id": cid, "state": "MISSING_DIR", "reason": "directory not found"})
            continue

        runnable, st, reason = lc_store.is_runnable(cid)
        if not runnable:
            skipped_lifecycle.append({"campaign_id": cid, "state": st, "reason": reason})
            continue

        existing = _find_running_for_campaign(running_agents, cid)
        if existing:
            skipped_running.append(
                {
                    "campaign_id": cid,
                    "agent_id": existing.get("id"),
                    "name": existing.get("name"),
                }
            )
            continue

        if max_concurrent > 0 and (len(launched) + active_campaign_workers) >= max_concurrent:
            skipped_cap.append(cid)
            continue

        title = _load_campaign_title(cdir)
        is_t1 = cid in tier1
        prompt = _build_single_campaign_worker_prompt(
            campaign_id=cid,
            title=title,
            is_tier1=is_t1,
            lc_state=st,
            campaigns_root=campaigns_root,
        )
        worker_title = f"并行科研｜{title[:26]}｜{cid[:22]}"
        labels = {
            "research.campaign": cid,
            "research.mode": "parallel-fanout",
            "research.tier": "tier1" if is_t1 else st.lower(),
        }
        if dry_run:
            launched.append(
                {
                    "campaign_id": cid,
                    "title": worker_title[:60],
                    "tier1": is_t1,
                    "state": st,
                    "provider": f"{norm_provider}/{norm_model}",
                    "dry_run": True,
                }
            )
            continue

        try:
            meta = _spawn_paseo_worker(
                prompt=prompt,
                title=worker_title,
                provider=norm_provider,
                model=norm_model,
                mode=mode,
                thinking=thinking,
                cwd=cwd,
                labels=labels,
            )
            meta.update({"campaign_id": cid, "tier1": is_t1, "state": st})
            launched.append(meta)
        except Exception as exc:
            errors.append({"campaign_id": cid, "error": str(exc)})

    report = {
        "schema": "research-parallel-fanout/v1",
        "timestamp_cst": _now_cst_str(),
        "group": group or "explicit",
        "dry_run": dry_run,
        "provider": f"{norm_provider}/{norm_model}",
        "max_concurrent": max_concurrent,
        "running_campaign_workers_before": active_campaign_workers,
        "candidates_total": len(candidates),
        "launched_count": len(launched),
        "launched": launched,
        "skipped_running": skipped_running,
        "skipped_lifecycle": skipped_lifecycle,
        "skipped_cap": skipped_cap,
        "errors": errors,
    }
    return report


def _parse_route_specs(campaign_dir: Path, routes_arg: str) -> list[tuple[str, str]]:
    """Parse `--routes 'slug:desc;slug2:desc2'` or fall back to ideation_latest.json."""
    specs: list[tuple[str, str]] = []
    if (routes_arg or "").strip():
        raw_items = [x.strip() for x in re.split(r"[;\n]+", routes_arg) if x.strip()]
        if len(raw_items) == 1 and "," in raw_items[0] and ":" not in raw_items[0]:
            raw_items = [x.strip() for x in raw_items[0].split(",") if x.strip()]
        for idx, item in enumerate(raw_items, 1):
            if ":" in item:
                name, desc = item.split(":", 1)
                specs.append((_slugify(name), desc.strip() or name.strip()))
            else:
                specs.append((_slugify(item) or f"route_{idx}", item))
        return specs

    # Auto-load from latest multi-model ideation artifact if present
    for fname in ("ideation_latest.json", "latest_ideation.json"):
        p = campaign_dir / fname
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                arms = data.get("arms") or data.get("candidates") or []
                for idx, arm in enumerate(arms[:4], 1):
                    if not isinstance(arm, dict):
                        continue
                    rname = _slugify(str(arm.get("arm_name") or arm.get("id") or f"route_{idx}"))
                    desc = str(
                        arm.get("hypothesis")
                        or arm.get("single_change")
                        or arm.get("summary")
                        or arm.get("title")
                        or rname
                    ).strip()
                    specs.append((rname, desc))
                if specs:
                    return specs
            except Exception:
                pass
    return specs


def _ensure_route_worktree(repo_dir: Path, campaign_id: str, route_slug: str) -> Path | None:
    if not (repo_dir / ".git").exists():
        return None
    wt_root = repo_dir.parent / f"{repo_dir.name}-race-{_slugify(campaign_id)[:18]}-{route_slug[:18]}"
    if wt_root.exists():
        return wt_root
    branch = f"race/{_slugify(campaign_id)[:20]}/{route_slug[:20]}"
    p = subprocess.run(
        ["git", "-C", str(repo_dir), "worktree", "add", "-B", branch, str(wt_root), "HEAD"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if p.returncode != 0:
        return None
    return wt_root


def race_routes(
    campaign_dir: Path,
    *,
    routes_arg: str = "",
    repo_dir: Path | None = None,
    max_routes: int = 4,
    provider: str = "codex",
    model: str = "gpt-6.2-astra",
    mode: str = "full-access",
    thinking: str = "high",
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Launch 2-4 orthogonal route workers in parallel for one campaign."""
    _, norm_provider, norm_model = validate_allowed_model("paseo", provider, model)
    campaign_dir = campaign_dir.resolve()
    campaign_id = campaign_dir.name
    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    runnable, st, reason = lc_store.is_runnable(campaign_id)
    if not runnable and not dry_run:
        return {
            "schema": "research-route-race/v1",
            "campaign_id": campaign_id,
            "blocked": True,
            "state": st,
            "reason": reason,
        }

    specs = _parse_route_specs(campaign_dir, routes_arg)[: max(1, min(max_routes, 6))]
    if not specs:
        raise ValueError(
            "No routes provided and no ideation_latest.json found. Pass --routes 'r1:desc;r2:desc' or run `research_engine ideate` first."
        )

    title = _load_campaign_title(campaign_dir)
    running_agents = _list_running_paseo_agents()
    launched: list[dict[str, Any]] = []
    skipped_running: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for rslug, rdesc in specs:
        existing = _find_running_for_campaign(running_agents, campaign_id, route_slug=rslug)
        if existing:
            skipped_running.append({"route": rslug, "agent_id": existing.get("id"), "name": existing.get("name")})
            continue

        rdir = campaign_dir / "routes" / rslug
        wt_dir: Path | None = None
        if not dry_run:
            rdir.mkdir(parents=True, exist_ok=True)
            if repo_dir is not None:
                wt_dir = _ensure_route_worktree(repo_dir, campaign_id, rslug)

        prompt = _build_route_worker_prompt(
            campaign_id=campaign_id,
            title=title,
            route_slug=rslug,
            route_desc=rdesc,
            route_dir=rdir,
            campaigns_root=campaigns_root,
            worktree_dir=wt_dir,
        )
        worker_title = f"赛马｜{title[:16]}[{rslug[:14]}]｜{campaign_id[:16]}"
        worker_cwd = str(wt_dir) if wt_dir else (str(repo_dir) if repo_dir else DEFAULT_WORKSPACE_CWD)
        labels = {
            "research.campaign": campaign_id,
            "research.route": rslug,
            "research.mode": "route-race",
        }
        if dry_run:
            launched.append(
                {
                    "route": rslug,
                    "desc": rdesc,
                    "title": worker_title[:60],
                    "route_dir": str(rdir),
                    "cwd": worker_cwd,
                    "dry_run": True,
                }
            )
            continue

        try:
            meta = _spawn_paseo_worker(
                prompt=prompt,
                title=worker_title,
                provider=norm_provider,
                model=norm_model,
                mode=mode,
                thinking=thinking,
                cwd=worker_cwd,
                labels=labels,
            )
            meta.update({"route": rslug, "desc": rdesc, "route_dir": str(rdir)})
            launched.append(meta)
        except Exception as exc:
            errors.append({"route": rslug, "error": str(exc)})

    result = {
        "schema": "research-route-race/v1",
        "timestamp_cst": _now_cst_str(),
        "campaign_id": campaign_id,
        "dry_run": dry_run,
        "provider": f"{norm_provider}/{norm_model}",
        "routes_requested": len(specs),
        "launched_count": len(launched),
        "launched": launched,
        "skipped_running": skipped_running,
        "errors": errors,
    }
    if not dry_run:
        race_log = campaign_dir / "routes" / "latest_race.json"
        race_log.parent.mkdir(parents=True, exist_ok=True)
        race_log.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
