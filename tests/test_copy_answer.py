"""R8: a long answer can be read in full and copied. "Copy the answer" puts the whole last reply on the clipboard
(spacedive/read_aloud.copy_reply, main.handle); the panel's answer card scrolls through all of it and its Copy takes it all
(apps/mac/buddy/Panel.swift, spacedive/pointer/feed.REPLY_MAX)."""
from __future__ import annotations

from pathlib import Path

import pytest

from spacedive import main, read_aloud
from spacedive.pointer import feed

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("said", ["copy the answer", "copy your reply", "please copy the whole answer",
                                  "kopiere die Antwort", "copie la réponse", "copia la risposta", "copia la respuesta",
                                  "copy what you said"])
def test_asking_for_the_answer(said):
    assert read_aloud.wants_copy(said)


@pytest.mark.parametrize("said", ["copy", "copy this file to the desktop", "copy the answer from Anna's mail into Notes "
                                  "and send it to the team please", "answer the mail", "copy that"])
def test_other_requests(said):
    assert not read_aloud.wants_copy(said)


def test_the_whole_reply_goes_to_the_clipboard():
    long = "A long answer. " * 400
    got = []
    assert read_aloud.copy_reply(long, write=lambda t: got.append(t) or True) == "Copied."
    assert got == [long.strip()]
    assert read_aloud.copy_reply("", write=lambda t: pytest.fail("nothing to copy")) == "There is no answer to copy yet."
    assert read_aloud.copy_reply("x", write=lambda t: False) == "I couldn't copy the answer."


def test_copy_through_the_command_path_keeps_the_answer(monkeypatch):
    got, said = [], []
    monkeypatch.setattr(read_aloud, "_write_clipboard", lambda t: got.append(t) or True)
    monkeypatch.setattr(main, "deliver", lambda speaker, u, reply, dry=False: (said.append(reply), main._LAST_REPLY.__setitem__(0, reply)))
    monkeypatch.setattr(main.fast, "on_final", lambda *a, **k: None)

    class NoBrain:
        def evaluate(self, *a, **k):
            pytest.fail("no model for copy")

    main._LAST_REPLY[0] = "The flight leaves at 10:30 from gate B12, and the hotel is booked for three nights."
    try:
        for _ in range(2):  # asking again copies the answer again, not "Copied."
            assert main.handle(NoBrain(), None, "copy the answer", dry=False)
        assert got == [main._LAST_REPLY[0]] * 2 and said == ["Copied.", "Copied."]
    finally:
        main._LAST_REPLY[0] = ""


def test_the_panel_card_holds_the_whole_answer():
    assert feed.REPLY_MAX >= 8000
    swift = (ROOT / "apps/mac/buddy/Panel.swift").read_text()
    card = swift[swift.index("if let reply = item.reply {"):]
    card = card[:card.index("if let path = item.path")]
    assert "ScrollView(.vertical)" in card and "textSelection(.enabled)" in card
    assert "lineLimit" not in card  # never cut off in the card
