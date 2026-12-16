"""First start: a key that looks right starts Spacedive at once; the online check runs after start, in the
background. Fake OpenRouter only; nothing is spoken or shown for real."""
from __future__ import annotations

import time
from unittest.mock import Mock

import httpx
import pytest

from spacedive import apikey, setup

KEY = "sk-or-v1-" + "1a2b3c4d" * 8


@pytest.fixture
def key_in_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)


def fake(code=200, credits=(100.0, 10.0), delay=0.0, calls=None):
    def h(r: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(r.url.path)
        time.sleep(delay)
        if r.url.path.endswith("/key"):
            return httpx.Response(code, json={"data": {"limit": None, "limit_remaining": None}} if code == 200 else {})
        return httpx.Response(200, json={"data": {"total_credits": credits[0], "total_usage": credits[1]}})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_start_does_not_wait_for_the_network(key_in_env):
    calls, queued = [], []
    mac = setup.Mac(ask_key=Mock(side_effect=AssertionError("no dialog")), notify=Mock(), speak=Mock(),
                    client=fake(delay=3, calls=calls), later=queued.append)
    t0 = time.monotonic()
    assert setup.ensure_key(mac) is True
    assert time.monotonic() - t0 < 0.5 and calls == []  # no request before start
    assert len(queued) == 1  # the check is queued for after start


@pytest.mark.parametrize("code,credits,words", [
    (401, (1, 0), "does not know this key"),
    (402, (1, 0), "no credits"),
    (200, (5, 5), "no credits"),
])
def test_the_background_check_says_a_problem_once(key_in_env, code, credits, words):
    notes, spoken = [], []
    mac = setup.Mac(ask_key=Mock(side_effect=AssertionError("no dialog")), notify=notes.append,
                    speak=lambda *a, **k: spoken.append(a[0]), client=fake(code, credits), later=lambda fn: fn())
    assert setup.ensure_key(mac) is True
    assert len(notes) == 1 and words in notes[0] and len(spoken) == 1


def test_a_good_key_says_nothing(key_in_env):
    notes = []
    mac = setup.Mac(notify=notes.append, speak=Mock(side_effect=AssertionError("silent")), client=fake(),
                    later=lambda fn: fn())
    assert setup.ensure_key(mac) is True and notes == []


def test_a_failing_check_never_raises(key_in_env, monkeypatch):
    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("unchecked", "x"), None) if kw.get("offline")
                        else (_ for _ in ()).throw(RuntimeError("boom")))
    mac = setup.Mac(notify=Mock(), speak=Mock(), later=lambda fn: fn())
    assert setup.ensure_key(mac) is True


def test_the_default_runs_in_a_daemon_thread(monkeypatch):
    started = []

    class T:
        def __init__(self, target, name, daemon):
            started.append((name, daemon))

        def start(self):
            pass

    monkeypatch.setattr(setup.threading, "Thread", T)
    setup._in_background(lambda: None)
    assert started == [("key-check", True)]
