"""Stop controls: Stop task, Quit, the stop key, `autodo stop`, helpers dying with the main process."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from spacedive import control, single

ROOT = Path(__file__).resolve().parents[1]


def _gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not out or out.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


def test_cancel_task_sets_every_registered_agent_and_new_task_clears():
    class FakeAgent:
        def __init__(self):
            self.cancel = threading.Event()

    a, b = FakeAgent(), FakeAgent()
    control.register(a)
    control.register(b)
    control.new_task()
    assert not control.cancelled()
    assert control.cancel_task() >= 2
    assert a.cancel.is_set() and b.cancel.is_set() and control.cancelled()
    control.new_task()
    assert not control.cancelled()


def test_real_agent_registers_itself():
    from spacedive.act.agent import Agent

    class FakeDesktop:
        def observe(self, screenshot=False):
            return {"actions": [], "fingerprint": "x", "screenshot": ""}

        def close(self):
            pass

    control.new_task()
    agent = Agent("do something", desktop=FakeDesktop())
    control.cancel_task()
    assert agent.cancel.is_set()
    control.new_task()


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_web_agent_stops_when_cancelled():
    from spacedive.modes import web_agent

    calls = []

    def chat(*a, **k):
        calls.append(1)
        return {"action": "done", "say": "fertig"}

    control.cancel_task()
    try:
        assert web_agent.run("öffne example.com", browser=object(), chat=chat) == "Gestoppt."
        assert calls == []
    finally:
        control.new_task()


def test_stop_key_matches_control_option_esc_only():
    ctrl, opt, cmd = 1 << 18, 1 << 19, 1 << 20
    assert control.StopKey.matches(53, ctrl | opt)
    assert not control.StopKey.matches(53, ctrl)                 # Control-Esc alone
    assert not control.StopKey.matches(53, cmd | opt)            # Force Quit stays with macOS
    assert not control.StopKey.matches(53, ctrl | opt | cmd)
    assert not control.StopKey.matches(10, ctrl | opt)           # the talk key is not touched


def test_stop_key_once_stops_twice_quits():
    t = [100.0]
    got = []
    done = threading.Event()

    def rec(name):
        def f():
            got.append(name)
            done.set()
        return f

    key = control.StopKey(on_stop=rec("stop"), on_quit=rec("quit"), window_s=0.8, clock=lambda: t[0])
    assert key.pressed() == "stop"
    t[0] += 0.3
    assert key.pressed() == "quit"
    t[0] += 5.0
    assert key.pressed() == "stop"
    t[0] += 2.0                                                  # slow second press: another stop, not quit
    assert key.pressed() == "stop"
    deadline = time.monotonic() + 2
    while len(got) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(got) == ["quit", "stop", "stop", "stop"]


def test_descendants_and_terminate_kill_a_process_tree():
    parent = subprocess.Popen([sys.executable, "-c",
                               "import subprocess,time; subprocess.Popen(['sleep','30']); time.sleep(30)"])
    try:
        deadline = time.monotonic() + 5
        kids = []
        while not kids and time.monotonic() < deadline:
            kids = control.descendants(parent.pid)
            time.sleep(0.05)
        assert kids, "grandchild did not start"
        stopped = control.terminate(kids + [parent.pid], grace=2.0)
        assert parent.pid in stopped
        assert all(_gone(p) for p in kids + [parent.pid])
    finally:
        parent.kill()


def test_helpers_die_on_sigterm_of_the_main_process(tmp_path):
    """The main process installs the exit handlers, starts a helper, gets SIGTERM: the helper dies too."""
    out = tmp_path / "helper.pid"
    code = (
        "import subprocess,sys,time\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from spacedive import control\n"
        "control.install_exit_handlers()\n"
        "h = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(out)!r}, 'w').write(str(h.pid))\n"
        "time.sleep(60)\n"
    )
    main = subprocess.Popen([sys.executable, "-c", code], env={**os.environ, "SPACEDIVE_HOME": str(tmp_path)})
    try:
        deadline = time.monotonic() + 10
        while not (out.exists() and out.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        helper = int(out.read_text())
        os.kill(main.pid, signal.SIGTERM)
        main.wait(10)
        assert _gone(helper), "helper outlived the main process"
    finally:
        main.kill()


def test_stop_all_stops_instances_from_pid_file_and_helpers(tmp_path, monkeypatch):
    token = f"autodo-test-{os.getpid()}-{time.time_ns()}"
    main = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", token + "-main"])
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", token + "-helper"])
    pid_file = tmp_path / "runtime" / "spacedive.pid"
    pid_file.parent.mkdir()
    pid_file.write_text(str(main.pid))
    monkeypatch.setattr(control, "pid_files", lambda: [pid_file])
    monkeypatch.setattr(control, "MAIN_PATTERNS", (token + "-main",))
    monkeypatch.setattr(control, "helper_patterns", lambda: (token + "-helper",))
    try:
        found = control.find_running()
        assert found["main"] == [main.pid] and helper.pid in found["helpers"]
        lines: list[str] = []
        assert control.stop_all(lines.append) == 2
        assert _gone(main.pid) and _gone(helper.pid)
        assert not pid_file.exists()
        assert lines[-1].startswith("Spacedive is off (2 processes)")
        lines.clear()
        assert control.stop_all(lines.append) == 0
        assert lines == ["Spacedive is not running."]
    finally:
        main.kill()
        helper.kill()


def test_stop_cli_exits_zero_when_nothing_runs(tmp_path):
    env = {**os.environ, "SPACEDIVE_HOME": str(tmp_path), "AUTODO_HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, "-c",
                        f"import sys; sys.path.insert(0, {str(ROOT)!r}); from spacedive import control;"
                        "control.MAIN_PATTERNS=('no-such-autodo-process-xyz',);"
                        "control.helper_patterns=lambda: ('no-such-autodo-helper-xyz',);"
                        "control.pid_files=lambda: [];"
                        "sys.exit(control.main(['stop']))"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0
    assert "Spacedive is not running." in r.stdout


def test_single_forget_removes_only_our_pid_file(tmp_path):
    f = tmp_path / "spacedive.pid"
    single.remember(f)
    single.forget(f)
    assert not f.exists()
    f.write_text("1")
    single.forget(f)
    assert f.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit")
def test_menubar_builds_with_stop_and_quit():
    from AppKit import NSStatusBar  # type: ignore

    from spacedive.voice.menubar import MenuBar

    hit = []
    mb = MenuBar(on_stop=lambda: hit.append("stop"), on_quit=lambda: hit.append("quit"))
    mb.build()
    try:
        titles = [mb.menu.itemAtIndex_(i).title() for i in range(mb.menu.numberOfItems())]
        assert titles[0] == "Spacedive" and "Stop task" in titles and "Quit Spacedive" in titles
        stop = mb.menu.itemWithTitle_("Stop task")
        quit_ = mb.menu.itemWithTitle_("Quit Spacedive")
        stop.target().stopTask_(None)
        quit_.target().quitApp_(None)
        deadline = time.monotonic() + 2
        while len(hit) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sorted(hit) == ["quit", "stop"]
    finally:
        mb._timer.invalidate()
        NSStatusBar.systemStatusBar().removeStatusItem_(mb.item)


@pytest.mark.skipif(not (ROOT / "apps" / "mac" / "scripts" / "autodo").exists(), reason="developer launcher not in this copy")
def test_launchers_know_stop_and_jev_forwards_to_autodo():
    scripts = ROOT / "apps" / "mac" / "scripts"
    autodo = (scripts / "autodo").read_text()
    assert "stop|status)" in autodo and "spacedive.control" in autodo
    shim = (scripts / "spacedive").read_text()
    assert 'exec "${0:A:h}/autodo" "$@"' in shim
    r = subprocess.run(["zsh", str(scripts / "spacedive"), "--help"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "autodo stop" in r.stdout


def test_app_bundle_is_spacedive():
    build = (ROOT / "apps" / "mac" / "app" / "build.sh").read_text()
    assert 'NAME="${APP_NAME:-Spacedive}"' in build and 'APP="$DIST/$NAME.app"' in build and '"$DIST/$NAME.dmg"' in build
    assert 'info-plist.sh" "$NAME" "$BUNDLE_ID"' in build and '"$DIST/$NAME-app.zip"' in build  # the zip install.sh downloads
    assert "app.jev." not in build
    assert "app.spacedive" in (ROOT / "apps" / "mac" / "app" / "install-app.sh").read_text()
