"""One caption per turn: the live words update in place and the final replaces them in the same view. Never the
top pill and the notch bubble at once, never an old answer caption behind the listening bubble."""
from __future__ import annotations

import json
from pathlib import Path

from spacedive.pointer import buddy

ROOT = Path(__file__).resolve().parents[1]


class FakeProc:
    def __init__(self, alive: bool = True):
        self.alive = alive

    def poll(self):
        return None if self.alive else 1


class FakeBuddy(buddy.Buddy):
    def __init__(self, alive: bool = True):
        super().__init__()
        self.sent: list[dict] = []
        self.proc = FakeProc(alive)

    def send(self, **msg) -> bool:  # noqa: D401
        if not self.proc.alive:
            return False
        self.sent.append(msg)
        return True


class FakePill:
    def __init__(self):
        self.shown: list[tuple[str, str]] = []
        self.hides = 0

    def set(self, state, text, revert_after=None):
        self.shown.append((state, text))

    def hide(self):
        self.hides += 1


def _turn(pill) -> None:
    pill.set("listening", "Hey")
    pill.set("listening", "Hey open")
    pill.set("listening", "Hey, open Safari")
    pill.set("heard", "Hey, open Safari.")
    pill.set("thinking", "Opening Safari")


def test_one_caption_surface_per_turn_while_the_buddy_runs():
    b, pill = FakeBuddy(), FakePill()
    buddy.mirror_overlay(pill, b)
    _turn(pill)
    assert pill.shown == []  # the top pill never draws a second copy of the words
    words = [m for m in b.sent if m.get("cmd") in ("listen_start", "partial", "caption")]
    assert [m["cmd"] for m in words].count("listen_start") == 1  # one caption per turn
    assert [m["text"] for m in words if m["cmd"] == "partial"] == ["Hey", "Hey open", "Hey, open Safari",
                                                                   "Hey, open Safari."]
    # Each partial is the whole sentence so far and the final is the last one: the bubble replaces its text in
    # place, it never adds a line or opens a second view.
    assert not any(m["cmd"] == "caption" for m in words)
    after = [m["cmd"] for m in b.sent[b.sent.index(words[-1]) + 1:]]
    assert "listen_start" not in after  # the final went into the same view, not a new one


def test_the_pill_is_the_one_caption_only_without_the_buddy():
    b, pill = FakeBuddy(alive=False), FakePill()
    buddy.mirror_overlay(pill, b)
    _turn(pill)
    assert pill.shown[0] == ("listening", "Hey") and pill.shown[-1] == ("thinking", "Opening Safari")
    assert b.sent == []


def test_swift_listening_clears_the_answer_caption_and_holds_new_ones():
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    marks = (ROOT / "apps/mac/buddy/Marks.swift").read_text()
    assert "func yieldToListening()" in marks
    start = main.index('case "listen_start":')
    partial = main.index('case "partial":')
    assert "marks.store.yieldToListening()" in main[start:partial]
    assert "marks.store.yieldToListening()" in main[partial:main.index('case "listen_end":')]
    cap = main[main.index('case "caption":'):main.index('case "marks_clear":')]
    assert "bubble.store.phase == .listening" in cap  # an answer never draws over the live words
    bubble = (ROOT / "apps/mac/buddy/Bubble.swift").read_text()
    body = bubble[bubble.index("func partial(_ text: String)"):bubble.index("func setLevel")]
    assert "transcript = text" in body and "transcript +=" not in body  # replace in place, never append


def test_partial_messages_are_one_json_line_each():
    b = FakeBuddy()
    b.listen_start()
    b.partial("open")
    b.partial("open Safari")
    for m in b.sent:
        assert "\n" not in json.dumps(m)
    assert [m["cmd"] for m in b.sent] == ["listen_start", "partial", "partial"]
