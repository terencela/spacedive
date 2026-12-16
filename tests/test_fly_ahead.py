"""The pointer flies to the step's target while the safety check decides: feedback only, no input until approved
(spacedive/pointer/buddy.Buddy.fly_ahead, spacedive/act/agent)."""
from __future__ import annotations

import time

from spacedive import broker

from test_buddy_motion import fake_buddy

RECT = {"x": 10, "y": 20, "w": 40, "h": 20}


def test_the_flight_runs_during_the_question_and_the_click_waits_only_for_the_rest(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=0.4, warm=True)
    sent = []
    real = b.send
    b.send = lambda **m: sent.append(m) or real(**m)  # type: ignore[method-assign]
    try:
        t0 = time.monotonic()
        b.fly_ahead({"rect": RECT, "label": "Send"}, "Click")
        assert time.monotonic() - t0 < 0.2  # returned at once: the safety check runs meanwhile
        time.sleep(0.3)  # the question is answered after 0.3 s
        t1 = time.monotonic()
        b.fly_before_act({"rect": RECT, "label": "Send"}, "Click")
        waited = time.monotonic() - t1
        assert b.last_flight["status"] == "landed"
        assert waited < 0.35  # only what was left of the 0.4 s flight, not a new one
        assert len([m for m in sent if m["cmd"] == "point"]) == 1  # one flight, not two
    finally:
        b.close()


def test_a_different_target_flies_again(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=0.05, warm=True)
    sent = []
    real = b.send
    b.send = lambda **m: sent.append(m) or real(**m)  # type: ignore[method-assign]
    try:
        b.fly_ahead({"rect": RECT, "label": "Send"}, "Click")
        b.fly_before_act({"rect": {"x": 300, "y": 300, "w": 10, "h": 10}, "label": "Other"}, "Click")
        assert len([m for m in sent if m["cmd"] == "point"]) == 2
    finally:
        b.close()


def test_declined_step_calls_the_flight_off(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=5.0, warm=True)
    try:
        b.fly_ahead({"rect": RECT, "label": "Pay"}, "Click")
        assert b._landed
        b.call_off()
        assert b._landed == {} and getattr(b, "_ahead", None) is None
    finally:
        b.close()


def test_agent_flies_before_asking_and_clicks_only_after_yes(monkeypatch):
    """Order of events in the desktop loop: fly ahead, ask, then (yes) land and click; (no) call off, no click."""
    from spacedive.act import agent as loop
    from spacedive.pointer import buddy

    for answer in (True, False):
        events = []

        class B:
            def fly_ahead(self, action, verb):
                events.append("fly")

            def call_off(self):
                events.append("off")

            def fly_before_act(self, action, verb):
                events.append("land")

            def __getattr__(self, name):
                return lambda *a, **k: None

        class Ask:
            def ask(self, req):
                events.append("ask")
                return answer

        monkeypatch.setattr(buddy, "get", lambda: B())
        broker.use(broker.Broker(Ask(), None, policy="ask"))
        a = loop.Agent.__new__(loop.Agent)
        action = {"id": "b1", "kind": "click", "label": "Pay", "node": "n1", "role": "button", "rect": RECT}
        screen = {"fingerprint": "fp", "app": "Shop", "actions": [action]}
        a.state = {"goal": "pay", "screen": screen, "decision": {"choice": "b1", "operation": "CLICK", "confidence": 0.9,
                                                                   "probabilities": {"b1": 0.9}, "target": 0},
                   "history": [], "status": "predicted", "decisions": [], "text_calls": [], "started_at": None}

        class Desk:
            def act(self, *args, **kw):
                events.append("click")

        a.desktop = Desk()
        monkeypatch.setattr(loop.Agent, "_edit_again", lambda self, action: False, raising=False)
        monkeypatch.setattr(loop.Agent, "_executed", lambda self, *args, **kw: None)
        monkeypatch.setattr(loop.Agent, "_update_status", lambda self: None, raising=False)
        monkeypatch.setattr(loop.Agent, "_notify", lambda self, *args, **kw: None)
        monkeypatch.setattr(loop.Agent, "_elapsed", lambda self: 0)
        a.command("act", {"fingerprint": "fp"})
        if answer:
            assert events == ["fly", "ask", "land", "click"]
        else:
            assert events == ["fly", "ask", "off"]  # never clicked
