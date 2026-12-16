"""The screen loop hands the safety check what it needs: the focused field for keys, the control's other names,
the task's goal, and whether a click was found only by pixels."""
from spacedive import broker
from spacedive.act import agent as loop


def _agent(goal):
    a = loop.Agent.__new__(loop.Agent)
    a.state = {"goal": goal, "history": []}
    return a


def test_the_check_gets_focus_names_goal_and_pixel_flag(monkeypatch):
    seen = {}

    class B:
        def check(self, kind, label, **kw):
            seen.update(kw, kind=kind, label=label)
            return True

    monkeypatch.setattr(broker, "get", lambda: B())
    screen = {"app": "Mail", "actions": [
        {"id": "f1", "kind": "fill", "label": "Message", "focused": True},
        {"id": "b1", "kind": "click", "label": "Trash", "node": "n", "names": ["Trash", "", "delete-button"]},
    ]}
    a = _agent("delete the newsletter")
    assert a._approved(screen["actions"][1], "b1", screen, None)
    assert seen["names"] == ("Trash", "delete-button") and seen["goal"] == "delete the newsletter"
    assert seen["blind"] is False and seen["focus"] is None
    a._approved({"id": "k1", "kind": "key", "label": "Return", "key": "enter"}, "k1", screen, None)
    assert seen["focus"]["id"] == "f1"
    a._approved({"id": "p1", "kind": "click", "label": "the bin icon", "node": None}, "p1", screen, None)
    assert seen["blind"] is True
    a._approved({"id": "v1", "kind": "click", "label": "Send", "source": "vision"}, "v1", screen, None)
    assert seen["blind"] is True


def test_modifier_side_is_kept_as_the_modifier():
    from spacedive.live.tools import normalize_combo

    assert normalize_combo("rightcmd+delete") == "cmd+delete"  # never plain Delete
    assert normalize_combo("lshift+tab") == "shift+tab"
    assert normalize_combo("right option+left") == "alt+left"
