"""Onboarding's "model_changed" event restarts the engine once, so a key or model picked there is used at once."""
from spacedive import control, setup
from spacedive.pointer import buddy


def test_model_changed_restarts_once_when_setup_says_so(monkeypatch):
    quits = []
    monkeypatch.setattr(control, "quit_now", lambda: quits.append(1))
    monkeypatch.setattr(setup, "on_model_changed", lambda: "relaunch")
    buddy._on_event({"event": "model_changed"})
    import time
    for _ in range(50):
        if quits:
            break
        time.sleep(0.01)
    assert quits == [1]


def test_model_changed_without_an_app_does_not_quit(monkeypatch):
    quits = []
    monkeypatch.setattr(control, "quit_now", lambda: quits.append(1))
    monkeypatch.setattr(setup, "on_model_changed", lambda: "")
    buddy._on_event({"event": "model_changed"})
    assert quits == []
