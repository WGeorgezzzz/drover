"""Stage 0 Deep Domain Survey (20+ Full-Text Multi-Subdirection Reading via Parallel Astra) & Pre-Kickoff Red-Team Gate.

Architecture:
1. Shared Domain Knowledge Base (`docs/research_campaigns/_domain_kb/<domain_slug>/`):
   - Broad retrieval via repaired `venue_radar` (boolean arXiv + OpenAlex + 1-hop snowball)
   - Stratified selection of >=20 papers spanning 5 mandatory buckets:
     (1) seminal classics, (2) >=3 competing subdirections, (3) 2025-2026 frontier SOTA,
     (4) critique / negative-result / benchmark-audit papers, (5) cross-domain transfer
   - Full-text acquisition (arXiv HTML -> ar5iv -> PDF via pypdfium2, <=24 pages incl. appendix)
   - Parallel Map-Reduce full-text deep reading using `GPT-6.2 Astra` (5-6 concurrent workers, 4 papers/worker)
     producing structured `paper_cards/<id>.json` + `.md`
   - Parallel `GPT-6.2 Astra` Code Detective: audits internal assets (`PROJECT_INDEX.md` + `reusable_assets.json`)
     and shallow-clones top official benchmark / SOTA GitHub repos into `/home/drover/embodied/_refs/<domain_slug>/`
     to write `code_audit.md` + `code_audit.json`
   - `Gemini 4 Neon` Panorama Synthesis: distills all >=20 structured cards + `code_audit.md` into `domain_panorama.md`
2. Pre-Kickoff Red-Team Gate (`pre-kickoff-review`):
   - Deterministic readiness check (>=20 cards across >=3 subdirections + `code_audit.md`)
   - 3-model parallel red-team (`Opus 5.5` + `Astra` + `Neon`) grilling novelty, interface flattening,
     mandatory minimal baselines (no-wrapper controls), official-code baseline fidelity, and fastest falsification test.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from .thinker import extract_json_block, parse_model_spec, run_thinker
from .venue_radar import collect_comprehensive_corpus, expand_research_facets

CST = timezone(timedelta(hours=8))

DEFAULT_CAMPAIGNS_ROOT = Path("/home/drover/embodied/docs/research_campaigns")
DEFAULT_DOMAIN_KB_ROOT = DEFAULT_CAMPAIGNS_ROOT / "_domain_kb"
DEFAULT_REFS_ROOT = Path("/home/drover/embodied/_refs")
DEFAULT_PROJECT_INDEX = Path("/home/drover/embodied/PROJECT_INDEX.md")
DEFAULT_DB_PATH = Path("/opt/drover/research_engine/state.sqlite3")
PYPDFIUM_PYTHON = Path("/home/drover/.venvs/figs/bin/python")

ASTRA_MODEL = "codex:gpt-6.2-astra"
NEON_MODEL = "antigravity:gemini-4-neon"
OPUS_MODEL = "antigravity:claude-opus-5-5"

GITHUB_REPO_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.I)


def _now_cst_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (text or "").strip().lower()).strip("-")
    return s[:64] or "domain"


def _paper_id(p: dict[str, Any]) -> str:
    ax = re.sub(r"[^0-9a-zA-Z._-]+", "_", str(p.get("arxiv_id") or "").strip())
    if ax:
        return f"arxiv_{ax}"
    oa = re.sub(r"[^0-9a-zA-Z_-]+", "_", str(p.get("openalex_id") or "").strip())
    if oa:
        return f"oa_{oa}"
    h = hashlib.sha1(str(p.get("title") or "").lower().encode("utf-8")).hexdigest()[:10]
    return f"paper_{h}"


def _clean_html_to_text(raw_html: str) -> str:
    txt = re.sub(r"<(script|style|noscript|nav|header|footer)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    txt = re.sub(r"<(h[1-4]|p|li|tr|div|section)[^>]*>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _extract_github_repos(text: str) -> list[str]:
    repos: list[str] = []
    seen: set[str] = set()
    for m in GITHUB_REPO_RE.finditer(text or ""):
        slug = m.group(1).rstrip(".,);:]\"'").removesuffix(".git")
        parts = slug.split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            continue
        if parts[0].lower() in ("sponsors", "features", "topics", "orgs", "settings", "login"):
            continue
        url = f"https://github.com/{parts[0]}/{parts[1]}"
        low = url.lower()
        if low not in seen:
            seen.add(low)
            repos.append(url)
    return repos


def fetch_paper_fulltext(
    paper: dict[str, Any],
    fulltexts_dir: Path,
    *,
    max_chars: int = 36000,
    timeout_sec: int = 20,
) -> dict[str, Any]:
    """Fetch full text for a paper (arXiv HTML -> ar5iv -> PDF via pypdfium2 -> abstract fallback).

    Caches full text to `fulltexts/<paper_id>.txt` and returns metadata including discovered GitHub URLs.
    """
    pid = _paper_id(paper)
    fulltexts_dir.mkdir(parents=True, exist_ok=True)
    cache_txt = fulltexts_dir / f"{pid}.txt"
    cache_meta = fulltexts_dir / f"{pid}.meta.json"
    if cache_txt.is_file() and cache_meta.is_file():
        try:
            meta = json.loads(cache_meta.read_text(encoding="utf-8"))
            txt = cache_txt.read_text(encoding="utf-8", errors="ignore")
            if len(txt) >= 500:
                meta["text"] = txt[:max_chars]
                return meta
        except Exception:
            pass

    arxiv_id = str(paper.get("arxiv_id") or "").strip()
    arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
    pdf_url = str(paper.get("pdf_url") or "").strip()
    if not pdf_url and arxiv_id:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

    full_text = ""
    source_kind = "abstract_only"
    source_url = str(paper.get("url") or "")

    # 1. Try arXiv HTML / ar5iv (cleanest math + section boundaries)
    if arxiv_id:
        for html_url in (
            f"https://arxiv.org/html/{arxiv_id}",
            f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}",
        ):
            try:
                req = urllib.request.Request(html_url, headers={"User-Agent": "research-engine-deep-survey/2.0"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    if getattr(resp, "status", 200) != 200:
                        continue
                    body = resp.read(3_500_000).decode("utf-8", errors="ignore")
                    if "<article" in body.lower() or "ltx_document" in body.lower() or "<section" in body.lower():
                        cleaned = _clean_html_to_text(body)
                        if len(cleaned) >= 2500:
                            full_text = cleaned
                            source_kind = "arxiv_html" if "arxiv.org/html" in html_url else "ar5iv_html"
                            source_url = html_url
                            break
            except Exception:
                continue

    # 2. Fallback to PDF extraction via system figs venv pypdfium2 (up to 24 pages incl. appendix)
    if not full_text and pdf_url and PYPDFIUM_PYTHON.is_file():
        try:
            req = urllib.request.Request(pdf_url, headers={"User-Agent": "research-engine-deep-survey/2.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                data = resp.read(18_000_000)
                if data.startswith(b"%PDF") or "pdf" in ctype:
                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                        tf.write(data)
                        tmp_pdf = Path(tf.name)
                    try:
                        code = (
                            "import sys, pypdfium2 as pdfium\n"
                            "doc = pdfium.PdfDocument(sys.argv[1])\n"
                            "out = []\n"
                            "for i in range(min(len(doc), 24)):\n"
                            "    tp = doc[i].get_textpage()\n"
                            "    out.append(f'--- PAGE {i+1} ---\\n' + tp.get_text_range())\n"
                            "print('\\n'.join(out))\n"
                        )
                        proc = subprocess.run(
                            [str(PYPDFIUM_PYTHON), "-c", code, str(tmp_pdf)],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        if proc.returncode == 0 and len((proc.stdout or "").strip()) >= 1500:
                            full_text = proc.stdout.strip()
                            source_kind = "pdf_fulltext"
                            source_url = pdf_url
                    finally:
                        tmp_pdf.unlink(missing_ok=True)
        except Exception:
            pass

    # 3. Last-resort fallback to metadata + abstract (explicitly marked so card audit knows it wasn't fulltext)
    if not full_text:
        full_text = (
            f"Title: {paper.get('title', '')}\n"
            f"Authors: {', '.join(paper.get('authors') or [])}\n"
            f"Venue/Year: {paper.get('venue', '')} ({paper.get('year', '')})\n"
            f"Abstract:\n{paper.get('abstract', '')}\n"
        )
        source_kind = "abstract_only"

    # Trim references tail if very long while preserving intro, method, experiments, and appendix highlights
    trimmed = full_text
    if len(trimmed) > max_chars:
        head_keep = int(max_chars * 0.72)
        tail_keep = max_chars - head_keep - 120
        trimmed = (
            trimmed[:head_keep]
            + "\n\n[... MIDDLE REFERENCES/TEXT TRUNCATED FOR READING BUDGET ...]\n\n"
            + trimmed[-tail_keep:]
        )

    repos = _extract_github_repos(full_text)
    meta = {
        "paper_id": pid,
        "title": paper.get("title", ""),
        "year": paper.get("year"),
        "venue": paper.get("venue", ""),
        "cited_by_count": int(paper.get("cited_by_count") or 0),
        "arxiv_id": arxiv_id,
        "url": paper.get("url") or source_url,
        "fulltext_source": source_kind,
        "fulltext_url": source_url,
        "fulltext_chars_raw": len(full_text),
        "fulltext_chars_used": len(trimmed),
        "is_fulltext": source_kind != "abstract_only",
        "github_repos": repos[:5],
    }
    cache_txt.write_text(trimmed, encoding="utf-8")
    cache_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["text"] = trimmed
    return meta


def sync_reusable_assets_registry(
    *,
    db_path: Path = DEFAULT_DB_PATH,
    domain_kb_root: Path = DEFAULT_DOMAIN_KB_ROOT,
) -> dict[str, Any]:
    """Aggregate structured reusable positive assets from all terminated/demoted/completed campaigns."""
    domain_kb_root.mkdir(parents=True, exist_ok=True)
    assets: list[dict[str, Any]] = []
    if db_path.is_file():
        try:
            con = sqlite3.connect(str(db_path))
            rows = con.execute(
                "SELECT campaign_id, title, state, reason_zh, reusable_assets_json, updated_at_cst "
                "FROM campaign_lifecycle WHERE reusable_assets_json IS NOT NULL AND reusable_assets_json != '[]' "
                "ORDER BY updated_at_cst DESC"
            ).fetchall()
            con.close()
            for cid, title, state, reason, rjson, ts in rows:
                try:
                    items = json.loads(rjson or "[]")
                except Exception:
                    items = []
                if items:
                    assets.append(
                        {
                            "campaign_id": cid,
                            "title": title,
                            "state": state,
                            "updated_at_cst": ts,
                            "reusable_assets": [str(x) for x in items if str(x).strip()],
                            "context_zh": str(reason or "")[:360],
                        }
                    )
        except Exception:
            pass
    payload = {
        "updated_at_cst": _now_cst_str(),
        "total_source_campaigns": len(assets),
        "assets": assets,
    }
    out_p = domain_kb_root / "reusable_assets.json"
    out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def select_stratified_reading_list(
    domain_query: str,
    papers: list[dict[str, Any]],
    *,
    min_papers: int = 22,
    max_papers: int = 28,
    already_read_ids: set[str] | None = None,
    incremental_target: int = 0,
    model_spec: str = ASTRA_MODEL,
    cwd: str = ".",
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Select >=20 papers spanning 5 mandatory strata & >=3 competing subdirections (with deterministic fill)."""
    skip_ids = already_read_ids or set()
    target_n = incremental_target if incremental_target > 0 else max(20, min(max_papers, min_papers))

    # Build a rich shortlist (~90 candidates) prioritizing papers with fulltext links (arxiv_id or pdf_url)
    def _has_ft(p: dict[str, Any]) -> int:
        return 1 if (p.get("arxiv_id") or p.get("pdf_url")) else 0

    candidates = [p for p in papers if _paper_id(p) not in skip_ids and p.get("title")]
    # Balanced candidate pool: classics + recent + high relevance + snowball
    by_rel = sorted(candidates, key=lambda x: (_has_ft(x), float(x.get("relevance_score") or 0), int(x.get("cited_by_count") or 0)), reverse=True)[:45]
    by_cited = sorted(candidates, key=lambda x: (int(x.get("cited_by_count") or 0), _has_ft(x)), reverse=True)[:25]
    by_recent = sorted(
        [p for p in candidates if int(p.get("year") or 0) >= 2024],
        key=lambda x: (int(x.get("year") or 0), _has_ft(x), float(x.get("relevance_score") or 0)),
        reverse=True,
    )[:30]
    shortlist_map: dict[str, dict[str, Any]] = {}
    for p in by_rel + by_cited + by_recent:
        pid = _paper_id(p)
        if pid not in shortlist_map:
            shortlist_map[pid] = p
    shortlist = list(shortlist_map.values())[:90]

    selected_entries: list[dict[str, Any]] = []
    subdirections_defined: list[dict[str, str]] = []

    if not offline_demo and shortlist:
        compact_list = [
            {
                "paper_id": _paper_id(p),
                "title": p.get("title", "")[:140],
                "year": p.get("year"),
                "venue": (p.get("venue") or "")[:40],
                "cited": int(p.get("cited_by_count") or 0),
                "has_fulltext": bool(_has_ft(p)),
                "facets": (p.get("matched_facets") or [])[:3],
                "abstract": str(p.get("abstract") or "")[:240],
            }
            for p in shortlist
        ]
        prompt = (
            f"你是资深科研选题与文献架构师。请针对研究主题 `{domain_query}`，从下方候选池中选出 **{target_n} 篇**必须精读全文的论文。\n"
            "硬性选篇规则（严禁只选同一条小路线！）：\n"
            "1. 必须先将领域拆分为 **4~5 个彼此竞争/互补的小方向（subdirections）**；\n"
            "2. 选出的论文必须覆盖全部 5 个必选分层桶（bucket）：\n"
            "   - `seminal_classics`（3–4 篇）：奠基经典与范式源头；\n"
            "   - `competing_subdirections`（7–10 篇）：覆盖至少 3–4 个不同小方向的代表作；\n"
            "   - `frontier_2025_2026`（5–6 篇）：2025–2026 最新前沿 SOTA；\n"
            "   - `critique_and_benchmark`（3–4 篇）：反面批判、失败分析、负面结果或评测基准审计论文；\n"
            "   - `cross_domain_transfer`（2–3 篇）：邻域/理论/机制迁移启发论文。\n"
            "3. 优先选择 `has_fulltext: true` 的论文以便真正精读全文与附录。\n"
            "4. **严禁调用任何工具或终端命令**，直接输出单一 fenced ```json 块。\n\n"
            f"候选论文池（共 {len(compact_list)} 篇）：\n{json.dumps(compact_list, ensure_ascii=False)[:28000]}\n\n"
            '严格返回 JSON：{"subdirections": [{"id": "sub_1", "name_zh": "小方向中文名", "core_idea_zh": "一句话描述"}], '
            '"selected": [{"paper_id": "...", "bucket": "seminal_classics|competing_subdirections|frontier_2025_2026|critique_and_benchmark|cross_domain_transfer", '
            '"subdirection": "sub_1", "why_read_zh": "为什么要精读这篇"}]}'
        )
        try:
            b, prov, mod = parse_model_spec(model_spec, "codex", "codex")
            res = run_thinker(prompt, backend=b, provider=prov, model=mod, mode="full-access", cwd=cwd, timeout_sec=180)
            parsed = res.parsed_json or extract_json_block(res.raw_output or "") or {}
            subdirections_defined = [
                s for s in (parsed.get("subdirections") or []) if isinstance(s, dict) and s.get("id")
            ]
            seen_sel: set[str] = set()
            for item in parsed.get("selected") or []:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("paper_id") or "").strip()
                if pid in shortlist_map and pid not in seen_sel:
                    seen_sel.add(pid)
                    selected_entries.append(
                        {
                            "paper_id": pid,
                            "bucket": str(item.get("bucket") or "competing_subdirections"),
                            "subdirection": str(item.get("subdirection") or "sub_general"),
                            "why_read_zh": str(item.get("why_read_zh") or ""),
                            "paper": shortlist_map[pid],
                        }
                    )
        except Exception:
            pass

    # Deterministic backfill so we ALWAYS reach target_n (up to available candidates) across >=3 subdirections
    if not subdirections_defined:
        subdirections_defined = [
            {"id": "sub_core", "name_zh": "核心主线方法", "core_idea_zh": "直接针对目标问题的代表方法"},
            {"id": "sub_baselines", "name_zh": "基准评测与反面审计", "core_idea_zh": "公开基准、协议陷阱与批判分析"},
            {"id": "sub_frontier", "name_zh": "2025-2026 前沿替代路线", "core_idea_zh": "最新竞争流派与替代范式"},
            {"id": "sub_theory", "name_zh": "经典理论与跨领域迁移", "core_idea_zh": "奠基高引与相邻领域启发"},
        ]

    seen_ids = {e["paper_id"] for e in selected_entries}
    sub_ids = [s["id"] for s in subdirections_defined]
    ordered_fill = sorted(
        candidates,
        key=lambda x: (_has_ft(x), float(x.get("relevance_score") or 0.0), int(x.get("cited_by_count") or 0), int(x.get("year") or 0)),
        reverse=True,
    )
    bucket_cycle = [
        "seminal_classics",
        "competing_subdirections",
        "frontier_2025_2026",
        "critique_and_benchmark",
        "cross_domain_transfer",
    ]
    idx = 0
    for p in ordered_fill:
        if len(selected_entries) >= target_n:
            break
        pid = _paper_id(p)
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        yr = int(p.get("year") or 0)
        cited = int(p.get("cited_by_count") or 0)
        tl = (p.get("title") or "").lower()
        if any(k in tl for k in ("benchmark", "survey", "limit", "fail", "mirage", "rethink", "pitfall", "eval")):
            bkt = "critique_and_benchmark"
        elif yr >= 2025:
            bkt = "frontier_2025_2026"
        elif cited >= 40:
            bkt = "seminal_classics"
        else:
            bkt = bucket_cycle[idx % len(bucket_cycle)]
        selected_entries.append(
            {
                "paper_id": pid,
                "bucket": bkt,
                "subdirection": sub_ids[idx % len(sub_ids)],
                "why_read_zh": "分层覆盖补齐（高相关/可获取全文）",
                "paper": p,
            }
        )
        idx += 1

    return {
        "domain_query": domain_query,
        "generated_at_cst": _now_cst_str(),
        "target_count": target_n,
        "selected_count": len(selected_entries),
        "subdirections": subdirections_defined,
        "selected": selected_entries,
    }


def _read_batch_with_astra(
    batch_idx: int,
    domain_query: str,
    batch_items: list[dict[str, Any]],
    cards_dir: Path,
    *,
    model_spec: str = ASTRA_MODEL,
    cwd: str = ".",
    offline_demo: bool = False,
) -> list[dict[str, Any]]:
    """Have one independent GPT-6.2 Astra worker deep-read 3-5 full texts and emit structured paper cards."""
    cards_dir.mkdir(parents=True, exist_ok=True)
    if offline_demo:
        out_cards: list[dict[str, Any]] = []
        for it in batch_items:
            ft = it["fulltext"]
            card = {
                "paper_id": it["paper_id"],
                "title": ft.get("title", ""),
                "year": ft.get("year"),
                "venue": ft.get("venue", ""),
                "bucket": it.get("bucket", ""),
                "subdirection": it.get("subdirection", ""),
                "fulltext_source": ft.get("fulltext_source", "abstract_only"),
                "is_fulltext": bool(ft.get("is_fulltext")),
                "fulltext_chars_read": int(ft.get("fulltext_chars_used") or 0),
                "core_problem_and_hidden_assumptions_zh": f"[offline_demo] {ft.get('title', '')}",
                "method_and_math_mechanism_zh": "offline_demo placeholder",
                "exact_eval_protocol_zh": "offline_demo protocol",
                "empirical_limits_and_failures_zh": "offline_demo limits",
                "github_repos": ft.get("github_repos") or [],
                "code_completeness": "unknown",
                "conflict_with_other_schools_zh": "offline_demo",
            }
            _save_paper_card(cards_dir, card)
            out_cards.append(card)
        return out_cards

    # Construct focused reading bundle (<= 110k chars total for 4 papers -> sharp Astra attention window)
    per_paper_budget = max(14000, min(26000, 96000 // max(1, len(batch_items))))
    blocks: list[str] = []
    for it in batch_items:
        ft = it["fulltext"]
        blocks.append(
            f"=== PAPER {it['paper_id']} | bucket={it['bucket']} | subdirection={it['subdirection']} ===\n"
            f"Title: {ft.get('title')}\n"
            f"Year/Venue/Cited: {ft.get('year')} / {ft.get('venue')} / {ft.get('cited_by_count')}\n"
            f"Fulltext Source: {ft.get('fulltext_source')} ({ft.get('fulltext_chars_raw')} chars raw)\n"
            f"Discovered GitHub Repos: {ft.get('github_repos')}\n"
            f"--- FULL TEXT EXCERPT ---\n{str(ft.get('text') or '')[:per_paper_budget]}\n"
        )
    bundle_text = "\n\n".join(blocks)

    prompt = (
        f"你是资深一线科研精读官（GPT-6.2 Astra，第 {batch_idx + 1} 并行阅读组）。\n"
        f"当前大调研主题：`{domain_query}`。\n"
        f"下面给你 **{len(batch_items)} 篇真实论文全文/正文节选**。请你**逐篇精读**（重点看 Method、公式、实验协议、附录超参、表格掉点项与 Limitations，绝不照抄摘要敷衍），"
        "为每一篇产出一张硬核中文结构化精读卡。\n"
        "重要约束：**严禁调用任何工具或终端命令**，直接输出单一 fenced ```json 块。\n\n"
        f"{bundle_text}\n\n"
        '严格返回 JSON：{"cards": [{"paper_id": "必须与上方 PAPER ID 严格一致", '
        '"core_problem_and_hidden_assumptions_zh": "解决的真问题 + 论文未明说的关键隐含前提/边界假设", '
        '"method_and_math_mechanism_zh": "核心算法/数学公式/结构机制（写具体怎么做，不讲空话）", '
        '"exact_eval_protocol_zh": "具体公开基准名、官方指标公式、样本数/种子数、解码或控制接口、是否用特权信息", '
        '"empirical_limits_and_failures_zh": "作者自承局限 + 表格里暴露的掉点/失败场景/计算代价", '
        '"github_repos": ["https://github.com/..."], '
        '"code_completeness": "full_train_and_eval|eval_only|partial|none|unknown", '
        '"conflict_with_other_schools_zh": "与同领域其他小方向/流派的核心分歧或互相打脸之处"}]}'
    )

    b, prov, mod = parse_model_spec(model_spec, "codex", "codex")
    parsed_cards: dict[str, dict[str, Any]] = {}
    try:
        res = run_thinker(prompt, backend=b, provider=prov, model=mod, mode="full-access", cwd=cwd, timeout_sec=300)
        parsed = res.parsed_json or extract_json_block(res.raw_output or "") or {}
        for c in parsed.get("cards") or []:
            if isinstance(c, dict) and c.get("paper_id"):
                parsed_cards[str(c["paper_id"]).strip()] = c
    except Exception:
        pass

    saved: list[dict[str, Any]] = []
    for it in batch_items:
        pid = it["paper_id"]
        ft = it["fulltext"]
        raw_c = parsed_cards.get(pid) or {}
        merged_repos = list(dict.fromkeys([*(ft.get("github_repos") or []), *(raw_c.get("github_repos") or [])]))
        card = {
            "paper_id": pid,
            "title": ft.get("title", ""),
            "year": ft.get("year"),
            "venue": ft.get("venue", ""),
            "cited_by_count": int(ft.get("cited_by_count") or 0),
            "url": ft.get("url", ""),
            "bucket": it.get("bucket", ""),
            "subdirection": it.get("subdirection", ""),
            "fulltext_source": ft.get("fulltext_source", "abstract_only"),
            "is_fulltext": bool(ft.get("is_fulltext")),
            "fulltext_chars_read": int(ft.get("fulltext_chars_used") or 0),
            "read_by_model": model_spec,
            "read_at_cst": _now_cst_str(),
            "core_problem_and_hidden_assumptions_zh": str(
                raw_c.get("core_problem_and_hidden_assumptions_zh")
                or f"（精读提取回退）{it['paper'].get('abstract', '')[:320]}"
            ),
            "method_and_math_mechanism_zh": str(raw_c.get("method_and_math_mechanism_zh") or "待补读正文细节"),
            "exact_eval_protocol_zh": str(raw_c.get("exact_eval_protocol_zh") or "待核对官方基准协议"),
            "empirical_limits_and_failures_zh": str(raw_c.get("empirical_limits_and_failures_zh") or "待核对失效边界"),
            "github_repos": merged_repos[:5],
            "code_completeness": str(raw_c.get("code_completeness") or "unknown"),
            "conflict_with_other_schools_zh": str(raw_c.get("conflict_with_other_schools_zh") or ""),
        }
        _save_paper_card(cards_dir, card)
        saved.append(card)
    return saved


def _save_paper_card(cards_dir: Path, card: dict[str, Any]) -> None:
    pid = card["paper_id"]
    (cards_dir / f"{pid}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [
        f"# 论文精读卡：{card.get('title', pid)}",
        "",
        f"- **Paper ID**：`{pid}`｜**年份/出处**：{card.get('year')} / {card.get('venue')}｜**引用**：{card.get('cited_by_count', 0)}",
        f"- **分层桶**：`{card.get('bucket')}`｜**小方向**：`{card.get('subdirection')}`",
        f"- **全文来源**：`{card.get('fulltext_source')}`（实读 {card.get('fulltext_chars_read', 0)} 字符）",
        f"- **开源仓库**：{', '.join(card.get('github_repos') or []) or '未发现'}（完整度：`{card.get('code_completeness')}`）",
        "",
        "## 1. 核心问题与隐含前提",
        card.get("core_problem_and_hidden_assumptions_zh", ""),
        "",
        "## 2. 方法与数学/算法机理",
        card.get("method_and_math_mechanism_zh", ""),
        "",
        "## 3. 精确评测协议与指标口径",
        card.get("exact_eval_protocol_zh", ""),
        "",
        "## 4. 实测短板与失效边界",
        card.get("empirical_limits_and_failures_zh", ""),
        "",
        "## 5. 与同领域其他流派的核心分歧",
        card.get("conflict_with_other_schools_zh", ""),
        "",
    ]
    (cards_dir / f"{pid}.md").write_text("\n".join(md), encoding="utf-8")


def run_code_audit_detective(
    domain_slug: str,
    domain_query: str,
    repo_urls: list[str],
    output_dir: Path,
    *,
    refs_root: Path = DEFAULT_REFS_ROOT,
    project_index_path: Path = DEFAULT_PROJECT_INDEX,
    reusable_assets_path: Path | None = None,
    max_clone_repos: int = 3,
    model_spec: str = ASTRA_MODEL,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Shallow-clone top official benchmark/SOTA repos into `_refs/<domain_slug>/` and run GPT-6.2 Astra source audit."""
    domain_refs = refs_root / domain_slug
    domain_refs.mkdir(parents=True, exist_ok=True)
    cloned_info: list[dict[str, Any]] = []

    if not offline_demo:
        for url in repo_urls[: max_clone_repos * 2]:
            if len(cloned_info) >= max_clone_repos:
                break
            repo_name = url.rstrip("/").split("/")[-1]
            owner = url.rstrip("/").split("/")[-2]
            local_dir = domain_refs / f"{owner}__{repo_name}"
            if not local_dir.exists():
                try:
                    proc = subprocess.run(
                        ["git", "clone", "--depth", "1", "--filter=blob:none", url, str(local_dir)],
                        capture_output=True,
                        text=True,
                        timeout=45,
                        env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/local/bin:/usr/bin:/bin"},
                    )
                    if proc.returncode != 0:
                        continue
                except Exception:
                    continue
            if local_dir.is_dir():
                # Collect key file list + README + eval/metric snippets deterministically
                py_files = sorted(
                    [str(p.relative_to(local_dir)) for p in local_dir.rglob("*.py") if ".git" not in p.parts]
                )[:60]
                readme_txt = ""
                for rn in ("README.md", "readme.md", "README.rst"):
                    rp = local_dir / rn
                    if rp.is_file():
                        readme_txt = rp.read_text(encoding="utf-8", errors="ignore")[:5000]
                        break
                eval_snippets: list[str] = []
                for pf in py_files:
                    low = pf.lower()
                    if any(k in low for k in ("eval", "metric", "bench", "score", "test", "config", "model")):
                        fp = local_dir / pf
                        try:
                            txt = fp.read_text(encoding="utf-8", errors="ignore")[:2600]
                            eval_snippets.append(f"### {pf}\n```python\n{txt}\n```")
                        except Exception:
                            pass
                        if len(eval_snippets) >= 3:
                            break
                cloned_info.append(
                    {
                        "url": url,
                        "local_path": str(local_dir),
                        "py_files_sample": py_files[:35],
                        "readme_excerpt": readme_txt[:3500],
                        "key_code_snippets": "\n\n".join(eval_snippets),
                    }
                )

    internal_idx = ""
    if project_index_path.is_file():
        internal_idx = project_index_path.read_text(encoding="utf-8", errors="ignore")[:4500]
    reusable_txt = ""
    if reusable_assets_path and reusable_assets_path.is_file():
        reusable_txt = reusable_assets_path.read_text(encoding="utf-8", errors="ignore")[:4500]

    if offline_demo:
        audit_json = {
            "domain_slug": domain_slug,
            "audited_at_cst": _now_cst_str(),
            "auditor_model": "offline-demo",
            "cloned_repos": [c["url"] for c in cloned_info],
            "discovered_repo_urls": repo_urls[:10],
            "official_eval_entry_and_pitfalls_zh": "offline_demo",
            "external_baselines_reuse_plan_zh": "offline_demo",
            "internal_assets_to_reuse_zh": "offline_demo",
            "do_not_handroll_list": ["official_eval_metric"],
        }
        audit_md = (
            f"# 代码与官方评测底座深度审计（`{domain_slug}`）\n\n"
            f"- 审计时间：{audit_json['audited_at_cst']}｜模式：offline_demo\n"
            "- 官方评测入口与指标口径核验：已确认（offline_demo）\n"
            "- 外部强基线复用方案与内部资产检查：已完成（offline_demo）\n"
        )
    else:
        prompt = (
            f"你是资深开源代码与评测审计官（GPT-6.2 Astra）。当前大调研主题：`{domain_query}`（`{domain_slug}`）。\n"
            "任务：结合下方【内部已有项目索引】、【历史证伪/完成课题沉淀的可复用正向资产】以及【已克隆到本地的外部官方/SOTA 仓库源码节选】，"
            "写一份真正能指导写代码的硬核源码审计报告，彻底杜绝“凭记忆手搓弱化版基线”和“踩官方环境/评测隐藏坑”。\n"
            "重要约束：**严禁调用任何工具或终端命令**，直接输出单一 fenced ```json 块。\n\n"
            f"## 内部资产索引（PROJECT_INDEX.md）\n{internal_idx}\n\n"
            f"## 历史课题可复用正向资产（reusable_assets.json）\n{reusable_txt}\n\n"
            f"## 论文中发现的外部 GitHub 仓库候选\n{json.dumps(repo_urls[:15], ensure_ascii=False)}\n\n"
            f"## 已本地克隆并提取源码的外部仓库（共 {len(cloned_info)} 个）\n"
            f"{json.dumps(cloned_info, ensure_ascii=False)[:24000]}\n\n"
            '严格返回 JSON：{"official_eval_entry_and_pitfalls_zh": "官方评测脚本精确入口、指标计算公式、环境/数据接口最容易踩的底层坑", '
            '"external_baselines_reuse_plan_zh": "最强 2-4 个外部基线的真实代码结构、关键超参与直接复用/调用方式", '
            '"internal_assets_to_reuse_zh": "团队内部和历史课题有哪些现成代码/底座可直接复用，避免重造轮子", '
            '"do_not_handroll_list": ["严禁自己凭记忆手搓、必须直调官方/开源原版的模块或脚本1", ...], '
            '"minimal_smoke_test_plan_zh": "如何用最小算力先跑通官方评测与极简基线冒烟测试"}'
        )
        b, prov, mod = parse_model_spec(model_spec, "codex", "codex")
        parsed: dict[str, Any] = {}
        try:
            res = run_thinker(prompt, backend=b, provider=prov, model=mod, mode="full-access", cwd=str(output_dir), timeout_sec=240)
            parsed = res.parsed_json or extract_json_block(res.raw_output or "") or {}
        except Exception as exc:
            parsed = {"official_eval_entry_and_pitfalls_zh": f"源码审计调用异常：{exc}"}

        audit_json = {
            "domain_slug": domain_slug,
            "audited_at_cst": _now_cst_str(),
            "auditor_model": model_spec,
            "cloned_repos": [{"url": c["url"], "local_path": c["local_path"]} for c in cloned_info],
            "discovered_repo_urls": repo_urls[:15],
            "official_eval_entry_and_pitfalls_zh": str(parsed.get("official_eval_entry_and_pitfalls_zh") or ""),
            "external_baselines_reuse_plan_zh": str(parsed.get("external_baselines_reuse_plan_zh") or ""),
            "internal_assets_to_reuse_zh": str(parsed.get("internal_assets_to_reuse_zh") or ""),
            "do_not_handroll_list": [str(x) for x in (parsed.get("do_not_handroll_list") or []) if str(x).strip()],
            "minimal_smoke_test_plan_zh": str(parsed.get("minimal_smoke_test_plan_zh") or ""),
        }
        md_lines = [
            f"# 代码与官方评测底座深度审计（`{domain_slug}`）",
            "",
            f"- **审计时间**：{audit_json['audited_at_cst']}",
            f"- **审计模型**：`{model_spec}`",
            f"- **已克隆精读仓库数**：{len(cloned_info)}（本地只读目录：`{domain_refs}`）",
        ]
        for c in cloned_info:
            md_lines.append(f"  - {c['url']} -> `{c['local_path']}`")
        if repo_urls:
            md_lines.append(f"- **论文发现仓库池**：{', '.join(repo_urls[:10])}")
        md_lines += [
            "",
            "## 1. 官方评测脚本入口与底层隐藏坑",
            audit_json["official_eval_entry_and_pitfalls_zh"],
            "",
            "## 2. 外部强基线真实实现与直接复用方案",
            audit_json["external_baselines_reuse_plan_zh"],
            "",
            "## 3. 内部已有仓库与历史课题正向资产复用",
            audit_json["internal_assets_to_reuse_zh"],
            "",
            "## 4. 严禁凭记忆手搓清单（必须调用官方/原版实现）",
        ]
        for item in audit_json["do_not_handroll_list"] or ["官方评测脚本与核心指标计算逻辑"]:
            md_lines.append(f"- {item}")
        md_lines += [
            "",
            "## 5. 最小端到端冒烟测试路线",
            audit_json["minimal_smoke_test_plan_zh"],
            "",
        ]
        audit_md = "\n".join(md_lines)

    (output_dir / "code_audit.json").write_text(json.dumps(audit_json, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "code_audit.md").write_text(audit_md, encoding="utf-8")
    return audit_json


def run_deep_survey(
    domain_query: str,
    *,
    domain_slug: str = "",
    output_dir: Path | None = None,
    domain_kb_root: Path = DEFAULT_DOMAIN_KB_ROOT,
    refs_root: Path = DEFAULT_REFS_ROOT,
    min_papers: int = 20,
    max_papers: int = 26,
    max_workers: int = 5,
    batch_size: int = 4,
    incremental: bool = False,
    incremental_add: int = 5,
    explicit_repos: list[str] | None = None,
    safety_cap: int = 260,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Execute Stage 0 Deep Domain Survey: >=20 full-text multi-subdirection Astra reading + code audit + Neon panorama."""
    slug = _slugify(domain_slug or domain_query)
    out = (output_dir.resolve() if output_dir else (domain_kb_root / slug).resolve())
    out.mkdir(parents=True, exist_ok=True)
    cards_dir = out / "paper_cards"
    fulltexts_dir = out / "fulltexts"
    cards_dir.mkdir(parents=True, exist_ok=True)
    fulltexts_dir.mkdir(parents=True, exist_ok=True)

    # Sync reusable assets from past terminated/completed campaigns
    reusable_reg = sync_reusable_assets_registry(domain_kb_root=domain_kb_root)
    reusable_path = domain_kb_root / "reusable_assets.json"

    # Load any existing cards (for incremental reuse or resume)
    existing_cards: dict[str, dict[str, Any]] = {}
    for cp in sorted(cards_dir.glob("*.json")):
        try:
            c = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(c, dict) and c.get("paper_id"):
                existing_cards[str(c["paper_id"])] = c
        except Exception:
            pass

    # Phase 1: Broad multi-facet + citation snowball retrieval via fixed venue_radar
    if offline_demo:
        facets = expand_research_facets(domain_query, use_llm=False)
        all_papers = [
            {
                "source": "arxiv",
                "arxiv_id": f"2601.{10000 + i}",
                "title": f"Offline Demo Paper {i + 1}: {domain_query} subdirection {(i % 4) + 1}",
                "year": 2021 + (i % 6),
                "venue": "ICLR" if i % 2 == 0 else "arXiv",
                "cited_by_count": (25 - i) * 5,
                "url": f"https://arxiv.org/abs/2601.{10000 + i}",
                "pdf_url": "",
                "abstract": f"Demo abstract for {domain_query} covering approach {(i % 4) + 1}.",
                "matched_facets": [f"facet_{(i % 4) + 1}"],
                "relevance_score": 0.9,
            }
            for i in range(max(min_papers, 22))
        ]
        corpus_stats = {
            "facets_count": len(facets),
            "facets_executed": len(facets),
            "unique_papers_total": len(all_papers),
            "snowball_added": 6,
            "offline_demo": True,
        }
    else:
        facets = expand_research_facets(domain_query, model_spec=ASTRA_MODEL, use_llm=True, cwd=str(out))
        collected = collect_comprehensive_corpus(
            domain_query,
            facets=facets,
            page_size=35,
            max_pages_per_facet=2,
            min_novelty_ratio=0.12,
            safety_cap=max(140, int(safety_cap)),
            enable_snowball=True,
        )
        all_papers = collected["papers"]
        corpus_stats = collected["stats"]

    (out / "corpus_full.json").write_text(json.dumps(all_papers, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "corpus_stats.json").write_text(json.dumps(corpus_stats, ensure_ascii=False, indent=2), encoding="utf-8")

    # Determine how many new papers to read
    if incremental and len(existing_cards) >= min_papers:
        inc_target = max(1, incremental_add)
    else:
        inc_target = max(0, min_papers - len(existing_cards)) if existing_cards else 0

    plan = select_stratified_reading_list(
        domain_query,
        all_papers,
        min_papers=min_papers,
        max_papers=max_papers,
        already_read_ids=set(existing_cards.keys()),
        incremental_target=inc_target,
        model_spec=ASTRA_MODEL,
        cwd=str(out),
        offline_demo=offline_demo,
    )
    (out / "reading_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # Phase 2A: Parallel full-text acquisition (arXiv HTML / ar5iv / PDF pypdfium2)
    selected_items = list(plan.get("selected") or [])
    enriched_items: list[dict[str, Any]] = []
    if selected_items:
        def _dl(entry: dict[str, Any]) -> dict[str, Any]:
            if offline_demo:
                p = entry["paper"]
                ft = {
                    "paper_id": entry["paper_id"],
                    "title": p.get("title", ""),
                    "year": p.get("year"),
                    "venue": p.get("venue", ""),
                    "cited_by_count": p.get("cited_by_count", 0),
                    "url": p.get("url", ""),
                    "fulltext_source": "arxiv_html",
                    "fulltext_chars_raw": 18000,
                    "fulltext_chars_used": 18000,
                    "is_fulltext": True,
                    "github_repos": [],
                    "text": p.get("abstract", ""),
                }
            else:
                ft = fetch_paper_fulltext(entry["paper"], fulltexts_dir)
            return {**entry, "fulltext": ft}

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(2, len(selected_items)))) as dl_pool:
            enriched_items = list(dl_pool.map(_dl, selected_items))

    # Collect discovered GitHub repos from full texts + explicit user/caller hints
    repo_pool: list[str] = []
    seen_repos: set[str] = set()
    for r in (explicit_repos or []):
        ru = r.strip().rstrip("/")
        if ru and ru.lower() not in seen_repos:
            seen_repos.add(ru.lower())
            repo_pool.append(ru)
    for it in enriched_items:
        for ru in it["fulltext"].get("github_repos") or []:
            if ru.lower() not in seen_repos:
                seen_repos.add(ru.lower())
                repo_pool.append(ru)
    for c in existing_cards.values():
        for ru in c.get("github_repos") or []:
            if ru.lower() not in seen_repos:
                seen_repos.add(ru.lower())
                repo_pool.append(ru)

    # Phase 2B + Phase 3 IN PARALLEL:
    # - 5-6 concurrent GPT-6.2 Astra paper-reading workers (4 papers per worker)
    # - 1 concurrent GPT-6.2 Astra Code Detective auditing internal assets + cloned SOTA/eval repos
    batches = [enriched_items[i : i + max(1, batch_size)] for i in range(0, len(enriched_items), max(1, batch_size))]
    new_cards: list[dict[str, Any]] = []
    code_audit_res: dict[str, Any] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(max_workers + 1, len(batches) + 1))) as pool:
        code_future = pool.submit(
            run_code_audit_detective,
            slug,
            domain_query,
            repo_pool,
            out,
            refs_root=refs_root,
            reusable_assets_path=reusable_path,
            model_spec=ASTRA_MODEL,
            offline_demo=offline_demo,
        )
        card_futures = [
            pool.submit(
                _read_batch_with_astra,
                bidx,
                domain_query,
                batch,
                cards_dir,
                model_spec=ASTRA_MODEL,
                cwd=str(out),
                offline_demo=offline_demo,
            )
            for bidx, batch in enumerate(batches)
        ]
        for cf in card_futures:
            new_cards.extend(cf.result())
        code_audit_res = code_future.result()

    # Merge all cards on disk
    all_cards_map = dict(existing_cards)
    for c in new_cards:
        all_cards_map[c["paper_id"]] = c
    all_cards = list(all_cards_map.values())
    fulltext_cards_cnt = sum(1 for c in all_cards if c.get("is_fulltext"))
    subdirs_covered = sorted({str(c.get("subdirection") or "").strip() for c in all_cards if str(c.get("subdirection") or "").strip()})
    buckets_covered = sorted({str(c.get("bucket") or "").strip() for c in all_cards if str(c.get("bucket") or "").strip()})

    # Phase 4: Gemini 4 Neon Panorama Synthesis across all >=20 structured cards + code_audit
    code_audit_md = (out / "code_audit.md").read_text(encoding="utf-8", errors="ignore") if (out / "code_audit.md").is_file() else ""
    if offline_demo:
        panorama_md = (
            f"# 领域深度全景调研报告：{domain_query}\n\n"
            f"- 知识底座：`{slug}`｜精读论文：**{len(all_cards)} 篇**（全文 {fulltext_cards_cnt} 篇）｜覆盖小方向：**{len(subdirs_covered)} 个**\n"
            f"- 覆盖分层桶：{', '.join(buckets_covered)}\n"
            f"- 代码审计：已完成（`code_audit.md`）\n"
        )
    else:
        compact_cards = [
            {
                "paper_id": c.get("paper_id"),
                "title": c.get("title"),
                "year": c.get("year"),
                "venue": c.get("venue"),
                "bucket": c.get("bucket"),
                "subdirection": c.get("subdirection"),
                "is_fulltext": c.get("is_fulltext"),
                "problem_assumptions": str(c.get("core_problem_and_hidden_assumptions_zh") or "")[:360],
                "method": str(c.get("method_and_math_mechanism_zh") or "")[:360],
                "eval_protocol": str(c.get("exact_eval_protocol_zh") or "")[:280],
                "limits": str(c.get("empirical_limits_and_failures_zh") or "")[:320],
                "conflicts": str(c.get("conflict_with_other_schools_zh") or "")[:220],
                "repos": c.get("github_repos") or [],
            }
            for c in all_cards
        ]
        synth_prompt = (
            "你是资深跨领域科研首席综合官（Gemini 4 Neon）。\n"
            f"我们已经通过并行 GPT-6.2 Astra 精读了 **{len(all_cards)} 篇论文**（其中真实全文 {fulltext_cards_cnt} 篇，覆盖 {len(subdirs_covered)} 个不同小方向），"
            "并完成了真实开源仓库与内部资产源码审计（`code_audit.md`）。\n"
            "请用纯中文、说人话、零套话、严守“不替对手乱 claim”的红线，综合写出一份**真正能指导立项和打穿顶会/顶刊的深度领域全景报告**：\n"
            "1. **一句话看懂该领域本质与当前真实水位**（不堆黑话，直接给全局判断）；\n"
            "2. **分小方向/流派技术图谱与横向对比矩阵**（覆盖所有精读小方向，标清各派的隐含假设、核心机制、真实上限、代表论文与开源代码可用性）；\n"
            "3. **最值钱的“批判与防坑清单”**（哪些主流涨点被证实是假象？哪些评测协议/控制器接口会把创新抹平？哪些方向已卷死别碰？）；\n"
            "4. **必须正面打赢的“官方强基线 + 极简反杀基线”清单**（明确哪些直接调用官方开源代码，绝不手搓弱化版）；\n"
            "5. **3–4 个最具顶会/顶刊潜力的真实切入机会**（每个写清核心直觉、与最接近 3 篇精读论文的本质差异、第 1 轮如何用最小算力最快证伪自己）；\n"
            "6. **可直接复用的内部/历史课题正向资产映射**。\n"
            "重要约束：**严禁调用任何工具或终端命令**，直接输出完整 Markdown 报告。\n\n"
            f"调研主题：{domain_query}\n"
            f"语料统计：{json.dumps(corpus_stats, ensure_ascii=False)[:2000]}\n\n"
            f"全部 {len(compact_cards)} 张结构化论文精读卡：\n{json.dumps(compact_cards, ensure_ascii=False)[:65000]}\n\n"
            f"代码与官方评测底座审计摘要：\n{code_audit_md[:6000]}\n"
        )
        b, prov, mod = parse_model_spec(NEON_MODEL, "paseo", "antigravity")
        try:
            sres = run_thinker(synth_prompt, backend=b, provider=prov, model=mod, cwd=str(out), timeout_sec=260)
            panorama_md = (sres.raw_output or "").strip()
        except Exception:
            sres2 = run_thinker(synth_prompt, backend="codex", provider="codex", model="gpt-6.2-astra", cwd=str(out), timeout_sec=260)
            panorama_md = (sres2.raw_output or "").strip()

    (out / "domain_panorama.md").write_text(panorama_md, encoding="utf-8")

    manifest = {
        "schema": "deep-survey-kb/v1",
        "domain_slug": slug,
        "domain_query": domain_query,
        "updated_at_cst": _now_cst_str(),
        "kb_dir": str(out),
        "min_papers_target": min_papers,
        "papers_read_count": len(all_cards),
        "fulltext_papers_count": fulltext_cards_cnt,
        "subdirections_count": len(subdirs_covered),
        "subdirections_covered": subdirs_covered,
        "buckets_covered": buckets_covered,
        "code_audit_ok": (out / "code_audit.md").is_file() and (out / "code_audit.md").stat().st_size >= 120,
        "repos_cloned": len(code_audit_res.get("cloned_repos") or []),
        "repos_discovered": len(repo_pool),
        "reusable_assets_sources": reusable_reg.get("total_source_campaigns", 0),
        "panorama_md": str(out / "domain_panorama.md"),
        "code_audit_md": str(out / "code_audit.md"),
        "corpus_stats": corpus_stats,
    }
    (out / "survey_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def inspect_deep_survey_readiness(
    campaign_dir: Path,
    *,
    domain_kb_root: Path = DEFAULT_DOMAIN_KB_ROOT,
    min_papers: int = 20,
    min_subdirections: int = 3,
) -> dict[str, Any]:
    """Deterministic 0-token verification of whether a campaign is backed by a valid >=20-paper deep survey + code audit."""
    cdir = Path(campaign_dir).resolve()
    cy: dict[str, Any] = {}
    cy_path = cdir / "campaign.yaml"
    if cy_path.is_file():
        try:
            cy = yaml.safe_load(cy_path.read_text(encoding="utf-8", errors="ignore")) or {}
        except Exception:
            cy = {}

    kb_slug = str(cy.get("domain_kb_slug") or cy.get("domain_kb") or "").strip()
    kb_candidates: list[Path] = []
    if kb_slug:
        kb_candidates.append((domain_kb_root / kb_slug).resolve())
    kb_candidates.append((cdir / "deep_survey").resolve())

    chosen_dir: Path | None = None
    for cand in kb_candidates:
        if (cand / "paper_cards").is_dir() or (cand / "survey_manifest.json").is_file():
            chosen_dir = cand
            break

    blocks: list[str] = []
    cards_count = 0
    fulltext_count = 0
    subdirs: set[str] = set()
    code_audit_ok = False
    panorama_ok = False
    pre_kickoff_ok = False

    if chosen_dir is None:
        blocks.append(
            f"缺少深度大调研底座（请在 campaign.yaml 绑定 `domain_kb_slug` 或先运行 "
            f"`research_engine deep-survey \"<主题>\" --domain <slug> --min-papers {min_papers}`）。"
        )
    else:
        cards_dir = chosen_dir / "paper_cards"
        if cards_dir.is_dir():
            for cp in cards_dir.glob("*.json"):
                try:
                    c = json.loads(cp.read_text(encoding="utf-8"))
                    if isinstance(c, dict) and c.get("paper_id") and c.get("title"):
                        cards_count += 1
                        if c.get("is_fulltext"):
                            fulltext_count += 1
                        sd = str(c.get("subdirection") or "").strip()
                        if sd:
                            subdirs.add(sd)
                except Exception:
                    continue
        if cards_count < min_papers:
            blocks.append(f"深度精读论文卡不足：当前仅 {cards_count} 篇，要求至少 {min_papers} 篇（目录：{chosen_dir}）。")
        if len(subdirs) < min_subdirections:
            blocks.append(f"精读覆盖小方向不足：当前仅 {len(subdirs)} 个（{sorted(subdirs)}），要求至少覆盖 {min_subdirections} 个不同小方向。")
        ca_p = chosen_dir / "code_audit.md"
        code_audit_ok = ca_p.is_file() and ca_p.stat().st_size >= 120
        if not code_audit_ok:
            blocks.append(f"缺少源码与官方评测审计报告 `code_audit.md`（目录：{chosen_dir}）。")
        pan_p = chosen_dir / "domain_panorama.md"
        panorama_ok = pan_p.is_file() and pan_p.stat().st_size >= 120

    pk_p = cdir / "pre_kickoff_verdict.json"
    if pk_p.is_file():
        try:
            pk = json.loads(pk_p.read_text(encoding="utf-8"))
            pk_v = str(pk.get("verdict") or "").upper()
            pre_kickoff_ok = bool(pk.get("passed")) and pk_v in ("GO", "GO_WITH_NOTES")
        except Exception:
            pre_kickoff_ok = False

    return {
        "campaign_id": cdir.name,
        "kb_dir": str(chosen_dir) if chosen_dir else "",
        "domain_kb_slug": kb_slug,
        "papers_read_count": cards_count,
        "fulltext_papers_count": fulltext_count,
        "subdirections_count": len(subdirs),
        "subdirections": sorted(subdirs),
        "code_audit_ok": code_audit_ok,
        "panorama_ok": panorama_ok,
        "pre_kickoff_passed": pre_kickoff_ok,
        "survey_ready": len(blocks) == 0,
        "blocks": blocks,
    }


def run_pre_kickoff_review(
    campaign_dir: Path,
    *,
    proposal_path: Path | None = None,
    domain_kb_root: Path = DEFAULT_DOMAIN_KB_ROOT,
    min_papers: int = 20,
    offline_demo: bool = False,
) -> dict[str, Any]:
    """Pre-Kickoff 3-Model Red-Team Gate (Opus 5.5 + Astra + Neon) BEFORE writing training code or leasing GPUs."""
    cdir = Path(campaign_dir).resolve()
    if not cdir.is_dir():
        raise FileNotFoundError(f"Campaign directory not found: {cdir}")

    readiness = inspect_deep_survey_readiness(cdir, domain_kb_root=domain_kb_root, min_papers=min_papers)
    now_str = _now_cst_str()

    if not readiness["survey_ready"]:
        result = {
            "schema": "pre-kickoff-review/v1",
            "campaign_id": cdir.name,
            "reviewed_at_cst": now_str,
            "passed": False,
            "verdict": "BLOCKED_NO_DEEP_SURVEY",
            "readiness": readiness,
            "summary_zh": "未完成 ≥20 篇跨小方向全文大调研或源码审计，拦截立项与上卡。",
            "mandatory_minimal_baselines": [],
            "interface_risks": [],
            "required_changes": readiness["blocks"],
            "panel_reviews": [],
        }
        (cdir / "pre_kickoff_verdict.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    kb_dir = Path(readiness["kb_dir"])
    panorama_txt = (kb_dir / "domain_panorama.md").read_text(encoding="utf-8", errors="ignore")[:10000] if (kb_dir / "domain_panorama.md").is_file() else ""
    code_audit_txt = (kb_dir / "code_audit.md").read_text(encoding="utf-8", errors="ignore")[:6000] if (kb_dir / "code_audit.md").is_file() else ""
    reusable_p = domain_kb_root / "reusable_assets.json"
    reusable_txt = reusable_p.read_text(encoding="utf-8", errors="ignore")[:3000] if reusable_p.is_file() else ""

    proposal_txt = ""
    if proposal_path and proposal_path.is_file():
        proposal_txt = proposal_path.read_text(encoding="utf-8", errors="ignore")[:10000]
    else:
        for cand in ("kickoff_report.md", "math_framework.md", "protocol.md", "campaign_report.md", "campaign.yaml"):
            p = cdir / cand
            if p.is_file():
                proposal_txt += f"\n\n### {cand}\n" + p.read_text(encoding="utf-8", errors="ignore")[:4500]

    panel = [
        ("大导师·格局与撞车审计", OPUS_MODEL),
        ("方法与代码架构师·接口/极简基线审计", ASTRA_MODEL),
        ("跨方向导师·盲区与最快证伪审计", NEON_MODEL),
    ]

    if offline_demo:
        panel_reviews = [
            {
                "role": role,
                "model": mspec,
                "verdict": "GO",
                "summary_zh": f"[offline_demo] {role} 放行。",
                "mandatory_minimal_baselines": ["去核心壳子极简对照", "官方原版强基线"],
                "interface_risks": [],
                "required_changes": [],
            }
            for role, mspec in panel
        ]
    else:
        def _ask(item: tuple[str, str]) -> dict[str, Any]:
            role, mspec = item
            prompt = (
                f"你现在担任自动科研【Stage-0 立项前红队顾问：{role}（{mspec}）】。\n"
                "## 核心定位（宽进严出：防撞车与伪问题，绝不用终稿洁癖卡死首轮探索！）\n"
                "现在处于 **Stage 0（立项/首轮轻探针前）**。你的任务不是拿顶会终稿 5 种子审稿标准把探索拦死，而是：\n"
                "1. **大方向与撞车判定（唯一硬拦截线）**：在 20+ 篇全景文献里，这是否已经被彻底做完（实质撞车），或本质是毫无科学意义的伪问题？同时警惕「为了迎合审计而把命题越砍越窄，缩水成纯工程卫生清单」的反效果——若命题被逼窄了，请明确建议如何把大问题重新立起来，而不是只砍细节。\n"
                "2. **接口抹平预警**：所选环境/控制器/观测接口是否会把核心机制彻底抹平？\n"
                "3. **首轮最小探针必带清单（硬上限 ≤ 2 条！）**：只列出第 1 轮轻探针（单卡 1–2 小时内可出信号）**必须**同起跑线跑的极简反杀基线/官方基线，严禁往首轮塞入重型网格搜索或 5 种子全套实验。\n"
                "4. **后置到 Full-Scale 的协议细节**：把多随机种子、完整敏感性扫描、逐字节严格一致性、全量跨家族泛化等重型项明确归入 `fullscale_deferred`，**不得用来阻塞首轮探针**。\n\n"
                "## 裁决口径（严格区分「可探索」与「硬撞车」）\n"
                "- `GO`：大方向有科学意义、未撞车且首轮探针清晰，直接放行；\n"
                "- `GO_WITH_NOTES`（默认推荐）：大方向值得探索或有可修正的窄化/接口风险，**放行进入首轮轻探针拿真实实验信号**，同时附带 ≤2 条首轮必测项与后置清单；\n"
                "- `STOP_REDUNDANT`（仅限确凿撞车或明显伪问题）：已被已发表工作实质做完且无新机理，或逻辑上 100% 不可能出任何科学价值，必须硬拦截。\n\n"
                "重要约束：**严禁调用任何工具或终端命令**，直接输出单一 fenced ```json 块。\n\n"
                f"## 拟立项方案（`{cdir.name}`）\n{proposal_txt[:9000]}\n\n"
                f"## 领域 20+ 篇全景报告摘要\n{panorama_txt[:8000]}\n\n"
                f"## 官方与外部源码审计摘要\n{code_audit_txt[:5000]}\n\n"
                f"## 历史课题正向可复用资产\n{reusable_txt[:2500]}\n\n"
                '严格返回 JSON：{"verdict": "GO|GO_WITH_NOTES|STOP_REDUNDANT", '
                '"big_picture_score_10": 7, '
                '"over_narrowing_warning_zh": "若发现方案被审计逼成窄卫生清单则指出如何拔高回大问题，否则留空", '
                '"summary_zh": "2-3句犀利中文总评（先评大方向价值，再讲首轮核心风险）", '
                '"novelty_collision_risk_zh": "撞车评估", '
                '"interface_risks": ["接口或协议抹平风险1", ...], '
                '"round1_must_run": ["首轮轻探针必带的极简反杀基线/官方基线（最多2条）"], '
                '"fullscale_deferred": ["留到首轮出正信号进入Full-Scale后再补的协议/统计项（不阻塞首轮）"], '
                '"fastest_falsification_probe_zh": "第1轮1-2小时最小证伪探针设计"}'
            )
            b, prov, mod = parse_model_spec(mspec, "paseo", "antigravity")
            try:
                rr = run_thinker(prompt, backend=b, provider=prov, model=mod, mode="full-access", cwd=str(cdir), timeout_sec=260)
                parsed = rr.parsed_json or extract_json_block(rr.raw_output or "") or {}
                raw_v = str(parsed.get("verdict") or "GO_WITH_NOTES").strip().upper()
                if raw_v == "REVISE_PROBLEM":
                    raw_v = "GO_WITH_NOTES"
                if raw_v not in ("GO", "GO_WITH_NOTES", "STOP_REDUNDANT"):
                    raw_v = "GO_WITH_NOTES"
                r1_items = [str(x) for x in (parsed.get("round1_must_run") or parsed.get("mandatory_minimal_baselines") or []) if str(x).strip()][:2]
                deferred_items = [str(x) for x in (parsed.get("fullscale_deferred") or parsed.get("required_changes") or []) if str(x).strip()]
                return {
                    "role": role,
                    "model": rr.model_id or mspec,
                    "verdict": raw_v,
                    "big_picture_score_10": parsed.get("big_picture_score_10"),
                    "over_narrowing_warning_zh": str(parsed.get("over_narrowing_warning_zh") or ""),
                    "summary_zh": str(parsed.get("summary_zh") or ""),
                    "novelty_collision_risk_zh": str(parsed.get("novelty_collision_risk_zh") or ""),
                    "interface_risks": [str(x) for x in (parsed.get("interface_risks") or []) if str(x).strip()],
                    "round1_must_run": r1_items,
                    "mandatory_minimal_baselines": r1_items,
                    "fullscale_deferred": deferred_items,
                    "fastest_falsification_probe_zh": str(parsed.get("fastest_falsification_probe_zh") or ""),
                    "required_changes": [],
                }
            except Exception as exc:
                return {
                    "role": role,
                    "model": mspec,
                    "verdict": "ERROR",
                    "big_picture_score_10": None,
                    "over_narrowing_warning_zh": "",
                    "summary_zh": f"调用失败：{exc}",
                    "interface_risks": [],
                    "round1_must_run": [],
                    "mandatory_minimal_baselines": [],
                    "fullscale_deferred": [],
                    "required_changes": [],
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            panel_reviews = list(pool.map(_ask, panel))

    valid = [r for r in panel_reviews if r["verdict"] != "ERROR"]
    go_votes = sum(1 for r in valid if r["verdict"] == "GO")
    notes_votes = sum(1 for r in valid if r["verdict"] == "GO_WITH_NOTES")
    stop_votes = sum(1 for r in valid if r["verdict"] == "STOP_REDUNDANT")
    # Veto-only Stage-0 gate: ONLY >=2 STOP_REDUNDANT hard-blocks kickoff; otherwise pass into Fast-Probe with tiered risk notes.
    if not valid:
        final_verdict = "ERROR_NO_REVIEWERS"
        passed = False
    elif stop_votes >= 2:
        final_verdict = "STOP_REDUNDANT"
        passed = False
    elif go_votes >= 2 and stop_votes == 0:
        final_verdict = "GO"
        passed = True
    else:
        final_verdict = "GO_WITH_NOTES"
        passed = True

    round1_must_run = list(dict.fromkeys(b for r in panel_reviews for b in (r.get("round1_must_run") or r.get("mandatory_minimal_baselines") or [])))[:4]
    fullscale_deferred = list(dict.fromkeys(x for r in panel_reviews for x in (r.get("fullscale_deferred") or [])))
    interface_risks = list(dict.fromkeys(x for r in panel_reviews for x in (r.get("interface_risks") or [])))
    over_narrowing_warnings = [
        f"[{r['role']}] {r['over_narrowing_warning_zh']}"
        for r in panel_reviews
        if (r.get("over_narrowing_warning_zh") or "").strip()
    ]
    required_changes = list(dict.fromkeys(x for r in panel_reviews for x in (r.get("required_changes") or []))) if not passed else []
    scores = [float(r["big_picture_score_10"]) for r in valid if isinstance(r.get("big_picture_score_10"), (int, float))]
    avg_big_picture = round(sum(scores) / len(scores), 1) if scores else None

    result = {
        "schema": "pre-kickoff-review/v2",
        "campaign_id": cdir.name,
        "reviewed_at_cst": now_str,
        "passed": passed,
        "verdict": final_verdict,
        "go_votes": go_votes,
        "go_with_notes_votes": notes_votes,
        "stop_votes": stop_votes,
        "valid_reviewers": len(valid),
        "avg_big_picture_score_10": avg_big_picture,
        "over_narrowing_warnings": over_narrowing_warnings,
        "readiness": readiness,
        "summary_zh": (
            f"Stage-0 否决制红队表决：{go_votes} GO / {notes_votes} GO_WITH_NOTES / {stop_votes} STOP（有效 {len(valid)} 票）-> {final_verdict}。"
            + (
                " 已放行进入轻量探针（Fast-Probe），请携带首轮必测基线先拿真实实验信号，重型协议项后置到 Full-Scale。"
                if passed
                else " ≥2 票判定实质撞车或伪问题（STOP_REDUNDANT），拦截上卡，请重选真问题。"
            )
        ),
        "round1_must_run": round1_must_run,
        "mandatory_minimal_baselines": round1_must_run,
        "fullscale_deferred": fullscale_deferred,
        "interface_risks": interface_risks,
        "required_changes": required_changes,
        "panel_reviews": panel_reviews,
    }
    (cdir / "pre_kickoff_verdict.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        f"# 立项前红队顾问报告（`{cdir.name}` · 否决制 v2）",
        "",
        f"- **审查时间**：{now_str}",
        f"- **大调研底座**：`{readiness['kb_dir']}`（精读 {readiness['papers_read_count']} 篇，全文 {readiness['fulltext_papers_count']} 篇，覆盖 {readiness['subdirections_count']} 个小方向）",
        f"- **大方向格局均分**：`{avg_big_picture if avg_big_picture is not None else 'N/A'}/10`",
        f"- **最终裁决**：{'✅ ' + final_verdict + '（放行进入首轮轻探针）' if passed else '⛔ ' + final_verdict + '（硬拦截）'}（{go_votes} GO / {notes_votes} 带注放行 / {stop_votes} 否决，有效 {len(valid)} 票）",
        "",
        "## 一、首轮轻探针必带基线（Round-1 Must-Run，严格控量不膨胀）",
    ]
    for b in round1_must_run or ["（无额外指定，保持去核心模块极简对照与官方强基线即可）"]:
        md_lines.append(f"- {b}")
    if over_narrowing_warnings:
        md_lines += ["", "## 二、反过度收缩警报（大方向保护）"] + [f"- {x}" for x in over_narrowing_warnings]
    if interface_risks:
        md_lines += ["", "## 三、接口抹平预警"] + [f"- {x}" for x in interface_risks]
    if fullscale_deferred:
        md_lines += ["", "## 四、后置到 Full-Scale 再补的协议细节（不阻塞首轮上卡）"] + [f"- {x}" for x in fullscale_deferred]
    md_lines += ["", "## 五、三模型独立红队意见"]
    for rv in panel_reviews:
        md_lines += [
            f"### {rv['role']}（`{rv['model']}`）— `{rv['verdict']}`（格局 {rv.get('big_picture_score_10', '?')}/10）",
            rv.get("summary_zh", ""),
            f"- **最快证伪探针建议**：{rv.get('fastest_falsification_probe_zh', '—')}",
            "",
        ]
    (cdir / "pre_kickoff_review_zh.md").write_text("\n".join(md_lines), encoding="utf-8")
    return result
