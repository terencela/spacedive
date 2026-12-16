"""What asks under the "risky" policy beyond the words: keys by what has focus, typed line breaks, the target's
other names and the dialog a button sits in (spacedive/broker Broker.risk)."""
from __future__ import annotations

import pytest

from spacedive.broker import AutoApprover, Broker, Request, cut, pressed
from spacedive.see.desktop import KEYS


def asks(kind, label, **kw) -> bool:
    ap = AutoApprover(False)
    kw.setdefault("goal", "")
    Broker(ap, None, policy="risky").check(kind, label, **kw)
    return bool(ap.asked)


@pytest.mark.parametrize("brk", ["\n", "\r", "\x03", "\x0b", "\x0c", "\u2028", "\u2029", "\x85"])
def test_typed_line_breaks_ask_because_they_press_return(brk):
    assert asks("type", "Type in Slack", app="Slack", detail=f"hi{brk}there")
    assert asks("fill", "Message", app="Notes", detail=f"hi{brk}there")


def test_tab_or_escape_then_a_space_asks_but_plain_text_runs():
    assert asks("type", "Type", app="Safari", detail="name\tand more")
    assert asks("type", "Type", app="Safari", detail="name\x1b then")
    assert not asks("type", "Type", app="Safari", detail="name\t")
    assert not asks("type", "Type", app="Safari", detail="hello there")


@pytest.mark.parametrize("name", ["backspace", "arrow_down", "arrow_up", "tab", "escape", "copy", "paste", "undo",
                                  "select_all", "address_bar"])
def test_quiet_keys_never_ask_because_of_their_help_text(name):
    assert not asks("key", KEYS[name], app="TextEdit", keys=(name, None))


@pytest.mark.parametrize("label", ["Press delete", "Press backspace", "Press down", "Press tab", "Press escape"])
def test_quiet_live_keys_run(label):
    assert not asks("key", label, app="TextEdit")


@pytest.mark.parametrize("label,app", [("Press cmd+enter", "Slack"), ("Press cmd+shift+d", "Mail"),
                                       ("Press cmd+delete", "Finder"), ("Press cmd+alt+delete", "Finder"),
                                       ("press ⇧⌘D", "Mail"), ("press ⌘↩", "Messages")])
def test_send_and_delete_chords_ask(label, app):
    assert asks("key", label, app=app)


def test_send_message_key_asks():
    assert asks("key", KEYS["send_message"], app="Safari", keys=("send_message", None))


def test_return_with_unknown_focus_runs_unless_the_task_or_app_says_send():
    assert not asks("key", KEYS["enter"], app="Safari", keys=("enter", None))
    assert not asks("key", "Return", app="Finder")
    assert asks("key", "Return", app="Safari", goal="send the invoice to Anna")
    assert asks("key", "Return", app="Slack")  # Return sends in a chat app
    assert asks("key", "Press enter (send)", app="Mail")


def test_return_decided_by_the_focused_element():
    send = {"label": "Send", "role": "AXButton"}
    assert asks("key", "Return", app="Safari", focus=send)
    assert asks("key", "Return", app="Safari", focus={"label": "", "role": "AXButton", "names": ["Submit order"]})
    assert asks("key", "Return", app="Slack", focus={"label": "Message #general", "role": "AXTextArea"})
    assert not asks("key", "Return", app="Mail", focus={"label": "Search", "role": "AXSearchField"})
    assert not asks("key", "Return", app="Safari", focus={"label": "Search", "role": "AXTextField"},
                    goal="send the invoice to Anna")  # a search field, whatever the task
    assert not asks("key", "Space", app="Safari", focus={"label": "Remember me", "role": "AXCheckBox"})
    assert asks("key", "Space", app="Safari", focus={"label": "Delete account", "role": "AXButton"})


def test_target_names_and_dialog_text():
    assert asks("click", "🗑", app="Mail", names=["delete-button"])
    assert asks("click", "Icon", app="Mail", names=["", "Move to Trash"])
    assert not asks("click", "Icon", app="Mail", names=["Bold"])
    assert asks("click", "OK", app="Finder", dialog="Delete Report 12? This cannot be undone.")
    assert asks("click", "Fortfahren", app="Finder", dialog="3 Nachrichten löschen?")
    assert not asks("click", "Cancel", app="Finder", dialog="Delete Report 12?")
    assert not asks("click", "Abbrechen", app="Finder", dialog="3 Nachrichten löschen?")
    assert not asks("click", "OK", app="Finder", dialog="The file was saved.")


def test_pressed_reads_specs_and_labels():
    assert pressed("Press cmd+shift+d") == ({"cmd", "shift"}, "d")
    assert pressed(KEYS["enter"], ("enter", None)) == (set(), "return")
    assert pressed("x", ("office:dup", ("d", ["command"]))) == ({"cmd"}, "d")
    assert pressed("press ⌘⌫: delete") == ({"cmd"}, "delete")
    assert pressed("Press ctrl+enter (send)") == ({"ctrl"}, "return")
    assert pressed("2048: arrow keys") is None


def test_questions_are_cut_at_a_word_and_drop_the_help_text():
    assert Request("key", KEYS["enter"]).question() == "Press: enter / return?"
    q = Request("click", "Open the quarterly report that was shared with the whole finance team yesterday").question()
    assert q.endswith("…?") and len(q) <= 70 and " the…" not in q
    assert cut("short", 60) == "short"


def test_a_click_found_by_pixels_asks_when_the_task_is_risky():
    assert asks("click", "Blue icon", app="Safari", blind=True, goal="delete my old photos")
    assert not asks("click", "Blue icon", app="Safari", blind=True, goal="open my photos")
    assert not asks("click", "Blue icon", app="Safari", goal="delete my old photos")  # a named element decides itself
