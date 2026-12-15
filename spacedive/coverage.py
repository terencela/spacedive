"""App coverage: every installed Mac app and the most exact way Spacedive can control it.

Layers, most exact first (one app can have several; the first one is its best):
  script         the app's own AppleScript dictionary (sdef): exact, no clicking      → route `script`
  shortcuts      the app ships Shortcuts actions (App Intents); your saved shortcuts   → route `shortcut`
  browser        a web browser: websites through agent-browser                        → route `browser`
  accessibility  any native app: the Accessibility click loop (vision fallback on top) → desktop

`spacedive apps` prints the table, `spacedive apps --json` the same as JSON.
"""
from __future__ import annotations

import fnmatch
import json
import os
import plistlib
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

LAYERS = ("script", "shortcuts", "browser", "accessibility")
BROWSERS = ("Google Chrome", "Brave Browser", "Arc", "Dia", "Microsoft Edge", "Chromium", "ChatGPT Atlas", "Safari",
            "Firefox", "Vivaldi", "Opera", "Comet")
FINDER = Path("/System/Library/CoreServices/Finder.app")


def env(name: str, default: str = "") -> str:
    """SPACEDIVE_<name>, else AUTODO_<name>, else SPACEDIVE_<name>."""
    for prefix in ("SPACEDIVE_", "AUTODO_", "SPACEDIVE_"):
        v = os.environ.get(prefix + name)
        if v:
            return v
    return default


def roots() -> list[Path]:
    home = Path.home()
    return [Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"),
            Path("/System/Applications/Utilities"), home / "Applications"]


@dataclass
class App:
    name: str
    path: str
    bundle_id: str = ""
    version: str = ""
    scriptable: bool = False
    sdef_file: str = ""
    electron: bool = False
    intents: bool = False
    mcp: list[str] = field(default_factory=list)
    browser: bool = False

    @property
    def layers(self) -> list[str]:
        out = []
        if self.scriptable:
            out.append("script")
        if self.intents:
            out.append("shortcuts")
        if self.browser:
            out.append("browser")
        out.append("accessibility")
        return out

    @property
    def best(self) -> str:
        return self.layers[0]

    def to_json(self) -> dict:
        return {**asdict(self), "layers": self.layers, "best": self.best}


def _truthy(v: object) -> bool:
    return v is True or str(v).strip().lower() in ("true", "yes", "1")


def read_app(path: Path, *, mcp_globs: dict[str, tuple[str, ...]] | None = None, browser_ok: bool = True) -> App | None:
    """One .app bundle → App (reads Info.plist and looks for Electron / App Intents; never launches anything)."""
    plist = path / "Contents" / "Info.plist"
    try:
        with plist.open("rb") as f:
            info = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    name = path.stem
    sdef = str(info.get("OSAScriptingDefinition") or "")
    app = App(
        name=name, path=str(path), bundle_id=str(info.get("CFBundleIdentifier") or ""),
        version=str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or ""),
        scriptable=bool(sdef) or _truthy(info.get("NSAppleScriptEnabled", False)),
        sdef_file=sdef,
        electron=(path / "Contents" / "Frameworks" / "Electron Framework.framework").exists(),
        intents=(path / "Contents" / "Resources" / "Metadata.appintents").exists(),
        browser=browser_ok and name in BROWSERS,
    )
    for route, globs in (mcp_globs or {}).items():
        if any(fnmatch.fnmatch(name.lower(), g.lower() + "*") for g in globs):
            app.mcp.append(route)
    return app


def _mcp_globs() -> dict[str, tuple[str, ...]]:
    return {}


def _browser_ok() -> bool:
    return bool(shutil.which("agent-browser") or (Path.home() / ".local/bin/agent-browser").exists())


def discover(dirs: list[Path] | None = None, *, mcp_globs: dict[str, tuple[str, ...]] | None = None,
             browser_ok: bool | None = None) -> list[App]:
    """Every .app in the usual folders (plus Finder), one entry per bundle id, sorted by name."""
    globs = _mcp_globs() if mcp_globs is None else mcp_globs
    bok = _browser_ok() if browser_ok is None else browser_ok
    paths: list[Path] = []
    for d in dirs if dirs is not None else roots():
        try:
            paths += sorted(p for p in d.iterdir() if p.suffix == ".app")
        except OSError:
            continue
    if dirs is None and FINDER.exists():
        paths.append(FINDER)
    seen: set[str] = set()
    out: list[App] = []
    for p in paths:
        a = read_app(p, mcp_globs=globs, browser_ok=bok)
        if a is None:
            continue
        key = a.bundle_id or a.path
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return sorted(out, key=lambda a: a.name.lower())


_CACHE: tuple[float, list[App]] | None = None


def installed(max_age: float = 60) -> list[App]:
    """discover(), kept for a minute in this process (the router asks on every command)."""
    global _CACHE
    if _CACHE is None or time.time() - _CACHE[0] > max_age:
        _CACHE = (time.time(), discover())
    return _CACHE[1]


def totals(apps: list[App]) -> dict[str, int]:
    out = {k: 0 for k in LAYERS}
    for a in apps:
        out[a.best] += 1
    return out


def table(apps: list[App]) -> str:
    w = max((len(a.name) for a in apps), default=10)
    lines = [f"{'App':<{w}}  {'Best':<13}  Also", f"{'-' * w}  {'-' * 13}  {'-' * 30}"]
    for a in apps:
        lines.append(f"{a.name:<{w}}  {a.best:<13}  {', '.join(a.layers[1:-1]) or '-'}")
    t = totals(apps)
    exact = len(apps) - t["accessibility"]
    lines += ["", f"{len(apps)} apps. Best layer: " + ", ".join(f"{k} {v}" for k, v in t.items()) + ".",
              f"{exact} of {len(apps)} apps have a layer more exact than clicking; the rest use the Accessibility click loop.",
              "shortcuts = the app ships Shortcuts actions (Spacedive runs your saved shortcuts by name)."]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    apps = discover()
    if "--json" in argv:
        print(json.dumps({"apps": [a.to_json() for a in apps], "totals": totals(apps), "count": len(apps)},
                         ensure_ascii=False, indent=1))
    else:
        print(table(apps))
    return 0
