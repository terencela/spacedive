"""Eager start: do the read-only work while the user is still speaking.

On a stable partial transcript (the PartialController's debounce fired and Spacedive says it is a screen
task that is still waiting for the final), a background thread:

1. routes the command (router.decide: one fast-model call),
2. if the route is the desktop loop: observes the front app (Accessibility, read-only) and asks Spacedive
   for the first decision on that screen (one model call, nothing executed).

On the final transcript the work is reused only if the final text is the same as the prepared partial
(whitespace and trailing punctuation aside, case kept) and, for the first decision, only if the
screen fingerprint has not changed. Nothing here clicks, types or presses: acting still waits for
the final. ``AUTODO_EAGER=off`` turns it off.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

MAX_AGE_S = 20.0
EARLY_MAX_AGE_S = 15.0     # a read taken at key down is offered to the task for this long (fresh() checks it anyway)
_LOCK = threading.Lock()
_OBSERVE = threading.Lock()  # one read of the shared Desktop at a time (key-down read and eager preparation)
_EARLY: dict[str, Any] | None = None  # {"screen", "at", "thread"}: the front window read while the key is held
_CURRENT: "Prepared | None" = None
_ACTIVE_TASKS = 0          # desktop tasks running now: never observe in parallel with one
_DESKTOP: Any = None


def enabled() -> bool:
    return (os.environ.get("AUTODO_EAGER") or "on").strip().lower() not in ("0", "off", "false", "no")


def norm(text: str) -> str:
    return " ".join((text or "").split()).rstrip(" .!?,;:")


def loose(text: str) -> str:
    """Words only, lower case: Apple's partial "Hey how are you" and the clip's "Hey, how are you?" are the same
    words. Good enough for the route; the prepared first step still needs the exact text."""
    import re

    return " ".join(re.findall(r"[^\W_]+", (text or "").lower()))


@dataclass
class Prepared:
    text: str
    key: str
    started: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    route: str | None = None
    screen: dict[str, Any] | None = None
    decision: dict[str, Any] | None = None
    error: str | None = None
    timings: dict[str, int] = field(default_factory=dict)


def shared_desktop() -> Any:
    """The one Desktop the click loop uses: prepared node ids must be the ones the loop acts on."""
    global _DESKTOP
    if _DESKTOP is None:
        from spacedive.see.desktop import Desktop

        _DESKTOP = Desktop()
    return _DESKTOP


class task_running:
    """Context manager around a desktop task; preparation does not observe while one runs."""

    def __enter__(self) -> "task_running":
        global _ACTIVE_TASKS
        with _LOCK:
            _ACTIVE_TASKS += 1
        return self

    def __exit__(self, *exc: object) -> None:
        global _ACTIVE_TASKS
        with _LOCK:
            _ACTIVE_TASKS -= 1


def _default_route(text: str) -> str:
    from spacedive import router

    return router.decide(text, router.available_routes())


def _default_observe() -> dict[str, Any]:
    return shared_desktop().observe()


def _default_choose(screen: dict[str, Any], goal: str) -> dict[str, Any]:
    from spacedive.brain.policy import choose

    return choose(screen, goal, [])


_LAST_SLOT: dict[str, Any] = {}


def read_ahead(*, observe: Callable[[], dict[str, Any]] | None = None, background: bool = True) -> bool:
    """Talk key down: read the front window (Accessibility, read-only) while the user is still speaking, so the
    task that may follow starts from a finished read. Nothing runs while a task is running. True when started."""
    global _EARLY
    if not enabled() or os.environ.get("SPACEDIVE_READ_AHEAD", "on").strip().lower() in ("0", "off", "false", "no"):
        return False
    with _LOCK:
        if _ACTIVE_TASKS > 0:
            return False
        slot: dict[str, Any] = {"screen": None, "at": 0.0, "thread": None}
        _EARLY = slot
        _LAST_SLOT["slot"] = slot
    read = observe or _default_observe

    def work() -> None:
        try:
            t0 = time.perf_counter()
            with _OBSERVE:
                with _LOCK:
                    if _ACTIVE_TASKS > 0 or _EARLY is not slot:
                        return
                screen = read()
            if isinstance(screen, dict) and screen.get("actions") is not None:
                slot["screen"], slot["at"] = screen, time.monotonic()
                print(f"  ⚡ screen read while the key is held: {screen.get('app')} "
                      f"({len(screen['actions'])} controls, {round((time.perf_counter() - t0) * 1000)} ms)", flush=True)
        except Exception as e:  # noqa: BLE001  (optional: the task reads the screen itself)
            print(f"  · read ahead failed: {e}", flush=True)

    def picture() -> None:  # a small picture too: a question about the screen answers without waiting for one
        try:
            from spacedive.see.desktop import Desktop

            t0 = time.perf_counter()
            shot = Desktop.screenshot(max_side=SHOT_SIDE)
            slot["shot"], slot["shot_at"] = shot, time.monotonic()
            if shot:
                print(f"  ⚡ picture while the key is held ({round((time.perf_counter() - t0) * 1000)} ms)", flush=True)
        except Exception:  # noqa: BLE001  (optional)
            pass

    if background:
        t = threading.Thread(target=work, daemon=True, name="spacedive-read-ahead")
        slot["thread"] = t
        t.start()
        if observe is None and os.environ.get("SPACEDIVE_PICTURE_AHEAD", "on").strip().lower() not in ("0", "off", "false", "no"):
            p = threading.Thread(target=picture, daemon=True, name="spacedive-picture-ahead")
            slot["shot_thread"] = p
            p.start()
    else:
        work()
    return True


SHOT_SIDE = 768


def early_picture(wait_s: float = 1.0) -> str | None:
    """The small picture taken at key down (not used up: only screen questions read it), while young."""
    with _LOCK:
        slot = _EARLY or _LAST_SLOT.get("slot")
    if slot is None:
        return None
    t = slot.get("shot_thread")
    if t is not None and t.is_alive():
        t.join(wait_s)
    shot = slot.get("shot")
    if not shot or time.monotonic() - float(slot.get("shot_at") or 0) > EARLY_MAX_AGE_S:
        return None
    return shot


def early_read(wait_s: float = 1.0) -> dict[str, Any] | None:
    """The screen read taken at key down, without using it up (a question about the screen only looks at it)."""
    with _LOCK:
        slot = _EARLY or _LAST_SLOT.get("slot")
    if slot is None:
        return None
    t = slot.get("thread")
    if t is not None and t.is_alive():
        t.join(wait_s)
    screen = slot.get("screen")
    if screen is None or time.monotonic() - float(slot.get("at") or 0) > EARLY_MAX_AGE_S:
        return None
    try:
        from spacedive.act import actions

        pid = actions.frontmost_pid()
    except Exception:  # noqa: BLE001
        return None
    return screen if pid and pid == screen.get("pid") else None


def early_screen(desktop: Any, *, take: bool = True, wait_s: float = 0.5,
                 front_pid: Callable[[], int | None] | None = None) -> dict[str, Any] | None:
    """The read taken at key down, for this Desktop only (node ids belong to the Desktop that read them), while it is
    young and the same app is still in front. `take` uses it up: a second task never starts from an old read.
    The click loop still checks the screen before its first step (Desktop.fresh), so a change since is caught."""
    global _EARLY
    with _LOCK:
        slot = _EARLY
    if slot is None or desktop is None or desktop is not _DESKTOP:
        return None
    t = slot.get("thread")
    if t is not None and t.is_alive():
        t.join(wait_s)
    screen = slot.get("screen")
    if take:
        with _LOCK:
            if _EARLY is slot:
                _EARLY = None
    if screen is None or time.monotonic() - slot["at"] > EARLY_MAX_AGE_S:
        return None
    try:
        pid = front_pid() if front_pid is not None else _front_pid(desktop)
    except Exception:  # noqa: BLE001
        return None
    return screen if pid is not None and pid == screen.get("pid") else None


def _front_pid(desktop: Any) -> int | None:
    from spacedive.act import actions

    return actions.frontmost_pid() or None


def start(text: str, *, decide_route: Callable[[str], str] | None = None,
          observe: Callable[[], dict[str, Any]] | None = None,
          choose: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
          background: bool = True) -> Prepared | None:
    """Prepare for `text` (a partial). A newer partial replaces an older preparation."""
    global _CURRENT
    if not enabled() or not norm(text):
        return None
    key = norm(text)
    with _LOCK:
        if _CURRENT is not None and _CURRENT.key == key and time.monotonic() - _CURRENT.started < MAX_AGE_S:
            return _CURRENT
        p = Prepared(text=text, key=key)
        _CURRENT = p
    run = lambda: _work(p, decide_route or _default_route, observe or _default_observe, choose or _default_choose)  # noqa: E731
    if background:
        threading.Thread(target=run, daemon=True, name="autodo-prep").start()
    else:
        run()
    return p


def _work(p: Prepared, decide_route: Callable[[str], str], observe: Callable[[], dict[str, Any]],
          choose: Callable[[dict[str, Any], str], dict[str, Any]]) -> None:
    try:
        t0 = time.perf_counter()
        p.route = decide_route(p.text)
        p.timings["route_ms"] = round((time.perf_counter() - t0) * 1000)
        if p.route == "desktop":
            with _LOCK:
                busy = _ACTIVE_TASKS > 0
            if not busy and _CURRENT is p:
                t1 = time.perf_counter()
                early = early_screen(_DESKTOP, take=False) if observe is _default_observe else None
                if early is not None:
                    p.screen = dict(early)  # the read from key down, still current: no second walk of the window
                else:
                    with _OBSERVE:
                        p.screen = observe()
                if isinstance(p.screen, dict) and "actions" in p.screen and observe is _default_observe:
                    from spacedive.brain import multimodal  # same vision elements as the loop will see (frame from key-down)

                    p.screen = multimodal.enrich(p.screen, p.text)
                p.timings["observe_ms"] = round((time.perf_counter() - t1) * 1000)
                t2 = time.perf_counter()
                p.decision = choose(p.screen, p.text)
                p.timings["decide_ms"] = round((time.perf_counter() - t2) * 1000)
    except Exception as e:  # noqa: BLE001  (preparation is optional; the final path does the work itself)
        p.error = str(e)
    finally:
        p.done.set()
        print(f"  ⚡ prepared {p.text!r}: route={p.route} {p.timings}{' error=' + p.error if p.error else ''}", flush=True)


def take(text: str, wait_s: float = 2.0, exact: bool = True) -> Prepared | None:
    """The preparation for this final text (exact: the same text; else the same words), waiting a little for one
    still in flight."""
    with _LOCK:
        p = _CURRENT
    same = (p.key == norm(text)) if (p is not None and exact) else (p is not None and loose(p.text) == loose(text))
    if p is None or not same or time.monotonic() - p.started > MAX_AGE_S:
        return None
    if not p.done.wait(wait_s):
        return None
    return p if p.error is None or p.route else None


def route_for(text: str) -> str | None:
    p = take(text, exact=False)
    return p.route if p else None


def seed_for(text: str, screen: dict[str, Any]) -> dict[str, Any] | None:
    """The prepared first decision, only for the same text on the same screen (fingerprint). Used once."""
    p = take(text, wait_s=0.0)
    if p is None or p.decision is None or p.screen is None:
        return None
    if p.screen.get("fingerprint") != screen.get("fingerprint"):
        return None
    decision, p.decision = p.decision, None
    return decision


def clear() -> None:
    global _CURRENT, _EARLY
    with _LOCK:
        _CURRENT = None
        _EARLY = None
