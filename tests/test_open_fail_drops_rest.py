""""open Fooo and write hello": when Fooo does not open, "write hello" is not done in whatever app is in front.
The open says it failed and that the rest was left (spacedive/main.py `handle`, `execute`)."""
from __future__ import annotations

from spacedive import main
from spacedive.brain.brain import Plan


class Brain:
    def __init__(self, plans: dict[str, Plan]) -> None:
        self.plans, self.asked = plans, []

    def evaluate(self, text: str) -> Plan:
        self.asked.append(text)
        return self.plans[text]


def _run(monkeypatch, opens: bool, *, utterance: str = "open Fooo and write hello"):
    said, ran = [], []
    monkeypatch.setattr(main, "deliver", lambda sp, u, reply, dry=False: said.append(reply))
    monkeypatch.setattr(main.guard, "reroute", lambda plan: plan)
    monkeypatch.setattr(main, "split_compound", lambda text: ["open Fooo", "write hello"])
    monkeypatch.setattr(main.actions, "focus_app", lambda name, timeout=0: False)
    monkeypatch.setattr(main.actions, "open_app", lambda name: opens)
    monkeypatch.setattr(main.actions, "type_text", lambda text: ran.append(("type", text)))
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    monkeypatch.setattr(main, "OVERLAY", main.NullOverlay())
    monkeypatch.setattr(main, "ding", lambda path: None)
    monkeypatch.setattr(main, "instant_allowed", lambda *a, **k: True)
    brain = Brain({
        "open Fooo": Plan("open Fooo", "open_app", 0.95, {"app": "Fooo"}),
        "write hello": Plan("write hello", "type_text", 0.95, {"text": "hello", "submit": False}),
    })
    first = Plan(utterance, "open_app", 0.95, {"app": "Fooo", "compound": True})
    assert main.handle(brain, None, utterance, dry=False, plan=first) is True
    return said, ran, brain


def test_the_rest_is_dropped_when_the_app_does_not_open(monkeypatch):
    said, ran, brain = _run(monkeypatch, opens=False)
    assert ran == []  # nothing typed into the app that happens to be in front
    assert brain.asked == ["open Fooo"]  # the second part was not even planned
    assert said == ["I couldn't open Fooo. So I left the rest."]


def test_the_rest_runs_when_the_app_opens(monkeypatch):
    said, ran, brain = _run(monkeypatch, opens=True)
    assert ran == [("type", "hello")]
    assert said[0] == "Opening Fooo."


def test_a_single_failed_open_says_only_that(monkeypatch):
    said = []
    monkeypatch.setattr(main.actions, "focus_app", lambda name, timeout=0: False)
    monkeypatch.setattr(main.actions, "open_app", lambda name: False)
    monkeypatch.setattr(main.guard, "reroute", lambda plan: plan)
    reply = main.execute(Plan("open Fooo", "open_app", 0.95, {"app": "Fooo"}))
    assert reply == "I couldn't open Fooo." and main._failed(reply)
    assert said == []


def test_a_refused_website_open_counts_as_failed(monkeypatch):
    monkeypatch.setattr(main.guard, "reroute", lambda plan: plan)
    monkeypatch.setattr(main.actions, "open_url", lambda url: False)  # the user said no to the script address
    reply = main.execute(Plan("open the installer", "open_website", 0.95, {"url": "https://x.test/a.pkg", "site": "x"}))
    assert main._failed(reply)
