"""Voice and text, and changing a task while it runs.

* The pill's text field (apps/mac/buddy/Bubble.swift, spacedive/typed.py): Enter → the same path as a spoken final.
* Corrections mid-task (spacedive/amend.py): "no, not that one", "stop, do X instead", "also add Y" reach the running
  agent's goal, the run goes on from the current screen, the pill shows the new instruction.
* Esc stops a running task, but not while the field has the keyboard (spacedive/control.py).

Fakes only: no buddy process, no screen, no mouse, no keyboard, no microphone, no network."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from spacedive import amend, control, typed
from spacedive.act import agent as loop
from spacedive.pointer import buddy as buddy_mod
from tests.test_amend import compose, decision, make_agent
from tests.test_ui_round3 import FakeBuddy

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean():
    amend.reset()
    control.set_typing(False)
    yield
    amend.reset()
    control.set_typing(False)
    control.new_task()  # a "stop" in a test must not leave the global Stop set for later tests


# ---------------------------------------------------------------- what kind of correction it is

@pytest.mark.parametrize("said,kind,shown", [
    ("no, not that one", "fix", "no, not that one"),
    ("nein, den anderen", "fix", "nein, den anderen"),
    ("stop, do the slides instead", "redirect", "do the slides"),
    ("Stop. Open Safari instead.", "redirect", "Open Safari"),
    ("okay stop, write to Anna", "redirect", "write to Anna"),
    ("instead use Firefox", "redirect", "use Firefox"),
    ("stattdessen Safari öffnen", "redirect", "Safari öffnen"),
    ("also add Y", "add", "also add Y"),
    ("and also add a subject", "add", "and also add a subject"),
    ("add milk to the list", "add", "add milk to the list"),
    ("und auch Milch", "add", "und auch Milch"),
    ("write it to Andrew", "change", "write it to Andrew"),
])
def test_correction_kinds(said, kind, shown):
    assert amend.kind(said) == kind
    assert amend.instruction(said) == shown
    assert not amend.is_stop(said)  # none of these stops the task: it goes on with the change


def test_plain_stop_still_stops():
    for said in ("stop", "Stop!", "no stop", "cancel that", "abbrechen"):
        assert amend.is_stop(said)


def test_merge_words_each_kind_for_the_next_decision():
    goal = amend.merge("draft a new email", ["no, not that one", "stop, do X instead", "also add Y", "write it to Andrew"])
    lines = goal.splitlines()
    assert lines[0] == "draft a new email"
    assert "Correction of the last step" in lines[2] and lines[2].endswith("no, not that one")
    assert "New instruction, replaces the request" in lines[3] and "current screen" in lines[3]
    assert "In addition" in lines[4] and lines[4].endswith("also add Y")
    assert lines[5] == "- write it to Andrew"


# ---------------------------------------------------------------- the running agent takes them, no restart

@pytest.mark.parametrize("said,marker", [
    ("no, not that one", "Correction of the last step"),
    ("stop, write the subject Skydive instead", "New instruction"),
    ("also add the subject Skydive", "In addition"),
])
def test_correction_reaches_the_running_agent_and_it_goes_on_from_this_screen(monkeypatch, said, marker):
    goals = []

    def fake_choose(screen, goal, history, text_model=None):
        goals.append((goal, list(history)))
        if not screen["actions"][0]["value"]:
            return decision("e1", "TYPE_TEXT", text="Andrew")
        return decision("DONE", "DONE", target=None)

    monkeypatch.setattr(loop, "choose", fake_choose)
    a = make_agent("draft a new email to Andrew", [compose(), compose("Andrew"), compose("Andrew")])
    a.command("tick")  # step 1 done: To is filled
    assert len(a.state["history"]) == 1
    assert amend.intercept(said) == "amended"  # not "stopped", even when it starts with "stop,"
    observed = a.desktop.observe.call_count
    a.command("predict")
    goal, history = goals[-1]
    assert goal.startswith("draft a new email to Andrew\nChanges the user said") and marker in goal and said in goal
    assert len(history) == 1  # the run goes on: what it did stays, no restart from step 0
    assert a.desktop.observe.call_count == observed  # the screen it is on (still fresh) is the one it decides on
    assert a.state["base_goal"] == "draft a new email to Andrew" and a.state["amendments"] == [said]


# ---------------------------------------------------------------- the pill shows the new instruction

def test_redirect_shows_the_new_instruction_on_the_working_bar():
    b = FakeBuddy()
    b.begin("draft a new email")
    b.redirected("stop, open Safari instead")
    assert b.last == {"cmd": "working", "text": "Opening Safari", "task": True} and b.phase == "working"
    b.redirected("no, not that one")
    assert b.last["text"] == "No, not that one"
    assert not b.redirected("   ")


def test_redirect_while_the_talk_key_is_still_held_waits_for_release():
    b = FakeBuddy()
    b.state("listening", "also add Y")
    b.redirected("also add Y")
    assert b.phase == "listening" and b._task_pending
    b.listen_end()
    assert b.phase == "working"


def test_spoken_correction_then_idle_keeps_the_bar_of_the_running_task():
    """on_final: OVERLAY "heard" (mirrored) then show_correction; the bar must stay a task bar (no 15 s timeout)."""
    b = FakeBuddy()
    b.begin("draft a new email")
    b.state("listening", "write it to Andrew")  # the talk key during the task
    b.state("idle")  # released
    b.state("heard", "write it to Andrew")
    assert b.last["task"] is False  # the plain mirror alone would leave a bar that times out
    b.redirected("write it to Andrew")
    assert b.last == {"cmd": "working", "text": "Writing it to Andrew", "task": True}


def test_show_correction_drives_the_buddy_only_for_amendments(monkeypatch):
    from spacedive import main

    b = FakeBuddy()
    monkeypatch.setattr(buddy_mod.Buddy, "available", property(lambda self: True))
    monkeypatch.setattr(buddy_mod, "get", lambda: b)
    main.show_correction("stop", "stopped")
    main.show_correction("write it to Andrew", "same")
    assert b.sent == []
    main.show_correction("also add Y", "amended")
    assert b.last["cmd"] == "working" and b.last["text"] == "Also add Y"


def test_menu_bar_item_opens_the_field(monkeypatch):
    from spacedive import main

    b = FakeBuddy()
    monkeypatch.setattr(buddy_mod, "get", lambda: b)
    main._type_command()
    assert b.sent == [{"cmd": "type"}]


# ---------------------------------------------------------------- typed text: same path as speech

def _wait(pred, secs=2.0):
    end = time.monotonic() + secs
    while time.monotonic() < end and not pred():
        time.sleep(0.01)
    return pred()


def test_typed_event_submits_on_its_own_thread():
    got: list[tuple[str, str]] = []
    h = typed.handler(lambda text: got.append((text, threading.current_thread().name)))
    h({"event": "typed", "text": "  open   notes \n"})
    assert _wait(lambda: got)
    assert got == [("open notes", "typed-command")]  # never on the buddy's reader thread
    assert not threading.current_thread().name.startswith(amend.BACKGROUND_THREADS)


def test_typed_text_is_trimmed_capped_and_empty_is_ignored():
    got: list[str] = []
    h = typed.handler(got.append)
    h({"event": "typed", "text": "   "})
    h({"event": "typed"})
    h({"event": "other", "text": "x"})
    time.sleep(0.05)
    assert got == []
    h({"event": "typed", "text": "x" * 2000})
    assert _wait(lambda: got) and len(got[0]) == typed.MAX_CHARS


def test_typed_correction_reaches_the_running_task(monkeypatch):
    """The typed sentence goes where a spoken final goes: amend.intercept takes it while a task runs."""
    a = make_agent("draft a new email", [compose()])
    seen: list[str | None] = []
    h = typed.handler(lambda text: seen.append(amend.intercept(text, stop=lambda: None)))
    h({"event": "typed", "text": "make the subject Skydive"})
    assert _wait(lambda: seen) and seen == ["amended"]
    assert amend.take(a) == ["make the subject Skydive"]
    h({"event": "typed", "text": "stop"})
    assert _wait(lambda: len(seen) == 2) and seen[1] == "stopped"


def test_typing_event_sets_the_flag_and_typed_clears_it():
    h = typed.handler(lambda text: None)
    h({"event": "typing", "on": True})
    assert control.typing()
    h({"event": "typing", "on": False})
    assert not control.typing()
    h({"event": "typing", "on": True})
    h({"event": "typed", "text": "open notes"})
    assert not control.typing()


# ---------------------------------------------------------------- Esc: stop the task, not while typing

def test_one_esc_stops_a_running_task_and_never_quits():
    stopped, quit_ = threading.Event(), threading.Event()
    t = [0.0]
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6,
                          on_esc=control.esc_stops(stopped.set, running=lambda: True))
    assert key.esc_pressed() is True
    assert stopped.wait(1.0)
    t[0] = 0.2
    assert key.esc_pressed() is True  # a second Esc right after the stop is another stop, never a quit
    assert not quit_.wait(0.05)


def test_esc_twice_with_nothing_running_does_nothing():
    stopped, quit_ = threading.Event(), threading.Event()
    t = [0.0]
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6,
                          on_esc=control.esc_stops(stopped.set, running=lambda: False))
    assert key.esc_pressed() is False
    t[0] = 0.3
    assert key.esc_pressed() is False
    assert not quit_.wait(0.05) and not stopped.is_set()


def test_esc_stop_uses_the_running_agent_and_can_be_turned_off(monkeypatch):
    stopped = threading.Event()
    check = control.esc_stops(stopped.set)
    assert check() is False  # nothing running
    a = make_agent("draft a new email", [compose()])  # noqa: F841  (kept alive: amend holds weak refs)
    monkeypatch.setenv("SPACEDIVE_ESC_STOPS", "0")
    assert check() is False
    monkeypatch.delenv("SPACEDIVE_ESC_STOPS")
    assert check() is True and stopped.wait(1.0)


def test_esc_in_the_text_field_is_not_seen_by_the_tap():
    stopped = threading.Event()
    key = control.StopKey(on_stop=lambda: None, on_quit=lambda: None, quit_window_s=0.6,
                          on_esc=control.esc_stops(stopped.set, running=lambda: True))
    control.set_typing(True)
    assert key.plain_esc_event(sender=0, repeat=False) is False
    time.sleep(0.05)
    assert not stopped.is_set()  # Esc closed the field; the task goes on
    control.set_typing(False)
    key.plain_esc_event(sender=0, repeat=False)
    assert stopped.wait(1.0)


# ---------------------------------------------------------------- menu bar and Swift side

def test_menu_bar_lists_type_a_command_only_when_wired():
    from spacedive.voice.menubar import TYPE_TITLE, MenuBar

    assert MenuBar(lambda: None, lambda: None, on_type=lambda: None).titles()[1] == TYPE_TITLE
    assert TYPE_TITLE not in MenuBar(lambda: None, lambda: None).titles()


def test_swift_field_takes_the_keyboard_only_when_asked():
    bubble = (ROOT / "apps/mac/buddy/Bubble.swift").read_text()
    assert "final class KeyPanel: NSPanel" in bubble and "override var canBecomeKey: Bool { allowsKey }" in bubble
    assert "var allowsKey = false" in bubble  # never key by default: clicks on × or the bar do not steal focus
    assert bubble.count("panel.allowsKey = true") == 1 and "private func takeKeyboard" in bubble
    assert "if p == .typing {\n            takeKeyboard(panel)" in bubble
    assert "NSApp.activate" not in bubble and "makeKeyAndOrderFront" not in bubble  # the front app stays in front
    assert "didResignKeyNotification" in bubble and ".onExitCommand { store.cancelTyping() }" in bubble
    assert '"event": "typed"' in bubble and '"event": "typing"' in bubble
    assert ".onTapGesture { store.beginTyping() }" in bubble
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert 'case "type":' in main and "TypeHotKey.install" in main and '"typing"' in main
    hotkey = (ROOT / "apps/mac/buddy/HotKey.swift").read_text()
    assert 'defaultSpec = "cmd+shift+space"' in hotkey and "RegisterEventHotKey" in hotkey
    assert "SPACEDIVE_TYPE_KEY" in hotkey and "CGEventTap" not in hotkey  # no permission needed, no prompt


def test_swift_pill_is_a_notch_at_the_top_edge():
    notch = (ROOT / "apps/mac/buddy/Notch.swift").read_text()
    assert "struct NotchShape: InsettableShape" in notch and "auxiliaryTopLeftArea" in notch
    assert "guard looksBuiltIn(screen) else { return .none }" in notch  # external screens never get a fake camera gap
    assert "static func origin(for size: NSSize, frame: NSRect, visible: NSRect)" in notch
    bubble = (ROOT / "apps/mac/buddy/Bubble.swift").read_text()
    assert "NotchGeometry.metrics(for: s)" in bubble and "NotchGeometry.origin(" in bubble
    assert "LevelMeter(level: store.level" in bubble and "WorkingDots()" in bubble
    assert "isMovableByWindowBackground" not in bubble  # anchored to the notch, not dragged around
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text()
    assert "apps/mac/buddy/Notch.swift" in notices  # the notch code is credited
