"""Spacedive: talk to your Mac. The Spacedive model routes intent, code executes.

Settings use SPACEDIVE_* environment variables; AUTODO_* still work, SPACEDIVE_* wins.
"""
import os as _os


def _alias_env() -> None:
    env = dict(_os.environ)  # one snapshot, so SPACEDIVE_* wins over AUTODO_* whatever the order
    for prefix in ("AUTODO_", "SPACEDIVE_"):
        for key, value in env.items():
            if key.startswith(prefix):
                _os.environ["SPACEDIVE_" + key[len(prefix):]] = value
                _os.environ["AUTODO_" + key[len(prefix):]] = value


_alias_env()
