"""Pluggable LLM Thinker runner for RSI cognitive stages (survey / propose / implement / reflect).

Supports:
- `paseo`: runs as a visible agent session inside Paseo so the user sees real-time progress,
  tool calls, and logs in `drover.qiaozhiw.com/paseo`!
- `codex` / `claude`: direct headless CLI fallback.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class ThinkResult:
    raw_output: str
    parsed_json: dict[str, Any] | None
    session_id: str = ""
    backend: str = ""


JSON_FENCE_RE = re.compile(r"```json\s*(\{.*?\})\s*```", re.S | re.I)


def extract_json_block(text: str) -> dict[str, Any] | None:
    m = JSON_FENCE_RE.search(text or "")
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    # Fallback: last balanced JSON object in text
    start = (text or "").rfind("{")
    while start >= 0:
        try:
            return json.loads(text[start:])
        except Exception:
            start = (text or "").rfind("{", 0, start)
    return None


def run_thinker(
    prompt: str,
    *,
    backend: str = "paseo",
    provider: str = "codex",
    mode: str = "full-access",
    cwd: str = ".",
    timeout_sec: int = 900,
    dry_run: bool = False,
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
        )

    if backend == "paseo":
        return _run_via_paseo(prompt, provider=provider, mode=mode, cwd=cwd, timeout_sec=timeout_sec)
    if backend == "claude":
        p = subprocess.run(
            ["claude", "-p", prompt, "--dangerously-skip-permissions"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        out = (p.stdout or "").strip() or (p.stderr or "").strip()
        return ThinkResult(raw_output=out, parsed_json=extract_json_block(out), backend="claude")
    # Default CLI fallback: codex exec
    out_file = Path(cwd) / ".rsi_last_thinker.txt"
    p = subprocess.run(
        ["codex", "exec", "--skip-git-repo-check", "-o", str(out_file), prompt],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
    )
    out = out_file.read_text(encoding="utf-8", errors="ignore").strip() if out_file.exists() else (p.stdout or "").strip()
    return ThinkResult(raw_output=out, parsed_json=extract_json_block(out), backend="codex")


def _run_via_paseo(prompt: str, *, provider: str, mode: str, cwd: str, timeout_sec: int) -> ThinkResult:
    cmd = ["paseo", "run", "--provider", provider, "--cwd", cwd, "--json"]
    if mode:
        cmd.extend(["--mode", mode])
    cmd.append(prompt)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"paseo run failed: {(p.stderr or p.stdout).strip()[:400]}")
    meta = json.loads(p.stdout)
    agent_id = meta.get("id") or meta.get("agentId") or ""
    if not agent_id:
        raise RuntimeError(f"paseo run returned no agent id: {p.stdout[:300]}")
    subprocess.run(["paseo", "wait", agent_id], capture_output=True, text=True, timeout=timeout_sec)
    logs = subprocess.run(["paseo", "logs", agent_id], capture_output=True, text=True, timeout=30)
    out = (logs.stdout or "").strip()
    return ThinkResult(raw_output=out, parsed_json=extract_json_block(out), session_id=agent_id, backend="paseo")
