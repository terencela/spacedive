"""Reading the web through Agent-Reach (Panniantong/Agent-Reach, MIT).

Reads only: YouTube/Bilibili subtitles (tutorials for teaching mode), Reddit, X, GitHub, any URL.
Agent-Reach copies site logins from Chrome into its own browser, so: separate accounts only,
never installed on client PCs. Disabled unless SPACEDIVE_REACH=1.
"""
from __future__ import annotations

import os
import shutil
import subprocess

from spacedive import broker


class ReachError(RuntimeError):
    pass


def enabled() -> bool:
    from spacedive import local

    return os.environ.get("SPACEDIVE_REACH", "0") in ("1", "true", "yes") and local.web_allowed()


def _exe() -> str:
    exe = shutil.which("agent-reach")
    if not exe:
        raise ReachError("agent-reach not installed (pipx install agent-reach; separate accounts only)")
    return exe


def run(*args: str, timeout: float = 90) -> str:
    if not enabled():
        raise ReachError("Agent-Reach is off. Set SPACEDIVE_REACH=1 on a machine with separate accounts.")
    broker.get().check("read", "agent-reach " + " ".join(args)[:80], route="reach")
    r = subprocess.run([_exe(), *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise ReachError((r.stderr or r.stdout).strip()[:400])
    return r.stdout


def read(url: str) -> str:
    return run("read", url)


def search(channel: str, query: str) -> str:
    return run(channel, "search", query)
