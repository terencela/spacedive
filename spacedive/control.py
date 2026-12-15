"""Stop controls: cancel the running task, quit cleanly, and stop running instances from the command line.

    autodo stop                 # stops every running Spacedive and its helpers (buddy, whisper-server, BimCraft server)
    python -m spacedive.control stop  # the same, without the launcher

Used by the menu-bar item (Stop task / Quit), the global keys (Esc twice within SPACEDIVE_QUIT_WINDOW, default
0.6 s = quit; Control-Option-Esc once = stop the task, twice quickly = quit) and the exit handlers
that make helper processes die with the main process.
"""
from __future__ import annotations

import atexit
import math
import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Callable

PRODUCT = "Spacedive"

# ------------------------------------------------------------------ cancel the running task

CANCEL = threading.Event()  # set by "Stop task"; every agent loop checks it between steps
_AGENTS: "weakref.WeakSet[Any]" = weakref.WeakSet()


# Task generations: every new command bumps the generation. A task remembers the generation it started in (per
# thread), so a newer command stops an older loop even after it cleared CANCEL for itself.
_GEN = [0]
_RUNNING: dict[int, int] = {}  # generation -> running tasks of it (exec_plan's begin/end)
_LOCAL = threading.local()
_GEN_LOCK = threading.Lock()


def register(agent: Any) -> None:
    """An agent with a `cancel` threading.Event; Stop task sets it."""
    agent._task_gen = getattr(_LOCAL, "gen", _GEN[0])
    _AGENTS.add(agent)


def generation() -> int:
    return _GEN[0]


def new_task() -> int:
    """A new command starts: older tasks are stopped (their generation is over), CANCEL is cleared for this one.
    Returns the new generation; the thread that runs it calls begin_task(gen)."""
    with _GEN_LOCK:
        _GEN[0] += 1
        gen = _GEN[0]
    for agent in list(_AGENTS):  # agent loops of older commands stop at their next step
        if getattr(agent, "_task_gen", gen) < gen:
            ev = getattr(agent, "cancel", None)
            if isinstance(ev, threading.Event):
                ev.set()
    CANCEL.clear()
    _LOCAL.gen = gen
    return gen


def begin_task(gen: int | None = None) -> int:
    """This thread now runs the task of `gen` (default: the current generation). Pair with end_task()."""
    g = _GEN[0] if gen is None else gen
    _LOCAL.gen = g
    with _GEN_LOCK:
        _RUNNING[g] = _RUNNING.get(g, 0) + 1
    return g


def end_task(gen: int) -> None:
    with _GEN_LOCK:
        n = _RUNNING.get(gen, 0) - 1
        if n > 0:
            _RUNNING[gen] = n
        else:
            _RUNNING.pop(gen, None)


def task_active() -> bool:
    """A command is running right now (any generation): the talk key and Esc stop it instead of starting another."""
    with _GEN_LOCK:
        return bool(_RUNNING)


def cancelled() -> bool:
    """Stop task was pressed, or this thread's task belongs to an older generation than the newest command."""
    if CANCEL.is_set():
        return True
    gen = getattr(_LOCAL, "gen", None)
    return gen is not None and gen < _GEN[0]


# The pill's text field has the keyboard (the buddy says {"event":"typing","on":…}): Esc there closes the field,
# it must not stop the task or count towards Esc-twice-quits.
_TYPING = threading.Event()


def set_typing(on: bool) -> None:
    (_TYPING.set if on else _TYPING.clear)()


def typing() -> bool:
    return _TYPING.is_set()


def esc_stops(on_stop: Callable[[], Any], running: Callable[[], Any] | None = None) -> Callable[[], bool]:
    """One plain Esc while a task runs stops it (SPACEDIVE_ESC_STOPS=0 turns that off). Returns the check the
    Esc tap calls: True when it stopped a task (on_stop runs on its own thread; the tap must stay quick)."""
    def check() -> bool:
        if (os.environ.get("SPACEDIVE_ESC_STOPS") or "1").strip().lower() in ("0", "off", "false", "no"):
            return False
        if running is None:
            from spacedive import amend

            busy = amend.running() is not None or task_active()
        else:
            busy = bool(running())
        if not busy:
            return False
        threading.Thread(target=on_stop, daemon=True, name="esc-stop").start()
        return True

    return check


# ---------- take back control: the person's own mouse or keys ("drive") ----------

TAKEOVER_PX = float(os.environ.get("AUTODO_TAKEOVER_PX", "80"))  # the polling fallback (no event tap)
_OWN_MOVE: dict[str, float] = {"x": -1e9, "y": -1e9, "t": 0.0}

# Presets (Settings › "Stop when I use the mouse", SPACEDIVE_TAKEOVER):
#   quick   (default) any key, click or scroll of yours stops the task, and so does a real grab of the mouse
#   steady  for head pointers, eye trackers and shaky hands: only a click or a long, clear move stops it; keys and
#           scrolling never do
#   never   only Esc and the stop keys
# Values saved by older versions still work: strict → quick, assistive → steady, off → never.
# In Background mode the task runs beside you, so your own mouse and keys never stop it (effective_preset).
TAKEOVER_PRESETS = ("quick", "steady", "never")
_PRESET_WORDS = {"strict": "quick", "assistive": "steady", "off": "never", "0": "never", "false": "never",
                 "no": "never", "1": "quick", "on": "quick", "true": "quick", "yes": "quick"}

# What a grab looks like. A hand that takes the mouse to do something moves the pointer at a few hundred points per
# second, and to aim at anything it must cross at least one control (a toolbar button is ~24 pt). Sensor drift, a
# bumped desk or a palm on the trackpad wobbles it by a few points and stays inside a small box, however many events
# it sends. So we look at how far apart the pointer's positions lie over the last 0.2 s (the diagonal of the box
# around them), not at how many events came: 24 pt within 0.2 s is a person, less is noise.
GRAB_SPAN_PT, GRAB_WINDOW_S = 24.0, 0.2
# A move without a position (rare): count instead. One bump gives one or two events at 60-125 Hz; a hand gives 4 in
# well under 0.3 s.
GRAB_EVENTS, GRAB_EVENTS_S = 4, 0.3
# Steady: head and eye pointers drift about 1 cm (~40 pt) while the person holds still and move on purpose more slowly,
# so it takes 64 pt of spread within 0.8 s.
STEADY_SPAN_PT, STEADY_WINDOW_S = 64.0, 0.8
_OWN_INPUT_UNTIL = [0.0]  # System Events keystrokes carry no tag: own input is expected until this monotonic time


def preset_name(raw: str | None) -> str:
    """quick | steady | never for a stored or typed value (old names included); quick when unknown."""
    v = (raw or "").strip().lower()
    v = _PRESET_WORDS.get(v, v)
    return v if v in TAKEOVER_PRESETS else "quick"


def takeover_preset() -> str:
    return preset_name(os.environ.get("SPACEDIVE_TAKEOVER") or os.environ.get("AUTODO_TAKEOVER"))


def effective_preset(chosen: str, mode: str | None = None) -> str:
    """The preset in force for this task. Background mode works beside the person: their own mouse and keys are
    theirs, so nothing but Esc and the stop keys ends the task there."""
    if mode is None:
        try:
            from spacedive.act import run_mode

            mode = run_mode.current()
        except Exception:  # noqa: BLE001
            mode = ""
    return "never" if mode == "background" else preset_name(chosen)


def autodo_moved(x: float, y: float) -> None:
    """Spacedive itself is moving the pointer here (click, scroll): not a takeover."""
    _OWN_MOVE.update(x=float(x), y=float(y), t=time.time())


def expect_own_input(seconds: float = 1.0) -> None:
    """Spacedive is about to type through System Events (untagged events): they are not the person's."""
    _OWN_INPUT_UNTIL[0] = max(_OWN_INPUT_UNTIL[0], time.monotonic() + seconds)


def own_input_expected(now: float | None = None) -> bool:
    return (time.monotonic() if now is None else now) < _OWN_INPUT_UNTIL[0]


def moved_by_user(prev: tuple[float, float], cur: tuple[float, float], now: float, own: dict[str, float] | None = None,
                  threshold: float = TAKEOVER_PX) -> bool:
    own = own or _OWN_MOVE
    if abs(cur[0] - prev[0]) + abs(cur[1] - prev[1]) < threshold:
        return False
    near_own = abs(cur[0] - own["x"]) + abs(cur[1] - own["y"]) < 6
    return not (near_own and now - own["t"] < 1.0)


class Takeover:
    """Decides, one event at a time, whether the person took the screen back (pure: tests feed it directly).

    kind: "move" (moved or dragged), "click" (any button down), "key" (key down), "scroll".
    ours: the event carries our tag (spacedive/act/synth.py), came from this process, or is expected System Events input."""

    def __init__(self, preset: str | None = None) -> None:
        self.preset = preset_name(preset) if preset else takeover_preset()
        self._trail: list[tuple[float, float, float]] = []  # (t, x, y) of the person's recent pointer positions
        self._blind: list[float] = []  # times of moves that came without a position

    def feed(self, kind: str, ours: bool, t: float, at: tuple[float, float] | None = None) -> bool:
        if ours or self.preset == "never":
            return False
        if kind == "click":
            return True
        if kind in ("key", "scroll"):
            return self.preset == "quick"
        if kind != "move":
            return False
        if at is None:
            self._blind = [b for b in self._blind if t - b <= GRAB_EVENTS_S] + [t]
            return self.preset == "quick" and len(self._blind) >= GRAB_EVENTS
        span, window = (GRAB_SPAN_PT, GRAB_WINDOW_S) if self.preset == "quick" else (STEADY_SPAN_PT, STEADY_WINDOW_S)
        return self._spread(t, at, window) >= span

    def _spread(self, t: float, at: tuple[float, float], window: float) -> float:
        """Diagonal of the box around the pointer's positions within the last `window` seconds."""
        self._trail = [p for p in self._trail if t - p[0] <= window] + [(t, float(at[0]), float(at[1]))]
        xs = [p[1] for p in self._trail]
        ys = [p[2] for p in self._trail]
        return math.hypot(max(xs) - min(xs), max(ys) - min(ys))


# macOS switches an event tap off when its callback ran too long (timeout) or when secure input or a permission
# change interrupts it (user input). It says so by calling the tap with these two types; the tap must turn itself on
# again, or the takeover watch would go silent for the rest of the task.
TAP_OFF_TIMEOUT, TAP_OFF_INPUT = 0xFFFFFFFE, 0xFFFFFFFF


def revive_tap(etype: int, tap: Any, enable: Callable[[Any, bool], Any]) -> bool:
    """True when `etype` is such a notice; the tap has then been switched back on."""
    if etype not in (TAP_OFF_TIMEOUT, TAP_OFF_INPUT):
        return False
    if tap is not None:
        enable(tap, True)
    return True


def _mouse() -> tuple[float, float]:
    import Quartz

    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return (p.x, p.y)


class takeover_watch:
    """While a task runs: the person's own mouse or keys stop it (they took the screen back).

    A listen-only event tap feeds `Takeover` (our own events are tagged and skipped). Without a tap (no Input
    Monitoring) the old polling of the pointer position stands in (TAKEOVER_PX)."""

    def __init__(self, every_s: float = 0.15, read=_mouse, on_takeover=None, preset: str | None = None,
                 use_tap: bool | None = None) -> None:
        self.every_s, self.read = every_s, read
        self.on_takeover = on_takeover or (lambda: (print("  ⇠ you took over, task stopped"), cancel_task()))
        self._stop = threading.Event()
        self.fired = False
        self.decide = Takeover(effective_preset(preset or takeover_preset()))
        self.use_tap = (read is _mouse) if use_tap is None else use_tap
        self._loop_ref = None

    def fire(self) -> None:
        if self.fired:
            return
        self.fired = True
        self.on_takeover()

    def event(self, kind: str, ours: bool, t: float | None = None, at: tuple[float, float] | None = None) -> bool:
        """One event from the tap. True when it was the takeover."""
        if self.fired or self._stop.is_set():
            return False
        if self.decide.feed(kind, ours, time.monotonic() if t is None else t, at):
            self.fire()
            return True
        return False

    def _loop(self) -> None:
        try:
            prev = self.read()
        except Exception:  # noqa: BLE001  (no display/permission: no watch)
            return
        while not self._stop.wait(self.every_s):
            cur = self.read()
            if moved_by_user(prev, cur, time.time()):
                self.fire()
                return
            prev = cur

    def _tap(self) -> bool:
        """Listen-only tap on its own run loop thread. False when macOS refuses it."""
        try:
            import Quartz  # type: ignore

            from spacedive.act import synth
        except Exception:  # noqa: BLE001
            return False
        kinds = {Quartz.kCGEventMouseMoved: "move", Quartz.kCGEventLeftMouseDragged: "move",
                 Quartz.kCGEventRightMouseDragged: "move", Quartz.kCGEventLeftMouseDown: "click",
                 Quartz.kCGEventRightMouseDown: "click", Quartz.kCGEventOtherMouseDown: "click",
                 Quartz.kCGEventKeyDown: "key", Quartz.kCGEventScrollWheel: "scroll"}
        mask = 0
        for k in kinds:
            mask |= 1 << k
        me = os.getpid()
        ready, ok, held = threading.Event(), [False], [None]

        def cb(proxy, etype, event, refcon):  # noqa: ANN001
            if revive_tap(int(etype), held[0], Quartz.CGEventTapEnable):
                return event
            kind = kinds.get(etype)
            if kind is None:
                return event
            user = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData))
            src = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID))
            ours = synth.is_ours(user) or src == me or own_input_expected()
            p = Quartz.CGEventGetLocation(event)
            if kind == "move" and not ours:  # pointer moves Spacedive made without the tag (older helpers)
                near = abs(p.x - _OWN_MOVE["x"]) + abs(p.y - _OWN_MOVE["y"]) < 6 and time.time() - _OWN_MOVE["t"] < 1.0
                ours = near
            if self.event(kind, ours, at=(p.x, p.y)):
                Quartz.CFRunLoopStop(Quartz.CFRunLoopGetCurrent())
            return event

        def run() -> None:
            tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                          Quartz.kCGEventTapOptionListenOnly, mask, cb, None)
            if tap is None:
                ready.set()
                return
            held[0] = tap
            src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            loop = Quartz.CFRunLoopGetCurrent()
            self._loop_ref = loop
            Quartz.CFRunLoopAddSource(loop, src, Quartz.kCFRunLoopCommonModes)
            Quartz.CGEventTapEnable(tap, True)
            ok[0] = True
            ready.set()
            while not self._stop.is_set() and not self.fired:
                Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, 0.2, False)
            Quartz.CGEventTapEnable(tap, False)

        threading.Thread(target=run, daemon=True, name="takeover-tap").start()
        ready.wait(1.0)
        return ok[0]

    def __enter__(self) -> "takeover_watch":
        if self.decide.preset == "never":
            return self
        if not (self.use_tap and self._tap()):
            threading.Thread(target=self._loop, daemon=True, name="takeover").start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


def cancel_task() -> int:
    """Stop the running task. Returns how many agents were told to stop."""
    CANCEL.set()
    release_held()
    n = 0
    for agent in list(_AGENTS):
        ev = getattr(agent, "cancel", None)
        if isinstance(ev, threading.Event):
            ev.set()
            n += 1
    try:
        from spacedive.see import inspector

        if getattr(inspector, "AGENT", None) is not None:
            inspector.AGENT.cancel.set()
    except Exception:  # noqa: BLE001  (inspector is optional)
        pass
    try:  # the companion stops and the working bar goes away at once, whatever the task is doing
        from spacedive.pointer import buddy

        b = buddy._BUDDY
        if b is not None and b.proc is not None and b.proc.poll() is None:  # never starts a buddy just to stop
            b.dismiss()
            b.companion("idle")
    except Exception:  # noqa: BLE001
        pass
    print("  ■ stop task", flush=True)
    return n


def release_held() -> list[str]:
    """Send the up events for a mouse button or key Spacedive pressed and did not release (spacedive/act/synth.py)."""
    try:
        from spacedive.act import synth

        done = synth.release_held()
    except Exception:  # noqa: BLE001  (never in the way of stopping)
        return []
    if done:
        print(f"  · released {', '.join(done)}", flush=True)
    return done


# ------------------------------------------------------------------ helper processes die with us

def _children(pid: int) -> list[int]:
    try:
        out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.strip().isdigit()]


def descendants(pid: int) -> list[int]:
    """All child processes of pid, deepest first."""
    out: list[int] = []
    for c in _children(pid):
        out += descendants(c)
        out.append(c)
    return out


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate(pids: list[int], grace: float = 2.0) -> list[int]:
    """SIGTERM, wait up to `grace` seconds, then SIGKILL what is left. Returns the pids that were running."""
    sent = []
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
            sent.append(p)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(_alive(p) for p in sent):
        time.sleep(0.05)
    for p in sent:
        if _alive(p):
            try:
                os.kill(p, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return sent


_cleaned = False


def kill_helpers() -> list[int]:
    """Close the buddy and end every process this one started (buddy, whisper-server, MCP servers, BimCraft)."""
    global _cleaned
    release_held()  # first: a mouse button or key Spacedive holds goes up even when the rest fails
    if _cleaned:
        return []
    _cleaned = True
    try:
        from spacedive.pointer import buddy

        b = buddy._BUDDY
        if b is not None:
            if b.proc is not None and b.proc.poll() is None:
                b.send(cmd="hide")  # the companion and marks leave the screen before the process ends
                b.send(cmd="quit")
            b.close()
    except Exception:  # noqa: BLE001
        pass
    killed = terminate(descendants(os.getpid()), grace=1.5)
    try:
        from spacedive import single

        single.forget()
    except Exception:  # noqa: BLE001
        pass
    return killed


def quit_now(code: int = 0) -> None:
    """Quit: stop the task, end the helpers, leave. Never returns."""
    cancel_task()
    kill_helpers()
    print(f"  ⏻ {PRODUCT} quit", flush=True)
    sys.stdout.flush()
    os._exit(code)


def _on_signal(signum: int, _frame: Any) -> None:
    kill_helpers()
    os._exit(128 + signum)


def install_exit_handlers() -> None:
    """Helpers die when the main process dies: atexit plus SIGTERM/SIGINT/SIGHUP (main thread only)."""
    atexit.register(kill_helpers)
    if threading.current_thread() is not threading.main_thread():
        return
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(s, _on_signal)
        except (ValueError, OSError):
            pass


# ------------------------------------------------------------------ Esc that Spacedive itself sends

# The agent presses Escape through System Events (spacedive/act/actions.py), so the event's source pid is System
# Events, not this process: the Esc-Esc quit must still not count it. Each own Esc is remembered for OWN_ESC_S.
OWN_ESC_S = 1.0
_OWN_ESC: list[float] = []
_OWN_ESC_LOCK = threading.Lock()


def autodo_pressed_esc(times: int = 1) -> None:
    """Spacedive is about to send `times` Esc presses itself: they must not count towards Esc-Esc = quit."""
    now = time.monotonic()
    with _OWN_ESC_LOCK:
        _OWN_ESC[:] = [t for t in _OWN_ESC if now - t < OWN_ESC_S] + [now] * max(1, int(times))


def own_esc(now: float | None = None) -> bool:
    """True (and used up) when an Esc just seen is one Spacedive sent itself within OWN_ESC_S."""
    now = time.monotonic() if now is None else now
    with _OWN_ESC_LOCK:
        _OWN_ESC[:] = [t for t in _OWN_ESC if now - t < OWN_ESC_S]
        if _OWN_ESC:
            _OWN_ESC.pop(0)
            return True
    return False


# ------------------------------------------------------------------ global stop key

def quit_window() -> float:
    """Seconds between two Esc presses that quit Spacedive. SPACEDIVE_QUIT_WINDOW (0.2-2.0), default 0.6."""
    raw = os.environ.get("SPACEDIVE_QUIT_WINDOW") or os.environ.get("AUTODO_QUIT_WINDOW") or ""
    try:
        return min(2.0, max(0.2, float(raw)))
    except ValueError:
        return 0.6


class StopKey:
    """Global keys, read by one event tap.

    Esc twice within `quit_window_s` (default 0.6 s, SPACEDIVE_QUIT_WINDOW): quit. Esc is never
    swallowed (the app in front still gets it), a held Esc (auto-repeat) does not count, and Esc that Spacedive
    itself sends to an app (the agent pressing Escape) does not count either.
    Control-Option-Esc anywhere: stop the running task; twice within `window_s`: quit. That combination is not
    bound by macOS (Command-Option-Esc is Force Quit, which stays untouched) and is swallowed.
    The talk key (left of 1) and Fn stay with their owners.
    """

    KEYCODE_ESC = 53

    def __init__(self, on_stop: Callable[[], None], on_quit: Callable[[], None], window_s: float = 0.8,
                 clock: Callable[[], float] | None = None, quit_window_s: float | None = None,
                 on_esc: Callable[[], bool] | None = None) -> None:
        self.on_stop, self.on_quit = on_stop, on_quit
        self.on_esc = on_esc  # one Esc while a task runs: stops it (control.esc_stops); True = it stopped one
        self.window_s = window_s
        self.quit_window_s = quit_window() if quit_window_s is None else quit_window_s
        self.clock = clock or time.monotonic
        self._last: float | None = None
        self._last_esc: float | None = None
        self.ok = threading.Event()
        self.failed = threading.Event()

    @staticmethod
    def plain_esc(keycode: int, flags: int) -> bool:
        """Esc with no Control, Option or Command (Shift and Caps Lock do not matter)."""
        ctrl, opt, cmd = 1 << 18, 1 << 19, 1 << 20
        return keycode == StopKey.KEYCODE_ESC and not flags & (ctrl | opt | cmd)

    def esc_pressed(self) -> bool:
        """One plain Esc press. True (and quit) when it is the second within quit_window_s."""
        now = self.clock()
        twice = self._last_esc is not None and now - self._last_esc <= self.quit_window_s
        if not twice and self.on_esc is not None and self.on_esc():
            self._last_esc = None  # this Esc stopped the task: pressing it again right after must not quit too
            return False
        self._last_esc = None if twice else now
        if twice:
            threading.Thread(target=self.on_quit, daemon=True, name="esc-quit").start()
        return twice

    def plain_esc_event(self, sender: int, repeat: bool) -> bool:
        """A plain Esc seen by the tap. Held keys, Esc posted by this process and Esc the agent sent through
        System Events (autodo_pressed_esc) never count. True when it quit."""
        if repeat or sender == os.getpid() or own_esc() or typing():
            return False
        return self.esc_pressed()

    @staticmethod
    def matches(keycode: int, flags: int) -> bool:
        """Esc with Control and Option, without Command (Command-Option-Esc is Force Quit)."""
        ctrl, opt, cmd = 1 << 18, 1 << 19, 1 << 20  # kCGEventFlagMaskControl / Alternate / Command
        return keycode == StopKey.KEYCODE_ESC and bool(flags & ctrl) and bool(flags & opt) and not flags & cmd

    def pressed(self) -> str:
        """One press of the combination. Returns "stop" or "quit"."""
        now = self.clock()
        twice = self._last is not None and now - self._last <= self.window_s
        self._last = None if twice else now
        if twice:
            threading.Thread(target=self.on_quit, daemon=True, name="stop-key-quit").start()
            return "quit"
        threading.Thread(target=self.on_stop, daemon=True, name="stop-key-stop").start()
        return "stop"

    def _run(self) -> None:
        import Quartz  # type: ignore

        mask = 1 << Quartz.kCGEventKeyDown

        def cb(proxy, etype, event, refcon):  # noqa: ANN001
            if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(tap, True)
                return event
            code = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode))
            flags = int(Quartz.CGEventGetFlags(event))
            repeat = bool(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat))
            if self.plain_esc(code, flags):
                sender = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID))
                self.plain_esc_event(sender, repeat)  # our own agent pressing Escape never quits us
                return event  # Esc always reaches the app in front
            if not self.matches(code, flags):
                return event
            if repeat:
                return None
            self.pressed()
            return None

        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionDefault, mask, cb, None)
        if tap is None:
            self.failed.set()
            return
        src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self.ok.set()
        Quartz.CFRunLoopRun()

    def start(self, timeout: float = 3.0) -> bool:
        threading.Thread(target=self._run, daemon=True, name="stop-key-tap").start()
        deadline = time.monotonic() + timeout
        while not (self.ok.is_set() or self.failed.is_set()) and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.ok.is_set()


# ------------------------------------------------------------------ `autodo stop`

MAIN_PATTERNS = (
    "apps/mac/scripts/spacedive-entry.py",
    "Spacedive.app/Contents/MacOS/",
    "Spacedive.app/Contents/MacOS/",
    "spacedive --shortcut",
    "bin/spacedive",
)


def helper_patterns() -> tuple[str, ...]:
    from spacedive import config

    return (
        "bin/spacedive-buddy",
        f"whisper-server -m {config.WHISPER_MODEL}",
        "devshell/serve.mjs --offline",
    )


def pid_files() -> list[Path]:
    from spacedive import config, single

    home = Path.home() / "Library" / "Application Support"
    files = [single.pid_file(), config.ROOT / "runtime" / "spacedive.pid",
             home / PRODUCT / "runtime" / "spacedive.pid"]
    return list(dict.fromkeys(files))


def _pgrep(pattern: str) -> list[int]:
    try:
        out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.strip().isdigit()]


def _command(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def find_running() -> dict[str, list[int]]:
    """{"main": [...], "helpers": [...]} — running instances (pid files + process names) and their helpers."""
    me = {os.getpid(), os.getppid()}
    main: list[int] = []
    for f in pid_files():
        try:
            pid = int(f.read_text().strip())
        except (OSError, ValueError):
            continue
        if pid not in me and _alive(pid):
            main.append(pid)
    for pat in MAIN_PATTERNS:
        main += [p for p in _pgrep(pat) if p not in me]
    main = list(dict.fromkeys(main))
    helpers: list[int] = []
    for p in main:
        helpers += descendants(p)
    for pat in helper_patterns():
        helpers += _pgrep(pat)
    helpers = [p for p in dict.fromkeys(helpers) if p not in me and p not in main]
    return {"main": main, "helpers": helpers}


def stop_all(out: Callable[[str], None] = print) -> int:
    """Stop every running instance plus helpers. Returns how many processes were stopped."""
    found = find_running()
    names = {p: _command(p) for p in found["main"] + found["helpers"]}
    stopped = terminate(found["main"], grace=3.0)
    stopped += terminate([p for p in found["helpers"] if _alive(p)], grace=2.0)
    for f in pid_files():
        try:
            pid = int(f.read_text().strip() or 0) if f.exists() else None
            if pid is not None and (pid in stopped or not _alive(pid)):
                f.unlink()
        except (OSError, ValueError):
            pass
    if not stopped:
        out(f"{PRODUCT} is not running.")
        return 0
    for p in stopped:
        out(f"stopped {p}  {names.get(p, '')[:120]}")
    out(f"{PRODUCT} is off ({len(stopped)} process{'es' if len(stopped) != 1 else ''}).")
    return len(stopped)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["stop"]:
        stop_all()
        return 0
    if args[:1] == ["status"]:
        found = find_running()
        if not found["main"]:
            print(f"{PRODUCT} is not running.")
        for p in found["main"] + found["helpers"]:
            print(f"{p}  {_command(p)[:120]}")
        return 0
    print("usage: python -m spacedive.control stop|status")
    return 2


if __name__ == "__main__":
    sys.exit(main())
