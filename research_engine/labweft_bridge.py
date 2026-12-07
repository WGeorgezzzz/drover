"""LabWeft-compatible evidence bundle exporter & plain-Chinese research-first Evolution Map HTML.

User-aligned presentation principles:
1. Pure Chinese UI (no bilingual clutter).
2. Research-first, engineering-hidden: hide GPU scheduling, leases, hashes, and raw IDs from the
   main view (tucked into a collapsed technical audit drawer at the bottom).
3. No opaque arm numbering (`r1_a1`): display human-readable scientific idea titles and
   plain-language explanations understandable even outside the user's primary subfield.
4. Optional low-cost MiniMax-M4 summarizer automatically turns raw technical changes into
   plain-Chinese executive takeaways + per-idea layman explanations.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RENDERER_VERSION = "v3.3-auto-zh"

from .benchmarks import build_external_comparison_matrix
from .config import CampaignContract
from .evolution import COMPLEXITY_BINS, MECHANISM_FAMILIES, EvolutionStore
from .ledger import ResearchLedger, now_iso
from .thinker import parse_model_spec, run_thinker
from .tokenhub_client import is_tokenhub_configured

FAMILY_ZH = {
    "loss_objective": "损失函数与目标设计",
    "architecture": "模型与算法结构",
    "data_sampling": "数据与采样策略",
    "optimization": "优化与训练策略",
    "theory_constraint": "理论与约束机制",
    "ablation_subtraction": "精简与减法消融",
}

COMPLEXITY_ZH = {
    "minimal": "极简改动 (≤15行)",
    "moderate": "中等改动 (16~60行)",
    "substantial": "大幅改动 (>60行)",
}


def _generate_plain_chinese_digest(
    bundle: dict[str, Any],
    *,
    use_llm: bool = True,
    llm_model: str = "antigravity:gemini-4-neon",
) -> dict[str, Any]:
    """Produce plain-Chinese, jargon-light research summary & per-idea explanations."""
    c = bundle["campaign"]
    nodes = bundle["nodes"]
    elites = bundle["map_elites"]["cells"]
    rejs = bundle["novelty_rejections"]

    valid_nodes = [n for n in nodes if n["status"] == "done" and not n["disqualified"] and n["primary_metric"] is not None]
    failed_nodes = [n for n in nodes if n["status"] != "done" or n["disqualified"]]
    best = None
    if valid_nodes:
        best = (
            max(valid_nodes, key=lambda x: float(x["primary_metric"]))
            if c["higher_is_better"]
            else min(valid_nodes, key=lambda x: float(x["primary_metric"]))
        )

    def _fallback_title(n: dict[str, Any]) -> str:
        sc = str(n.get("single_change") or "").strip()
        if sc and not sc.startswith("自动整理导入"):
            return sc
        return str(n.get("label") or sc or "实验思路")

    fallback = {
        "problem_plain": f"当前课题围绕「{c['title']}」展开，目标是让核心指标「{c['primary_metric_name']}」{'越高越好' if c['higher_is_better'] else '越低越好'}（基线水平：{c['baseline_score'] if c['baseline_score'] is not None else '待测'}）。",
        "best_progress_plain": (
            f"目前最有效的一条思路是「{_fallback_title(best)}」，实测结果达到 {best['primary_metric']:.4f}（相对基线 {best['delta_vs_baseline'] or '已记录'}）。"
            if best
            else "当前尚未跑出超越基线的有效新方案。"
        ),
        "ruled_out_plain": (
            f"已验证排除了 {len(failed_nodes)} 条无效或越界思路，并提前拦下了 {len(rejs)} 条重复想法，避免白费实验。"
            if (failed_nodes or rejs)
            else "暂无已排除的失败路线。"
        ),
        "next_step_plain": "建议优先探索下方对照表中仍为空白的思路方向，并对当前领先思路补充更严格的独立复现验证。",
        "node_notes": {
            n["id"]: {
                "title_zh": _fallback_title(n),
                "plain_explain": n["hypothesis"] or (n["single_change"] if str(n.get("single_change") or "").startswith("自动整理导入") else "尝试一种新的局部改进机制，观察核心指标是否稳定改善。"),
                "takeaway_zh": (
                    f"实测达到 {n['primary_metric']:.4f}（{n['delta_vs_baseline'] or '有效完成'}）"
                    if n["status"] == "done" and n["primary_metric"] is not None
                    else f"未通过验证：{n['failure_reason'] or '执行未产生有效指标'}"
                ),
            }
            for n in nodes
        },
    }

    if not use_llm or not nodes:
        return fallback
    backend, provider, model = parse_model_spec(llm_model, "paseo", "antigravity")
    if backend == "tokenhub" and not is_tokenhub_configured():
        return fallback

    compact_nodes = [
        {
            "id": n["id"],
            "name": n["label"],
            "change": n["single_change"],
            "hypothesis": n["hypothesis"],
            "status": n["visual_state"],
            "metric": n["primary_metric"],
            "delta": n["delta_vs_baseline"],
            "failure": n["failure_reason"],
        }
        for n in nodes[-20:]
    ]
    prompt = (
        "你是一位极其擅长把跨领域科研进展讲成大白话的科研助理。\n"
        "用户不一定是这个细分方向的专家，不需要知道任何 GPU 调度、编号、哈希或底层运维细节，只想知道“我们在研究什么、目前什么思路最管用、打个比方怎么理解、排除了什么弯路、下一步看什么”。\n"
        "请严格基于以下实验事实，用纯中文输出一个 JSON 对象（严禁编造不存在的数据或放大结论）：\n"
        f"课题信息：{json.dumps({'title': c['title'], 'task': c['dataset_task'], 'metric': c['primary_metric_name'], 'higher_is_better': c['higher_is_better'], 'baseline': c['baseline_score']}, ensure_ascii=False)}\n"
        f"实验节点：{json.dumps(compact_nodes, ensure_ascii=False)}\n"
        f"提前拦下的重复想法数：{len(rejs)}；精英生态位数：{len(elites)}\n\n"
        "严格返回 JSON，格式如下：\n"
        "{\n"
        '  "problem_plain": "2句话大白话讲清课题在解决什么痛点",\n'
        '  "best_progress_plain": "2-3句话大白话讲清目前最有效的突破是什么、直观原理是什么、比老办法好多少",\n'
        '  "ruled_out_plain": "1-2句话总结排除了哪些弯路/无效思路",\n'
        '  "next_step_plain": "1-2句话建议接下来最值得看什么",\n'
        '  "node_notes": {\n'
        '    "<node_id>": {\n'
        '      "title_zh": "10-18字纯中文思路标题（不带编号）",\n'
        '      "plain_explain": "1-2句零黑话大白话解释这个思路到底在干嘛、为什么可能有效",\n'
        '      "takeaway_zh": "1句话直观结论（包含真实数字或失败原因）"\n'
        "    }\n"
        "  }\n"
        "}"
    )
    try:
        resp = run_thinker(
            prompt,
            backend=backend,
            provider=provider,
            model=model,
            mode="plan",
            timeout_sec=90,
        )
        parsed = resp.parsed_json
        if parsed is None:
            m = re.search(r"\{.*\}", resp.raw_output, re.S)
            if m:
                parsed = json.loads(m.group(0))
        if isinstance(parsed, dict) and parsed.get("problem_plain"):
                merged_notes = dict(fallback["node_notes"])
                if isinstance(parsed.get("node_notes"), dict):
                    for nid, info in parsed["node_notes"].items():
                        if isinstance(info, dict) and nid in merged_notes:
                            merged_notes[nid] = {
                                "title_zh": str(info.get("title_zh") or merged_notes[nid]["title_zh"]),
                                "plain_explain": str(info.get("plain_explain") or merged_notes[nid]["plain_explain"]),
                                "takeaway_zh": str(info.get("takeaway_zh") or merged_notes[nid]["takeaway_zh"]),
                            }
                return {
                    "problem_plain": str(parsed.get("problem_plain") or fallback["problem_plain"]),
                    "best_progress_plain": str(parsed.get("best_progress_plain") or fallback["best_progress_plain"]),
                    "ruled_out_plain": str(parsed.get("ruled_out_plain") or fallback["ruled_out_plain"]),
                    "next_step_plain": str(parsed.get("next_step_plain") or fallback["next_step_plain"]),
                    "node_notes": merged_notes,
                }
    except Exception:
        pass
    return fallback


def build_labweft_bundle(
    c: CampaignContract,
    ledger: ResearchLedger,
    evo: EvolutionStore,
    *,
    summarize_plain_zh: bool = True,
) -> dict[str, Any]:
    """Export research_engine SQLite state into a LabWeft-aligned provenance bundle with plain-Chinese research digest."""
    snap = ledger.get_summary(c.campaign_id, include_dry_run=False)
    elites = evo.get_map_elites(c.campaign_id)
    bandit = evo.get_bandit_stats(c.campaign_id)
    rejections = evo.get_novelty_rejections(c.campaign_id)

    elite_arm_ids = {e["arm_id"] for e in elites}
    ext_ids = {eb.id for eb in c.external_baselines}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for a in snap["arms"]:
        # External baseline rerun arms belong in the comparison matrix, not our idea lineage tree
        aid = str(a["arm_id"])
        if any(aid.endswith(f"-ext-{eid}") for eid in ext_ids) or '"_external_baseline_id"' in str(a.get("metrics_json") or ""):
            continue
        status = a["status"]
        if a.get("disqualified"):
            visual_state = "disqualified"
        elif a["arm_id"] in elite_arm_ids:
            visual_state = "elite"
        elif status == "done":
            visual_state = "done"
        elif status == "failed":
            visual_state = "failed"
        else:
            visual_state = "running"

        nodes.append(
            {
                "id": a["arm_id"],
                "label": a["arm_name"],
                "round_num": int(a["round_num"]),
                "parent_id": a.get("parent_arm_id") or "",
                "status": status,
                "visual_state": visual_state,
                "disqualified": bool(a.get("disqualified")),
                "primary_metric": a.get("primary_metric"),
                "delta_vs_baseline": a.get("delta_vs_baseline") or "",
                "hypothesis": a.get("hypothesis") or "",
                "single_change": a.get("single_change") or "",
                "host_id": a.get("host_id") or "",
                "gpu_indices": a.get("gpu_indices") or "",
                "parent_commit": a.get("parent_commit") or "",
                "arm_commit": a.get("arm_commit") or "",
                "eval_hash_before": a.get("eval_hash_before") or "",
                "eval_hash_after": a.get("eval_hash_after") or "",
                "metrics_json": a.get("metrics_json") or "",
                "failure_reason": a.get("failure_reason") or "",
                "log_path": a.get("log_path") or "",
                "updated_at": a.get("updated_at") or "",
                "source_kind": "provisional_backend_report",
            }
        )
        if a.get("parent_arm_id"):
            edges.append(
                {
                    "from": a["parent_arm_id"],
                    "to": a["arm_id"],
                    "relation": "primary_lineage",
                }
            )

    bundle = {
        "schema": "labweft-research-engine-bridge/v2-zh",
        "exported_at": now_iso(),
        "provisional_notice": "以上为自动实验阶段性汇总，最终科学结论以人工复核与独立复现为准。",
        "campaign": {
            "campaign_id": c.campaign_id,
            "title": c.title,
            "dataset_task": c.dataset_task,
            "eval_protocol": c.eval_protocol,
            "primary_metric_name": c.primary_metric_name,
            "higher_is_better": c.higher_is_better,
            "baseline_arm": c.baseline_arm,
            "baseline_score": c.baseline_score,
            "execution_mode": c.execution_mode,
            "gpus_per_arm": c.gpus_per_arm,
            "contract_hash": c.contract_hash,
            "locked_contract_hash": ledger.get_locked_contract_hash(c.campaign_id),
        },
        "rounds": snap["rounds"],
        "nodes": nodes,
        "edges": edges,
        "map_elites": {
            "complexity_bins": list(COMPLEXITY_BINS),
            "complexity_labels_zh": COMPLEXITY_ZH,
            "mechanism_families": list(MECHANISM_FAMILIES),
            "family_labels_zh": FAMILY_ZH,
            "cells": elites,
        },
        "bandit_stats": bandit,
        "novelty_rejections": rejections,
        "holdout_seals": snap.get("holdout_seals") or [],
        "comparison_matrix": build_external_comparison_matrix(
            c.benchmarks,
            c.external_baselines,
            our_baseline_name=c.baseline_arm,
            our_arms=snap["arms"],
            higher_is_better_default=c.higher_is_better,
        ),
    }
    bundle["plain_digest"] = _generate_plain_chinese_digest(
        bundle,
        use_llm=summarize_plain_zh and c.novelty_llm_enabled,
        llm_model=c.novelty_model,
    )
    return bundle


def render_evolution_map_html(bundle: dict[str, Any]) -> str:
    """Render a pure-Chinese, research-first standalone interactive HTML map (engineering noise collapsed)."""
    title = html.escape(f"{bundle['campaign']['title']} · 研究进展总览")
    data_json = json.dumps(bundle, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title}</title>
<style>
  :root {{
    --bg: #f8fafc; --panel: #ffffff; --border: #e2e8f0; --text: #0f172a; --muted: #64748b;
    --elite: #d97706; --done: #059669; --fail: #dc2626; --disq: #7c3aed; --run: #2563eb;
    --elite-bg: #fffbeb; --done-bg: #ecfdf5; --fail-bg: #fef2f2;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: "PingFang SC", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, sans-serif; background: var(--bg); color: var(--text); line-height: 1.6; }}
  header {{ padding: 18px 24px; background: var(--panel); border-bottom: 1px solid var(--border); }}
  header h1 {{ margin: 0 0 4px 0; font-size: 20px; font-weight: 700; }}
  .sub {{ font-size: 13px; color: var(--muted); }}
  .wrap {{ max-width: 1320px; margin: 0 auto; padding: 18px 24px 36px; display: flex; flex-direction: column; gap: 16px; }}
  .summary-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }}
  @media (max-width: 900px) {{ .summary-grid {{ grid-template-columns: 1fr; }} }}
  .sum-card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
  .sum-card h3 {{ margin: 0 0 6px 0; font-size: 13px; color: var(--muted); font-weight: 600; }}
  .sum-card p {{ margin: 0; font-size: 14px; color: var(--text); }}
  .sum-card.highlight {{ border-left: 4px solid var(--done); background: #f0fdf4; }}
  .main-grid {{ display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); gap: 16px; }}
  @media (max-width: 1050px) {{ .main-grid {{ grid-template-columns: minmax(0, 1fr); }} }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; min-width: 0; }}
  .card h2 {{ margin: 0 0 10px 0; font-size: 15px; font-weight: 700; display: flex; justify-content: space-between; align-items: center; }}
  .legend {{ display: flex; gap: 14px; font-size: 12px; color: var(--muted); margin-bottom: 10px; flex-wrap: wrap; }}
  .dot {{ display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }}
  .tree-wrap {{ overflow: auto; min-height: 290px; max-height: 460px; border: 1px solid var(--border); border-radius: 10px; background: #fbfdff; padding: 8px; }}
  .detail-box {{ font-size: 14px; }}
  .detail-title {{ font-size: 16px; font-weight: 700; margin: 0 0 8px 0; }}
  .pill {{ display: inline-block; font-size: 12px; padding: 2px 9px; border-radius: 999px; font-weight: 600; margin-bottom: 10px; }}
  .pill.elite {{ background: var(--elite-bg); color: var(--elite); border: 1px solid #fde68a; }}
  .pill.done {{ background: var(--done-bg); color: var(--done); border: 1px solid #a7f3d0; }}
  .pill.running {{ background: #eff6ff; color: var(--run); border: 1px solid #bfdbfe; }}
  .pill.failed, .pill.disqualified {{ background: var(--fail-bg); color: var(--fail); border: 1px solid #fecaca; }}
  .detail-sec {{ margin-bottom: 12px; }}
  .detail-sec .lbl {{ font-size: 12px; color: var(--muted); font-weight: 600; margin-bottom: 3px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  .cell-filled {{ background: #f0fdf4; cursor: pointer; transition: background 0.15s; }}
  .cell-filled:hover {{ background: #fef3c7; }}
  .cell-empty {{ color: #94a3b8; text-align: center; }}
  .row-our-best {{ background: #f0fdf4; font-weight: 600; }}
  .row-our-base {{ background: #f8fafc; }}
  .src-tag {{ display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 999px; border: 1px solid var(--border); background: #fff; color: #334155; }}
  .src-tag.rerun {{ background: #ecfdf5; border-color: #a7f3d0; color: #047857; }}
  .src-tag.reported {{ background: #eff6ff; border-color: #bfdbfe; color: #1d4ed8; }}
  .score-win {{ color: #047857; font-weight: 700; }}
  .score-lose {{ color: #dc2626; font-weight: 700; }}
  details.tech-drawer {{ background: var(--panel); border: 1px dashed #cbd5e1; border-radius: 10px; padding: 12px 16px; color: var(--muted); font-size: 12px; }}
  details.tech-drawer summary {{ cursor: pointer; font-weight: 600; color: #475569; }}
  pre {{ background: #f8fafc; padding: 10px; border-radius: 6px; overflow: auto; font-size: 11px; border: 1px solid var(--border); }}
</style>
</head>
<body>
<header>
  <h1 id="hdr-title"></h1>
  <div class="sub" id="hdr-sub"></div>
</header>

<div class="wrap">
  <section class="summary-grid" id="summary-grid"></section>

  <section class="card" id="comp-section" style="display:none;">
    <h2>多测试集 × 外部对比文章 正面胜负对照表 <span class="sub" id="comp-status-sub"></span></h2>
    <div style="overflow-x:auto;" id="comp-wrap"></div>
  </section>

  <section class="main-grid">
    <div class="card">
      <h2>研究思路演进图 <span class="sub">点击任意思路卡片，右侧用大白话展开原理与结果</span></h2>
      <div class="legend">
        <span><i class="dot" style="background:var(--elite)"></i>当前领先思路</span>
        <span><i class="dot" style="background:var(--done)"></i>有效验证通过</span>
        <span><i class="dot" style="background:var(--run)"></i>进行中 / 立项方案</span>
        <span><i class="dot" style="background:var(--fail)"></i>效果不佳或失败</span>
        <span><i class="dot" style="background:var(--disq)"></i>违规已剔除</span>
      </div>
      <div class="tree-wrap" id="tree-wrap"></div>
    </div>

    <div class="card">
      <h2>思路大白话解读</h2>
      <div class="detail-box" id="inspector">点击左侧演进图或下方对比表中的任意一项，查看它改了什么、为什么有效、以及实测结果。</div>
    </div>
  </section>

  <section class="card">
    <h2>不同方向 × 改动幅度 效果对照表 <span class="sub">帮我们看清“改得少又效果好”的简洁方案，以及还有哪些空白方向没试过</span></h2>
    <div id="grid-wrap"></div>
  </section>

  <details class="tech-drawer">
    <summary>底层工程与防篡改校验记录（日常看研究进展无需展开）</summary>
    <div id="tech-body" style="margin-top:10px;"></div>
  </details>
</div>

<script>
const DATA = {data_json};
const C = DATA.campaign;
const D = DATA.plain_digest || {{}};
const NOTES = D.node_notes || {{}};
const COLORS = {{ elite: "#d97706", done: "#059669", failed: "#dc2626", disqualified: "#7c3aed", running: "#2563eb" }};
const STATE_ZH = {{ elite: "领先思路", done: "有效通过", failed: "未能跑通", disqualified: "违规剔除", running: "运行中" }};

function esc(s) {{
  return String(s ?? "").replace(/[&<>"]/g, ch => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}})[ch]);
}}

document.getElementById("hdr-title").textContent = C.title;
document.getElementById("hdr-sub").textContent = `研究任务：${{C.dataset_task}} ｜ 核心衡量指标：${{C.primary_metric_name}}（${{C.higher_is_better ? "越高越好" : "越低越好"}}，基线 ${{C.baseline_score ?? "待测"}}）｜ 已探索 ${{DATA.nodes.length}} 条思路`;

document.getElementById("summary-grid").innerHTML = `
  <div class="sum-card"><h3>我们在解决什么问题</h3><p>${{esc(D.problem_plain)}}</p></div>
  <div class="sum-card highlight"><h3>目前最有效的突破</h3><p>${{esc(D.best_progress_plain)}}</p></div>
  <div class="sum-card"><h3>已排除的弯路</h3><p>${{esc(D.ruled_out_plain)}}</p></div>
  <div class="sum-card"><h3>下一步最值得试什么</h3><p>${{esc(D.next_step_plain)}}</p></div>
`;

const nodeById = Object.fromEntries(DATA.nodes.map(n => [n.id, n]));

function getTitle(n) {{
  const note = NOTES[n.id];
  return (note && note.title_zh) ? note.title_zh : (n.single_change || n.label);
}}

function inspectNode(id) {{
  const n = nodeById[id];
  if (!n) return;
  const note = NOTES[id] || {{}};
  const stLabel = STATE_ZH[n.visual_state] || n.visual_state;
  const metricText = (n.primary_metric !== null && n.primary_metric !== undefined)
    ? `${{Number(n.primary_metric).toFixed(4)}}（相对基线 ${{n.delta_vs_baseline || "已记录"}}）`
    : (n.visual_state === "running" ? "探索 / 运行中（随最新实验持续迭代更新）" : "无有效得分");
  let vgHtml = "";
  try {{
    const mj = n.metrics_json ? JSON.parse(n.metrics_json) : {{}};
    if (mj && mj._visual_gate && mj._visual_gate.enabled) {{
      const vg = mj._visual_gate;
      const vgStyle = vg.passed ? "color:var(--done);font-weight:600" : "color:var(--fail);font-weight:600";
      vgHtml = `<div class="detail-sec"><div class="lbl">视觉画面自动验收</div><div style="${{vgStyle}}">${{vg.passed ? "通过" : "未通过"}} · ${{esc(vg.summary_zh || "")}}</div></div>`;
    }}
  }} catch (_e) {{}}
  document.getElementById("inspector").innerHTML = `
    <div class="pill ${{esc(n.visual_state)}}">${{esc(stLabel)}}</div>
    <h3 class="detail-title">${{esc(getTitle(n))}}</h3>
    <div class="detail-sec">
      <div class="lbl">通俗原理解读（这招到底在干嘛）</div>
      <div>${{esc(note.plain_explain || n.hypothesis || "暂无补充解读。")}}</div>
    </div>
    <div class="detail-sec">
      <div class="lbl">实测结论</div>
      <div><strong>${{esc(note.takeaway_zh || metricText)}}</strong></div>
    </div>
    ${{vgHtml}}
    <div class="detail-sec">
      <div class="lbl">具体改动内容</div>
      <div>${{esc(n.single_change || "-")}}</div>
    </div>
    ${{n.failure_reason ? `<div class="detail-sec"><div class="lbl">未通过原因</div><div style="color:var(--fail)">${{esc(n.failure_reason)}}</div></div>` : ""}}
  `;
}}

// 0. Render Multi-Benchmark x External Papers Comparison Matrix (if configured)
(function renderComparisonMatrix() {{
  const cm = DATA.comparison_matrix;
  if (!cm || !cm.enabled || !cm.benchmarks || !cm.benchmarks.length) return;
  document.getElementById("comp-section").style.display = "block";
  const subEl = document.getElementById("comp-status-sub");
  subEl.textContent = cm.best_beats_all_external
    ? "我方最优方案已在所有已录外部文章和全部测试集上全面领先"
    : "同口径对照各测试集与外部论文成绩（绿色加粗表示超越所有外部文章）";

  const PARETO_ZH = {{
    all_improved: "全测试集提升",
    partial_improved: "部分提升无退化",
    mixed_tradeoff: "存在此消彼长",
    guard_violated: "跌破底线已拦截",
    no_gain: "暂无明显增益",
  }};

  // Best external score per benchmark for win-highlighting
  const bestExtByBench = {{}};
  for (const b of cm.benchmarks) {{
    const vals = (cm.rows || [])
      .filter(r => r.kind === "external" && r.scores && r.scores[b.id] !== null && r.scores[b.id] !== undefined)
      .map(r => Number(r.scores[b.id]));
    if (vals.length) {{
      bestExtByBench[b.id] = b.higher_is_better ? Math.max(...vals) : Math.min(...vals);
    }}
  }}

  let h = `<table><thead><tr><th>方法 / 对比文章</th><th>数据来源</th>`;
  for (const b of cm.benchmarks) {{
    const dir = b.higher_is_better ? "↑" : "↓";
    const meta = [];
    if (b.min_floor !== null && b.min_floor !== undefined) meta.push(`底线 ${{b.min_floor}}`);
    if (b.target !== null && b.target !== undefined) meta.push(`目标 ${{b.target}}`);
    h += `<th>${{esc(b.name_zh)}} ${{dir}}${{meta.length ? `<div class="sub">${{esc(meta.join(" · "))}}</div>` : ""}}</th>`;
  }}
  h += `<th>综合状态</th></tr></thead><tbody>`;

  for (const r of (cm.rows || [])) {{
    const rowCls = r.kind === "our_best" ? "row-our-best" : (r.kind === "our_baseline" ? "row-our-base" : "");
    const srcCls = r.source_type === "rerun_same_protocol" ? "rerun" : "reported";
    const clickAttr = (r.kind === "our_best" || r.kind === "our_arm") ? ` style="cursor:pointer" onclick="inspectNode('${{r.id}}')"` : "";
    const venueBadge = r.venue_year ? ` <span class="sub">（${{esc(r.venue_year)}}）</span>` : "";
    h += `<tr class="${{rowCls}}"${{clickAttr}}><td>${{esc(r.name)}}${{venueBadge}}</td>`;
    h += `<td><span class="src-tag ${{srcCls}}">${{esc(r.source_label_zh || r.source_type)}}</span></td>`;
    for (const b of cm.benchmarks) {{
      const v = r.scores ? r.scores[b.id] : null;
      const sd = r.stds ? r.stds[b.id] : null;
      if (v === null || v === undefined) {{
        h += `<td class="cell-empty">—</td>`;
      }} else {{
        const numTxt = (sd !== null && sd !== undefined)
          ? `${{Number(v).toFixed(2)}} ± ${{Number(sd).toFixed(2)}}`
          : `${{Number(v).toFixed(2)}}`;
        let cls = "";
        if (r.kind === "our_best" || r.kind === "our_arm") {{
          const extBest = bestExtByBench[b.id];
          const floorBad = (b.min_floor !== null && b.min_floor !== undefined) && (b.higher_is_better ? Number(v) < b.min_floor : Number(v) > b.min_floor);
          if (floorBad) {{
            cls = "score-lose";
          }} else if (extBest !== undefined && (b.higher_is_better ? Number(v) > extBest : Number(v) < extBest)) {{
            cls = "score-win";
          }}
        }}
        h += `<td class="${{cls}}">${{esc(numTxt)}}</td>`;
      }}
    }}
    const stTxt = (r.kind === "our_best" || r.kind === "our_arm")
      ? (PARETO_ZH[r.pareto_status] || r.pareto_status || "同口径实测")
      : (r.notes || (r.kind === "our_baseline" ? "起点基线" : "外部对照"));
    h += `<td>${{esc(stTxt)}}</td></tr>`;
  }}
  h += `</tbody></table>`;
  document.getElementById("comp-wrap").innerHTML = h;
}})();

// 1. Render semantic idea evolution tree (NO opaque arm IDs shown)
(function renderTree() {{
  const nodes = DATA.nodes;
  if (!nodes.length) {{
    document.getElementById("tree-wrap").innerHTML = `<div style="padding:20px;color:var(--muted)">暂未产生实验记录。</div>`;
    return;
  }}
  const byRound = new Map();
  for (const n of nodes) {{
    const r = n.round_num || 1;
    if (!byRound.has(r)) byRound.set(r, []);
    byRound.get(r).push(n);
  }}
  const rounds = [...byRound.keys()].sort((a,b) => a - b);
  const colW = 248, rowH = 82, padX = 20, padY = 26;
  const maxRows = Math.max(...rounds.map(r => byRound.get(r).length));
  const width = Math.max(660, rounds.length * colW + padX * 2);
  const height = Math.max(260, maxRows * rowH + padY * 2 + 24);
  const pos = {{}};
  rounds.forEach((r, ci) => {{
    byRound.get(r).forEach((n, ri) => {{
      pos[n.id] = {{ x: padX + ci * colW, y: padY + 20 + ri * rowH }};
    }});
  }});

  let svg = `<svg width="${{width}}" height="${{height}}" xmlns="http://www.w3.org/2000/svg">`;
  rounds.forEach((r, ci) => {{
    svg += `<text x="${{padX + ci * colW}}" y="16" fill="#64748b" font-size="12" font-weight="600">第 ${{r}} 阶段探索</text>`;
  }});
  for (const e of DATA.edges) {{
    const a = pos[e.from], b = pos[e.to];
    if (!a || !b) continue;
    const x1 = a.x + 208, y1 = a.y + 28, x2 = b.x, y2 = b.y + 28;
    const mx = (x1 + x2) / 2;
    svg += `<path d="M${{x1}},${{y1}} C${{mx}},${{y1}} ${{mx}},${{y2}} ${{x2}},${{y2}}" stroke="#94a3b8" stroke-width="1.8" fill="none"/>`;
  }}
  for (const n of nodes) {{
    const p = pos[n.id];
    const col = COLORS[n.visual_state] || "#2563eb";
    const fillBg = n.visual_state === "elite"
      ? "#fffbeb"
      : (n.visual_state === "done"
        ? "#f0fdf4"
        : (n.visual_state === "running" ? "#eff6ff" : "#fff5f5"));
    const titleTxt = getTitle(n);
    const shortTitle = titleTxt.length > 15 ? titleTxt.slice(0, 15) + "…" : titleTxt;
    const subTxt = (n.primary_metric !== null && n.primary_metric !== undefined)
      ? `${{STATE_ZH[n.visual_state]}} · ${{Number(n.primary_metric).toFixed(3)}}`
      : (STATE_ZH[n.visual_state] || "进行中");
    svg += `<g style="cursor:pointer" onclick="inspectNode('${{n.id}}')">
      <rect x="${{p.x}}" y="${{p.y}}" width="208" height="56" rx="10" fill="${{fillBg}}" stroke="${{col}}" stroke-width="${{n.visual_state === 'elite' ? 2.4 : 1.3}}"/>
      <text x="${{p.x + 12}}" y="${{p.y + 23}}" fill="#0f172a" font-size="12.5" font-weight="600">${{esc(shortTitle)}}</text>
      <text x="${{p.x + 12}}" y="${{p.y + 43}}" fill="${{col}}" font-size="11.5">${{esc(subTxt)}}</text>
    </g>`;
  }}
  svg += `</svg>`;
  document.getElementById("tree-wrap").innerHTML = svg;
  const firstBest = nodes.find(n => n.visual_state === "elite") || nodes[nodes.length - 1];
  if (firstBest) inspectNode(firstBest.id);
}})();

// 2. Render MAP-Elites in pure Chinese (Mechanism Family x Complexity)
(function renderGrid() {{
  const bins = DATA.map_elites.complexity_bins;
  const binLabels = DATA.map_elites.complexity_labels_zh || {{}};
  const fams = DATA.map_elites.mechanism_families;
  const famLabels = DATA.map_elites.family_labels_zh || {{}};
  const bestByCell = {{}};
  for (const cell of DATA.map_elites.cells) {{
    const k = `${{cell.mechanism_family}}|${{cell.complexity_bin}}`;
    const cur = bestByCell[k];
    const better = !cur || (C.higher_is_better ? cell.primary_metric > cur.primary_metric : cell.primary_metric < cur.primary_metric);
    if (better) bestByCell[k] = cell;
  }}
  let h = `<table><thead><tr><th>思路方向 \\ 改动幅度</th>${{bins.map(b => `<th>${{esc(binLabels[b] || b)}}</th>`).join("")}}</tr></thead><tbody>`;
  for (const f of fams) {{
    h += `<tr><th>${{esc(famLabels[f] || f)}}</th>`;
    for (const b of bins) {{
      const cell = bestByCell[`${{f}}|${{b}}`];
      if (cell) {{
        const n = nodeById[cell.arm_id];
        const t = n ? getTitle(n) : cell.single_change;
        const scoreSub = (cell.primary_metric !== null && cell.primary_metric !== undefined)
          ? `得分 ${{Number(cell.primary_metric).toFixed(4)}}`
          : "已立项 / 待实测";
        h += `<td class="cell-filled" onclick="inspectNode('${{cell.arm_id}}')"><strong>${{esc(t.slice(0, 18))}}</strong><div class="sub">${{scoreSub}}</div></td>`;
      }} else {{
        h += `<td class="cell-empty">尚未探索</td>`;
      }}
    }}
    h += `</tr>`;
  }}
  h += `</tbody></table>`;
  document.getElementById("grid-wrap").innerHTML = h;
}})();

// 3. Collapsed technical audit drawer (hidden by default)
(function renderTechDrawer() {{
  const seals = DATA.holdout_seals || [];
  const rejs = DATA.novelty_rejections || [];
  const bandit = DATA.bandit_stats || [];
  document.getElementById("tech-body").innerHTML = `
    <p>${{esc(DATA.provisional_notice)}}</p>
    <p><strong>盲测封印状态：</strong>${{seals.length ? `已一次性开封（${{seals.map(s => `${{s.holdout_id}}=${{s.primary_metric}}`).join(", ")}}）` : "尚未开封（盲测集隔离保护中）"}}</p>
    <p><strong>重复思路自动拦截：</strong>共提前拦截 ${{rejs.length}} 条重复提案</p>
    <p><strong>契约防漂移指纹：</strong><code>${{esc(C.contract_hash)}}</code></p>
    ${{bandit.length ? `<pre>多模型动态调度统计：${{esc(JSON.stringify(bandit, null, 2))}}</pre>` : ""}}
  `;
}})();
</script>
</body>
</html>"""


def export_labweft_views(
    c: CampaignContract,
    ledger: ResearchLedger,
    evo: EvolutionStore,
    output_dir: Path | None = None,
    *,
    summarize_plain_zh: bool = True,
) -> dict[str, str]:
    out = (output_dir or (c.root / ".research")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    bundle = build_labweft_bundle(c, ledger, evo, summarize_plain_zh=summarize_plain_zh)
    bundle["renderer_version"] = RENDERER_VERSION
    bundle_path = out / "labweft_bundle.json"
    html_path = out / "evolution_map.html"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    html_path.write_text(render_evolution_map_html(bundle), encoding="utf-8")
    return {
        "bundle_json": str(bundle_path),
        "evolution_map_html": str(html_path),
        "nodes": str(len(bundle["nodes"])),
        "elites": str(len(bundle["map_elites"]["cells"])),
        "novelty_rejections": str(len(bundle["novelty_rejections"])),
    }


# ---------------------------------------------------------------------------
# Continuous Auto-Sync for All Campaign Directories (RSI DB / YAML / Stage 0 / status_map)
# ---------------------------------------------------------------------------

_FRIENDLY_CAMPAIGN_TITLES_ZH: dict[str, str] = {
    "newton-solver-auto-20261204": "Newton GPU 物理求解器 · 四赛道并行自动科研",
    "dex-lodo-20261203": "灵巧手跨数据集零样本（Dex-LODO）与魔方操作",
    "omniphys-jepa-20261202": "OmniPhys-JEPA 视触觉多任务与 OmniReset 闭环",
    "vt-jepa-vtwam-taco-20261129": "VT-JEPA 视触觉表征 vs VT-WAM & TACO 正面消融",
    "vt-jepa-bugfix-20261202": "VT-JEPA 评测口径修复与多任务复验",
    "dex-peer-std-20261202": "灵巧手跨论文同口径基准对比（Dex-Peer-Std）",
    "dex-superufo-long-20261201": "灵巧手 SuperUFO 长程训练与稳定化",
    "dex-superufo-intact-20261129": "灵巧手 SuperUFO × INTACT 表征联合消融",
    "dex-paradigm-bench-20261129": "灵巧手多范式算法对比基准",
    "rgbd-intact-ablation-20261129": "RGB-D 深度表征 × INTACT 非对称融合消融",
    "rgbd-robotwin-20261129": "RGB-D RoboTwin 抗空洞与泛化评测",
    "vt-jepa-explore-r2-20261129": "VT-JEPA 第二轮深度机制探索",
    "vt-jepa-method-ablation-20261129": "VT-JEPA 解耦双流结构方法消融",
    "vt-jepa-upgrade-20261128": "VT-JEPA 视触觉架构升级迭代",
    "vt-jepa-full-suite-20261128": "VT-JEPA 全套盲插拔与防滑评测",
    "vt-jepa-peer-bench-20261128": "VT-JEPA 外部基线正面基准对比",
    "vt-jepa-auto-20261127": "VT-JEPA 双流视触觉首轮自动科研",
    "intact-dagger-rl-auto-20261127": "INTACT-DAgger-RL 冻结表征多轮失败回滚",
    "20261126_t-0009-auto-research-jepa-ttt-i": "JEPA-TTT 潜空间动力学测试时持续适应",
    "20261127_t-0020-auto-research-intact-dag": "T-0020 INTACT 多轮失败回滚 DAgger-RL",
    "20261127_t-0021-auto-research-vt-jepa-in": "T-0021 解耦双流视触觉 VT-JEPA 自动科研",
    "scene2sim_bench_20261202": "Scene2Sim 真实场景一键重建与仿真评测",
    "roboras-calib-auto-20261110": "RoboRAS Real2Sim 联合贝叶斯整机标定",
    "isaac-sorting-bench-20261201": "Isaac 工业分拣闭环基准测试",
    "industrial-bench-luna-20261127": "工业具身 Luna 产线真物理核验基准",
    "simbench-gym-anything-20261120": "Gym-Anything 通用仿真基准评估",
    "omniphys-omnireset-20261203": "OmniPhys × OmniReset UR5e 精密插孔与抽屉闭环",
    "omniphys-b2v5-20261203": "OmniPhys B2v5 多任务统一策略消融",
    "omniphys-nist-ins-20261203": "OmniPhys NIST 工业精密插入基准测试",
    "omniphys-nist-20261203": "OmniPhys NIST 工业装配任务评估",
    "omniphys-ga-pencap-20261203": "OmniPhys 笔帽装配（PenCap）长程操作评测",
    "omniphys-p7-20261204": "OmniPhys 第七阶段 DINO 视触觉策略优化",
    "homeworld-bench-20261202": "HomeWorld 家庭场景具身仿真基准",
    "rgbd-intact-cleanfix-20261202": "RGB-D 深度表征清洁口径预训练复测",
    "rtw-clean50-rgbd-20261202": "RoboTwin 50 任务 RGB-D 深度表征基准",
    "vt-jepa-vtwam-cleanfix-20261202": "VT-JEPA 与 VT-WAM 统一口径清理复测",
    "vt-jepa-intact-20261127": "VT-JEPA 与 INTACT 视触觉融合初探",
    "vla-flow-rl-bench-20261128": "VLA 流式策略强化学习基准对比",
    "vla-flow-rl-wave2-20261129": "VLA 流式强化学习第二轮抗遮挡探索",
    "vla-posttrain-bench-20261128": "VLA 后训练微调算法基准对比",
    "vla-posttrain-wave2-20261129": "VLA 后训练第二轮泛化验证",
    "superufo-iter-20261127": "SuperUFO 策略迭代与防滑控制优化",
    "superufo_v5_cache": "SuperUFO v5 轨迹缓存与训练加速",
}


def _friendly_campaign_title_zh(slug: str, raw_title: str = "") -> str:
    if slug in _FRIENDLY_CAMPAIGN_TITLES_ZH:
        return _FRIENDLY_CAMPAIGN_TITLES_ZH[slug]
    if raw_title and re.search(r"[\u4e00-\u9fff]", raw_title):
        return raw_title.strip()
    low = slug.lower()
    if low.startswith("omniphys-"):
        sub = re.sub(r"^omniphys-|[-_]202\d{5}$", "", low)
        return f"OmniPhys 视触觉专项 · {sub}"
    if low.startswith("newton-"):
        sub = re.sub(r"^newton-|[-_]202\d{5}$", "", low)
        return f"Newton GPU 物理求解器 · {sub}"
    if low.startswith("dex-"):
        sub = re.sub(r"^dex-|[-_]202\d{5}$", "", low)
        return f"灵巧手专项研究 · {sub}"
    if low.startswith("vt-jepa-"):
        sub = re.sub(r"^vt-jepa-|[-_]202\d{5}$", "", low)
        return f"VT-JEPA 视触觉研究 · {sub}"
    if low.startswith("rgbd-"):
        sub = re.sub(r"^rgbd-|[-_]202\d{5}$", "", low)
        return f"RGB-D 深度表征 · {sub}"
    if low.startswith("vla-"):
        sub = re.sub(r"^vla-|[-_]202\d{5}$", "", low)
        return f"VLA 后训练与强化学习 · {sub}"
    return raw_title or slug


def _safe_node_id(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("_")
    return (s or "node")[:64]


def _iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val))
    return float(m.group(0)) if m else None


def _load_yaml_light(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8", errors="ignore")
    try:
        import yaml  # type: ignore

        loaded = yaml.safe_load(raw)
        if isinstance(loaded, dict):
            return loaded
    except Exception:
        pass
    out: dict[str, Any] = {}
    for ln in raw.splitlines():
        if not ln.strip() or ln.lstrip().startswith("#") or ln.startswith((" ", "\t", "-")):
            continue
        if ":" in ln:
            k, v = ln.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if v.lower() in ("null", "none", ""):
                out[k] = None
            elif v.lower() in ("true", "false"):
                out[k] = v.lower() == "true"
            else:
                out[k] = v
    return out


def _infer_family_and_complexity(text: str) -> tuple[str, str]:
    low = text.lower()
    if any(k in low for k in ("loss", "sigreg", "infonce", "kl", "contrast", "barrier", "penalty", "reward", "互补", "屏障", "损失")):
        fam = "loss_objective"
    elif any(k in low for k in ("nobypass", "no_xmod", "no-physics", "ablat", "clean", "prune", "减法", "去掉", "精简")):
        fam = "ablation_subtraction"
    elif any(k in low for k in ("dagger", "data", "sample", "lodo", "ood", "augment", "replay", "采样", "数据")):
        fam = "data_sampling"
    elif any(k in low for k in ("ema", "lr", "adam", "precond", "solver", "ipm", "vbd", "xpbd", "opt", "预条件", "内点", "优化", "步长")):
        fam = "optimization"
    elif any(k in low for k in ("adjoint", "diff", "implicit", "bound", "certificate", "physics", "守恒", "伴随", "理论", "约束", "弹性体")):
        fam = "theory_constraint"
    else:
        fam = "architecture"

    if any(k in low for k in ("nobypass", "ema", "cg1", "cleanstd", "cleanact", "no_xmod", "极简")):
        comp = "minimal"
    elif any(k in low for k in ("unified", "full", "dual", "coupled", "superufo", "omniphys", "融合", "主方案", "联合")):
        comp = "substantial"
    else:
        comp = "moderate"
    return fam, comp


def _humanize_arm_title_zh(name: str, extra: str = "") -> str:
    clean = str(name or "").strip().strip("`")
    if not clean:
        return "实验思路"
    # Already contains Chinese characters
    if re.search(r"[\u4e00-\u9fff]", clean):
        return clean[:48]
    low = clean.lower()
    tags: list[str] = []
    if "nobypass" in low:
        tags.append("去旁路精简")
    elif "bypass" in low:
        tags.append("保留旁路")
    if "block_sigreg" in low or "b1b" in low:
        tags.append("分块 SIGReg 正则")
    elif "global_sigreg" in low or "b1_" in low:
        tags.append("全局 SIGReg")
    if "infonce" in low:
        tags.append("跨模态 InfoNCE")
    if "event_jepa" in low:
        tags.append("事件驱动 JEPA")
    if "sphere" in low:
        tags.append("超球面约束")
    if "euclid" in low:
        tags.append("欧氏流匹配")
    if "superufo" in low:
        tags.append("SuperUFO 策略")
    if "vt" in re.split(r"[^a-z0-9]+", low) or "tactile" in low:
        tags.append("视触觉融合")
    if "ema" in re.split(r"[^a-z0-9]+", low):
        tags.append("EMA 平滑")
    if "dino" in low:
        tags.append("DINOv2 视觉主干")
    if "resnet" in low:
        tags.append("ResNet 主干")
    if "decoupled" in low:
        tags.append("解耦双流")
    if "dagger" in low:
        tags.append("在线 DAgger")
    if "base" in low or "baseline" in low or re.match(r"^[abm]?0[_-]", low):
        tags.append("基线对照")
    if "pivot" in low:
        prefix_task = "手内旋转 · "
    elif "slip" in low:
        prefix_task = "防滑提举 · "
    elif "sort" in low:
        prefix_task = "盲分拣 · "
    elif "peg" in low:
        prefix_task = "精密插孔 · "
    elif "drawer" in low:
        prefix_task = "抽屉操作 · "
    else:
        prefix_task = ""
    if tags:
        dedup = list(dict.fromkeys(tags))[:3]
        return f"{prefix_task}{' + '.join(dedup)}（{clean[:18]}）"
    return clean[:40]


def _parse_status_map_md(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    txt = path.read_text(encoding="utf-8", errors="ignore")
    meta: dict[str, Any] = {"title": "", "run_date": "", "eval_protocol": "", "arms": []}
    for ln in txt.splitlines():
        if ln.startswith("# 自动整理研究地图："):
            meta["title"] = ln.split("：", 1)[1].strip()
        elif ln.startswith("- 实验时间："):
            meta["run_date"] = ln.split("：", 1)[1].strip()
        elif ln.startswith("- 评测协议："):
            meta["eval_protocol"] = ln.split("：", 1)[1].strip()
        elif ln.startswith("| `") and ln.count("|") >= 5:
            cols = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(cols) >= 4:
                aname = cols[0].strip("` ")
                score_raw = cols[1].replace("*", "").strip()
                aux = cols[2].strip()
                dlt = cols[3].strip()
                score = _parse_float(score_raw) if score_raw not in ("-", "", "运行中") else None
                status = "running" if ("运行中" in aux or "待评估" in aux or score is None) else "done"
                meta["arms"].append(
                    {
                        "arm_name": aname,
                        "primary_metric": score,
                        "aux_metric": aux,
                        "delta_vs_baseline": "" if dlt == "-" else dlt,
                        "status": status,
                    }
                )
    return meta


def _parse_campaign_report_arms(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract markdown table rows & bullet takeaways from campaign_report.md as fallback/enrichment."""
    if not path.exists():
        return [], []
    txt = path.read_text(encoding="utf-8", errors="ignore")
    arms: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()
    for ln in txt.splitlines():
        s = ln.strip()
        if s.startswith("- **") and len(s) < 220 and len(notes) < 8:
            notes.append(re.sub(r"[`*]", "", s[2:]).strip())
        if s.startswith("|") and s.count("|") >= 4 and not re.match(r"^\|\s*[-:]+", s):
            cols = [c.strip() for c in s.strip("|").split("|")]
            first = re.sub(r"[`*]", "", cols[0]).strip()
            if not first or first.lower() in ("arm", "round", "split", "method", "方法", "实验"):
                continue
            if first.lower().startswith("external reference"):
                continue
            # Look for percentage or decimal score across columns
            scores = []
            for c in cols[1:]:
                c_clean = re.sub(r"[`*]", "", c)
                m = re.search(r"(\d+(?:\.\d+)?)\s*%", c_clean)
                if m:
                    scores.append(float(m.group(1)))
            if not scores and len(cols) >= 3 and re.match(r"^[A-Z]\d+[_\s]", first):
                # Training summary row without % score
                key = first.split()[0]
                if key not in seen:
                    seen.add(key)
                    arms.append(
                        {
                            "arm_name": key,
                            "primary_metric": None,
                            "aux_metric": re.sub(r"[`*]", "", cols[1])[:120],
                            "delta_vs_baseline": "",
                            "status": "done" if "rc=0" in s else "running",
                            "hypothesis": re.sub(r"[`*]", "", " · ".join(cols[1:4]))[:220],
                        }
                    )
                continue
            if scores and (re.match(r"^[A-Za-z0-9_.-]+", first) or "`" in cols[0]):
                key = first.split("(")[0].strip()
                if key in seen or len(key) > 64:
                    continue
                seen.add(key)
                # Prefer macro/last percentage column
                val = scores[-1]
                arms.append(
                    {
                        "arm_name": key,
                        "primary_metric": val,
                        "aux_metric": re.sub(r"[`*]", "", " · ".join(cols[1:min(len(cols), 5)]))[:140],
                        "delta_vs_baseline": "",
                        "status": "done",
                        "hypothesis": re.sub(r"[`*]", "", cols[0])[:160],
                    }
                )
    return arms, notes


def _collect_source_files_and_fingerprint(
    campaign_dir: Path,
    rsi_db: Path | None = None,
    campaign_id: str | None = None,
) -> tuple[str, float, list[Path]]:
    patterns = [
        "campaign.yaml",
        "status_map.md",
        "campaign_report.md",
        "status_card.json",
        "drover_auto_summary.json",
        "reviewed_study.json",
        "research_master_plan.md",
        "handoff.md",
        "math_framework.md",
        "stage0_*.json",
    ]
    files: list[Path] = []
    for pat in patterns:
        if "*" in pat:
            files.extend(sorted(campaign_dir.glob(pat)))
        else:
            p = campaign_dir / pat
            if p.exists() and p.is_file():
                files.append(p)
    # Track subdirs (e.g. newton track1_gpu_ipc/stage0/*)
    for tdir in sorted(campaign_dir.glob("track*")):
        if tdir.is_dir():
            for sub in sorted(tdir.rglob("*")):
                if sub.is_file() and sub.suffix in (".md", ".json", ".yaml", ".yml") and sub.stat().st_size < 2_000_000:
                    files.append(sub)

    h = hashlib.sha256()
    h.update(RENDERER_VERSION.encode("utf-8"))
    # Prefer semantic timestamps (drover_auto_summary / research_master_plan / stage0 / campaign_report / status_map header)
    # over batch-rewritten status_map.md filesystem mtime so old November campaigns don't jump ahead of today's active work.
    semantic_ts = 0.0
    non_sm_mtime = 0.0
    sm_mtime = 0.0
    for f in files:
        try:
            st = f.stat()
            rel = str(f.relative_to(campaign_dir))
            h.update(rel.encode("utf-8"))
            h.update(f":{st.st_size}:{int(st.st_mtime)}:".encode("utf-8"))
            raw = f.read_bytes()
            h.update(hashlib.sha256(raw).digest())
            if f.name == "status_map.md":
                sm_mtime = max(sm_mtime, st.st_mtime)
                txt_head = raw[:800].decode("utf-8", errors="ignore")
                m_dt = re.search(r"-\s*实验时间：(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?", txt_head)
                if m_dt:
                    d_s = m_dt.group(1)
                    t_s = m_dt.group(2) or "00:00"
                    try:
                        dt = datetime.fromisoformat(f"{d_s}T{t_s}:00+08:00")
                        semantic_ts = max(semantic_ts, dt.timestamp())
                    except Exception:
                        pass
            else:
                non_sm_mtime = max(non_sm_mtime, st.st_mtime)
                if f.name == "drover_auto_summary.json":
                    try:
                        obj = json.loads(raw.decode("utf-8", errors="ignore"))
                        bjt = obj.get("updated_at_beijing")
                        if bjt:
                            dt = datetime.fromisoformat(str(bjt))
                            semantic_ts = max(semantic_ts, dt.timestamp())
                    except Exception:
                        pass
                elif f.name == "status_card.json":
                    try:
                        obj = json.loads(raw.decode("utf-8", errors="ignore"))
                        cst_s = str(obj.get("updated_at_cst") or "").replace(" CST", "").strip()
                        if cst_s:
                            m_cst = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?", cst_s)
                            if m_cst:
                                sec = m_cst.group(3) or "00"
                                dt = datetime.fromisoformat(f"{m_cst.group(1)}T{m_cst.group(2)}:{sec}+08:00")
                                semantic_ts = max(semantic_ts, dt.timestamp())
                    except Exception:
                        pass
        except Exception:
            continue

    cid = campaign_id or campaign_dir.name
    if rsi_db and rsi_db.exists():
        try:
            con = sqlite3.connect(f"file:{rsi_db}?mode=ro", uri=True)
            row = con.execute(
                "SELECT updated_at, (SELECT COUNT(*) FROM arms WHERE campaign_id=?) AS ac, "
                "(SELECT MAX(updated_at) FROM arms WHERE campaign_id=?) AS au, "
                "(SELECT COUNT(*) FROM map_elites WHERE campaign_id=?) AS ec "
                "FROM campaigns WHERE campaign_id=?",
                (cid, cid, cid, cid),
            ).fetchone()
            con.close()
            if row:
                h.update(f"rsidb:{row}".encode("utf-8"))
                for ts_str in (row[0], row[2]):
                    if ts_str:
                        try:
                            dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                            semantic_ts = max(semantic_ts, dt.timestamp())
                        except Exception:
                            pass
        except Exception:
            pass

    latest_ts = max(semantic_ts, non_sm_mtime)
    if latest_ts <= 0.0:
        m8 = re.search(r"(202\d)(\d{2})(\d{2})", campaign_dir.name)
        if m8:
            try:
                latest_ts = datetime.fromisoformat(f"{m8.group(1)}-{m8.group(2)}-{m8.group(3)}T00:00:00+08:00").timestamp()
            except Exception:
                pass
    if latest_ts <= 0.0:
        latest_ts = sm_mtime or datetime.now(tz=timezone.utc).timestamp()

    return h.hexdigest()[:24], latest_ts, files


def _build_stage0_bundle(campaign_dir: Path, latest_ts: float) -> dict[str, Any] | None:
    """Build evolution bundle for Stage 0 multi-track auto-research campaigns (e.g. newton-solver-auto-20261204)."""
    slug = campaign_dir.name
    plan_md = campaign_dir / "research_master_plan.md"
    stage0_json = campaign_dir / "stage0_all_tracks.json"
    if not plan_md.exists() and not stage0_json.exists():
        return None

    plan_txt = plan_md.read_text(encoding="utf-8", errors="ignore") if plan_md.exists() else ""
    title_zh = _FRIENDLY_CAMPAIGN_TITLES_ZH.get(slug, slug)
    for ln in plan_txt.splitlines():
        if ln.startswith("# "):
            title_zh = ln[2:].strip()
            break
    goal_line = ""
    for ln in plan_txt.splitlines():
        if "目标：" in ln:
            goal_line = re.sub(r"[>*`]", "", ln.split("目标：", 1)[1]).strip()
            break

    tracks_data: dict[str, Any] = {}
    if stage0_json.exists():
        try:
            loaded = json.loads(stage0_json.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                tracks_data = loaded
        except Exception:
            pass

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    elites: list[dict[str, Any]] = []
    node_notes: dict[str, dict[str, str]] = {}
    track_summaries: list[str] = []

    if tracks_data:
        sorted_tracks = sorted(tracks_data.items(), key=lambda kv: kv[0])
        for ti, (tid, tinfo) in enumerate(sorted_tracks, start=1):
            if not isinstance(tinfo, dict):
                continue
            cn_name = str(tinfo.get("cn_name") or tid)
            radar = tinfo.get("radar") if isinstance(tinfo.get("radar"), dict) else {}
            arx = radar.get("arxiv_count", 0)
            oa = radar.get("openalex_count", 0)
            track_summaries.append(f"方向{ti}「{cn_name}」")
            ideation = tinfo.get("ideation") if isinstance(tinfo.get("ideation"), dict) else {}
            arms = ideation.get("arms") if isinstance(ideation.get("arms"), list) else []
            prev_root = ""
            for ai, arm in enumerate(arms):
                if not isinstance(arm, dict):
                    continue
                aname = str(arm.get("arm_name") or f"{cn_name}-方案{ai + 1}")
                nid = _safe_node_id(f"{tid}_arm{ai + 1}")
                sc = str(arm.get("single_change") or "")
                hyp = str(arm.get("hypothesis") or "")
                mech_raw = str(arm.get("mechanism_family") or "")
                prop_by = str(arm.get("proposed_by") or "")
                fam, comp = _infer_family_and_complexity(f"{aname} {mech_raw} {sc}")
                is_first = ai == 0
                nodes.append(
                    {
                        "id": nid,
                        "label": aname,
                        "round_num": ti,
                        "parent_id": prev_root if not is_first else "",
                        "status": "running",
                        "visual_state": "running",
                        "disqualified": False,
                        "primary_metric": None,
                        "delta_vs_baseline": "Stage 0 已立项",
                        "hypothesis": hyp[:360],
                        "single_change": sc[:360],
                        "host_id": "",
                        "gpu_indices": "",
                        "parent_commit": "",
                        "arm_commit": "",
                        "eval_hash_before": "",
                        "eval_hash_after": "",
                        "metrics_json": "",
                        "failure_reason": "",
                        "log_path": "",
                        "updated_at": _iso_from_ts(latest_ts),
                        "source_kind": "stage0_ideation",
                    }
                )
                if prev_root and not is_first:
                    edges.append({"from": prev_root, "to": nid, "relation": "track_variant"})
                if is_first:
                    prev_root = nid
                short_t = aname.split("：", 1)[0].strip() if "：" in aname else aname[:18]
                node_notes[nid] = {
                    "title_zh": f"{cn_name[:8]}·{short_t}"[:22],
                    "plain_explain": (hyp or sc or f"围绕「{cn_name}」提出的原创求解机制。").strip()[:240],
                    "takeaway_zh": f"Stage 0 调研完成（arXiv {arx} 篇 / OpenAlex {oa} 篇，提案模型 {prop_by or '多模型协同'}），等待进入 4090 实跑对比。",
                }
                elites.append(
                    {
                        "arm_id": nid,
                        "mechanism_family": fam,
                        "complexity_bin": comp,
                        "primary_metric": None,
                        "single_change": short_t,
                    }
                )

    if not nodes:
        # Fallback: parse ### headings from research_master_plan.md
        sections = re.findall(r"^###\s+(.+)$", plan_txt, re.M)
        for idx, sec in enumerate(sections[:8], start=1):
            nid = _safe_node_id(f"track_{idx}")
            nodes.append(
                {
                    "id": nid,
                    "label": sec.strip(),
                    "round_num": 1,
                    "parent_id": "",
                    "status": "running",
                    "visual_state": "running",
                    "disqualified": False,
                    "primary_metric": None,
                    "delta_vs_baseline": "Stage 0 立项",
                    "hypothesis": goal_line or sec.strip(),
                    "single_change": sec.strip(),
                    "host_id": "",
                    "gpu_indices": "",
                    "parent_commit": "",
                    "arm_commit": "",
                    "eval_hash_before": "",
                    "eval_hash_after": "",
                    "metrics_json": "",
                    "failure_reason": "",
                    "log_path": "",
                    "updated_at": _iso_from_ts(latest_ts),
                    "source_kind": "stage0_plan",
                }
            )
            node_notes[nid] = {
                "title_zh": sec.strip()[:22],
                "plain_explain": goal_line or f"围绕「{sec.strip()}」开展原创算法调研与基线对比设计。",
                "takeaway_zh": "Stage 0 总方案已定稿，准备启动 4090 实验验证。",
            }

    return {
        "schema": "labweft-research-engine-bridge/v2-zh",
        "renderer_version": RENDERER_VERSION,
        "exported_at": _iso_from_ts(latest_ts),
        "provisional_notice": "当前课题处于 Stage 0 多赛道方案收口与立项阶段；随着 4090 实跑结果落盘，本演进图将自动持续迭代更新。",
        "campaign": {
            "campaign_id": slug,
            "title": title_zh,
            "dataset_task": goal_line or title_zh,
            "eval_protocol": "Stage 0 文献雷达 + 四模型发散收口 -> 4090 实跑正交消融",
            "primary_metric_name": "待实跑指标（Stage 0）",
            "higher_is_better": True,
            "baseline_arm": "内置对照基线",
            "baseline_score": None,
            "execution_mode": "remote_gpu",
            "gpus_per_arm": 1,
            "contract_hash": hashlib.sha256(slug.encode()).hexdigest()[:16],
            "locked_contract_hash": "",
        },
        "rounds": [],
        "nodes": nodes,
        "edges": edges,
        "map_elites": {
            "complexity_bins": list(COMPLEXITY_BINS),
            "complexity_labels_zh": COMPLEXITY_ZH,
            "mechanism_families": list(MECHANISM_FAMILIES),
            "family_labels_zh": FAMILY_ZH,
            "cells": elites,
        },
        "bandit_stats": [],
        "novelty_rejections": [],
        "holdout_seals": [],
        "comparison_matrix": {"enabled": False, "benchmarks": [], "rows": []},
        "plain_digest": {
            "problem_plain": goal_line or f"本课题围绕「{title_zh}」开展多赛道并行自动科研，目标是在严苛物理/算法基准上正面超越现有内置基线。",
            "best_progress_plain": (
                f"已完成 Stage 0 文献调研与四模型方案收口，确立 {len(track_summaries)} 条独立赛道（{'、'.join(track_summaries[:4])}），共凝练 {len(nodes)} 套可证伪候选机制臂。"
                if track_summaries
                else f"已完成 Stage 0 方案规划，共凝练 {len(nodes)} 个待验证方向。"
            ),
            "ruled_out_plain": "已在方案评审阶段剔除依赖全局同步线搜索、破坏静态图并发或缺乏物理可证伪预测的粗糙路线。",
            "next_step_plain": "按赛道陆续在 4090 算力池启动基线复现与首轮消融实验，首份实测指标出炉后本图将自动升级为得分演化树。",
            "node_notes": node_notes,
        },
    }


def _load_status_card_light(campaign_dir: Path) -> dict[str, Any]:
    p = campaign_dir / "status_card.json"
    if not p.exists():
        return {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _extract_round_progress_nodes(campaign_dir: Path, status_card: dict[str, Any]) -> list[dict[str, Any]]:
    """Fallback timeline nodes from campaign_report.md / handoff.md sections + status_card.json.

    Ensures modern PILOT/ACTIVE campaigns that write round reports instead of legacy status_map.md
    still render fresh, up-to-date evolution maps on Drover /research.
    """
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(name: str, summary: str, status: str = "done", delta: str = "") -> None:
        clean_name = re.sub(r"[*`#]+", "", name).strip()[:72]
        if not clean_name or clean_name.lower() in seen:
            return
        seen.add(clean_name.lower())
        # Try extracting a clean headline percentage if present for visual positioning
        m_pct = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", summary)
        m_frac = re.search(r"\b(\d{1,3})\s*/\s*(\d{1,3})\b", summary)
        metric = None
        if m_pct:
            v = float(m_pct.group(1))
            if 0.0 <= v <= 100.0:
                metric = round(v, 2)
        elif m_frac:
            num, den = int(m_frac.group(1)), int(m_frac.group(2))
            if den >= 5 and 0 <= num <= den:
                metric = round((num / den) * 100.0, 2)
        nodes.append(
            {
                "arm_name": clean_name,
                "primary_metric": metric,
                "aux_metric": summary[:160],
                "delta_vs_baseline": delta[:80],
                "status": status,
                "hypothesis": summary[:220],
            }
        )

    for fn in ("campaign_report.md", "handoff.md"):
        rp = campaign_dir / fn
        if not rp.exists() or rp.stat().st_size < 40:
            continue
        lines = rp.read_text(encoding="utf-8", errors="ignore").splitlines()
        cur_heading = ""
        cur_bullets: list[str] = []

        def _flush() -> None:
            if not cur_heading:
                return
            low_h = cur_heading.lower()
            if any(k in low_h for k in ("目录", "reference", "附录", "算力合规", "文件索引")):
                return
            body = "；".join(cur_bullets[:3]).strip()
            if len(body) < 8:
                return
            is_run = any(w in (cur_heading + " " + body) for w in ("进行中", "在跑", "待验证", "继续运行", "下一步"))
            _add(cur_heading, body, status="running" if is_run else "done", delta=fn)

        for raw in lines:
            s = raw.strip()
            if s.startswith("## ") or s.startswith("### "):
                _flush()
                cur_heading = s.lstrip("#").strip()
                cur_bullets = []
            elif cur_heading and s and not s.startswith(("---", "```", "|", "!")):
                cleaned = re.sub(r"[>*`]+", "", s).lstrip("-•0123456789.、 ").strip()
                if len(cleaned) >= 10 and len(cur_bullets) < 3:
                    cur_bullets.append(cleaned[:120])
        _flush()
        if len(nodes) >= 8:
            break

    # Always append/ensure the freshest status_card lifecycle summary as the frontier node
    lc_state = str(status_card.get("lifecycle_state") or "").upper()
    lc_reason = str(status_card.get("lifecycle_reason_zh") or status_card.get("summary_zh") or "").strip()
    latest_h = str(status_card.get("latest_section_heading") or "").strip()
    upd_cst = str(status_card.get("updated_at_cst") or "").strip()
    if lc_reason or latest_h:
        frontier_name = f"最新进展（{upd_cst.replace(' CST', '')}）" if upd_cst else (latest_h or "最新阶段进展")
        frontier_status = "running" if lc_state in ("ACTIVE", "PILOT", "") else "done"
        _add(frontier_name, lc_reason or latest_h, status=frontier_status, delta=lc_state or "LIVE")

    return nodes[-12:]


def _build_directory_bundle(campaign_dir: Path, latest_ts: float) -> dict[str, Any] | None:
    """Build a pure-Chinese evolution bundle from campaign.yaml + status_map.md + status_card.json + campaign_report.md."""
    slug = campaign_dir.name
    yaml_meta = _load_yaml_light(campaign_dir / "campaign.yaml")
    status_card = _load_status_card_light(campaign_dir)
    sm = _parse_status_map_md(campaign_dir / "status_map.md")
    report_arms, report_notes = _parse_campaign_report_arms(campaign_dir / "campaign_report.md")

    auto_summary: dict[str, Any] = {}
    as_path = campaign_dir / "drover_auto_summary.json"
    if as_path.exists():
        try:
            loaded = json.loads(as_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(loaded, dict):
                auto_summary = loaded
        except Exception:
            pass

    arms_raw: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    # 1. Start from status_map.md arms
    for a in sm.get("arms") or []:
        nm = str(a.get("arm_name") or "").strip()
        if not nm or nm in seen_names:
            continue
        seen_names.add(nm)
        arms_raw.append(dict(a))

    # 2. Enrich with campaign_report.md when status_map is sparse (e.g. dex-lodo only has lodo_summary)
    if len(arms_raw) <= 2 and report_arms:
        for a in report_arms:
            nm = str(a.get("arm_name") or "").strip()
            if not nm or nm in seen_names:
                continue
            seen_names.add(nm)
            arms_raw.append(dict(a))

    # 3. Overlay live runs from drover_auto_summary.json
    for k, v in auto_summary.items():
        if not k.startswith("active_runs") or not isinstance(v, dict):
            continue
        for run_key, rinfo in v.items():
            if not isinstance(rinfo, dict):
                continue
            nm = str(run_key).strip()
            if nm in seen_names:
                continue
            seen_names.add(nm)
            st = str(rinfo.get("status") or "running").lower()
            src_step = rinfo.get("source_step")
            tgt_step = rinfo.get("target_total_steps")
            init_s = _parse_float(rinfo.get("initial_eval_strict_519"))
            init_l = _parse_float(rinfo.get("initial_eval_loose_519"))
            flags = " ".join(str(x) for x in (rinfo.get("key_flags") or []))
            aux_parts = []
            if src_step is not None and tgt_step is not None:
                aux_parts.append(f"续训步数 {src_step}→{tgt_step}")
            if init_s is not None:
                aux_parts.append(f"初始 strict={init_s * 100:.1f}%" if init_s <= 1.0 else f"初始 strict={init_s:.2f}")
            if init_l is not None:
                aux_parts.append(f"loose={init_l * 100:.1f}%" if init_l <= 1.0 else f"loose={init_l:.2f}")
            if flags:
                aux_parts.append(flags[:80])
            arms_raw.append(
                {
                    "arm_name": nm,
                    "primary_metric": (init_l * 100.0 if (init_l is not None and init_l <= 1.0) else init_l),
                    "aux_metric": " · ".join(aux_parts) or "4090 实时推进中",
                    "delta_vs_baseline": "在跑续训" if st == "running" else "",
                    "status": "running" if st != "done" else "done",
                    "hypothesis": f"4090 实时自动科研任务：{(' · '.join(aux_parts) or nm)}",
                }
            )
            # Also add completed_so_far sub-evaluations if present
            comp_map = rinfo.get("completed_so_far")
            if isinstance(comp_map, dict):
                for ck, cval in comp_map.items():
                    if not isinstance(cval, dict) or ck in seen_names:
                        continue
                    seen_names.add(ck)
                    sr_o = _parse_float(cval.get("sr_mt_obj_rand"))
                    strict_v = _parse_float(cval.get("strict"))
                    loose_v = _parse_float(cval.get("loose"))
                    metric_v = sr_o if sr_o is not None else loose_v
                    if metric_v is not None and metric_v <= 1.0:
                        metric_v *= 100.0
                    arms_raw.append(
                        {
                            "arm_name": ck,
                            "primary_metric": metric_v,
                            "aux_metric": f"strict={strict_v * 100:.1f}% · loose={loose_v * 100:.1f}%" if (strict_v is not None and loose_v is not None) else str(cval)[:120],
                            "delta_vs_baseline": "补测完成",
                            "status": "done",
                            "hypothesis": f"跨数据集零样本评测回填：{ck}",
                        }
                    )

    if not arms_raw:
        arms_raw = _extract_round_progress_nodes(campaign_dir, status_card)
    else:
        # Even when legacy table arms exist (e.g. modality-shortcut), append the freshest status_card frontier if newer
        lc_reason = str(status_card.get("lifecycle_reason_zh") or "").strip()
        upd_cst = str(status_card.get("updated_at_cst") or "").strip()
        if lc_reason and upd_cst:
            frontier_nm = f"最新实测（{upd_cst.replace(' CST', '')}）"
            if frontier_nm not in seen_names:
                lc_state = str(status_card.get("lifecycle_state") or "").upper()
                arms_raw.append(
                    {
                        "arm_name": frontier_nm,
                        "primary_metric": None,
                        "aux_metric": lc_reason[:180],
                        "delta_vs_baseline": lc_state or "最新",
                        "status": "running" if lc_state in ("ACTIVE", "PILOT", "") else "done",
                        "hypothesis": lc_reason[:220],
                    }
                )

    if not arms_raw:
        return None

    # Campaign metadata
    cid = str(yaml_meta.get("campaign_id") or slug)
    raw_title = str(yaml_meta.get("title") or sm.get("title") or slug)
    title_zh = _friendly_campaign_title_zh(slug, raw_title)
    dataset_task = str(yaml_meta.get("dataset_task") or sm.get("title") or title_zh)
    eval_protocol = str(yaml_meta.get("eval_protocol") or sm.get("eval_protocol") or "自动科研同口径评测")
    metric_cfg = yaml_meta.get("metric") if isinstance(yaml_meta.get("metric"), dict) else {}
    metric_name = str(metric_cfg.get("name") or "综合指标")
    higher_is_better = bool(metric_cfg.get("higher_is_better", True))
    baseline_arm = str(yaml_meta.get("baseline_arm") or "")
    baseline_score = _parse_float(yaml_meta.get("baseline_score"))

    # Determine baseline & best
    scored = [a for a in arms_raw if a.get("primary_metric") is not None]
    if baseline_score is None and scored:
        base_cand = next(
            (a for a in scored if any(k in a["arm_name"].lower() for k in ("base", "v0", "a0_", "m0_", "baseline"))),
            scored[-1],
        )
        baseline_arm = baseline_arm or base_cand["arm_name"]
        baseline_score = float(base_cand["primary_metric"])
    best_arm = None
    if scored:
        best_arm = max(scored, key=lambda x: float(x["primary_metric"])) if higher_is_better else min(scored, key=lambda x: float(x["primary_metric"]))

    # Cap display nodes to top 36 (keep best, baseline, running, and diverse entries) so SVG stays responsive
    if len(arms_raw) > 36:
        running_list = [a for a in arms_raw if a.get("status") == "running"]
        done_sorted = sorted(
            [a for a in arms_raw if a.get("status") != "running"],
            key=lambda x: (x.get("primary_metric") is None, -(float(x["primary_metric"]) if x.get("primary_metric") is not None else -1e9)),
        )
        keep = done_sorted[:24] + done_sorted[-6:] + running_list[:6]
        dedup_keep: list[dict[str, Any]] = []
        seen_k: set[str] = set()
        for a in keep:
            if a["arm_name"] not in seen_k:
                seen_k.add(a["arm_name"])
                dedup_keep.append(a)
        arms_raw = dedup_keep

    # Sort progression left-to-right: baseline -> lower scores -> higher scores -> running (latest frontier)
    def _sort_key(a: dict[str, Any]) -> tuple[int, float]:
        is_base = 0 if (baseline_arm and a["arm_name"] == baseline_arm) else 1
        if a.get("status") == "running":
            return (2, 0.0)
        v = a.get("primary_metric")
        if v is None:
            return (2, 1.0)
        return (is_base, float(v) if higher_is_better else -float(v))

    ordered = sorted(arms_raw, key=_sort_key)

    # Group into clean stages (<= 7 nodes per column)
    n_total = len(ordered)
    max_per_col = 7
    num_cols = max(1, (n_total + max_per_col - 1) // max_per_col)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    elites_map: dict[tuple[str, str], dict[str, Any]] = {}
    node_notes: dict[str, dict[str, str]] = {}
    col_anchor_id: dict[int, str] = {}

    for idx, a in enumerate(ordered):
        aname = a["arm_name"]
        nid = _safe_node_id(f"{slug}_{idx + 1}_{aname[:24]}")
        col = min(num_cols, (idx // max_per_col) + 1)
        val = a.get("primary_metric")
        status = a.get("status") or ("done" if val is not None else "running")
        if best_arm is not None and aname == best_arm["arm_name"] and status == "done":
            vstate = "elite"
        elif status == "running":
            vstate = "running"
        elif status == "failed":
            vstate = "failed"
        else:
            vstate = "done"

        dlt = str(a.get("delta_vs_baseline") or "")
        if not dlt and val is not None and baseline_score is not None:
            dlt = f"{float(val) - float(baseline_score):+.2f}"

        aux = str(a.get("aux_metric") or "")
        hyp = str(a.get("hypothesis") or "")
        title_node = _humanize_arm_title_zh(aname, aux)
        parent_id = col_anchor_id.get(col - 1, "") if col > 1 else ""
        if col not in col_anchor_id or vstate == "elite":
            col_anchor_id[col] = nid

        nodes.append(
            {
                "id": nid,
                "label": aname,
                "round_num": col,
                "parent_id": parent_id,
                "status": status,
                "visual_state": vstate,
                "disqualified": False,
                "primary_metric": val,
                "delta_vs_baseline": dlt,
                "hypothesis": hyp or f"探索方案「{title_node}」，评估明细：{aux or '见指标汇总'}。",
                "single_change": aux or aname,
                "host_id": "",
                "gpu_indices": "",
                "parent_commit": "",
                "arm_commit": "",
                "eval_hash_before": "",
                "eval_hash_after": "",
                "metrics_json": "",
                "failure_reason": "",
                "log_path": "",
                "updated_at": _iso_from_ts(latest_ts),
                "source_kind": "auto_campaign_sync",
            }
        )
        if parent_id:
            edges.append({"from": parent_id, "to": nid, "relation": "stage_progression"})

        node_notes[nid] = {
            "title_zh": title_node,
            "plain_explain": hyp or (f"基于本课题实验框架测试「{title_node}」，细项表现：{aux}。" if aux else f"测试方案「{title_node}」在核心基准上的效果。"),
            "takeaway_zh": (
                f"实测 {float(val):.2f}（相对基线 {dlt or '已记录'}）{(' · ' + aux[:80]) if aux else ''}"
                if val is not None
                else f"当前状态：{aux or '正在 4090 上持续推进中'}"
            ),
        }

        if val is not None:
            fam, comp = _infer_family_and_complexity(f"{aname} {aux} {hyp}")
            cur = elites_map.get((fam, comp))
            better = cur is None or (
                float(val) > float(cur["primary_metric"]) if higher_is_better else float(val) < float(cur["primary_metric"])
            )
            if better:
                elites_map[(fam, comp)] = {
                    "arm_id": nid,
                    "mechanism_family": fam,
                    "complexity_bin": comp,
                    "primary_metric": float(val),
                    "single_change": title_node,
                }

    running_cnt = sum(1 for n in nodes if n["visual_state"] == "running")
    done_cnt = sum(1 for n in nodes if n["visual_state"] in ("done", "elite"))
    below_base = [
        n for n in nodes
        if n["primary_metric"] is not None and baseline_score is not None and (
            (float(n["primary_metric"]) < baseline_score) if higher_is_better else (float(n["primary_metric"]) > baseline_score)
        )
    ]

    card_reason = str(status_card.get("lifecycle_reason_zh") or "").strip()
    card_upd = str(status_card.get("updated_at_cst") or "").strip()
    best_plain = (
        f"【{card_upd or '最新'}】{card_reason}"
        if card_reason
        else (
            f"当前表现最优方案为「{_humanize_arm_title_zh(best_arm['arm_name'])}」，实测达到 {float(best_arm['primary_metric']):.2f}"
            + (f"（相对基线 {float(best_arm['primary_metric']) - baseline_score:+.2f}）" if baseline_score is not None else "")
            + (f"；此外还有 {running_cnt} 路新实验正在持续推进。" if running_cnt else "。")
            if best_arm is not None
            else f"当前共有 {running_cnt} 路实验正在运行，首轮指标回传后自动更新最优结果。"
        )
    )
    ruled_plain = (
        f"已在 {done_cnt} 组实测对比中识别出 {len(below_base)} 组低于基线（{baseline_score:.2f}）的弱势路线，避免在低效组合上继续消耗算力。"
        if below_base and baseline_score is not None
        else (report_notes[0] if report_notes else "已完成多组对照消融，未发现严重退化路线。")
    )
    next_plain = (
        f"持续跟踪当前 {running_cnt} 路在跑实验的收敛结果，并与领先方案做同口径复验；同步补齐对照表中仍为空白的机制组合。"
        if running_cnt
        else "建议围绕下方对照表中的空白机制组合发起下一轮针对性消融，并对当前最优方案补充多随机种子复现。"
    )

    return {
        "schema": "labweft-research-engine-bridge/v2-zh",
        "renderer_version": RENDERER_VERSION,
        "exported_at": _iso_from_ts(latest_ts),
        "provisional_notice": "本演进图由自动科研同步引擎根据最新实验记录与台账自动生成并持续迭代，最终结论以人工复核为准。",
        "campaign": {
            "campaign_id": cid,
            "title": title_zh,
            "dataset_task": dataset_task,
            "eval_protocol": eval_protocol,
            "primary_metric_name": metric_name,
            "higher_is_better": higher_is_better,
            "baseline_arm": baseline_arm or "基线方案",
            "baseline_score": baseline_score,
            "execution_mode": "remote_gpu",
            "gpus_per_arm": 1,
            "contract_hash": hashlib.sha256(cid.encode()).hexdigest()[:16],
            "locked_contract_hash": "",
        },
        "rounds": [],
        "nodes": nodes,
        "edges": edges,
        "map_elites": {
            "complexity_bins": list(COMPLEXITY_BINS),
            "complexity_labels_zh": COMPLEXITY_ZH,
            "mechanism_families": list(MECHANISM_FAMILIES),
            "family_labels_zh": FAMILY_ZH,
            "cells": list(elites_map.values()),
        },
        "bandit_stats": [],
        "novelty_rejections": [],
        "holdout_seals": [],
        "comparison_matrix": {"enabled": False, "benchmarks": [], "rows": []},
        "plain_digest": {
            "problem_plain": f"本课题聚焦「{title_zh}」（任务：{dataset_task[:90]}），核心衡量指标为「{metric_name}」（{'越高越好' if higher_is_better else '越低越好'}，基线 {f'{baseline_score:.2f}' if baseline_score is not None else '待测'}）。",
            "best_progress_plain": best_plain,
            "ruled_out_plain": ruled_plain,
            "next_step_plain": next_plain,
            "node_notes": node_notes,
        },
    }


def _merge_preserved_digest(new_bundle: dict[str, Any], old_bundle: dict[str, Any] | None) -> None:
    """Preserve previously LLM-refined Chinese plain_digest & node_notes when only refreshing template/new nodes."""
    if not isinstance(old_bundle, dict):
        return
    old_digest = old_bundle.get("plain_digest")
    new_digest = new_bundle.get("plain_digest")
    if not isinstance(old_digest, dict) or not isinstance(new_digest, dict):
        return
    old_notes = old_digest.get("node_notes") if isinstance(old_digest.get("node_notes"), dict) else {}
    new_notes = new_digest.get("node_notes") if isinstance(new_digest.get("node_notes"), dict) else {}
    # If old bundle had same node count and richer Chinese digest (e.g. generated by Gemini 4 Neon), preserve top-level prose
    old_nodes_cnt = len(old_bundle.get("nodes") or [])
    new_nodes_cnt = len(new_bundle.get("nodes") or [])
    if old_nodes_cnt == new_nodes_cnt and old_nodes_cnt > 0:
        for k in ("problem_plain", "best_progress_plain", "ruled_out_plain", "next_step_plain"):
            if old_digest.get(k):
                new_digest[k] = old_digest[k]
    for nid, ninfo in old_notes.items():
        if nid in new_notes and isinstance(ninfo, dict) and ninfo.get("plain_explain"):
            new_notes[nid] = ninfo
    new_digest["node_notes"] = new_notes


def sync_campaign_evolution_map(
    campaign_dir: Path,
    *,
    rsi_db: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally build/refresh `.research/evolution_map.html` for a single campaign directory."""
    if not campaign_dir.is_dir():
        return {"dir": str(campaign_dir), "status": "skipped_not_dir"}

    yaml_meta = _load_yaml_light(campaign_dir / "campaign.yaml")
    cid = str(yaml_meta.get("campaign_id") or campaign_dir.name)
    fp, latest_ts, src_files = _collect_source_files_and_fingerprint(campaign_dir, rsi_db=rsi_db, campaign_id=cid)
    if not src_files and not (rsi_db and rsi_db.exists()):
        return {"dir": campaign_dir.name, "status": "skipped_empty"}

    out_dir = campaign_dir / ".research"
    bundle_path = out_dir / "labweft_bundle.json"
    html_path = out_dir / "evolution_map.html"

    old_bundle: dict[str, Any] | None = None
    if bundle_path.exists():
        try:
            old_bundle = json.loads(bundle_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            old_bundle = None

    if (
        not force
        and old_bundle is not None
        and html_path.exists()
        and old_bundle.get("source_fingerprint") == fp
        and old_bundle.get("renderer_version") == RENDERER_VERSION
    ):
        return {"dir": campaign_dir.name, "status": "unchanged", "nodes": len(old_bundle.get("nodes") or [])}

    bundle: dict[str, Any] | None = None

    # Priority 1: Official RSI SQLite DB campaign with arms
    if rsi_db and rsi_db.exists() and (campaign_dir / "campaign.yaml").exists():
        try:
            con = sqlite3.connect(f"file:{rsi_db}?mode=ro", uri=True)
            ac = con.execute("SELECT COUNT(*) FROM arms WHERE campaign_id=?", (cid,)).fetchone()
            con.close()
            if ac and int(ac[0]) > 0:
                from .config import load_campaign

                c = load_campaign(campaign_dir)
                ledger = ResearchLedger(rsi_db)
                evo = EvolutionStore(rsi_db)
                bundle = build_labweft_bundle(c, ledger, evo, summarize_plain_zh=False)
                # Ensure friendly Chinese title if campaign.yaml title is purely English
                if campaign_dir.name in _FRIENDLY_CAMPAIGN_TITLES_ZH:
                    bundle["campaign"]["title"] = _FRIENDLY_CAMPAIGN_TITLES_ZH[campaign_dir.name]
                bundle["exported_at"] = _iso_from_ts(latest_ts)
                _merge_preserved_digest(bundle, old_bundle)
        except Exception:
            bundle = None

    # Priority 2: Directory experiment records (status_map.md / campaign_report.md / drover_auto_summary.json)
    # If a Stage 0 plan exists and directory records have 0 scored arms yet, prefer the rich Stage 0 multi-track bundle.
    if bundle is None:
        dir_bundle = _build_directory_bundle(campaign_dir, latest_ts)
        has_scored = bool(
            dir_bundle
            and any(n.get("primary_metric") is not None for n in (dir_bundle.get("nodes") or []))
        )
        if dir_bundle is not None and (has_scored or not (campaign_dir / "stage0_all_tracks.json").exists()):
            bundle = dir_bundle

    # Priority 3: Stage 0 multi-track planning campaign (research_master_plan.md / stage0_all_tracks.json)
    if bundle is None:
        bundle = _build_stage0_bundle(campaign_dir, latest_ts)

    if bundle is None:
        return {"dir": campaign_dir.name, "status": "skipped_no_data"}

    bundle["source_fingerprint"] = fp
    bundle["renderer_version"] = RENDERER_VERSION

    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    html_path.write_text(render_evolution_map_html(bundle), encoding="utf-8")
    try:
        os.utime(html_path, (latest_ts, latest_ts))
        os.utime(bundle_path, (latest_ts, latest_ts))
    except Exception:
        pass
    return {
        "dir": campaign_dir.name,
        "status": "updated",
        "nodes": len(bundle.get("nodes") or []),
        "title": bundle["campaign"]["title"],
    }


def sync_all_campaign_evolution_maps(
    campaigns_root: Path,
    *,
    rsi_db: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Scan all campaign directories under `campaigns_root` and incrementally refresh evolution maps."""
    if not campaigns_root.exists():
        return {"updated": 0, "unchanged": 0, "skipped": 0, "total_maps": 0, "items": []}
    updated = unchanged = skipped = 0
    items: list[dict[str, Any]] = []
    for ent in sorted(campaigns_root.iterdir()):
        if not ent.is_dir() or ent.name.startswith("."):
            continue
        res = sync_campaign_evolution_map(ent, rsi_db=rsi_db, force=force)
        items.append(res)
        st = res.get("status")
        if st == "updated":
            updated += 1
        elif st == "unchanged":
            unchanged += 1
        else:
            skipped += 1
    return {
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "total_maps": updated + unchanged,
        "items": items,
    }
