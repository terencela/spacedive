"""Your own words for keys, per app, in a small TOML file.

File: $SPACEDIVE_KEYS_FILE, else keys.toml in the Spacedive data folder
(~/Library/Application Support/Spacedive when installed as the app, else the repo).
Example (also in spacedive/fast/keys.example.toml):

    [words]               # everywhere
    fire = "space"
    feuer = "space"

    [apps."Minecraft"]    # only while an app whose name contains "minecraft" is in front
    up = "w"
    left = "a"
    jump = "space"

    [game]
    listen = "always"     # game mode listens all the time; "hold" = only while the talk key is held
    tap_ms = 30           # how long a tap holds the key down
    gap_ms = 50           # pause between repeats ("3 times up")

The file is read again when it changes. A bad line is skipped and named in the log.
"""
from __future__ import annotations

import os
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from spacedive.fast.keys import key


@dataclass
class Settings:
    words: dict[str, str] = field(default_factory=dict)
    apps: dict[str, dict[str, str]] = field(default_factory=dict)  # lower-case app name part -> words
    listen: str = "always"
    tap_s: float = 0.03
    gap_s: float = 0.05
    problems: list[str] = field(default_factory=list)

    def words_for(self, app: str) -> dict[str, str]:
        """Global words, then the words of every [apps] entry whose name is part of the frontmost app's name."""
        out = dict(self.words)
        low = (app or "").lower()
        if low:
            for name, words in self.apps.items():
                if name and name in low:
                    out.update(words)
        return out


def default_path() -> Path:
    env = os.environ.get("SPACEDIVE_KEYS_FILE")
    if env:
        return Path(env).expanduser()
    from spacedive import config

    return Path(config.DATA) / "keys.toml"


def _words(table: object, where: str, problems: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(table, dict):
        problems.append(f"{where}: not a table")
        return out
    for phrase, spec in table.items():
        if not isinstance(spec, str):
            problems.append(f"{where}.{phrase}: key must be text like \"space\"")
            continue
        try:
            key(spec)
        except ValueError as e:
            problems.append(f"{where}.{phrase}: {e}")
            continue
        out[str(phrase).strip().lower()] = spec.strip().lower()
    return out


def parse_text(text: str) -> Settings:
    s = Settings()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        s.problems.append(f"not valid TOML: {e}")
        return s
    s.words = _words(data.get("words", {}), "words", s.problems)
    apps = data.get("apps", {})
    if isinstance(apps, dict):
        for name, table in apps.items():
            s.apps[str(name).strip().lower()] = _words(table, f"apps.{name}", s.problems)
    game = data.get("game", {})
    if isinstance(game, dict):
        listen = str(game.get("listen", "always")).lower()
        if listen in ("always", "hold"):
            s.listen = listen
        else:
            s.problems.append(f"game.listen: {listen!r} (use \"always\" or \"hold\")")
        for name in ("tap_ms", "gap_ms"):
            if name in game:
                try:
                    v = max(1.0, min(1000.0, float(game[name]))) / 1000
                    setattr(s, name.replace("_ms", "_s"), v)
                except (TypeError, ValueError):
                    s.problems.append(f"game.{name}: not a number")
    env_listen = os.environ.get("SPACEDIVE_GAME_LISTEN", "").lower()
    if env_listen in ("always", "hold"):
        s.listen = env_listen
    return s


class MappingFile:
    """Reads the file on first use and again whenever its mtime changes (checked at most every 0.5 s)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._mtime: float | None = None
        self._checked = 0.0
        self.settings = parse_text("")

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = default_path()
        return self._path

    def get(self) -> Settings:
        now = time.monotonic()
        if now - self._checked < 0.5 and self._mtime is not None:
            return self.settings
        self._checked = now
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            if self._mtime is not None:
                self.settings = parse_text("")
            self._mtime = -1.0
            return self.settings
        if mtime != self._mtime:
            self._mtime = mtime
            try:
                self.settings = parse_text(self.path.read_text(encoding="utf-8"))
            except OSError as e:
                self.settings = parse_text("")
                self.settings.problems.append(str(e))
            for p in self.settings.problems:
                print(f"  ! {self.path.name}: {p}", flush=True)
        return self.settings
