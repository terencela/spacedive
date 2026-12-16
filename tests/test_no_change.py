"""A click or Return that changed nothing on the screen is told to the model, so it does not report done
(spacedive/act/effect.py, spacedive/live/tools.py, spacedive/act/agent.py)."""
from __future__ import annotations

from spacedive.act import effect
from spacedive.live.tools import ToolBox

from test_live import FakeHands


def test_which_steps_are_judged():
    assert effect.judged("click") and effect.judged("menu") and effect.judged("double_click")
    assert effect.judged("key", "enter") and effect.judged("key", "send_message") and effect.judged("key", "cmd+enter")
    assert not effect.judged("key", "tab") and not effect.judged("fill") and not effect.judged("scroll")


def test_notes_say_not_to_report_done():
    assert "not report the task done" in effect.note("click", "Send")
    assert "Send, Search or Submit" in effect.note("key", "Search field", "enter")


def test_watch_returns_on_the_first_change_and_gives_up_after_the_wait():
    t = [0.0]
    marks = iter(["a", "a", "b"])
    assert effect.watch(lambda: next(marks), "a", clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s)) is True
    t[0] = 0.0
    assert effect.watch(lambda: "a", "a", wait_s=0.3, clock=lambda: t[0],
                        sleep=lambda s: t.__setitem__(0, t[0] + s)) is False
    assert effect.watch(lambda: "a", None) is None  # the screen could not be read before: nothing claimed
    assert effect.watch(lambda: None, "a") is None


class Screen:
    """A fake screen whose mark changes only when an action has an effect."""

    def __init__(self, reacts: bool):
        self.v, self.reacts = 0, reacts

    def poke(self):
        if self.reacts:
            self.v += 1

    def mark(self):
        return self.v


def _toolbox(reacts: bool):
    hands = FakeHands()
    screen = Screen(reacts)
    for name in ("click_element", "click", "key"):
        real = getattr(hands, name)

        def wrapped(*a, _real=real, **k):
            _real(*a, **k)
            screen.poke()

        setattr(hands, name, wrapped)
    tb = ToolBox(hands)
    tb.mark = screen.mark
    return tb


def test_live_click_that_changed_nothing_says_so(monkeypatch):
    monkeypatch.setattr(effect, "WAIT_S", 0.05)
    out = _toolbox(False).run("click", {"element": "e1", "label": "Today"})
    assert out["ok"] is True and out["screen_changed"] is False and "changed nothing" in out["note"]
    out = _toolbox(True).run("click", {"element": "e1", "label": "Today"})
    assert out["screen_changed"] is True and "note" not in out


def test_live_return_that_changed_nothing_says_so(monkeypatch):
    monkeypatch.setattr(effect, "WAIT_S", 0.05)
    out = _toolbox(False).run("key", {"combo": "return"})
    assert out["screen_changed"] is False and "Submit" in out["note"]
    out = _toolbox(False).run("key", {"combo": "tab"})
    assert "screen_changed" not in out  # tab is not judged


def test_live_without_a_mark_claims_nothing():
    out = ToolBox(FakeHands()).run("click", {"element": "e1", "label": "Today"})
    assert out == {"ok": True, "clicked": "e1"}


def test_desktop_loop_tells_the_next_decision_and_doubts_the_done(monkeypatch):
    from spacedive.act import agent as loop

    a = loop.Agent.__new__(loop.Agent)
    screen = {"fingerprint": "fp", "app": "Safari", "actions": [{"id": "b1", "kind": "click", "label": "Search",
                                                                   "node": "n1", "role": "button"}]}
    a.state = {"goal": "search cats", "screen": screen, "decision": None, "history": [], "status": "ready",
               "decisions": [], "text_calls": [], "started_at": None, "record": False}
    a.record_dir = None
    a.stale_streak = 0

    class Desk:
        def fresh(self, *x):
            return True

    a.desktop = Desk()
    monkeypatch.setattr(loop.Agent, "_observe", lambda self: screen)  # the click changed nothing
    monkeypatch.setattr(loop.Agent, "_notify", lambda self, *x, **k: None)
    monkeypatch.setattr(loop.Agent, "_elapsed", lambda self: 0)
    decision = {"choice": "b1", "operation": "CLICK", "confidence": 0.9, "probabilities": {"b1": 0.9}, "target": 0,
                "latency_ms": 1, "usage": {}}
    a._executed(screen["actions"][0], "b1", decision, screen, None, None)
    assert any("changed nothing" in f for f in a.feedback)
    done = {"choice": "DONE", "operation": "DONE", "confidence": 0.9, "probabilities": {"DONE": 0.9}, "target": None}
    monkeypatch.setattr(loop.Agent, "_verified", lambda self, s: True)
    a.state["decision"] = dict(done)
    a.command("act", {"fingerprint": "fp"})
    assert a.state["status"] == "ready"  # not taken at once
    a.state["decision"] = dict(done)
    a.command("act", {"fingerprint": "fp"})
    assert a.state["status"] == "done"  # the second DONE goes to the check (here: yes)
