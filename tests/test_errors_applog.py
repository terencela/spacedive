"""The app log: crashes on the main thread are logged, and only the app process rotates the shared file."""
from __future__ import annotations

import sys
import threading

import pytest

from spacedive import applog


@pytest.fixture
def logdir(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SPACEDIVE_LOG", raising=False)
    monkeypatch.setattr(applog, "MAX_BYTES", 400)
    monkeypatch.setattr(applog, "_logger", None)
    monkeypatch.setattr(applog, "_path", None)
    monkeypatch.setattr(applog, "_rotates", False)
    yield tmp_path
    monkeypatch.setattr(applog, "_logger", None)
    monkeypatch.setattr(applog, "_path", None)


def test_a_helper_process_never_rotates(logdir):
    for i in range(40):
        applog.info("helper", f"line {i} " + "x" * 40)
    assert not (logdir / "spacedive.log.1").exists()
    assert (logdir / "spacedive.log").read_text().count("helper: line") == 40
    assert oct((logdir / "spacedive.log").stat().st_mode & 0o777) == "0o600"


def test_the_app_rotates_and_a_helper_follows_the_new_file(logdir):
    applog.info("helper", "before")  # a helper has the file open
    helper = applog._logger.handlers[0]
    assert isinstance(helper, applog._SharedLog)
    (logdir / "spacedive.log").rename(logdir / "spacedive.log.1")  # what the app's rollover does
    helper.emit(applog.logging.LogRecord("x", applog.logging.INFO, "", 0, "after rotation", None, None))
    assert "after rotation" in (logdir / "spacedive.log").read_text()
    assert "after rotation" not in (logdir / "spacedive.log.1").read_text()

    applog.own_rotation()
    for i in range(40):
        applog.info("app", f"line {i} " + "x" * 40)
    assert isinstance(applog._logger.handlers[0], applog._PrivateLog)
    assert (logdir / "spacedive.log.2").exists()


def test_main_thread_crash_is_logged_and_the_previous_hook_still_runs(logdir, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append(a[0]))
    monkeypatch.setattr(threading, "excepthook", lambda args: seen.append("thread"))
    applog.install_thread_hook()
    applog.install_thread_hook()  # twice: still one log line per crash
    try:
        raise ValueError("boom in AppKit callback")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    assert seen == [ValueError]
    log = (logdir / "spacedive.log").read_text()
    assert log.count("ERROR main thread: uncaught error (ValueError: boom in AppKit callback)") == 1

    t = threading.Thread(target=lambda: 1 / 0, name="worker")
    t.start()
    t.join()
    assert seen[-1] == "thread" and "ERROR thread worker: uncaught error (ZeroDivisionError" in (logdir / "spacedive.log").read_text()
    assert applog._rotates


def test_keyboard_interrupt_is_not_an_error(logdir, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append(a[0]))
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    applog.install_thread_hook()
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert seen == [KeyboardInterrupt]
    assert not (logdir / "spacedive.log").exists() or "ERROR" not in (logdir / "spacedive.log").read_text()
