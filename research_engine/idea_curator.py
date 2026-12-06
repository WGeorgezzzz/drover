"""Long-running Automated Idea Curation & Cross-Campaign Portfolio Reorganization.

Strict 3-model allowlist & role matrix (2026-12-05, MiniMax M4 removed):
- Ideation & reorganization proposals: Gemini 4 Neon + GPT-6.2 Astra + Antigravity Claude Opus 5.5 (auto-fallback to CC Opus 5.5)
- Synthesis: Gemini 4 Neon
- Critical review gate (ALL 3 models): Gemini 4 Neon + GPT-6.2 Astra + Antigravity Claude Opus 5.5 (fallback CC)
  - Termination / demotion quorum: >= 2/3 valid votes (min 2 valid votes, i.e. 2/3, 3/3, or 2/2)
  - Auto-pilot new high-impact idea: unanimous 3/3 APPROVE -> registered as PILOT (1-2 round minimal falsifiable test before creating a cron)
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .deep_survey import sync_reusable_assets_registry
from .lifecycle import (
    DEFAULT_STATE_DB,
    LifecycleStore,
    NON_GRAVEYARD_STOPPED_STATES,
    execute_lifecycle_transition,
    register_pilot_idea,
)
from .status_card import (
    build_status_card,
    load_portfolio_tiers,
    read_head_and_tail,
    sync_all_status_cards,
)
from .thinker import parse_model_spec, run_thinker

CST = timezone(timedelta(hours=8))

DEFAULT_CAMPAIGNS_ROOT = Path("/home/drover/embodied/docs/research_campaigns")
DEFAULT_PORTFOLIO_DIR = DEFAULT_CAMPAIGNS_ROOT / "_idea_portfolio"

CURATOR_IDEATION_MODELS: tuple[tuple[str, str, str], ...] = (
    (
        "全局视角与跨线融合（Gemini 4 Neon）",
        "antigravity:gemini-4-neon",
        "从全局实验现象发现跨线统一规律，把零散小实验合并升维成顶会旗舰命题，并规划真实场景升级路线。",
    ),
    (
        "数理本质与硬核基准审查（GPT-6.2 Astra）",
        "codex:gpt-6.2-astra",
        "从第一性原理与数学/物理本质切入，指出哪些命题停留在玩具基准或小修小补，给出可证伪的核心机理抽象与强基线验证设计。",
    ),
    (
        "逆向质疑与命题拔高（Claude Opus 5.5）",
        "antigravity:claude-opus-5-5",
        "扮演严苛顶会 Area Chair，果断挑出格局偏小、过早拆篇或存在未解反证的路线，提出大胆而扎实的重组织、减法归因或止损冻结建议。",
    ),
)

CURATOR_REVIEW_MODELS: tuple[tuple[str, str, str], ...] = (
    (
        "全局实证与跨线复核员（Gemini 4 Neon）",
        "antigravity:gemini-4-neon",
        "核查跨线合并与止损建议是否和真实实验证据一致，防止误伤好结果/暂停资产或遗漏真正死路。",
    ),
    (
        "数理本质与统计复核员（GPT-6.2 Astra）",
        "codex:gpt-6.2-astra",
        "从第一性原理与统计显著性复核每条合并、升维、止损与新命题的可证伪性，拦截水提案。",
    ),
    (
        "命题格局与反证复核员（Claude Opus 5.5）",
        "antigravity:claude-opus-5-5",
        "审查整份 Idea 整理提案：拦截空洞大词、无实证支撑的强行合并或频繁折腾换方向，只放行真正基于实验结果的硬核重组。",
    ),
)

IGNORE_DIR_PREFIXES = ("_", ".", "overleaf_")


def _now_cst() -> datetime:
    return datetime.now(CST)


def _read_snippet(path: Path, max_chars: int = 1600, *, head_and_tail: bool = False) -> str:
    if not path.is_file():
        return ""
    if head_and_tail:
        head = max(300, max_chars // 3)
        tail = max(400, max_chars - head)
        return read_head_and_tail(path, head_chars=head, tail_chars=tail)
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()[:max_chars]
    except Exception:
        return ""


def _extract_title(cdir: Path) -> str:
    for fname in ("campaign_report.md", "infra_report.md", "handoff.md", "status_map.md"):
        p = cdir / fname
        if p.is_file():
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines()[:15]:
                s = line.strip()
                if s.startswith("# "):
                    return s[2:].strip()
    return cdir.name


def collect_portfolio_snapshots(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    *,
    active_days: int = 10,
    max_campaigns: int = 30,
    lc_records: dict[str, Any] | None = None,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
) -> list[dict[str, Any]]:
    """Scan truly active/pilot research campaigns (excluding archived/completed/terminated stubs)
    and build complete head+tail empirical snapshots backed by `status_card.json`."""
    root = Path(campaigns_root)
    if not root.is_dir():
        return []

    lc_map = lc_records or {}
    tier_map = load_portfolio_tiers(portfolio_dir)
    cutoff_ts = (_now_cst() - timedelta(days=active_days)).timestamp()
    entries: list[tuple[int, bool, float, Path]] = []

    stopped_states = set(NON_GRAVEYARD_STOPPED_STATES) | {"TERMINATED_FALSIFIED"}

    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if any(child.name.startswith(pref) for pref in IGNORE_DIR_PREFIXES):
            continue
        st = str((lc_map.get(child.name) or {}).get("state") or "").upper()
        # Non-active states are passed in `lifecycle_summary`; do NOT waste active scan slots on them
        if st in stopped_states:
            continue
        has_yaml = (child / "campaign.yaml").is_file()
        rich_files = [
            child / "campaign_report.md",
            child / "infra_report.md",
            child / "handoff.md",
            child / "unified_empirical_evidence.md",
            child / "adversarial_review_synthesis.md",
            child / "review_4models_zh.md",
            child / "prewrite_gate_report.json",
            child / "latest_lab_meeting.md",
        ]
        status_file = child / "status_map.md"
        rich_mtimes = [p.stat().st_mtime for p in rich_files if p.is_file()]
        all_mtimes = list(rich_mtimes) + ([status_file.stat().st_mtime] if status_file.is_file() else [])
        if not all_mtimes:
            continue
        # Skip legacy stub directories without campaign.yaml and without rich reports
        if not has_yaml and not rich_mtimes:
            continue
        has_rich = bool(rich_mtimes)
        sort_m = max(rich_mtimes) if has_rich else max(all_mtimes)
        latest_m = max(all_mtimes)
        if latest_m >= cutoff_ts or (has_yaml and has_rich):
            tier_rank = 2 if tier_map.get(child.name) == "tier1_priority" else (1 if has_yaml else 0)
            entries.append((tier_rank, has_rich, sort_m, child))

    # Prioritize Tier-1 priority campaigns, then campaign.yaml-backed active lines, then most recent
    entries.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    snapshots: list[dict[str, Any]] = []
    for _tier_rank, has_rich, sort_m, cdir in entries[:max_campaigns]:
        updated_cst = datetime.fromtimestamp(sort_m, CST).strftime("%Y-%m-%d %H:%M CST")
        card = build_status_card(cdir, lc_record=lc_map.get(cdir.name), tier_map=tier_map)
        if has_rich:
            report_excerpt = (
                _read_snippet(cdir / "campaign_report.md", 2600, head_and_tail=True)
                or _read_snippet(cdir / "infra_report.md", 2200, head_and_tail=True)
                or _read_snippet(cdir / "status_map.md", 800, head_and_tail=True)
            )
            handoff_excerpt = _read_snippet(cdir / "handoff.md", 1200, head_and_tail=True)
            review_excerpt = (
                _read_snippet(cdir / "latest_lab_meeting.md", 1200, head_and_tail=True)
                or _read_snippet(cdir / "adversarial_review_synthesis.md", 1200, head_and_tail=True)
                or _read_snippet(cdir / "review_4models_zh.md", 1200, head_and_tail=True)
                or _read_snippet(cdir / "prewrite_gate_report.json", 1200)
            )
            evidence_excerpt = _read_snippet(cdir / "unified_empirical_evidence.md", 1200, head_and_tail=True)
        else:
            report_excerpt = _read_snippet(cdir / "status_map.md", 650, head_and_tail=True)
            handoff_excerpt = ""
            review_excerpt = ""
            evidence_excerpt = ""
        snapshots.append(
            {
                "campaign_id": cdir.name,
                "title": card.get("title_zh") or _extract_title(cdir),
                "priority_tier": card.get("priority_tier", "standard"),
                "benchmark_origin": card.get("benchmark_origin", "unspecified"),
                "latest_section": card.get("latest_section_heading", ""),
                "prewrite_gate_status": card.get("prewrite_gate_status", ""),
                "protocol_check_status": card.get("protocol_check_status", ""),
                "latest_lab_meeting": card.get("latest_lab_meeting", ""),
                "has_rich_report": has_rich,
                "updated_cst": updated_cst,
                "has_paper_draft": bool(card.get("has_paper_draft")),
                "report_excerpt": report_excerpt,
                "handoff_excerpt": handoff_excerpt,
                "review_excerpt": review_excerpt,
                "evidence_excerpt": evidence_excerpt,
            }
        )
    return snapshots


def _is_template_placeholder(obj: Any) -> bool:
    if not isinstance(obj, dict) or not obj:
        return True
    diag = str(obj.get("portfolio_diagnosis_zh") or "").strip()
    if not diag or "3-5句坦诚客观的全局诊断" in diag or diag == "...":
        return True
    merges = obj.get("merge_and_elevate") or []
    if isinstance(merges, list) and merges:
        first = merges[0]
        if isinstance(first, dict) and (
            first.get("new_flagship_title_zh") == "..."
            or first.get("source_campaigns") == ["id1", "id2"]
        ):
            return True
    return False


def _build_ideation_prompt(
    snapshots: list[dict[str, Any]],
    prev_curation_md: str,
    graveyard_md: str,
    lifecycle_summary: dict[str, Any],
    role_name: str,
    role_focus: str,
) -> str:
    snaps_raw = json.dumps(snapshots, ensure_ascii=False, indent=2)
    compact_snaps = snaps_raw if len(snaps_raw) <= 140000 else json.dumps(snapshots, ensure_ascii=False, separators=(",", ":"))[:140000]
    prev_ctx = (prev_curation_md or "").strip()[:3200]
    grave_ctx = (graveyard_md or "").strip()[:4500]
    lc_ctx = json.dumps(lifecycle_summary, ensure_ascii=False, indent=2)[:8000]
    return (
        f"你现在担任自动科研组合的首席研究架构师（{role_name}）。\n"
        f"你的视角侧重：{role_focus}\n\n"
        "## 核心使命（分轨定位：聚焦大方向格局、跨线升维与反过度收缩，不沉迷细节协议挑刺）\n"
        "定期通盘审视当前全部活跃科研课题的**大方向科学价值、真实实验反常、跨线互补潜力与基准真实性**。\n"
        "**反过度收缩警报（极其重要！）**：严密检查是否有课题为了迎合前期协议审计，把原本有价值的大科学问题越砍越窄、退化成了“纯工程卫生检查/单参数微调清单”。遇到这类课题不要一棍子打死，而应在 `merge_and_elevate` 或诊断中指出如何帮它重新把大命题立起来！具体协议参数/种子数等细节留给 `protocol-check`，不要在组合层拿细枝末节否决有潜力的大方向。\n"
        "**第一铁律（一开始就在真实公开官方测评上走）**：任何课题从第 1 轮起就必须直接跑**公开真实官方测评与官方标准脚本**（除非该领域客观上不存在现成公开测评且在 `campaign.yaml` 中写清了 `custom_benchmark_justification`）。凡发现明明有成熟公开基准却自造“某某风格”合成测试集或轻量化玩具环境的课题，必须立刻在 `graduate_from_toy` 中强制切换为真实公开官方基准！\n"
        "**极其重要的防误伤红线**：之前停下来的课题**绝不代表全部坏了**！很多停下的分支可能是「已经跑出好结果阶段收口（`COMPLETED_ARCHIVE`）」「暂时暂停未坏（`PAUSED_KEEP`）」或「有价值的工程/评测工具底座（`DEMOTE_TO_INFRA`）」。**只有经过实证证伪或排错后仍连续无增益的死路，才可标为 `STOP_FALSIFIED`**（进入负结论墓碑），并必须列出其中没坏、可复用的代码/数据资产。\n"
        "请只依据下方真实快照做客观、锋利的判断（严禁空洞套话，严禁把下方墓碑库中已证伪的思路换皮重提，除非给出攻克原死因的新机理），输出四类可落地的重组织判断：\n"
        "1. `merge_and_elevate`：哪些分散的小课题存在互补实证/理论，应**基于已有实验结果合并升维**成一个真正解决具身智能/机器人/AI 核心难题的旗舰主线；\n"
        "2. `graduate_from_toy`：立刻清查任何仍在跑自造合成/玩具基准的课题，直接点名其必须切换到的**真实公开官方测评与官方评测脚本**（不得再默许“先在自造玩具上跑”）；\n"
        "3. `prune_or_freeze`：按准确状态分类处理——`FREEZE_PAPER`（仅冻结不成熟草稿继续做实验）、`PAUSED_KEEP`（暂时停下但代码/思路未坏，不进墓碑）、`COMPLETED_ARCHIVE`（已有好结果收口或并入旗舰，不进墓碑）、`DEMOTE_TO_INFRA`（降级为共享工具/评测底座，不进墓碑）、`STOP_FALSIFIED`（经实证证伪或停滞确认真不行，自动止损进墓碑）；每项附 `reusable_assets` 字符串数组；\n"
        "4. `new_high_impact_ideas`：从近期实验暴露的真实反常现象中，提炼 0–2 个真正有长期科学意义的新大命题（宁缺毋滥；**相似去重铁律**：凡与现有活跃主线高度相似的改进/子假说，严禁另起重复新课题，应直接归入原主线或 `merge_and_elevate` 共享同一代码线，只对与现有所有主线均不重叠的新方向单立 `PILOT`；`minimal_falsifiable_test` 必须直接指定**真实公开官方测评与强外部基线**，直接调用空闲非 H 机群 GPU 并行验证，严禁自造玩具基准试水）。\n\n"
        "重要约束：**严禁调用任何工具、终端命令或浏览文件系统**，仅依据下文提供的完整快照直接推理并输出最终 JSON。\n\n"
        f"## 负结论墓碑库（已证伪死路，禁止换壳重踩）\n{grave_ctx or '（暂无已证伪条目）'}\n\n"
        f"## 当前已登记生命周期状态\n{lc_ctx}\n\n"
        f"## 上一期 Idea 整理摘要（避免无增量重复刷屏）\n{prev_ctx or '（首次运行，无历史记录）'}\n\n"
        f"## 当前全部活跃课题真实快照（共 {len(snapshots)} 个，完整未截断）\n{compact_snaps}\n\n"
        "请严格返回单一 fenced ```json 块（不要原样复制示例占位符），字段结构要求如下：\n"
        "- `portfolio_diagnosis_zh`: 字符串，3-5句坦诚客观的全局诊断\n"
        "- `merge_and_elevate`: 数组，每项含 `new_flagship_title_zh`, `source_campaigns` (字符串数组), `big_problem_zh`, `empirical_anchors_zh`, `target_venue`, `next_experiments` (字符串数组)\n"
        "- `graduate_from_toy`: 数组，每项含 `campaign_id`, `current_toy_limit_zh`, `target_real_benchmark_zh`, `upgrade_steps` (字符串数组)\n"
        "- `prune_or_freeze`: 数组，每项含 `campaign_id`, `action` (`FREEZE_PAPER` / `PAUSED_KEEP` / `COMPLETED_ARCHIVE` / `DEMOTE_TO_INFRA` / `STOP_FALSIFIED`), `reason_zh`, `reusable_assets` (字符串数组)\n"
        "- `new_high_impact_ideas`: 0-2 项数组，每项含 `campaign_slug` (简短英文slug), `title_zh`, `core_question_zh`, `triggered_by_evidence`, `minimal_falsifiable_test`\n"
    )


def _assign_item_ids(synthesized: dict[str, Any]) -> list[dict[str, Any]]:
    """Assign deterministic item_ids (M1.., G1.., P1.., N1..) for per-item independent voting."""
    catalog: list[dict[str, Any]] = []
    section_specs = (
        ("merge_and_elevate", "M", "new_flagship_title_zh"),
        ("graduate_from_toy", "G", "campaign_id"),
        ("prune_or_freeze", "P", "campaign_id"),
        ("new_high_impact_ideas", "N", "title_zh"),
    )
    for key, prefix, label_key in section_specs:
        items = list(synthesized.get(key) or [])
        for idx, it in enumerate(items, 1):
            if not isinstance(it, dict):
                continue
            iid = f"{prefix}{idx}"
            it["item_id"] = iid
            label = str(it.get(label_key) or it.get("campaign_id") or it.get("title_zh") or iid)[:80]
            if key == "prune_or_freeze" and it.get("action"):
                label = f"{label} ({it.get('action')})"
            catalog.append({"item_id": iid, "section": key, "label": label})
    return catalog


def _tally_item_votes(
    catalog: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    *,
    total_reviewers: int = 3,
) -> dict[str, dict[str, Any]]:
    """Compute independent per-item quorum so one disputed item never blocks unrelated valid items."""
    valid_revs = [rv for rv in reviews if rv.get("verdict") != "ERROR"]
    tallies: dict[str, dict[str, Any]] = {}
    for entry in catalog:
        iid = entry["item_id"]
        sec = entry["section"]
        votes_by_model: dict[str, str] = {}
        reasons: list[str] = []
        approve = 0
        revise = 0
        reject = 0
        for rv in valid_revs:
            iv_map = rv.get("item_votes") or {}
            raw_entry = iv_map.get(iid) if isinstance(iv_map, dict) else None
            if isinstance(raw_entry, dict):
                v = str(raw_entry.get("vote") or "").strip().upper()
                rsn = str(raw_entry.get("reason_zh") or "").strip()
            elif isinstance(raw_entry, str):
                v = raw_entry.strip().upper()
                rsn = ""
            else:
                # Fail-closed fallback: only count APPROVE if reviewer gave overall APPROVE
                v = "APPROVE" if rv.get("verdict") == "APPROVE" else "REVISE"
                rsn = ""
            if v not in ("APPROVE", "REVISE", "REJECT"):
                v = "REVISE"
            votes_by_model[str(rv.get("model_used") or rv.get("model_spec") or rv.get("role"))] = v
            if v == "APPROVE":
                approve += 1
            elif v == "REJECT":
                reject += 1
            else:
                revise += 1
            if rsn:
                reasons.append(f"{rv.get('role','')}: {rsn}")
        n_valid = len(valid_revs)
        # Balanced quorum across all categories (including new PILOT ideas): >=2 valid votes & >=2/3 APPROVE.
        # Prevents "easy to freeze (2/3), nearly impossible to launch new exploration (3/3)" asymmetry.
        passed = n_valid >= 2 and (approve * 3) >= (n_valid * 2)
        rule_zh = "新立 PILOT 需 ≥2/3 赞成" if sec == "new_high_impact_ideas" else "需 ≥2 有效票且 ≥2/3 赞成"
        tallies[iid] = {
            "item_id": iid,
            "section": sec,
            "label": entry["label"],
            "approve": approve,
            "revise": revise,
            "reject": reject,
            "valid_votes": n_valid,
            "passed": passed,
            "rule_zh": rule_zh,
            "votes_by_model": votes_by_model,
            "reasons": reasons,
        }
    return tallies


def _render_markdown(
    *,
    now_str: str,
    snapshots: list[dict[str, Any]],
    synthesized: dict[str, Any],
    reviews: list[dict[str, Any]],
    ideation_models_used: list[str],
    approved: bool,
    notify_recommended: bool,
    item_tally: dict[str, dict[str, Any]] | None = None,
) -> str:
    tally = item_tally or {}
    passed_items = [k for k, v in tally.items() if v.get("passed")]
    gate_text = (
        f"✅ 按条目独立表决已放行 {len(passed_items)}/{len(tally)} 项（其余未达门槛条目自动暂缓，互不连坐）"
        if tally and passed_items
        else (
            "✅ 通过（≥2/3 有效票达成共识）"
            if approved
            else "⚠️ 暂无条目达到独立表决门槛（全部暂缓自动执行）"
        )
    )
    lines = [
        f"# 自动科研 Idea 整理与跨线命题重组织简报（{now_str}）",
        "",
        f"- **扫描活跃课题数**：{len(snapshots)} 个",
        f"- **构思与重组织阵容**：`Gemini 4 Neon` + `GPT-6.2 Astra` + `Claude Opus 5.5`（反重力优先，无额度自动回退 CC）",
        f"- **全三模型按条目独立表决**：`Gemini 4 Neon` + `GPT-6.2 Astra` + `Claude Opus 5.5`（反重力优先，无额度自动回退 CC）",
        f"- **审查门禁结论**：{gate_text}",
        f"- **是否建议提醒负责人拍板**：{'是（存在通过表决的重大跨线重组/新立项/止损项）' if notify_recommended else '否（常规静默迭代更新）'}",
        "",
        "## 一、全局格局诊断",
        str(synthesized.get("portfolio_diagnosis_zh") or "（无）"),
        "",
    ]

    if tally:
        lines.append("## 零、按条目独立表决总表（单条通过即放行，互不连坐）")
        lines.append("| 编号 | 类别 | 条目 | 赞成/有效票 | 裁决 |")
        lines.append("|---|---|---|---|---|")
        for iid, tv in tally.items():
            verdict_badge = "✅ 通过" if tv.get("passed") else "⏸ 暂缓"
            lines.append(
                f"| `{iid}` | `{tv.get('section','')}` | {tv.get('label','')} | "
                f"{tv.get('approve',0)}/{tv.get('valid_votes',0)} | {verdict_badge} |"
            )
        lines.append("")

    merges = list(synthesized.get("merge_and_elevate") or [])
    lines.append("## 二、基于实验结果的跨线合并升维（Merge & Elevate）")
    if not merges:
        lines.append("- 本期无新增跨线合并项。")
    for idx, m in enumerate(merges, 1):
        iid = m.get("item_id") or f"M{idx}"
        tag = f" [`{iid}` {'✅通过' if tally.get(iid,{}).get('passed') else '⏸暂缓'}]" if iid in tally else ""
        srcs = " + ".join(str(x) for x in (m.get("source_campaigns") or []))
        lines.append(f"### {idx}. {m.get('new_flagship_title_zh', '未命名旗舰命题')}{tag}")
        lines.append(f"- **合并来源**：`{srcs}`")
        lines.append(f"- **解决的核心大问题**：{m.get('big_problem_zh', '')}")
        lines.append(f"- **已有实证锚点**：{m.get('empirical_anchors_zh', '')}")
        lines.append(f"- **建议目标发表**：{m.get('target_venue', '常规顶会/顶刊完整论文（standard）')}")
        for step in m.get("next_experiments") or []:
            lines.append(f"  - 下一步关键验证：{step}")
    lines.append("")

    grads = list(synthesized.get("graduate_from_toy") or [])
    lines.append("## 三、迁离玩具基准、拔高真实场景（Graduate from Toy）")
    if not grads:
        lines.append("- 本期无新增场景升级项。")
    for idx, g in enumerate(grads, 1):
        iid = g.get("item_id") or f"G{idx}"
        tag = f"[`{iid}` {'✅' if tally.get(iid,{}).get('passed') else '⏸'}] " if iid in tally else ""
        lines.append(f"- {tag}**`{g.get('campaign_id', '')}`**：当前局限为{g.get('current_toy_limit_zh', '')}；建议迁往 **{g.get('target_real_benchmark_zh', '')}**。")
        for step in g.get("upgrade_steps") or []:
            lines.append(f"  - 升级动作：{step}")
    lines.append("")

    prunes = list(synthesized.get("prune_or_freeze") or [])
    lines.append("## 四、冻结草稿 / 降级底座 / 止损项（Prune or Freeze）")
    if not prunes:
        lines.append("- 本期无新增止损/冻结项。")
    for idx, p in enumerate(prunes, 1):
        iid = p.get("item_id") or f"P{idx}"
        tag = f"[`{iid}` {'✅' if tally.get(iid,{}).get('passed') else '⏸'}] " if iid in tally else ""
        lines.append(f"- {tag}**`{p.get('campaign_id', '')}`**（`{p.get('action', '')}`）：{p.get('reason_zh', '')}")
    lines.append("")

    new_ideas = list(synthesized.get("new_high_impact_ideas") or [])
    lines.append("## 五、由实验反常催生的高价值新命题候选（宁缺毋滥）")
    if not new_ideas:
        lines.append("- 本期聚焦现有主线收口与升维，不新开分散方向。")
    for idx, ni in enumerate(new_ideas, 1):
        iid = ni.get("item_id") or f"N{idx}"
        tag = f"[`{iid}` {'✅≥2/3立PILOT' if tally.get(iid,{}).get('passed') else '⏸暂缓'}] " if iid in tally else ""
        lines.append(f"- {tag}**{ni.get('title_zh', '')}**：{ni.get('core_question_zh', '')}（触发证据：{ni.get('triggered_by_evidence', '')}；最小可证伪测试：{ni.get('minimal_falsifiable_test', '')}）")
    lines.append("")

    lines.append("## 六、三模型全员独立审查意见（Neon + 6.2 Astra + Opus 5.5）")
    if not reviews:
        lines.append("- （离线演示模式，未调用在线审查模型）")
    for rv in reviews:
        lines.append(f"### {rv['role']}（`{rv['model_used']}`）— `{rv['verdict']}`")
        lines.append(rv.get("summary_zh") or "")
        for obj in rv.get("objections") or []:
            lines.append(f"- 异议/风险：{obj}")
        lines.append("")

    lines.append("## 七、本期扫描课题索引")
    for s in snapshots:
        draft_tag = "（已有草稿）" if s.get("has_paper_draft") else ""
        lines.append(f"- `{s['campaign_id']}` — {s['title']}{draft_tag}（更新：{s['updated_cst']}）")
    lines.append("")
    return "\n".join(lines)


def run_idea_curation(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    output_dir: Path = DEFAULT_PORTFOLIO_DIR,
    *,
    active_days: int = 10,
    offline_demo: bool = False,
    auto_apply_lifecycle: bool = False,
    db_path: Path = DEFAULT_STATE_DB,
    thinker_fn: Any = None,
) -> dict[str, Any]:
    """Run one complete automated Idea Curation & Cross-Campaign Reorganization cycle."""
    runner = thinker_fn or run_thinker
    out = Path(output_dir).resolve()
    hist_dir = out / "history"
    out.mkdir(parents=True, exist_ok=True)
    hist_dir.mkdir(parents=True, exist_ok=True)

    now = _now_cst()
    now_str = now.strftime("%Y-%m-%d %H:%M CST")
    stamp = now.strftime("%Y-%m-%d_%H%M_cst")

    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=out)
    lc_records = {r["campaign_id"]: {"state": r["state"], "reason_zh": r["reason_zh"][:200]} for r in lc_store.list_all()}
    graveyard_md = _read_snippet(out / "graveyard.md", 4500)

    # Refresh lightweight status cards before scanning so head+tail & gate states are always fresh
    try:
        sync_all_status_cards(campaigns_root, db_path=db_path, portfolio_dir=out)
    except Exception:
        pass

    snapshots = collect_portfolio_snapshots(
        campaigns_root,
        active_days=active_days,
        lc_records=lc_records,
        portfolio_dir=out,
    )
    latest_md_path = out / "latest_idea_curation.md"
    prev_md = _read_snippet(latest_md_path, 3500)
    prev_json_path = out / "portfolio_decisions.json"
    prev_fp = ""
    if prev_json_path.is_file():
        try:
            prev_fp = str(json.loads(prev_json_path.read_text(encoding="utf-8")).get("decision_fingerprint") or "")
        except Exception:
            prev_fp = ""

    raw_proposals: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    unanimous_approve = False

    if offline_demo:
        synthesized = {
            "portfolio_diagnosis_zh": (
                f"离线模式共扫描 {len(snapshots)} 个课题。建议优先将分散的理论与闭环实证合并升维，"
                "将停留在玩具基准的线迁向真实复杂操作/异构机器人任务，严格区分好结果/暂停车/底座与真正证伪的死路。"
            ),
            "merge_and_elevate": [],
            "graduate_from_toy": [],
            "prune_or_freeze": [],
            "new_high_impact_ideas": [],
        }
        approved = True
        unanimous_approve = True
        notify_recommended = False
    else:
        # Stage 1: 3-model independent ideation (Neon + 6.2 Astra + Antigravity Opus 5.5 [fallback CC])
        def _ask_ideator(item: tuple[str, str, str]) -> dict[str, Any]:
            role_name, mspec, focus = item
            b, p, m = parse_model_spec(mspec, "paseo", "antigravity")
            prompt = _build_ideation_prompt(snapshots, prev_md, graveyard_md, lc_records, role_name, focus)
            try:
                res = runner(prompt, backend=b, provider=p, model=m, mode="full-access", cwd=str(out), timeout_sec=300)
                parsed = res.parsed_json if (res.parsed_json and not _is_template_placeholder(res.parsed_json)) else {}
                return {
                    "role": role_name,
                    "model_spec": mspec,
                    "model_used": res.model_id or mspec,
                    "ok": bool(parsed),
                    "proposal": parsed,
                    "raw_excerpt": (res.raw_output or "")[:600],
                }
            except Exception as exc:
                return {
                    "role": role_name,
                    "model_spec": mspec,
                    "model_used": mspec,
                    "ok": False,
                    "proposal": {},
                    "error": str(exc),
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(CURATOR_IDEATION_MODELS)) as pool:
            raw_proposals = list(pool.map(_ask_ideator, CURATOR_IDEATION_MODELS))

        # Stage 2: Gemini 4 Neon synthesis & deduplication
        valid_props = [rp for rp in raw_proposals if rp.get("ok")]
        if len(valid_props) == 1:
            synthesized = dict(valid_props[0]["proposal"])
        elif valid_props:
            synth_input = [
                {"role": rp["role"], "model_used": rp["model_used"], "proposal": rp["proposal"]}
                for rp in valid_props
            ]
            synth_prompt = (
                "你是自动科研组合的首席综合架构师（Gemini 4 Neon）。请综合下方多位独立架构师的提案，"
                "去重收敛为一份**克制、务实、可直接指导实验执行的中文重组织方案**。\n"
                "原则：1) 每条合并/升级/止损都必须有真实实验证据锚点（保留关键数字与对照口径）；"
                "2) 宁缺毋滥，不制造不必要的频繁转向；"
                "3) 默认目标投稿均为常规完整顶会/顶刊论文（standard），不默认套用 RSS 6 页短文。\n"
                "重要约束：**严禁调用任何工具、终端命令或读取文件**，仅依据下方独立提案直接输出最终 JSON。\n\n"
                f"## 各模型独立提案\n{json.dumps(synth_input, ensure_ascii=False, indent=2)[:90000]}\n\n"
                "请严格返回单一 fenced ```json 块，包含字段：`portfolio_diagnosis_zh`（字符串）、"
                "`merge_and_elevate`（数组）、`graduate_from_toy`（数组）、`prune_or_freeze`（数组）、"
                "`new_high_impact_ideas`（0-2项数组）、`has_major_actionable_change`（布尔值）。"
            )
            sb, sp, sm = parse_model_spec("antigravity:gemini-4-neon", "paseo", "antigravity")
            try:
                sres = runner(synth_prompt, backend=sb, provider=sp, model=sm, mode="full-access", cwd=str(out), timeout_sec=300)
                if sres.parsed_json and not _is_template_placeholder(sres.parsed_json):
                    synthesized = sres.parsed_json
                else:
                    synthesized = valid_props[0]["proposal"]
            except Exception:
                synthesized = valid_props[0]["proposal"]
        else:
            synthesized = {
                "portfolio_diagnosis_zh": "本期构思模型均未返回结构化 JSON，保持现有主线继续推进。",
                "merge_and_elevate": [],
                "graduate_from_toy": [],
                "prune_or_freeze": [],
                "new_high_impact_ideas": [],
                "has_major_actionable_change": False,
            }

        # Stage 3: Full 3-model PER-ITEM independent review gate (Neon + 6.2 Astra + Antigravity Opus 5.5 [fallback CC])
        item_catalog = _assign_item_ids(synthesized)
        # Build lossless-first evidence index using head+tail summaries so reviewers never see stale heads or cutoffs
        evidence_brief = [
            {
                "campaign_id": s["campaign_id"],
                "title": s["title"],
                "priority_tier": s.get("priority_tier", "standard"),
                "benchmark_origin": s.get("benchmark_origin", "unspecified"),
                "latest_section": s.get("latest_section", ""),
                "prewrite_gate_status": s.get("prewrite_gate_status", ""),
                "latest_lab_meeting": s.get("latest_lab_meeting", ""),
                "has_rich_report": s.get("has_rich_report", False),
                "has_paper_draft": s.get("has_paper_draft", False),
                "updated_cst": s.get("updated_cst", ""),
                "report_head_and_tail": (s.get("report_excerpt") or "")[:1400],
                "review_excerpt": (s.get("review_excerpt") or "")[:800],
            }
            for s in snapshots
        ]
        ev_raw = json.dumps(evidence_brief, ensure_ascii=False, indent=2)
        evidence_brief_json = ev_raw if len(ev_raw) <= 55000 else json.dumps(evidence_brief, ensure_ascii=False, separators=(",", ":"))[:55000]
        synth_raw = json.dumps(synthesized, ensure_ascii=False, indent=2)
        synth_for_review = synth_raw if len(synth_raw) <= 65000 else json.dumps(synthesized, ensure_ascii=False, separators=(",", ":"))[:65000]
        item_ids_list = [e["item_id"] for e in item_catalog]
        truncation_audit = {
            "snapshots_chars": len(json.dumps(snapshots, ensure_ascii=False)),
            "snapshots_truncated": len(json.dumps(snapshots, ensure_ascii=False)) > 140000,
            "synthesized_chars": len(synth_raw),
            "synthesized_truncated": len(synth_raw) > 65000,
            "evidence_brief_chars": len(ev_raw),
            "evidence_brief_truncated": len(ev_raw) > 55000,
        }

        def _ask_reviewer(item: tuple[str, str, str]) -> dict[str, Any] | None:
            r_role, r_spec, r_focus = item
            rb, rp, rm = parse_model_spec(r_spec, "paseo", "antigravity")
            r_prompt = (
                f"你现在担任 Idea 重组织方案的严苛独立审查员（{r_role}）。\n"
                f"审查重点：{r_focus}\n"
                "**核心审查机制：按条目独立表决（Per-Item Independent Voting）**：\n"
                "- 严禁因为某 1 条存在瑕疵就一刀切否决其他扎实条目！请对下方每一个 `item_id`（"
                f"{', '.join(item_ids_list) or '无'}）**分别独立投票**（`APPROVE` / `REVISE` / `REJECT`）并写一句话理由；\n"
                "- 特别检查项：严禁把「已出好结果阶段收口（COMPLETED_ARCHIVE）」「暂时停下未坏（PAUSED_KEEP）」或「有价值的工程/评测工具底座（DEMOTE_TO_INFRA）」误标成 `STOP_FALSIFIED` 丢进失败墓碑；只有经实证证伪或排错后仍连续无增益的死路才放行 `STOP_FALSIFIED`；\n"
                "- 对 `M*` 合并升维与 `N*` 新命题：**优先评估大方向科学价值与探索潜力**，不要因为下一轮具体实验的细枝末节（如种子数/次要超参，那些留给 `protocol-check`）就给有潜力的大方向投 `REVISE`/`REJECT`；仅当与现有活跃主线高度重叠或确系伪问题时投 `REJECT`。\n"
                "重要约束：**严禁调用任何工具、终端命令或读取文件**，仅依据下方完整未截断方案、生命周期登记表与头尾实证索引直接给出客观审查结论。\n\n"
                f"## 已登记非活跃/历史课题生命周期状态\n{json.dumps(lc_records, ensure_ascii=False, indent=2)[:8000]}\n\n"
                f"## 待审 Idea 整理与跨线重组织方案（含每条 item_id，完整未截断）\n{synth_for_review}\n\n"
                f"## 活跃课题头尾实证对照索引（共 {len(snapshots)} 个，完整未截断）\n{evidence_brief_json}\n\n"
                "请严格返回单一 fenced ```json 块，包含字段：\n"
                "- `verdict`: 整体印象（`APPROVE` / `REVISE` / `HOLD`）\n"
                "- `item_votes`: 对象，键为每个 `item_id`（必须覆盖全部条目：" + ", ".join(item_ids_list) + "），值为 `{\"vote\": \"APPROVE|REVISE|REJECT\", \"reason_zh\": \"一句话理由\"}`\n"
                "- `notify_user_recommended`: 布尔值（仅当有通过且重大的合并/新立项/止损项需汇报负责人时为 true）\n"
                "- `summary_zh`: 2-4 句客观中文审查总结\n"
                "- `objections`: 具体异议或需补充验证的缺口字符串数组，无则空数组。"
            )
            try:
                rres = runner(r_prompt, backend=rb, provider=rp, model=rm, mode="full-access", cwd=str(out), timeout_sec=240)
                pj = rres.parsed_json or {}
                raw_v = str(pj.get("verdict") or "").strip().upper()
                item_votes = pj.get("item_votes") if isinstance(pj.get("item_votes"), dict) else {}
                if raw_v not in ("APPROVE", "REVISE", "HOLD"):
                    return {
                        "role": r_role,
                        "model_spec": r_spec,
                        "model_used": rres.model_id or r_spec,
                        "verdict": "ERROR",
                        "item_votes": {},
                        "notify_user_recommended": False,
                        "summary_zh": str(pj.get("summary_zh") or (rres.raw_output or "")[:400] or "审查模型未返回合法结构化裁决"),
                        "objections": list(pj.get("objections") or []),
                    }
                return {
                    "role": r_role,
                    "model_spec": r_spec,
                    "model_used": rres.model_id or r_spec,
                    "verdict": raw_v,
                    "item_votes": item_votes,
                    "notify_user_recommended": bool(pj.get("notify_user_recommended", False)),
                    "summary_zh": str(pj.get("summary_zh") or (rres.raw_output or "")[:400]),
                    "objections": list(pj.get("objections") or []),
                }
            except Exception as exc:
                return {
                    "role": r_role,
                    "model_spec": r_spec,
                    "model_used": r_spec,
                    "verdict": "ERROR",
                    "item_votes": {},
                    "notify_user_recommended": False,
                    "summary_zh": str(exc),
                    "objections": [],
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(CURATOR_REVIEW_MODELS)) as rpool:
            reviews = [rv for rv in rpool.map(_ask_reviewer, CURATOR_REVIEW_MODELS) if rv is not None]

        valid_revs = [rv for rv in reviews if rv["verdict"] != "ERROR"]
        item_tally = _tally_item_votes(item_catalog, reviews, total_reviewers=len(CURATOR_REVIEW_MODELS))
        passed_ids = {iid for iid, tv in item_tally.items() if tv.get("passed")}
        approve_votes = sum(1 for rv in valid_revs if rv["verdict"] == "APPROVE")
        pkg_approved = len(valid_revs) >= 2 and (approve_votes * 3) >= (len(valid_revs) * 2)
        approved = bool(passed_ids) or pkg_approved
        unanimous_approve = any(
            tv.get("passed") for iid, tv in item_tally.items() if tv.get("section") == "new_high_impact_ideas"
        )
        has_major_passed = any(
            tv.get("passed")
            for tv in item_tally.values()
            if tv.get("section") in ("merge_and_elevate", "prune_or_freeze", "new_high_impact_ideas")
        )
        notify_recommended = bool(
            has_major_passed and any(rv.get("notify_user_recommended") for rv in valid_revs)
        )

    item_tally = locals().get("item_tally", {})
    lifecycle_actions_applied: list[dict[str, Any]] = []
    if auto_apply_lifecycle and not offline_demo:
        action_to_state = {
            "STOP_FALSIFIED": "TERMINATED_FALSIFIED",
            "STOP_BRANCH": "TERMINATED_FALSIFIED",
            "DEMOTE_TO_INFRA": "DEMOTED_INFRA",
            "COMPLETED_ARCHIVE": "COMPLETED",
            "PAUSED_KEEP": "PAUSED",
        }
        for idx, item in enumerate(list(synthesized.get("prune_or_freeze") or []), 1):
            if not isinstance(item, dict):
                continue
            iid = str(item.get("item_id") or f"P{idx}")
            tv = item_tally.get(iid) or {}
            if not tv.get("passed"):
                continue
            cid = str(item.get("campaign_id") or "").strip()
            act = str(item.get("action") or "").strip().upper()
            if not cid:
                continue
            if act == "FREEZE_PAPER":
                cdir = Path(campaigns_root) / cid
                if cdir.is_dir():
                    freeze_payload = {
                        "frozen": True,
                        "campaign_id": cid,
                        "item_id": iid,
                        "frozen_at_cst": now_str,
                        "actor": f"idea_curator_item_vote:{iid}",
                        "reason_zh": str(item.get("reason_zh") or "三模型审查通过 FREEZE_PAPER，待补齐证据并通过 prewrite_gate 后解冻"),
                    }
                    (cdir / "paper_freeze.json").write_text(
                        json.dumps(freeze_payload, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    lifecycle_actions_applied.append({"campaign_id": cid, "action": "FREEZE_PAPER", "ok": True, "item_id": iid})
                continue
            target_st = action_to_state.get(act, "")
            if not target_st:
                continue
            cur = lc_store.get(cid)
            if cur and str(cur.get("state") or "").upper() == target_st:
                continue
            res_t = execute_lifecycle_transition(
                cid,
                target_st,
                reason_zh=str(item.get("reason_zh") or ""),
                reusable_assets=[str(x) for x in (item.get("reusable_assets") or []) if str(x).strip()],
                votes=reviews,
                notify_feishu=(target_st != "PAUSED"),
                db_path=db_path,
                portfolio_dir=out,
                actor=f"idea_curator_item_vote:{iid}",
            )
            lifecycle_actions_applied.append(res_t)

        try:
            sync_reusable_assets_registry(db_path=db_path)
        except Exception:
            pass

        # Auto-register each new idea into PILOT independently when that specific item gets 3/3 unanimous APPROVE
        date_tag = now.strftime("%Y%m%d")
        for idx, ni in enumerate(list(synthesized.get("new_high_impact_ideas") or [])[:2], 1):
            if not isinstance(ni, dict) or not ni.get("title_zh"):
                continue
            iid = str(ni.get("item_id") or f"N{idx}")
            tv = item_tally.get(iid) or {}
            if not tv.get("passed"):
                continue
            raw_slug = str(ni.get("campaign_slug") or "").strip().lower()
            slug = re.sub(r"[^a-z0-9-]+", "-", raw_slug).strip("-")
            if not slug:
                slug = f"pilot-{hashlib.sha256(str(ni['title_zh']).encode('utf-8')).hexdigest()[:6]}"
            pilot_cid = f"{slug}-{date_tag}"
            if lc_store.get(pilot_cid) or (Path(campaigns_root) / pilot_cid).exists():
                continue
            res_p = register_pilot_idea(
                pilot_cid,
                title=str(ni.get("title_zh") or pilot_cid),
                core_question_zh=str(ni.get("core_question_zh") or ""),
                triggered_by_evidence=str(ni.get("triggered_by_evidence") or ""),
                minimal_falsifiable_test=str(ni.get("minimal_falsifiable_test") or ""),
                pilot_rounds_max=2,
                campaigns_root=campaigns_root,
                db_path=db_path,
                portfolio_dir=out,
            )
            lifecycle_actions_applied.append(res_p)

    decision_core = {
        "merge_and_elevate": synthesized.get("merge_and_elevate") or [],
        "graduate_from_toy": synthesized.get("graduate_from_toy") or [],
        "prune_or_freeze": synthesized.get("prune_or_freeze") or [],
        "new_high_impact_ideas": synthesized.get("new_high_impact_ideas") or [],
    }
    fp = hashlib.sha256(json.dumps(decision_core, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    is_new_decision = fp != prev_fp

    md_text = _render_markdown(
        now_str=now_str,
        snapshots=snapshots,
        synthesized=synthesized,
        reviews=reviews,
        ideation_models_used=[rp.get("model_used", "") for rp in raw_proposals],
        approved=approved,
        notify_recommended=bool(notify_recommended and is_new_decision),
        item_tally=item_tally,
    )

    latest_md_path.write_text(md_text, encoding="utf-8")
    hist_md_path = hist_dir / f"{stamp}.md"
    hist_md_path.write_text(md_text, encoding="utf-8")

    payload = {
        "generated_at_cst": now_str,
        "campaigns_scanned": len(snapshots),
        "approved": approved,
        "unanimous_approve": unanimous_approve,
        "notify_recommended": bool(notify_recommended and is_new_decision),
        "is_new_decision": is_new_decision,
        "decision_fingerprint": fp,
        "latest_markdown": str(latest_md_path),
        "history_markdown": str(hist_md_path),
        "truncation_audit": locals().get("truncation_audit", {"snapshots_truncated": False, "synthesized_truncated": False, "evidence_brief_truncated": False}),
        "item_tally": item_tally,
        "synthesized": synthesized,
        "raw_proposals": raw_proposals,
        "reviews": reviews,
        "lifecycle_actions_applied": lifecycle_actions_applied,
    }
    prev_json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def apply_latest_curation_decisions(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    *,
    db_path: Path = DEFAULT_STATE_DB,
    notify_feishu: bool = False,
) -> dict[str, Any]:
    """Idempotently enforce already-voted decisions in `_idea_portfolio/portfolio_decisions.json` (FREEZE_PAPER + lifecycle transitions)."""
    pdir = Path(portfolio_dir)
    dec_p = pdir / "portfolio_decisions.json"
    if not dec_p.is_file():
        return {"ok": False, "error": f"Missing {dec_p}"}
    data = json.loads(dec_p.read_text(encoding="utf-8"))
    synthesized = data.get("synthesized") or {}
    item_tally = data.get("item_tally") or {}
    reviews = data.get("reviews") or []
    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=pdir)
    now_str = _now_cst().strftime("%Y-%m-%d %H:%M CST")

    action_to_state = {
        "STOP_FALSIFIED": "TERMINATED_FALSIFIED",
        "STOP_BRANCH": "TERMINATED_FALSIFIED",
        "DEMOTE_TO_INFRA": "DEMOTED_INFRA",
        "COMPLETED_ARCHIVE": "COMPLETED",
        "PAUSED_KEEP": "PAUSED",
    }
    applied: list[dict[str, Any]] = []
    for idx, item in enumerate(list(synthesized.get("prune_or_freeze") or []), 1):
        if not isinstance(item, dict):
            continue
        iid = str(item.get("item_id") or f"P{idx}")
        tv = item_tally.get(iid) or {}
        if not tv.get("passed"):
            continue
        cid = str(item.get("campaign_id") or "").strip()
        act = str(item.get("action") or "").strip().upper()
        if not cid:
            continue
        if act == "FREEZE_PAPER":
            cdir = Path(campaigns_root) / cid
            if cdir.is_dir():
                freeze_p = cdir / "paper_freeze.json"
                freeze_payload = {
                    "frozen": True,
                    "campaign_id": cid,
                    "item_id": iid,
                    "frozen_at_cst": now_str,
                    "actor": f"apply_curation:{iid}",
                    "reason_zh": str(item.get("reason_zh") or "三模型审查通过 FREEZE_PAPER，待补齐证据并通过 prewrite_gate 后解冻"),
                }
                freeze_p.write_text(json.dumps(freeze_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                applied.append({"campaign_id": cid, "item_id": iid, "action": "FREEZE_PAPER", "freeze_file": str(freeze_p)})
            continue
        target_st = action_to_state.get(act, "")
        if not target_st:
            continue
        cur = lc_store.get(cid)
        if cur and str(cur.get("state") or "").upper() == target_st:
            applied.append({"campaign_id": cid, "item_id": iid, "action": act, "status": "already_in_target_state", "state": target_st})
            continue
        res_t = execute_lifecycle_transition(
            cid,
            target_st,
            reason_zh=str(item.get("reason_zh") or ""),
            reusable_assets=[str(x) for x in (item.get("reusable_assets") or []) if str(x).strip()],
            votes=reviews,
            notify_feishu=notify_feishu,
            db_path=db_path,
            portfolio_dir=pdir,
            actor=f"apply_curation:{iid}",
        )
        applied.append({"campaign_id": cid, "item_id": iid, "action": act, "result": res_t})

    reusable_reg = sync_reusable_assets_registry(db_path=db_path)
    return {
        "ok": True,
        "applied_at_cst": now_str,
        "applied_count": len(applied),
        "applied": applied,
        "reusable_assets_sources": reusable_reg.get("total_source_campaigns", 0),
    }
