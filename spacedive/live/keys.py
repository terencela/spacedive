"""Which realtime provider and key live mode uses. Keys never get printed.

Order: SPACEDIVE_LIVE_PROVIDER (gemini|openai) if set, else Gemini when a Gemini key exists, else OpenAI.
Gemini key: GEMINI_API_KEY or GOOGLE_API_KEY, else Keychain service "spacedive" account "gemini".
OpenAI key: OPENAI_API_KEY, else Keychain service "spacedive" account "openai".
"""
from __future__ import annotations

import os
import subprocess
from typing import Callable

from spacedive import keychain

GEMINI_KEY_URL = "https://aistudio.google.com/apikey"
OPENAI_KEY_URL = "https://platform.openai.com/api-keys"
ENV = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "openai": ("OPENAI_API_KEY",)}

Runner = Callable[..., subprocess.CompletedProcess]


class MissingKey(RuntimeError):
    pass


def from_keychain(account: str, run: Runner = subprocess.run) -> str:
    """Key stored under service "spacedive" / `account`, or "" (no item, Keychain off or locked)."""
    if not keychain.enabled():
        return ""
    try:
        r = run([keychain.SECURITY, "find-generic-password", "-s", keychain.SERVICE, "-a", account, "-w",
                 *keychain._keychain_args()], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    key = (r.stdout or "").strip() if r.returncode == 0 else ""
    return key if keychain.KEY_RE.match(key) else ""


def key_for(provider: str, run: Runner = subprocess.run) -> str:
    for name in ENV[provider]:
        v = os.environ.get(name, "").strip()
        if v:
            return v
    return from_keychain(provider, run)


def missing_message() -> str:
    return ("Live mode needs a realtime API key.\n"
            f"  Free: get a Gemini key at {GEMINI_KEY_URL}\n"
            "  then:  export GEMINI_API_KEY=…\n"
            "     or: security add-generic-password -s spacedive -a gemini -w   (it asks for the key)\n"
            f"  Paid alternative: OPENAI_API_KEY from {OPENAI_KEY_URL} (Keychain account \"openai\").")


def pick(provider: str | None = None, run: Runner = subprocess.run) -> tuple[str, str]:
    """(provider, key). Raises MissingKey with the message to show."""
    want = (provider or os.environ.get("SPACEDIVE_LIVE_PROVIDER", "")).strip().lower()
    if want and want not in ENV:
        raise MissingKey(f"Unknown live provider {want!r}: use gemini or openai.")
    for p in ([want] if want else ["gemini", "openai"]):
        k = key_for(p, run)
        if k:
            return p, k
    raise MissingKey(missing_message())
