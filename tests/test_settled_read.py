"""A step is judged from the read taken right after its input settled (spacedive/see/desktop.Desktop.observe,
spacedive/see/watch.Watcher.settle): no second read to confirm a change the watcher already saw start and stop."""
from __future__ import annotations

import threading
import time

from spacedive.see.desktop import SETTLE_STEP_S, Desktop
from spacedive.see.watch import Watcher

READ_S = 0.12  # one walk of a busy window (measured 0.1-0.4 s on real apps)


class Desk(Desktop):
    """The real observe/_settle, with a window read that takes READ_S and returns what the screen shows now."""

    def __init__(self, watcher, screens):
        self.watcher, self.after_input, self.input_t, self._pending = watcher, None, 0.0, None
        self.screens, self.reads = screens, 0

    def _snapshot(self, screenshot=False):
        time.sleep(READ_S)
        self.reads += 1
        return {"marker": self.screens[min(self.reads - 1, len(self.screens) - 1)]}


def _click_that_opens_a_menu(d: Desk, w: Watcher):
    d.after_input = {"kind": "click"}
    d._input_sent()
    threading.Timer(0.03, lambda: w.post("menu", "Finder")).start()  # the click's effect, seen by the watcher


def test_a_watched_change_is_judged_from_one_read():
    w = Watcher()
    d = Desk(w, ["menu open"])
    _click_that_opens_a_menu(d, w)
    t0 = time.monotonic()
    state = d.observe()
    took = time.monotonic() - t0
    assert state["marker"] == "menu open"
    assert d.reads == 1 and d.settle_reads == 1 and w.last_settle == "settled"
    # Change seen at 0.03 s + 0.12 s quiet + one read. Before: one more read and SETTLE_STEP_S on top (>= 0.54 s).
    assert took < 0.03 + 0.12 + READ_S + 0.15


def test_nothing_seen_yet_still_confirms_with_a_second_read():
    """No reaction within the first moment (a page that answers late): keep reading until two reads agree."""
    w = Watcher()
    d = Desk(w, ["before", "after", "after"])
    d.after_input = {"kind": "click"}
    d._input_sent()
    state = d.observe()
    assert w.last_settle == "quiet"
    assert state["marker"] == "after" and d.reads == 3


def test_no_watcher_keeps_the_old_way():
    d = Desk(None, ["a", "a"])
    d.after_input = {"kind": "click"}
    d.input_t = time.monotonic()
    d.observe()
    assert d.reads == 2


def test_settled_saves_a_read_and_a_pause_per_step():
    """Ten steps that each change the screen: the saving is one window read plus SETTLE_STEP_S per step."""
    def run(trust: bool) -> float:
        total = 0.0
        for _ in range(3):
            w = Watcher()
            d = Desk(w, ["x", "x"])
            _click_that_opens_a_menu(d, w)
            if not trust:
                w.settle = lambda *a, **k: setattr(w, "last_settle", "quiet") or 0.0  # as if it never saw the change
            t0 = time.monotonic()
            d.observe()
            total += time.monotonic() - t0
        return total / 3

    old, new = run(False), run(True)
    assert old - new > 0.5 * READ_S  # the confirmation read is gone
