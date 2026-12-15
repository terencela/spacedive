"""What a brand-new user hits first: help text, a missing or refused key, and test installs that must never touch the
real install (bundle id, permissions, login agent). Found by a fresh-HOME run of the public install."""
from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path

import httpx
import pytest

from spacedive import apikey, doctor, login, settings, uninstall
from spacedive import main as jmain
from tests.test_install import FakeRun, _install_tree

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- help
def test_wrapper_help_prints_the_whole_block_without_python(tmp_path):
    out = subprocess.run(["/bin/sh", str(ROOT / "apps/mac/scripts/spacedive"), "--help"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert out.returncode == 0, out.stderr
    lines = out.stdout.strip().splitlines()
    assert lines[-1].endswith("Everything else runs right here in the terminal.")   # last line, not cut mid-sentence
    for cmd in ("spacedive voice", "spacedive settings get", "spacedive apps", "spacedive log", "spacedive doctor"):
        assert any(cmd in ln for ln in lines), cmd
    assert not any(ln.startswith(("set -eu", "#")) for ln in lines)


def test_settings_help_exits_zero(capsys):
    assert settings.main(["--help"]) == 0 and "spacedive settings get" in capsys.readouterr().out
    assert settings.main(["sideways"]) == 1


# ---------------------------------------------------------------- key problems in CLI commands
def _status_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))


def test_key_problem_turns_401_and_missing_key_into_one_line():
    bad = apikey.KeyStatus("invalid", "OpenRouter does not know this key.", apikey.FIX_NEW_KEY, masked="sk-or-v1-…0000",
                           source="the shell variable OPENROUTER_API_KEY")
    msg = jmain.key_problem(_status_error(401), check=lambda: bad)
    assert msg.startswith("OpenRouter key: sk-or-v1-…0000") and "spacedive key set" in msg
    missing = apikey.KeyStatus("missing", "No OpenRouter key found.", apikey.FIX_NEW_KEY)
    for exc in (RuntimeError("OPENROUTER_API_KEY is not set"), SystemExit("TYPESAFE_API_KEY is not set (put it in .env)"),
                SystemExit("OPENROUTER_API_KEY / TYPESAFE_API_KEY is not set")):
        assert "spacedive key set" in jmain.key_problem(exc, check=lambda: missing)
    def boom():
        raise OSError("no network")
    assert "spacedive key set" in jmain.key_problem(_status_error(401), check=boom)


def test_key_problem_leaves_other_errors_alone():
    ok = apikey.KeyStatus("ok", "works")
    assert jmain.key_problem(_status_error(401), check=lambda: ok) is None       # key fine: a different problem
    assert jmain.key_problem(_status_error(500), check=lambda: 1 / 0) is None
    assert jmain.key_problem(ValueError("boom")) is None
    assert jmain.key_problem(SystemExit(2)) is None                               # argparse
    assert jmain.key_problem(SystemExit(0)) is None


def test_main_prints_the_key_line_instead_of_a_traceback(monkeypatch, capsys):
    def fail():
        raise _status_error(401)
    monkeypatch.setattr(jmain, "_main", fail)
    monkeypatch.setattr(jmain, "key_problem", lambda e: "OpenRouter key: refused. Fix: spacedive key set")
    assert jmain.main() == 1
    assert "Fix: spacedive key set" in capsys.readouterr().err
    monkeypatch.setattr(jmain, "_main", lambda: (_ for _ in ()).throw(ValueError("real bug")))
    monkeypatch.setattr(jmain, "key_problem", lambda e: None)
    with pytest.raises(ValueError):
        jmain.main()


# ---------------------------------------------------------------- test installs never touch the real one
def test_doctor_finds_an_app_built_under_a_test_bundle_id(tmp_path, monkeypatch):
    app = tmp_path / "Spacedive.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.spacedive.e2etest"}))
    monkeypatch.setenv("SPACEDIVE_APP", str(app))
    monkeypatch.delenv("SPACEDIVE_BUNDLE_ID", raising=False)
    assert doctor.find_app() is None
    monkeypatch.setenv("SPACEDIVE_BUNDLE_ID", "app.spacedive.e2etest")
    assert doctor.find_app() == app


def test_uninstall_resets_only_the_apps_own_bundle_id(tmp_path, monkeypatch):
    p = _install_tree(tmp_path)
    (p["app"] / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.spacedive.e2etest"}))
    monkeypatch.delenv("SPACEDIVE_NO_TCCUTIL", raising=False)
    monkeypatch.delenv("SPACEDIVE_BUNDLE_ID", raising=False)
    plan = uninstall.make_plan(p)
    assert p["app"] not in plan.remove and plan.tcc == []                          # not ours: left alone
    monkeypatch.setenv("SPACEDIVE_BUNDLE_ID", "app.spacedive.e2etest")
    plan = uninstall.make_plan(p)
    assert p["app"] in plan.remove and plan.tcc == ["app.spacedive.e2etest"]       # never the real app.spacedive
    monkeypatch.setenv("SPACEDIVE_NO_TCCUTIL", "1")
    run = FakeRun()
    uninstall.execute(uninstall.make_plan(p), run=run, keychain_delete=lambda: True, out=lambda *_: None)
    assert not any(c["cmd"][0] == "/usr/bin/tccutil" for c in run.calls)


def test_login_off_in_another_home_never_unloads_the_real_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    calls: list = []
    assert login.turn_off(run=lambda *a, **k: calls.append(a)) is False
    assert calls == []
