"""A drag stopped half-way (Esc, the talk key) carries the item back and lets go where it was picked up."""
from __future__ import annotations

import pytest

from spacedive.act import drag, synth


class StoppingSink:
    def __init__(self, stop_on_drag: int = 5) -> None:
        self.events: list[tuple] = []
        self.drags = 0
        self.stop_on_drag = stop_on_drag

    def post(self, kind: str, x: float, y: float, always: bool = False) -> None:
        if kind == "drag" and not always:
            self.drags += 1
            if self.drags == self.stop_on_drag:
                raise synth.Stopped("stopped before this input event went out")
        self.events.append((kind, round(x, 1), round(y, 1), always))


def test_a_stop_mid_drag_puts_the_item_back_and_releases_at_the_start():
    sink = StoppingSink()
    with pytest.raises(synth.Stopped):
        drag.perform((100, 100), (500, 300), sink=sink, sleep=lambda s: None, mark=lambda x, y: None)
    kinds = [e[0] for e in sink.events]
    assert kinds.count("up") == 1 and kinds[-1] == "up"
    assert sink.events[-2][:3] == ("drag", 100.0, 100.0) and sink.events[-1][:3] == ("up", 100.0, 100.0)
    cleanup = sink.events[sink.events.index(next(e for e in sink.events if e[3])):]
    assert all(e[3] for e in cleanup)  # every event after the stop is sent as cleanup (goes out despite the stop)
    assert len(cleanup) >= 3  # glides back, not a jump


def test_a_sink_without_the_cleanup_flag_still_gets_the_way_back():
    events = []
    failed = []

    class Old:
        def post(self, kind, x, y):
            if kind == "drag" and len(events) == 4 and not failed:
                failed.append(1)
                raise RuntimeError("post failed")
            events.append((kind, round(x), round(y)))

    with pytest.raises(RuntimeError):
        drag.perform((10, 10), (90, 10), sink=Old(), sleep=lambda s: None, mark=lambda x, y: None)
    assert failed and events[-1] == ("up", 10, 10) and events[-2] == ("drag", 10, 10)


def test_a_finished_drag_is_unchanged():
    sink = drag.RecordingSink()
    drag.perform((0, 0), (40, 0), sink=sink, sleep=lambda s: None, mark=lambda x, y: None)
    assert sink.events[-1] == ("up", 40, 0) and [e[0] for e in sink.events].count("up") == 1
