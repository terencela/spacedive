"""Generation routing: Spacedive decides; Luna writes prose only when needed.

Spacedive (typesafe/jev-1.13 via System One) owns closed choices: action, app, target,
confidence, and the noul ``requires_generation``.

Luna is OpenAI GPT-5.6 Luna on OpenRouter — model id ``openai/gpt-5.6-luna``
(https://openrouter.ai/openai/gpt-5.6-luna). TypeSafe has no Luna System One
model; Luna is a chat/completions model for free text.

Call ``route_generation`` only when:
  - Spacedive's ``requires_generation`` is yes, or
  - the action is inherently prose (slide body copy, summarize three problems,
    any text that is not a span already in the utterance or the spreadsheet).

Never call Luna to pick buttons, apps, or formulas. Gross margin stays
``=(revenue-cost)/revenue`` in Excel AppleScript.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from spacedive import config

# Real OpenRouter chat model id (checked live 2026-11-13). Override with LUNA_MODEL.
DEFAULT_LUNA_MODEL = "openai/gpt-6-luna"
DEFAULT_LUNA_BASE = "https://openrouter.ai/api/v1"


def luna_model_id() -> str | None:
    """Return the configured Luna chat model id, or None if deliberately unset."""
    raw = os.environ.get("LUNA_MODEL", DEFAULT_LUNA_MODEL).strip()
    return raw or None


def luna_api_key() -> str | None:
    """Same OpenRouter key as Spacedive when present; do not print."""
    return (
        os.environ.get("LUNA_API_KEY")
        or os.environ.get("TEXT_MODEL_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
        or (config.TYPESAFE_API_KEY if "openrouter.ai" in config.TYPESAFE_URL else "")
        or None
    )


def route_generation(prompt: str, *, max_tokens: int = 400) -> str:
    """Ask Luna for free-text prose. Refuses clearly if model id or key is missing."""
    from spacedive import local

    if local.enabled():  # local mode: the local model writes the prose
        model, key, base = local.text_model(), "local", local.chat_base()
    else:
        model = luna_model_id()
        if not model:
            raise RuntimeError("Luna model id not set")
        key = luna_api_key()
        if not key:
            raise RuntimeError("Luna API key not set (set OPENROUTER_API_KEY or LUNA_API_KEY)")
        base = os.environ.get("LUNA_BASE_URL", os.environ.get("TEXT_MODEL_BASE_URL", DEFAULT_LUNA_BASE)).rstrip("/")
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Write plain prose only. Short sentences. No markdown headings, "
                    "no bullet lists unless asked, no honorifics."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.4,
    }
    r = httpx.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=body,
        timeout=60.0,
    )
    if r.is_error:
        raise RuntimeError(f"Luna HTTP {r.status_code}: generation failed")
    data = r.json()
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError("Luna response missing message content") from e
    out = (text or "").strip()
    if not out:
        raise RuntimeError("Luna returned empty text")
    return out
