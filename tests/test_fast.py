"""Instant voice keys and game mode (spacedive/fast). Fake key sink and fake microphone only: no key ever reaches this Mac."""

import statistics
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from spacedive import fast
from spacedive.fast import keys as K
from spacedive.fast.core import Fast
from spacedive.fast.game import GameListener, GameStream, command_words, toggle
from spacedive.fast.mapping import MappingFile, parse_text
from spacedive.fast.parse import MAX_HOLD_S, MAX_PRESSES, MAX_TIMES, Step, normalize, parse, viable


def simple(steps):
    """[("up", 3), ("left", "hold", 2.0), ("release", "")] for easy asserts."""
    if steps is None:
        return None
    out = []
    for s in steps:
        if s.key == "release":
            out.append(("release", s.word))
        elif s.hold:
            out.append((s.key, "hold", s.hold_s))
        else:
            out.append((s.key, s.times))
    return out


class NoMapping(MappingFile):
    def __init__(self, text: str = ""):
        super().__init__(Path("/nonexistent/keys.toml"))
        self.settings = parse_text(text)

    def get(self):
        return self.settings


def make_fast(mapping_text: str = "", front: str = "", **kw) -> tuple[Fast, K.FakeSink]:
    sink = K.FakeSink()
    f = Fast(sink=sink, mapping=NoMapping(mapping_text), frontmost=lambda: front, **kw)
    f.dispatcher.tap_s = 0.0
    f.dispatcher.gap_s = 0.0
    return f, sink


# ---------------------------------------------------------------- parser, all languages

@pytest.mark.parametrize("text,expected", [
    # English
    ("up", [("up", 1)]), ("Down.", [("down", 1)]), ("left", [("left", 1)]), ("Right!", [("right", 1)]),
    ("space", [("space", 1)]), ("jump", [("space", 1)]), ("enter", [("enter", 1)]), ("return", [("enter", 1)]),
    ("escape", [("escape", 1)]), ("undo", [("cmd+z", 1)]), ("tab", [("tab", 1)]), ("page down", [("page_down", 1)]),
    ("page up", [("page_up", 1)]), ("press enter", [("enter", 1)]), ("press the left arrow please", [("left", 1)]),
    ("hey Spacedive, up", [("up", 1)]),
    # German
    ("hoch", [("up", 1)]), ("runter", [("down", 1)]), ("links", [("left", 1)]), ("rechts", [("right", 1)]),
    ("oben", [("up", 1)]), ("unten", [("down", 1)]), ("nach oben", [("up", 1)]), ("springen", [("space", 1)]),
    ("Rückgängig", [("cmd+z", 1)]), ("bitte Enter drücken", [("enter", 1)]), ("Bild runter", [("page_down", 1)]),
    ("Leertaste", [("space", 1)]),
    # French
    ("haut", [("up", 1)]), ("bas", [("down", 1)]), ("gauche", [("left", 1)]), ("droite", [("right", 1)]),
    ("à gauche", [("left", 1)]), ("saute", [("space", 1)]), ("échap", [("escape", 1)]), ("annuler", [("cmd+z", 1)]),
    ("entrée", [("enter", 1)]),
    # Italian
    ("su", [("up", 1)]), ("giù", [("down", 1)]), ("sinistra", [("left", 1)]), ("destra", [("right", 1)]),
    ("salta", [("space", 1)]), ("invio", [("enter", 1)]), ("annulla", [("cmd+z", 1)]),
    # Spanish
    ("arriba", [("up", 1)]), ("abajo", [("down", 1)]), ("izquierda", [("left", 1)]), ("derecha", [("right", 1)]),
    ("a la derecha", [("right", 1)]), ("saltar", [("space", 1)]), ("deshacer", [("cmd+z", 1)]),
])
def test_single_commands_in_five_languages(text, expected):
    assert simple(parse(text)) == expected


@pytest.mark.parametrize("text,expected", [
    ("3 times up", [("up", 3)]), ("three times up", [("up", 3)]), ("up three times", [("up", 3)]),
    ("up 3 times", [("up", 3)]), ("up x3", [("up", 3)]), ("3x up", [("up", 3)]), ("twice left", [("left", 2)]),
    ("dreimal hoch", [("up", 3)]), ("hoch dreimal", [("up", 3)]), ("3 mal hoch", [("up", 3)]), ("drei mal runter", [("down", 3)]),
    ("zweimal links dann dreimal rechts", [("left", 2), ("right", 3)]),
    ("trois fois à gauche", [("left", 3)]), ("deux fois haut", [("up", 2)]),
    ("tre volte giù", [("down", 3)]), ("su due volte", [("up", 2)]),
    ("tres veces arriba", [("up", 3)]), ("izquierda dos veces", [("left", 2)]),
    ("up up left", [("up", 1), ("up", 1), ("left", 1)]), ("Up, up, left.", [("up", 1), ("up", 1), ("left", 1)]),
    ("hoch hoch links", [("up", 1), ("up", 1), ("left", 1)]),
    ("arriba arriba izquierda", [("up", 1), ("up", 1), ("left", 1)]),
    ("up three times then left", [("up", 3), ("left", 1)]),
    ("5 up", [("up", 5)]),
])
def test_repeats_and_sequences(text, expected):
    assert simple(parse(text)) == expected


@pytest.mark.parametrize("text,expected", [
    ("hold left for 2 seconds", [("left", "hold", 2.0)]),
    ("hold left for two seconds", [("left", "hold", 2.0)]),
    ("hold right", [("right", "hold", None)]),
    ("hold space for a second", [("space", "hold", 1.0)]),
    ("hold up for 1.5 seconds", [("up", "hold", 1.5)]),
    ("links 2 Sekunden halten", [("left", "hold", 2.0)]),
    ("halte links 1,5 Sekunden", [("left", "hold", 1.5)]),
    ("halte rechts gedrückt", [("right", "hold", None)]),
    ("maintiens gauche 2 secondes", [("left", "hold", 2.0)]),
    ("tieni premuto destra per 3 secondi", [("right", "hold", 3.0)]),
    ("mantén izquierda 2 segundos", [("left", "hold", 2.0)]),
    ("release", [("release", "")]), ("loslassen", [("release", "")]), ("release left", [("release", "left")]),
])
def test_hold_and_release(text, expected):
    assert simple(parse(text)) == expected


def test_limits():
    assert simple(parse("50 times up")) == [("up", MAX_TIMES)]
    assert simple(parse("hold left for 99 seconds")) == [("left", "hold", MAX_HOLD_S)]
    steps = parse("20 times up 20 times down 20 times left")
    assert sum(s.times for s in steps) == MAX_PRESSES


@pytest.mark.parametrize("text", [
    "open the folder up there", "turn up the volume", "scroll down", "go back", "open the left sidebar",
    "what's up", "next tab", "new tab", "close tab", "hold on", "hold on a second", "wait a second",
    "enter the password", "type up and down", "ok google", "three times", "two", "up to you",
    "show me the links", "make it right", "write that down", "left the meeting", "space station news",
    "page through the document", "escape room near me", "undo the last email", "open Safari",
    "Spotify", "pause", "stop", "", "ok", "okay", "Okay.",
    "öffne den Ordner oben", "mach lauter", "zeig mir die Links", "rechts unten klicken", "geh nach oben auf der Seite",
    "Spiel starten", "links liegen lassen",
    "ouvre le dossier en haut", "monte le son", "clique à gauche du bouton",
    "apri la cartella su", "alza il volume", "vai a destra della pagina",
    "sube el volumen", "abre la carpeta de arriba", "haz clic a la izquierda",
])
def test_no_false_positives_in_normal_mode(text):
    assert parse(text) is None


def test_game_mode_is_looser():
    assert simple(parse("open the folder up there", strict=False)) == [("up", 1)]
    assert simple(parse("go left now and then jump", strict=False)) == [("left", 1), ("space", 1)]
    assert simple(parse("uh I think right", strict=False)) == [("right", 1)]
    assert simple(parse("write", strict=False)) == [("right", 1)]  # a usual mishearing, game mode only
    assert parse("write") is None
    assert parse("hello there", strict=False) is None
    assert simple(parse("ou, bas, gauche", strict=False)) == [("up", 1), ("down", 1), ("left", 1)]  # French "haut" as heard


def test_game_mode_hold_and_release_inside_a_long_sentence():
    got = simple(parse("up hold right for 2 seconds jump release up hold left let go down", strict=False))
    assert got == [("up", 1), ("right", "hold", 2.0), ("space", 1), ("release", ""), ("up", 1), ("left", "hold", None),
                   ("release", ""), ("down", 1)]
    stream = GameStream()
    fired = feed_all(stream, ["up", "up hold right", "up hold right jump", "up hold right jump release", "up hold right jump release up"])
    assert fired == [("up", 1), ("right", "hold", None), ("space", 1), ("release", ""), ("up", 1)]


def test_viable_prefixes():
    assert viable("three times")  # unfinished command: keep it from the model
    assert viable("press")
    assert viable("Up up")
    assert not viable("open the")
    assert not viable("up the volume")


def test_normalize():
    assert normalize("Giù, à GAUCHE!") == "giu a gauche"
    assert normalize("3x up") == "3 x up"
    assert normalize("1,5 Sekunden") == "1.5 sekunden"
    assert normalize("Up.") == "up"


# ---------------------------------------------------------------- game mode switch

@pytest.mark.parametrize("text", [
    "game mode on", "game mode", "Game mode, on.", "start game mode", "turn on game mode", "gamemode on",
    "Spielmodus an", "Spielmodus ein", "Spielmodus starten", "Spiel Modus an",
    "mode jeu activé", "activer le mode jeu", "modalità gioco attiva", "attiva la modalità gioco",
    "modo juego activado", "activa el modo juego",
])
def test_toggle_on(text):
    assert toggle(text) == "on"


@pytest.mark.parametrize("text", [
    "game mode off", "stop game mode", "exit game mode", "turn off game mode", "Spielmodus aus", "Spielmodus beenden",
    "beende den Spielmodus", "mode jeu désactivé", "quitter le mode jeu", "modalità gioco off", "esci dalla modalità gioco",
    "modo juego desactivado", "salir del modo juego",
])
def test_toggle_off(text):
    assert toggle(text) == "off"
    assert toggle(f"left left {text}", strict=False) == "off"


@pytest.mark.parametrize("text", ["what is game mode", "explain the Spielmodus", "play a game", "turn on the lights", "mode"])
def test_not_a_toggle(text):
    assert toggle(text) is None


# ---------------------------------------------------------------- de-dup of partial streams

def feed_all(stream: GameStream, partials, strict=False):
    fired = []
    for p in partials:
        new, holds = stream.feed(parse(p, strict=strict) or [])
        fired += simple(new)
        fired += [("set_hold", k, s) for k, s in holds]
    return fired


def test_each_word_fires_once():
    # What Apple speech really sends: the whole sentence so far, repeated, capitalised, then a final.
    stream = GameStream()
    assert feed_all(stream, ["Up", "Up", "Up up", "Up up", "Up up left", "Up up left."]) == [("up", 1), ("up", 1), ("left", 1)]


def test_revisions_never_double_fire():
    stream = GameStream()
    # "up" heard as "app" for a moment, then corrected; a later word changes but must not fire twice
    assert feed_all(stream, ["Up", "App", "Up up", "Up up lift", "Up up left"]) == [("up", 1), ("up", 1), ("left", 1)]


def test_dropped_word_that_comes_back_never_fires_twice():
    # Seen with whisper.cpp on growing audio: the recogniser loses "up" for a moment, then the final has it again.
    stream = GameStream()
    assert feed_all(stream, ["up.", "up. Left.", "Left.", "Left. Jump.", "Up. Up. Left. Jump."]) == [("up", 1), ("left", 1), ("space", 1)]


def test_full_rewrite_fires_only_what_is_longer():
    stream = GameStream()
    assert feed_all(stream, ["up up", "left left", "left left jump"]) == [("up", 1), ("up", 1), ("space", 1)]


def test_long_session_alignment_is_cheap():
    stream = GameStream()
    words = ["up", "down", "left", "right"] * 30
    t0 = time.perf_counter()
    for i in range(1, len(words) + 1):
        stream.feed(parse(" ".join(words[:i]), strict=False))
    # a revision deep in a long transcript
    stream.feed(parse(" ".join(words[:60] + ["jump"] + words[61:]), strict=False))
    assert (time.perf_counter() - t0) < 1.0
    assert len(stream.fired) == len(words)


def test_count_grows():
    stream = GameStream()
    assert feed_all(stream, ["up", "up three", "up three times", "up three times left"]) == [("up", 1), ("up", 2), ("left", 1)]


def test_count_first():
    stream = GameStream()
    assert feed_all(stream, ["three", "three times", "three times up"]) == [("up", 3)]


def test_hold_gets_duration_later():
    stream = GameStream()
    assert feed_all(stream, ["hold right", "hold right for", "hold right for 2 seconds"]) == [("right", "hold", None), ("set_hold", "right", 2.0)]


def test_reset_between_utterances():
    stream = GameStream()
    assert feed_all(stream, ["up"]) == [("up", 1)]
    stream.reset()
    assert feed_all(stream, ["up"]) == [("up", 1)]


def test_mixed_languages_and_noise_in_game_mode():
    stream = GameStream()
    seq = ["ok so", "ok so links", "ok so links links", "ok so links links et puis droite", "ok so links links et puis droite salta"]
    # "ok" is enter in game mode too: it is a command word
    assert feed_all(stream, seq) == [("enter", 1), ("left", 1), ("left", 1), ("right", 1), ("space", 1)]


# ---------------------------------------------------------------- the Fast path end to end (fake sink)

def test_normal_final_fires_keys_and_replies():
    f, sink = make_fast()
    reply = f.on_final("3 times up")
    assert reply == "up ×3"
    assert f.dispatcher.wait_idle()
    assert sink.downs() == ["up", "up", "up"]
    assert [e[1] for e in sink.events] == ["down", "up"] * 3


def test_normal_sentence_goes_to_router():
    f, sink = make_fast()
    assert f.on_final("open the folder up there") is None
    assert f.on_partial("open the folder up there") is False
    assert f.dispatcher.wait_idle()
    assert sink.events == []


def test_partials_of_a_command_are_kept_from_the_model():
    f, sink = make_fast()
    assert f.on_partial("three") is True
    assert f.on_partial("three times up") is True
    assert f.on_partial("game mode") is True
    assert f.on_partial("open") is False
    assert sink.events == []  # normal mode never fires on partials


def test_dry_run_sends_nothing():
    f, sink = make_fast()
    assert f.on_final("up up", dry=True) == "[dry] up, up"
    f.dispatcher.wait_idle()
    assert sink.events == []


def test_game_mode_partials_fire_once_and_final_does_not_repeat():
    f, sink = make_fast(listen=False)
    assert f.on_final("game mode on") == "Game mode on"
    assert f.game
    f.begin_utterance()
    for p in ["Up", "Up up", "Up up", "Up up left"]:
        assert f.on_partial(p) is True
    assert f.on_final("Up up left") == ""
    f.dispatcher.wait_idle()
    assert sink.downs() == ["up", "up", "left"]
    # next utterance starts fresh
    f.begin_utterance()
    f.on_partial("jump")
    f.on_final("jump")
    f.dispatcher.wait_idle()
    assert sink.downs() == ["up", "up", "left", "space"]


def test_game_mode_talk_key_sentence_still_reaches_router():
    f, sink = make_fast(listen=False)
    f.on_final("Spielmodus an")
    f.begin_utterance()
    f.on_partial("open")
    f.on_partial("open Safari")
    assert f.on_final("open Safari") is None
    f.dispatcher.wait_idle()
    assert sink.events == []


def test_game_mode_off_releases_held_keys():
    f, sink = make_fast(listen=False)
    f.on_final("game mode on")
    f.begin_utterance()
    f.on_partial("hold right")
    f.dispatcher.wait_idle()
    assert f.dispatcher.held() == ["right"]
    f.on_partial("hold right game mode off")
    assert not f.game
    assert f.dispatcher.held() == []
    assert [e[1:] for e in sink.events] == [("down", "right"), ("up", "right")]
    assert f.on_final("hold right game mode off") == "Game mode off"
    assert f.on_final("game mode off") == "Game mode is already off"


def test_german_replies(german):
    f, _sink = make_fast(listen=False)
    assert f.on_final("Spielmodus an") == "Spielmodus an"
    assert f.on_final("Spielmodus aus") == "Spielmodus aus"


def test_custom_words_per_app():
    toml = '''
[words]
fire = "space"
[apps."Minecraft"]
up = "w"
jump = "space"
[apps."Chess"]
"take back" = "cmd+z"
'''
    front = {"app": "Minecraft Launcher"}
    sink = K.FakeSink()
    f = Fast(sink=sink, mapping=NoMapping(toml), frontmost=lambda: front["app"], listen=False)
    f.dispatcher.tap_s = f.dispatcher.gap_s = 0
    assert f.on_final("fire") == "space"
    assert f.on_final("up") == "w"  # the app's word wins over the built-in one
    front["app"] = "Safari"
    f._front = ("", 0.0)
    assert f.on_final("up") == "up"
    front["app"] = "Chess"
    f._front = ("", 0.0)
    assert f.on_final("take back") == "cmd+z"
    f.dispatcher.wait_idle()
    assert sink.downs() == ["space", "w", "up", "cmd+z"]


def test_custom_word_in_game_mode():
    f, sink = make_fast('[words]\nfire = "space"\nfeuer = "space"\n', listen=False)
    f.on_final("game mode on")
    f.begin_utterance()
    for p in ["fire", "fire fire", "fire fire Feuer"]:
        f.on_partial(p)
    f.dispatcher.wait_idle()
    assert sink.downs() == ["space", "space", "space"]


# ---------------------------------------------------------------- mapping file

def test_mapping_file_parse_and_problems():
    s = parse_text('''
[words]
fire = "space"
bad = "hyperdrive"
num = 3
[apps."Minecraft"]
up = "w"
[game]
listen = "hold"
tap_ms = 20
gap_ms = 80
''')
    assert s.words == {"fire": "space"}
    assert s.apps == {"minecraft": {"up": "w"}}
    assert s.listen == "hold" and s.tap_s == 0.02 and s.gap_s == 0.08
    assert len(s.problems) == 2
    assert s.words_for("Minecraft: Java Edition") == {"fire": "space", "up": "w"}
    assert parse_text("not = [valid").problems


def test_mapping_file_reloads(tmp_path, monkeypatch):
    p = tmp_path / "keys.toml"
    p.write_text('[words]\nfire = "space"\n')
    m = MappingFile(p)
    assert m.get().words == {"fire": "space"}
    p.write_text('[words]\nfire = "enter"\n')
    import os

    os.utime(p, (time.time() + 5, time.time() + 5))
    m._checked = 0.0
    assert m.get().words == {"fire": "enter"}
    p.unlink()
    m._checked = 0.0
    assert m.get().words == {}


def test_env_overrides_listen(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_GAME_LISTEN", "hold")
    assert parse_text("").listen == "hold"


def test_example_file_is_valid():
    path = Path(fast.__file__).parent / "keys.example.toml"
    s = parse_text(path.read_text())
    assert s.problems == []
    assert s.words["fire"] == "space"
    assert s.apps["minecraft"]["up"] == "w"


# ---------------------------------------------------------------- keys and dispatcher

def test_key_specs():
    assert K.key("up").code == 126
    assert K.key("Page Down").name == "page_down"
    assert K.key("cmd+z") == K.Key("cmd+z", 6, 0x100000)
    assert K.key("cmd+shift+z").flags == 0x100000 | 0x20000
    assert K.key("w").code == 13 and K.key("space").code == 49 and K.key("esc").name == "escape"
    with pytest.raises(ValueError):
        K.key("hyper+z")
    with pytest.raises(ValueError):
        K.key("warp")


def test_dispatcher_tap_timing_and_order():
    sink = K.FakeSink()
    d = K.Dispatcher(sink, tap_s=0.02, gap_s=0.03)
    d.submit([Step("up", times=2), Step("left")])
    assert d.wait_idle()
    ev = sink.events
    assert [(e[1], e[2]) for e in ev] == [("down", "up"), ("up", "up"), ("down", "up"), ("up", "up"), ("down", "left"), ("up", "left")]
    assert ev[1][0] - ev[0][0] >= 0.018  # key stays down for one game frame
    assert ev[2][0] - ev[1][0] >= 0.028  # gap between repeats


def test_dispatcher_hold_runs_beside_taps():
    sink = K.FakeSink()
    d = K.Dispatcher(sink, tap_s=0, gap_s=0)
    d.submit([Step("right", hold=True, hold_s=0.2), Step("space")])
    assert sink.wait_for(3, 1.0)
    assert [(e[1], e[2]) for e in sink.events[:3]] == [("down", "right"), ("down", "space"), ("up", "space")]
    assert d.held() == ["right"]
    assert sink.wait_for(4, 1.0)
    assert sink.events[3][1:] == ("up", "right")
    assert 0.17 <= sink.events[3][0] - sink.events[0][0] <= 0.5


def test_dispatcher_release_and_cancel():
    sink = K.FakeSink()
    d = K.Dispatcher(sink, tap_s=0, gap_s=0)
    d.run_now([Step("left", hold=True), Step("up", hold=True)])
    assert d.held() == ["left", "up"]
    d.run_now([Step("release", word="left")])
    assert d.held() == ["up"]
    d.set_hold("up", 0.05)
    time.sleep(0.15)
    assert d.held() == []
    d.cancel()
    assert sorted(e[1:] for e in sink.events if e[1] == "up") == [("up", "left"), ("up", "up")]


def test_open_hold_is_capped():
    sink = K.FakeSink()
    d = K.Dispatcher(sink, tap_s=0, gap_s=0, max_hold_s=0.05)
    d.run_now([Step("left", hold=True)])
    time.sleep(0.15)
    assert d.held() == [] and sink.events[-1][1:] == ("up", "left")


def test_bad_key_does_not_kill_worker():
    sink = K.FakeSink()
    d = K.Dispatcher(sink, tap_s=0, gap_s=0)
    d.submit([Step("warp")])
    d.submit([Step("up")])
    assert d.wait_idle()
    assert sink.downs() == ["up"]


def test_default_sink_is_fake_under_pytest():
    f = Fast(mapping=NoMapping(), frontmost=lambda: "")
    assert isinstance(f.dispatcher.sink, K.FakeSink)


# ---------------------------------------------------------------- always-listening game mode (fake microphone)

class FakeEngine:
    """Stands in for AppleLiveSpeech: the test drives partial / final / error / silent stop."""

    made: list["FakeEngine"] = []

    def __init__(self, on_partial, on_final, on_error):
        self.on_partial, self.on_final, self.on_error = on_partial, on_final, on_error
        self._listening = False
        self.started = threading.Event()
        FakeEngine.made.append(self)

    def start(self):
        self._listening = True
        self.started.set()

    def stop(self):
        self._listening = False


def wait_until(cond, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def engines():
    FakeEngine.made = []
    yield FakeEngine.made
    FakeEngine.made = []


def test_always_listening_game_mode(engines):
    f, sink = make_fast(make_engine=FakeEngine)
    assert f.on_final("game mode on") == "Game mode on"
    assert wait_until(lambda: engines and engines[-1]._listening)
    e1 = engines[-1]
    for p in ["left", "left left", "left left jump"]:
        e1.on_partial(p)
    e1.on_final("left left jump")
    assert wait_until(lambda: len(engines) == 2 and engines[-1]._listening)  # a new session opens by itself
    engines[-1].on_partial("left")  # de-dup starts fresh for the new session
    f.dispatcher.wait_idle()
    assert sink.downs() == ["left", "left", "space", "left"]
    # talk key pressed in game mode: the listener lends the microphone, then takes it back
    f.begin_utterance()
    assert f.listener.paused and not engines[-1]._listening
    f.on_final("")
    assert wait_until(lambda: len(engines) == 3 and engines[-1]._listening)
    # "game mode off" said into the open microphone
    engines[-1].on_partial("Spielmodus aus")
    assert not f.game and f.listener is None and not engines[-1]._listening


def test_listener_restarts_after_silent_stop(engines, monkeypatch):
    monkeypatch.setattr(GameListener, "WATCH_S", 0.05)
    begins = []
    lst = GameListener(FakeEngine, begin=lambda: begins.append(1), on_partial=lambda t: None, on_final=lambda t: None, restart_s=0.01)
    lst.start()
    assert wait_until(lambda: engines and engines[-1]._listening)
    engines[-1]._listening = False  # Apple ended the session without a final (no speech)
    assert wait_until(lambda: len(engines) == 2 and engines[-1]._listening)
    assert len(begins) == 2
    lst.stop()


def test_listener_takes_the_microphone_back_after_a_lost_talk_key(engines, monkeypatch):
    monkeypatch.setattr(GameListener, "WATCH_S", 0.05)
    monkeypatch.setattr(GameListener, "PAUSE_MAX_S", 0.1)
    lst = GameListener(FakeEngine, begin=lambda: None, on_partial=lambda t: None, on_final=lambda t: None, restart_s=0.01)
    lst.start()
    assert wait_until(lambda: engines and engines[-1]._listening)
    lst.pause()  # the talk key took it, and its final never came
    assert wait_until(lambda: not lst.paused and len(engines) == 2 and engines[-1]._listening)
    lst.stop()


def test_listener_gives_up_after_repeated_failures(engines):
    class Broken(FakeEngine):
        def start(self):
            raise PermissionError("Speech Recognition not authorized")

    gave_up = threading.Event()
    lst = GameListener(Broken, begin=lambda: None, on_partial=lambda t: None, on_final=lambda t: None,
                       on_give_up=lambda m: gave_up.set(), restart_s=0.01)
    lst.start()
    assert gave_up.wait(6.0)
    assert not lst.running


def test_stale_session_callbacks_are_ignored(engines):
    got = []
    lst = GameListener(FakeEngine, begin=lambda: None, on_partial=got.append, on_final=lambda t: None, restart_s=0.01)
    lst.start()
    assert wait_until(lambda: engines and engines[-1]._listening)
    old = engines[-1]
    lst.pause()
    old.on_partial("up")  # arrives late from the closed session
    assert got == []
    lst.stop()


def test_command_words_for_the_recogniser():
    words = command_words(["fire"])
    assert "up" in words and "hoch" in words and "gauche" in words and "giu" in words and "fire" in words
    assert len(words) == len(set(words))


# ---------------------------------------------------------------- speed

def test_latency_final_text_to_key_down():
    """Final text in -> first key down in the sink, through the real worker thread. Target < 30 ms."""
    f, sink = make_fast()
    samples = []
    for i in range(300):
        sink.clear()
        t0 = time.perf_counter()
        f.on_final("3 times up" if i % 2 else "dreimal hoch")
        assert sink.wait_for(1, 1.0)
        samples.append((sink.events[0][0] - t0) * 1000)
        f.dispatcher.wait_idle()
    samples.sort()
    p50, p95 = statistics.median(samples), samples[int(len(samples) * 0.95)]
    print(f"\nfinal->key down: p50 {p50:.3f} ms, p95 {p95:.3f} ms")
    assert p95 < 30


def test_parse_is_fast_for_long_game_transcripts():
    text = " ".join(["up up left right jump"] * 40)  # a 45 s session of nonstop commands
    t0 = time.perf_counter()
    for _ in range(20):
        parse(text, strict=False)
    per = (time.perf_counter() - t0) / 20 * 1000
    assert per < 5, per


# ---------------------------------------------------------------- the hook in the command entry

def test_main_handle_takes_the_instant_path(monkeypatch):
    from spacedive import main

    f, sink = make_fast(listen=False)
    fast.use(f)
    try:
        brain = Mock()
        assert main.handle(brain, Mock(), "dreimal hoch", dry=False) is True
        brain.evaluate.assert_not_called()
        f.dispatcher.wait_idle()
        assert sink.downs() == ["up", "up", "up"]
        brain.evaluate.side_effect = RuntimeError("router reached")
        with pytest.raises(RuntimeError):
            main.handle(brain, Mock(), "open the folder up there", dry=True)
    finally:
        fast.use(None)


def test_module_hooks_never_raise(monkeypatch):
    class Boom:
        def on_final(self, *a, **k):
            raise RuntimeError("x")

        on_partial = begin_utterance = on_final

    fast.use(Boom())
    try:
        assert fast.on_final("up") is None
        assert fast.on_partial("up") is False
        fast.begin_utterance()
    finally:
        fast.use(None)


def test_ok_is_enter_only_in_game_mode():
    # "okay" alone is usually a reply; with the talk key it must not press return (it would send a chat draft)
    assert parse("okay") is None
    assert simple(parse("okay", strict=False)) == [("enter", 1)]
    assert simple(parse("ok spacedive up")) == [("up", 1)]
