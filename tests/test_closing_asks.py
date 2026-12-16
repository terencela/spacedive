"""Quitting an app or closing a window or tab asks every time (spacedive/broker/closing.py, Broker.check)."""
from __future__ import annotations

import pytest

from spacedive.broker import AutoApprover, Broker, allow_always, Request
from spacedive.broker.closing import chords_in, closing


@pytest.mark.parametrize("label", [
    "press ⌘Q", "Press cmd+q", "press command-W: close the tab or window", "Press ⌥⌘W", "press ⌘⌥W",
    "Press ⇧⌘Q", "Press ⌃W", "Press ctrl+w", "Press Ctrl Q", "Press alt+f4", "press ⌃F4", "Befehl-Q drücken",
    "Strg+W", "press control-command-Q",
])
def test_key_chords_that_quit_or_close(label):
    assert closing("key", label)


@pytest.mark.parametrize("label", [
    "press ⌘T", "Press cmd+shift+t", "press command-N", "Press ⌘H", "press ⌘M", "Press ctrl+tab", "press enter",
    "press q", "press w", "Press ⌘S: save the document", "Press option+w",
])
def test_other_keys_do_not(label):
    assert not closing("key", label)


def test_named_keys_and_specs():
    assert closing("key", "press something", key="quit_app")
    assert closing("key", "", key="close_tab_or_window")
    assert closing("key", "x", key="chord:command+option+w")
    assert closing("key", "press the Office shortcut", key="office:close", combo=("w", ["command"]))
    assert not closing("key", "x", key="chord:command+shift+t")
    assert not closing("key", "x", key="office:new", combo=("n", ["command"]))


def test_menus_and_scripts():
    assert closing("menu", "Safari › Quit Safari (⌘Q) (quit: confirm)")
    assert closing("menu", "File › Close Window (⌘W)")
    assert closing("menu", "Ablage › Fenster schließen")
    assert closing("menu", "Safari › Safari beenden")
    assert closing("menu", "File › Close All")
    assert not closing("menu", "View › Closed Captions")
    assert not closing("menu", "File › New Window (⌘N)")
    assert closing("script", "Control Mail", 'tell application "Mail" to quit')
    assert closing("script", "x", 'tell application "TextEdit"\nclose front document\nend tell')
    assert not closing("script", "x", 'tell application "TextEdit" to close front document saving yes')
    assert not closing("script", "x", 'tell application "Notes" to make new note')


def test_clicks_and_typing_never_count():
    assert not closing("click", "Close")  # a dialog's own Close button
    assert not closing("type", "Type", "press cmd+q to quit")  # text that only mentions a chord
    assert not closing("fill", "Search", "⌘W")


def test_chords_in_reads_every_spelling():
    assert chords_in("press ⌥⌘W then cmd+q") == [(frozenset({"alt", "cmd"}), "w"), (frozenset({"cmd"}), "q")]


@pytest.fixture
def always_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTODO_ALWAYS", str(tmp_path / "approvals.json"))
    return tmp_path


def test_risky_policy_still_asks_for_quit(always_file):
    approver = AutoApprover(True)
    b = Broker(approver, None, policy="risky")
    assert b.check("key", "press ⌘T", app="Safari") is True
    assert approver.asked == []  # an ordinary key runs by itself under "risky"
    assert b.check("key", "press command-W: close the tab or window", app="Safari", keys=("close_tab_or_window", None))
    assert len(approver.asked) == 1


def test_always_allow_does_not_count_for_closing(always_file):
    req = Request(kind="key", label="Press ⌘Q", app="Notes")
    allow_always(req)
    approver = AutoApprover(False)
    b = Broker(approver, None, policy="ask")
    assert b.check("key", "Press ⌘Q", app="Notes") is False  # asked, and the person said no
    assert len(approver.asked) == 1


def test_always_answer_is_yes_once_only(always_file):
    class Always:
        def __init__(self):
            self.n = 0

        def ask(self, req):
            self.n += 1
            return "always"

    a = Always()
    b = Broker(a, None, policy="ask")
    assert b.check("key", "Press ⌘W", app="Safari")
    assert b.check("key", "Press ⌘W", app="Safari")
    assert a.n == 2  # asked again: "Always allow" is not remembered for closing


def test_not_now_holds_the_no(always_file):
    class NotNow:
        n = 0

        def ask(self, req):
            NotNow.n += 1
            return "not_now"

    b = Broker(NotNow(), None, policy="ask")
    assert not b.check("menu", "Safari › Quit Safari (⌘Q)", app="Safari")
    assert not b.check("menu", "Safari › Quit Safari (⌘Q)", app="Safari")
    assert NotNow.n == 1


def test_audit_names_the_reason(always_file, tmp_path):
    import json

    audit = tmp_path / "audit.jsonl"
    b = Broker(AutoApprover(True), audit, policy="risky")
    assert b.check("key", "Press ⌘Q", app="Notes")
    row = json.loads(audit.read_text().splitlines()[-1])
    assert "quits the app" in row["by"]
