"""`spacedive uninstall [--all] [--yes] [--dry-run]`: remove what install.sh put on this Mac.

Removes: Spacedive.app, the code folder (~/.spacedive, only when install.sh made it), the `spacedive`/`autodo`
commands that point into it, the OpenRouter key (Keychain item "spacedive" and the .env line), LaunchAgents named
app.spacedive* / app.autodo*, the app's macOS permission entries, and downloaded runtime files.
Keeps (unless --all): what Spacedive remembers about you in ~/Library/Application Support/Spacedive
(memory/, routines, helpers, remembered approvals, the audit log).
uv stays: other tools may use it (remove it with: uv self uninstall, or rm ~/.local/bin/uv ~/.local/bin/uvx).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MARKER = ".spacedive-install"
BUNDLE_IDS = ("app.spacedive",)
APP_FILES = ("runtime", "models", "python", "venv", "bin", "suggestions.json")  # in the data folder: re-creatable


@dataclass
class Plan:
    remove: list[Path] = field(default_factory=list)       # files/folders to delete
    unlink: list[Path] = field(default_factory=list)       # symlinks to delete
    agents: list[Path] = field(default_factory=list)       # LaunchAgent plists (unloaded, then deleted)
    env_key: Path | None = None                            # .env whose OPENROUTER_API_KEY line goes
    keychain: bool = True
    tcc: list[str] = field(default_factory=list)           # bundle ids whose permission entries are reset
    kept: Path | None = None                               # data folder left in place
    notes: list[str] = field(default_factory=list)


def paths(home: Path | None = None, env: dict | None = None) -> dict[str, Path]:
    home = home or Path.home()
    env = os.environ if env is None else env
    return {
        "dir": Path(env.get("SPACEDIVE_DIR") or home / ".spacedive"),
        "app": Path(env.get("SPACEDIVE_APP") or home / "Applications/Spacedive.app"),
        "data": Path(env.get("SPACEDIVE_HOME") or home / "Library/Application Support/Spacedive"),
        "bin": Path(env.get("SPACEDIVE_BIN") or home / ".local/bin"),
        "agents": home / "Library/LaunchAgents",
    }


def _points_into(link: Path, folder: Path) -> bool:
    try:
        return link.is_symlink() and Path(os.path.realpath(link)).is_relative_to(Path(os.path.realpath(folder)))
    except OSError:
        return False


def _our_bundle_id(app: Path) -> str:
    """The app's bundle id when install.sh built it (BUNDLE_IDS, or SPACEDIVE_BUNDLE_ID for a test install), else ""."""
    import plistlib

    ours = BUNDLE_IDS + tuple(x for x in [os.environ.get("SPACEDIVE_BUNDLE_ID", "").strip()] if x)
    try:
        with open(app / "Contents/Info.plist", "rb") as f:
            bid = plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""
    return bid if bid in ours else ""


def _our_app(app: Path) -> bool:
    return bool(_our_bundle_id(app))


def make_plan(p: dict[str, Path], everything: bool = False) -> Plan:
    plan = Plan()
    if p["app"].exists():
        bid = _our_bundle_id(p["app"])
        if bid:
            plan.remove.append(p["app"])
            # Only this app's own id: permissions are per user, not per HOME, so a test install under another id must
            # never reset the real app's grants. SPACEDIVE_NO_TCCUTIL=1 (as in install-app.sh) skips the reset.
            plan.tcc = [] if os.environ.get("SPACEDIVE_NO_TCCUTIL") == "1" else [bid]
        else:
            plan.notes.append(f"left {p['app']}: not an app install.sh built")
    if (p["dir"] / MARKER).exists():
        plan.remove.append(p["dir"])
    elif p["dir"].exists():
        plan.notes.append(f"left {p['dir']}: not made by install.sh (no {MARKER})")
    for name in ("spacedive", "autodo"):
        link = p["bin"] / name
        if _points_into(link, p["dir"]):
            plan.unlink.append(link)
    if p["agents"].is_dir():
        plan.agents = sorted(f for f in p["agents"].glob("*.plist") if f.name.startswith(("app.spacedive", "app.autodo")))
    data = p["data"]
    if everything:
        if data.exists():
            plan.remove.append(data)
    else:
        plan.remove += [data / n for n in APP_FILES if (data / n).exists()]
        if (data / ".env").exists():
            plan.env_key = data / ".env"
        if data.exists():
            plan.kept = data
    return plan


def describe(plan: Plan) -> str:
    lines = ["Spacedive uninstall will:"]
    lines += [f"  remove   {x}" for x in plan.remove]
    lines += [f"  remove   {x} (command)" for x in plan.unlink]
    lines += [f"  unload   {x} (LaunchAgent)" for x in plan.agents]
    if plan.keychain:
        lines.append('  remove   the OpenRouter key from the Keychain (service "spacedive")')
    if plan.env_key:
        lines.append(f"  remove   the OPENROUTER_API_KEY line from {plan.env_key}")
    if plan.tcc:
        lines.append(f"  reset    macOS permissions given to {', '.join(plan.tcc)}")
    if plan.kept:
        lines.append(f"  keep     {plan.kept} (what Spacedive remembers; --all removes it)")
    lines += [f"  note     {n}" for n in plan.notes]
    return "\n".join(lines)


def _drop_env_key(env: Path) -> None:
    rest = [ln for ln in env.read_text().splitlines() if not ln.startswith("OPENROUTER_API_KEY=")]
    if any(ln.strip() for ln in rest):
        env.write_text("\n".join(rest) + "\n")
        env.chmod(0o600)
    else:
        env.unlink()


def execute(plan: Plan, run: Callable = subprocess.run, keychain_delete: Callable[[], bool] | None = None,
            stop: Callable[[], object] | None = None, out=print) -> None:
    from spacedive import keychain

    if stop is not None:
        stop()
    uid = os.getuid()
    for agent in plan.agents:
        run(["/bin/launchctl", "bootout", f"gui/{uid}", str(agent)], capture_output=True, check=False)
        agent.unlink(missing_ok=True)
        out(f"removed {agent}")
    for link in plan.unlink:
        link.unlink(missing_ok=True)
        out(f"removed {link}")
    for path in plan.remove:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        out(f"removed {path}")
    if plan.keychain:
        out("removed the Keychain key" if (keychain_delete or keychain.delete)() else "no Keychain key to remove")
    if plan.env_key and plan.env_key.exists():
        _drop_env_key(plan.env_key)
        out(f"removed the key from {plan.env_key}")
    for bid in plan.tcc:
        run(["/usr/bin/tccutil", "reset", "All", bid], capture_output=True, check=False)
        out(f"reset permissions for {bid}")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0
    plan = make_plan(paths(), everything="--all" in args)
    print(describe(plan))
    if "--dry-run" in args:
        return 0
    if "--yes" not in args:
        if not sys.stdin.isatty():
            print("\nNot a terminal: run again with --yes to confirm.")
            return 1
        if input("\nGo ahead? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing removed.")
            return 1
    from spacedive import control

    execute(plan, stop=lambda: control.stop_all())
    print("\nSpacedive is uninstalled." + (f" Your memory is still in {plan.kept}." if plan.kept else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
