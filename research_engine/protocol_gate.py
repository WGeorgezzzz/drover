"""Stage-0.5 Pre-Experiment Protocol Gate (`protocol-check`).

Front-loads the exact statistical/protocol flaws that previously caused 0/7
pre-write gate passes after burning tens of GPU-hours:
- Subset slicing or self-made toy questions mixed into official benchmarks
- Unfair compute/query/sample budgets against external baselines (e.g. 164x gap)
- Shared perturbation matrices / repeated-item denominator inflation
- Missing falsification criteria or non-compliant GPU host plans

Runs deterministic 0-token checks + a single fast GPT-6.2 Astra protocol audit
(no looping) before launching large-scale multi-GPU runs.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from .deep_survey import inspect_deep_survey_readiness
from .status_card import now_cst_str, read_head_and_tail
from .thinker import parse_model_spec, run_thinker

DEFAULT_PROTOCOL_AUDITOR = "codex:gpt-6.2-astra"


def _is_deep_survey_enforced(cdir: Path, cy: dict[str, Any]) -> bool:
    """Enforce >=20-paper deep survey + code_audit + pre-kickoff review across all active research campaigns (excluding competition tracks)."""
    if cy.get("legacy_skip_deep_survey") is True:
        return False
    mode_tag = str(cy.get("mode") or cy.get("track_type") or "").strip().lower()
    if "competition" in cdir.name.lower() or mode_tag in ("compete", "competition"):
        return False
    return True


def _resolve_protocol_stage(cdir: Path, cy: dict[str, Any], proto: dict[str, Any], stage: str) -> str:
    """Resolve `fast_probe` vs `full_scale` protocol audit tier."""
    st = (stage or "auto").strip().lower()
    if st in ("fast_probe", "full_scale"):
        return st
    declared = str(proto.get("stage") or proto.get("experiment_stage") or cy.get("experiment_stage") or "").strip().lower()
    if declared in ("fast_probe", "full_scale"):
        return declared
    # Auto-detect: if campaign already has a verified bundle or explicitly declared full_scale, use full_scale;
    # otherwise default to fast_probe so early falsification probes are never choked by paper-final requirements.
    if (cdir / ".verified").is_dir() and any((cdir / ".verified").glob("*/tables_frozen.json")):
        return "full_scale"
    return "fast_probe"


def _deterministic_protocol_checks(
    cdir: Path,
    cy: dict[str, Any],
    proto: dict[str, Any],
    proposal_text: str,
    *,
    stage: str = "fast_probe",
) -> list[str]:
    blocks: list[str] = []
    origin = str(proto.get("benchmark_origin") or cy.get("benchmark_origin") or "").strip().lower()
    if origin not in ("public_official", "custom_justified"):
        blocks.append(
            "campaign.yaml / protocol.yaml 缺少合法的 `benchmark_origin`（必须为 `public_official` 或 `custom_justified`）。"
        )
    if origin == "custom_justified":
        just = str(
            proto.get("custom_benchmark_justification")
            or cy.get("custom_benchmark_justification")
            or ""
        ).strip()
        if len(just) < 20:
            blocks.append(
                "`benchmark_origin=custom_justified` 必须填写 ≥20 字的 `custom_benchmark_justification`（说明为何无公开标准基准及权威物理/顶刊对标）。"
            )

    # Check forbidden GPU hosts accidentally hardcoded
    raw_blob = json.dumps({"cy": cy, "proto": proto}, ensure_ascii=False).lower() + "\n" + proposal_text.lower()
    if re.search(r"\b(?:h200|h20|h100|h800)-\d", raw_blob):
        blocks.append("协议或配置中疑似指定了禁用 H 系列 GPU 主机（H200/H20/H100/H800），必须改用合规非 H 池。")

    # Enforce Stage 0 Deep Survey (>=20 papers across >=3 subdirections + code_audit) and non-vetoed pre-kickoff review
    if _is_deep_survey_enforced(cdir, cy):
        readiness = inspect_deep_survey_readiness(cdir)
        if not readiness["survey_ready"]:
            blocks.extend(readiness["blocks"])
        if not readiness["pre_kickoff_passed"]:
            blocks.append(
                "尚未通过立项前红队评审（`pre_kickoff_verdict.json` 缺失或被 STOP_REDUNDANT 否决）。请先运行 "
                "`PYTHONPATH=/opt/drover python3 -m research_engine pre-kickoff-review <campaign_dir>`。"
            )

    # If protocol.yaml is explicitly provided, enforce stage-appropriate protocol fields
    if proto:
        if not (proto.get("minimal_ablated_baseline") or proto.get("minimal_baselines")):
            blocks.append(
                "protocol.yaml 缺少 `minimal_ablated_baseline`（第 1 轮必须同步跑齐的“去掉核心创新壳子”极简反杀基线，如无图/去门控/去 JVP/纯贪心）。"
            )
        if not proto.get("falsification_criterion"):
            blocks.append("protocol.yaml 缺少 `falsification_criterion`（事前可证伪判停标准）。")
        if stage == "full_scale":
            if not proto.get("external_baselines"):
                blocks.append("protocol.yaml 缺少 `external_baselines`（Full-Scale 放量阶段必须有同口径外部强基线列表）。")
            if not proto.get("equal_budget_definition"):
                blocks.append("protocol.yaml 缺少 `equal_budget_definition`（Full-Scale 阶段必须明确等预算/等仿真步/等前向调用对齐定义）。")
            seeds = proto.get("seeds")
            if isinstance(seeds, int) and seeds < 3 and not proto.get("paired_item_test"):
                blocks.append(f"Full-Scale 协议指定 `seeds={seeds} < 3` 且未声明题级配对显著性检验，统计效力不足。")

    return blocks


def run_protocol_check(
    campaign_dir: Path,
    *,
    proposal_path: Path | None = None,
    auditor_model: str = DEFAULT_PROTOCOL_AUDITOR,
    stage: str = "auto",
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Run Stage-0.5 deterministic + single-shot GPT-6.2 Astra empirical protocol audit (`fast_probe` vs `full_scale`)."""
    cdir = Path(campaign_dir).resolve()
    if not cdir.is_dir():
        raise FileNotFoundError(f"Campaign directory not found: {cdir}")

    cy_path = cdir / "campaign.yaml"
    cy: dict[str, Any] = {}
    if cy_path.is_file():
        cy = yaml.safe_load(cy_path.read_text(encoding="utf-8", errors="ignore")) or {}

    proto_path = cdir / "protocol.yaml"
    proto: dict[str, Any] = {}
    if proto_path.is_file():
        proto = yaml.safe_load(proto_path.read_text(encoding="utf-8", errors="ignore")) or {}

    proposal_text = ""
    if proposal_path and proposal_path.is_file():
        proposal_text = proposal_path.read_text(encoding="utf-8", errors="ignore").strip()
    else:
        for cand in ("protocol.md", "handoff.md", "campaign_report.md"):
            p = cdir / cand
            if p.is_file():
                proposal_text = read_head_and_tail(p, head_chars=2000, tail_chars=3000)
                break

    resolved_stage = _resolve_protocol_stage(cdir, cy, proto, stage)
    det_blocks = _deterministic_protocol_checks(cdir, cy, proto, proposal_text, stage=resolved_stage)
    now_str = now_cst_str()

    if offline_demo or det_blocks:
        verdict = "GO_EXPERIMENT" if not det_blocks else "FIX_PROTOCOL"
        result = {
            "schema": "protocol-check/v2",
            "campaign_id": cdir.name,
            "stage": resolved_stage,
            "checked_at_cst": now_str,
            "auditor_model": auditor_model if not offline_demo else "offline-deterministic",
            "passed": len(det_blocks) == 0,
            "verdict": verdict,
            "deterministic_blocks": det_blocks,
            "summary_zh": (
                f"确定性协议前置检查通过（stage={resolved_stage}，离线模式）。"
                if not det_blocks
                else f"确定性协议前置检查拦截（stage={resolved_stage}），请先补全协议硬约束后再启动实验。"
            ),
            "protocol_risks": det_blocks,
            "required_fixes": det_blocks,
            "recommended_controls": [],
        }
    else:
        b, p, m = parse_model_spec(auditor_model, "paseo", "codex")
        if resolved_stage == "fast_probe":
            stage_instructions = (
                "当前审核档位为 **`fast_probe`（首轮轻量探针 / 快速证伪期）**。\n"
                "## 分轨职责红线（极其重要！）\n"
                "- **你只审计实证口径防跑废，严禁越权评判大方向格局大小（大方向已由立项红队/组会负责），严禁把 Full-Scale 终稿要求拿来拦截首轮探针！**\n"
                "- **明确允许**：首轮探针允许 1–2 个随机种子、代表性官方任务/子集、轻量快速证伪；绝不能因为“还没跑 5 个种子 / 还没跑全套 8 个基准 / 缺边角敏感性扫描”而判 `FIX_PROTOCOL`！\n"
                "- **仅在发现以下 4 类「跑完也必作废」的硬伤时才判 `FIX_PROTOCOL`**：\n"
                "  1. 明显的数据泄漏或用自造玩具替代真实官方入口（无正当 `custom_justified`）；\n"
                "  2. 严重预算不公（如主方法评估/训练预算明显高于对照 >2× 且未披露）；\n"
                "  3. 完全缺少同起跑线对照或去掉核心创新壳子的极简反杀基线；\n"
                "  4. 存在明显会导致指标无法判读的评测口径错误（如分子分母错位）。\n"
                "- **放行口径**：无上述 4 类致命硬伤即判 `GO_EXPERIMENT`；有轻微不完美但值得先跑出信号、细节留待 Full-Scale 补齐的，一律判 **`GO_WITH_WARNINGS`（系统直接放行上卡）**。\n"
            )
            verdict_enum = "GO_EXPERIMENT|GO_WITH_WARNINGS|FIX_PROTOCOL"
        else:
            stage_instructions = (
                "当前审核档位为 **`full_scale`（全量多卡放量 / 冲论文定稿前严审）**。\n"
                "## 分轨职责：专注实证口径、统计效力与公平性（不越权否定大方向，但严防数据造假/口径漂移）\n"
                "必须逐项核查以下 5 条：\n"
                "1. **官方全量评测完整性**：是否跑满官方测试集与官方评测脚本（无小切片冒充全量、无混入自制题）？\n"
                "2. **外部强基线与严格等预算**：外部基线优先直调官方开源代码，且在评估次数、仿真步数、前向调用、训练墙钟时间上严格等预算。\n"
                "3. **极简反杀基线与关键消融**：是否纳入去掉核心壳子的极简对照与关键消融，确保收益归因干净？\n"
                "4. **独立统计单位与显著性**：独立重复单位清晰（≥3–5 独立种子或题级配对检验），无共享扰动矩阵或重复抽样虚增分母。\n"
                "5. **可证伪判停边界**：是否明确写出了什么实测结果下承认假设不成立？\n"
                "- 若无致命统计/公平性硬伤可判 `GO_EXPERIMENT`；若有少量可在运行期间同步补齐的次要建议判 `GO_WITH_WARNINGS`（放行）；存在会污染主表结论的硬伤才判 `FIX_PROTOCOL`。\n"
            )
            verdict_enum = "GO_EXPERIMENT|GO_WITH_WARNINGS|FIX_PROTOCOL"

        prompt = (
            f"你现在担任自动科研【实证协议口径审计员（GPT-6.2 Astra · stage={resolved_stage}）】。\n"
            f"{stage_instructions}\n"
            "重要约束：**严禁调用任何工具或终端命令**，仅依据下方材料直接输出最终 JSON。\n\n"
            f"## campaign.yaml\n```yaml\n{yaml.safe_dump(cy, allow_unicode=True, sort_keys=False)[:4000]}\n```\n\n"
            f"## protocol.yaml\n```yaml\n{yaml.safe_dump(proto, allow_unicode=True, sort_keys=False)[:6000] if proto else '（未提供独立 protocol.yaml，请基于下方提案审查）'}\n```\n\n"
            f"## 实验计划 / 最新进展上下文\n{proposal_text[:8000]}\n\n"
            '严格返回单一 fenced ```json 块：'
            f'{{"verdict": "{verdict_enum}", '
            '"summary_zh": "2-3句客观中文审协议结论", '
            '"protocol_risks": ["具体协议/统计风险（仅列实质风险）"], '
            '"required_fixes": ["仅 FIX_PROTOCOL 时填写开跑前必须改好的致命硬伤；GO/GO_WITH_WARNINGS 时留空数组"], '
            '"recommended_controls": ["建议在 Full-Scale 阶段顺带补齐的次要对照（不阻塞当前上卡）"]}'
        )
        rr = run_thinker(prompt, backend=b, provider=p, model=m, mode="full-access", cwd=str(cdir), timeout_sec=180)
        parsed = rr.parsed_json or {}
        verdict = str(parsed.get("verdict") or "GO_WITH_WARNINGS").strip().upper()
        if verdict not in ("GO_EXPERIMENT", "GO_WITH_WARNINGS", "FIX_PROTOCOL"):
            verdict = "GO_WITH_WARNINGS"
        required_fixes = [str(x) for x in (parsed.get("required_fixes") or []) if str(x).strip()]
        # Safety guard: FIX_PROTOCOL without concrete required_fixes downgrades to GO_WITH_WARNINGS
        if verdict == "FIX_PROTOCOL" and not required_fixes:
            verdict = "GO_WITH_WARNINGS"
        passed = verdict in ("GO_EXPERIMENT", "GO_WITH_WARNINGS") and not det_blocks
        result = {
            "schema": "protocol-check/v2",
            "campaign_id": cdir.name,
            "stage": resolved_stage,
            "checked_at_cst": now_str,
            "auditor_model": rr.model_id or auditor_model,
            "passed": passed,
            "verdict": verdict,
            "deterministic_blocks": det_blocks,
            "summary_zh": str(parsed.get("summary_zh") or (rr.raw_output or "")[:500]),
            "protocol_risks": [str(x) for x in (parsed.get("protocol_risks") or []) if str(x).strip()],
            "required_fixes": required_fixes if not passed else [],
            "recommended_controls": [str(x) for x in (parsed.get("recommended_controls") or []) if str(x).strip()],
        }

    (cdir / "protocol_check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_lines = [
        f"# 实验协议口径审查报告（`{cdir.name}` · stage=`{resolved_stage}`）",
        "",
        f"- **审查时间**：{now_str}",
        f"- **主审模型**：`{result['auditor_model']}`",
        f"- **审查档位**：`{resolved_stage}`",
        f"- **结论**：{'✅ 放行开跑（' + result['verdict'] + '）' if result['passed'] else '⛔ 暂缓放量（' + result['verdict'] + '）'}",
        "",
        "## 一、审查结论",
        result["summary_zh"],
        "",
    ]
    if result["protocol_risks"]:
        md_lines.append("## 二、发现的协议与统计风险")
        for r in result["protocol_risks"]:
            md_lines.append(f"- {r}")
        md_lines.append("")
    if result["required_fixes"]:
        md_lines.append("## 三、开跑前必须修补项（仅 FIX_PROTOCOL 阻断项）")
        for f in result["required_fixes"]:
            md_lines.append(f"- {f}")
        md_lines.append("")
    if result["recommended_controls"]:
        md_lines.append("## 四、建议在 Full-Scale 阶段补齐的次要对照（不阻塞当前上卡）")
        for c in result["recommended_controls"]:
            md_lines.append(f"- {c}")
        md_lines.append("")
    (cdir / "protocol_check_zh.md").write_text("\n".join(md_lines), encoding="utf-8")
    return result
