"""Outer-Loop Paper Writing & Independent Adversarial Review Pipeline.

Design pillars (2026-12-05):
1. Strict Dual-Style Fusion (injected into Draft, Polish, English & Revision passes):
   - Fixed Personal Style: distilled ONLY from user's formally published papers
     (`/opt/drover/research_engine/styles/personal_published_style.md`), never unpublished drafts.
   - Dynamic Domain Exemplar Style: fetched & distilled per-topic from high-impact published papers
     in the same subfield / target venue (`domain_exemplar_style.md`), including full-text sampling
     of top 3–5 exemplars covering full-paper structure, narrative/writing style, figure/plotting
     conventions, table & analysis patterns, and reviewer defenses.
2. Evidence-Bound Clean-Room Reconstruction (NO GPT in writing/polishing/revising):
   - Gemini 4 Neon drafts, polishes, revises, and translates using ONLY frozen evidence + dual styles.
   - GPT-6.2 Astra is STRICTLY barred from paper writing/polishing (dedicated to code/theory/review).
3. Deterministic 0-token Integrity Lock:
   - Verifies frozen numbers appear faithfully, flags banned AI-slop words, checks boundaries/limitations.
4. Independent 3-Model Adversarial Review:
   - GPT-6.2 Astra + Claude Opus 5.5 (100% independent external reviewers) + Gemini 4 Neon (tagged self-check).
"""
from __future__ import annotations

import concurrent.futures
import html as html_lib
import json
import re
import subprocess
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .feishu_publisher import compile_markdown_to_pdf, publish_document_to_feishu
from .github_sync import publish_paper_repo
from .ledger import now_iso
from .status_card import format_frozen_tables_for_prompt
from .thinker import parse_model_spec, run_thinker
from .venue_radar import (
    collect_comprehensive_corpus,
    expand_research_facets,
    search_arxiv,
    search_openalex_papers,
)

DEFAULT_PERSONAL_STYLE_PATH = Path("/opt/drover/research_engine/styles/personal_published_style.md")
DEFAULT_PUBLISHED_PAPERS_DIR = Path("/opt/drover/research_engine/styles/published_papers")
PYPDFIUM_PYTHON = Path("/home/drover/.venvs/figs/bin/python")
FORBIDDEN_WRITING_MODEL_SUBSTRINGS = ("gpt", "codex", "minimax", "tokenhub")


def assert_writing_model_allowed(model_spec: str, *, role_label: str = "writer") -> str:
    """Hard guard: GPT (GPT-6.2 Astra / codex) and MiniMax M4 are strictly barred from paper writing/polishing."""
    spec = (model_spec or "").strip() or "antigravity:gemini-4-neon"
    low = spec.lower()
    if any(bad in low for bad in FORBIDDEN_WRITING_MODEL_SUBSTRINGS):
        raise ValueError(
            f"Disallowed {role_label} model '{spec}': GPT/Codex is strictly barred from paper writing, "
            "polishing, revising, or translating (use 'antigravity:gemini-4-neon' or 'antigravity:claude-opus-5-5')."
        )
    return spec

BANNED_AI_SLOP_PATTERNS: tuple[tuple[str, str], ...] = (
    ("delve", r"\bdelv(?:e|es|ed|ing)\b"),
    ("tapestry", r"\btapestr(?:y|ies)\b"),
    ("groundbreaking", r"\bgroundbreaking\b"),
    ("revolutionary", r"\brevolutionar(?:y|ize|izes|izing)\b"),
    ("seamlessly", r"\bseamless(?:ly)?\b"),
    ("unprecedented", r"\bunprecedented\b"),
    ("pivotal", r"\bpivotal\b"),
    ("underscore", r"\bunderscor(?:e|es|ed|ing)\b"),
    ("in the realm of", r"\bin the realm of\b"),
    ("testament to", r"\btestament to\b"),
)

ACADEMIC_PAPER_FORM_RULES = """## 通用顶会/顶刊论文体裁与写作铁律（默认标准完整论文逻辑，严禁写成实验报告！）
0. **默认先生成中文正式学术论文初稿（通过全部审稿门禁后再按需出英文投稿版）**：
   - 按**正常完整顶会/顶刊论文逻辑**写作（ICML / NeurIPS / ICLR / CoRL / ICRA / T-RO / IJRR / SIGGRAPH 常规结构：标题 → 摘要 → 关键词 → I. 引言 → II. 相关工作 → III. 问题建模与方法 → IV. 实验设置与结果分析 → V. 讨论与局限性 → VI. 结论 → 参考文献），**切勿把 RSS 6 页短文格式默认套用到普通论文**；
   - 核心专业术语首次出现附规范英文对照（如“静力凝聚（Static Condensation）”），所有公式使用规范 LaTeX（`$...$` / `$$...$$`）。
1. **写事情、讲机理，不堆名词与长定语**：
   - 标题聚焦真实机器人/物理/学习问题与核心方法，**严禁塞入抽象底层工程词**（如“在静态 CUDA Graph 内”“Static-Graph”）；
   - 文首严禁写 `Target Track:`、`Open-Source Backend:`、`Stage-X`、`Scope Statement:`、`目标投稿定位：`、`对应定稿版本：` 等内部项目管理元信息；章节间不堆砌水平分割线 `---`；
   - 引言与方法直接描述物理动作、矛盾与机理，禁止长串前置定语、生造复合黑话和成堆括号注释。
2. **摘要与引言克制聚焦，非结果段不剧透细节与大批量数值**：
   - 摘要紧凑有力（中文 280–550 汉字；英文 150–230 词），讲清问题价值、核心矛盾、方法本质与最具代表性的核心结论；
   - 摘要、引言、相关工作、方法与结论以物理现象和因果机制为主，不罗列具体数据集名细目或大批量逐条数值对比。
3. **相关工作必须是分流派学术评述散文，文献充分且 100% 真实**：
   - 按技术流派组织 2–3 段完整评述（梳理机理演进与本质差异），不能只放“一句话 + 一张表”；
   - 参考文献须基于真实检索语料（常规完整论文 25–45 篇），严禁编造论文。
4. **方法用数学与算法语言表达，严禁泄漏代码标识符**：
   - 严禁在正文出现 `tests/test_*.py`、`.py` 文件名、`_kernel` 函数名、`use_xxx=False` 或 `--lr` 等代码参数开关。
5. **实验与表格规范（写 insight，不写实验报告）**：
   - 围绕科学问题命名小节，严禁 `(E1)/(E2)` 实验台编号和 `Key takeaways from Table` / `表 X 核心结论：1. 2. 3.`；
   - 正文不逐行复读表格数值，直讲现象与因果 insight；外部基线必须标清方法家族或已有求解器，避免看起来像纯内部消融；
   - **不同列含义的实验必须拆成独立表格**，严禁硬拼“上下表”并用斜杠拼列名；表格中严禁使用未定义生造缩写（如 `MJ-4`、`BF/SH`、`ovf`）或在数值格夹带解释括号；
   - 结果段严禁夹带括号式提前自我拆台（如“不过…有所取舍，见第 VI 节”），适用边界与反证统一在 Limitations 自然段客观交代一次即可。
6. **彻底清除 AI 腔与盘点起手句**：
   - 禁用“为此/这直指/围绕上述追问/极具说服力/清晰勾勒/颇具启发性/一举归零/全面崩塌/彻底根除/严丝合缝/有机统一”及 `delve/tapestry/groundbreaking/seamlessly/unprecedented/pivotal/underscores`；
   - 禁用 AI 盘点起手句（如“仍有四项明确边界。（1）…（2）…”、“这里浮现出三项清晰规律”、“Four clear boundaries remain.”、“Three insights follow from…”），直接用平实克制的连贯学术段落切入事实。
"""

RSS_LETTER_ONLY_RULES = r"""## RSS 2027 专用短文（Extended Abstract / Letter）附加体裁要求（仅当明确投 RSS 6 页短文时启用）
1. **5+1 页双栏漏斗叙事**：总篇幅严格控制在 **前 5 页满版平衡正文（含全部图与表）+ 第 6 页纯参考文献**（`\raggedbottom\clearpage` 起页，严禁第 6 页溢出孤行或孤表）；开篇从大格局切入，自然收拢到具体可验证小问题。
2. **用正常正文 `Hypothesis` 段替代传统 Contributions 列表**：引言中用极清晰、可证伪的 1–2 条核心假设收口（粗体引导的正常正文段落，**严禁加蓝色背景框、`tcolorbox` 或 Markdown `>` 蓝边引用块**），接一段连贯叙述交代验证方式。
3. **严格标准二图节奏**：首页仅放标题、摘要与引言（严禁把实验结果图放第 1 页顶部）；图 1（全链路方法说明图）放第 2 页方法处，图 2（核心结果图）放实验结果节。
"""


def audit_academic_paper_form(draft_text: str) -> list[str]:
    """Deterministic 0-token auditor catching experiment-report / engineering-memo anti-patterns (ZH & EN)."""
    text = draft_text or ""
    issues: list[str] = []

    # 1. Internal engineering / project-management headers (EN & ZH)
    header_pats = [
        (r"(?im)^\s*\*\*Target Track\*\*\s*:", "文首出现内部工程头 `Target Track:`（应删除，直接按学术论文排版）"),
        (r"(?im)^\s*\*\*Open-Source Backend\*\*\s*:", "文首出现内部工程头 `Open-Source Backend:`（应融入正文自然叙述）"),
        (r"(?im)^\s*\*\*Scope Statement\*\*\s*:", "正文出现 `Scope Statement:` 法律免责块（应自然融入 Problem Setup / Limitations 段落）"),
        (r"(?m)^\s*\*\*目标投稿定位\*\*\s*[：:]", "文首出现内部工程头 `目标投稿定位：`（应删除，直接进入正式论文摘要）"),
        (r"(?m)^\s*\*\*开源后端插件\*\*\s*[：:]", "文首出现内部工程头 `开源后端插件：`（应融入引言或方法自然叙述）"),
        (r"(?m)^\s*\*\*对应定稿版本\*\*\s*[：:]", "文首出现内部版本元信息 `对应定稿版本：`（应删除）"),
        (r"(?i)\bStage-[0-9]+\b", "正文泄漏内部阶段编号 `Stage-X`（如 Stage-3）"),
        (r"(?i)\bKey takeaways from Table\b", "实验节出现实验报告式 `Key takeaways from Table` 列表（应改写为连贯学术分析段落）"),
        (r"(?m)^(?:\*\*|###?\s*)表\s*\d+\s*核心结论", "实验节出现实验报告式 `表 X 核心结论` 列表（应改写为连贯学术分析段落）"),
        (r"(?i)\*Scope note\*", "正文反复穿插 `*Scope note*` 审稿补丁式道歉（应统一收拢至 Limitations 自然段）"),
        (r"（上[，,][^）]{1,40}）[与和]（下[，,][^）]{1,40}）", "出现硬拼“上下表”的表题（应拆分为各自独立的表格）"),
        (r"(?:仍有[二三四五六七八九\d]+项明确边界|这里浮现出[二三四五六七八九\d]+项清晰规律|Four clear boundaries remain|Three insights follow from)", "出现 AI 盘点起手句（应改为平实连贯的学术段落）"),
        (r"(?:一举归零|严丝合缝|有机统一|围绕上述追问|极具说服力|清晰勾勒|颇具启发性)", "出现中文 AI 套话（应改为平实克制的科研表述）"),
    ]
    for pat, msg in header_pats:
        if re.search(pat, text):
            issues.append(msg)

    # 2. Lab-bench numbered experiment subheadings like ### 4.1 ... (E1)
    bench_headings = re.findall(r"(?m)^#{2,4}\s+.*(?:\(E\d+\)|（E\d+）|\bExp\s*\d+\b|\bArm\s+[A-Z]?\d+\b).*$", text)
    if bench_headings:
        issues.append(f"实验小节使用实验室编号标题（{bench_headings[0].strip()[:60]}），应改为围绕科学问题命名的论文小节")

    # 3. Leaked code filenames / kernel identifiers / CLI flags in academic prose
    code_leaks: list[str] = []
    for pat, label in (
        (r"tests/test_[a-zA-Z0-9_]+\.py", "pytest 测试文件路径"),
        (r"\b_[a-z][a-z0-9_]*_kernel\b", "内部 GPU kernel 函数名"),
        (r"\buse_[a-z0-9_]+=(?:True|False|[0-9.]+)\b", "代码布尔开关参数"),
        (r"`[a-zA-Z0-9_/.-]+\.py`", "Python 源码文件名"),
    ):
        m = re.search(pat, text)
        if m:
            code_leaks.append(f"{label} (`{m.group(0)}`)")
    if code_leaks:
        issues.append("正文泄漏底层工程代码标识符（实验报告味过重）：" + "、".join(code_leaks))

    # 4. Bloated Abstract (EN > 260 words OR ZH > 700 Chinese chars)
    m_abs_en = re.search(r"(?is)^##\s+Abstract\s*\n(.*?)(?:\n##\s+|\Z)", text, re.M)
    if m_abs_en:
        abs_body = re.sub(r"\$[^$]+\$", "MATH", m_abs_en.group(1))
        abs_words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", abs_body))
        if abs_words > 260:
            issues.append(f"Abstract 过长且堆砌细节（约 {abs_words} 词，顶会标准应控制在 150–230 词）")
    m_abs_zh = re.search(r"(?is)^##\s+摘要\s*\n(.*?)(?:\n##\s+|\Z)", text, re.M)
    if m_abs_zh:
        abs_body = re.sub(r"\$[^$]+\$", "", m_abs_zh.group(1))
        abs_body = re.sub(r"\*\*关键词\*\*.*", "", abs_body)
        zh_chars = len(re.findall(r"[\u4e00-\u9fff]", abs_body))
        if zh_chars > 700:
            issues.append(f"中文摘要过长且堆砌细节（约 {zh_chars} 汉字，正式学术论文建议控制在 280–550 汉字）")

    # 5. Stub Related Work (table-only with minimal scholarly prose — EN & ZH)
    m_rw = re.search(r"(?is)^##\s+(?:[IVX\d]+[\.、]?\s*)?(?:Related Work|相关工作)\s*\n(.*?)(?:\n##\s+|\Z)", text, re.M)
    if m_rw:
        rw_lines = [
            ln for ln in m_rw.group(1).splitlines()
            if not ln.strip().startswith("|") and not ln.strip().startswith("**Table") and not ln.strip().startswith("**表")
        ]
        rw_prose = "\n".join(rw_lines)
        rw_en_words = len(re.findall(r"[A-Za-z]{2,}", rw_prose))
        rw_zh_chars = len(re.findall(r"[\u4e00-\u9fff]", rw_prose))
        if rw_en_words < 120 and rw_zh_chars < 220:
            issues.append(f"相关工作（Related Work）学术评述正文过薄（去表格后仅约 {rw_zh_chars} 汉字 / {rw_en_words} 英文词），应写成按技术流派分组的 2–3 段完整综述散文")

    # 6. Sparse references in full manuscript (EN & ZH)
    m_ref = re.search(r"(?is)^##\s+(?:[IVX\d]+[\.、]?\s*)?(?:References|参考文献)\s*\n(.*)", text, re.M)
    if m_ref:
        ref_count = len(re.findall(r"(?m)^\s*\[\d+\]", m_ref.group(1)))
        if 0 < ref_count < 15:
            issues.append(f"参考文献偏少（仅 {ref_count} 篇），正式顶会/顶刊论文应基于全面文献调研充分引证相关工作（建议 ≥25 篇）")

    return issues


def load_personal_published_style(style_path: Path = DEFAULT_PERSONAL_STYLE_PATH) -> str:
    if style_path.is_file():
        return style_path.read_text(encoding="utf-8")
    return (
        "# 个人已发表风格（兜底）\n"
        "- 开篇直切具体问题与系统矛盾，禁止空泛宏大叙事。\n"
        "- 先数学/概率建模重构，再清晰分模块或分步推导，绝不写工程流水账。\n"
        "- 明确适用边界，实验结论平实克制，禁用浮夸形容词。\n"
    )


def _clean_html_text(raw_html: str) -> str:
    txt = re.sub(r"<(?:script|style|nav|header|footer|math)[^>]*>.*?</(?:script|style|nav|header|footer|math)>", " ", raw_html, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html_lib.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _title_token_overlap(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9]{2,}", (a or "").lower()))
    tb = set(re.findall(r"[a-z0-9]{2,}", (b or "").lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _resolve_arxiv_id(paper: dict[str, Any]) -> str:
    direct = str(paper.get("arxiv_id") or "").strip()
    if direct:
        return direct
    for field in (paper.get("url"), paper.get("pdf_url"), paper.get("doi")):
        m = re.search(r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5})", str(field or ""), re.I)
        if m:
            return m.group(1)
        m2 = re.search(r"10\.48550/arxiv\.([0-9]{4}\.[0-9]{4,5})", str(field or ""), re.I)
        if m2:
            return m2.group(1)
    title = str(paper.get("title") or "").strip()
    if not title:
        return ""
    clean_q = re.sub(r"[^A-Za-z0-9\s-]+", " ", title)
    clean_q = " ".join(clean_q.split()[:12])
    if len(clean_q) < 12:
        return ""
    try:
        cands = search_arxiv(f'ti:"{clean_q}"', max_results=3)
    except Exception:
        return ""
    for c in cands:
        if not isinstance(c, dict) or c.get("error"):
            continue
        if _title_token_overlap(title, str(c.get("title") or "")) >= 0.78:
            m = re.search(r"([0-9]{4}\.[0-9]{4,5})", str(c.get("arxiv_id") or c.get("url") or ""))
            if m:
                return m.group(1)
    return ""


def _extract_sections_from_plain_text(full_text: str) -> dict[str, Any]:
    """Extract structural outline, section prose samples, figure/table captions, and figure refs from plain text."""
    text = re.sub(r"\r\n?", "\n", full_text or "")
    lines = [ln.strip() for ln in text.splitlines()]
    sec_re = re.compile(
        r"^(?:(?:\d+(?:\.\d+)?|[IVX]+)\.?\s+)?"
        r"(Abstract|Introduction|Related\s+Work|Background|Preliminaries|Problem\s+(?:Formulation|Statement|Setup)|"
        r"Method(?:ology|s)?|Approach|Framework|Algorithm|Architecture|Formulation|"
        r"Experiments?|Experimental\s+(?:Setup|Results|Evaluation)|Evaluation|Results?|Ablation(?:\s+Studies?)?|"
        r"Discussion|Limitations?|Conclusion(?:s)?(?:\s+and\s+Future\s+Work)?|References)\b.*$",
        re.I,
    )
    sections: list[tuple[str, str]] = []
    cur_head = "Preamble"
    cur_buf: list[str] = []
    for ln in lines:
        if 3 <= len(ln) <= 90 and sec_re.match(ln):
            if cur_buf:
                sections.append((cur_head, " ".join(cur_buf)))
            cur_head = ln
            cur_buf = []
        elif ln:
            cur_buf.append(ln)
    if cur_buf:
        sections.append((cur_head, " ".join(cur_buf)))

    outline = [
        {"heading": h, "words": len(b.split())}
        for h, b in sections
        if h.lower() != "preamble" and "references" not in h.lower()
    ][:18]

    def _pick_section(keywords: tuple[str, ...], limit: int) -> str:
        chunks = []
        for h, b in sections:
            hl = h.lower()
            if any(k in hl for k in keywords) and "references" not in hl:
                chunks.append(f"[{h}] {b}")
        return "\n".join(chunks).strip()[:limit]

    flat = re.sub(r"\s+", " ", text)
    fig_caps = [
        m.group(0).strip()[:360]
        for m in re.finditer(r"(?:Figure|Fig\.)\s*\d+\s*[:.]\s*[^.]{20,340}\.", flat)
    ]
    dedup_figs: list[str] = []
    seen_f: set[str] = set()
    for fc in fig_caps:
        key = re.sub(r"\s+", " ", fc[:24]).lower()
        if key not in seen_f:
            seen_f.add(key)
            dedup_figs.append(fc)
        if len(dedup_figs) >= 8:
            break

    tab_caps = [
        m.group(0).strip()[:280]
        for m in re.finditer(r"Table\s*\d+\s*[:.]\s*[^.]{15,260}\.", flat)
    ][:6]

    fig_refs = [
        m.group(0).strip()[:260]
        for m in re.finditer(r"[^.?!]{0,120}\b(?:Figure|Fig\.)\s*\d+[^.?!]{10,160}[.?!]", flat)
    ][:8]

    return {
        "section_outline": outline,
        "intro_excerpt": _pick_section(("introduction",), 2400) or flat[:2000],
        "method_excerpt": _pick_section(("method", "approach", "framework", "formulation", "problem", "algorithm"), 2000),
        "experiments_excerpt": _pick_section(("experiment", "evaluation", "result", "ablation"), 2000),
        "limitations_conclusion_excerpt": _pick_section(("limitation", "discussion", "conclusion"), 1200),
        "figures_and_captions": dedup_figs,
        "tables_and_captions": tab_caps,
        "figure_in_text_refs": fig_refs,
    }


def _fetch_arxiv_html_style_sample(arxiv_id: str, timeout_sec: int = 18) -> dict[str, Any] | None:
    """Fetch arXiv HTML (or ar5iv fallback) and extract rich full-paper style, structure, and figure captions."""
    urls = (
        f"https://arxiv.org/html/{arxiv_id}",
        f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}",
    )
    raw_html = ""
    source_url = ""
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "research-engine-exemplar/2.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                body = resp.read(2_500_000).decode("utf-8", errors="ignore")
                if "<article" in body.lower() or "ltx_document" in body.lower() or "<section" in body.lower():
                    raw_html = body
                    source_url = u
                    break
        except Exception:
            continue
    if not raw_html:
        return None

    fig_caps: list[str] = []
    tab_caps: list[str] = []
    for cap_m in re.finditer(r"<figcaption[^>]*>(.*?)</figcaption>", raw_html, re.S | re.I):
        c_txt = _clean_html_text(cap_m.group(1))
        if not c_txt or len(c_txt) < 25:
            continue
        if re.match(r"^(?:Table|Tab\.)\s*\d+", c_txt, re.I):
            if len(tab_caps) < 6:
                tab_caps.append(c_txt[:300])
        elif re.match(r"^(?:Figure|Fig\.)\s*\d+", c_txt, re.I) or len(c_txt) >= 50:
            if len(fig_caps) < 8:
                fig_caps.append(c_txt[:380])

    sec_blocks = re.findall(
        r"<(h[23])[^>]*>(.*?)</\1>(.*?)(?=<h[23][^>]*>|</article>|$)",
        raw_html,
        re.S | re.I,
    )
    outline: list[dict[str, Any]] = []
    sec_texts: list[tuple[str, str]] = []
    for _, h_raw, body_raw in sec_blocks:
        heading = _clean_html_text(h_raw)[:100]
        body_txt = _clean_html_text(body_raw)
        if not heading or "references" in heading.lower() or "acknowledg" in heading.lower():
            continue
        outline.append({"heading": heading, "words": len(body_txt.split())})
        sec_texts.append((heading, body_txt))

    if not sec_texts:
        parsed = _extract_sections_from_plain_text(_clean_html_text(raw_html))
    else:
        def _pick(keys: tuple[str, ...], lim: int) -> str:
            parts = [f"[{h}] {b}" for h, b in sec_texts if any(k in h.lower() for k in keys)]
            return "\n".join(parts)[:lim]

        all_prose = " ".join(b for _, b in sec_texts)
        fig_refs = [
            m.group(0).strip()[:260]
            for m in re.finditer(r"[^.?!]{0,120}\b(?:Figure|Fig\.)\s*\d+[^.?!]{10,160}[.?!]", all_prose)
        ][:8]
        parsed = {
            "section_outline": outline[:18],
            "intro_excerpt": _pick(("introduction",), 2400) or (sec_texts[0][1][:2000] if sec_texts else ""),
            "method_excerpt": _pick(("method", "approach", "framework", "formulation", "problem", "algorithm", "model"), 2000),
            "experiments_excerpt": _pick(("experiment", "evaluation", "result", "ablation", "benchmark"), 2000),
            "limitations_conclusion_excerpt": _pick(("limitation", "discussion", "conclusion"), 1200),
            "figures_and_captions": fig_caps,
            "tables_and_captions": tab_caps,
            "figure_in_text_refs": fig_refs,
        }
    parsed["fulltext_source"] = source_url
    return parsed


def _fetch_pdf_style_sample(pdf_url: str, timeout_sec: int = 20) -> dict[str, Any] | None:
    """Download an OA/arXiv PDF (<=15MB) and extract text using pypdfium2 in the figs venv."""
    if not pdf_url or not PYPDFIUM_PYTHON.is_file():
        return None
    try:
        req = urllib.request.Request(pdf_url, headers={"User-Agent": "research-engine-exemplar/2.0"})
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            data = resp.read(15_000_000)
            if not data.startswith(b"%PDF") and "pdf" not in ctype:
                return None
    except Exception:
        return None

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(data)
        tmp_pdf = Path(tf.name)
    try:
        code = (
            "import sys, pypdfium2 as pdfium\n"
            "doc = pdfium.PdfDocument(sys.argv[1])\n"
            "out = []\n"
            "for i in range(min(len(doc), 16)):\n"
            "    tp = doc[i].get_textpage()\n"
            "    out.append(tp.get_text_range())\n"
            "print('\\n'.join(out))\n"
        )
        p = subprocess.run(
            [str(PYPDFIUM_PYTHON), "-c", code, str(tmp_pdf)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if p.returncode != 0 or len((p.stdout or "").strip()) < 600:
            return None
        parsed = _extract_sections_from_plain_text(p.stdout)
        parsed["fulltext_source"] = pdf_url
        return parsed
    except Exception:
        return None
    finally:
        tmp_pdf.unlink(missing_ok=True)


def _search_crossref_exemplars(query: str, *, rows: int = 25, timeout_sec: int = 15) -> list[dict[str, Any]]:
    """Fallback peer-reviewed exemplar search via Crossref polite pool (resilient when OpenAlex returns 429)."""
    params = {
        "query": query,
        "rows": str(min(50, max(5, rows))),
        "sort": "is-referenced-by-count",
        "order": "desc",
        "mailto": "wangqiaozhi@roboparty.com",
    }
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "research-engine-exemplar/2.0 (mailto:wangqiaozhi@roboparty.com)"}
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return []
    items = (data.get("message") or {}).get("items") or []
    out: list[dict[str, Any]] = []
    for it in items:
        titles = it.get("title") or []
        title = str(titles[0] if titles else "").strip()
        venues = it.get("container-title") or []
        venue = str(venues[0] if venues else "").strip()
        if not title or not venue or venue.lower() == "arxiv":
            continue
        issued = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
        year = issued[0] if issued else None
        raw_abs = str(it.get("abstract") or "")
        clean_abs = re.sub(r"<[^>]+>", " ", raw_abs)
        clean_abs = re.sub(r"\s+", " ", html_lib.unescape(clean_abs)).strip()
        pdf_url = ""
        for lnk in it.get("link") or []:
            if isinstance(lnk, dict) and "pdf" in str(lnk.get("content-type") or "").lower():
                pdf_url = str(lnk.get("URL") or "").strip()
                break
        out.append(
            {
                "source": "crossref",
                "title": title,
                "venue": venue,
                "year": year,
                "cited_by_count": int(it.get("is-referenced-by-count") or 0),
                "doi": str(it.get("DOI") or ""),
                "url": str(it.get("URL") or ""),
                "pdf_url": pdf_url,
                "arxiv_id": "",
                "abstract": clean_abs[:1000],
            }
        )
    return out


def _search_arxiv_published_exemplars(
    domain_query: str,
    target_venue: str = "",
    *,
    max_results: int = 25,
    timeout_sec: int = 18,
) -> list[dict[str, Any]]:
    """Query arXiv API for papers accepted at target/top venues (via arxiv:comment or journal_ref), giving direct arxiv_id for full-text HTML/PDF."""
    terms = [t for t in re.findall(r"[A-Za-z0-9-]+", domain_query or "") if len(t) >= 3][:5]
    if not terms:
        return []
    domain_clause = " AND ".join(f"all:{t}" for t in terms[:3])
    venue_tokens = [t for t in re.findall(r"[A-Za-z0-9-]+", target_venue or "") if len(t) >= 2]
    venue_list = venue_tokens[:2] + [v for v in ("CoRL", "RSS", "ICRA", "ICML", "NeurIPS", "ICLR", "CVPR", "IROS") if v.lower() not in {x.lower() for x in venue_tokens}]
    co_clause = " OR ".join(f"co:{v}" for v in venue_list[:6])
    queries = [
        f"({domain_clause}) AND ({co_clause})",
        domain_clause,
    ]
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    venue_rx = re.compile(
        r"\b(ICML|NeurIPS|NIPS|ICLR|CoRL|RSS|ICRA|IROS|T-RO|TRO|IJRR|CVPR|ICCV|ECCV|SIGGRAPH|AAAI|JMLR|RA-L|RAL)\b",
        re.I,
    )
    for q in queries:
        url = (
            "http://export.arxiv.org/api/query?"
            + urllib.parse.urlencode(
                {
                    "search_query": q,
                    "start": "0",
                    "max_results": str(max_results),
                    "sortBy": "relevance",
                    "sortOrder": "descending",
                }
            )
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "research-engine-exemplar/2.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                xml_data = resp.read().decode("utf-8", errors="ignore")
            root = ET.fromstring(xml_data)
        except Exception:
            continue
        for entry in root.findall("a:entry", ns):
            eid = (entry.findtext("a:id", "", ns) or "").strip()
            m_id = re.search(r"([0-9]{4}\.[0-9]{4,5})", eid)
            if not m_id:
                continue
            ax_id = m_id.group(1)
            if ax_id in seen_ids:
                continue
            title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
            comment = re.sub(r"\s+", " ", (entry.findtext("x:comment", "", ns) or "")).strip()
            jref = re.sub(r"\s+", " ", (entry.findtext("x:journal_ref", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()
            pub = (entry.findtext("a:published", "", ns) or "")[:4]
            m_v = venue_rx.search(f"{jref} {comment}")
            venue = jref or (f"{m_v.group(1)} ({comment[:40]})" if m_v else "")
            if not venue and len(out) >= 10:
                continue
            seen_ids.add(ax_id)
            out.append(
                {
                    "source": "arxiv_venue",
                    "title": title,
                    "venue": venue or "arXiv (preprint)",
                    "is_peer_reviewed_venue": bool(venue),
                    "year": int(pub) if pub.isdigit() else None,
                    "cited_by_count": 100 if venue else 10,
                    "arxiv_id": ax_id,
                    "url": f"https://arxiv.org/abs/{ax_id}",
                    "pdf_url": f"https://arxiv.org/pdf/{ax_id}.pdf",
                    "abstract": summary[:1000],
                }
            )
        if sum(1 for x in out if x.get("is_peer_reviewed_venue")) >= 12:
            break
    # Prefer papers with explicit peer-reviewed conference/journal acceptance comments
    out.sort(key=lambda x: (bool(x.get("is_peer_reviewed_venue")), int(x.get("year") or 0)), reverse=True)
    return out


def collect_exemplar_fulltexts(
    exemplars: list[dict[str, Any]],
    target_venue: str = "",
    *,
    target_count: int = 5,
    max_candidates: int = 14,
) -> list[dict[str, Any]]:
    """Fetch full-paper style samples (structure, prose, figure/table conventions) for top 3-5 published exemplars."""
    if not exemplars:
        return []
    tv_low = (target_venue or "").strip().lower()
    tv_tokens = [t for t in re.findall(r"[a-z0-9]+", tv_low) if len(t) >= 2]

    def _rank_key(e: dict[str, Any]) -> tuple[int, int, int]:
        v_low = str(e.get("venue") or "").lower()
        venue_hit = 1 if (tv_tokens and any(tok in v_low for tok in tv_tokens)) else 0
        has_direct_oa = 1 if (e.get("arxiv_id") or e.get("pdf_url")) else 0
        return (venue_hit, has_direct_oa, int(e.get("cited_by_count") or 0))

    ranked = sorted(exemplars, key=_rank_key, reverse=True)[:max_candidates]

    def _fetch_one(e: dict[str, Any]) -> dict[str, Any] | None:
        ax_id = _resolve_arxiv_id(e)
        sample = _fetch_arxiv_html_style_sample(ax_id) if ax_id else None
        if sample is None:
            pdf_u = str(e.get("pdf_url") or "").strip()
            if not pdf_u and ax_id:
                pdf_u = f"https://arxiv.org/pdf/{ax_id}.pdf"
            if pdf_u:
                sample = _fetch_pdf_style_sample(pdf_u)
        if not sample:
            return None
        return {
            "title": e.get("title"),
            "venue": e.get("venue"),
            "year": e.get("year"),
            "cited_by_count": e.get("cited_by_count"),
            "arxiv_id": ax_id,
            "abstract": str(e.get("abstract") or "")[:900],
            **sample,
        }

    collected: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        for res in pool.map(_fetch_one, ranked):
            if res is not None:
                collected.append(res)
                if len(collected) >= target_count:
                    break
    return collected


def distill_domain_exemplar_style(
    domain_query: str,
    target_venue: str,
    output_dir: Path,
    *,
    model_spec: str = "antigravity:gemini-4-neon",
    offline_only: bool = False,
) -> dict[str, Any]:
    """Adaptively collect peer-reviewed published exemplars + full-text samples of top 3-5 exemplars, then distill a comprehensive style guide."""
    model_spec = assert_writing_model_allowed(model_spec, role_label="style_distiller")
    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    exemplars: list[dict[str, Any]] = []
    fulltext_samples: list[dict[str, Any]] = []
    if not offline_only:
        q_list = [
            {"facet": "venue_domain", "label_zh": "目标会议同方向标杆", "query": f"{domain_query} {target_venue}".strip()},
            {"facet": "domain_classic", "label_zh": "同方向高引已发表标杆", "query": domain_query},
        ]
        seen_t: set[str] = set()
        for q_obj in q_list:
            for pg in (1, 2, 3):
                batch = search_openalex_papers(q_obj["query"], max_results=30, page=pg, sort="cited_by_count:desc")
                valid = [
                    p for p in batch
                    if isinstance(p, dict) and not p.get("error") and p.get("title")
                    and p.get("venue") and p.get("venue") != "arXiv"
                ]
                if not valid:
                    break
                added = 0
                for p in valid:
                    k = re.sub(r"[^a-z0-9]+", "", p["title"].lower())
                    if k and k not in seen_t:
                        seen_t.add(k)
                        exemplars.append(p)
                        added += 1
                if added / max(1, len(valid)) < 0.2 or len(exemplars) >= 40:
                    break
            if len(exemplars) >= 40:
                break
        exemplars.sort(key=lambda x: int(x.get("cited_by_count") or 0), reverse=True)
        # Resilient fallback when OpenAlex returns HTTP 429 or <10 hits: Crossref polite pool + arXiv venue-accepted papers
        if len(exemplars) < 10:
            for extra_src in (
                _search_arxiv_published_exemplars(domain_query, target_venue, max_results=25),
                _search_crossref_exemplars(f"{domain_query} {target_venue}".strip(), rows=25),
            ):
                for p in extra_src:
                    k = re.sub(r"[^a-z0-9]+", "", str(p.get("title") or "").lower())
                    if k and k not in seen_t:
                        seen_t.add(k)
                        exemplars.append(p)
            exemplars.sort(
                key=lambda x: (bool(x.get("arxiv_id")), int(x.get("cited_by_count") or 0)),
                reverse=True,
            )
        fulltext_samples = collect_exemplar_fulltexts(exemplars, target_venue, target_count=5, max_candidates=14)
    (out / "domain_exemplars_raw.json").write_text(json.dumps(exemplars, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "domain_exemplars_fulltext.json").write_text(
        json.dumps(fulltext_samples, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    style_md = ""
    if not offline_only and (fulltext_samples or exemplars):
        compact_ex = [
            {
                "title": e.get("title"),
                "venue": e.get("venue"),
                "year": e.get("year"),
                "cited": e.get("cited_by_count"),
                "abstract": str(e.get("abstract") or "")[:320],
            }
            for e in exemplars[:20]
        ]
        prompt = (
            f"你是一位顶会/顶刊论文写作、叙事与科学可视化分析专家。请基于下方从同方向/目标会议饱和检索到的 {len(exemplars)} 篇已发表标杆样本"
            f"（以及其中 **{len(fulltext_samples)} 篇高引范文的全文抽样：含完整章节大纲、引言/方法/实验/局限原文段落与全部图表图注**），"
            "深度提炼一份可直接指导写作与作图的「同方向/目标会议范文全方位写作与作图风格指南（domain_exemplar_style）」。\n"
            "必须逐项具体覆盖以下 5 大维度（全部结合范文真实做法，禁止空泛口号）：\n"
            "1. **全文结构与章节篇幅分配**：各节层级、篇幅占比、Abstract → Intro → Related Work → Method → Experiments → Limitations 的起承转合；\n"
            "2. **全文叙述风格与写作风格**：引言如何抛矛盾与立命题、段落内部因果推进节奏、物理/数理直觉如何自然过渡到符号与公式、实验结果段如何围绕科学问题写 insight 而不复读表格、局限与结论的克制语气（严禁抽成死板 AI 套话句式）；\n"
            "3. **画图方式与视觉叙事规范**：图 1（方法总览/对比概念图）怎么构图、核心实验图常用哪种图表形态（如帕累托曲线、带误差带折线、分组柱状、热力图、多帧定性滚动条等）、子图 `(a)(b)(c)` 如何排布、图注怎么写（首句点结论还是讲结构+关键指标）、正文如何借图讲机理；\n"
            "4. **制表方式与消融组织**：主表与消融表如何拆分、误差棒/显著性/最优加粗规范、外部基线归属写法；\n"
            "5. **该方向/目标会议审稿人防线与必做对照维度**：审稿人最容易挑刺的 3–5 个点及范文如何提前堵口。\n"
            "请用纯中文清晰输出 Markdown，并在文首列出本次全文抽样的范文清单（标题+会议+年份）。\n\n"
            f"方向：{domain_query}\n目标会议/期刊：{target_venue or '同方向主流顶会/顶刊'}\n\n"
            f"## A. 精选 {len(fulltext_samples)} 篇高引已发表范文全文抽样（章节、正文与图表图注）\n"
            f"{json.dumps(fulltext_samples, ensure_ascii=False, indent=2)[:28000]}\n\n"
            f"## B. 更广同方向已发表文献池（共 {len(exemplars)} 篇，节选前 {len(compact_ex)} 篇元数据）\n"
            f"{json.dumps(compact_ex, ensure_ascii=False, indent=2)[:8000]}"
        )
        backend, provider, model = parse_model_spec(model_spec, "paseo", "antigravity")
        try:
            res = run_thinker(prompt, backend=backend, provider=provider, model=model, cwd=str(out), timeout_sec=240)
            style_md = res.raw_output.strip()
        except Exception:
            style_md = ""

    if not style_md:
        titles = "\n".join(f"- {e.get('title')} ({e.get('venue')}, {e.get('year')})" for e in (fulltext_samples or exemplars)[:5] if e.get("title"))
        style_md = (
            f"# 同方向标杆范文全方位写作与作图风格清单（{domain_query} / {target_venue or '目标会议'}）\n\n"
            "## 参考已发表标杆\n"
            f"{titles or '- （离线模式：请放入 3-5 篇同方向标杆论文全文或 PDF）'}\n\n"
            "## 结构、叙述、画图与审稿防线清单\n"
            "1. **全文结构与叙述节奏**：具体物理/系统矛盾切入 → 核心机制与数学建模 → 围绕科学问题展开实验分析（不复读表格）→ 客观局限收口。\n"
            "2. **画图与视觉叙事**：图 1 一眼看清旧方法失效点与新机制切入点；核心实验图用克制学术配色、清晰子图 `(a)(b)(c)` 与自洽图注。\n"
            "3. **制表与审稿防线**：不同列语义独立分表、同口径强外部基线 + 单因素消融 + 诚实边界披露。\n"
        )

    path = out / "domain_exemplar_style.md"
    path.write_text(style_md, encoding="utf-8")
    return {
        "exemplar_style_md": str(path),
        "exemplar_count": len(exemplars),
        "fulltext_exemplar_count": len(fulltext_samples),
        "fulltext_exemplars_json": str(out / "domain_exemplars_fulltext.json"),
    }


def verify_draft_against_frozen(
    draft_text: str,
    tables_frozen: dict[str, Any],
    *,
    check_academic_form: bool = False,
) -> dict[str, Any]:
    """Deterministic 0-token audit: check frozen numbers presence, AI-slop words, limitations, and optional academic-paper form."""
    low = (draft_text or "").lower()
    issues: list[str] = []

    # 1. Check banned AI slop words (inflection-aware)
    slop_hits = [label for label, pat in BANNED_AI_SLOP_PATTERNS if re.search(pat, low)]
    if slop_hits:
        issues.append(f"检测到高频 AI 浮夸词（违反个人克制风格）：{', '.join(slop_hits)}")

    # 2. Check target metric and baseline score appear accurately (supports both single-track and multi-track bundles)
    def _check_num(field_label: str, val: Any, desc_zh: str) -> None:
        if val is None:
            return
        fval = float(val)
        candidates = {f"{fval:.1f}", f"{fval:.2f}", f"{fval:.3f}", f"{fval:.4f}", f"{fval:g}"}
        found = any(tok in draft_text for tok in candidates)
        checked_numbers.append({"field": field_label, "expected": fval, "found_in_draft": found})
        if not found:
            issues.append(f"{desc_zh} ({field_label}={fval}) 未在稿件中出现，请核查是否遗漏或漂移。")

    checked_numbers: list[dict[str, Any]] = []
    if tables_frozen.get("schema") == "frozen-evidence-multitrack/v1" and tables_frozen.get("tracks"):
        for tr in tables_frozen["tracks"]:
            tid = tr.get("track_id") or f"track{tr.get('track_index', '')}"
            t_arm = tr.get("target_arm") or {}
            t_base = tr.get("baseline") or {}
            _check_num(f"{tid}:primary_metric", t_arm.get("primary_metric"), f"赛道「{tr.get('title') or tid}」核心指标")
            _check_num(f"{tid}:baseline_score", t_base.get("score"), f"赛道「{tr.get('title') or tid}」基线指标")
            t_mb = t_arm.get("multi_benchmark_eval") or {}
            if t_mb.get("enabled"):
                for bid, binfo in (t_mb.get("per_benchmark") or {}).items():
                    _check_num(f"{tid}:benchmark:{bid}", binfo.get("value"), f"赛道「{tr.get('title') or tid}」测试集 {binfo.get('name_zh') or bid}")
    else:
        tarm = tables_frozen.get("target_arm") or {}
        base = tables_frozen.get("baseline") or {}
        _check_num("target_primary_metric", tarm.get("primary_metric"), "冻结核心指标")
        _check_num("baseline_score", base.get("score"), "冻结基线指标")
        mb_eval = tarm.get("multi_benchmark_eval") or {}
        if mb_eval.get("enabled"):
            for bid, binfo in (mb_eval.get("per_benchmark") or {}).items():
                _check_num(f"benchmark:{bid}", binfo.get("value"), f"冻结测试集指标 {binfo.get('name_zh') or bid}")

    # 3. Check limitations / negative results disclosure
    has_limits = any(k in low for k in ("limitation", "negative result", "failure", "boundary", "局限", "失败"))
    if not has_limits:
        issues.append("稿件缺少局限性或失败边界讨论（Limitations / Boundary），易被审稿人质疑过度包装。")

    # 4. Anti-lab-report academic paper form audit
    form_issues = audit_academic_paper_form(draft_text) if check_academic_form else []
    issues.extend(form_issues)

    return {
        "passed": len(issues) == 0,
        "issue_count": len(issues),
        "issues": issues,
        "slop_hits": slop_hits,
        "form_issues": form_issues,
        "checked_numbers": checked_numbers,
    }


def _build_reviewers_list() -> list[tuple[str, str, str]]:
    return [
        ("技术与理论硬伤审稿人（GPT-6.2 Astra）", "codex:gpt-6.2-astra", "主攻数学严谨性、假设过强、基线公平性、统计显著性与实验充分度"),
        ("叙事逻辑与论文体裁审稿人（Claude Opus 5.5）", "antigravity:claude-opus-5-5", "主攻是否像真正顶会论文（严查实验报告味、流水账、代码标识符泄漏、合并上下表、AI 盘点腔、论证断层）"),
        ("领域定位与文献审稿人（Gemini 4 Neon）", "antigravity:gemini-4-neon", "主攻问题格局与科学意义、社区相关性、Related Work 深度与漏引、最新工作对比充分度"),
    ]


def run_prewrite_evidence_gate(
    bdir: Path,
    tables_frozen: dict[str, Any],
    code_diff: str,
    neg_results: str,
    out: Path,
    *,
    target_venue: str = "",
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Hard Pre-Write Evidence & Significance Gate: prevent premature writing and small incremental papers."""
    det_blocks: list[str] = []
    ver_path = bdir / "verification_report.json"
    if ver_path.is_file():
        try:
            ver_doc = json.loads(ver_path.read_text(encoding="utf-8"))
            if str(ver_doc.get("verdict") or "").upper() == "BLOCK":
                det_blocks.append("外环独立验证（tri_verifier）结论为 BLOCK，存在未解决的硬伤，禁止进入写稿阶段")
        except Exception:
            pass
    if int(tables_frozen.get("total_arms_attempted") or 0) < 2:
        det_blocks.append("有效消融/对比方案数不足 2 组，严禁基于单次跑通结果过早写论文")

    if offline_demo or det_blocks:
        passed = len(det_blocks) == 0
        report = {
            "passed": passed,
            "verdict": "GO_WRITE" if passed else "MORE_EXPERIMENTS",
            "deterministic_blocks": det_blocks,
            "reviews": [],
        }
        (out / "prewrite_gate_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    reviews: list[dict[str, Any]] = []
    for r_role, r_spec, r_focus in _build_reviewers_list():
        rb, rp, rm = parse_model_spec(r_spec, "paseo", "antigravity")
        prompt = (
            f"你现在担任顶会 Area Chair 与严苛写前门禁审稿人（{r_role}，{r_focus}）。\n"
            "现在**尚未开始写论文**。请你仅凭以下冻结实验证据包，严格把关三件事：\n"
            "1. **主实验是否直接运行在真实公开官方测评上（防闭门造车）？**若该领域已有公认公开基准，却使用自造“某某风格”合成测试集或轻量化玩具环境且无充分不可替代理由，**必须打回（`MORE_EXPERIMENTS` 或 `REORGANIZE_IDEA`）**。\n"
            "2. **实验证据是否真的过硬、值得现在动笔写论文？**（多种子显著性、强外部基线同口径正面对比、关键消融齐全、无隐藏反证/口径漂移/作弊）。\n"
            "3. **问题格局与科学意义是否足够大？**（是不是小修小补或孤立 trick？已有实验现象是否应当**重组织成一个更有意义的科学命题**再做一轮实验？）。\n"
            "原则：宁可打回继续做扎实，绝不放行半成品、闭门造车自嗨测评或小水文开写！\n\n"
            f"目标发表定位：{target_venue or '常规顶会/顶刊完整论文（ICML/NeurIPS/ICLR/CoRL/ICRA/T-RO）'}\n"
            f"## 冻结证据表（完整结构化摘要）\n{format_frozen_tables_for_prompt(tables_frozen, max_chars=28000)}\n\n"
            f"## 真实代码改动摘要\n```diff\n{code_diff[:8000]}\n```\n\n"
            f"## 失败路线与边界记录\n{neg_results[:6000]}\n\n"
            '严格返回 JSON：{"verdict": "GO_WRITE|MORE_EXPERIMENTS|REORGANIZE_IDEA", '
            '"significance_score": 1, "evidence_score": 1, '
            '"plain_summary_zh": "3句话纯中文大白话结论", '
            '"blocking_gaps": ["必须先补齐的实验或证据硬伤1", ...], '
            '"reorganization_suggestion": "若当前命题偏小或可跨线合并，给出基于实验结果重组织成大问题的具体建议；否则留空"}'
        )
        try:
            rr = run_thinker(prompt, backend=rb, provider=rp, model=rm, cwd=str(out), timeout_sec=180)
            parsed = rr.parsed_json or {}
            reviews.append({
                "role": r_role,
                "model": r_spec,
                "verdict": str(parsed.get("verdict") or "MORE_EXPERIMENTS").upper(),
                "significance_score": parsed.get("significance_score"),
                "evidence_score": parsed.get("evidence_score"),
                "plain_summary_zh": str(parsed.get("plain_summary_zh") or rr.raw_output[:400]),
                "blocking_gaps": list(parsed.get("blocking_gaps") or []),
                "reorganization_suggestion": str(parsed.get("reorganization_suggestion") or "").strip(),
            })
        except Exception as exc:
            reviews.append({
                "role": r_role,
                "model": r_spec,
                "verdict": "ERROR",
                "plain_summary_zh": str(exc),
                "blocking_gaps": [],
                "reorganization_suggestion": "",
            })

    valid_revs = [r for r in reviews if r["verdict"] != "ERROR"]
    n_valid = len(valid_revs)
    go_votes = sum(1 for r in valid_revs if r["verdict"] == "GO_WRITE")
    reorg_votes = sum(1 for r in valid_revs if r["verdict"] == "REORGANIZE_IDEA")
    more_votes = sum(1 for r in valid_revs if r["verdict"] == "MORE_EXPERIMENTS")
    # Majority-with-hard-guard rule: >=2/3 GO_WRITE (min 2 valid votes) and 0 deterministic blockers passes.
    # Non-blocking reviewer improvement suggestions (`blocking_gaps` when verdict==GO_WRITE) are forwarded
    # as writing/limitations reminders instead of acting as a hidden single-item veto.
    passed = (
        (not det_blocks)
        and n_valid >= 2
        and (go_votes * 3) >= (n_valid * 2)
        and reorg_votes < 2
    )
    if passed:
        overall = "GO_WRITE"
    elif reorg_votes >= more_votes and reorg_votes > 0:
        overall = "REORGANIZE_IDEA"
    else:
        overall = "MORE_EXPERIMENTS"

    report = {
        "passed": passed,
        "verdict": overall,
        "go_votes": go_votes,
        "valid_reviewers": n_valid,
        "deterministic_blocks": det_blocks,
        "reviews": reviews,
    }
    (out / "prewrite_gate_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_lines = [
        f"# 开写前证据与问题格局门禁报告（{tables_frozen.get('title', '')}）",
        "",
        f"- **门禁结论**：{'✅ 放行开写论文' if passed else '⛔ 拦截写稿（' + overall + '，退回实验/立项重组织阶段）'}",
        "",
    ]
    for rv in reviews:
        md_lines.append(f"## {rv['role']}（`{rv['model']}`）— `{rv['verdict']}`（格局 {rv.get('significance_score')}/10 · 证据 {rv.get('evidence_score')}/10）")
        md_lines.append(rv["plain_summary_zh"])
        for g in rv.get("blocking_gaps") or []:
            md_lines.append(f"- 阻塞缺口：{g}")
        if rv.get("reorganization_suggestion"):
            md_lines.append(f"- 命题重组织建议：{rv['reorganization_suggestion']}")
        md_lines.append("")
    (out / "prewrite_gate_zh.md").write_text("\n".join(md_lines), encoding="utf-8")
    return report


def assert_paper_not_frozen(
    campaign_id: str,
    *,
    campaigns_root: Path = Path("/home/drover/embodied/docs/research_campaigns"),
    db_path: Path = Path("/opt/drover/research_engine/state.sqlite3"),
) -> None:
    """Hard code-level lock preventing paper writing when FREEZE_PAPER or terminated/demoted lifecycle is active."""
    cid = (campaign_id or "").strip()
    if not cid:
        return
    cdir = Path(campaigns_root) / cid
    freeze_p = cdir / "paper_freeze.json"
    if freeze_p.is_file():
        try:
            fz = json.loads(freeze_p.read_text(encoding="utf-8"))
            if fz.get("frozen", True):
                reason = str(fz.get("reason_zh") or "已由三模型审查冻结写稿")
                raise RuntimeError(
                    f"PAPER_FROZEN: 课题 `{cid}` 当前处于论文冻结锁状态（{freeze_p}），严禁启动写稿/生成 paper_out！原因：{reason}。"
                    "请先补齐证据并通过 prewrite_gate / 解除冻结锁后再写稿。"
                )
        except RuntimeError:
            raise
        except Exception:
            pass
    try:
        from .lifecycle import LifecycleStore
        lc = LifecycleStore(db_path=db_path)
        rec = lc.get(cid)
        if rec:
            st = str(rec.get("state") or "").upper()
            if st in ("TERMINATED_FALSIFIED", "DEMOTED_INFRA"):
                raise RuntimeError(
                    f"PAPER_BLOCKED_LIFECYCLE: 课题 `{cid}` 生命周期已为 `{st}`，禁止进入论文写稿流水线。"
                )
    except RuntimeError:
        raise
    except Exception:
        pass


def run_paper_pipeline(
    verified_bundle_dir: Path,
    output_dir: Path,
    *,
    domain_query: str,
    target_venue: str = "",
    venue_profile: str = "standard",
    personal_style_path: Path = DEFAULT_PERSONAL_STYLE_PATH,
    radar_report_path: Path | None = None,
    writer_model: str = "antigravity:gemini-4-neon",
    polisher_model: str = "antigravity:gemini-4-neon",
    language: str = "zh",
    compile_pdf: bool = True,
    publish_feishu: bool = True,
    publish_github: bool = True,
    github_repo_name: str = "",
    campaign_id: str = "",
    feishu_folder_token: str = "",
    notify_feishu_im: bool = False,
    run_reviewers: bool = True,
    max_review_rounds: int = 3,
    skip_prewrite_gate: bool = False,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Execute gated Clean-Room writing (normal full paper by default; RSS letter only when explicitly requested), multi-round adversarial review-revision loop, and publish ONLY after passing."""
    writer_model = assert_writing_model_allowed(writer_model, role_label="writer")
    polisher_model = assert_writing_model_allowed(polisher_model, role_label="polisher")
    eff_cid = (campaign_id or "").strip()
    if not eff_cid:
        # Infer campaign_id from verified_bundle_dir / output_dir under docs/research_campaigns/<cid>/...
        for probe_p in (verified_bundle_dir.resolve(), output_dir.resolve()):
            parts = probe_p.parts
            if "research_campaigns" in parts:
                idx_rc = parts.index("research_campaigns")
                if idx_rc + 1 < len(parts) and not parts[idx_rc + 1].startswith("_"):
                    eff_cid = parts[idx_rc + 1]
                    break
    if eff_cid and not offline_demo:
        assert_paper_not_frozen(eff_cid)
    lang = (language or "zh").strip().lower()
    if lang not in ("zh", "en", "both"):
        lang = "zh"
    profile = (venue_profile or "standard").strip().lower()
    if profile not in ("standard", "rss_letter"):
        profile = "standard"
    active_form_rules = ACADEMIC_PAPER_FORM_RULES + ("\n" + RSS_LETTER_ONLY_RULES if profile == "rss_letter" else "")
    bdir = verified_bundle_dir.resolve()
    tables_path = bdir / "tables_frozen.json"
    if not tables_path.is_file():
        raise FileNotFoundError(f"Missing tables_frozen.json in {bdir}; run outer verification first.")

    tables_frozen = json.loads(tables_path.read_text(encoding="utf-8"))
    code_diff = (bdir / "code_diff.patch").read_text(encoding="utf-8") if (bdir / "code_diff.patch").is_file() else ""
    neg_results = (bdir / "negative_results.md").read_text(encoding="utf-8") if (bdir / "negative_results.md").is_file() else ""
    radar_text = radar_report_path.read_text(encoding="utf-8") if (radar_report_path and radar_report_path.is_file()) else ""
    verified_refs_ctx = ""
    if radar_report_path and radar_report_path.is_file():
        corpus_p = radar_report_path.parent / "corpus_full.json"
        if corpus_p.is_file():
            try:
                all_c = json.loads(corpus_p.read_text(encoding="utf-8"))
                top_c = sorted(all_c, key=lambda x: (int(x.get("cited_by_count") or 0), int(x.get("year") or 0)), reverse=True)[:45]
                verified_refs_ctx = json.dumps(
                    [
                        {
                            "title": p.get("title"),
                            "authors": (p.get("authors") or [])[:4],
                            "venue": p.get("venue"),
                            "year": p.get("year"),
                            "cited": p.get("cited_by_count", 0),
                            "doi": p.get("doi") or p.get("url") or "",
                        }
                        for p in top_c
                    ],
                    ensure_ascii=False,
                )
            except Exception:
                verified_refs_ctx = ""

    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    # Step 0: Hard Pre-Write Evidence & Significance Gate (blocks premature writing or small incremental ideas)
    prewrite_gate: dict[str, Any] = {"passed": True, "verdict": "SKIPPED"}
    if not skip_prewrite_gate:
        prewrite_gate = run_prewrite_evidence_gate(
            bdir,
            tables_frozen,
            code_diff,
            neg_results,
            out,
            target_venue=target_venue,
            offline_demo=offline_demo,
        )
        if not prewrite_gate.get("passed"):
            return {
                "status": "blocked_prewrite",
                "published": False,
                "output_dir": str(out),
                "venue_profile": profile,
                "prewrite_gate": prewrite_gate,
                "prewrite_gate_zh": str(out / "prewrite_gate_zh.md"),
            }

    # Step 1: Load fixed personal published style + distill dynamic domain exemplar style
    personal_style = load_personal_published_style(personal_style_path)
    ex_info = distill_domain_exemplar_style(
        domain_query,
        target_venue,
        out,
        model_spec=writer_model,
        offline_only=offline_demo,
    )
    domain_style = Path(ex_info["exemplar_style_md"]).read_text(encoding="utf-8")

    # Step 2: Generate 1-page Storyline Blueprint + Clean-Room Manuscript (Chinese first by default!)
    blueprint_path = out / "storyline_blueprint.md"
    draft_path = out / ("paper_clean_draft_zh.md" if lang in ("zh", "both") else "paper_clean_draft_en.md")
    polished_zh_path = out / "paper_polished_zh.md"
    polished_en_path = out / "paper_polished_en.md"
    polished_path = out / "paper_polished.md"

    tarm = tables_frozen["target_arm"]
    base = tables_frozen["baseline"]

    if offline_demo:
        blueprint_md = (
            f"# 论文故事线蓝图（{tables_frozen['title']}）\n\n"
            f"- **优先语种**：{'中文初稿优先' if lang in ('zh', 'both') else '英文稿'}（`lang={lang}`）\n"
            f"- **目标会议**：{target_venue or '待定'}\n"
            f"- **核心痛点**：基线（{base['arm_name']}={base['score']}）在 {tables_frozen['dataset_task']} 上存在瓶颈。\n"
            f"- **核心机制**：{tarm['single_change']}（{tarm['hypothesis']}）。\n"
            f"- **冻结实证**：主指标从 {base['score']} 改善至 {tarm['primary_metric']}（{tarm['delta_vs_baseline']}），累计探索 {tables_frozen['total_arms_attempted']} 条路线。\n"
            f"- **双源风格锚定**：个人正式已发表风格（`personal_published_style.md`）+ 同方向标杆清单（`domain_exemplar_style.md`）。\n"
        )
        blueprint_path.write_text(blueprint_md, encoding="utf-8")

        ext_table_md = ""
        if tables_frozen.get("schema") == "frozen-evidence-multitrack/v1" and tables_frozen.get("tracks"):
            mt_lines = ["\n### 多赛道综合实验对比", "| 赛道 | 基线方法 | 验证候选方案 | 各测试集细分指标 |", "|---|---|---|---|"]
            for tr in tables_frozen["tracks"]:
                t_arm = tr.get("target_arm") or {}
                t_base = tr.get("baseline") or {}
                t_mb = (t_arm.get("multi_benchmark_eval") or {}).get("per_benchmark") or {}
                mb_str = ", ".join(f"{v.get('name_zh') or k}={float(v['value']):.2f}" for k, v in t_mb.items() if v.get("value") is not None) or "-"
                mt_lines.append(
                    f"| {tr.get('title') or tr.get('track_id')} | {t_base.get('arm_name', 'base')} ({t_base.get('score')}) | "
                    f"{t_arm.get('arm_name')} ({t_arm.get('primary_metric')}) | {mb_str} |"
                )
            ext_table_md = "\n".join(mt_lines) + "\n"
        else:
            ext_m = tables_frozen.get("external_comparison_matrix") or {}
            if ext_m.get("enabled") and ext_m.get("benchmarks"):
                bcols = ext_m["benchmarks"]
                hdr = "| 方法 | 来源口径 | " + " | ".join(b["name_zh"] for b in bcols) + " |"
                sep = "|---|---|" + "|".join("---" for _ in bcols) + "|"
                trows = [hdr, sep]
                for r in ext_m.get("rows") or []:
                    vals = []
                    for b in bcols:
                        v = (r.get("scores") or {}).get(b["id"])
                        vals.append(f"{float(v):.2f}" if v is not None else "-")
                    trows.append(f"| {r['name']} | {r.get('source_label_zh', r.get('source_type', ''))} | " + " | ".join(vals) + " |")
                ext_table_md = "\n### 多测试集与外部基线对照表\n" + "\n".join(trows) + "\n"

        if lang in ("zh", "both"):
            draft_md = (
                f"# {tables_frozen['title']}\n\n"
                "## 摘要\n"
                f"针对 {tables_frozen['dataset_task']} 任务，现有基线方法 {base['arm_name']} 在主指标 {tables_frozen['primary_metric_name']} 上取得 {base['score']}。"
                f"受限于基线建模中的结构性约束，在不引入过高复杂度的前提下实现稳定性能提升仍具挑战。"
                f"本文提出一种结构化改进机制：{tarm['single_change']}。"
                f"在冻结评测协议下的数值实验表明，本文方案将主指标提升至 {tarm['primary_metric']}（{tarm['delta_vs_baseline']}）。\n\n"
                "## 问题建模与方法\n"
                f"本文严格保持冻结评测口径（{tables_frozen['eval_protocol']}）不变，结合经验证的代码改动构造 {tarm['single_change']}，并对历史失败轨迹的失稳机理进行了系统约束。\n\n"
                "## 实验结果与局限性\n"
                f"在累计探索的 {tables_frozen['total_arms_attempted']} 条候选路线中，本文方案相较基线（{base['score']}）达到 {tarm['primary_metric']}。"
                f"{ext_table_md}"
                "本文的适用边界与失败案例（局限性）均已在冻结证据包中如实披露。\n"
            )
            draft_path.write_text(draft_md, encoding="utf-8")
            polished_zh_path.write_text(draft_md, encoding="utf-8")
            polished_path.write_text(draft_md, encoding="utf-8")
        else:
            draft_md = (
                f"# {tables_frozen['title']}\n\n"
                "## Abstract\n"
                f"In {tables_frozen['dataset_task']}, existing baseline {base['arm_name']} achieves {base['score']} on {tables_frozen['primary_metric_name']}. "
                f"However, due to structural constraints in the baseline formulation, achieving reliable improvement without added complexity remains a challenging problem. "
                f"In this paper, we formulate a structured modification: {tarm['single_change']}. "
                f"Numerical results show that the proposed design achieves {tarm['primary_metric']} ({tarm['delta_vs_baseline']}) across the frozen evaluation protocol.\n\n"
                "## Method\n"
                f"We first preserve the frozen evaluation protocol ({tables_frozen['eval_protocol']}), then introduce {tarm['single_change']} grounded in the verified code diff, "
                "and finally validate stability against prior failed trajectories.\n\n"
                "## Experiments & Limitations\n"
                f"Compared against baseline ({base['score']}), the verified candidate reaches {tarm['primary_metric']} out of {tables_frozen['total_arms_attempted']} total explored arms. "
                f"{ext_table_md}"
                "Limitations and negative results are explicitly documented in the frozen evidence bundle.\n"
            )
            draft_path.write_text(draft_md, encoding="utf-8")
            polished_en_path.write_text(draft_md, encoding="utf-8")
            polished_path.write_text(draft_md, encoding="utf-8")
    else:
        # Step 2A: Gemini Clean-Room Reconstruction (NO GPT in writing/polishing)
        w_backend, w_provider, w_model = parse_model_spec(writer_model, "paseo", "antigravity")
        p_backend, p_provider, p_model = parse_model_spec(polisher_model, "paseo", "antigravity")

        if lang in ("zh", "both"):
            target_lang_instruction = (
                "请先输出一份完整的、达到顶会/顶刊水准的**正式中文学术论文初稿**（便于作者先审阅把关，后续确认后再出英文投稿版）：\n"
                "- 包含：中文学术标题（下可附一行斜体英文参考标题）、紧凑的 280–550 汉字 `## 摘要`、`**关键词**`、故事线流畅的 `## I. 引言`、按技术流派分组评述的完整 `## II. 相关工作` 散文、严谨数学化的 `## III. 问题建模与方法`（规范 LaTeX 公式 `$...$`/`$$...$$`）、围绕科学问题而非 E1/E2 编号组织的 `## IV. 实验设置与结果分析`、自然克制的 `## V. 讨论与局限性`、`## VI. 结论` 以及规范 `## 参考文献`；\n"
                "- 图表设计与图注写法必须借鉴【同方向标杆范文全方位风格指南】中的画图方式与视觉叙事规范；\n"
                "- 专业术语首次出现时在括号中附国际通用英文术语（如“静力凝聚（Static Condensation）”），行文符合高水平中文学术期刊与顶会风格，杜绝翻译腔与实验报告腔。"
            )
            polish_lang_instruction = (
                "请同时对照【顶会论文体裁铁律】、【作者正式已发表个人风格】、【同方向标杆范文全方位写作与作图风格指南】和【冻结数据表】深度润色下方**中文学术论文初稿**：\n"
                "1. 彻底清除任何实验报告/工程文档/审稿补丁痕迹：删掉内部工程头（Target Track/目标投稿定位/开源后端插件/Stage-X/Scope Statement）、删掉 `(E1)/(E2)` 编号标题、删掉正文里泄漏的 `.py`/kernel/CLI 参数名、把 `表 X 核心结论：1. 2. 3.` 和零碎括号道歉改写为自然自信的学术分析段落；\n"
                "2. 全文叙述节奏、章节过渡、画图/图注风格与实验分析写法必须同时贴合【作者已发表风格】与【同方向高引范文风格指南】；\n"
                "3. 把中文摘要压紧到 280–550 汉字，确保相关工作是有学术深度的分流派评述散文而非干瘪表格；\n"
                "4. 删除任何浮夸空话与翻译腔，**铁律**：严禁改动任何来自冻结数据表的数字、分母口径或真实实验事实，保留客观的局限性段落。"
            )
        else:
            target_lang_instruction = (
                "请输出一份完整的、可直接投稿水平的英文学术论文（包含 Title、紧凑的 150-230 词 Abstract、故事线流畅的 Introduction、按技术流派分组评述的完整 Related Work 散文、严谨数学化的 Problem Formulation & Method、围绕科学问题而非 E1/E2 编号组织的 Experiments 与深度机理分析、自然流畅的 Discussion & Limitations、Conclusion 以及规范 References），全文写作风格与图表/图注设计严格对齐双源风格锚点。"
            )
            polish_lang_instruction = (
                "请同时对照【顶会论文体裁铁律】、【作者正式已发表个人风格】、【同方向标杆范文全方位写作与作图风格指南】和【冻结数据表】深度润色下方英文论文初稿：\n"
                "1. 彻底清除任何实验报告/工程文档/审稿补丁痕迹：删掉内部工程头（Target Track/Stage-X/Scope Statement）、删掉 `(E1)/(E2)` 编号标题、删掉正文里泄漏的 `.py`/kernel/CLI 参数名、把 `Key takeaways: 1. 2. 3.` 和零碎括号道歉改写为自然自信的学术分析段落；\n"
                "2. 全文叙述节奏、章节过渡、画图/图注风格与实验分析写法必须同时贴合【作者已发表风格】与【同方向高引范文风格指南】；\n"
                "3. 把 Abstract 压紧到 150–230 词，确保 Related Work 是有学术深度的分流派评述散文而非干瘪表格；\n"
                "4. 删除任何 AI 浮夸套话，**铁律**：严禁改动任何来自冻结数据表的数字、分母口径或真实实验事实，保留客观的 Limitations 段落。"
            )

        write_prompt = (
            "你现在执行「Evidence-Bound Clean-Room 顶会/顶刊论文重构」。\n"
            "最高原则：你写的是一篇**可以直接投稿给 IEEE/RSS/CoRL/ICML/SIGGRAPH 或顶级中文期刊水准的正式学术论文**，绝对不是实验报告、技术周报、或审稿回复备忘录！\n"
            "硬要求：\n"
            "1. 必须同时融合【作者正式已发表个人风格】和【同方向标杆范文全方位写作与作图风格指南】（结构、叙述风格、画图/图注方式、制表与实验分析写法全维度对齐）；\n"
            "2. 所有数字必须严格来自【冻结数据表】，严禁编造或改写任何数字；\n"
            "3. 必须参考【真实代码 diff】与【失败/边界记录】，保证机理与代码一致，但正文必须用**数学建模与算法语言**表达，严禁泄漏代码文件名、kernel 函数名或命令行参数；\n"
            "4. 严禁使用 AI 浮夸套话（delve/tapestry/groundbreaking/seamlessly/unprecedented/pivotal/underscores 或“革命性/前所未有/完美解决”）。\n\n"
            f"{active_form_rules}\n"
            f"## 1. 作者正式已发表个人风格（固定锚点）\n{personal_style}\n\n"
            f"## 2. 同方向标杆范文全方位写作与作图风格指南（动态全文抽样锚点）\n{domain_style}\n\n"
            f"## 3. 冻结数据表 (tables_frozen.json)\n{format_frozen_tables_for_prompt(tables_frozen, max_chars=28000)}\n\n"
            f"## 4. 真实代码改动 (code_diff.patch)\n```diff\n{code_diff[:8000]}\n```\n\n"
            f"## 5. 失败路线与边界 (negative_results.md)\n{neg_results[:6000]}\n\n"
            + (f"## 6. 领域全面调研上下文\n{radar_text[:3000]}\n\n" if radar_text else "")
            + (f"## 7. 已核验可引用文献池（仅允许引用真实存在文献，禁止编造）\n{verified_refs_ctx[:6000]}\n\n" if verified_refs_ctx else "")
            + target_lang_instruction
        )
        w_res = run_thinker(write_prompt, backend=w_backend, provider=w_provider, model=w_model, cwd=str(out), timeout_sec=360)
        draft_md = w_res.raw_output.strip()
        draft_path.write_text(draft_md, encoding="utf-8")

        # Step 2B: Dual-Style Polishing & De-Reportify Pass (BOTH personal_style + domain_style injected!)
        polish_prompt = (
            "你现在担任顶会/顶刊论文深度润色与「去实验报告味（De-Reportify）」总编。\n"
            f"{polish_lang_instruction}\n\n"
            f"{active_form_rules}\n"
            f"## 1. 作者正式已发表个人风格（固定锚点）\n{personal_style}\n\n"
            f"## 2. 同方向标杆范文全方位写作与作图风格指南（动态全文抽样锚点）\n{domain_style}\n\n"
            f"## 3. 冻结数据表\n{format_frozen_tables_for_prompt(tables_frozen, max_chars=24000)}\n\n"
            f"## 4. 待润色初稿\n{draft_md}"
        )
        p_res = run_thinker(polish_prompt, backend=p_backend, provider=p_provider, model=p_model, cwd=str(out), timeout_sec=360)
        polished_md = p_res.raw_output.strip() or draft_md
        if lang in ("zh", "both"):
            polished_zh_path.write_text(polished_md, encoding="utf-8")
        else:
            polished_en_path.write_text(polished_md, encoding="utf-8")
        polished_path.write_text(polished_md, encoding="utf-8")

        # Optional Step 2C: When lang == "both", also produce matching English manuscript aligned to BOTH styles
        if lang == "both":
            en_prompt = (
                "请将以下已去实验报告味定稿的中文学术论文，忠实重构为可直接投稿顶会/顶刊的正式英文学术论文。\n"
                "硬要求：严格保留全部冻结实验数字、公式、引用编号与局限性；同时贴合【作者正式已发表英文风格】与【同方向高引范文写作/图注风格】；禁用 AI 浮夸词；Abstract 控制在 150–230 英文词。\n\n"
                f"## 作者正式已发表个人风格\n{personal_style[:3500]}\n\n"
                f"## 同方向标杆范文写作与作图风格指南\n{domain_style[:5000]}\n\n"
                f"## 中文定稿\n{polished_md}"
            )
            en_res = run_thinker(en_prompt, backend=p_backend, provider=p_provider, model=p_model, cwd=str(out), timeout_sec=360)
            if (en_res.raw_output or "").strip():
                polished_en_path.write_text(en_res.raw_output.strip(), encoding="utf-8")

        blueprint_path.write_text(
            f"# 论文故事线蓝图（{tables_frozen['title']}）\n\n已按顶会论文体裁、双源风格与冻结证据完成{'中文初稿优先' if lang in ('zh', 'both') else '英文稿'}重构与去实验报告味润色，请审阅 `{polished_zh_path.name if lang in ('zh', 'both') else polished_en_path.name}`。\n",
            encoding="utf-8",
        )

    # Step 3 & 4: Multi-Round Deterministic Lock + Four-Model Adversarial Review <-> Revision Loop
    reviewers = _build_reviewers_list()
    rounds_cap = max(1, int(max_review_rounds or 1))
    all_rounds: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    lock_report: dict[str, Any] = {"passed": True, "issue_count": 0, "issues": []}
    review_passed = False
    rejected_for_experiments = False

    for r_idx in range(1, rounds_cap + 1):
        final_text = polished_path.read_text(encoding="utf-8")
        lock_report = verify_draft_against_frozen(final_text, tables_frozen, check_academic_form=(not offline_demo))
        (out / "integrity_lock_report.json").write_text(json.dumps(lock_report, ensure_ascii=False, indent=2), encoding="utf-8")

        reviews = []
        if run_reviewers and not offline_demo:
            for r_role, r_spec, r_focus in reviewers:
                rb, rp, rm = parse_model_spec(r_spec, "paseo", "antigravity")
                self_note = "（注意：该模型曾参与写作/润色，意见仅作辅助参考，主裁决以外部独立模型为准）" if r_spec.lower() in (writer_model.lower(), polisher_model.lower()) else ""
                r_prompt = (
                    f"你现在担任严苛的顶会匿名审稿人（第 {r_idx} 轮对抗审稿，{r_role}，{r_focus}）。\n"
                    "严禁客套，只指出具体可核验的实质缺陷与改稿动作；若存在实验/方法根本硬伤必须果断判 `REJECT_REDO` 打回重做实验。\n\n"
                    f"## 冻结实验数据参考\n{format_frozen_tables_for_prompt(tables_frozen, max_chars=24000)}\n\n"
                    f"## 待审论文\n{final_text[:48000]}\n\n"
                    '严格返回 JSON：{"verdict": "ACCEPT_READY|MAJOR_REVISION|REJECT_REDO", '
                    '"plain_summary_zh": "3句话纯中文大白话审稿结论", '
                    '"fatal_flaws": ["具体致命伤1", ...], "actionable_edits": ["具体改稿指令1", ...]}'
                )
                try:
                    rr = run_thinker(r_prompt, backend=rb, provider=rp, model=rm, cwd=str(out), timeout_sec=180)
                    parsed = rr.parsed_json or {}
                    reviews.append(
                        {
                            "role": r_role + self_note,
                            "model": r_spec,
                            "verdict": str(parsed.get("verdict") or "MAJOR_REVISION").upper(),
                            "plain_summary_zh": str(parsed.get("plain_summary_zh") or rr.raw_output[:400]),
                            "fatal_flaws": list(parsed.get("fatal_flaws") or []),
                            "actionable_edits": list(parsed.get("actionable_edits") or []),
                        }
                    )
                except Exception as exc:
                    reviews.append({"role": r_role, "model": r_spec, "verdict": "ERROR", "plain_summary_zh": str(exc), "fatal_flaws": [], "actionable_edits": []})

        valid_revs = [rv for rv in reviews if rv["verdict"] != "ERROR"]
        has_reject = any(rv["verdict"] == "REJECT_REDO" for rv in valid_revs)
        all_accept = (not run_reviewers or offline_demo) or (
            bool(valid_revs)
            and all(rv["verdict"] == "ACCEPT_READY" and not rv.get("fatal_flaws") for rv in valid_revs)
        )
        all_rounds.append({
            "round": r_idx,
            "lock_passed": bool(lock_report.get("passed")),
            "lock_issues": list(lock_report.get("issues") or []),
            "reviews": reviews,
        })

        if has_reject:
            rejected_for_experiments = True
            break
        if lock_report.get("passed") and all_accept:
            review_passed = True
            break
        if offline_demo or r_idx >= rounds_cap:
            break

        # Targeted revision pass addressing lock issues + all reviewers' fatal_flaws & actionable_edits (NO GPT, keeps BOTH styles!)
        p_backend, p_provider, p_model = parse_model_spec(polisher_model, "paseo", "antigravity")
        feedback_lines = []
        for iss in lock_report.get("issues") or []:
            feedback_lines.append(f"- [确定性锁] {iss}")
        for rv in valid_revs:
            for fl in rv.get("fatal_flaws") or []:
                feedback_lines.append(f"- [{rv['role']} 致命伤] {fl}")
            for ed in rv.get("actionable_edits") or []:
                feedback_lines.append(f"- [{rv['role']} 改稿指令] {ed}")
        revise_prompt = (
            f"你现在执行第 {r_idx} 轮独立对抗审稿后的逐条精修（Rebuttal & Revision）。\n"
            "硬铁律：严禁编造或篡改任何冻结数据表中的数字；必须逐条彻底解决以下全部拦截项与审稿意见；保持【作者已发表风格】与【同方向高引范文写作/作图风格】并遵守所有体裁规则。\n\n"
            f"{active_form_rules}\n"
            f"## 作者正式已发表个人风格\n{personal_style[:3000]}\n\n"
            f"## 同方向标杆范文写作与作图风格指南\n{domain_style[:4500]}\n\n"
            f"## 冻结数据表\n{format_frozen_tables_for_prompt(tables_frozen, max_chars=24000)}\n\n"
            "## 本轮审稿与确定性锁问题清单\n" + "\n".join(feedback_lines) + "\n\n"
            f"## 当前稿件\n{final_text}"
        )
        rev_res = run_thinker(revise_prompt, backend=p_backend, provider=p_provider, model=p_model, cwd=str(out), timeout_sec=360)
        revised_md = (rev_res.raw_output or "").strip()
        if revised_md:
            (out / f"paper_rev_r{r_idx}.md").write_text(revised_md, encoding="utf-8")
            if lang in ("zh", "both"):
                polished_zh_path.write_text(revised_md, encoding="utf-8")
            else:
                polished_en_path.write_text(revised_md, encoding="utf-8")
            polished_path.write_text(revised_md, encoding="utf-8")

    (out / "review_rounds.json").write_text(json.dumps(all_rounds, ensure_ascii=False, indent=2), encoding="utf-8")

    rev_lines = [
        f"# 独立对抗审稿汇总（{tables_frozen['title']} · 共 {len(all_rounds)} 轮）",
        "",
        f"- **最终放行判定**：{'✅ 全部通过，准予发布' if review_passed else ('⛔ REJECT_REDO 打回实验阶段' if rejected_for_experiments else '⏸ 未在规定轮次内全票通过，暂缓发布')}",
        f"- **数字与风格确定性校验**：{'✅ 通过' if lock_report['passed'] else '❌ 发现 ' + str(lock_report['issue_count']) + ' 项问题'}",
        f"- **三模型审查阵容**：`Gemini 4 Neon` + `GPT-6.2 Astra` + `Claude Opus 5.5`（已标注写作参与方以防自审偏差）。",
        "",
    ]
    if lock_report["issues"]:
        rev_lines.append("## 确定性锁拦截项")
        for iss in lock_report["issues"]:
            rev_lines.append(f"- ❌ {iss}")
        rev_lines.append("")
    if reviews:
        rev_lines.append(f"## 最终轮（第 {len(all_rounds)} 轮）各独立审稿人意见")
        for rv in reviews:
            rev_lines.append(f"### {rv['role']}（`{rv['model']}`）— {rv['verdict']}")
            rev_lines.append(rv["plain_summary_zh"])
            for fl in rv["fatal_flaws"]:
                rev_lines.append(f"- 硬伤：{fl}")
            for ed in rv["actionable_edits"]:
                rev_lines.append(f"- 改稿：{ed}")
            rev_lines.append("")
    rev_path = out / "review_summary_zh.md"
    rev_path.write_text("\n".join(rev_lines), encoding="utf-8")

    # Hard Gate: NEVER publish or notify Feishu unless all independent reviewers passed & lock passed!
    if not offline_demo and not review_passed:
        status_code = "rejected_back_to_experiments" if rejected_for_experiments else "review_not_passed"
        return {
            "status": status_code,
            "published": False,
            "output_dir": str(out),
            "venue_profile": profile,
            "language": lang,
            "review_rounds_run": len(all_rounds),
            "prewrite_gate": prewrite_gate,
            "integrity_lock": lock_report,
            "review_summary_zh": str(rev_path),
            "reviews_count": len(reviews),
        }

    # Step 5: Compile Publication-Grade Academic PDF & Publish directly to Feishu (ONLY after passing all gates!)
    primary_md_path = polished_zh_path if (lang in ("zh", "both") and polished_zh_path.is_file()) else polished_path
    pdf_info: dict[str, Any] = {}
    feishu_info: dict[str, Any] = {}
    github_info: dict[str, Any] = {}
    cid = campaign_id.strip() or str(tables_frozen.get("campaign_id") or "").strip()
    pdf_layout = "two" if profile == "rss_letter" else "single"
    if not offline_demo:
        if publish_feishu:
            try:
                feishu_info = publish_document_to_feishu(
                    primary_md_path,
                    title=str(tables_frozen.get("title") or "").strip(),
                    campaign_id=cid,
                    folder_token=feishu_folder_token,
                    compile_pdf=compile_pdf,
                    import_docx=True,
                    layout=pdf_layout,
                    notify_im=notify_feishu_im,
                )
                if feishu_info.get("pdf_path"):
                    pdf_info = {
                        "pdf_path": feishu_info["pdf_path"],
                        "page_count": feishu_info.get("pdf_pages", 0),
                        "size_bytes": feishu_info.get("pdf_size_bytes", 0),
                    }
            except Exception as exc:
                feishu_info = {"ok": False, "error": str(exc)}
                if compile_pdf and not pdf_info:
                    try:
                        pdf_info = compile_markdown_to_pdf(primary_md_path, layout=pdf_layout)
                    except Exception as pdf_exc:
                        pdf_info = {"ok": False, "error": str(pdf_exc)}
        elif compile_pdf:
            try:
                pdf_info = compile_markdown_to_pdf(primary_md_path, layout=pdf_layout)
            except Exception as pdf_exc:
                pdf_info = {"ok": False, "error": str(pdf_exc)}

        if publish_github and cid:
            try:
                github_info = publish_paper_repo(
                    cid,
                    paper_dir=out,
                    title=str(tables_frozen.get("title") or "").strip(),
                    repo_name=github_repo_name,
                    private=True,
                    sync_monorepo_index=True,
                )
            except Exception as gh_exc:
                github_info = {"ok": False, "error": str(gh_exc)}

    return {
        "status": "passed_and_published",
        "published": bool(publish_feishu and not offline_demo),
        "output_dir": str(out),
        "venue_profile": profile,
        "language": lang,
        "review_rounds_run": len(all_rounds),
        "prewrite_gate": prewrite_gate,
        "personal_style_used": str(personal_style_path),
        "domain_exemplar_style": ex_info["exemplar_style_md"],
        "storyline_blueprint": str(blueprint_path),
        "paper_polished": str(polished_path),
        "paper_polished_zh": str(polished_zh_path) if polished_zh_path.is_file() else "",
        "paper_polished_en": str(polished_en_path) if polished_en_path.is_file() else "",
        "paper_pdf": str(pdf_info.get("pdf_path") or ""),
        "pdf_compile": pdf_info,
        "feishu_publish": feishu_info,
        "github_publish": github_info,
        "integrity_lock": lock_report,
        "review_summary_zh": str(rev_path),
        "reviews_count": len(reviews),
    }
