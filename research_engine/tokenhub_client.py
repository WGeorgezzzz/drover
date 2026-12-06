"""OpenAI-compatible client for company TokenHub models (strictly MiniMax M4 review-only)."""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_TOKENHUB_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_TOKENHUB_ENV_FILE = Path("/opt/drover/research_engine/.tokenhub.env")

AVAILABLE_TOKENHUB_MODELS = (
    "minimax-m4",
)


@dataclass
class TokenHubResponse:
    model: str
    content: str
    reasoning_content: str
    usage: dict[str, Any]
    raw: dict[str, Any]


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def get_tokenhub_credentials(env_file: Path = DEFAULT_TOKENHUB_ENV_FILE) -> tuple[str, str]:
    """Resolve (base_url, api_key) from environment first, then chmod-600 .tokenhub.env."""
    file_env = _load_env_file(env_file)
    base_url = (
        os.environ.get("TOKENHUB_BASE_URL")
        or file_env.get("TOKENHUB_BASE_URL")
        or DEFAULT_TOKENHUB_BASE_URL
    ).rstrip("/")
    api_key = os.environ.get("TOKENHUB_API_KEY") or file_env.get("TOKENHUB_API_KEY") or ""
    return base_url, api_key


def is_tokenhub_configured(env_file: Path = DEFAULT_TOKENHUB_ENV_FILE) -> bool:
    _, key = get_tokenhub_credentials(env_file)
    return bool(key)


def chat_completion(
    model: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 2048,
    temperature: float = 0.2,
    timeout_sec: int = 90,
    env_file: Path = DEFAULT_TOKENHUB_ENV_FILE,
) -> TokenHubResponse:
    """Call TokenHub OpenAI-compatible /chat/completions (strictly restricted to MiniMax M4).

    Note: Reasoning model minimax-m4 consumes part of `max_tokens` for internal thinking tokens;
    keep max_tokens >= 1024 to avoid empty content.
    """
    if (model or "").strip() not in AVAILABLE_TOKENHUB_MODELS:
        raise ValueError(
            f"Disallowed TokenHub model '{model}'. Only {AVAILABLE_TOKENHUB_MODELS} are permitted."
        )
    base_url, api_key = get_tokenhub_credentials(env_file)
    if not api_key:
        raise RuntimeError(
            f"TOKENHUB_API_KEY is not configured in environment or {env_file}"
        )

    payload = json.dumps(
        {
            "model": model,
            "messages": messages,
            "max_tokens": max(256, int(max_tokens)),
            "temperature": float(temperature),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = str(msg.get("content") or "").strip()
    reasoning = str(msg.get("reasoning_content") or "").strip()
    usage = data.get("usage") or {}
    return TokenHubResponse(
        model=str(data.get("model") or model),
        content=content,
        reasoning_content=reasoning,
        usage=usage,
        raw=data,
    )
