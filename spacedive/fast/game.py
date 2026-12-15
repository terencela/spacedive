"""Game mode: fire keys from partial transcripts, each spoken word once.

A speech recogniser sends the whole sentence so far, again and again:
    "Up" -> "Up up" -> "Up up left" -> "Up up left" (final)
GameStream remembers what it already fired in this utterance and fires only what is new,
so "up" fires once per spoken word, not once per partial.

GameListener keeps a microphone session open while game mode is on (listen = "always"),
and starts a fresh one when the recogniser ends a session (silence, time limit, error).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from spacedive.fast import words as W
from spacedive.fast.parse import Step, normalize

_ON = re.compile(rf"\b{W.GAME_NAMES}\b")
_ON_STRICT = re.compile(
    rf"^(?:(?:please|bitte|por favor|per favore|s il te plait) )?(?:(?:{W.ON_WORDS}) (?:the |le |la |el |den |il )?)?"
    rf"{W.GAME_NAMES}(?: (?:{W.ON_WORDS}))?(?: (?:please|bitte))?$"
)
_OFF_STRICT = re.compile(
    rf"^(?:(?:please|bitte) )?(?:(?:{W.OFF_WORDS}) (?:the |le |la |el |den |il |de la |du )?)?"
    rf"{W.GAME_NAMES}(?: (?:{W.OFF_WORDS}))?(?: (?:please|bitte))?$"
)
_OFF_LOOSE_AFTER = re.compile(rf"\b{W.GAME_NAMES} (?:{W.OFF_WORDS})\b")
_OFF_LOOSE_BEFORE = re.compile(rf"\b(?:{W.OFF_WORDS}) (?:the |le |la |el |den |il |de la |du |dalla |del )?{W.GAME_NAMES}\b")


def toggle(text: str, *, strict: bool = True) -> str | None:
    """ "on", "off" or None. Strict: the whole sentence is the switch. Loose (in game mode): only "off" counts, anywhere."""
    t = normalize(text)
    if not t:
        return None
    if strict:
        if _OFF_STRICT.match(t) and _has_off(t):
            return "off"
        if _ON_STRICT.match(t):
            return "on"
        return None
    if _OFF_LOOSE_AFTER.search(t) or _OFF_LOOSE_BEFORE.search(t):
        return "off"
    if _ON.search(t):
        return "on"
    return None


_OFF_WORD = re.compile(rf"\b{W.OFF_WORDS}\b")


def _has_off(t: str) -> bool:
    return bool(_OFF_WORD.search(_ON.sub(" ", t)))


class GameStream:
    """What was already fired in this utterance, lined up against each new transcript.

    The new transcript is matched to the fired keys in order (longest common subsequence,
    earliest positions). Only command words after the last matched one fire. So a word the
    recogniser drops and brings back later never fires twice, and a sentence that grows
    fires only its new end.
    """

    def __init__(self) -> None:
        self.fired: list[Step] = []
        self.lock = threading.Lock()

    def reset(self) -> None:
        with self.lock:
            self.fired = []

    def feed(self, steps: list[Step]) -> tuple[list[Step], list[tuple[str, float]]]:
        """(new steps to fire now, held keys that just got a duration)."""
        new: list[Step] = []
        holds: list[tuple[str, float]] = []
        with self.lock:
            pairs = _align(self.fired, steps)
            for fi, si in pairs:
                f, s = self.fired[fi], steps[si]
                if not s.hold and s.times > f.times:  # "up" -> "up three times": two more
                    new.append(Step(s.key, times=s.times - f.times, word=s.word))
                    self.fired[fi] = s
                elif s.hold and s.hold_s is not None and f.hold_s is None:  # "hold right" -> "... for 2 seconds"
                    holds.append((s.key, s.hold_s))
                    self.fired[fi] = s
            if pairs:
                start = pairs[-1][1] + 1
            else:
                start = len(self.fired)  # nothing lines up (the recogniser rewrote it all): only a longer list fires
            for s in steps[start:]:
                new.append(s)
                self.fired.append(s)
        return new, holds


def _same(a: Step, b: Step) -> bool:
    return a.key == b.key and a.hold == b.hold


def _align(fired: list[Step], steps: list[Step]) -> list[tuple[int, int]]:
    """Index pairs of a longest common subsequence, using the earliest positions in `steps`."""
    n, m = len(fired), len(steps)
    if not n or not m:
        return []
    k = 0
    while k < n and k < m and _same(fired[k], steps[k]):  # the usual case: the sentence only grew
        k += 1
    pairs = [(i, i) for i in range(k)]
    if k == n or k == m:
        return pairs
    F, S = fired[k:], steps[k:]
    a, b = len(F), len(S)
    L = [[0] * (b + 1) for _ in range(a + 1)]  # L[i][j] = LCS of F[i:], S[j:]
    for i in range(a - 1, -1, -1):
        for j in range(b - 1, -1, -1):
            L[i][j] = L[i + 1][j + 1] + 1 if _same(F[i], S[j]) else max(L[i + 1][j], L[i][j + 1])
    i = j = 0
    while i < a and j < b and L[i][j]:
        if _same(F[i], S[j]) and L[i][j] == L[i + 1][j + 1] + 1:
            pairs.append((k + i, k + j))
            i += 1
            j += 1
        elif L[i + 1][j] == L[i][j]:
            i += 1  # skip a fired key first, so the match in `steps` stays as early as it can
        else:
            j += 1
    return pairs


def command_words(extra: list[str] | None = None) -> list[str]:
    """Short words to bias the recogniser toward (SFSpeech contextualStrings, max ~100 useful)."""
    out: list[str] = []
    for phrases in W.KEY_WORDS.values():
        out.extend(p for p in phrases if " " not in p)
    out += ["game mode off", "Spielmodus aus", "mode jeu désactivé", "modalità gioco off", "modo juego desactivado",
            "giù", "à gauche", "à droite", "release", "loslassen"]
    out += list(extra or [])
    seen: set[str] = set()
    uniq = []
    for w in out:
        if w not in seen:
            seen.add(w)
            uniq.append(w)
    return uniq


def apple_engine(on_partial: Callable[[str], None], on_final: Callable[[str], None], on_error: Callable[[str], None],
                 *, words: list[str] | None = None) -> Any:
    """The real microphone (Apple speech), tuned for short words. Only used inside the voice app."""
    import os

    from spacedive.voice.live_speech import AppleLiveSpeech

    return AppleLiveSpeech(on_partial, on_final, on_error, hold_mode=False, contextual_strings=command_words(words),
                           locale=os.environ.get("SPACEDIVE_GAME_LOCALE") or None, prefer_on_device=True)


class GameListener:
    """One microphone session after another while game mode is on.

    make_engine(on_partial, on_final, on_error) -> object with start() / stop(), like AppleLiveSpeech.
    Each session is one utterance: begin() is called before it starts, so de-dup starts fresh.
    """

    WATCH_S = 1.0
    MAX_FAILS = 5
    PAUSE_MAX_S = 60.0  # the talk key never gave the microphone back (its session failed to start): take it back

    def __init__(self, make_engine: Callable[..., Any], *, begin: Callable[[], None], on_partial: Callable[[str], None],
                 on_final: Callable[[str], None], on_give_up: Callable[[str], None] | None = None,
                 restart_s: float = 0.15) -> None:
        self.make_engine = make_engine
        self.begin = begin
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_give_up = on_give_up or (lambda _m: None)
        self.restart_s = restart_s
        self.engine: Any = None
        self.running = False
        self.paused = False
        self.paused_at = 0.0
        self.fails = 0
        self.sessions = 0
        self._gen = 0
        self._lock = threading.Lock()
        self._watch: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self.running = True
            self.paused = False
            self.fails = 0
        self._later(0.05)  # off the caller's thread (often a speech callback that is still closing its session)
        self._watch = threading.Thread(target=self._watchdog, name="spacedive-game-listen", daemon=True)
        self._watch.start()

    def stop(self) -> None:
        with self._lock:
            self.running = False
            self._gen += 1
            eng, self.engine = self.engine, None
        _stop(eng)

    def pause(self) -> None:
        """The talk key is held: give it the microphone."""
        with self._lock:
            if not self.running or self.paused:
                return
            self.paused = True
            self.paused_at = time.monotonic()
            self._gen += 1
            eng, self.engine = self.engine, None
        _stop(eng)

    def resume(self) -> None:
        with self._lock:
            if not self.running or not self.paused:
                return
            self.paused = False
        self._later(self.restart_s)

    def alive(self) -> bool:
        eng = self.engine
        return eng is not None and bool(getattr(eng, "_listening", True))

    def _later(self, delay: float) -> None:
        t = threading.Timer(delay, self._open)
        t.daemon = True
        t.start()

    def _open(self) -> None:
        with self._lock:
            if not self.running or self.paused or self.engine is not None:
                return
            self._gen += 1
            gen = self._gen
        self.begin()

        def partial(text: str) -> None:
            if gen == self._gen:
                self.on_partial(text)

        def final(text: str) -> None:
            if gen != self._gen:
                return
            self.on_final(text)
            self._closed(gen)

        def error(message: str) -> None:
            if gen != self._gen:
                return
            print(f"  ! game mode listen: {message}", flush=True)
            self.fails += 1
            self._closed(gen, delay=min(2.0, 0.25 * self.fails))

        try:
            eng = self.make_engine(partial, final, error)
            with self._lock:
                if gen != self._gen or not self.running:
                    return
                self.engine = eng
            eng.start()
            self.sessions += 1
            self.fails = 0
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self.engine = None
            self.fails += 1
            print(f"  ! game mode listen: {e}", flush=True)
            if self.fails >= self.MAX_FAILS:
                with self._lock:
                    self.running = False
                self.on_give_up(str(e))
                return
            self._later(min(2.0, 0.25 * self.fails))

    def _closed(self, gen: int, delay: float | None = None) -> None:
        with self._lock:
            if gen != self._gen:
                return
            eng, self.engine = self.engine, None
        _stop(eng)
        if self.fails >= self.MAX_FAILS:
            with self._lock:
                self.running = False
            self.on_give_up("the microphone keeps failing")
            return
        self._later(self.restart_s if delay is None else delay)

    def _watchdog(self) -> None:
        """Apple ends a quiet session without a final (no speech, 45 s limit): open a new one."""
        while True:
            time.sleep(self.WATCH_S)
            with self._lock:
                if not self.running:
                    return
                eng, paused, gen = self.engine, self.paused, self._gen
            if paused and time.monotonic() - self.paused_at > self.PAUSE_MAX_S:
                self.resume()
                continue
            if not paused and eng is not None and not bool(getattr(eng, "_listening", True)):
                self._closed(gen)


def _stop(eng: Any) -> None:
    if eng is None:
        return
    try:
        eng.stop()
    except Exception:  # noqa: BLE001
        pass
