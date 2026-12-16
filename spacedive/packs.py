"""Packs plug a company or trade into Spacedive without touching the core.

A pack is a folder under packs/ with a pack.toml:

    name = "acme"
    title = "Acme"
    routes = ["excel", "qgis"]                                    # routes the pack expects
    connector = "connector.py"                                   # optional: context(goal) -> str
    [skills]
    sales = "skills/sales.md"                                     # role prompts

The core only reads these files. Pack code (the connector) is loaded by path at runtime.
"""
from __future__ import annotations

import importlib.util
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType


@dataclass
class Pack:
    name: str
    title: str
    root: Path
    routes: list[str] = field(default_factory=list)
    skills: dict[str, str] = field(default_factory=dict)
    connector_path: Path | None = None
    _connector: ModuleType | None = None

    def skill(self, role: str) -> str:
        return self.skills.get(role, "")

    def connector(self) -> ModuleType | None:
        if self.connector_path is None:
            return None
        if self._connector is None:
            spec = importlib.util.spec_from_file_location(f"jev_pack_{self.name}", self.connector_path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self._connector = mod
        return self._connector

    def context(self, goal: str) -> str:
        """Extra context for a goal (e.g. the open project). Empty if the pack has none or it fails."""
        mod = self.connector()
        if mod is None or not hasattr(mod, "context"):
            return ""
        try:
            return str(mod.context(goal) or "")
        except Exception as e:  # noqa: BLE001  (a pack must never break the core)
            print(f"  ! pack {self.name}: {e}")
            return ""


def packs_dir() -> Path:
    from spacedive import config

    return Path(os.environ.get("SPACEDIVE_PACKS", config.ROOT / "packs"))


def load(name: str, base: Path | None = None) -> Pack:
    root = (base or packs_dir()) / name
    data = tomllib.loads((root / "pack.toml").read_text())
    skills = {role: (root / rel).read_text() for role, rel in data.get("skills", {}).items()}
    conn = data.get("connector")
    return Pack(name=data.get("name", name), title=data.get("title", name), root=root,
                routes=list(data.get("routes", [])), skills=skills,
                connector_path=(root / conn) if conn else None)


def available(base: Path | None = None) -> list[str]:
    d = base or packs_dir()
    return sorted(p.name for p in d.iterdir() if (p / "pack.toml").exists()) if d.exists() else []


_ACTIVE: dict[tuple[str, str], Pack | None] = {}  # loaded once per name: the connector is not run again every command


def active() -> Pack | None:
    """The pack named in SPACEDIVE_PACK, if any. A pack that does not load (a misspelled name, a broken pack.toml) is
    reported in one log line and then left out: it never breaks a command."""
    name = os.environ.get("SPACEDIVE_PACK", "").strip()
    if not name:
        return None
    key = (name, str(packs_dir()))
    if key not in _ACTIVE:
        try:
            _ACTIVE[key] = load(name)
        except Exception as e:  # noqa: BLE001
            print(f"  ! pack {name!r} not loaded ({type(e).__name__}: {e}); available: {', '.join(available()) or 'none'}")
            _ACTIVE[key] = None
    return _ACTIVE[key]
