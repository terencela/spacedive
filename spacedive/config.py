from __future__ import annotations

import os
import sys
from pathlib import Path

from spacedive import _alias_env

ROOT = Path(__file__).resolve().parent.parent  # code root: packs/, bin/
# User data (.env, runs/, models/): ~/Library/Application Support/Spacedive when installed as an app (SPACEDIVE_HOME), else the repo.
# The `spacedive` command from install.sh sets SPACEDIVE_HOME so the terminal and the app share one data folder.
_HOME = os.environ.get("SPACEDIVE_HOME") or os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
DATA = Path(_HOME) if _HOME else ROOT


# The Settings window writes here (spacedive/settings.py); it wins over the repo's .env, also in a developer checkout.
SETTINGS_FILE = Path(os.environ.get("SPACEDIVE_SETTINGS_FILE") or (
    DATA / ".env" if _HOME else Path.home() / "Library" / "Application Support" / "Spacedive" / ".env"))


def _load_dotenv() -> None:
    for env in dict.fromkeys((SETTINGS_FILE, DATA / ".env", ROOT / ".env")):
        if not env.exists():
            continue
        for line in env.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()  # `export NAME=value` lines count too (spacedive/apikey.py agrees)
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))


_load_dotenv()
_alias_env()  # AUTODO_* written in .env count too

# Local only (SPACEDIVE_LOCAL=1 or --local): every model call goes to this Mac, every other request is refused.
from spacedive import local as _local  # noqa: E402

LOCAL = _local.activate()

# Installed app: spoken replies on by default, plain wording (the developer launcher does the same).
# AUTODO_VOICE=off or --quiet: chimes only.
if os.environ.get("SPACEDIVE_HOME") and os.environ.get("SPACEDIVE_VOICE", "on") != "off" and "--quiet" not in sys.argv[1:]:
    os.environ.setdefault("FEEDBACK", "voice")
    os.environ.setdefault("PERSONA", "plain")


def _key_from_keychain() -> None:
    """No key in the environment or .env: use the one install.sh stored in the Keychain (service "spacedive").

    Order, first match wins: shell OPENROUTER_API_KEY > data folder .env > code folder .env > Keychain.
    spacedive/apikey.py documents and checks the same order (`spacedive key`)."""
    if LOCAL or os.environ.get("OPENROUTER_API_KEY"):
        return
    from spacedive import keychain

    key = keychain.read()
    if key:
        os.environ["OPENROUTER_API_KEY"] = key


_key_from_keychain()

if os.environ.get("OPENROUTER_API_KEY"):  # a pasted key with quotes, "Bearer " or spaces still works
    from spacedive.apikey import clean as _clean_key

    os.environ["OPENROUTER_API_KEY"] = _clean_key(os.environ["OPENROUTER_API_KEY"])

def _other_keys_from_keychain() -> None:
    """ElevenLabs / Gemini keys saved in Settings (Keychain service "spacedive", accounts elevenlabs, gemini)."""
    if LOCAL or os.environ.get("SPACEDIVE_NO_KEYCHAIN_EXTRAS") == "1":
        return
    from spacedive import keychain

    for account, name in (("elevenlabs", "ELEVENLABS_API_KEY"), ("gradium", "GRADIUM_API_KEY"), ("gemini", "GEMINI_API_KEY")):
        if not os.environ.get(name):
            key = keychain.read(account=account)
            if key:
                os.environ[name] = key


_other_keys_from_keychain()

# With only an OpenRouter key, OpenRouter serves the same System One API.
if not os.environ.get("TYPESAFE_API_KEY") and os.environ.get("OPENROUTER_API_KEY"):
    os.environ["TYPESAFE_API_KEY"] = os.environ["OPENROUTER_API_KEY"]
    os.environ.setdefault("TYPESAFE_URL", "https://openrouter.ai/api/v1/systemone")
    os.environ.setdefault("SPACEDIVE_MODEL", "typesafe/jev-1.13")

# Zero-key start (spacedive/brain/providers.py): no OpenRouter key → the ChatGPT plan (Codex CLI) or a free Gemini key
# answers the decisions and text calls. SPACEDIVE_ZERO_KEY=off turns it off.
ZERO_KEY = ""
if not LOCAL:
    from spacedive.brain import providers as _providers

    ZERO_KEY = _providers.activate()

TYPESAFE_API_KEY = os.environ.get("TYPESAFE_API_KEY", "")
TYPESAFE_URL = os.environ.get("TYPESAFE_URL", "https://api.typesafe.ai/v1/systemone")
SPACEDIVE_MODEL = os.environ.get("SPACEDIVE_MODEL", "jev-latest")

def _num(name: str, default: int | float, *, lo: float | None = None, hi: float | None = None) -> int | float:
    """A number from the environment or .env, else `default`: a typo ("6x", "", "0,5") or a value out of range never
    stops Spacedive from starting. Same type as the default. A bad value is reported once on stderr (the app log)."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        v: int | float = int(raw) if isinstance(default, int) else float(raw)
        if v != v or v in (float("inf"), float("-inf")):  # NaN, inf
            raise ValueError(raw)
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            raise ValueError(raw)
    except ValueError:
        print(f"Spacedive: {name}={raw!r} is not a usable number; using {default}.", file=sys.stderr)
        return default
    return v


WHISPER_MODEL = Path(os.environ.get("WHISPER_MODEL", DATA / "models" / "ggml-base.en.bin"))
WHISPER_PORT = _num("WHISPER_PORT", 8178, lo=1, hi=65535)
WHISPER_THREADS = _num("WHISPER_THREADS", 6, lo=1, hi=64)

SAMPLE_RATE = 16000
TTS_VOICE = os.environ.get("TTS_VOICE", "Samantha")
TTS_RATE = _num("TTS_RATE", 210, lo=50, hi=600)

# Confidence gates (tune on your own usage; see docs.typesafe.ai/confidence)
ACTION_MIN_CONFIDENCE = _num("ACTION_MIN_CONFIDENCE", 0.35, lo=0.0, hi=1.0)
YES = 0.6
