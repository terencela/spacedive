"""The instant path: short spoken commands become key events before the router sees them.

Normal mode (talk key): only a sentence made of command words fires ("up", "3 times up",
"dreimal hoch", "press enter"). Anything else goes on to the router as before.

Game mode ("game mode on" / "Spielmodus an"): every command word fires from the partial
transcript the moment it appears, once per spoken word. Other words are ignored.
"game mode off" / "Spielmodus aus" ends it.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from spacedive.fast import instant
from spacedive.fast.game import GameListener, GameStream, apple_engine, toggle
from spacedive.fast.keys import Dispatcher, Sink
from spacedive.fast.mapping import MappingFile, Settings
from spacedive.fast.parse import BASE, describe, parse, viable

GAME_IDLE_OFF_S = 600.0  # always-listening game mode turns itself off after 10 minutes without a command


def _lang_t(de: str, en: str) -> str:
    try:
        from spacedive import lang

        return lang.t(de, en)
    except Exception:  # noqa: BLE001
        return en


def _dry_mode() -> bool:
    try:
        from spacedive.act import run_mode

        return run_mode.dry()
    except Exception:  # noqa: BLE001
        return False


def _frontmost_app() -> str:
    try:
        from spacedive.act.actions import frontmost_app

        return frontmost_app()
    except Exception:  # noqa: BLE001
        return ""


class Fast:
    def __init__(self, *, sink: Sink | None = None, mapping: MappingFile | None = None,
                 frontmost: Callable[[], str] | None = None, make_engine: Callable[..., Any] | None = None,
                 listen: bool = True, clock: Callable[[], float] = time.perf_counter,
                 commands: instant.Runner | None = None) -> None:
        self._sink = sink
        self._dispatcher: Dispatcher | None = None
        self.mapping = mapping or MappingFile()
        self.frontmost = frontmost or _frontmost_app
        self.make_engine = make_engine
        self.listen = listen  # False: never open a microphone (CLI, tests without a fake engine)
        self.clock = clock
        self.game = False
        self.stream = GameStream()
        self.listener: GameListener | None = None
        self.fired_in_utterance = 0
        self.toggled_in_utterance: str | None = None
        self.last_fire_at = 0.0
        self.log: list[dict[str, Any]] = []  # recent fires, for the bench and debugging
        self._lock = threading.RLock()
        self._front = ("", 0.0)
        self._idle_timer: threading.Timer | None = None
        # scroll, tabs, zoom, chords, click, type, open, again (spacedive/fast/instant.py): after the key words, same 1 ms path
        self.commands = commands or instant.Runner()

    # ------------------------------------------------------------ plumbing

    @property
    def dispatcher(self) -> Dispatcher:
        if self._dispatcher is None:
            if self._sink is None:
                import os

                if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("SPACEDIVE_FAST_FAKE") == "1":
                    from spacedive.fast.keys import FakeSink  # tests never press real keys on this Mac

                    self._sink = FakeSink()
                else:
                    from spacedive.fast.keys import QuartzSink

                    self._sink = QuartzSink()
            s = self.settings()
            self._dispatcher = Dispatcher(self._sink, tap_s=s.tap_s, gap_s=s.gap_s)
        return self._dispatcher

    def settings(self) -> Settings:
        return self.mapping.get()

    def words(self) -> dict[str, str]:
        s = self.settings()
        if not s.words and not s.apps:
            return {}
        app = ""
        if s.apps:
            name, at = self._front
            now = time.monotonic()
            if now - at > 0.3:
                name = self.frontmost() or ""
                self._front = (name, now)
            app = name
        return s.words_for(app)

    def _fire(self, steps: list, dry: bool, *, t0: float, source: str) -> None:
        if not steps:
            return
        self.fired_in_utterance += len(steps)
        self.last_fire_at = time.monotonic()
        self.log.append({"at": t0, "steps": [s.describe() for s in steps], "source": source, "dry": dry})
        del self.log[:-50]
        if dry:
            print(f"  ⚡ [dry] {describe(steps)}", flush=True)
            return
        self.dispatcher.submit(steps)
        print(f"  ⚡ {describe(steps)}  ({(self.clock() - t0) * 1000:.1f} ms)", flush=True)

    # ------------------------------------------------------------ talk key hooks

    def begin_utterance(self) -> None:
        """The talk key went down: fresh de-dup, and the game listener gives up the microphone."""
        with self._lock:
            self.stream.reset()
            self.fired_in_utterance = 0
            self.toggled_in_utterance = None
        if self.listener is not None:
            self.listener.pause()

    def on_partial(self, text: str, *, dry: bool = False) -> bool:
        """True: this partial belongs to the instant path, keep it away from the model (PartialController)."""
        t0 = self.clock()
        dry = dry or _dry_mode()
        if self.game:
            self._game_feed(text, dry, t0=t0, source="partial")
            return True
        if toggle(text, strict=True):
            return True
        custom = self.words()
        # An instant command is held back from the model too, so a mid-sentence open never races it.
        return viable(text, BASE.merged(custom) if custom else BASE) or self.commands.match(text) is not None

    def on_final(self, text: str, *, dry: bool = False) -> str | None:
        """A reply (maybe "") when the instant path handled it; None sends it on to the router."""
        t0 = self.clock()
        dry = dry or _dry_mode()
        try:
            if self.game:
                return self._game_final(text, dry, t0=t0)
            if self.toggled_in_utterance == "off":
                return _lang_t("Spielmodus aus", "Game mode off")
            return self._normal_final(text, dry, t0=t0)
        finally:
            with self._lock:
                self.stream.reset()
                self.fired_in_utterance = 0
                self.toggled_in_utterance = None
            if self.game and self.listener is not None:
                self.listener.resume()

    def _normal_final(self, text: str, dry: bool, *, t0: float) -> str | None:
        sw = toggle(text, strict=True)
        if sw == "on":
            return self.game_on(dry=dry)
        if sw == "off":
            return _lang_t("Spielmodus ist schon aus", "Game mode is already off")
        steps = parse(text, strict=True, custom=self.words() or None)
        if steps is None:
            said = self.commands.handle(text, dry=dry)
            if said is not None:
                self.log.append({"at": t0, "steps": [said], "source": "instant", "dry": dry})
                del self.log[:-50]
                print(f"  ⚡ {said}  ({(self.clock() - t0) * 1000:.1f} ms)", flush=True)
            return said
        self._fire(steps, dry, t0=t0, source="final")
        return ("[dry] " if dry else "") + describe(steps)

    def _game_final(self, text: str, dry: bool, *, t0: float) -> str | None:
        before = self.fired_in_utterance
        self._game_feed(text, dry, t0=t0, source="final")
        if not self.game or self.toggled_in_utterance == "off":
            return _lang_t("Spielmodus aus", "Game mode off")
        if self.fired_in_utterance or before or toggle(text, strict=False) == "on":
            return ""
        if parse(text, strict=False, custom=self.words() or None):
            return ""  # already fired from the partials of this sentence
        return None  # "open Safari" in game mode, said with the talk key: the router does it

    def _game_feed(self, text: str, dry: bool, *, t0: float, source: str) -> None:
        if toggle(text, strict=False) == "off":
            self.toggled_in_utterance = "off"
            self.game_off()
            return
        steps = parse(text, strict=False, custom=self.words() or None) or []
        with self._lock:
            new, holds = self.stream.feed(steps)
        if new:
            self._fire(new, dry, t0=t0, source=source)
        if holds and not dry:
            for key_name, secs in holds:
                self.dispatcher.set_hold(key_name, secs)

    # ------------------------------------------------------------ game mode

    def game_on(self, *, dry: bool = False) -> str:
        with self._lock:
            self.game = True
            self.stream.reset()
            self.last_fire_at = time.monotonic()
        s = self.settings()
        if s.listen == "always" and self.listen and not dry:
            self._start_listener()
        self._arm_idle()
        print(f"  🎮 game mode on (listen: {s.listen if self.listen and not dry else 'hold'})", flush=True)
        return _lang_t("Spielmodus an", "Game mode on")

    def game_off(self) -> str:
        with self._lock:
            was = self.game
            self.game = False
            listener, self.listener = self.listener, None
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
        if listener is not None:
            listener.stop()
        if self._dispatcher is not None:
            self._dispatcher.cancel()
        if was:
            print("  🎮 game mode off", flush=True)
        return _lang_t("Spielmodus aus", "Game mode off")

    def _start_listener(self) -> None:
        if self.listener is not None:
            return
        import os

        if self.make_engine is None and os.environ.get("PYTEST_CURRENT_TEST"):
            return  # tests never open the real microphone
        extra = list(self.words().keys())
        make = self.make_engine or (lambda p, f, e: apple_engine(p, f, e, words=extra))

        def partial(text: str) -> None:
            self._game_feed(text, False, t0=self.clock(), source="listen")

        def final(text: str) -> None:
            self._game_feed(text, False, t0=self.clock(), source="listen-final")

        def give_up(message: str) -> None:
            print(f"  ! game mode: microphone stopped ({message}). Hold the talk key to play.", flush=True)

        self.listener = GameListener(make, begin=self.stream.reset, on_partial=partial, on_final=final, on_give_up=give_up)
        self.listener.start()

    def _arm_idle(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()

        def check() -> None:
            if not self.game:
                return
            if time.monotonic() - self.last_fire_at >= GAME_IDLE_OFF_S - 1:
                print("  🎮 game mode off: nothing said for 10 minutes", flush=True)
                self.game_off()
            else:
                self._arm_idle()

        wait = max(1.0, GAME_IDLE_OFF_S - (time.monotonic() - self.last_fire_at))
        self._idle_timer = threading.Timer(wait, check)
        self._idle_timer.daemon = True
        self._idle_timer.start()

    def close(self) -> None:
        self.game_off()
