"""Key events for instant commands: key specs, sinks, and a small dispatcher.

A key spec is a name ("up", "space", "page_down", "f5"), one letter or digit ("w"),
or a combo ("cmd+z", "shift+up"). Letters mean the key at that place on a US keyboard
(games read key positions, so W A S D stay W A S D on a Swiss keyboard); a letter held
with Command or Control is a shortcut and goes out on the key that types it on the
layout in use (spacedive/act/keymap.py), so cmd+z is undo on a Swiss keyboard too.

QuartzSink posts real events to the frontmost app (CGEventPost at the HID tap: the
same path a physical keyboard uses, so games see it). It is the only sink that
touches the Mac. Tests use FakeSink.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)
from spacedive.act.keymap import shortcut_code  # ⌘Z goes out on the key that types "z" on this layout
from spacedive.act.synth import set_flags

import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from spacedive.fast.parse import MAX_HOLD_S, Step

# Mac virtual key codes (Carbon kVK_*), US positions.
KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "enter": 36, "l": 37, "j": 38, "'": 39,
    "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "backspace": 51, "escape": 53, "f17": 64, "f18": 79, "f19": 80, "f20": 90, "f5": 96, "f6": 97, "f7": 98, "f3": 99,
    "f8": 100, "f9": 101, "f11": 103, "f13": 105, "f16": 106, "f14": 107, "f10": 109, "f12": 111, "f15": 113,
    "home": 115, "page_up": 116, "delete": 117, "f4": 118, "end": 119, "f2": 120, "page_down": 121, "f1": 122,
    "left": 123, "right": 124, "down": 125, "up": 126,
}
ALIASES = {
    "return": "enter", "esc": "escape", "spacebar": "space", "pagedown": "page_down", "pageup": "page_up",
    "pgdn": "page_down", "pgup": "page_up", "arrow_up": "up", "arrow_down": "down", "arrow_left": "left",
    "arrow_right": "right", "del": "delete", "forward_delete": "delete", "bksp": "backspace",
}
# CGEventFlags
MODIFIERS: dict[str, int] = {
    "cmd": 0x100000, "command": 0x100000, "shift": 0x20000, "ctrl": 0x40000, "control": 0x40000,
    "alt": 0x80000, "option": 0x80000, "opt": 0x80000,
}


@dataclass(frozen=True)
class Key:
    name: str  # canonical, e.g. "cmd+z"
    code: int
    flags: int = 0


def key(spec: str) -> Key:
    """Parse a key spec. Raises ValueError for an unknown key."""
    raw = (spec or "").strip().lower().replace(" ", "_")
    if not raw:
        raise ValueError("empty key")
    parts = raw.split("+") if raw != "+" else ["+"]
    *mods, main = parts
    main = ALIASES.get(main, main)
    if main.startswith("code:"):
        code = int(main[5:])
    elif main in KEYCODES:
        code = KEYCODES[main]
    else:
        raise ValueError(f"unknown key: {spec!r}")
    flags = 0
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in {spec!r}")
        flags |= MODIFIERS[m]
    name = "+".join([*(m for m in mods), main])
    return Key(name, code, flags)


class Sink(Protocol):
    def down(self, k: Key) -> None: ...
    def up(self, k: Key) -> None: ...


class QuartzSink:
    """Real key events to the frontmost app. Only used by the running voice app."""

    def __init__(self, *, post: bool = True) -> None:
        import Quartz  # type: ignore

        self.Q = Quartz
        self.post = post  # False: build the events but never send them (latency bench)
        self.source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)

    def _send(self, k: Key, is_down: bool) -> None:
        Q = self.Q
        code = shortcut_code(k.name.rsplit("+", 1)[-1], k.code, k.flags) if k.flags else k.code
        # Flags always set: 0 for a plain key, so a held Control from the talk key never rides along.
        ev = set_flags(Q.CGEventCreateKeyboardEvent(self.source, code, is_down), k.flags, Q)
        if self.post:
            synth_post(ev, Q=Q)

    def down(self, k: Key) -> None:
        self._send(k, True)

    def up(self, k: Key) -> None:
        self._send(k, False)


class FakeSink:
    """Records (time, "down"/"up", key name). Never touches the Mac."""

    def __init__(self) -> None:
        self.events: list[tuple[float, str, str]] = []
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)

    def down(self, k: Key) -> None:
        with self.changed:
            self.events.append((time.perf_counter(), "down", k.name))
            self.changed.notify_all()

    def up(self, k: Key) -> None:
        with self.changed:
            self.events.append((time.perf_counter(), "up", k.name))
            self.changed.notify_all()

    def downs(self) -> list[str]:
        with self.lock:
            return [n for _t, kind, n in self.events if kind == "down"]

    def wait_for(self, n_events: int, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        with self.changed:
            while len(self.events) < n_events:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.changed.wait(left)
        return True

    def clear(self) -> None:
        with self.lock:
            self.events.clear()


class Dispatcher:
    """Plays key steps in order on one worker thread, so the caller never waits.

    A tap is key down, `tap_s`, key up (games that read key state once per frame need
    the key down for at least one frame, 16 ms at 60 fps). Repeats are `gap_s` apart.
    A hold presses the key now and lets go later on a timer, so other keys keep
    working while it is held (hold right + jump). Holds are capped at MAX_HOLD_S.
    """

    def __init__(self, sink: Sink, *, tap_s: float = 0.03, gap_s: float = 0.05, max_hold_s: float = MAX_HOLD_S,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.sink = sink
        self.tap_s = tap_s
        self.gap_s = gap_s
        self.max_hold_s = max_hold_s
        self.sleep = sleep
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._held: dict[str, tuple[Key, threading.Timer]] = {}
        self._lock = threading.Lock()
        self._gen = 0  # bumped by cancel(): queued steps from before are dropped
        self._thread = threading.Thread(target=self._loop, name="spacedive-fast-keys", daemon=True)
        self._thread.start()
        self.sent = 0

    def submit(self, steps: list[Step]) -> None:
        if steps:
            self._q.put((self._gen, list(steps)))

    def run_now(self, steps: list[Step]) -> None:
        """Same as the worker, on the calling thread (tests, CLI)."""
        gen = self._gen
        for s in steps:
            if gen != self._gen:
                return
            self._play(s, gen)

    def held(self) -> list[str]:
        with self._lock:
            return sorted(self._held)

    def release(self, name: str = "") -> None:
        """Let go of one held key (by spec) or all of them."""
        with self._lock:
            names = [key(name).name] if name else list(self._held)
            items = [(n, self._held.pop(n)) for n in names if n in self._held]
        for _n, (k, timer) in items:
            timer.cancel()
            self.sink.up(k)

    def set_hold(self, name: str, seconds: float) -> None:
        """A held key gets an end time after all ("hold right" ... "for 2 seconds")."""
        k = key(name)
        with self._lock:
            cur = self._held.get(k.name)
            if cur is None:
                return
            cur[1].cancel()
            t = threading.Timer(max(0.0, min(self.max_hold_s, seconds)), self._timed_release, args=(k,))
            t.daemon = True
            self._held[k.name] = (k, t)
            t.start()

    def cancel(self) -> None:
        """Drop queued steps and let go of every held key (game mode off, stop)."""
        self._gen += 1
        self.release()

    def wait_idle(self, timeout: float = 3.0) -> bool:
        done = threading.Event()
        self._q.put((None, done))
        return done.wait(timeout)

    def _loop(self) -> None:
        while True:
            gen, steps = self._q.get()
            if gen is None:
                steps.set()
                continue
            for s in steps:
                if gen != self._gen:
                    break
                try:
                    self._play(s, gen)
                except Exception as e:  # noqa: BLE001  (a bad key must not kill the worker)
                    print(f"  ! fast key {s.key}: {e}", flush=True)

    def _timed_release(self, k: Key) -> None:
        with self._lock:
            cur = self._held.pop(k.name, None)
        if cur is not None:
            self.sink.up(k)

    def _play(self, s: Step, gen: int) -> None:
        if s.key == "release":
            self.release(s.word)
            return
        k = key(s.key)
        if s.hold:
            with self._lock:
                cur = self._held.pop(k.name, None)
            if cur is not None:  # already held: restart its timer, no second key down
                cur[1].cancel()
            else:
                self.sink.down(k)
                self.sent += 1
            secs = self.max_hold_s if s.hold_s is None else min(self.max_hold_s, s.hold_s)
            t = threading.Timer(secs, self._timed_release, args=(k,))
            t.daemon = True
            with self._lock:
                self._held[k.name] = (k, t)
            t.start()
            return
        for n in range(max(1, s.times)):
            if gen != self._gen:
                return
            if n:
                self.sleep(self.gap_s)
            self.sink.down(k)
            self.sent += 1
            self.sleep(self.tap_s)
            self.sink.up(k)
