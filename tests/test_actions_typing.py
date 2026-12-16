"""Text into web fields that show a write a few milliseconds late (Gmail, ChatGPT, Slack, Notion): read back for a
moment, and never type the text a second time with keys. A stop holds back every write."""
from __future__ import annotations

import pytest

from spacedive import control
from spacedive.act import synth
from spacedive.act import typing as typ


class LateField:
    """A field that takes a write but shows it only on the `lag`-th read after it (or never: lag=None)."""

    def __init__(self, value="", lag=3, mode="selected"):
        self.value, self.lag, self.mode = value, lag, mode
        self.pending = None
        self.reads_since = 0
        self.log = []

    def field(self):
        def get(a):
            if a != "AXValue":
                return None
            if self.pending is not None:
                self.reads_since += 1
                if self.lag is not None and self.reads_since >= self.lag:
                    self.value, self.pending = self.pending, None
            return self.value

        def set_(a, v):
            self.log.append(a)
            if a == "AXFocused":
                return True
            if a == "AXSelectedText" and self.mode == "selected":
                self.pending, self.reads_since = v if not self.value else self.value + v, 0
                return True
            if a == "AXValue" and self.mode == "value":
                self.pending, self.reads_since = v, 0
                return True
            return False

        return typ.Field(get=get, settable=lambda a: True, set=set_, selected=lambda: 0, select=lambda s, n: True)


def run(f, text="hello there", goal="write hello there", role="AXTextArea"):
    sent = []
    how = typ.type_into(None, text, goal=goal, role=role, pid=7, field=f.field(), front=lambda: 7,
                        keys=lambda t, replace, pid: sent.append((t, replace)), sleep=lambda s: None)
    return how, sent


@pytest.fixture(autouse=True)
def _clean():
    control.CANCEL.clear()
    yield
    control.CANCEL.clear()


def test_a_write_that_shows_on_the_third_read_counts_as_placed_and_no_keys_go_out():
    f = LateField(lag=3)
    how, sent = run(f)
    assert how == typ.PLACED and sent == [] and f.value == "hello there"
    assert f.log.count("AXSelectedText") == 1 and "AXValue" not in f.log  # written once


def test_a_late_whole_value_write_counts_too():
    f = LateField(lag=4, mode="value")
    how, sent = run(f)
    assert how == typ.SET_VALUE and sent == []


def test_an_append_whose_write_shows_changed_but_not_as_planned_is_not_typed_again():
    f = LateField("Hi Anna,", lag=None)

    # the field takes the write and later shows something else than planned (an editor that reformats)
    fld = f.field()
    orig_get = fld.get

    def get(a):
        v = orig_get(a)
        return "Hi Anna, hel" if f.pending is not None and a == "AXValue" else v

    fld.get = get
    sent = []
    how = typ.type_into(None, "hello there", goal="add hello there", role="AXTextArea", pid=7, field=fld,
                        front=lambda: 7, keys=lambda t, r, pid: sent.append(t), sleep=lambda s: None)
    assert sent == [] and how == typ.PLACED


def test_a_field_that_ignores_every_write_still_gets_keys():
    f = LateField(lag=None)
    how, sent = run(f)
    assert how == typ.KEYS and sent == [("hello there", False)]


def test_a_stop_holds_back_every_write():
    f = LateField()
    control.CANCEL.set()
    with pytest.raises(synth.Stopped):
        run(f)
    assert f.log == []
