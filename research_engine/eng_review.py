"""Deterministic 3-Model Independent Engineering Code Review Gate (核心工程三模型并发严审门禁).

Aligned strictly with the 3-model allowlist (2026-12-05):
1. `codex:gpt-6.2-astra`           — Math, logic, concurrency, edge-case & numerical integrity
2. `antigravity:claude-opus-5-5`   — Architecture, physics honesty, URDF/API contract & silent cheats
   (auto-falls back to `claude:claude-opus-5-5` inside `run_thinker` if quota/error occurs)
3. `antigravity:gemini-4-neon`     — End-to-end execution path, runtime pitfalls, visual/test coverage

Fail-closed with anti-thrashing convergence policy:
- Runs 0-token static Python syntax + red-flag check first.
- Prioritizes core production code over bulky unit-test diffs when building context.
- Dispatches all 3 reviewers in parallel (read-only), inspecting both code integrity and product/visual/physics substance.
- Round 1 (< max_rounds): approves when static syntax == 0 AND valid_reviewers >= 2 AND P0 == 0 AND P1 == 0.
- Convergence round (>= max_rounds, default 2): blocks ONLY on P0 or consensus P1 (>=2 reviewers on same file);
  isolated single-reviewer non-fatal P1 items are logged to `deferred_p1_issues` instead of looping endlessly.
- Writes pure-Chinese `eng_review_report.md` + machine-readable `eng_review_verdict.json`.
"""
from __future__ import annotations

import ast
import concurrent.futures
import inspect
import json
import py_compile
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .thinker import extract_json_block, parse_model_spec, run_thinker

BJ_TZ = timezone(timedelta(hours=8))

DEFAULT_ENG_REVIEWERS: tuple[tuple[str, str], ...] = (
    ("codex:gpt-6.2-astra", "逻辑正确性、数值边界、并发竞态与资源泄漏审计"),
    ("antigravity:claude-opus-5-5", "核心需求第一性原理对齐、架构解耦/防补丁债、物理真实性与机械/URDF 红线审计"),
    ("antigravity:gemini-4-neon", "端到端真实路径、运行环境坑、测试充分性与视觉验收审计"),
)

MAX_DIFF_CHARS = 42000
MAX_TEST_DIFF_CHARS = 6000
MAX_FILE_CHARS = 8000
CODE_SUFFIXES = frozenset({
    ".py", ".go", ".ts", ".tsx", ".js", ".mjs", ".rs", ".cpp", ".cc", ".h", ".hpp",
    ".cu", ".sh", ".ps1", ".yaml", ".yml", ".toml", ".json", ".urdf", ".xml", ".mjcf",
})
MECH_SUFFIXES = frozenset({".urdf", ".xacro", ".mjcf", ".usd", ".usda"})


def _is_test_path(rel: str) -> bool:
    norm = rel.replace("\\", "/").lower()
    base = Path(norm).name
    return norm.startswith("tests/") or "/tests/" in norm or base.startswith("test_") or base.endswith("_test.py")


def _now_bj() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S UTC+8")


def _is_git_repo(repo_dir: Path) -> bool:
    p = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
    return p.returncode == 0 and p.stdout.strip().lower() == "true"


def _resolve_diff_base(root: Path, base_ref: str) -> str:
    """Resolve merge-base for non-HEAD refs so parallel worktrees never see unrelated main commits as deletions."""
    ref = (base_ref or "HEAD").strip()
    if not ref or ref == "HEAD":
        return "HEAD"
    mb = subprocess.run(
        ["git", "-C", str(root), "merge-base", ref, "HEAD"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if mb.returncode == 0 and mb.stdout.strip():
        return mb.stdout.strip()
    return ref


def _list_untracked_files(root: Path) -> list[str]:
    """List all untracked files recursively (including inside newly created directories)."""
    st = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "-uall", "-z"],
        capture_output=True,
        timeout=15,
    )
    if st.returncode != 0 or not st.stdout:
        return []
    out: list[str] = []
    for raw_entry in st.stdout.split(b"\x00"):
        if not raw_entry:
            continue
        entry = raw_entry.decode("utf-8", errors="surrogateescape")
        if entry.startswith("?? "):
            rel = entry[3:]
            if rel:
                out.append(rel)
    return out


def collect_review_context(
    target_dir: Path,
    *,
    base_ref: str = "HEAD",
    explicit_files: list[str] | None = None,
) -> dict[str, Any]:
    root = Path(target_dir).resolve()
    changed_files: list[str] = []
    diff_chunks: list[str] = []
    effective_base = base_ref

    if explicit_files:
        for rel in explicit_files:
            fp = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
            if not fp.is_file():
                continue
            disp = fp.relative_to(root).as_posix() if str(fp).startswith(str(root)) else str(fp)
            changed_files.append(disp)
            txt = fp.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
            diff_chunks.append(f"=== FILE: {disp} ===\n{txt}")
    elif _is_git_repo(root):
        effective_base = _resolve_diff_base(root, base_ref)
        nf = subprocess.run(["git", "-C", str(root), "diff", "--name-only", effective_base], capture_output=True, text=True, timeout=15)
        tracked_changed = [x.strip() for x in nf.stdout.splitlines() if x.strip()] if nf.returncode == 0 else []
        changed_files.extend(tracked_changed)
        core_tracked = [f for f in tracked_changed if not _is_test_path(f)]
        test_tracked = [f for f in tracked_changed if _is_test_path(f)]
        if core_tracked:
            d_core = subprocess.run(["git", "-C", str(root), "diff", effective_base, "--", *core_tracked], capture_output=True, text=True, timeout=20)
            if d_core.returncode == 0 and d_core.stdout.strip():
                diff_chunks.append(d_core.stdout)
        untracked_test_chunks: list[str] = []
        for rel in _list_untracked_files(root):
            fp = root / rel
            if fp.is_file() and fp.suffix.lower() in CODE_SUFFIXES:
                changed_files.append(rel)
                txt = fp.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
                chunk = f"+++ new file: {rel}\n{txt}"
                if _is_test_path(rel):
                    untracked_test_chunks.append(chunk)
                else:
                    diff_chunks.append(chunk)
        test_chunks: list[str] = []
        if test_tracked:
            d_test = subprocess.run(["git", "-C", str(root), "diff", effective_base, "--", *test_tracked], capture_output=True, text=True, timeout=20)
            if d_test.returncode == 0 and d_test.stdout.strip():
                test_chunks.append(d_test.stdout)
        test_chunks.extend(untracked_test_chunks)
        if test_chunks:
            test_blob = "\n\n".join(test_chunks)
            if len(test_blob) > MAX_TEST_DIFF_CHARS:
                test_blob = test_blob[:MAX_TEST_DIFF_CHARS] + "\n...[TEST DIFF TRUNCATED TO PRESERVE CORE CODE CONTEXT]..."
            diff_chunks.append(test_blob)
    else:
        for fp in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and ".git" not in p.parts):
            if fp.suffix.lower() not in CODE_SUFFIXES:
                continue
            rel = fp.relative_to(root).as_posix()
            changed_files.append(rel)
            if len(diff_chunks) < 12:
                txt = fp.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
                diff_chunks.append(f"=== FILE: {rel} ===\n{txt}")

    changed_files = sorted(set(changed_files))
    # Static Layer-1 Python syntax & mechanical red-flag check
    syntax_errors: list[str] = []
    static_warnings: list[str] = []
    for rel in changed_files:
        fp = (root / rel) if not Path(rel).is_absolute() else Path(rel)
        if not fp.is_file():
            continue
        if fp.suffix.lower() in MECH_SUFFIXES:
            static_warnings.append(f"改动涉及机械/场景结构文件 `{rel}`，请核实未擅自修改真实 URDF/机械尺寸。")
        if fp.suffix.lower() == ".py":
            try:
                src = fp.read_text(encoding="utf-8")
                ast.parse(src, filename=str(fp))
                py_compile.compile(str(fp), doraise=True)
            except SyntaxError as exc:
                syntax_errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
            except py_compile.PyCompileError as exc:
                syntax_errors.append(f"{rel}: {exc.msg}")
            except Exception as exc:
                static_warnings.append(f"{rel}: static read warning ({exc})")

    combined = "\n\n".join(diff_chunks)
    truncated = len(combined) > MAX_DIFF_CHARS
    if truncated:
        combined = combined[:MAX_DIFF_CHARS] + f"\n\n...[DIFF TRUNCATED AT {MAX_DIFF_CHARS} CHARS]..."

    return {
        "target_dir": str(root),
        "base_ref": base_ref,
        "effective_base": effective_base,
        "changed_files": changed_files,
        "diff_text": combined,
        "diff_truncated": truncated,
        "syntax_errors": syntax_errors,
        "static_warnings": static_warnings,
    }


def _build_review_prompt(
    ctx: dict[str, Any],
    focus: str,
    requirement: str,
    lens: str,
    model_spec: str,
    *,
    review_round: int = 1,
    max_rounds: int = 2,
    artifact_summary: str = "",
) -> str:
    files_list = "\n".join(f"- {f}" for f in (ctx["changed_files"][:60] or ["(无改动文件)"]))
    req_block = (
        f"## 核心业务/物理/视觉需求（用于检验是否偏离本质需求或陷入补丁债）\n{requirement}\n\n"
        if requirement.strip()
        else ""
    )
    art_block = (
        f"## 本次交付物与视觉/实测证据摘要（必须核验产品实质是否达标）\n{artifact_summary.strip()}\n\n"
        if artifact_summary.strip()
        else ""
    )
    round_note = (
        f"当前为第 **{review_round}/{max_rounds}** 轮审查。"
        + (
            "本轮为**收敛轮**：只把确定性崩溃、物理/视觉本质造假或核心路径硬缺陷标为 P0/P1；严禁为边缘参数校验、HTTP 状态码细节或 mock 单测写法阻断发布。"
            if review_round >= max_rounds
            else "严禁把 mock 单测写法、非核心边缘校验、代码风格或过度防御建议标为 P1（一律归 P2），避免引发多轮返工内耗。"
        )
    )
    return (
        f"你现在担任核心工程代码独立红队审查员（模型：`{model_spec}`，专项视角：**{lens}**）。\n"
        "严禁修改任何文件，严禁客套夸奖，只报有源码/产物依据的真实问题。\n"
        f"{round_note}\n\n"
        f"## 审查目标目录\n`{ctx['target_dir']}`\n\n"
        f"{req_block}"
        f"{art_block}"
        f"## 本次改动重点与验收要求\n{focus or '常规核心工程代码正确性、物理真实性、视觉保真度、并发安全与端到端完整验收审查'}\n\n"
        f"## 涉及文件清单（共 {len(ctx['changed_files'])} 个）\n{files_list}\n\n"
        "## 严重程度分级标准（严格执行，禁止滥标 P1）\n"
        "- **P0（阻断发布）**：确定性崩溃、数据损坏/静默丢失、隐形物理作弊/假动力学、擅改真实 URDF/机械结构尺寸、评测口径漂移/数据泄漏、安全漏洞或越权操作禁用 GPU、**核心产品实质假交付（例如要求照片级/3DGS 渲染却退化为无贴图灰模或极简空盒占位）**。\n"
        "- **P1（仅限真实核心缺陷）**：主路径业务逻辑错误、并发竞态/GPU 租约或进程泄漏、明显治标不治本的架构偏航。**以下内容严禁标为 P1（必须归 P2）**：mock/stub 测试写法、极端边缘非法输入校验、非关键 HTTP 状态码细化、命名/注释/风格偏好。\n"
        "- **P2（建议改进，不阻断）**：边缘防御校验、单测补强、轻量重构与可读性建议。\n"
        "- **反代码膨胀与复用红线（写入 `rethink_flags`）**：若发现手写数千行确定性正则路由替代 LLM/VLM Agent、未复用本机/集群已有成熟管线或资产、或单测/防御代码明显喧宾夺主，请写入 `rethink_flags`。\n\n"
        "## 待审代码 / Git Diff\n```diff\n"
        f"{ctx['diff_text'] or '(空 diff)'}\n"
        "```\n\n"
        "## 输出格式（必须严格返回以下 JSON 代码块，用纯中文填写）\n"
        "```json\n"
        "{\n"
        '  "verdict": "PASS 或 BLOCK（仅当存在真实 P0 或主路径核心 P1 时填 BLOCK）",\n'
        '  "summary_zh": "2-3 句直白客观结论",\n'
        '  "p0_issues": [{"file": "路径:行号", "issue": "问题", "why": "后果", "fix": "精准修法"}],\n'
        '  "p1_issues": [{"file": "路径:行号", "issue": "问题", "why": "后果", "fix": "精准修法"}],\n'
        '  "p2_notes": ["非阻断建议"],\n'
        '  "rethink_flags": ["如发现架构偏离核心需求、未复用现成资产/管线或过度防御代码膨胀，指出应如何瘦身；无则空数组"],\n'
        '  "confirmed_ok": ["已核实无问题的关键点"]\n'
        "}\n"
        "```\n"
    )


def _run_one_reviewer(
    model_spec: str,
    lens: str,
    ctx: dict[str, Any],
    *,
    focus: str,
    requirement: str,
    timeout_sec: int,
    offline_demo: bool,
    review_round: int = 1,
    max_rounds: int = 2,
    artifact_summary: str = "",
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if offline_demo:
        return {
            "reviewer": model_spec,
            "lens": lens,
            "ok": True,
            "verdict": "PASS",
            "summary_zh": f"[offline-demo] `{model_spec}` 模拟静态+逻辑+需求对齐核查通过（round {review_round}/{max_rounds}），0 个 P0/P1。",
            "p0_issues": [],
            "p1_issues": [],
            "p2_notes": [],
            "rethink_flags": [],
            "confirmed_ok": [f"已核查 {len(ctx['changed_files'])} 个文件（offline-demo 模式）"],
            "error": "",
        }
    runner = thinker_fn or run_thinker
    backend, provider, model = parse_model_spec(model_spec, "paseo", "antigravity")
    prompt = _build_review_prompt(
        ctx,
        focus,
        requirement,
        lens,
        model_spec,
        review_round=review_round,
        max_rounds=max_rounds,
        artifact_summary=artifact_summary,
    )
    try:
        call_kwargs: dict[str, Any] = {
            "backend": backend,
            "provider": provider,
            "model": model,
            "mode": "full-access",
            "cwd": ctx["target_dir"],
            "timeout_sec": timeout_sec,
        }
        try:
            sig = inspect.signature(runner)
            if "read_only" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                call_kwargs["read_only"] = True
        except Exception:
            pass
        res = runner(prompt, **call_kwargs)
        parsed = res.parsed_json or extract_json_block(res.raw_output or "")
        if not isinstance(parsed, dict):
            return {
                "reviewer": res.model_id or model_spec,
                "lens": lens,
                "ok": False,
                "verdict": "ERROR",
                "summary_zh": "审查模型未返回合法 JSON 结论。",
                "p0_issues": [],
                "p1_issues": [],
                "p2_notes": [],
                "rethink_flags": [],
                "confirmed_ok": [],
                "error": (res.raw_output or "empty output")[:300],
            }
        p0 = list(parsed.get("p0_issues") or [])
        p1 = list(parsed.get("p1_issues") or [])
        verdict = "BLOCK" if (p0 or p1 or str(parsed.get("verdict") or "").upper() == "BLOCK") else "PASS"
        return {
            "reviewer": res.model_id or model_spec,
            "lens": lens,
            "ok": True,
            "verdict": verdict,
            "summary_zh": str(parsed.get("summary_zh") or "").strip(),
            "p0_issues": p0,
            "p1_issues": p1,
            "p2_notes": list(parsed.get("p2_notes") or []),
            "rethink_flags": list(parsed.get("rethink_flags") or []),
            "confirmed_ok": list(parsed.get("confirmed_ok") or []),
            "error": "",
        }
    except Exception as exc:
        return {
            "reviewer": model_spec,
            "lens": lens,
            "ok": False,
            "verdict": "ERROR",
            "summary_zh": f"审查调用异常：{exc}",
            "p0_issues": [],
            "p1_issues": [],
            "p2_notes": [],
            "rethink_flags": [],
            "confirmed_ok": [],
            "error": str(exc)[:300],
        }


def _issue_file_key(item: dict[str, Any], known_files: list[str] | None = None) -> str:
    raw = str(item.get("file") or "").strip().strip("`\"' ")
    raw = re.sub(r"\s*\([^)]*\)\s*$", "", raw).strip()
    raw = raw.split(":")[0].replace("\\", "/").lstrip("./").strip().strip("`\"' ")
    low = raw.lower()
    if not low:
        return ""
    if known_files:
        norm_known = [f.replace("\\", "/").lstrip("./").lower() for f in known_files]
        if low in norm_known:
            return low
        suffix_hits = [kf for kf in norm_known if kf.endswith("/" + low) or kf == low]
        if len(suffix_hits) == 1:
            return suffix_hits[0]
        base = Path(low).name
        base_hits = [kf for kf in norm_known if Path(kf).name == base]
        if len(base_hits) == 1:
            return base_hits[0]
    return low


def _partition_convergence_p1(
    all_p1: list[dict[str, Any]],
    known_files: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """In convergence round (>= max_rounds), only P1s flagged by >=2 independent reviewers on the same file block."""
    reviewers_by_file: dict[str, set[str]] = {}
    for it in all_p1:
        fkey = _issue_file_key(it, known_files=known_files)
        if fkey:
            reviewers_by_file.setdefault(fkey, set()).add(str(it.get("reviewer") or ""))
    blocking: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    for it in all_p1:
        fkey = _issue_file_key(it, known_files=known_files)
        if fkey and len(reviewers_by_file.get(fkey, set())) >= 2:
            blocking.append(it)
        else:
            deferred.append(it)
    return blocking, deferred


def run_engineering_review(
    target_dir: Path,
    *,
    base_ref: str = "HEAD",
    explicit_files: list[str] | None = None,
    focus: str = "",
    requirement: str = "",
    output_dir: Path | None = None,
    timeout_sec: int = 480,
    offline_demo: bool = False,
    review_round: int = 1,
    max_rounds: int = 2,
    artifact_summary: str = "",
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    root = Path(target_dir).resolve()
    review_round = max(1, int(review_round))
    max_rounds = max(1, int(max_rounds))
    convergence_mode = review_round >= max_rounds
    ctx = collect_review_context(root, base_ref=base_ref, explicit_files=explicit_files)

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(DEFAULT_ENG_REVIEWERS)) as pool:
        futs = [
            pool.submit(
                _run_one_reviewer,
                mspec,
                lens,
                ctx,
                focus=focus,
                requirement=requirement,
                timeout_sec=timeout_sec,
                offline_demo=offline_demo,
                review_round=review_round,
                max_rounds=max_rounds,
                artifact_summary=artifact_summary,
                thinker_fn=thinker_fn,
            )
            for mspec, lens in DEFAULT_ENG_REVIEWERS
        ]
        for fut in futs:
            results.append(fut.result())

    valid = [r for r in results if r["ok"]]
    all_p0 = [{"reviewer": r["reviewer"], **x} if isinstance(x, dict) else {"reviewer": r["reviewer"], "issue": str(x)} for r in valid for x in r["p0_issues"]]
    all_p1 = [{"reviewer": r["reviewer"], **x} if isinstance(x, dict) else {"reviewer": r["reviewer"], "issue": str(x)} for r in valid for x in r["p1_issues"]]
    all_rethink = [{"reviewer": r["reviewer"], "flag": str(x)} for r in valid for x in (r.get("rethink_flags") or []) if str(x).strip()]

    if convergence_mode:
        blocking_p1, deferred_p1 = _partition_convergence_p1(all_p1, known_files=ctx["changed_files"])
        approved = (
            len(ctx["syntax_errors"]) == 0
            and len(valid) >= 2
            and len(all_p0) == 0
            and len(blocking_p1) == 0
        )
    else:
        blocking_p1, deferred_p1 = all_p1, []
        approved = (
            len(ctx["syntax_errors"]) == 0
            and len(valid) >= 2
            and len(all_p0) == 0
            and len(blocking_p1) == 0
            and all(r["verdict"] == "PASS" for r in valid)
        )

    out_dir = Path(output_dir).resolve() if output_dir else (root / ".eng_review")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "eng_review_report.md"
    verdict_path = out_dir / "eng_review_verdict.json"

    verdict_obj = {
        "approved": approved,
        "verdict": "PASS" if approved else "BLOCK",
        "review_round": review_round,
        "max_rounds": max_rounds,
        "convergence_mode": convergence_mode,
        "reviewed_at": _now_bj(),
        "target_dir": str(root),
        "requirement": requirement,
        "focus": focus,
        "artifact_summary": artifact_summary,
        "changed_files_count": len(ctx["changed_files"]),
        "changed_files": ctx["changed_files"],
        "static_syntax_errors": ctx["syntax_errors"],
        "static_warnings": ctx["static_warnings"],
        "valid_reviewers": len(valid),
        "total_reviewers": len(results),
        "p0_count": len(all_p0),
        "p1_count": len(all_p1),
        "blocking_p1_count": len(blocking_p1),
        "deferred_p1_count": len(deferred_p1),
        "p0_issues": all_p0,
        "p1_issues": all_p1,
        "blocking_p1_issues": blocking_p1,
        "deferred_p1_issues": deferred_p1,
        "rethink_flags": all_rethink,
        "reviews": results,
        "report_path": str(report_path),
        "verdict_path": str(verdict_path),
    }

    md_lines = [
        f"# 核心工程三模型独立严审报告（{'放行 PASS' if approved else '拦截 BLOCK'} · 第 {review_round}/{max_rounds} 轮{'·收敛轮' if convergence_mode else ''}）",
        "",
        f"- **时间**：{verdict_obj['reviewed_at']}",
        f"- **目标目录**：`{root}`（涉及 `{len(ctx['changed_files'])}` 个文件）",
        f"- **有效审查员**：`{len(valid)}/{len(results)}` ｜ **静态语法错**：`{len(ctx['syntax_errors'])}` ｜ **P0**：`{len(all_p0)}` ｜ **阻断 P1**：`{len(blocking_p1)}` ｜ **延后单模型 P1**：`{len(deferred_p1)}` ｜ **架构重思考信号**：`{len(all_rethink)}`",
        "",
    ]
    if requirement.strip():
        md_lines.extend([f"- **对齐核心需求**：{requirement.strip()}", ""])
    if ctx["syntax_errors"]:
        md_lines.append("## 静态语法错误（阻断）")
        for se in ctx["syntax_errors"]:
            md_lines.append(f"- `{se}`")
        md_lines.append("")
    if ctx["static_warnings"]:
        md_lines.append("## 静态红线提示")
        for sw in ctx["static_warnings"]:
            md_lines.append(f"- {sw}")
        md_lines.append("")

    md_lines.append("## 分模型裁决总览")
    md_lines.append("| 审查模型 | 视角 | 裁决 | P0 | P1 | 摘要 |")
    md_lines.append("|---|---|---|---:|---:|---|")
    for r in results:
        md_lines.append(
            f"| `{r['reviewer']}` | {r['lens']} | `{r['verdict']}` | "
            f"{len(r['p0_issues'])} | {len(r['p1_issues'])} | {r['summary_zh'].replace('|', ' ')} |"
        )
    md_lines.append("")

    if all_p0 or blocking_p1:
        md_lines.append("## 必须修复项（P0 / 阻断 P1）")
        for sev, items in [("P0", all_p0), ("P1-阻断", blocking_p1)]:
            for idx, it in enumerate(items, 1):
                md_lines.append(
                    f"- **[{sev}-{idx}] ({it.get('reviewer')}) `{it.get('file', '-')}`**：{it.get('issue', '')} "
                    f"｜ 后果：{it.get('why', '-')} ｜ 建议修法：{it.get('fix', '-')}"
                )
        md_lines.append("")

    if deferred_p1:
        md_lines.append("## 延后尾项（收敛轮单模型 P1，不阻断放行）")
        for idx, it in enumerate(deferred_p1, 1):
            md_lines.append(
                f"- **[P1-延后-{idx}] ({it.get('reviewer')}) `{it.get('file', '-')}`**：{it.get('issue', '')} "
                f"｜ 后果：{it.get('why', '-')} ｜ 建议修法：{it.get('fix', '-')}"
            )
        md_lines.append("")

    if all_rethink:
        md_lines.append("## 核心需求对齐与架构重思考提示（建议考虑 `eng-rethink`）")
        for rf in all_rethink:
            md_lines.append(f"- (`{rf['reviewer']}`) {rf['flag']}")
        md_lines.append("")

    md_lines.append("## 已核实无问题的关键点")
    for r in valid:
        for ok_item in r.get("confirmed_ok") or []:
            md_lines.append(f"- (`{r['reviewer']}`) {ok_item}")

    report_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    verdict_path.write_text(json.dumps(verdict_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return verdict_obj


def run_engineering_rethink(
    target_dir: Path,
    *,
    requirement: str,
    symptom: str = "",
    explicit_files: list[str] | None = None,
    output_dir: Path | None = None,
    timeout_sec: int = 480,
    offline_demo: bool = False,
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """First-principles engineering architecture rethink anchored on the core requirement."""
    root = Path(target_dir).resolve()
    # Collect lightweight repo map + key docs/files (never dumps giant blobs)
    tree_entries: list[str] = []
    key_snippets: list[str] = []
    if explicit_files:
        for rel in explicit_files:
            fp = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
            if fp.is_file():
                disp = fp.relative_to(root).as_posix() if str(fp).startswith(str(root)) else str(fp)
                tree_entries.append(disp)
                key_snippets.append(f"=== {disp} ===\n{fp.read_text(encoding='utf-8', errors='replace')[:MAX_FILE_CHARS]}")
    else:
        skip_parts = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".eng_review"}
        doc_candidates: list[tuple[int, Path, str]] = []
        code_candidates: list[tuple[int, Path, str]] = []
        for fp in sorted(p for p in root.rglob("*") if p.is_file() and not (skip_parts & set(p.parts))):
            rel = fp.relative_to(root).as_posix()
            if len(tree_entries) < 120:
                tree_entries.append(rel)
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            lname = fp.name.lower()
            if lname.startswith("readme") or "roadmap" in lname or "architecture" in lname:
                doc_candidates.append((-sz, fp, rel))
            elif (
                fp.suffix.lower() in {".py", ".ts", ".go", ".rs", ".cpp"}
                and not _is_test_path(rel)
                and not (lname == "__init__.py" and sz < 400)
                and sz >= 200
            ):
                code_candidates.append((-sz, fp, rel))
        picked_files: list[tuple[Path, str]] = []
        for _, fp, rel in sorted(doc_candidates)[:3]:
            picked_files.append((fp, rel))
        for _, fp, rel in sorted(code_candidates)[:7]:
            picked_files.append((fp, rel))
        for fp, rel in picked_files[:10]:
            key_snippets.append(f"=== {rel} ===\n{fp.read_text(encoding='utf-8', errors='replace')[:3500]}")

    context_blob = "\n\n".join(key_snippets)[:24000]
    rethink_models: tuple[tuple[str, str], ...] = (
        ("antigravity:claude-opus-5-5", "第一性原理需求抽象、删繁就简与架构重设计"),
        ("codex:gpt-6.2-astra", "系统边界、状态机/数据流简洁性与根因解耦"),
        ("antigravity:gemini-4-neon", "端到端最小可行落地路径与低风险迁移方案"),
    )

    def _run_one(mspec: str, lens: str) -> dict[str, Any]:
        if offline_demo:
            return {
                "model": mspec,
                "lens": lens,
                "ok": True,
                "decision": "SIMPLIFY_IN_PLACE",
                "core_requirement_restated": requirement.strip() or "围绕核心业务/物理目标构建轻量可靠系统",
                "patch_debt_diagnosis": f"[offline-demo] `{mspec}` 检查了 {len(tree_entries)} 个路径，识别出可收缩的冗余胶水层。",
                "proposed_architecture": "剥离非核心包装层，保留直通核心数据流与确定性门禁。",
                "what_to_delete": ["历史遗留兜底分支与重复状态同步"],
                "migration_steps": ["冻结当前基线与核心验收用例", "先删冗余层再补端到端回归验收"],
                "error": "",
            }
        prompt = (
            f"你正在主持核心工程的「回归核心需求·第一性原理重思考」（模型：`{mspec}`，视角：**{lens}**）。\n"
            "请跳出局部修补思维，直白客观地审视当前架构是否偏离核心需求、是否越补越重、能否删除中间层或换用更本质的轻量架构。\n\n"
            f"## 工程目录\n`{root}`\n\n"
            f"## 核心需求（北极星）\n{requirement.strip() or '（未显式提供，请结合代码反推并指出需求模糊处）'}\n\n"
            f"## 当前痛点 / 触发重思考的原因\n{symptom.strip() or '常规阶段架构审视，检查是否存在补丁债、过度抽象或目标漂移'}\n\n"
            f"## 目录文件概览（前 {len(tree_entries)} 项）\n" + "\n".join(f"- {x}" for x in tree_entries[:80]) + "\n\n"
            f"## 关键代码/文档摘录\n```\n{context_blob}\n```\n\n"
            "## 输出格式（严格返回纯中文 JSON 代码块）\n"
            "```json\n"
            "{\n"
            '  "decision": "KEEP_CURRENT | SIMPLIFY_IN_PLACE | RETHINK_ARCHITECTURE",\n'
            '  "core_requirement_restated": "用 1-2 句本质语言重述真正要解决的核心问题",\n'
            '  "patch_debt_diagnosis": "指出当前设计里偏离核心需求、过度复杂或治标不治本的具体问题",\n'
            '  "proposed_architecture": "从第一性原理出发最轻、最本质的架构方案",\n'
            '  "what_to_delete": ["可以直接删掉或合并的模块/层级/概念"],\n'
            '  "migration_steps": ["分步落地与端到端验收步骤"]\n'
            "}\n"
            "```\n"
        )
        runner = thinker_fn or run_thinker
        backend, provider, model = parse_model_spec(mspec, "paseo", "antigravity")
        try:
            call_kwargs: dict[str, Any] = {
                "backend": backend,
                "provider": provider,
                "model": model,
                "mode": "full-access",
                "cwd": str(root),
                "timeout_sec": timeout_sec,
            }
            try:
                sig = inspect.signature(runner)
                if "read_only" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    call_kwargs["read_only"] = True
            except Exception:
                pass
            res = runner(prompt, **call_kwargs)
            parsed = res.parsed_json or extract_json_block(res.raw_output or "")
            if not isinstance(parsed, dict):
                return {"model": res.model_id or mspec, "lens": lens, "ok": False, "decision": "ERROR", "error": "invalid json"}
            return {
                "model": res.model_id or mspec,
                "lens": lens,
                "ok": True,
                "decision": str(parsed.get("decision") or "SIMPLIFY_IN_PLACE").strip().upper(),
                "core_requirement_restated": str(parsed.get("core_requirement_restated") or "").strip(),
                "patch_debt_diagnosis": str(parsed.get("patch_debt_diagnosis") or "").strip(),
                "proposed_architecture": str(parsed.get("proposed_architecture") or "").strip(),
                "what_to_delete": list(parsed.get("what_to_delete") or []),
                "migration_steps": list(parsed.get("migration_steps") or []),
                "error": "",
            }
        except Exception as exc:
            return {"model": mspec, "lens": lens, "ok": False, "decision": "ERROR", "error": str(exc)[:300]}

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(rethink_models)) as pool:
        futs = [pool.submit(_run_one, mspec, lens) for mspec, lens in rethink_models]
        for fut in futs:
            results.append(fut.result())

    valid = [r for r in results if r["ok"]]
    decisions = [r["decision"] for r in valid]
    if decisions.count("RETHINK_ARCHITECTURE") >= 2:
        consensus = "RETHINK_ARCHITECTURE"
    elif decisions.count("KEEP_CURRENT") >= 2:
        consensus = "KEEP_CURRENT"
    else:
        consensus = "SIMPLIFY_IN_PLACE"

    out_dir = Path(output_dir).resolve() if output_dir else (root / ".eng_review")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "eng_rethink_report.md"
    verdict_path = out_dir / "eng_rethink_verdict.json"

    verdict_obj = {
        "ok": len(valid) >= 2,
        "consensus_decision": consensus,
        "reviewed_at": _now_bj(),
        "target_dir": str(root),
        "requirement": requirement,
        "symptom": symptom,
        "valid_models": len(valid),
        "total_models": len(results),
        "results": results,
        "report_path": str(report_path),
        "verdict_path": str(verdict_path),
    }

    md = [
        f"# 工程核心需求重思考报告（共识建议：`{consensus}`）",
        "",
        f"- **时间**：{verdict_obj['reviewed_at']}",
        f"- **工程目录**：`{root}` ｜ **有效模型**：`{len(valid)}/{len(results)}`",
        f"- **核心需求**：{requirement.strip() or '未指定'}",
        f"- **触发痛点**：{symptom.strip() or '阶段性架构自检'}",
        "",
    ]
    for r in results:
        md.append(f"## 模型视角：`{r['model']}`（{r['lens']}）— `{r['decision']}`")
        if not r["ok"]:
            md.append(f"- 调用失败：`{r.get('error', '')}`\n")
            continue
        md.append(f"- **本质需求重述**：{r.get('core_requirement_restated', '')}")
        md.append(f"- **补丁债/偏离诊断**：{r.get('patch_debt_diagnosis', '')}")
        md.append(f"- **建议本质架构**：{r.get('proposed_architecture', '')}")
        if r.get("what_to_delete"):
            md.append("- **建议删减/合并**：" + "；".join(str(x) for x in r["what_to_delete"]))
        if r.get("migration_steps"):
            md.append("- **落地与验收路径**：" + " → ".join(str(x) for x in r["migration_steps"]))
        md.append("")

    report_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    verdict_path.write_text(json.dumps(verdict_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return verdict_obj
