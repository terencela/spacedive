import os as _os0

_os0.environ.setdefault("SPACEDIVE_NO_KEYCHAIN", "1")  # tests never touch the real Keychain
_os0.environ["SPACEDIVE_NO_CAPTURE"] = "1"  # tests never capture the real screen: vision tests use fixtures
_os0.environ["SPACEDIVE_SECOND_LOOK"] = "0"  # no surprise image-chat calls when a fake Spacedive box finds nothing
_os0.environ["SPACEDIVE_VERIFY_DONE"] = "off"  # no surprise done-check model calls; verify tests turn it on themselves
_os0.environ.setdefault("SPACEDIVE_TRANSLATE", "off")  # fixed texts are never sent to a model in tests (live tests opt in)
_os0.environ.setdefault("SPACEDIVE_SETTINGS_FILE", "/nonexistent/spacedive-tests/.env")  # nor the real Settings file
_os0.environ["SPACEDIVE_ZERO_KEY"] = "off"  # no Codex CLI run, no Gemini call by surprise; zero-key tests turn it on
_os0.environ["SPACEDIVE_CODEX_BIN"] = "/nonexistent/spacedive-tests/codex"  # never the real Codex CLI
_os0.environ.setdefault("SPACEDIVE_PLAN", "off")  # no surprise planner calls; plan tests turn it on
_os0.environ["SPACEDIVE_AX_ENABLE"] = "off"  # no Accessibility flags set on the user's running browsers
_os0.environ["SPACEDIVE_FRESH_PROBE"] = "off"  # setup never starts the real app to read permissions (tests pass fakes)

import tempfile as _tempfile0

_os0.environ["SPACEDIVE_LOG_DIR"] = _tempfile0.mkdtemp(prefix="spacedive-test-logs-")  # tests never write ~/Library/Logs
_os0.environ["SPACEDIVE_RULES"] = _os0.path.join(_tempfile0.mkdtemp(prefix="spacedive-test-rules-"), "rules.json")  # never the real rules

import pytest

from spacedive import broker


@pytest.fixture(autouse=True)
def _auto_approve():
    """Existing engine tests act on fake desktops: approve everything, write no audit."""
    prev = broker._BROKER
    broker.use(broker.Broker(broker.AutoApprover(True), None))
    yield
    broker._BROKER = prev


import os as _os

_os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")  # tests never draw on the screen
_os.environ.setdefault("AUTODO_NOTIFY", "0")
_os.environ.setdefault("SPACEDIVE_WATCH", "off")  # no AX observer threads in tests; watch tests pass their own feeds
_os.environ.setdefault("SPACEDIVE_CLICK", "ax")  # engine tests keep the event-click path; mouse tests opt in


@pytest.fixture(autouse=True)
def _no_real_mouse(monkeypatch):
    """Tests never move the real cursor: the Quartz mouse sink is replaced by a recorder."""
    from spacedive.act import mouse

    monkeypatch.setattr(mouse, "QuartzSink", lambda: mouse.RecordingSink())


@pytest.fixture(autouse=True)
def _fresh_language():
    """Each test starts with no language heard yet (the last utterance must not leak between tests)."""
    from spacedive import lang

    lang.reset()
    yield
    lang.reset()


@pytest.fixture
def german(monkeypatch):
    """Pin replies to German (tests written against the German strings)."""
    monkeypatch.setenv("SPACEDIVE_LANG", "de")


@pytest.fixture(autouse=True)
def _restore_environ():
    """Code under test (config, setup, easyrun) may write os.environ directly: put it back after every test,
    so a fake key from one test never reaches a later live test."""
    saved = dict(_os.environ)
    yield
    if dict(_os.environ) != saved:
        _os.environ.clear()
        _os.environ.update(saved)


@pytest.fixture(autouse=True)
def _fresh_turn_guard():
    """deliver() drops the same reply to the same words within seconds (one reply per turn): never across tests."""
    import sys as _sys

    m = _sys.modules.get("spacedive.main")
    if m is not None and hasattr(m, "_DELIVERED"):
        m._DELIVERED[0] = ("", "", 0.0)
    yield
