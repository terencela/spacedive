"""The OpenRouter key in the macOS Keychain (login keychain, generic password).

Service "spacedive", account "openrouter". Written and read through /usr/bin/security, so the item's access list
trusts that tool and reading it never shows a Keychain dialog. The key goes to `security` on stdin (`security -i`),
never on a command line where `ps` could see it.

SPACEDIVE_KEYCHAIN=/path/to/file.keychain-db uses another keychain file (tests, install.sh checks).
SPACEDIVE_NO_KEYCHAIN=1 turns the Keychain off (then the 0600 .env file is the only store).
"""
from __future__ import annotations

import os
import re
import subprocess
from typing import Callable

SERVICE = "spacedive"
ACCOUNT = "openrouter"
LABELS = {"openrouter": "OpenRouter", "elevenlabs": "ElevenLabs", "gemini": "Gemini"}  # other accounts: settings.py
SECURITY = "/usr/bin/security"
KEY_RE = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]{19,199}$")  # Google AI Studio keys may contain dots ("AQ.…")

Runner = Callable[..., subprocess.CompletedProcess]


def enabled() -> bool:
    return os.environ.get("SPACEDIVE_NO_KEYCHAIN", "0") not in ("1", "true", "yes") and os.path.exists(SECURITY)


def _keychain_args() -> list[str]:
    kc = os.environ.get("SPACEDIVE_KEYCHAIN", "")
    return [kc] if kc else []


def read(run: Runner = subprocess.run, account: str = ACCOUNT) -> str:
    """The stored key, or "" when there is none (or the Keychain is off or locked)."""
    if not enabled():
        return ""
    try:
        r = run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", account, "-w", *_keychain_args()],
                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    key = (r.stdout or "").strip() if r.returncode == 0 else ""
    return key if KEY_RE.match(key) else ""


def write(key: str, run: Runner = subprocess.run, account: str = ACCOUNT) -> bool:
    """Store (or replace) the key. False when the Keychain is off or refused it."""
    if not enabled() or not KEY_RE.match(key) or not re.fullmatch(r"[a-z]{2,20}", account):
        return False
    kc = " ".join(f'"{k}"' for k in _keychain_args())
    cmd = f'add-generic-password -U -s {SERVICE} -a {account} -l "Spacedive {LABELS.get(account, account)} key" -w {key} {kc}'.strip() + "\n"
    try:
        r = run([SECURITY, "-i"], input=cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and "error" not in (r.stderr or "").lower()


def delete(run: Runner = subprocess.run, account: str = ACCOUNT) -> bool:
    """Remove the key. True when an item was removed."""
    if not enabled():
        return False
    try:
        r = run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", account, *_keychain_args()],
                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0
