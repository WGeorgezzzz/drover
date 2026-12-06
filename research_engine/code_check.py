"""Fast Pre-Run Code Check Gate (跑前快速代码检查 — 绝不反复修代码拖延跑实验).

Design principles:
1. Layer 1 (0-token, <0.2s, always on): Python syntax/compile (`ast.parse` + `py_compile`),
   empty-diff visibility, obvious frozen-eval/holdout tamper red flags.
2. Layer 2 (optional single-shot fast heterogeneous diff check, strict 45s timeout):
   Uses a different model family from the code writer to scan the git diff ONCE for fatal
   silent bugs (unused config flag / empty shell, shape or gradient detach bug, data/privileged
   leak, reward hacking, certain crash).
3. Anti-repair-loop guarantee:
   - `WARN` ALWAYS proceeds to run immediately (never blocks on style/minor concerns).
   - `FATAL` triggers AT MOST ONE quick fix attempt (`max_fix_attempts <= 1`), followed ONLY by
     0-token Layer 1 syntax verification — NO second LLM review roundtrip!
   - Any LLM timeout or network hiccup fails OPEN so GPUs never sit idle waiting on review.
"""
from __future__ import annotations

import ast
import json
import py_compile
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .thinker import parse_model_spec, run_thinker
from .tokenhub_client import is_tokenhub_configured


@dataclass(frozen=True)
class PreRunCodeCheckConfig:
    enabled: bool = True
    llm_diff_check: bool = True
    reviewer_model: str = ""  # empty = auto-pick heterogeneous model distinct from writer
    timeout_sec: int = 45
    max_fix_attempts: int = 1  # hard-capped at 1 to prevent endless code-fixing loops
    block_on_syntax_error: bool = True
    block_on_empty_diff: bool = False
    block_on_fatal_llm: bool = True


def _pick_fast_reviewer_model(writer_provider: str, configured: str = "") -> str:
    """Pick a single fast heterogeneous reviewer model distinct from the code writer (Neon <-> 6.2 Astra)."""
    if configured.strip():
        return configured.strip()
    wp = (writer_provider or "").strip().lower()
    if wp in ("codex", "openai"):
        return "antigravity:gemini-4-neon"
    if wp in ("claude", "anthropic"):
        return "codex:gpt-6.2-astra"
    # Default writer is antigravity:gemini-4-neon -> use codex:gpt-6.2-astra for fast diff audit
    return "codex:gpt-6.2-astra"


def extract_worktree_diff(worktree_path: Path, parent_commit: str = "") -> str:
    """Extract unified git diff (working tree or vs parent_commit) bounded for fast inspection."""
    wt = Path(worktree_path)
    if not wt.exists():
        return ""
    if parent_commit:
        cmd = ["git", "-C", str(wt), "diff", parent_commit]
    else:
        cmd = ["git", "-C", str(wt), "diff", "HEAD"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    diff = p.stdout if p.returncode == 0 else ""
    if not diff:
        # Include untracked Python/code files summary if any
        st = subprocess.run(["git", "-C", str(wt), "status", "--porcelain"], capture_output=True, text=True, timeout=10)
        untracked = [ln[3:].strip() for ln in (st.stdout or "").splitlines() if ln.startswith("?? ")]
        chunks: list[str] = []
        for rel in untracked[:5]:
            fp = wt / rel
            if fp.is_file() and fp.suffix in (".py", ".yaml", ".yml", ".json", ".sh"):
                try:
                    chunks.append(f"+++ new file: {rel}\n" + fp.read_text(encoding="utf-8", errors="replace")[:2000])
                except Exception:
                    pass
        diff = "\n\n".join(chunks)
    return diff


def run_static_code_check(
    worktree_path: Path,
    changed_files: list[str],
    diff_text: str,
    *,
    is_baseline: bool = False,
) -> dict[str, Any]:
    """Layer 1: 0-token, <0.2s static syntax + compile + red-flag check."""
    wt = Path(worktree_path)
    syntax_errors: list[str] = []
    warnings: list[str] = []
    checked_py: list[str] = []

    if not changed_files and not diff_text.strip() and not is_baseline:
        warnings.append("empty_diff: 本次代码实现阶段未产生任何文件改动，可能直接重跑了父基线。")

    for rel in changed_files:
        fp = (wt / rel).resolve()
        if not fp.is_file() or fp.suffix != ".py":
            continue
        checked_py.append(rel)
        try:
            src = fp.read_text(encoding="utf-8")
            ast.parse(src, filename=str(fp))
            py_compile.compile(str(fp), doraise=True)
        except SyntaxError as exc:
            syntax_errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
        except py_compile.PyCompileError as exc:
            syntax_errors.append(f"{rel}: {exc.msg}")
        except Exception as exc:
            warnings.append(f"{rel}: static read warning ({exc})")

    # Lightweight added-line red flag scan (warnings only, never false-positive blocks)
    added_lines = [ln[1:] for ln in (diff_text or "").splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    added_blob = "\n".join(added_lines)
    if re.search(r"\braise\s+NotImplementedError\b", added_blob):
        warnings.append("新增代码中包含 `raise NotImplementedError`，请确认不会在主路径触发。")
    if re.search(r"(?i)\b(?:holdout|test_split|eval_labels)\b.*(?:train|fit|optim)", added_blob):
        warnings.append("新增代码疑似同时涉及 holdout/test 与 train/optim，请注意防数据泄漏。")

    diff_lines = len(added_lines) + sum(
        1 for ln in (diff_text or "").splitlines() if ln.startswith("-") and not ln.startswith("---")
    )
    return {
        "ok": len(syntax_errors) == 0,
        "syntax_errors": syntax_errors,
        "warnings": warnings,
        "checked_py_files": checked_py,
        "diff_lines": diff_lines,
        "empty_diff": (not changed_files and not diff_text.strip()),
    }


def run_fast_diff_review(
    diff_text: str,
    spec: dict[str, Any],
    *,
    reviewer_model: str,
    cwd: str,
    timeout_sec: int = 45,
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Layer 2: Single-shot fast heterogeneous diff check (strict timeout, fail-open)."""
    runner = thinker_fn or run_thinker
    backend, provider, model = parse_model_spec(reviewer_model, "codex", "gpt-6.2-astra")
    if backend == "tokenhub" and not is_tokenhub_configured():
        return {
            "verdict": "PASS",
            "summary_zh": "异构审查后端未配置，跳过快检直接运行。",
            "fatal_bugs": [],
            "warnings": [],
            "reviewer": reviewer_model,
            "skipped": True,
        }

    prompt = (
        "你是科研实验跑前「极速代码防坑检查员」。你的目标是在 15 秒内抓出**会直接白烧几小时 GPU 的致命硬伤**，绝不对代码风格、命名、注释吹毛求疵！\n"
        "只检查以下 4 项致命问题：\n"
        "1. **空壳开关 / 改动未生效**：宣称的 `single_change` 改了参数/函数却没真正接进训练或前向主路径；\n"
        "2. **必炸低级硬伤**：明显 `NameError`/未导入符号/张量维度明显错位/梯度意外被 `detach()` 或 `no_grad()` 截断导致新模块零梯度；\n"
        "3. **作弊或数据泄漏**：偷读特权状态、测试集泄漏进训练、硬编码指标或绕过物理约束；\n"
        "4. **破坏基线同口径**：擅自改评测步数、阈值、测试种子或分母。\n\n"
        "判定标准（宁可放行小瑕疵，绝不误拦正常实验）：\n"
        "- `PASS`：无致命硬伤，直接上卡开跑；\n"
        "- `WARN`：有轻微不确定或潜在风险，但值得先跑起来看实测信号（系统将直接放行运行）；\n"
        "- `FATAL`：100% 确定存在上述 4 类硬伤之一、不改必跑废或结果无效。\n\n"
        f"宣称改动 (single_change)：{spec.get('single_change') or '(未填写)'}\n"
        f"核心假设 (hypothesis)：{spec.get('hypothesis') or '(未填写)'}\n\n"
        f"Git Diff（核心片段）：\n```diff\n{(diff_text or '')[:6000]}\n```\n\n"
        '严格返回 fenced ```json 块：{"verdict": "PASS|WARN|FATAL", "summary_zh": "一句话纯中文结论", '
        '"fatal_bugs": ["精确到文件与行的致命硬伤（仅 FATAL 时填）"], "warnings": ["可选提示"]}'
    )
    try:
        res = runner(
            prompt,
            backend=backend,
            provider=provider,
            model=model,
            mode="plan",
            cwd=cwd,
            timeout_sec=max(10, int(timeout_sec)),
            dry_run=False,
        )
        parsed = res.parsed_json or {}
        verdict = str(parsed.get("verdict") or "PASS").strip().upper()
        if verdict not in ("PASS", "WARN", "FATAL"):
            verdict = "WARN"
        fatal_bugs = [str(x) for x in (parsed.get("fatal_bugs") or []) if str(x).strip()]
        warnings = [str(x) for x in (parsed.get("warnings") or []) if str(x).strip()]
        # Safety guard: FATAL must name at least one concrete bug, otherwise downgrade to WARN
        if verdict == "FATAL" and not fatal_bugs:
            verdict = "WARN"
        return {
            "verdict": verdict,
            "summary_zh": str(parsed.get("summary_zh") or "快检完成"),
            "fatal_bugs": fatal_bugs,
            "warnings": warnings,
            "reviewer": reviewer_model,
            "skipped": False,
        }
    except Exception as exc:
        # Fail-open on timeout / transient network error so experiments NEVER stall
        return {
            "verdict": "WARN",
            "summary_zh": f"跑前快检异常/超时（{type(exc).__name__}），按防卡死原则直接放行开跑。",
            "fatal_bugs": [],
            "warnings": [f"fast_review_fail_open: {type(exc).__name__}: {exc}"],
            "reviewer": reviewer_model,
            "skipped": True,
        }


def run_pre_run_code_check(
    worktree_path: Path,
    changed_files: list[str],
    spec: dict[str, Any],
    cfg: PreRunCodeCheckConfig,
    *,
    writer_provider: str = "antigravity",
    parent_commit: str = "",
    is_baseline: bool = False,
    dry_run: bool = False,
    fix_fn: Callable[[str], None] | None = None,
    list_changed_fn: Callable[[], list[str]] | None = None,
    thinker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute bounded fast pre-run check with AT MOST ONE quick fix pass (never loops)."""
    if not cfg.enabled:
        return {"action": "proceed", "verdict": "SKIPPED", "static": {}, "llm": {}, "fix_attempted": False}

    diff_text = extract_worktree_diff(worktree_path, parent_commit=parent_commit)
    static_res = run_static_code_check(worktree_path, changed_files, diff_text, is_baseline=is_baseline)

    # Empty diff handling
    if static_res["empty_diff"] and not is_baseline and cfg.block_on_empty_diff:
        return {
            "action": "block",
            "verdict": "FATAL",
            "reason": "pre_run_empty_diff: implement produced 0 code changes",
            "static": static_res,
            "llm": {},
            "fix_attempted": False,
        }

    # Layer 2: Single-shot fast LLM diff review (only if syntax is clean, non-dry-run, non-empty diff)
    llm_res: dict[str, Any] = {"verdict": "SKIPPED", "summary_zh": "", "fatal_bugs": [], "warnings": []}
    if cfg.llm_diff_check and not dry_run and static_res["ok"] and diff_text.strip():
        reviewer = _pick_fast_reviewer_model(writer_provider, cfg.reviewer_model)
        llm_res = run_fast_diff_review(
            diff_text,
            spec,
            reviewer_model=reviewer,
            cwd=str(worktree_path),
            timeout_sec=cfg.timeout_sec,
            thinker_fn=thinker_fn,
        )

    needs_fix = (not static_res["ok"]) or (llm_res.get("verdict") == "FATAL")
    if not needs_fix:
        return {
            "action": "proceed",
            "verdict": llm_res.get("verdict") if llm_res.get("verdict") in ("PASS", "WARN") else "PASS",
            "static": static_res,
            "llm": llm_res,
            "fix_attempted": False,
        }

    # Bounded SINGLE quick fix pass (hard-capped at 1, NO second LLM review roundtrip!)
    max_fixes = min(1, max(0, int(cfg.max_fix_attempts)))
    fix_attempted = False
    if max_fixes >= 1 and fix_fn is not None and not dry_run:
        fix_attempted = True
        issues_list = list(static_res.get("syntax_errors") or []) + list(llm_res.get("fatal_bugs") or [])
        feedback = (
            "跑前快速代码检查发现以下致命硬伤，请你**一次性快速定点修复**（不要重构无关代码，修完立刻上卡运行）：\n"
            + "\n".join(f"- {iss}" for iss in issues_list)
        )
        try:
            fix_fn(feedback)
        except Exception as exc:
            return {
                "action": "block",
                "verdict": "FATAL",
                "reason": f"pre_run_quick_fix_error: {exc}",
                "static": static_res,
                "llm": llm_res,
                "fix_attempted": True,
            }

        # Re-check ONLY Layer 1 static syntax (0-token, <0.2s) — never loop LLM review!
        new_changed = list_changed_fn() if list_changed_fn else changed_files
        new_diff = extract_worktree_diff(worktree_path, parent_commit=parent_commit)
        static_after = run_static_code_check(worktree_path, new_changed, new_diff, is_baseline=is_baseline)
        if static_after["ok"]:
            return {
                "action": "fixed_and_proceed",
                "verdict": "FIXED",
                "static": static_after,
                "llm": llm_res,
                "fix_attempted": True,
            }
        # Still fails syntax after 1 fix -> fail fast so we don't waste GPU or loop
        return {
            "action": "block" if cfg.block_on_syntax_error else "proceed",
            "verdict": "FATAL",
            "reason": "pre_run_syntax_error_after_fix: " + "; ".join(static_after["syntax_errors"][:3]),
            "static": static_after,
            "llm": llm_res,
            "fix_attempted": True,
        }

    # No fix attempted (max_fix_attempts == 0 or no fix_fn)
    if not static_res["ok"] and cfg.block_on_syntax_error:
        return {
            "action": "block",
            "verdict": "FATAL",
            "reason": "pre_run_syntax_error: " + "; ".join(static_res["syntax_errors"][:3]),
            "static": static_res,
            "llm": llm_res,
            "fix_attempted": False,
        }
    if llm_res.get("verdict") == "FATAL" and cfg.block_on_fatal_llm:
        return {
            "action": "block",
            "verdict": "FATAL",
            "reason": "pre_run_fatal_diff_bug: " + "; ".join((llm_res.get("fatal_bugs") or [])[:3]),
            "static": static_res,
            "llm": llm_res,
            "fix_attempted": False,
        }
    return {
        "action": "proceed",
        "verdict": "WARN",
        "static": static_res,
        "llm": llm_res,
        "fix_attempted": False,
    }
