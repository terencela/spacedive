"""A click in a canvas app changes the picture while the Accessibility tree stays the same: the screen loop must
not tell the model "that click changed nothing" then. No real capture runs here (fake frames, no permission)."""
import numpy as np

from spacedive.act import moved


def _px(fill=200, box=None, h=120, w=160):
    px = np.full((h, w, 3), fill, dtype=np.float32)
    if box:
        y0, y1, x0, x1, v = box
        px[y0:y1, x0:x1] = v
    return px


def test_a_new_shape_on_a_canvas_counts_as_a_change():
    before = moved.tile_means(_px())
    after = moved.tile_means(_px(box=(20, 70, 30, 100, 20)))  # a dark rectangle drawn
    assert moved.differ(before, after)


def test_a_blinking_caret_or_tiny_noise_is_not_a_change():
    before = moved.tile_means(_px())
    after = moved.tile_means(_px(box=(10, 22, 10, 12, 0)))  # a caret-sized mark
    assert not moved.differ(before, after)
    assert not moved.differ(before, moved.tile_means(_px(fill=205)))  # a faint shade shift


def test_no_permission_or_no_picture_means_it_cannot_tell(monkeypatch):
    from spacedive.see import screen as scr

    calls = []
    monkeypatch.setattr(scr, "capture_allowed", lambda: False)
    monkeypatch.setattr(scr.CACHE, "get", lambda *a, **k: calls.append(a))

    class F:
        pid, window_id, cache = 7, 3, {}

    assert moved.after(F()) is False and calls == []  # never captures without Screen Recording already on
    assert moved.after(None) is False


def test_the_screen_loop_does_not_say_nothing_changed_when_the_picture_did(monkeypatch):
    from spacedive.act import agent as loop

    a = loop.Agent.__new__(loop.Agent)
    screen = {"fingerprint": "fp", "app": "Figma", "actions": [{"id": "b1", "kind": "click", "label": "Canvas",
                                                                  "node": "n1", "role": "group"}]}
    a.state = {"goal": "draw a box", "screen": screen, "decision": None, "history": [], "status": "ready",
               "decisions": [], "text_calls": [], "started_at": None, "record": False}
    a.record_dir = None
    a.stale_streak = 0
    monkeypatch.setattr(loop.Agent, "_observe", lambda self: screen)  # the Accessibility tree is unchanged
    monkeypatch.setattr(loop.Agent, "_notify", lambda self, *x, **k: None)
    monkeypatch.setattr(loop.Agent, "_elapsed", lambda self: 0)
    monkeypatch.setattr(moved, "held", lambda: "frame-before")
    monkeypatch.setattr(moved, "after", lambda prior: prior == "frame-before")  # ...but the picture moved
    decision = {"choice": "b1", "operation": "CLICK", "confidence": 0.9, "probabilities": {"b1": 0.9}, "target": 0,
                "latency_ms": 1, "usage": {}}
    a._executed(screen["actions"][0], "b1", decision, screen, None, None)
    assert not any("changed nothing" in f for f in getattr(a, "feedback", []))
    assert a.state["history"][-1]["screen_changed"] is True


def test_an_app_that_does_not_answer_is_told_to_the_model(monkeypatch):
    from spacedive.act import agent as loop

    a = loop.Agent.__new__(loop.Agent)
    a.state = {"goal": "x", "history": []}
    a.screenshots = False

    class Desk:
        def observe(self, screenshot=False):
            return {"app": "Busy", "fingerprint": "f", "not_responding": True}

    a.desktop = Desk()
    monkeypatch.setattr(loop.Agent, "_remember", lambda self, s: None)
    a._observe()
    a._observe()
    notes = [f for f in a.feedback if "not responding" in f]
    assert len(notes) == 1  # said once, not every look
