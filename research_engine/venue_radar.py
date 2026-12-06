"""Stage 0 Comprehensive Saturation-Driven Domain Radar & Venue Matcher (全面饱和式领域调研与会议匹配).

Design philosophy (NO fixed small paper count):
1. Multi-Facet Query Decomposition: automatically expands a topic into orthogonal search facets
   (core formulation, cross-community synonyms, seminal classics, bleeding-edge 2025-2026 preprints,
   benchmarks/open-source baselines, and failure/limitation critiques).
2. Adaptive Saturation Pagination: dynamically paginates across arXiv + OpenAlex (reconstructing
   full abstracts & reference graphs) with global deduplication, stopping per facet only when
   marginal novelty drops below `min_novelty_ratio` (saturation) or pages exhaust (with a generous
   safety ceiling rather than a hardcoded small count).
3. 1-Hop Citation-Graph Snowballing: backward co-referenced classics + forward recent citing works
   so critical baselines using different terminology are never missed.
4. Stratified Synthesis: feeds seminal classics, newest preprints, snowball competitors, and
   discovered venue statistics into Gemini 4 Neon to generate a thorough pure-Chinese report.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from .ledger import now_iso
from .thinker import parse_model_spec, run_thinker
from .tokenhub_client import is_tokenhub_configured


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (title or "").lower())


def _reconstruct_openalex_abstract(inv_idx: dict[str, list[int]] | None) -> str:
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ""
    pos_words: list[tuple[int, str]] = []
    for word, positions in inv_idx.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            pos_words.append((int(pos), str(word)))
    if not pos_words:
        return ""
    pos_words.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pos_words)[:1400]


_STOPWORDS = frozenset({
    "a", "an", "the", "of", "for", "and", "or", "in", "on", "to", "with", "by", "from",
    "via", "using", "based", "toward", "towards", "over", "under", "into", "at", "as",
    "is", "are", "be", "can", "how", "what", "why", "its", "their", "our", "new",
    "method", "methods", "approach", "model", "models", "learning", "study", "analysis",
    "survey", "benchmark", "baseline", "evaluation", "limitation", "review",
})


def _extract_query_terms(query: str) -> list[str]:
    """Extract informative domain tokens preserving hyphenated technical terms."""
    raw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/+.]{1,}", query or "")
    out: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        clean = tok.strip(".-+/\"'()")
        if ".." in clean or re.fullmatch(r"\d{4}", clean):
            continue
        low = clean.lower()
        if len(low) < 2 or low in _STOPWORDS or low in seen:
            continue
        seen.add(low)
        out.append(clean)
    return out


def _build_arxiv_search_query(query: str, *, strict: bool = True) -> str:
    """Build a proper boolean arXiv API query (prevents bare `all:a b c` degrading to OR noise)."""
    terms = _extract_query_terms(query)
    if not terms:
        return f'all:"{(query or "").strip()}"'
    # Prioritize technical/longer tokens for strict AND queries so long natural-language prompts
    # neither blow up to 0 hits nor fall back to OR garbage.
    ranked = sorted(
        enumerate(terms),
        key=lambda iv: (-(1 if ("-" in iv[1] or any(ch.isdigit() for ch in iv[1])) else 0), -len(iv[1]), iv[0]),
    )
    selected = [t for _, t in ranked[: (4 if strict else 3)]]
    clauses: list[str] = []
    for t in selected:
        if "-" in t or " " in t:
            q = f'"{t}"'
        else:
            q = t
        if strict:
            clauses.append(f"(ti:{q} OR abs:{q})")
        else:
            clauses.append(f"all:{q}")
    return " AND ".join(clauses)


def _compute_relevance_score(paper: dict[str, Any], domain_terms: list[str], facet_terms: list[str]) -> float:
    """Compute lexical relevance score in [0, 1] against title+abstract to reject off-topic noise."""
    if not domain_terms and not facet_terms:
        return 1.0
    title_low = (paper.get("title") or "").lower()
    abs_low = (paper.get("abstract") or "").lower()
    blob = f"{title_low} {abs_low}"
    all_terms = list(dict.fromkeys([t.lower() for t in (facet_terms + domain_terms)]))
    if not all_terms:
        return 1.0
    title_hits = 0
    blob_hits = 0
    for t in all_terms:
        parts = [p for p in re.split(r"[\-/]+", t) if len(p) >= 2]
        matched_blob = (t in blob) or (len(parts) > 1 and all(p in blob for p in parts))
        matched_title = (t in title_low) or (len(parts) > 1 and all(p in title_low for p in parts))
        if matched_blob:
            blob_hits += 1
        if matched_title:
            title_hits += 1
    denom = max(1, min(len(all_terms), 6))
    return min(1.0, (blob_hits + 0.8 * title_hits) / float(denom))


def search_arxiv(
    query: str,
    max_results: int = 50,
    *,
    start: int = 0,
    sort_by: str = "relevance",
    strict_boolean: bool = True,
) -> list[dict[str, Any]]:
    """Query arXiv Atom API with boolean AND clauses so multi-word topics do not degrade into OR noise."""
    def _fetch(expr: str) -> list[dict[str, Any]]:
        url = (
            "http://export.arxiv.org/api/query?search_query="
            + urllib.parse.quote(expr, safe="():")
            + f"&start={int(start)}&max_results={int(max_results)}&sortBy={sort_by}&sortOrder=descending"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "research-engine-radar/2.1"})
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                xml_text = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            return [{"error": f"arxiv_fetch_failed: {exc}"}]

        ns = {"atom": "http://www.w3.org/2005/Atom"}
        try:
            root = ET.fromstring(xml_text)
        except Exception as exc:
            return [{"error": f"arxiv_xml_parse_failed: {exc}"}]

        papers: list[dict[str, Any]] = []
        for entry in root.findall("atom:entry", ns):
            title = re.sub(r"\s+", " ", (entry.findtext("atom:title", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("atom:summary", "", ns) or "")).strip()
            published = (entry.findtext("atom:published", "", ns) or "")[:10]
            year = int(published[:4]) if len(published) >= 4 and published[:4].isdigit() else None
            link = (entry.findtext("atom:id", "", ns) or "").strip()
            arxiv_id = link.rsplit("/", 1)[-1] if link else ""
            arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
            authors = [
                (a.findtext("atom:name", "", ns) or "").strip()
                for a in entry.findall("atom:author", ns)
            ]
            if not title:
                continue
            papers.append(
                {
                    "source": "arxiv",
                    "arxiv_id": arxiv_id,
                    "title": title,
                    "published": published,
                    "year": year,
                    "cited_by_count": 0,
                    "venue": "arXiv",
                    "authors": authors[:6],
                    "url": link,
                    "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else "",
                    "abstract": summary[:1400],
                }
            )
        return papers

    expr = _build_arxiv_search_query(query, strict=strict_boolean)
    res = _fetch(expr)
    # If strict 4-term ti/abs AND yields too few hits on page 0, relax gently to 3-term all: AND (never bare OR)
    if strict_boolean and start == 0 and (not res or (len(res) < 3 and not res[0].get("error"))):
        relaxed_expr = _build_arxiv_search_query(query, strict=False)
        if relaxed_expr != expr:
            time.sleep(0.3)
            res2 = _fetch(relaxed_expr)
            if res2 and not res2[0].get("error"):
                seen_ids = {p.get("arxiv_id") or _norm_title(p.get("title", "")) for p in res if not p.get("error")}
                for p in res2:
                    k = p.get("arxiv_id") or _norm_title(p.get("title", ""))
                    if k not in seen_ids:
                        res.append(p)
                        seen_ids.add(k)
    return res


def search_openalex_papers(
    query: str,
    max_results: int = 50,
    *,
    page: int = 1,
    sort: str = "cited_by_count:desc",
    extra_filter: str = "",
) -> list[dict[str, Any]]:
    """Fetch peer-reviewed / highly cited or recent papers from OpenAlex with polite pool & retries."""
    # Trim overly long natural-language strings to concise OpenAlex search query (<= 8 terms)
    q_terms = _extract_query_terms(query)
    oa_query = " ".join(q_terms[:8]) if q_terms else query
    params = {
        "search": oa_query,
        "per-page": str(min(200, max(1, int(max_results)))),
        "page": str(max(1, int(page))),
        "sort": sort,
        "mailto": "research-engine@drover.local",
    }
    if extra_filter:
        params["filter"] = extra_filter
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "research-engine-radar/2.1 (mailto:research-engine@drover.local)"})
    last_err = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return _parse_openalex_works(data.get("results") or [])
        except Exception as exc:
            last_err = str(exc)
            if attempt == 0:
                time.sleep(0.6)
    return [{"error": f"openalex_fetch_failed: {last_err}"}]


def _parse_openalex_works(works: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for w in works:
        title = (w.get("title") or "").strip()
        if not title:
            continue
        loc = (w.get("primary_location") or {}).get("source") or {}
        venue = (loc.get("display_name") or "").strip()
        oa_url = ((w.get("open_access") or {}).get("oa_url") or "").strip()
        landing = ((w.get("primary_location") or {}).get("landing_page_url") or "").strip()
        pdf_url = (
            ((w.get("best_oa_location") or {}).get("pdf_url") or "")
            or ((w.get("primary_location") or {}).get("pdf_url") or "")
        ).strip()
        arxiv_id = ""
        for cand_u in (
            [oa_url, landing, pdf_url]
            + [str((w.get("ids") or {}).get("arxiv") or "")]
            + [
                str(l.get("landing_page_url") or "")
                for l in (w.get("locations") or [])
                if isinstance(l, dict)
            ]
            + [
                str(l.get("pdf_url") or "")
                for l in (w.get("locations") or [])
                if isinstance(l, dict)
            ]
        ):
            m_ax = re.search(r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5})", cand_u or "", re.I)
            if m_ax:
                arxiv_id = m_ax.group(1)
                break
        if not pdf_url:
            for l in (w.get("locations") or []):
                if isinstance(l, dict) and l.get("pdf_url"):
                    pdf_url = str(l["pdf_url"]).strip()
                    break
        out.append(
            {
                "source": "openalex",
                "openalex_id": (w.get("id") or "").rsplit("/", 1)[-1],
                "title": title,
                "year": w.get("publication_year"),
                "published": str(w.get("publication_date") or w.get("publication_year") or ""),
                "cited_by_count": int(w.get("cited_by_count") or 0),
                "venue": venue,
                "doi": w.get("doi") or "",
                "url": oa_url or landing or (w.get("doi") or ""),
                "pdf_url": pdf_url,
                "arxiv_id": arxiv_id,
                "authors": [
                    (a.get("author") or {}).get("display_name", "")
                    for a in (w.get("authorships") or [])[:6]
                ],
                "abstract": _reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
                "referenced_works": [
                    str(r).rsplit("/", 1)[-1]
                    for r in (w.get("referenced_works") or [])[:40]
                ],
            }
        )
    return out


def fetch_openalex_by_ids(openalex_ids: list[str]) -> list[dict[str, Any]]:
    """Batch-fetch OpenAlex works by short IDs (e.g. W12345) for backward citation snowballing."""
    clean_ids = [i.strip() for i in openalex_ids if i and i.strip().startswith("W")][:40]
    if not clean_ids:
        return []
    filt = "openalex:" + "|".join(clean_ids)
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        {"filter": filt, "per-page": str(len(clean_ids)), "mailto": "research-engine@drover.local"}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "research-engine-radar/2.1 (mailto:research-engine@drover.local)"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return _parse_openalex_works(data.get("results") or [])
    except Exception:
        return []


def fetch_openalex_citing_recent(seed_openalex_id: str, *, min_year: int = 2024, per_page: int = 35) -> list[dict[str, Any]]:
    """Forward citation snowballing: fetch recent works citing a seminal seed paper."""
    if not seed_openalex_id or not seed_openalex_id.startswith("W"):
        return []
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        {
            "filter": f"cites:{seed_openalex_id},publication_year:>{min_year - 1}",
            "sort": "cited_by_count:desc",
            "per-page": str(per_page),
            "mailto": "research-engine@drover.local",
        }
    )
    req = urllib.request.Request(url, headers={"User-Agent": "research-engine-radar/2.1 (mailto:research-engine@drover.local)"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        return _parse_openalex_works(data.get("results") or [])
    except Exception:
        return []


def expand_research_facets(
    domain_query: str,
    *,
    model_spec: str = "codex:gpt-6.2-astra",
    use_llm: bool = True,
    cwd: str = ".",
) -> list[dict[str, str]]:
    """Decompose a research topic into orthogonal multi-angle queries so survey doesn't miss synonyms or baselines."""
    base_facets = [
        {"facet": "core", "label_zh": "核心问题与主流方法", "query": domain_query},
        {"facet": "benchmarks", "label_zh": "主流基准测试集与强基线", "query": f"{domain_query} benchmark baseline evaluation"},
        {"facet": "survey_theory", "label_zh": "综述与理论瓶颈分析", "query": f"{domain_query} survey limitation analysis"},
    ]
    if not use_llm:
        return base_facets

    backend, provider, model = parse_model_spec(model_spec, "paseo", "antigravity")
    if backend == "tokenhub" and not is_tokenhub_configured():
        return base_facets

    prompt = (
        "你是一位文献检索专家。为了做**无遗漏、全面饱和式**学术调研，请把以下研究主题拆解为 5~7 个互补的英文学术检索式（facets），"
        "覆盖：① 核心方法与规范术语、② 不同子社区的同义词/替代叫法、③ 经典奠基方法与核心理论、④ 2025-2026 前沿最新变体、"
        "⑤ 评测基准/公开数据集/开源对比基线、⑥ 失效模式/局限性或跨领域迁移方法。\n"
        f"研究主题：{domain_query}\n\n"
        '严格返回 JSON：{"facets": [{"facet": "short_id", "label_zh": "中文维度名", "query": "concise English search query (3-8 words)"}, ...]}'
    )
    try:
        res = run_thinker(prompt, backend=backend, provider=provider, model=model, mode="plan", cwd=cwd, timeout_sec=90)
        parsed = res.parsed_json
        if parsed is None:
            m = re.search(r"\{.*\}", res.raw_output or "", re.S)
            if m:
                parsed = json.loads(m.group(0))
        raw_facets = (parsed or {}).get("facets") or []
        out: list[dict[str, str]] = [{"facet": "core", "label_zh": "原始核心主题", "query": domain_query}]
        seen_q = {domain_query.strip().lower()}
        for f in raw_facets:
            if not isinstance(f, dict):
                continue
            q = str(f.get("query") or "").strip()
            if not q or q.lower() in seen_q:
                continue
            seen_q.add(q.lower())
            out.append(
                {
                    "facet": str(f.get("facet") or f"facet_{len(out)}"),
                    "label_zh": str(f.get("label_zh") or q),
                    "query": q,
                }
            )
            if len(out) >= 7:
                break
        return out if len(out) >= 2 else base_facets
    except Exception:
        return base_facets


def collect_comprehensive_corpus(
    domain_query: str,
    *,
    facets: list[dict[str, str]],
    page_size: int = 40,
    max_pages_per_facet: int = 4,
    min_novelty_ratio: float = 0.15,
    safety_cap: int = 350,
    enable_snowball: bool = True,
    arxiv_fn=None,
    openalex_fn=None,
    fetch_ids_fn=None,
    citing_fn=None,
) -> dict[str, Any]:
    """Saturation-driven multi-pass retrieval across arXiv + OpenAlex + 1-hop citation snowballing.

    Does NOT stop at an arbitrary small fixed count: continues paginating each facet until marginal
    new unique paper ratio drops below `min_novelty_ratio` (information saturation) or pages exhaust,
    bounded only by `safety_cap`.
    """
    _arxiv = arxiv_fn or search_arxiv
    _oa = openalex_fn or search_openalex_papers
    _by_ids = fetch_ids_fn or fetch_openalex_by_ids
    _citing = citing_fn or fetch_openalex_citing_recent

    corpus: dict[str, dict[str, Any]] = {}
    raw_hits_total = 0
    duplicates_merged = 0
    relevance_filtered = 0
    snowball_added = 0
    source_errors: list[str] = []
    facet_logs: list[dict[str, Any]] = []
    domain_terms = _extract_query_terms(domain_query)

    # Reserve dedicated budget for Pass 3 (citation-graph snowballing) and cap each facet
    # independently so facet #1 can NEVER starve facets #2..#7 or skip snowballing!
    snowball_reserve = min(80, max(30, int(safety_cap * 0.22))) if enable_snowball else 0
    retrieval_cap = max(40, safety_cap - snowball_reserve)
    per_facet_cap = max(20, int(retrieval_cap / max(1, len(facets))) + 8)
    per_source_facet_cap = max(12, (per_facet_cap + 1) // 2)
    min_rel_threshold = 0.28 if len(domain_terms) >= 2 else 0.0

    def _add_paper(p: dict[str, Any], tag: str, facet_terms: list[str], *, bypass_rel: bool = False) -> bool:
        nonlocal duplicates_merged, relevance_filtered
        if not isinstance(p, dict) or not p.get("title"):
            return False
        if p.get("error"):
            if len(source_errors) < 20:
                source_errors.append(str(p.get("error")))
            return False
        rel = _compute_relevance_score(p, domain_terms, facet_terms)
        if not bypass_rel and rel < min_rel_threshold:
            relevance_filtered += 1
            return False
        key = _norm_title(p["title"])
        if not key:
            return False
        if key in corpus:
            duplicates_merged += 1
            ex = corpus[key]
            ex.setdefault("matched_facets", [])
            if tag not in ex["matched_facets"]:
                ex["matched_facets"].append(tag)
            ex["relevance_score"] = max(float(ex.get("relevance_score") or 0.0), round(rel, 3))
            if int(p.get("cited_by_count") or 0) > int(ex.get("cited_by_count") or 0):
                ex["cited_by_count"] = int(p["cited_by_count"])
            if (not ex.get("venue") or ex.get("venue") == "arXiv") and p.get("venue") and p.get("venue") != "arXiv":
                ex["venue"] = p["venue"]
            if len(str(p.get("abstract") or "")) > len(str(ex.get("abstract") or "")):
                ex["abstract"] = p["abstract"]
            if not ex.get("openalex_id") and p.get("openalex_id"):
                ex["openalex_id"] = p["openalex_id"]
            if not ex.get("arxiv_id") and p.get("arxiv_id"):
                ex["arxiv_id"] = p["arxiv_id"]
            if not ex.get("pdf_url") and p.get("pdf_url"):
                ex["pdf_url"] = p["pdf_url"]
            if not ex.get("referenced_works") and p.get("referenced_works"):
                ex["referenced_works"] = p["referenced_works"]
            return False
        rec = dict(p)
        rec["matched_facets"] = [tag]
        rec["relevance_score"] = round(rel, 3)
        corpus[key] = rec
        return True

    # Pass 1 & 2: Multi-facet quota-balanced saturation across OpenAlex (relevance/cited/recent) + arXiv (relevance/recent)
    for f_obj in facets:
        if len(corpus) >= retrieval_cap:
            break
        fname = f_obj["facet"]
        fq = f_obj["query"]
        fterms = _extract_query_terms(fq)
        f_added = 0
        f_oa_added = 0
        f_ax_added = 0
        f_pages = 0
        stop_reason = "exhausted"

        # 1A. OpenAlex: relevance + classics (cited_by_count:desc) + recent (publication_date:desc)
        for sort_mode in ("relevance_score:desc", "cited_by_count:desc", "publication_date:desc"):
            if f_oa_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                break
            for pg in range(1, max(1, min(max_pages_per_facet, 2)) + 1):
                if f_oa_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                    stop_reason = "facet_quota" if len(corpus) < retrieval_cap else "retrieval_cap"
                    break
                extra_f = "publication_year:>2023" if sort_mode == "publication_date:desc" else ""
                batch = _oa(fq, max_results=page_size, page=pg, sort=sort_mode, extra_filter=extra_f)
                for b in batch:
                    if isinstance(b, dict) and b.get("error") and len(source_errors) < 20:
                        source_errors.append(f"{fname}:oa:{b['error']}")
                valid_batch = [b for b in batch if isinstance(b, dict) and not b.get("error") and b.get("title")]
                raw_hits_total += len(valid_batch)
                f_pages += 1
                if not valid_batch:
                    break
                added_pg = 0
                for item in valid_batch:
                    if f_oa_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                        break
                    if _add_paper(item, f"{fname}:oa:{sort_mode.split(':')[0]}", fterms):
                        added_pg += 1
                        f_added += 1
                        f_oa_added += 1
                novelty_ratio = added_pg / max(1, len(valid_batch))
                if novelty_ratio < min_novelty_ratio:
                    stop_reason = f"saturated({novelty_ratio:.2f}<{min_novelty_ratio})"
                    break
                if len(valid_batch) < max(5, page_size // 2):
                    break

        # 1B. arXiv: relevance FIRST, then strict boolean submittedDate
        for sort_by in ("relevance", "submittedDate"):
            if f_ax_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                break
            for pg in range(max(1, min(max_pages_per_facet, 2))):
                if f_ax_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                    stop_reason = "facet_quota" if len(corpus) < retrieval_cap else "retrieval_cap"
                    break
                batch = _arxiv(fq, max_results=page_size, start=pg * page_size, sort_by=sort_by)
                for b in batch:
                    if isinstance(b, dict) and b.get("error") and len(source_errors) < 20:
                        source_errors.append(f"{fname}:arxiv:{b['error']}")
                valid_batch = [b for b in batch if isinstance(b, dict) and not b.get("error") and b.get("title")]
                raw_hits_total += len(valid_batch)
                f_pages += 1
                if not valid_batch:
                    break
                added_pg = 0
                for item in valid_batch:
                    if f_ax_added >= per_source_facet_cap or f_added >= per_facet_cap or len(corpus) >= retrieval_cap:
                        break
                    if _add_paper(item, f"{fname}:arxiv:{sort_by}", fterms):
                        added_pg += 1
                        f_added += 1
                        f_ax_added += 1
                novelty_ratio = added_pg / max(1, len(valid_batch))
                if novelty_ratio < min_novelty_ratio:
                    stop_reason = f"saturated({novelty_ratio:.2f}<{min_novelty_ratio})"
                    break
                if len(valid_batch) < max(5, page_size // 2):
                    break
                if arxiv_fn is None:
                    time.sleep(0.35)

        facet_logs.append(
            {
                "facet": fname,
                "label_zh": f_obj.get("label_zh", fname),
                "query": fq,
                "pages_fetched": f_pages,
                "unique_added": f_added,
                "oa_added": f_oa_added,
                "arxiv_added": f_ax_added,
                "stop_reason": stop_reason,
            }
        )

    # Pass 3: 1-hop Citation-Graph Snowballing (guaranteed dedicated snowball_reserve budget!)
    if enable_snowball and corpus and len(corpus) < safety_cap:
        ref_counter: Counter[str] = Counter()
        for p in corpus.values():
            for rid in p.get("referenced_works") or []:
                ref_counter[rid] += 1
        co_cited = [rid for rid, cnt in ref_counter.most_common(35) if cnt >= 2]
        if co_cited:
            bw_works = _by_ids(co_cited)
            raw_hits_total += len(bw_works)
            for w in bw_works:
                if len(corpus) >= safety_cap:
                    break
                if _add_paper(w, "snowball:backward_classic", domain_terms, bypass_rel=True):
                    snowball_added += 1

        oa_seeds = sorted(
            [p for p in corpus.values() if p.get("openalex_id")],
            key=lambda x: (float(x.get("relevance_score") or 0.0), int(x.get("cited_by_count") or 0)),
            reverse=True,
        )[:4]
        for seed in oa_seeds:
            if len(corpus) >= safety_cap:
                break
            fw_works = _citing(str(seed["openalex_id"]), min_year=2024, per_page=30)
            raw_hits_total += len(fw_works)
            for w in fw_works:
                if len(corpus) >= safety_cap:
                    break
                if _add_paper(w, f"snowball:forward_citing:{seed['openalex_id']}", domain_terms):
                    snowball_added += 1

    all_papers = sorted(
        corpus.values(),
        key=lambda x: (float(x.get("relevance_score") or 0.0), len(x.get("matched_facets") or []), int(x.get("cited_by_count") or 0)),
        reverse=True,
    )
    year_hist = Counter(str(p.get("year") or "unknown") for p in all_papers)
    venue_hist = Counter(str(p.get("venue") or "").strip() for p in all_papers if str(p.get("venue") or "").strip() and str(p.get("venue")).strip() != "arXiv")

    return {
        "papers": all_papers,
        "stats": {
            "facets_count": len(facets),
            "facets_executed": len(facet_logs),
            "facet_logs": facet_logs,
            "raw_hits_total": raw_hits_total,
            "unique_papers_total": len(all_papers),
            "duplicates_merged": duplicates_merged,
            "relevance_filtered": relevance_filtered,
            "snowball_added": snowball_added,
            "source_errors_count": len(source_errors),
            "source_errors_sample": source_errors[:5],
            "min_novelty_ratio": min_novelty_ratio,
            "safety_cap": safety_cap,
            "per_facet_cap": per_facet_cap,
            "year_distribution": dict(sorted(year_hist.items(), reverse=True)[:12]),
            "top_venues": dict(venue_hist.most_common(12)),
        },
    }


def compute_venue_author_overlap_reference(venue_query: str, recent_years: tuple[int, int] = (2024, 2025)) -> dict[str, Any]:
    """Compute recent author overlap ratio from OpenAlex strictly as a reference metric (NOT a hard rejection rule)."""
    by_year: dict[int, set[str]] = {}
    paper_counts: dict[int, int] = {}
    for yr in recent_years:
        url = (
            "https://api.openalex.org/works?search="
            + urllib.parse.quote(venue_query)
            + f"&filter=publication_year:{yr}&per-page=50"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "research-engine-radar/2.0"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            works = data.get("results") or []
            paper_counts[yr] = len(works)
            authors: set[str] = set()
            for w in works:
                for a in w.get("authorships") or []:
                    aid = (a.get("author") or {}).get("id")
                    if aid:
                        authors.add(aid)
            by_year[yr] = authors
        except Exception:
            by_year[yr] = set()
            paper_counts[yr] = 0

    y0, y1 = recent_years
    a0, a1 = by_year.get(y0, set()), by_year.get(y1, set())
    overlap = len(a0 & a1)
    ratio = round(overlap / len(a1), 3) if a1 else None
    return {
        "venue_query": venue_query,
        "years": [y0, y1],
        "sample_papers": paper_counts,
        "unique_authors": {str(y0): len(a0), str(y1): len(a1)},
        "returning_authors": overlap,
        "returning_author_ratio_ref": ratio,
        "note": "仅作社区熟面孔参考信息（不含未录用投稿分母，不可直接等同于新人录用率）。",
    }


def _stratify_corpus_for_synthesis(papers: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Select broad, non-redundant strata from the full corpus so the LLM sees classics, cutting-edge, benchmarks, and snowball hits."""
    def _compact(p: dict[str, Any]) -> dict[str, Any]:
        return {
            "title": p.get("title"),
            "year": p.get("year"),
            "venue": p.get("venue"),
            "cited": p.get("cited_by_count", 0),
            "facets": p.get("matched_facets", [])[:4],
            "abstract": str(p.get("abstract") or "")[:320],
        }

    classics = sorted(papers, key=lambda x: int(x.get("cited_by_count") or 0), reverse=True)[:20]
    recent = sorted(
        [p for p in papers if (p.get("year") or 0) >= 2024],
        key=lambda x: (str(x.get("published") or ""), int(x.get("cited_by_count") or 0)),
        reverse=True,
    )[:25]
    snowball = [p for p in papers if any("snowball:" in f for f in (p.get("matched_facets") or []))][:15]
    multi_facet = sorted(papers, key=lambda x: (len(x.get("matched_facets") or []), int(x.get("cited_by_count") or 0)), reverse=True)[:20]
    return {
        "seminal_classics": [_compact(p) for p in classics],
        "recent_frontier": [_compact(p) for p in recent],
        "citation_snowball_discoveries": [_compact(p) for p in snowball],
        "cross_facet_core": [_compact(p) for p in multi_facet],
    }


def run_domain_radar(
    domain_query: str,
    output_dir: Path,
    *,
    model_spec: str = "antigravity:gemini-4-neon",
    max_arxiv: int = 0,  # 0 = adaptive saturation mode (NO fixed small limit!); >0 keeps legacy fast-test cap
    max_openalex: int = 0,
    min_novelty_ratio: float = 0.15,
    safety_cap: int = 350,
    offline_only: bool = False,
) -> dict[str, Any]:
    """Run Stage 0 comprehensive saturation-driven survey, then match suitable venues, outputting pure-Chinese reports."""
    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    # Support explicit fast-test caps if caller passed tiny max_arxiv/max_openalex; otherwise full adaptive saturation!
    fast_cap_mode = (max_arxiv > 0 or max_openalex > 0)
    if offline_only:
        facets = expand_research_facets(domain_query, use_llm=False)
        all_papers: list[dict[str, Any]] = []
        stats: dict[str, Any] = {
            "facets_count": len(facets),
            "facet_logs": [],
            "raw_hits_total": 0,
            "unique_papers_total": 0,
            "duplicates_merged": 0,
            "snowball_added": 0,
            "year_distribution": {},
            "top_venues": {},
        }
    elif fast_cap_mode:
        facets = [{"facet": "core", "label_zh": "快速核验检索", "query": domain_query}]
        ax = search_arxiv(domain_query, max_results=max(1, max_arxiv or 10))
        oa = search_openalex_papers(domain_query, max_results=max(1, max_openalex or 10))
        all_papers = [p for p in (ax + oa) if isinstance(p, dict) and not p.get("error") and p.get("title")]
        venue_hist = Counter(str(p.get("venue") or "").strip() for p in all_papers if str(p.get("venue") or "").strip() and str(p.get("venue")).strip() != "arXiv")
        stats = {
            "facets_count": 1,
            "facet_logs": [{"facet": "core", "query": domain_query, "unique_added": len(all_papers), "stop_reason": "fast_cap_mode"}],
            "raw_hits_total": len(all_papers),
            "unique_papers_total": len(all_papers),
            "duplicates_merged": 0,
            "snowball_added": 0,
            "year_distribution": dict(Counter(str(p.get("year") or "unknown") for p in all_papers)),
            "top_venues": dict(venue_hist.most_common(10)),
        }
    else:
        facets = expand_research_facets(domain_query, model_spec="codex:gpt-6.2-astra", use_llm=True, cwd=str(out))
        collected = collect_comprehensive_corpus(
            domain_query,
            facets=facets,
            page_size=40,
            max_pages_per_facet=4,
            min_novelty_ratio=min_novelty_ratio,
            safety_cap=safety_cap,
            enable_snowball=True,
        )
        all_papers = collected["papers"]
        stats = collected["stats"]

    arxiv_papers = [p for p in all_papers if p.get("source") == "arxiv"]
    cited_papers = [p for p in all_papers if p.get("source") == "openalex"]

    top_venues = list((stats.get("top_venues") or {}).keys())[:6]
    venue_refs = (
        [compute_venue_author_overlap_reference(v) for v in top_venues[:4]]
        if (not offline_only and top_venues)
        else []
    )

    corpus_full_path = out / "corpus_full.json"
    corpus_stats_path = out / "corpus_stats.json"
    corpus_full_path.write_text(json.dumps(all_papers, ensure_ascii=False, indent=2), encoding="utf-8")
    corpus_stats_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    strata = _stratify_corpus_for_synthesis(all_papers)
    raw_payload = {
        "generated_at": now_iso(),
        "domain_query": domain_query,
        "survey_mode": "fast_cap" if fast_cap_mode else "adaptive_saturation_multipass",
        "facets": facets,
        "coverage_stats": stats,
        "stratified_samples": strata,
        "arxiv_recent": arxiv_papers[:30],
        "openalex_high_impact": sorted(cited_papers, key=lambda x: int(x.get("cited_by_count") or 0), reverse=True)[:30],
        "discovered_venues_ref": venue_refs,
    }
    (out / "radar_raw.json").write_text(json.dumps(raw_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    report_md = ""
    if not offline_only:
        prompt = (
            "你是一位资深跨领域科研顾问，严格遵循「先全面饱和调研领域、再选会议」原则，用纯中文大白话输出深度全景调研报告。\n"
            "注意：本次已采用**多维度自动拆词 + 饱和翻页 + 引文图前后滚雪球**完成全面检索（非固定几篇样本），请你充分利用全量统计与各分层代表作做系统性归纳。\n"
            "不要堆砌晦涩黑话，让非本领域读者 3 分钟内看清全景、真痛点、必对基线和切入机会。\n\n"
            f"调研主题：{domain_query}\n"
            f"全面检索覆盖与饱和度统计：{json.dumps(stats, ensure_ascii=False)}\n\n"
            f"全语料分层代表作（奠基经典 / 2024-2026前沿 / 引文滚雪球补漏 / 多维高频核心）：\n"
            f"{json.dumps(strata, ensure_ascii=False)[:14000]}\n\n"
            f"候选会议参考统计（仅作参考）：\n{json.dumps(venue_refs, ensure_ascii=False)}\n\n"
            "请按以下 6 个纯中文小节输出 Markdown 报告：\n"
            "1. **本次全面调研覆盖面与饱和度审计**（检索了哪些子维度、总命中/去重/引文滚雪球补漏篇数、年份与主流发表去向分布）\n"
            "2. **一句话大白话看懂领域全景与技术流派图谱**（把已有工作聚成清晰流派，点出哪些方向已卷死别碰、哪些真痛点卡住了整个社区）\n"
            "3. **必须正面对比的完整基线、公开代码与测试集清单**（含外部论文基线与常见评测口径陷阱）\n"
            "4. **3 个最值得切入的具体研究机会**（核心直觉、属于「搜索演化模式」还是「洞察反证模式」、首轮如何快速出信号、什么结果算失败止损）\n"
            "5. **后置匹配的候选会议/期刊建议**（1 个主投 + 2 个备选，说明风格偏好与投稿注意事项）\n"
            "6. **给人类拍板的 3 个关键问题（Gate 0）**\n"
        )
        backend, provider, model = parse_model_spec(model_spec, "paseo", "antigravity")
        if backend == "tokenhub" and not is_tokenhub_configured():
            backend, provider, model = "codex", "codex", "gpt-6.2-astra"
        try:
            res = run_thinker(prompt, backend=backend, provider=provider, model=model, cwd=str(out), timeout_sec=240)
            report_md = res.raw_output.strip()
        except Exception as exc:
            # Auto-fallback to GPT-6.2 Astra direct CLI if Paseo/Neon daemon transiently times out
            try:
                res2 = run_thinker(prompt, backend="codex", provider="codex", model="gpt-6.2-astra", cwd=str(out), timeout_sec=240)
                report_md = res2.raw_output.strip()
            except Exception as exc2:
                report_md = (
                    f"# 领域全面调研摘要（{domain_query}）\n\n"
                    f"> 模型综合调用失败（主模型: {exc}；回退 Astra: {exc2}），全量去重文献与饱和度统计已完整保留至 `corpus_full.json` 与 `radar_raw.json`。\n"
                )

    if not report_md:
        lines = [
            f"# 领域全面饱和调研与会议匹配报告：{domain_query}",
            "",
            f"- 抓取时间：{now_iso()}",
            f"- 检索维度数：{stats['facets_count']}；总命中：{stats['raw_hits_total']}；去重后唯一文献：**{stats['unique_papers_total']} 篇**（含引文滚雪球补漏 {stats['snowball_added']} 篇）",
            f"- arXiv 文献数：{len(arxiv_papers)}；OpenAlex 文献数：{len(cited_papers)}",
            f"- 自然匹配到的候选会议/期刊：{', '.join(top_venues) if top_venues else '待补充'}",
        ]
        report_md = "\n".join(lines)

    report_path = out / "domain_radar_report.md"
    report_path.write_text(report_md, encoding="utf-8")
    return {
        "domain_query": domain_query,
        "survey_mode": "fast_cap" if fast_cap_mode else "adaptive_saturation_multipass",
        "report_md": str(report_path),
        "raw_json": str(out / "radar_raw.json"),
        "corpus_full_json": str(corpus_full_path),
        "corpus_stats_json": str(corpus_stats_path),
        "total_unique_papers": len(all_papers),
        "snowball_count": int(stats.get("snowball_added") or 0),
        "facets_used": len(facets),
        "arxiv_count": len(arxiv_papers),
        "openalex_count": len(cited_papers),
        "discovered_venues": top_venues,
    }
