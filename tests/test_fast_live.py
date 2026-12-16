"""LIVE: the old path (Spacedive intent call) against the instant path, on the same words. Skipped without a key.

Run with OPENROUTER_API_KEY set: uv run pytest -q tests/test_fast_live.py -s   (two tiny calls, well under $0.01)
"""

import os
import time
from pathlib import Path

import pytest

from spacedive.fast import keys as K
from spacedive.fast.core import Fast
from spacedive.fast.mapping import MappingFile, parse_text

_KEY = os.environ.get("TYPESAFE_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
pytestmark = pytest.mark.skipif(not _KEY or _KEY == "local", reason="LIVE: needs OPENROUTER_API_KEY or TYPESAFE_API_KEY")


class Mapping(MappingFile):
    def __init__(self):
        super().__init__(Path("/nonexistent"))
        self.settings = parse_text("")

    def get(self):
        return self.settings


@pytest.mark.parametrize("text,keys", [("3 times up", ["up", "up", "up"]), ("dreimal hoch", ["up", "up", "up"])])
def test_live_instant_path_beats_the_model(text, keys):
    from spacedive.brain.brain import Brain

    t0 = time.perf_counter()
    plan = Brain().evaluate(text, front="Finder")
    model_ms = (time.perf_counter() - t0) * 1000

    sink = K.FakeSink()
    f = Fast(sink=sink, mapping=Mapping(), frontmost=lambda: "", listen=False)
    f.dispatcher.tap_s = f.dispatcher.gap_s = 0
    t0 = time.perf_counter()
    f.on_final(text)
    assert sink.wait_for(1)
    fast_ms = (sink.events[0][0] - t0) * 1000
    f.dispatcher.wait_idle()
    print(f"\n{text!r}: model said {plan.action} {plan.args} in {model_ms:.0f} ms; instant path first key in {fast_ms:.3f} ms")
    assert sink.downs() == keys
    assert fast_ms * 50 < model_ms
