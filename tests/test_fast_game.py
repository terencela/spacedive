"""End to end on a fake screen: spoken text -> spacedive/fast -> key events -> a game in headless Chromium moves.

No key reaches this Mac: events go over CDP into an invisible browser page. Skipped when no
headless Chromium (Playwright cache) is installed.
"""

import time
from pathlib import Path

import pytest

from spacedive.fast.core import Fast
from spacedive.fast.mapping import MappingFile, parse_text
from spacedive.fast.testgame import find_headless

pytestmark = pytest.mark.skipif(find_headless() is None, reason="no headless Chromium in the Playwright cache")


class Mapping(MappingFile):
    def __init__(self, text=""):
        super().__init__(Path("/nonexistent"))
        self.settings = parse_text(text)

    def get(self):
        return self.settings


@pytest.fixture(scope="module")
def game():
    pytest.importorskip("websockets")
    from spacedive.fast.testgame import FakeGame

    g = FakeGame()
    yield g
    g.close()


@pytest.fixture
def play(game):
    game.eval("Object.assign(window.state, {x: 4, y: 4, jumps: 0, enters: 0, escapes: 0, tabs: 0, pages: 0, undo: 0, w: 0, holds: {}, log: []})")
    made = []

    def make(mapping="", front="Google Chrome"):
        f = Fast(sink=game.sink(), mapping=Mapping(mapping), frontmost=lambda: front, listen=False)
        made.append(f)
        return f

    yield make
    for f in made:
        f.close()


def test_normal_commands_move_the_player(game, play):
    f = play()
    assert f.on_final("3 times up") == "up ×3"
    assert f.on_final("zweimal links") == "left ×2"
    assert f.on_final("saute") == "space"
    assert f.on_final("open the folder up there") is None
    f.dispatcher.wait_idle()
    s = game.state()
    assert (s["x"], s["y"], s["jumps"]) == (2, 1, 1)


def test_game_mode_partial_stream_fires_each_word_once(game, play):
    f = play()
    f.on_final("game mode on")
    f.begin_utterance()
    for p in ["Up", "Up", "Up up", "Up up left", "Up up left left", "Up up left left jump", "Up up left left jump"]:
        f.on_partial(p)
    f.on_final("Up up left left jump.")
    f.dispatcher.wait_idle()
    s = game.state()
    assert (s["x"], s["y"], s["jumps"]) == (2, 2, 1)
    assert sum(1 for e in s["log"] if e[0] == "down") == 5


def test_hold_lasts_as_long_as_said(game, play):
    f = play()
    assert f.on_final("hold right for 0.4 seconds") == "hold right 0.4 s"
    time.sleep(0.7)
    held = game.state()["holds"]["ArrowRight"]
    assert len(held) == 1 and 330 <= held[0] <= 600, held


def test_custom_words_and_combos(game, play):
    f = play('[apps."Minecraft"]\nup = "w"\n', front="Minecraft")
    assert f.on_final("up up") == "w, w"
    assert f.on_final("undo") == "cmd+z"
    f.dispatcher.wait_idle()
    s = game.state()
    assert s["w"] == 2 and s["y"] == 2 and s["undo"] == 1
