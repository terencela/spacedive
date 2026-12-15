"""Instant voice keys and game mode. No model call: a short command becomes key events in about a millisecond.

The voice app calls three hooks (spacedive/main.py, marked "instant keys"):

    fast.begin_utterance()            talk key down
    fast.on_partial(text) -> bool     True: keep this partial away from the model
    fast.on_final(text)   -> str|None a reply when handled here, None: go on to the router

See spacedive/fast/core.py for the rules and spacedive/fast/keys.example.toml for your own words.
"""
from __future__ import annotations

from spacedive.fast.core import Fast
from spacedive.fast.parse import Step, describe, parse

_DEFAULT: Fast | None = None


def get() -> Fast:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Fast()
    return _DEFAULT


def use(instance: Fast | None) -> None:
    """Swap the shared instance (tests)."""
    global _DEFAULT
    _DEFAULT = instance


def begin_utterance() -> None:
    try:
        get().begin_utterance()
    except Exception as e:  # noqa: BLE001  (the instant path must never break the talk key)
        print(f"  ! fast: {e}", flush=True)


def on_partial(text: str, *, dry: bool = False) -> bool:
    try:
        return get().on_partial(text, dry=dry)
    except Exception as e:  # noqa: BLE001
        print(f"  ! fast: {e}", flush=True)
        return False


def on_final(text: str, *, dry: bool = False) -> str | None:
    try:
        return get().on_final(text, dry=dry)
    except Exception as e:  # noqa: BLE001
        print(f"  ! fast: {e}", flush=True)
        return None


__all__ = ["Fast", "Step", "begin_utterance", "describe", "get", "on_final", "on_partial", "parse", "use"]
