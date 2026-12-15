"""The real install.sh, end to end, in a temporary HOME (opt in: about a minute).

    SPACEDIVE_E2E=1 uv run pytest tests/test_install_e2e.py -q

What runs for real: install.sh from this checkout (SPACEDIVE_SOURCE), uv sync from uv's cache (UV_OFFLINE=1, no
download), Spacedive.app built with clang into the temp HOME, the key step against a local stand-in for OpenRouter,
the key stored in a temporary Keychain file, then `spacedive key`, `spacedive status`, `spacedive login on|off` and a
second install run (idempotent). Nothing is written to the real HOME, the login Keychain, or the Keychain search list
(checked before and after). The app is never opened.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.test_easyrun import GOOD, OTHER, _FakeOpenRouter

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("SPACEDIVE_E2E") != "1" or not shutil.which("uv") or not shutil.which("clang"),
                                reason="end-to-end install: set SPACEDIVE_E2E=1 (needs uv's cache and clang)")


def _uv(*args: str) -> str:
    return subprocess.run(["uv", *args], capture_output=True, text=True, check=True).stdout.strip()


def _search_list() -> str:
    return subprocess.run(["/usr/bin/security", "list-keychains", "-d", "user"], capture_output=True, text=True).stdout


@pytest.fixture
def world(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOpenRouter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    home = tmp_path / "home"
    home.mkdir()
    before = _search_list()
    kc = tmp_path / "test.keychain-db"
    base = {k: v for k, v in os.environ.items()
            if not k.startswith(("OPENROUTER", "SPACEDIVE", "AUTODO", "SPACEDIVE_", "TYPESAFE", "VIRTUAL_ENV", "UV_PROJECT", "ELEVENLABS"))}
    env = {**base, "HOME": str(home), "PATH": f"{home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:{Path(shutil.which('uv')).parent}",
           "UV_CACHE_DIR": _uv("cache", "dir"), "UV_PYTHON_INSTALL_DIR": _uv("python", "dir"), "UV_OFFLINE": "1",
           "SPACEDIVE_SOURCE": str(ROOT), "SPACEDIVE_KEYCHAIN": str(kc), "SPACEDIVE_NO_TCCUTIL": "1",
           "SPACEDIVE_OPENROUTER_URL": f"http://127.0.0.1:{srv.server_address[1]}/api/v1", "NO_PROXY": "127.0.0.1",
           "no_proxy": "127.0.0.1", "SPACEDIVE_NO_PROMPT": "1"}
    subprocess.run(["/usr/bin/security", "create-keychain", "-p", "e2e", str(kc)], env=env, check=True, capture_output=True)
    subprocess.run(["/usr/bin/security", "unlock-keychain", "-p", "e2e", str(kc)], env=env, check=True, capture_output=True)
    yield home, env, kc
    srv.shutdown()
    subprocess.run(["/usr/bin/security", "delete-keychain", str(kc)], env=env, capture_output=True)
    assert _search_list() == before, "the Keychain search list changed"


def _sh(cmd: list[str], env: dict, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def test_install_then_check_then_login_then_reinstall(world):
    home, env, kc = world
    r = _sh(["/bin/sh", str(ROOT / "install.sh")], {**env, "OPENROUTER_API_KEY": OTHER})
    assert r.returncode != 0 and "does not know this key" in r.stdout + r.stderr          # a wrong key stops the install
    assert OTHER not in r.stdout + r.stderr
    assert (home / ".local/bin/spacedive").is_symlink() and "key set" in r.stderr   # the fix it names exists

    r = _sh(["/bin/sh", str(ROOT / "install.sh")], {**env, "OPENROUTER_API_KEY": f"  '{GOOD}' "})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert GOOD not in out and "sk-or-v1-…3c4d" in out and "stored in the macOS Keychain" in out
    assert "Double-click Spacedive" in out and "spacedive try" in out
    app = home / "Applications/Spacedive.app"
    assert plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleIdentifier"] == "app.spacedive"
    data = home / "Library/Application Support/Spacedive"
    assert (data / "runtime/paths").exists() and (data / "runtime/src").read_text().strip() == str(home / ".spacedive")
    assert not (data / ".env").exists()                                                  # the key went to the Keychain
    got = _sh(["/usr/bin/security", "find-generic-password", "-s", "spacedive", "-a", "openrouter", "-w", str(kc)], env)
    assert got.stdout.strip() == GOOD

    sd = str(home / ".local/bin/spacedive")
    r = _sh([sd, "key"], env)
    assert r.returncode == 0 and "OpenRouter key: ok" in r.stdout and "Keychain" in r.stdout and GOOD not in r.stdout, r.stdout + r.stderr
    r = _sh([sd, "status", "--offline"], env)
    lines = r.stdout.strip().splitlines()
    assert len(lines) == 5 and lines[0].startswith("Running:         no") and "Spacedive.app" in lines[4], r.stdout + r.stderr
    r = _sh([sd, "login", "on"], env)
    agent = home / "Library/LaunchAgents/app.spacedive.login.plist"
    assert r.returncode == 0 and agent.exists() and plistlib.loads(agent.read_bytes())["ProgramArguments"][-1] == str(app)
    assert _sh([sd, "login", "off"], env).returncode == 0 and not agent.exists()

    r = _sh(["/bin/sh", str(ROOT / "install.sh")], env)                                  # again, no key given: keeps it
    assert r.returncode == 0 and "already stored" in r.stdout and "up to date" in r.stdout, r.stdout[-2000:]
