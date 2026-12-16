"""Screen watch: Spacedive sees the screen change while it works, not only when it decides.

Two feeds post into one `Watcher`:

* **Accessibility notifications** (`AXSource`): an AXObserver on the app in front, on its own run-loop thread.
  Focused window changed, window or sheet created, element destroyed, value/title changed, menu opened,
  web page load complete. Arrive within a few milliseconds of the change.
* **A cheap periodic check** (`probe`, every `SPACEDIVE_WATCH_PERIOD` s, default 0.4): front app, focused window
  title, number of windows, whether a sheet/dialog is open. Catches apps that send few notifications and moves the
  AXObserver to the new front app.

Each change becomes an `Event(kind, t, app, detail)`. MAJOR kinds (app, window, dialog, menu, loaded, closed) mean
"what you decided on is stale": the agent re-observes and decides again at once. After its own input the agent asks
`settle()`: wait for the burst of changes to end (a menu opening, a page loading) instead of a fixed sleep.
`wait_change()` wakes as soon as anything happens (waits, Guide mode waiting for the user's click).

With GEMINI_API_KEY set, `spacedive live` streams the screen as video (spacedive/live); without it this watcher is the
default way to see changes as they happen. `SPACEDIVE_WATCH=off` turns it off. It only reads: no input, no prompt
(AXObserverCreate fails quietly without the Accessibility permission; the periodic check then carries on alone).
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

PERIOD_S = float(os.environ.get("SPACEDIVE_WATCH_PERIOD", "0.4"))
KEEP = 200  # events kept

# AX notification → event kind
NOTES = {
    "AXFocusedWindowChanged": "window",
    "AXMainWindowChanged": "window",
    "AXWindowCreated": "window",  # a dialog window is told apart by its subrole (see AXSource._kind)
    "AXSheetCreated": "dialog",
    "AXDrawerCreated": "dialog",
    "AXMenuOpened": "menu",
    "AXMenuClosed": "menu",
    "AXLoadComplete": "loaded",  # WebKit and Chromium: the page finished loading
    "AXUIElementDestroyed": "closed",
    "AXWindowMiniaturized": "window",
    "AXApplicationActivated": "app",
    "AXFocusedUIElementChanged": "focus",
    "AXValueChanged": "value",
    "AXTitleChanged": "title",
    "AXSelectedChildrenChanged": "value",
    "AXSelectedTextChanged": "value",
    "AXCreated": "layout",
    "AXLayoutChanged": "layout",
    "AXRowCountChanged": "layout",
}
MAJOR = {"app", "window", "dialog", "menu", "loaded", "closed"}
SETTLE_KINDS = MAJOR | {"layout", "focus"}  # a ticking value or title (clock, progress) does not keep a settle waiting
DIALOG_SUBROLES = {"AXDialog", "AXSystemDialog", "AXFloatingWindow", "AXApplicationDialog", "AXApplicationAlertDialog"}


@dataclass(frozen=True)
class Event:
    kind: str
    t: float
    app: str = ""
    detail: str = ""

    @property
    def major(self) -> bool:
        return self.kind in MAJOR

    def describe(self) -> str:
        what = {"app": "switched to", "window": "a window changed", "dialog": "a dialog opened", "menu": "a menu opened",
                "loaded": "the page finished loading", "closed": "something closed"}.get(self.kind, self.kind)
        if self.kind == "app":
            return f"{what} {self.app}".strip()
        return f"{what}{': ' + self.detail if self.detail else ''}"


@dataclass
class Probe:
    """What the periodic check reads: cheap, a handful of AX attributes."""
    pid: int = 0
    app: str = ""
    title: str = ""
    windows: int = 0
    dialog: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class Watcher:
    """Collects screen-change events; agents ask it what changed, wait for changes, or wait for quiet."""

    def __init__(self, *, probe: Callable[[], Probe | None] | None = None, source: Any = None,
                 period: float = PERIOD_S, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.period = period
        self.probe = probe
        self.source = source  # AXSource or a fake with follow(pid) / close()
        self.events: list[Event] = []
        self.cond = threading.Condition()
        self.last: Probe | None = None
        self.own_until = 0.0  # changes before this follow our own input (expected, still counted for settle)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.seq = 0

    # ------------------------------------------------------------------ feed

    def post(self, kind: str, app: str = "", detail: str = "") -> Event:
        ev = Event(kind, self.clock(), app, detail[:120])
        with self.cond:
            self.events.append(ev)
            del self.events[:-KEEP]
            self.seq += 1
            self.cond.notify_all()
        return ev

    def check(self) -> list[Event]:
        """One periodic check: compare the probe with the last one, post what differs."""
        if self.probe is None:
            return []
        try:
            now = self.probe()
        except Exception:  # noqa: BLE001  (an app going away mid-read)
            return []
        if now is None:
            return []
        out: list[Event] = []
        before, self.last = self.last, now
        if before is None:
            if self.source is not None and now.pid:
                self.source.follow(now.pid, now.app)
            return out
        if now.pid != before.pid:
            out.append(self.post("app", now.app))
            if self.source is not None and now.pid:
                self.source.follow(now.pid, now.app)
        else:
            if now.dialog and now.dialog != before.dialog:
                out.append(self.post("dialog", now.app, now.dialog))
            elif before.dialog and not now.dialog:
                out.append(self.post("closed", now.app, before.dialog))
            if now.windows != before.windows or now.title != before.title:
                out.append(self.post("window", now.app, now.title))
        return out

    # ------------------------------------------------------------------ run

    def start(self) -> "Watcher":
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="screen-watch")
            self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.period):
            self.check()

    def stop(self) -> None:
        self._stop.set()
        if self.source is not None:
            try:
                self.source.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ ask

    def mark_own(self, secs: float = 0.6) -> None:
        """Our own input just went out: what changes in the next `secs` is its effect, not a surprise."""
        self.own_until = self.clock() + secs

    def since(self, t: float, kinds: set[str] | None = None) -> list[Event]:
        with self.cond:
            return [e for e in self.events if e.t > t and (kinds is None or e.kind in kinds)]

    def major_since(self, t: float) -> Event | None:
        """The first MAJOR change after `t` (a dialog, a new window, another app, a page loaded), or None."""
        found = self.since(t, MAJOR)
        return found[0] if found else None

    def wait_change(self, after: float, timeout: float, kinds: set[str] | None = None,
                    stopped: Callable[[], bool] | None = None) -> Event | None:
        """Block until an event (of `kinds`) newer than `after` arrives; None on timeout or `stopped()`."""
        end = self.clock() + timeout
        with self.cond:
            while True:
                hit = next((e for e in self.events if e.t > after and (kinds is None or e.kind in kinds)), None)
                if hit is not None:
                    return hit
                left = end - self.clock()
                if left <= 0 or (stopped is not None and stopped()):
                    return None
                self.cond.wait(min(left, 0.1))

    last_settle = ""  # how the last settle ended: "quiet" (nothing reacted), "settled" (it reacted, then stopped), "busy"

    def settle(self, after: float, *, first: float = 0.08, quiet: float = 0.12, cap: float = 2.0) -> float:
        """After our input at `after`: return once the screen has stopped changing. `last_settle` says how it ended.

        No change within `first` s → done (most clicks). Changes → wait until none came for `quiet` s, at most `cap`
        s from `after`. A load-complete or a new dialog ends the wait early, once followed by `quiet`."""
        t0 = self.clock()
        end = after + cap
        if self.wait_change(after, max(0.0, after + first - self.clock()), kinds=SETTLE_KINDS) is None:
            self.last_settle = "quiet"  # nothing reacted yet: a slow reaction may still come
            return self.clock() - t0
        self.last_settle = "busy"
        while self.clock() < end:
            with self.cond:
                newest = max((e.t for e in self.events if e.kind in SETTLE_KINDS), default=after)
            left = newest + quiet - self.clock()
            if left <= 0:
                self.last_settle = "settled"  # our input's burst of changes is over: the screen now shows its result
                break
            self.wait_change(newest, min(left, end - self.clock()), kinds=SETTLE_KINDS)
        return self.clock() - t0


# ---------------------------------------------------------------------- macOS feeds


def probe_front() -> Probe | None:
    """Front app, focused window title, window count, open sheet/dialog: ~1-3 ms of AX reads."""
    import ApplicationServices as AS
    from AppKit import NSWorkspace

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    pid, name = int(app.processIdentifier()), str(app.localizedName() or "")
    el = AS.AXUIElementCreateApplication(pid)

    def attr(e: Any, a: str) -> Any:
        err, v = AS.AXUIElementCopyAttributeValue(e, a, None)
        return v if err == 0 else None

    wins = attr(el, "AXWindows") or []
    win = attr(el, "AXFocusedWindow")
    title = str(attr(win, "AXTitle") or "") if win is not None else ""
    dialog = ""
    for w in list(wins)[:8]:
        if str(attr(w, "AXSubrole") or "") in DIALOG_SUBROLES:
            dialog = str(attr(w, "AXTitle") or "dialog")
            break
    if not dialog and win is not None:
        for c in list(attr(win, "AXChildren") or [])[:60]:
            if str(attr(c, "AXRole") or "") == "AXSheet":
                dialog = str(attr(c, "AXTitle") or attr(c, "AXDescription") or "sheet")
                break
    return Probe(pid=pid, app=name, title=title, windows=len(wins), dialog=dialog)


class AXSource:
    """AXObserver on one app at a time, on its own CFRunLoop thread. `follow(pid)` moves it to another app."""

    def __init__(self, post: Callable[..., Any]) -> None:
        self.post = post
        self.pid = 0
        self.app = ""
        self._want: tuple[int, str] | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.ok = False  # an observer is attached (False without the Accessibility permission)
        self.error = ""
        self.created = False  # AXObserverCreate succeeded for the followed app
        self._thread = threading.Thread(target=self._run, daemon=True, name="ax-observer")
        self._thread.start()

    def follow(self, pid: int, app: str = "") -> None:
        with self._lock:
            self._want = (pid, app)

    def close(self) -> None:
        self._stop.set()

    def _kind(self, note: str, element: Any) -> tuple[str, str]:
        kind = NOTES.get(note, "layout")
        detail = ""
        if note in ("AXWindowCreated", "AXFocusedWindowChanged", "AXSheetCreated", "AXMenuOpened", "AXLoadComplete"):
            try:
                import ApplicationServices as AS

                _, sub = AS.AXUIElementCopyAttributeValue(element, "AXSubrole", None)
                _, title = AS.AXUIElementCopyAttributeValue(element, "AXTitle", None)
                detail = str(title or "")
                if note == "AXWindowCreated" and str(sub or "") in DIALOG_SUBROLES:
                    kind = "dialog"
            except Exception:  # noqa: BLE001
                pass
        return kind, detail

    def _run(self) -> None:
        try:
            import ApplicationServices as AS
            import objc
            import Quartz
        except Exception:  # noqa: BLE001  (not macOS)
            return
        observer = None
        source = None
        loop = Quartz.CFRunLoopGetCurrent()

        @objc.callbackFor(AS.AXObserverCreate)  # pyobjc refuses a plain function here ("not a PyObjC closure")
        def callback(_obs: Any, element: Any, note: Any, _ref: Any) -> None:
            try:
                kind, detail = self._kind(str(note), element)
                self.post(kind, self.app, detail)
            except Exception:  # noqa: BLE001
                pass

        while not self._stop.is_set():
            with self._lock:
                want, self._want = self._want, None
            if want is not None and want[0] != self.pid:
                if source is not None:
                    Quartz.CFRunLoopRemoveSource(loop, source, Quartz.kCFRunLoopDefaultMode)
                    observer = source = None
                self.pid, self.app, self.ok = want[0], want[1], False
                try:
                    err, observer = AS.AXObserverCreate(self.pid, callback, None)
                    self.created = err == 0 and observer is not None
                    if self.created:
                        app_el = AS.AXUIElementCreateApplication(self.pid)
                        added = 0
                        for note in NOTES:
                            if AS.AXObserverAddNotification(observer, app_el, note, None) == 0:
                                added += 1
                        source = AS.AXObserverGetRunLoopSource(observer)
                        Quartz.CFRunLoopAddSource(loop, source, Quartz.kCFRunLoopDefaultMode)
                        self.ok = added > 0
                except Exception as e:  # noqa: BLE001  (no permission, app gone: the periodic check carries on)
                    observer = source = None
                    self.error = f"{type(e).__name__}: {e}"[:200]
            Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, 0.1, False)
        if source is not None:
            Quartz.CFRunLoopRemoveSource(loop, source, Quartz.kCFRunLoopDefaultMode)


# ---------------------------------------------------------------------- one per process

_WATCHER: Watcher | None = None
_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get("SPACEDIVE_WATCH", "on").lower() not in ("0", "off", "no", "false")


def mode() -> str:
    """How Spacedive sees changes: 'live' (Gemini video, `spacedive live`), 'ax' (this watcher) or 'off'."""
    if not enabled():
        return "off"
    if os.environ.get("GEMINI_API_KEY") and os.environ.get("SPACEDIVE_LIVE", "0") in ("1", "on", "true", "yes"):
        return "live"
    return "ax"


def get() -> Watcher | None:
    """The running watcher (started on first use), or None when off or not on macOS."""
    global _WATCHER
    if not enabled():
        return None
    with _LOCK:
        if _WATCHER is None:
            try:
                import ApplicationServices  # noqa: F401
            except Exception:  # noqa: BLE001
                return None
            w = Watcher(probe=probe_front)
            w.source = AXSource(w.post)
            _WATCHER = w.start()
        return _WATCHER


def shutdown() -> None:
    global _WATCHER
    with _LOCK:
        if _WATCHER is not None:
            _WATCHER.stop()
            _WATCHER = None
