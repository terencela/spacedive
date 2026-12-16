"""install.sh, `spacedive doctor`, `spacedive uninstall` and the Keychain key, all with fakes (no real Keychain,
no System Settings, no app launch)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from spacedive import doctor, keychain, uninstall

ROOT = Path(__file__).resolve().parents[1]
KEY = "sk-or-v1-" + "a" * 40


class FakeRun:
    def __init__(self, returncode=0, stdout="", stderr="", on_call=None):
        self.calls: list[dict] = []
        self.rc, self.stdout, self.stderr, self.on_call = returncode, stdout, stderr, on_call

    def __call__(self, cmd, **kw):
        self.calls.append({"cmd": cmd, **kw})
        if self.on_call:
            self.on_call(cmd)
        return subprocess.CompletedProcess(cmd, self.rc, self.stdout, self.stderr)


@pytest.fixture
def kc_on(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_NO_KEYCHAIN", "0")
    monkeypatch.delenv("SPACEDIVE_KEYCHAIN", raising=False)
    monkeypatch.setattr(keychain.os.path, "exists", lambda p: True if p == keychain.SECURITY else os.path.lexists(p))


# ------------------------------------------------------------------ Keychain

def test_keychain_write_keeps_key_off_the_command_line(kc_on):
    run = FakeRun()
    assert keychain.write(KEY, run) is True
    call = run.calls[0]
    assert call["cmd"] == [keychain.SECURITY, "-i"] and KEY not in " ".join(call["cmd"])
    assert "add-generic-password -U -s spacedive -a openrouter" in call["input"] and KEY in call["input"]


def test_keychain_read_returns_key_or_empty(kc_on):
    assert keychain.read(FakeRun(stdout=KEY + "\n")) == KEY
    assert keychain.read(FakeRun(returncode=44, stdout="")) == ""          # item not found
    assert keychain.read(FakeRun(stdout="not a key; rm -rf /")) == ""     # junk is never used as a key
    cmd = FakeRun(stdout=KEY)
    keychain.read(cmd)
    assert cmd.calls[0]["cmd"][:7] == [keychain.SECURITY, "find-generic-password", "-s", "spacedive", "-a", "openrouter", "-w"]


def test_keychain_off_and_bad_keys(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_NO_KEYCHAIN", "1")
    run = FakeRun(stdout=KEY)
    assert keychain.read(run) == "" and keychain.write(KEY, run) is False and keychain.delete(run) is False and run.calls == []


def test_keychain_refuses_keys_that_could_inject_commands(kc_on):
    run = FakeRun()
    assert keychain.write("sk-or-v1-aaaaaaaaaaaaaaaaaaaa\ndelete-keychain x", run) is False and run.calls == []


def test_config_uses_keychain_only_when_no_key_in_env(monkeypatch):
    from spacedive import config

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(keychain, "read", lambda: KEY)
    config._key_from_keychain()
    assert os.environ["OPENROUTER_API_KEY"] == KEY
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-from-env-xxxxxxxxxxxx")
    config._key_from_keychain()
    assert os.environ["OPENROUTER_API_KEY"] == "sk-or-v1-from-env-xxxxxxxxxxxx"


def test_setup_save_key_prefers_keychain_then_env_file(tmp_path, monkeypatch):
    from spacedive import config, setup

    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert setup.save_key(KEY, keychain_write=lambda k: True) == "keychain" and not (tmp_path / ".env").exists()
    where = setup.save_key(KEY, keychain_write=lambda k: False)
    assert where == tmp_path / ".env" and oct((tmp_path / ".env").stat().st_mode & 0o777) == "0o600"


# ------------------------------------------------------------------ doctor: the key

def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_doctor_validate_key_ok_invalid_unreachable():
    assert doctor.validate_key(KEY, _client(lambda r: httpx.Response(200, json={"data": {}}))) == "ok"
    assert doctor.validate_key(KEY, _client(lambda r: httpx.Response(401))) == "invalid"
    assert doctor.validate_key(KEY, _client(lambda r: httpx.Response(503))) == "unreachable"

    def boom(r):
        raise httpx.ConnectError("offline")

    assert doctor.validate_key(KEY, _client(boom)) == "unreachable"


def test_doctor_key_check_statuses_and_masking():
    assert doctor.key_check("", "", None).status == "missing"
    bad = doctor.key_check(KEY, "Keychain", "invalid")
    assert bad.status == "missing" and KEY not in bad.detail and "openrouter.ai/keys" in bad.fix
    assert doctor.key_check(KEY, "Keychain", "unreachable").status == "unknown"
    ok = doctor.key_check(KEY, "Keychain", "ok")
    assert ok.status == "ok" and KEY not in ok.detail and KEY[:8] not in ok.detail and ok.detail.startswith("OPENROUTER_API_KEY")


def test_doctor_find_key_order(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    code = tmp_path / "code"                                                  # not this checkout's own .env
    assert doctor.find_key(lambda: "", code=code) == ("", "")
    assert doctor.find_key(lambda: KEY, code=code)[1].startswith("Keychain")
    (tmp_path / ".env").write_text(f"OPENROUTER_API_KEY={KEY}\n")
    assert doctor.find_key(lambda: "", code=code)[1].startswith("file ")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-someotherkey-xxxxxxxx")
    assert doctor.find_key(lambda: "", code=code) == ("sk-or-v1-someotherkey-xxxxxxxx", "environment (OPENROUTER_API_KEY)")


# ------------------------------------------------------------------ doctor: permissions

ALL_GOOD = {"accessibility": True, "input_monitoring": True, "screen_recording": True, "microphone": "granted", "speech": "granted",
            "automation": {"Notes": "granted", "Reminders": "granted", "Calendar": "granted"}}


def test_doctor_all_granted_is_ready():
    checks = doctor.evaluate(ALL_GOOD, "Spacedive", 15, "/Applications/Spacedive.app")
    assert all(c.status == "ok" for c in checks) and doctor.ready(checks)


def test_doctor_tells_exactly_what_to_click():
    perms = {**ALL_GOOD, "accessibility": False, "input_monitoring": False, "screen_recording": False, "microphone": "denied",
             "speech": "not_asked", "automation": {"Notes": "denied", "Reminders": "not_asked", "Calendar": "not_running"}}
    by = {c.id: c for c in doctor.evaluate(perms, "Spacedive", 15, "/Applications/Spacedive.app")}
    assert by["accessibility"].status == "missing"
    assert by["accessibility"].fix.startswith("System Settings > Privacy & Security > Accessibility: turn on Spacedive.")
    assert "Click +, choose /Applications/Spacedive.app" in by["accessibility"].fix
    assert "Input Monitoring" in by["input_monitoring"].fix and "start it again" in by["input_monitoring"].fix
    assert by["microphone"].status == "missing" and "> Microphone: turn on Spacedive." in by["microphone"].fix
    assert by["speech"].status == "optional" and not by["speech"].required   # optional live text: never asked, never a failure
    assert by["screen_recording"].status == "optional" and "Screen & System Audio Recording" in by["screen_recording"].fix  # optional, also with vision
    assert by["automation_notes"].fix.endswith("> Automation > Spacedive: turn on Notes.")
    assert by["automation_reminders"].status == "later" and by["automation_calendar"].status == "unknown"
    checks = list(by.values())
    assert not doctor.ready(checks)
    assert sorted(c.id for c in checks if c.required and c.status == "missing") == ["accessibility", "input_monitoring", "microphone"]


def test_doctor_old_macos_says_screen_recording():
    by = {c.id: c for c in doctor.evaluate({**ALL_GOOD, "screen_recording": False}, "Spacedive", 14)}
    assert "> Screen Recording:" in by["screen_recording"].fix


def test_doctor_unknown_permission_is_not_reported_as_granted():
    by = {c.id: c for c in doctor.evaluate({"accessibility": None, "microphone": "unknown"}, "Terminal", 15)}
    assert by["accessibility"].status == "unknown" and by["microphone"].status == "unknown"


def test_doctor_asks_the_app_itself(tmp_path):
    """The probe runs inside Spacedive.app (open -W -n -g … --args doctor --probe-json) and its stdout is read back."""
    def write_answer(cmd):
        out = Path(cmd[cmd.index("--stdout") + 1])
        out.write_text("some log line\nPROBE " + json.dumps(ALL_GOOD) + "\n")

    run = FakeRun(on_call=write_answer)
    app = tmp_path / "Spacedive.app"
    assert doctor.probe_in_app(app, run) == ALL_GOOD
    cmd = run.calls[0]["cmd"]
    assert cmd[:4] == ["/usr/bin/open", "-W", "-n", "-g"] and cmd[-3:] == ["--args", "doctor", "--probe-json"]
    assert doctor.probe_in_app(app, FakeRun()) is None                        # no answer: None, never a crash
    assert doctor.parse_probe("PROBE {broken") is None


def test_doctor_finds_only_our_app(tmp_path, monkeypatch):
    app = tmp_path / "Spacedive.app"
    (app / "Contents").mkdir(parents=True)
    import plistlib

    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.other.thing"}))
    monkeypatch.setenv("SPACEDIVE_APP", str(app))
    assert doctor.find_app() is None
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.spacedive", "CFBundleExecutable": "Spacedive"}))
    assert doctor.find_app() == app
    assert doctor.app_data_home(app).name == "Spacedive"
    assert doctor.app_check(app, tmp_path / "nodata").status == "missing"
    (tmp_path / "data/runtime").mkdir(parents=True)
    (tmp_path / "data/runtime/paths").write_text("x\ny\n")
    assert doctor.app_check(app, tmp_path / "data").status == "ok"


def test_doctor_buddy_and_browser_checks(tmp_path):
    assert doctor.buddy_check(tmp_path, True).status == "optional" and "build-buddy.sh" in doctor.buddy_check(tmp_path, True).fix
    assert doctor.buddy_check(tmp_path, False).fix.startswith("Install Xcode Command Line Tools")
    (tmp_path / "bin").mkdir()
    b = tmp_path / "bin/spacedive-buddy"
    b.write_text("#!/bin/sh\n")
    b.chmod(0o755)
    assert doctor.buddy_check(tmp_path, False).status == "ok"
    assert doctor.browser_check(lambda n: "/opt/bin/agent-browser").status == "ok"


def test_doctor_is_read_only_without_fix(monkeypatch, capsys):
    """Plain `doctor` never opens a pane, never asks for a key, never runs --request."""
    opened, launched = [], []
    monkeypatch.setattr(doctor, "gather", lambda **kw: (doctor.evaluate({**ALL_GOOD, "accessibility": False}, "Spacedive", 15), "Spacedive", None))
    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **k: launched.append(a) or subprocess.CompletedProcess(a, 0))
    monkeypatch.setattr(doctor, "fix", lambda *a, **k: opened.append(1))
    assert doctor.main([]) == 1
    assert opened == [] and launched == []
    out = capsys.readouterr().out
    assert "MISSING  Accessibility" in out and "Nothing was changed." in out


def test_doctor_fix_asks_app_then_opens_only_what_is_still_off(tmp_path):
    before = doctor.evaluate({**ALL_GOOD, "accessibility": False, "input_monitoring": False, "speech": "not_asked"}, "Spacedive", 15)
    after = {**ALL_GOOD, "accessibility": False}                           # the person allowed everything but Accessibility

    def answer(cmd):
        assert cmd[-1] == "--request" and "-g" not in cmd
        Path(cmd[cmd.index("--stdout") + 1]).write_text("PROBE " + json.dumps(after))

    opened: list[str] = []
    checks = doctor.fix(before, opener=opened.append, app=tmp_path / "Spacedive.app", run=FakeRun(on_call=answer),
                        holder="Spacedive", macos_major=15, out=lambda *_: None)
    assert opened == [doctor.PANES["accessibility"]]
    assert {c.id: c.status for c in checks}["input_monitoring"] == "ok"


def test_doctor_fix_stores_a_checked_key():
    stored = []
    checks = [doctor.key_check("", "", None)]
    doctor.fix(checks, opener=lambda u: None, ask_key=lambda: KEY, store_key=lambda k: stored.append(k) or "keychain",
               client=_client(lambda r: httpx.Response(200, json={})), out=lambda *_: None)
    assert stored == [KEY]
    stored.clear()
    doctor.fix(checks, opener=lambda u: None, ask_key=lambda: KEY, store_key=stored.append,
               client=_client(lambda r: httpx.Response(401)), out=lambda *_: None)
    assert stored == []                                                      # refused keys are never stored


# ------------------------------------------------------------------ uninstall

def _install_tree(tmp_path: Path) -> dict[str, Path]:
    import plistlib

    home = tmp_path / "home"
    p = uninstall.paths(home, env={})
    (p["dir"] / "spacedive").mkdir(parents=True)
    (p["dir"] / uninstall.MARKER).write_text("x")
    (p["dir"] / "apps/mac/scripts").mkdir(parents=True)
    (p["dir"] / "apps/mac/scripts/spacedive").write_text("#!/bin/sh\n")
    (p["app"] / "Contents").mkdir(parents=True)
    (p["app"] / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.spacedive"}))
    p["bin"].mkdir(parents=True)
    (p["bin"] / "spacedive").symlink_to(p["dir"] / "apps/mac/scripts/spacedive")
    (p["bin"] / "autodo").symlink_to(tmp_path / "someone-elses-autodo")    # a developer's own autodo: never touched
    for d in ("memory", "runtime", "models"):
        (p["data"] / d).mkdir(parents=True)
    (p["data"] / "memory/PROFILE.md").write_text("likes tea")
    (p["data"] / "routines.json").write_text("[]")
    (p["data"] / ".env").write_text(f"OPENROUTER_API_KEY={KEY}\nOTHER=1\n")
    p["agents"].mkdir(parents=True)
    (p["agents"] / "app.spacedive.routines.plist").write_text("<plist/>")
    (p["agents"] / "com.apple.other.plist").write_text("<plist/>")
    return p


def test_uninstall_removes_app_files_and_key_keeps_memory(tmp_path):
    p = _install_tree(tmp_path)
    plan = uninstall.make_plan(p)
    run, deleted = FakeRun(), []
    uninstall.execute(plan, run=run, keychain_delete=lambda: deleted.append(1) or True, out=lambda *_: None)
    assert not p["app"].exists() and not p["dir"].exists() and not (p["bin"] / "spacedive").exists()
    assert (p["bin"] / "autodo").is_symlink()
    assert not (p["data"] / "runtime").exists() and not (p["data"] / "models").exists()
    assert (p["data"] / "memory/PROFILE.md").read_text() == "likes tea" and (p["data"] / "routines.json").exists()
    assert (p["data"] / ".env").read_text() == "OTHER=1\n"
    assert deleted == [1]
    assert not (p["agents"] / "app.spacedive.routines.plist").exists() and (p["agents"] / "com.apple.other.plist").exists()
    cmds = [c["cmd"] for c in run.calls]
    assert ["/usr/bin/tccutil", "reset", "All", "app.spacedive"] in cmds and any(c[:2] == ["/bin/launchctl", "bootout"] for c in cmds)


def test_uninstall_all_removes_memory_too(tmp_path):
    p = _install_tree(tmp_path)
    uninstall.execute(uninstall.make_plan(p, everything=True), run=FakeRun(), keychain_delete=lambda: True, out=lambda *_: None)
    assert not p["data"].exists()


def test_uninstall_never_deletes_a_folder_it_did_not_make(tmp_path):
    p = _install_tree(tmp_path)
    (p["dir"] / uninstall.MARKER).unlink()
    plan = uninstall.make_plan(p)
    assert p["dir"] not in plan.remove and any("not made by install.sh" in n for n in plan.notes)
    assert "keep" in uninstall.describe(plan)


def test_uninstall_needs_confirmation(monkeypatch, tmp_path, capsys):
    tree = _install_tree(tmp_path)
    monkeypatch.setattr(uninstall, "paths", lambda: tree)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert uninstall.main([]) == 1
    assert (tmp_path / "home/Applications/Spacedive.app").exists()
    assert uninstall.main(["--dry-run"]) == 0


# ------------------------------------------------------------------ entry points and the installer script

def test_voice_mode_outside_the_app_explains_instead_of_crashing(monkeypatch, capsys):
    from spacedive import main as m

    monkeypatch.setattr(m, "_speech_usage_declared", lambda: False)
    monkeypatch.setattr("sys.argv", ["spacedive"])
    monkeypatch.setattr(m, "run_voice", lambda a: pytest.fail("must not start voice without the app"))
    assert m.main() == 2
    assert "spacedive doctor" in capsys.readouterr().err


def test_doctor_and_uninstall_are_commands(monkeypatch):
    from spacedive import main as m

    seen = []
    monkeypatch.setattr(doctor, "main", lambda a: seen.append(("doctor", a)) or 0)
    monkeypatch.setattr(uninstall, "main", lambda a: seen.append(("uninstall", a)) or 0)
    for argv in (["spacedive", "doctor", "--offline"], ["spacedive", "uninstall", "--dry-run"]):
        monkeypatch.setattr("sys.argv", argv)
        m.main()
    assert seen == [("doctor", ["--offline"]), ("uninstall", ["--dry-run"])]


def test_install_script_shape():
    s = (ROOT / "install.sh").read_text()
    assert subprocess.run(["/bin/sh", "-n", str(ROOT / "install.sh")]).returncode == 0
    assert 'OWNER="${SPACEDIVE_OWNER:-terencela}"' in s and 'REPO="${SPACEDIVE_REPO:-spacedive}"' in s
    assert "sudo " not in s.replace("with sudo", "")
    assert "-m spacedive.apikey install" in s and "-w \"$" not in s               # the key never goes on a command line (spacedive/apikey.py stores it)
    assert subprocess.run(["/bin/sh", "-n", str(ROOT / "apps/mac/app/install-app.sh")]).returncode == 0
    assert subprocess.run(["/bin/sh", "-n", str(ROOT / "apps/mac/scripts/spacedive")]).returncode == 0
