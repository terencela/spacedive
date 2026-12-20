"""A sentence with two commands is cut only where a new command starts, and every word is kept
(spacedive/brain/brain.split_compound). Before: "open Calculator and add 2 and 2" became "open Calculator", "add 2"
and a lost "2"."""
from __future__ import annotations

import re

import pytest

from spacedive.brain.brain import looks_compound, split_compound


@pytest.mark.parametrize("said,parts", [
    ("open Calculator and add 2 and 2", ["open Calculator", "add 2 and 2"]),
    ("search for salt and pepper", ["search for salt and pepper"]),
    ("go to linkedin and search for Skyline", ["go to linkedin", "search for Skyline"]),
    ("open notes and write milk and bread", ["open notes", "write milk and bread"]),
    ("open Safari then go to apple.com and search for MacBook", ["open Safari", "go to apple.com", "search for MacBook"]),
    ("open Mail, and then reply to Anna and Ben", ["open Mail", "reply to Anna and Ben"]),
    ("öffne Notizen und schreib Milch und Brot", ["öffne Notizen", "schreib Milch und Brot"]),
    ("copy this and paste it into Notes", ["copy this", "paste it into Notes"]),
    ("add 2 and 2 then 3", ["add 2 and 2 then 3"]),
    ("type Tom and Jerry", ["type Tom and Jerry"]),
])
def test_split_only_where_a_new_command_starts(said, parts):
    assert split_compound(said) == parts


@pytest.mark.parametrize("said", [
    "open Calculator and add 2 and 2", "search for black and white photos and open the first one",
    "open Notes and write a list: eggs, milk and butter, then save it", "go to youtube and play rock and roll",
])
def test_every_word_is_kept(said):
    def words(s: str) -> list[str]:
        return re.findall(r"\w+", s.lower())

    got = split_compound(said)
    joined = words(" ".join(got))
    seps = {"and", "then"}
    assert [w for w in words(said) if w not in seps] == [w for w in joined if w not in seps]
    assert len(words(said)) - len(joined) == len(got) - 1  # only the joining word between parts is gone


def test_a_trailing_enter_stays_with_its_step():
    assert split_compound("type hello and press enter") == ["type hello and press enter"]
    assert split_compound("open notes and type hello and hit enter") == ["open notes", "type hello and hit enter"]


def test_compound_needs_two_commands():
    assert looks_compound("open Calculator and add 2 and 2")
    assert not looks_compound("search for salt and pepper")
    assert not looks_compound("add 2 and 2")
