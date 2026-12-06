"""Pluggable LLM Thinker runner for RSI cognitive stages (survey / propose / implement / reflect).

Strict 3-model allowlist policy (2026-12-05, MiniMax M4 removed):
- `antigravity:gemini-4-neon` (primary workhorse: execution, ideation, writing, review)
- `codex:gpt-6.2-astra` (primary workhorse: execution, math/code, ideation, polishing, review)
- `antigravity:claude-opus-5-5` -> auto-fallback to `claude:claude-opus-5-5` (ideation & review ONLY)
No other models are permitted.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None

ALLOWED_MODEL_IDS = frozenset({
    "gemini-4-neon",
    "gpt-6.2-astra",
    "claude-opus-5-5",
})

QUOTA_OR_UNAVAILABLE_RE = re.compile(
    r"(quota|rate\s*limit|too\s+many\s+requests|429|exhausted|insufficient|credit|capacity|unavailable|billing|limit\s+reached|paseo\s+run\s+failed)",
    re.I,
)


def validate_allowed_model(backend: str, provider: str, model: str) -> tuple[str, str, str]:
    """Enforce the strict 3-model allowlist and normalize defaults."""
    b = (backend or "").strip().lower()
    p = (provider or "").strip().lower()
    m = (model or "").strip()

    if not m:
        if b == "codex" or p == "codex":
            m = "gpt-6.2-astra"
        elif b == "claude" or p == "claude":
            m = "claude-opus-5-5"
        elif p == "antigravity":
            m = "gemini-4-neon"

    if m not in ALLOWED_MODEL_IDS or b == "tokenhub" or p == "tokenhub":
        raise ValueError(
            f"Disallowed model '{m}' (backend={b}, provider={p}). "
            f"Only {sorted(ALLOWED_MODEL_IDS)} are allowed."
        )
    if m == "gemini-4-neon":
        b, p = "paseo", "antigravity"
    elif m == "gpt-6.2-astra" and b not in ("codex", "paseo"):
        b, p = "codex", "codex"
    return b, p, m


@dataclass
class ThinkResult:
    raw_output: str
    parsed_json: dict[str, Any] | None
    session_id: str = ""
    backend: str = ""
    model_id: str = ""


JSON_FENCE_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.S | re.I)


def extract_json_block(text: str) -> dict[str, Any] | None:
    """Extract the last valid JSON object from fenced blocks or raw text (tolerant of trailing prose)."""
    raw = text or ""
    matches = list(JSON_FENCE_RE.finditer(raw))
    for m in reversed(matches):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    # Also handle unclosed ```json fences or bare JSON with trailing text via JSONDecoder.raw_decode
    decoder = json.JSONDecoder()
    best: dict[str, Any] | None = None
    idx = raw.find("{")
    while idx >= 0:
        try:
            obj, end = decoder.raw_decode(raw, idx)
            if isinstance(obj, dict):
                best = obj
                idx = raw.find("{", end)
                continue
        except Exception:
            pass
        idx = raw.find("{", idx + 1)
    return best


def parse_model_spec(spec: str, default_backend: str, default_provider: str) -> tuple[str, str, str]:
    """Parse `backend:model` (e.g. `tokenhub:minimax-m4`, `codex:gpt-6.2-astra`, `antigravity:gemini-4-neon`)."""
    s = (spec or "").strip()
    if not s or ":" not in s:
        return default_backend, default_provider, s
    prefix, model = s.split(":", 1)
    prefix = prefix.strip().lower()
    model = model.strip()
    if prefix == "tokenhub":
        return "tokenhub", "tokenhub", model
    if prefix in ("codex", "claude"):
        return prefix, prefix, model
    if prefix == "antigravity":
        return "paseo", "antigravity", model
    return default_backend, prefix, model


def run_thinker(
    prompt: str,
    *,
    backend: str = "paseo",
    provider: str = "codex",
    model: str = "",
    mode: str = "full-access",
    cwd: str = ".",
    timeout_sec: int = 900,
    dry_run: bool = False,
    read_only: bool = False,
) -> ThinkResult:
    if dry_run:
        return ThinkResult(
            raw_output='{"dry_run": true, "summary": "Dry-run simulated thinker output", "arms": [{"arm_name": "dry_arm_1", "single_change": "simulated dry-run change", "hypothesis": "verify deterministic pipeline"}], "decision": "stop"}',
            parsed_json={
                "dry_run": True,
                "summary": "Dry-run simulated thinker output",
                "arms": [{"arm_name": "dry_arm_1", "single_change": "simulated dry-run change", "hypothesis": "verify deterministic pipeline"}],
                "decision": "stop",
            },
            session_id="dry-run",
            backend=backend,
            model_id=model or f"{backend}:{provider}",
        )

    backend, provider, model = validate_allowed_model(backend, provider, model)

    if backend == "paseo":
        # Antigravity Opus 5.5 first; auto-fallback to CC (claude CLI) Opus 5.5 ONLY if quota/error/slow occurs.
        if provider == "antigravity" and model == "claude-opus-5-5":
            paseo_probe_timeout = min(max(45, int(timeout_sec)), 90)
            try:
                res = _run_via_paseo(prompt, provider="antigravity", model="claude-opus-5-5", mode=mode, cwd=cwd, timeout_sec=paseo_probe_timeout)
                raw = (res.raw_output or "").strip()
                if raw and not (len(raw) < 400 and QUOTA_OR_UNAVAILABLE_RE.search(raw)):
                    return res
            except Exception:
                pass
            return _run_via_claude_cli(
                prompt,
                model="claude-opus-5-5",
                cwd=cwd,
                timeout_sec=max(int(timeout_sec), 240),
                fallback_tag="fallback-from-antigravity",
            )
        return _run_via_paseo(prompt, provider=provider, model=model, mode=mode, cwd=cwd, timeout_sec=timeout_sec)

    if backend == "claude":
        return _run_via_claude_cli(prompt, model=model or "claude-opus-5-5", cwd=cwd, timeout_sec=timeout_sec)

    # Default CLI fallback: codex exec (write -o into a temp file so we never pollute git worktrees!)
    import tempfile

    codex_env = _build_lean_codex_env()
    with _codex_exec_slot(timeout_sec=timeout_sec):
        with tempfile.NamedTemporaryFile(prefix="rsi_codex_out_", suffix=".txt", delete=False) as tf:
            out_file = Path(tf.name)
        try:
            cmd = ["codex", "exec", "--skip-git-repo-check", "-o", str(out_file)]
            if read_only:
                cmd.extend(["--sandbox", "read-only"])
            if model:
                cmd.extend(["-m", model])
            cmd.append("-")
            p = subprocess.run(
                cmd,
                input=prompt,
                cwd=cwd,
                env=codex_env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            out = out_file.read_text(encoding="utf-8", errors="ignore").strip() if out_file.exists() else (p.stdout or "").strip()
        finally:
            out_file.unlink(missing_ok=True)
    return ThinkResult(
        raw_output=out,
        parsed_json=extract_json_block(out),
        backend="codex",
        model_id=f"codex:{model or 'default'}",
    )


def _run_via_claude_cli(
    prompt: str,
    *,
    model: str,
    cwd: str,
    timeout_sec: int,
    fallback_tag: str = "",
) -> ThinkResult:
    # Pure reasoning/review calls via Claude CLI: disable MCP loading & tools so startup stays fast and never hangs.
    cmd = [
        "claude",
        "-p",
        "--dangerously-skip-permissions",
        "--strict-mcp-config",
        "--tools",
        "",
    ]
    if model:
        cmd.extend(["--model", model])
    with _claude_exec_slot(timeout_sec=timeout_sec):
        p = subprocess.run(cmd, input=prompt, cwd=cwd, capture_output=True, text=True, timeout=timeout_sec)
    out = (p.stdout or "").strip() or (p.stderr or "").strip()
    mid = f"claude:{model or 'claude-opus-5-5'}"
    if fallback_tag:
        mid = f"{mid} ({fallback_tag})"
    return ThinkResult(
        raw_output=out,
        parsed_json=extract_json_block(out),
        backend="claude",
        model_id=mid,
    )


def _extract_paseo_assistant_text(agent_id: str) -> str:
    logs = subprocess.run(["paseo", "logs", agent_id, "--json"], capture_output=True, text=True, timeout=30)
    if logs.returncode != 0 or not (logs.stdout or "").strip():
        return ""
    try:
        payload = json.loads(logs.stdout)
    except Exception:
        return ""
    items = payload.get("items") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    chunks: list[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        itype = str(item.get("type") or "").lower()
        if itype in ("assistant_message", "assistant", "message"):
            if itype == "message" and str(item.get("role") or "").lower() != "assistant":
                continue
            txt = str(item.get("text") or item.get("content") or "").strip()
            if txt:
                chunks.append(txt)
    return "\n\n".join(chunks).strip()


def _run_via_paseo(
    prompt: str,
    *,
    provider: str,
    model: str,
    mode: str,
    cwd: str,
    timeout_sec: int,
) -> ThinkResult:
    effective_mode = mode
    if provider == "antigravity" and effective_mode in ("", "default", "plan"):
        # Non-interactive automated thinker calls must use unattended mode to avoid permission deadlocks.
        effective_mode = "full-access"

    cmd = ["paseo", "run", "--no-wait", "--provider", provider, "--cwd", cwd, "--json"]
    if model:
        cmd.extend(["--model", model])
    if effective_mode:
        cmd.extend(["--mode", effective_mode])
    cmd.append(prompt)

    p = None
    last_err = ""
    for attempt in range(2):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            last_err = f"paseo run timed out: {exc}"
            if attempt == 0:
                time.sleep(3)
                continue
            raise RuntimeError(last_err) from exc
        if p.returncode == 0:
            break
        last_err = (p.stderr or p.stdout or "").strip()[:400]
        if attempt == 0 and any(k in last_err.lower() for k in ("daemon_unreachable", "timed out", "connection")):
            time.sleep(3)
            continue
        raise RuntimeError(f"paseo run failed: {last_err}")

    assert p is not None
    meta = json.loads(p.stdout)
    agent_id = meta.get("id") or meta.get("agentId") or ""
    if not agent_id:
        raise RuntimeError(f"paseo run returned no agent id: {p.stdout[:300]}")
    try:
        wait_cmd = ["paseo", "wait", "--timeout", str(max(30, int(timeout_sec))), agent_id]
        wait_timed_out = False
        try:
            wres = subprocess.run(wait_cmd, capture_output=True, text=True, timeout=max(45, int(timeout_sec) + 20))
            if wres.returncode != 0 and "timeout" in ((wres.stderr or "") + (wres.stdout or "")).lower():
                wait_timed_out = True
        except subprocess.TimeoutExpired:
            wait_timed_out = True
        out = _extract_paseo_assistant_text(agent_id)
        if not out:
            time.sleep(2)
            out = _extract_paseo_assistant_text(agent_id)
        if not out and wait_timed_out:
            raise RuntimeError(f"paseo wait timed out after {timeout_sec}s with no assistant output (agent={agent_id})")
    finally:
        # Clean up ephemeral thinker subagent so it never leaves orphan agents behind.
        try:
            subprocess.run(["paseo", "delete", agent_id], capture_output=True, text=True, timeout=20)
        except Exception:
            pass
    return ThinkResult(
        raw_output=out,
        parsed_json=extract_json_block(out),
        session_id=agent_id,
        backend="paseo",
        model_id=f"{provider}:{model or 'default'}",
    )


def _default_max_codex_concurrency() -> int:
    env_val = (os.environ.get("RESEARCH_ENGINE_MAX_CODEX_CONCURRENCY") or "").strip()
    if env_val.isdigit() and int(env_val) >= 1:
        return int(env_val)
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        mem_gb = (pages * page_size) / (1024 ** 3)
        # Keep headroom for Paseo/Drover/sub2api: ~1 slot per 4 GiB RAM, clamped to [2, 6].
        return max(2, min(6, int(mem_gb // 4)))
    except Exception:
        return 4


def _ensure_lean_codex_home() -> Path | None:
    if (os.environ.get("RESEARCH_ENGINE_KEEP_MCP") or "").strip().lower() in ("1", "true", "yes"):
        return None
    override = (os.environ.get("RESEARCH_ENGINE_CODEX_HOME") or "").strip()
    lean_dir = Path(override) if override else (Path.home() / ".codex-exec-lean")
    cfg = lean_dir / "config.toml"
    if cfg.exists():
        return lean_dir
    src_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    src_cfg = src_home / "config.toml"
    if not src_cfg.exists():
        return None
    try:
        lean_dir.mkdir(parents=True, exist_ok=True)
        # Strip all [mcp_servers.*] sections so non-interactive workers never spawn stdio MCP servers.
        lines = src_cfg.read_text(encoding="utf-8", errors="ignore").splitlines()
        out_lines: list[str] = []
        skipping = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                skipping = stripped.startswith("[mcp_servers")
            if not skipping:
                out_lines.append(line)
        cfg.write_text("\n".join(out_lines).strip() + "\n", encoding="utf-8")
        try:
            cfg.chmod(0o600)
        except Exception:
            pass
        for fname in ("auth.json", "sub2api.env"):
            src_f = src_home / fname
            dst_f = lean_dir / fname
            if src_f.exists() and not dst_f.exists():
                dst_f.symlink_to(src_f)
        return lean_dir
    except Exception:
        return None


def _build_lean_codex_env() -> dict[str, str]:
    env = dict(os.environ)
    lean = _ensure_lean_codex_home()
    if lean is not None:
        env["CODEX_HOME"] = str(lean)
    return env


@contextlib.contextmanager
def _codex_exec_slot(timeout_sec: int = 900) -> Iterator[None]:
    """Cross-process flock semaphore capping concurrent `codex exec` workers host-wide."""
    if fcntl is None:
        yield
        return
    max_slots = _default_max_codex_concurrency()
    slot_dir = Path(os.environ.get("RESEARCH_ENGINE_CODEX_SLOT_DIR") or "/tmp/research_engine_codex_slots")
    try:
        slot_dir.mkdir(parents=True, exist_ok=True)
        try:
            slot_dir.chmod(0o777)
        except Exception:
            pass
    except Exception:
        yield
        return

    deadline = time.monotonic() + max(60, int(timeout_sec))
    acquired_fd: int | None = None
    while True:
        for i in range(max_slots):
            lock_path = slot_dir / f"slot_{i}.lock"
            fd = None
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired_fd = fd
                break
            except BlockingIOError:
                if fd is not None:
                    os.close(fd)
            except Exception:
                if fd is not None:
                    os.close(fd)
        if acquired_fd is not None:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    try:
        yield
    finally:
        if acquired_fd is not None:
            try:
                fcntl.flock(acquired_fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                os.close(acquired_fd)
            except Exception:
                pass


@contextlib.contextmanager
def _claude_exec_slot(timeout_sec: int = 900) -> Iterator[None]:
    """Cross-process flock semaphore capping concurrent `claude -p` review workers host-wide."""
    if fcntl is None:
        yield
        return
    env_val = (os.environ.get("RESEARCH_ENGINE_MAX_CLAUDE_CONCURRENCY") or "").strip()
    max_slots = int(env_val) if (env_val.isdigit() and int(env_val) >= 1) else 3
    slot_dir = Path(os.environ.get("RESEARCH_ENGINE_CLAUDE_SLOT_DIR") or "/tmp/research_engine_claude_slots")
    try:
        slot_dir.mkdir(parents=True, exist_ok=True)
        try:
            slot_dir.chmod(0o777)
        except Exception:
            pass
    except Exception:
        yield
        return

    deadline = time.monotonic() + max(60, int(timeout_sec))
    acquired_fd: int | None = None
    while True:
        for i in range(max_slots):
            lock_path = slot_dir / f"slot_{i}.lock"
            fd = None
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired_fd = fd
                break
            except BlockingIOError:
                if fd is not None:
                    os.close(fd)
            except Exception:
                if fd is not None:
                    os.close(fd)
        if acquired_fd is not None:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    try:
        yield
    finally:
        if acquired_fd is not None:
            try:
                fcntl.flock(acquired_fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                os.close(acquired_fd)
            except Exception:
                pass
