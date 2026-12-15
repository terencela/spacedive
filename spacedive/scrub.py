"""Hide secrets before text is logged, written to the audit file, or sent to a model.

    scrub.text("pay with 4111 1111 1111 1111")   → "pay with [card number hidden]"
    scrub.text(screen_text, keep=goal)            → the same, but what the person said stays as it is

What is hidden, each with a readable placeholder:
- API keys and tokens: sk-…, sk_…, ghp_/gho_/ghs_/github_pat_…, xoxb-/xoxp-…, AKIA/ASIA…, AIza…, xi-…, glpat-…, npm_…,
  hf_…, JWT-like eyJ….….…, "Bearer …", and the value after api_key= / token: / secret= / password=.
- The exact values of environment variables named *_KEY, *_TOKEN, *_SECRET, *_PASSWORD.
- IBANs, only when the mod-97 check passes (so a random code is left alone).
- Card numbers, 13–19 digits with a card prefix (2–6), only when the Luhn check passes.

`keep`: text the person said or typed themselves (the goal). A secret that is in it is left visible, so a field
that holds exactly what they asked to type still reads as what they asked for. What they asked to type is never
scrubbed: this module is only used on what goes out (logs, audit, prompts), never on what is typed.
"""
from __future__ import annotations

import os
import re

KEY = "[key hidden]"
TOKEN = "[token hidden]"
CARD = "[card number hidden]"
IBAN = "[IBAN hidden]"
SECRET = "[secret hidden]"

# Whole-match patterns: the match is replaced by the placeholder.
_WHOLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}"), TOKEN),  # JWT-like
    (re.compile(r"\bsk-(?:or-v1-|or-|ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"), KEY),
    (re.compile(r"\b[sr]k_(?:live_|test_)?[A-Za-z0-9]{20,}"), KEY),  # Stripe and ElevenLabs style
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"), TOKEN),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), TOKEN),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"), TOKEN),  # Slack
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), KEY),  # AWS access key id
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), KEY),  # Google
    (re.compile(r"\bxi-[A-Za-z0-9_\-]{16,}"), KEY),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), TOKEN),  # GitLab
    (re.compile(r"\bnpm_[A-Za-z0-9]{30,}"), TOKEN),
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), TOKEN),  # Hugging Face
)
# Name-then-value patterns: the name stays, the value goes.
_NAMED = (
    re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=\-]{12,})"),
    re.compile(r"(?i)(\b(?:api[_-]?key|apikey|x-api-key|xi-api-key|access[_-]?token|auth[_-]?token|client[_-]?secret|"
               r"secret[_-]?key|token|secret|password|passwd|pwd)\b[\"']?\s*[=:]\s*[\"']?)([^\s,;&\"'()\[\]{}<>]{6,})"),
)
_ENV_NAME = re.compile(r"(_API_KEY|_KEY|_TOKEN|_SECRET|_PASSWORD)$")
# IBAN: two letters, two check digits, then 11–30 letters/digits, spaces allowed every few characters.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")
# Card: 13–19 digits, single spaces or dashes between groups allowed.
_CARD = re.compile(r"(?<![\d\-])[2-6]\d{3}(?:[ \-]?\d){9,15}(?![\d\-])")
_ALNUM = re.compile(r"[^0-9a-z]+")


def luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if double:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        double = not double
    return total % 10 == 0


def iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "").upper()
    if not 15 <= len(s) <= 34 or not s[:2].isalpha() or not s[2:4].isdigit():
        return False
    moved = s[4:] + s[:4]
    try:
        number = int("".join(str(int(c, 36)) for c in moved))
    except ValueError:
        return False
    return number % 97 == 1


def _looks_secret(value: str) -> bool:
    """A value after "token:" or "password=": hidden when it looks made, not a word ("Token: Settings" stays)."""
    if value.startswith("[") or set(value) <= {"•", "*", "●"}:
        return False
    has_digit = any(c.isdigit() for c in value)
    has_alpha = any(c.isalpha() for c in value)
    return len(value) >= 20 or (has_digit and has_alpha) or (len(value) >= 8 and not value.isalpha())


def _flat(s: str) -> str:
    return _ALNUM.sub("", s.lower())


def _env_secrets() -> list[str]:
    return [v for k, v in os.environ.items() if v and len(v) >= 8 and _ENV_NAME.search(k)]


def text(value: object, keep: str = "") -> str:
    """`value` with every secret replaced by a placeholder. Secrets that appear in `keep` stay visible."""
    out = "" if value is None else str(value)
    if not out:
        return out
    kept = _flat(keep) if keep else ""

    def kept_here(found: str) -> bool:
        f = _flat(found)
        return bool(kept) and len(f) >= 4 and f in kept

    for v in _env_secrets():
        if v in out and not kept_here(v):
            out = out.replace(v, KEY)
    for pat, place in _WHOLE:
        out = pat.sub(lambda m, p=place: m.group(0) if kept_here(m.group(0)) else p, out)
    for pat in _NAMED:
        out = pat.sub(lambda m: m.group(1) + SECRET if _looks_secret(m.group(2)) and not kept_here(m.group(2))
                      else m.group(0), out)

    def iban(m: re.Match[str]) -> str:
        s = m.group(0)
        for end in range(len(s), 14, -1):  # the match may run into a following word in capitals: try shorter
            part = s[:end].rstrip()
            if part[-1:].isalnum() and iban_ok(part):
                return s if kept_here(part) else IBAN + s[len(part):]
        return s

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits) and not kept_here(digits):
            return CARD
        return m.group(0)

    out = _IBAN.sub(iban, out)
    out = _CARD.sub(card, out)
    return out


def has_secret(value: object) -> bool:
    return text(value) != ("" if value is None else str(value))


def deep(value: object, keep: str = "") -> object:
    """Scrub every string inside dicts and lists (an audit row, a payload). Keys are left alone."""
    if isinstance(value, str):
        return text(value, keep)
    if isinstance(value, dict):
        return {k: deep(v, keep) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [deep(v, keep) for v in value]
    return value
