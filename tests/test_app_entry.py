"""The app's Python entry (apps/mac/scripts/spacedive-entry.py), run the way the launcher runs it."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "apps" / "mac" / "scripts" / "spacedive-entry.py"


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.update(SPACEDIVE_HOME=str(tmp_path / "home"), AUTODO_HOME=str(tmp_path / "home"), SPACEDIVE_LOG_DIR=str(tmp_path / "logs"),
               HOME=str(tmp_path), AUTODO_NOTIFY="0", SPACEDIVE_SETTINGS_FILE=str(tmp_path / "home" / ".env"))
    if not (ROOT / ".venv").is_dir():  # a checkout without its own virtualenv (the public build's CI): use this one
        env["SPACEDIVE_SITE"] = sysconfig.get_paths()["purelib"]
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def test_settings_window_calls_reach_the_settings_module(tmp_path):
    """Settings and onboarding run `<app> -m spacedive.settings …`; that must answer JSON, not start the app again."""
    r = subprocess.run([sys.executable, str(ENTRY), "-m", "spacedive.settings", "get", "--json"], env=_env(tmp_path),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-400:]
    assert isinstance(json.loads(r.stdout), dict)


def test_only_known_helper_modules_run(tmp_path):
    r = subprocess.run([sys.executable, str(ENTRY), "-m", "os"], env=_env(tmp_path), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode != 0 and "not one of" in r.stderr


def test_double_click_start_is_not_forced_quiet():
    """The launcher's default "--shortcut --quiet" used to switch spoken replies off in the app for good."""
    s = ENTRY.read_text()
    head = s[: s.index("ROOT = Path(")]
    assert 'sys.argv[1:] == ["--shortcut", "--quiet"]' in head and 'sys.argv[1:] = ["--shortcut"]' in head


def test_engine_output_goes_to_a_private_log_with_keys_hidden(tmp_path):
    env = _env(tmp_path)
    env["SPACEDIVE_SELFTEST"] = "1"  # imports only, then prints one line and exits
    env["OPENROUTER_API_KEY"] = "sk-or-v1-" + "a" * 40
    r = subprocess.run([sys.executable, str(ENTRY), "--shortcut"], env=env, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=120)
    assert r.returncode == 0
    log = tmp_path / "logs" / "engine.log"
    text = log.read_text()
    assert "engine start" in text and "selftest ok" in text
    assert "a" * 40 not in text
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
