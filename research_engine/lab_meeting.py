"""Multi-Advisor Lab Meeting Review System (`lab-meeting`).

Implements the "Student submits report -> Multi-Advisor Lab Meeting -> Chair
consolidates Action Items + Research Extensions" paradigm:
- Student (Executor, primarily GPT-6.2 Astra): runs experiments and submits a
  structured progress/anomaly report (or auto-assembled from campaign artifacts).
- Advisor Panel (Round 1, parallel independent review covering BOTH current
  research critique AND open-ended research extensions / spin-offs):
  1. Senior PI / Framing & Ambition Advisor (Claude Opus 5.5, AGY -> CC fallback)
  2. Methods & Statistical Rigor Advisor (GPT-6.2 Astra)
  3. Cross-Domain Vision & Synergy Advisor (Gemini 4 Neon)
- Chair Synthesis (Round 2, Gemini 4 Neon):
  - Resolves advisor consensus vs disagreements into a concise lab meeting memo;
  - Writes concrete next-round `lab_meeting_action_items.md` directly for Astra;
  - Appends curated spin-off/extension ideas into `_idea_portfolio/lab_meeting_extensions.md`;
  - Formats a clean human-readable Neon report for the user when noteworthy.
"""
from __future__ import annotations

import concurrent.futures
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .lifecycle import DEFAULT_STATE_DB, LifecycleStore, NON_GRAVEYARD_STOPPED_STATES
from .status_card import (
    DEFAULT_CAMPAIGNS_ROOT,
    DEFAULT_PORTFOLIO_DIR,
    build_status_card,
    format_frozen_tables_for_prompt,
    load_portfolio_tiers,
    now_cst_str,
    read_head_and_tail,
    sync_all_status_cards,
)
from .thinker import parse_model_spec, run_thinker

CST = timezone(timedelta(hours=8))

LAB_ADVISORS: tuple[tuple[str, str, str], ...] = (
    (
        "大导师 · 格局与选题指导（Claude Opus 5.5）",
        "antigravity:claude-opus-5-5",
        "站在顶会 Area Chair 与实验室 PI 视角审阅学生报告：直指核心命题够不够大、故事线是否成立、审稿人最可能怎么杀这篇文章；同时敏锐捕捉实验反常中隐藏的更大科学命题或跳出当前框框的拓展方向。",
    ),
    (
        "方法与实验导师 · 数理与统计把关（GPT-6.2 Astra）",
        "codex:gpt-6.2-astra",
        "深挖方法机理、数学推导、统计独立分母、等预算外部基线公平性与实验漏洞；给出下一轮最锋利的 2-3 个最小可证伪实验，并从机理层面提出可迁移的算法拓展建议。",
    ),
    (
        "跨方向导师 · 跨线联姻与外延拓展（Gemini 4 Neon）",
        "antigravity:gemini-4-neon",
        "结合实验室其他活跃课题与墓碑库教训，判断该研究能否与同组其他线互补合体、迁移到新场景/新任务，或延伸出高价值新分支与落地应用。",
    ),
)

VALID_MEETING_VERDICTS = frozenset({
    "KEEP_PUSHING",
    "FIX_PROTOCOL",
    "PIVOT_EXPAND",
    "READY_FOR_PREWRITE",
    "PAUSE_OR_STOP",
})


def _collect_lab_context_digest(
    campaigns_root: Path,
    *,
    exclude_cid: str,
    portfolio_dir: Path,
) -> str:
    """Compact 1-line-per-campaign lab context + graveyard titles so advisors can suggest grounded cross-line extensions."""
    lines: list[str] = []
    for child in sorted(campaigns_root.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".", "overleaf_")) or child.name == exclude_cid:
            continue
        sc = child / "status_card.json"
        if sc.is_file():
            try:
                c = json.loads(sc.read_text(encoding="utf-8"))
                st = str(c.get("lifecycle_state") or "ACTIVE")
                if st in ("ACTIVE", "PILOT"):
                    lines.append(
                        f"- `{child.name}` [{c.get('priority_tier','standard')}]: {c.get('title_zh','')} "
                        f"（最新：{c.get('latest_section_heading','')[:60]}）"
                    )
            except Exception:
                continue
    grave = portfolio_dir / "graveyard.md"
    grave_head = read_head_and_tail(grave, head_chars=1200, tail_chars=800) if grave.is_file() else ""
    out = "### 实验室其他在研课题一览（供跨线联姻与拓展参考）\n" + ("\n".join(lines[:20]) or "（暂无）")
    if grave_head:
        out += f"\n\n### 负结论墓碑库（避坑，勿换壳重踩）\n{grave_head}"
    return out


def build_student_meeting_report(
    campaign_dir: Path,
    *,
    brief_path: Path | None = None,
    lc_record: dict[str, Any] | None = None,
    tier_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Assemble the student's lab meeting submission package from campaign artifacts."""
    cdir = Path(campaign_dir).resolve()
    card = build_status_card(cdir, lc_record=lc_record, tier_map=tier_map)

    student_brief = ""
    for cand in ([brief_path] if brief_path else []) + [cdir / "meeting_brief.md", cdir / "student_report.md"]:
        if cand and cand.is_file():
            student_brief = cand.read_text(encoding="utf-8", errors="ignore").strip()[:8000]
            break

    report_path = cdir / "campaign_report.md"
    if not report_path.is_file():
        report_path = cdir / "infra_report.md"
    report_body = read_head_and_tail(report_path, head_chars=2400, tail_chars=5200) if report_path.is_file() else ""
    handoff_body = read_head_and_tail(cdir / "handoff.md", head_chars=1200, tail_chars=2400) if (cdir / "handoff.md").is_file() else ""

    # Latest frozen tables if available
    tf_cands = sorted(cdir.rglob("tables_frozen.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    frozen_tables_str = ""
    if tf_cands:
        try:
            tf_data = json.loads(tf_cands[0].read_text(encoding="utf-8"))
            frozen_tables_str = format_frozen_tables_for_prompt(tf_data, max_chars=12000)
        except Exception:
            frozen_tables_str = ""

    # Latest prewrite/protocol gate feedback
    gate_notes = ""
    for fname in ("prewrite_gate_zh.md", "protocol_check_zh.md", "adversarial_review_synthesis.md"):
        p_cands = sorted(cdir.rglob(fname), key=lambda p: p.stat().st_mtime, reverse=True)
        if p_cands:
            gate_notes += f"\n### {fname}\n{read_head_and_tail(p_cands[0], head_chars=1200, tail_chars=1800)}\n"

    prev_actions = ""
    pa = cdir / "lab_meeting_action_items.md"
    if pa.is_file():
        prev_actions = pa.read_text(encoding="utf-8", errors="ignore").strip()[:2500]

    return {
        "campaign_id": cdir.name,
        "status_card": card,
        "student_brief": student_brief,
        "report_head_and_tail": report_body,
        "handoff": handoff_body,
        "frozen_tables_excerpt": frozen_tables_str,
        "gate_notes": gate_notes[:5000],
        "previous_action_items": prev_actions,
    }


def _build_advisor_prompt(
    role_name: str,
    role_focus: str,
    student_pkg: dict[str, Any],
    lab_context: str,
) -> str:
    card = student_pkg["status_card"]
    return (
        f"你现在参加实验室组会，担任【{role_name}】。\n"
        f"你的指导风格与关注重点：{role_focus}\n\n"
        "## 组会规则（分轨定位：聚焦大方向与高杠杆洞见，严防细节审计压垮科研野心）\n"
        "学生刚刚提交了本阶段的研究进展报告。请你像真正的顶级实验室导师一样给出**坦诚、有格局、高杠杆**的组会点评，必须覆盖三大点：\n"
        "1. **大方向把关与反过度收缩**：核心科学命题够不够大、值不值得做？**特别警惕学生为了过协议检查把大问题砍成琐碎工程卫生清单**——如果看到缩水倾向，明确帮他把科学问题重新立起来！具体协议细枝末节（多随机种子、边界敏感性扫描等）留给放量前的 `protocol-check --stage full_scale`，严禁在探索期一次性塞给学生 5–10 条重型协议补丁。\n"
        "2. **下一轮最关键动作（严格控量 2–3 条）**：只挑最能决定课题生死或撬动核心突破的 2–3 个高杠杆实验。\n"
        "3. **面向拓展与外延（开脑洞但有依据，且严防重复造轮子）**：从当前实验现象、反常结果或方法机理出发，提出 1–3 条有意思的**拓展建议**——可以是方法深化、跨课题联姻、迁移到新场景/新模态，或是升维成更大的科学命题。\n"
        "4. **相似合并铁律（共享代码与算力，绝不分开重跑）**：多导师组会制与主自动科研线**共用底层代码仓与实验实证**；凡与实验室现有主线方向/代码相似的建议，必须标注 `merge_into_campaign` 为该主线 ID 并直接复用主线已有实证作为已做工作汇报，**严禁另起平行重复代码线和重复训练**；只有与所有现有主线完全不重叠的全新方向才标记 `merge_into_campaign: \"\"`（独立探索）。\n"
        "原则：不客套、不灌水、不编造未实测数字；若某方向已证明走不通，果断建议止损或转向。\n"
        "重要约束：**严禁调用任何工具、终端命令或浏览文件系统**，仅依据下方组会报告与实验室背景直接输出 JSON。\n\n"
        f"## 课题状态卡\n```json\n{json.dumps(card, ensure_ascii=False, indent=2)}\n```\n\n"
        + (f"## 学生主动提交的组会简报\n{student_pkg['student_brief']}\n\n" if student_pkg["student_brief"] else "")
        + (f"## 上一次组会布置的作业（检查学生是否消化）\n{student_pkg['previous_action_items']}\n\n" if student_pkg["previous_action_items"] else "")
        + f"## 课题实验进展报告（头尾完整摘录）\n{student_pkg['report_head_and_tail'] or '（暂无详细报告）'}\n\n"
        + (f"## 交接与在跑断点\n{student_pkg['handoff']}\n\n" if student_pkg["handoff"] else "")
        + (f"## 冻结实验数据表摘录\n```json\n{student_pkg['frozen_tables_excerpt']}\n```\n\n" if student_pkg["frozen_tables_excerpt"] else "")
        + (f"## 近期门禁/审稿记录\n{student_pkg['gate_notes']}\n\n" if student_pkg["gate_notes"] else "")
        + f"## 实验室全局上下文\n{lab_context}\n\n"
        "请严格返回单一 fenced ```json 块，字段如下：\n"
        '- `verdict`: 只能为 `KEEP_PUSHING` / `FIX_PROTOCOL` / `PIVOT_EXPAND` / `READY_FOR_PREWRITE` / `PAUSE_OR_STOP`\n'
        '- `research_score_10`: 1-10 整数（当前成熟度与顶会潜力综合评分）\n'
        '- `sharp_critique_zh`: 字符串，3-4 句直击要害的组会点评\n'
        '- `must_fix_gaps`: 字符串数组，当前最核心的硬伤/缺口（0-4 条）\n'
        '- `next_round_experiments`: 字符串数组，给学生布置的下一轮具体实验（2-4 条，写明基准、基线与判据）\n'
        '- `extensions`: 数组（1-3 项），每项含 `title_zh`, `kind` (`method_extension`|`cross_line_synergy`|`new_domain_transfer`|`bigger_framing`), `merge_into_campaign` (若与现有主线相似则填主线 campaign_id 共享代码与算力，完全独立新方向则填空字符串 ""), `rationale_zh`, `minimal_test_zh`, `priority` (`high`|`medium`|`exploratory`)\n'
    )


def _render_lab_meeting_md(result: dict[str, Any]) -> str:
    lines = [
        f"# 实验室多导师组会纪要：{result['title_zh']}（`{result['campaign_id']}`）",
        "",
        f"- **组会时间**：{result['meeting_at_cst']}",
        f"- **执行学生**：`GPT-6.2 Astra`（提交实证报告）",
        f"- **参会导师**：`Claude Opus 5.5`（大导师·格局）｜`GPT-6.2 Astra`（方法·统计）｜`Gemini 4 Neon`（跨方向·拓展 & 组会主席）",
        f"- **组会裁决**：`{result['verdict']}`（综合评分：{result.get('avg_score_10', 'N/A')}/10）",
        "",
        "## 一、组会主席综合结论（Gemini 4 Neon）",
        result.get("chair_summary_zh") or "（无）",
        "",
    ]
    debates = result.get("advisor_debates_zh") or []
    if debates:
        lines.append("## 二、导师圆桌共识与分歧")
        for d in debates:
            lines.append(f"- {d}")
        lines.append("")

    lines.append("## 三、给执行学生（Astra）的下一轮行动清单（Action Items）")
    actions = result.get("student_action_items") or []
    if not actions:
        lines.append("（暂无新增强制动作）")
    else:
        for i, a in enumerate(actions, 1):
            lines.append(f"{i}. {a}")
    lines.append("")

    lines.append("## 四、组会研究拓展与衍生方向建议（Extensions & Spin-offs）")
    exts = result.get("curated_extensions") or []
    if not exts:
        lines.append("（本期无新增拓展建议）")
    else:
        for i, ex in enumerate(exts, 1):
            lines.append(f"### {i}. [{ex.get('priority','medium')}/{ex.get('kind','extension')}] {ex.get('title_zh','')}")
            if ex.get("merge_into_campaign"):
                lines.append(f"- **归口方式**：合并进主线 `{ex.get('merge_into_campaign')}`（共享同一代码线与算力，直接复用已有实证汇报，不重复开跑）")
            else:
                lines.append("- **归口方式**：独立新方向候选（与现有主线不重叠，待确认后单开试水）")
            lines.append(f"- **启发来源与价值**：{ex.get('rationale_zh','')}")
            lines.append(f"- **最小验证方式**：{ex.get('minimal_test_zh','')}")
            lines.append("")

    lines.append("## 五、三位导师独立原始点评")
    for rv in result.get("advisor_reviews") or []:
        lines.append(
            f"### {rv.get('role','')}（`{rv.get('model_used','')}`）— `{rv.get('verdict','')}`（{rv.get('research_score_10','?')}/10）"
        )
        lines.append(str(rv.get("sharp_critique_zh") or ""))
        for g in rv.get("must_fix_gaps") or []:
            lines.append(f"- 必补缺口：{g}")
        for e in rv.get("next_round_experiments") or []:
            lines.append(f"- 建议实验：{e}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _append_extensions_backlog(portfolio_dir: Path, result: dict[str, Any]) -> None:
    exts = result.get("curated_extensions") or []
    if not exts:
        return
    backlog_json = portfolio_dir / "lab_meeting_extensions.json"
    backlog_md = portfolio_dir / "lab_meeting_extensions.md"
    existing: list[dict[str, Any]] = []
    if backlog_json.is_file():
        try:
            existing = json.loads(backlog_json.read_text(encoding="utf-8"))
        except Exception:
            existing = []
    seen = {(e.get("campaign_id"), e.get("title_zh")) for e in existing if isinstance(e, dict)}
    for ex in exts:
        if not isinstance(ex, dict) or not ex.get("title_zh"):
            continue
        key = (result["campaign_id"], ex["title_zh"])
        if key in seen:
            continue
        seen.add(key)
        existing.append(
            {
                "added_at_cst": result["meeting_at_cst"],
                "campaign_id": result["campaign_id"],
                "source_title_zh": result["title_zh"],
                "title_zh": ex.get("title_zh", ""),
                "kind": ex.get("kind", "method_extension"),
                "merge_into_campaign": str(ex.get("merge_into_campaign") or ""),
                "priority": ex.get("priority", "medium"),
                "rationale_zh": ex.get("rationale_zh", ""),
                "minimal_test_zh": ex.get("minimal_test_zh", ""),
            }
        )
    # Keep newest 60 ideas
    existing = existing[-60:]
    backlog_json.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# 实验室组会拓展想法池（Research Extensions & Spin-offs）",
        "",
        f"> 最后更新：{now_cst_str()}｜共收录 **{len(existing)}** 条由多导师组会产出的延伸/跨线拓展建议（待负责人挑选拍板或由学生按需探索）",
        "",
    ]
    for item in reversed(existing):
        md.append(
            f"- **[{item.get('priority','medium')}] {item.get('title_zh','')}** "
            f"（源自 `{item.get('campaign_id','')}` · {item.get('kind','')} · {item.get('added_at_cst','')}）"
        )
        md.append(f"  - 价值与思路：{item.get('rationale_zh','')}")
        md.append(f"  - 最小试水：{item.get('minimal_test_zh','')}")
    backlog_md.write_text("\n".join(md) + "\n", encoding="utf-8")


def run_lab_meeting(
    campaign_dir: Path,
    *,
    brief_path: Path | None = None,
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    db_path: Path = DEFAULT_STATE_DB,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Run a 2-round Multi-Advisor Lab Meeting for a single campaign."""
    cdir = Path(campaign_dir).resolve()
    if not cdir.is_dir():
        raise FileNotFoundError(f"Campaign directory not found: {cdir}")
    portfolio_dir.mkdir(parents=True, exist_ok=True)
    meetings_dir = cdir / "lab_meetings"
    meetings_dir.mkdir(parents=True, exist_ok=True)

    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    lc_rec = lc_store.get(cdir.name)
    tier_map = load_portfolio_tiers(portfolio_dir)

    student_pkg = build_student_meeting_report(cdir, brief_path=brief_path, lc_record=lc_rec, tier_map=tier_map)
    lab_ctx = _collect_lab_context_digest(campaigns_root, exclude_cid=cdir.name, portfolio_dir=portfolio_dir)
    now = datetime.now(CST)
    now_str = now.strftime("%Y-%m-%d %H:%M CST")
    stamp = now.strftime("%Y-%m-%d_%H%M_cst")

    if offline_demo:
        advisor_reviews = [
            {
                "role": r_name,
                "model_spec": r_spec,
                "model_used": f"{r_spec} (offline)",
                "verdict": "KEEP_PUSHING",
                "research_score_10": 7,
                "sharp_critique_zh": f"离线联调点评（{r_name}）：学生报告结构完整，已核验头尾进展与状态卡。",
                "must_fix_gaps": ["离线占位：补齐官方全量测试与等预算外部基线。"],
                "next_round_experiments": ["离线占位：在合规非 H 卡池跑满 3 种子对照。"],
                "extensions": [
                    {
                        "title_zh": f"{cdir.name} 跨任务泛化拓展（离线示例）",
                        "kind": "method_extension",
                        "rationale_zh": "离线联调占位拓展建议。",
                        "minimal_test_zh": "留出官方任务零样本测试。",
                        "priority": "medium",
                    }
                ],
            }
            for r_name, r_spec, _ in LAB_ADVISORS
        ]
        chair = {
            "verdict": "KEEP_PUSHING",
            "chair_summary_zh": f"离线联调组会完成：`{cdir.name}` 流程链路正常，已生成行动清单与拓展建议。",
            "advisor_debates_zh": ["离线模式无真实模型分歧。"],
            "student_action_items": ["补齐官方全量测试与等预算外部基线。", "更新 status_card.json 后预约下次组会。"],
            "curated_extensions": advisor_reviews[0]["extensions"],
            "noteworthy_for_user": False,
        }
    else:
        # Round 1: 3 Advisors review independently in parallel
        def _ask_advisor(item: tuple[str, str, str]) -> dict[str, Any]:
            r_name, r_spec, r_focus = item
            b, p, m = parse_model_spec(r_spec, "paseo", "antigravity")
            prompt = _build_advisor_prompt(r_name, r_focus, student_pkg, lab_ctx)
            try:
                rr = run_thinker(prompt, backend=b, provider=p, model=m, mode="full-access", cwd=str(cdir), timeout_sec=240)
                pj = rr.parsed_json or {}
                v = str(pj.get("verdict") or "KEEP_PUSHING").strip().upper()
                if v not in VALID_MEETING_VERDICTS:
                    v = "KEEP_PUSHING"
                return {
                    "role": r_name,
                    "model_spec": r_spec,
                    "model_used": rr.model_id or r_spec,
                    "verdict": v,
                    "research_score_10": pj.get("research_score_10"),
                    "sharp_critique_zh": str(pj.get("sharp_critique_zh") or (rr.raw_output or "")[:500]),
                    "must_fix_gaps": [str(x) for x in (pj.get("must_fix_gaps") or []) if str(x).strip()],
                    "next_round_experiments": [str(x) for x in (pj.get("next_round_experiments") or []) if str(x).strip()],
                    "extensions": [x for x in (pj.get("extensions") or []) if isinstance(x, dict)],
                }
            except Exception as exc:
                return {
                    "role": r_name,
                    "model_spec": r_spec,
                    "model_used": r_spec,
                    "verdict": "ERROR",
                    "research_score_10": None,
                    "sharp_critique_zh": f"导师调用异常：{exc}",
                    "must_fix_gaps": [],
                    "next_round_experiments": [],
                    "extensions": [],
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(LAB_ADVISORS)) as pool:
            advisor_reviews = list(pool.map(_ask_advisor, LAB_ADVISORS))

        # Round 2: Gemini 4 Neon chairs the roundtable synthesis & writes student action items
        cb, cp, cm = parse_model_spec("antigravity:gemini-4-neon", "paseo", "antigravity")
        chair_prompt = (
            "你现在担任实验室组会主席（Gemini 4 Neon）。三位导师刚刚独立审阅了学生提交的研究报告，现在进入【第二轮圆桌综合与派活】。\n"
            "请综合三位导师的意见（既要总结共识，也要直白点出导师之间的分歧与取舍理由），输出给执行学生（GPT-6.2 Astra）的清晰可执行行动清单，以及给负责人（王樵之）参考的精选拓展建议。\n"
            "原则：1) 行动清单要具体、可证伪、最多 3-5 条，不要面面俱到；2) 拓展建议去重精选 1-3 条最有灵气的，不要凑数；3) **相似合并铁律**：凡与现有主线相似的拓展必须填 `merge_into_campaign` 归口主线共享代码与算力、复用主线已有实证，绝不另开重复代码线；4) 用说人话的中文，不堆 AI 套话。\n"
            "重要约束：**严禁调用任何工具或终端命令**，直接输出最终 JSON。\n\n"
            f"## 课题名称\n{student_pkg['status_card'].get('title_zh')} (`{cdir.name}`)\n\n"
            f"## 三位导师第一轮独立评审意见\n```json\n{json.dumps(advisor_reviews, ensure_ascii=False, indent=2)[:40000]}\n```\n\n"
            "严格返回单一 fenced ```json 块：\n"
            '- `verdict`: 只能为 `KEEP_PUSHING` / `FIX_PROTOCOL` / `PIVOT_EXPAND` / `READY_FOR_PREWRITE` / `PAUSE_OR_STOP`\n'
            '- `chair_summary_zh`: 3-5 句大白话中文组会总结（面向负责人汇报口径）\n'
            '- `advisor_debates_zh`: 字符串数组，记录导师间的关键共识或分歧裁决（1-3 条）\n'
            '- `student_action_items`: 字符串数组，给 Astra 下一轮直接领走执行的 3-5 条具体作业\n'
            '- `curated_extensions`: 1-3 项精选拓展建议，每项含 `title_zh`, `kind`, `merge_into_campaign` (与现有主线相似填主线ID，全新不重叠填空串), `priority`, `rationale_zh`, `minimal_test_zh`\n'
            '- `noteworthy_for_user`: 布尔值（若出现值得负责人关注的突破、转向、止损或高价值拓展灵感则为 true）\n'
        )
        cres = run_thinker(chair_prompt, backend=cb, provider=cp, model=cm, mode="full-access", cwd=str(cdir), timeout_sec=240)
        chair = cres.parsed_json or {}
        if str(chair.get("verdict") or "").upper() not in VALID_MEETING_VERDICTS:
            valid_vs = [r["verdict"] for r in advisor_reviews if r["verdict"] in VALID_MEETING_VERDICTS]
            chair["verdict"] = valid_vs[0] if valid_vs else "KEEP_PUSHING"

    scores = [float(r["research_score_10"]) for r in advisor_reviews if isinstance(r.get("research_score_10"), (int, float))]
    avg_score = round(sum(scores) / len(scores), 1) if scores else None

    result = {
        "schema": "lab-meeting/v1",
        "campaign_id": cdir.name,
        "title_zh": student_pkg["status_card"].get("title_zh") or cdir.name,
        "meeting_at_cst": now_str,
        "verdict": str(chair.get("verdict") or "KEEP_PUSHING").upper(),
        "avg_score_10": avg_score,
        "chair_summary_zh": str(chair.get("chair_summary_zh") or ""),
        "advisor_debates_zh": [str(x) for x in (chair.get("advisor_debates_zh") or []) if str(x).strip()],
        "student_action_items": [str(x) for x in (chair.get("student_action_items") or []) if str(x).strip()],
        "curated_extensions": [x for x in (chair.get("curated_extensions") or []) if isinstance(x, dict)],
        "noteworthy_for_user": bool(chair.get("noteworthy_for_user", False)),
        "advisor_reviews": advisor_reviews,
    }

    md_text = _render_lab_meeting_md(result)
    hist_md = meetings_dir / f"{stamp}.md"
    hist_md.write_text(md_text, encoding="utf-8")
    (cdir / "latest_lab_meeting.md").write_text(md_text, encoding="utf-8")
    (cdir / "latest_lab_meeting.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write concise student action sheet so Astra immediately picks up advisor assignments next shift
    action_lines = [
        f"# 最新组会作业单（`{cdir.name}` · {now_str}）",
        "",
        f"- **组会裁决**：`{result['verdict']}`（评分 {avg_score}/10）",
        f"- **主席摘要**：{result['chair_summary_zh']}",
        "",
        "## 本轮必须优先执行的导师作业（Astra 领单）",
    ]
    for i, a in enumerate(result["student_action_items"], 1):
        action_lines.append(f"{i}. {a}")
    if result["curated_extensions"]:
        action_lines.append("")
        action_lines.append("## 供参考的拓展方向（有余力或主线卡住时再试水）")
        for ex in result["curated_extensions"]:
            action_lines.append(f"- **[{ex.get('priority','medium')}] {ex.get('title_zh','')}**：{ex.get('minimal_test_zh','')}")
    (cdir / "lab_meeting_action_items.md").write_text("\n".join(action_lines) + "\n", encoding="utf-8")

    if not offline_demo:
        _append_extensions_backlog(portfolio_dir, result)
    # Refresh campaign status card with latest meeting summary
    try:
        card = build_status_card(cdir, lc_record=lc_rec, tier_map=tier_map)
        (cdir / "status_card.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return result


def run_all_active_lab_meetings(
    campaigns_root: Path = DEFAULT_CAMPAIGNS_ROOT,
    *,
    portfolio_dir: Path = DEFAULT_PORTFOLIO_DIR,
    db_path: Path = DEFAULT_STATE_DB,
    max_campaigns: int = 5,
    only_updated_since_last: bool = True,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Run multi-advisor lab meetings for recently updated active campaigns and emit a Neon digest."""
    root = Path(campaigns_root)
    sync_all_status_cards(root, db_path=db_path, portfolio_dir=portfolio_dir)
    lc_store = LifecycleStore(db_path=db_path, portfolio_dir=portfolio_dir)
    lc_map = {r["campaign_id"]: r for r in lc_store.list_all()}
    tier_map = load_portfolio_tiers(portfolio_dir)
    stopped = set(NON_GRAVEYARD_STOPPED_STATES) | {"TERMINATED_FALSIFIED"}

    candidates: list[tuple[int, float, Path]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".", "overleaf_")):
            continue
        if not (child / "campaign.yaml").is_file():
            continue
        st = str((lc_map.get(child.name) or {}).get("state") or "ACTIVE").upper()
        if st in stopped:
            continue
        # Check whether campaign has new progress since last lab meeting
        rep = child / "campaign_report.md"
        hof = child / "handoff.md"
        brief = child / "meeting_brief.md"
        prog_mtimes = [p.stat().st_mtime for p in (rep, hof, brief) if p.is_file()]
        if not prog_mtimes:
            continue
        latest_prog = max(prog_mtimes)
        last_lm = child / "latest_lab_meeting.json"
        if only_updated_since_last and last_lm.is_file() and last_lm.stat().st_mtime >= latest_prog - 60:
            continue
        tier_rank = 2 if tier_map.get(child.name) == "tier1_priority" else 1
        candidates.append((tier_rank, latest_prog, child))

    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    selected = [c for _, _, c in candidates[:max_campaigns]]

    results: list[dict[str, Any]] = []
    for cdir in selected:
        res = run_lab_meeting(
            cdir,
            campaigns_root=root,
            portfolio_dir=portfolio_dir,
            db_path=db_path,
            offline_demo=offline_demo,
        )
        results.append(res)

    now_str = now_cst_str()
    digest_lines = [
        f"# 自动科研多导师组会汇总简报（{now_str} · Neon 整理汇报）",
        "",
        f"- **本期上会课题数**：{len(results)} 个（候选有更新：{len(candidates)} 个）",
        "",
    ]
    for r in results:
        digest_lines.append(f"## {r['title_zh']}（`{r['campaign_id']}`）— `{r['verdict']}`（{r.get('avg_score_10','?')}/10）")
        digest_lines.append(r.get("chair_summary_zh") or "")
        if r.get("student_action_items"):
            digest_lines.append("- **已派给 Astra 的关键作业**：" + "；".join(r["student_action_items"][:3]))
        if r.get("curated_extensions"):
            digest_lines.append(
                "- **导师拓展建议**："
                + "；".join(f"{ex.get('title_zh','')}（{ex.get('kind','')}）" for ex in r["curated_extensions"][:2])
            )
        digest_lines.append("")

    digest_path = portfolio_dir / "latest_lab_meeting_digest.md"
    digest_path.write_text("\n".join(digest_lines).strip() + "\n", encoding="utf-8")
    return {
        "ok": True,
        "meeting_at_cst": now_str,
        "reviewed_count": len(results),
        "candidates_count": len(candidates),
        "digest_markdown": str(digest_path),
        "results": [
            {
                "campaign_id": r["campaign_id"],
                "title_zh": r["title_zh"],
                "verdict": r["verdict"],
                "avg_score_10": r["avg_score_10"],
                "noteworthy_for_user": r["noteworthy_for_user"],
                "extensions_count": len(r.get("curated_extensions") or []),
            }
            for r in results
        ],
    }
