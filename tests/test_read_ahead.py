"""The second speed win: the front window is read while the talk key is held, so a screen task starts from a
finished read instead of walking the window again after key up (spacedive/prep.py `read_ahead`, `early_screen`;
spacedive/act/agent.py `_observe`). The loop still checks the screen before its first step (Desktop.fresh)."""
from __future__ import annotations

import pytest

from spacedive import prep


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("AUTODO_EAGER", "on")
    monkeypatch.delenv("SPACEDIVE_READ_AHEAD", raising=False)
    desk = object()
    monkeypatch.setattr(prep, "_DESKTOP", desk)
    prep.clear()
    yield desk
    prep.clear()


def _screen(pid=42):
    return {"app": "Notes", "pid": pid, "actions": [{"id": 1, "label": "New Note"}], "fingerprint": "f1"}


def test_key_down_read_is_used_once_by_the_shared_desktop(_clean):
    reads = []
    assert prep.read_ahead(observe=lambda: reads.append(1) or _screen(), background=False)
    got = prep.early_screen(_clean, front_pid=lambda: 42)
    assert got is not None and got["app"] == "Notes" and reads == [1]
    assert prep.early_screen(_clean, front_pid=lambda: 42) is None  # used up: a second task reads for itself


def test_another_app_in_front_by_now_is_not_used(_clean):
    prep.read_ahead(observe=_screen, background=False)
    assert prep.early_screen(_clean, front_pid=lambda: 7) is None


def test_another_desktop_never_gets_it(_clean):
    prep.read_ahead(observe=_screen, background=False)
    assert prep.early_screen(object(), front_pid=lambda: 42) is None  # dry run wrapper, other node ids


def test_an_old_read_is_not_used(_clean, monkeypatch):
    prep.read_ahead(observe=_screen, background=False)
    real = prep.time.monotonic
    monkeypatch.setattr(prep.time, "monotonic", lambda: real() + prep.EARLY_MAX_AGE_S + 1)
    assert prep.early_screen(_clean, front_pid=lambda: 42) is None


def test_nothing_is_read_while_a_task_runs(_clean):
    reads = []
    with prep.task_running():
        assert not prep.read_ahead(observe=lambda: reads.append(1) or _screen(), background=False)
    assert reads == []


def test_it_can_be_turned_off(_clean, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_READ_AHEAD", "off")
    assert not prep.read_ahead(observe=_screen, background=False)


def test_a_failed_read_leaves_nothing(_clean):
    def boom():
        raise RuntimeError("AX timeout")

    prep.read_ahead(observe=boom, background=False)
    assert prep.early_screen(_clean, front_pid=lambda: 42) is None


def test_the_eager_preparation_reuses_the_key_down_read(_clean, monkeypatch):
    prep.read_ahead(observe=_screen, background=False)
    monkeypatch.setattr(prep, "_front_pid", lambda desktop: 42)
    observed = []
    monkeypatch.setattr(prep, "_default_observe", lambda: observed.append(1) or _screen())
    p = prep.start("open a new note", decide_route=lambda t: "desktop", observe=prep._default_observe,
                   choose=lambda screen, goal: {"operation": "click", "target": 1}, background=False)
    assert observed == [] and p.screen["app"] == "Notes"
    assert prep.early_screen(_clean, front_pid=lambda: 42) is not None  # still there for the task itself


def test_the_agent_starts_from_the_key_down_read(_clean, monkeypatch):
    from spacedive.act import agent

    used = []

    class Desk:
        def observe(self, screenshot=False):
            used.append("walked")
            return _screen()

    d = Desk()
    monkeypatch.setattr(prep, "early_screen", lambda desktop: used.append("early") or _screen())
    a = agent.Agent.__new__(agent.Agent)
    a.desktop, a.screenshots, a.goal_text = d, False, "open a new note"
    first = a._observe()
    assert used == ["early"] and first["app"] == "Notes"
    a.state = {"goal": "open a new note"}
    a._observe()  # later reads always walk the window
    assert used == ["early", "walked"]


def test_the_talk_key_starts_the_read():
    import inspect

    from spacedive import main

    src = inspect.getsource(main.run_option_space)
    assert "_prep.read_ahead()" in src.split("def on_press", 1)[1].split("def on_release", 1)[0]
