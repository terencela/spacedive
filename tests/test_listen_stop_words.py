"""What is said while holding the talk key: a stop said on its own stops, a command that contains "stop" does not,
and a stopped task takes no more corrections. Fakes only: no microphone, no screen, no model."""
from __future__ import annotations

import threading

import pytest

from spacedive import amend, control


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(control, "release_held", lambda: [])
    amend.reset()
    control.new_task()
    yield
    amend.reset()
    control.new_task()  # the stops here end this thread's generation: later tests start a fresh one


@pytest.mark.parametrize("text", [
    "Stop.", "stop", "STOP!", "Stop, stop.", "Stopp, stopp.", "stop stop stop", "please stop", "Please, stop!",
    "Spacedive, stop.", "Hey Spacedive stop", "hey, spacedive, stop it", "Stopp, bitte.", "Stopp bitte", "aufhören",
    "bitte aufhören", "Hör auf!", "stop…", '"Stop."', "„Stopp!“", "okay stop it", "No, stop.", "Cancel.", "never mind",
    "abbrechen", "Arrête.", "arrête !", "Arrêtez.", "arrête-toi", "annule", "para", "pare", "basta", "fermati",
    "وقف.", "توقف", "توقّف", "قف!", "كفى", "停止。", "やめて", "멈춰", "Стоп!", "रुको",
])
def test_a_stop_said_on_its_own_stops(text):
    assert amend.is_stop(text)


@pytest.mark.parametrize("text", [
    "stop the music in Spotify", "stop the timer", "stop the timer at five", "open the stopwatch", "type stop",
    "cancel my subscription", "para el correo", "arrête la musique", "توقف عن التشغيل الآن واغلق النافذة",
    "[BLANK_AUDIO]", "", "…", "Open the notes fixture", "write it to Stoppani", "paragraph", "Öffne Safari",
    "stop, open Safari instead", "please", "Spacedive", "bitte", "stop the timer please",
])
def test_a_command_that_contains_stop_is_not_a_stop(text):
    assert not amend.is_stop(text)


class FakeAgent:
    def __init__(self, goal: str) -> None:
        self.cancel = threading.Event()
        self.state = {"goal": goal, "status": "ready"}
        control.register(self)


def test_a_stopped_task_takes_no_new_command_as_a_correction():
    a = FakeAgent("delete the old invoices")
    assert amend.attach(a) and amend.running() is a
    control.cancel_task()
    assert amend.running() is None
    assert amend.intercept("open Safari") is None  # a new command, not a note for the stopped task
    assert not amend.offer("open Safari", a)


def test_a_stopped_task_is_not_carried_on_by_a_follow_up():
    a = FakeAgent("delete the old invoices")
    amend.attach(a)
    a.cancel.set()
    amend.detach(a)
    assert amend.followup("no, open Safari instead") is None


def test_a_finished_task_is_still_carried_on():
    a = FakeAgent("draft a new email")
    amend.attach(a)
    a.state["status"] = "done"
    amend.detach(a)
    assert amend.followup("write it to Andrew") == "draft a new email. Then: write it to Andrew"


def test_only_a_working_agent_takes_notes():
    a = FakeAgent("open Notion")
    amend.attach(a)
    a.state["status"] = "predicted"
    assert amend.running() is a
    a.state["status"] = "unverified"
    assert amend.running() is None
