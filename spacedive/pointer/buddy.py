"""The buddy cursor: Spacedive's on-screen companion.

bin/spacedive-buddy is built from apps/mac/buddy (the overlay window + a small command shim). The companion is an
orange drop that follows the mouse: rings with your voice while listening, a shimmer while thinking, an arc
flight with a dotted trail while working, amber when paused or waiting (countdown pill), one shake on error,
a green burst when done. Circle something while you talk and Spacedive gets that region. It only draws
windows: no extra macOS permissions.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from spacedive.pointer.feed import TaskFeed, status_for
from spacedive.pointer.level import Throttle

# Landing: the buddy reports {"event":"landed","id":…} when its flight to a point ends; Spacedive clicks then.
# Without that report (older buddy binary, no "hello" with "landed"), it waits the old fixed AUTODO_ACT_FLY_S.
LAND_TIMEOUT_S = 1.8  # longest flight is 1.4 s; the rest covers the overlay coming up (AUTODO_LAND_TIMEOUT_S)
HELLO_WAIT_S = 0.3  # how long to wait for a just-started buddy to say which messages it knows

# pill state (voice/overlay.py) → buddy state
STATE = {"listening": "listening", "heard": "processing", "thinking": "processing", "done": "idle", "error": "idle", "idle": "idle"}
COMPANION_STATES = ("idle", "listening", "thinking", "working", "waiting", "paused", "error", "done")


def circle_note(c: dict | None) -> str:
    """One line for the task: where you circled while you spoke (global top-left points, like Accessibility)."""
    if not c:
        return ""
    return (f"The user circled this area of the screen while speaking: x={int(c['x'])}, y={int(c['y'])}, "
            f"width={int(c['w'])}, height={int(c['h'])} (screen points, top-left origin). "
            "\"This\", \"that\" or \"here\" means what is inside it.")


def binary() -> Path:
    from spacedive import config

    return Path(os.environ.get("SPACEDIVE_BUDDY", config.ROOT / "bin" / "spacedive-buddy"))


def stale_sources(exe: Path, src: Path) -> list[str]:
    """Swift files in `src` newer than the built buddy `exe` (names). Non-empty = rebuild: an old buddy ignores newer
    commands and never acks landings, so pointing waits on timeouts and marks may not show."""
    try:
        built = exe.stat().st_mtime
        return sorted(p.name for p in src.glob("*.swift") if p.stat().st_mtime > built)
    except OSError:
        return []


_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_MARKS = re.compile(r"(\*\*|__|\*|`+|~~)")
_MD_LINE = re.compile(r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+(?=\S))", re.M)


def plain(text: str) -> str:
    """Markdown read aloud as plain words: **bold**, `code`, # headings, > quotes, list marks and [links](url) lose
    their marks (the link keeps its words). Lines join with spaces."""
    t = (text or "").replace("```", " ")
    t = _MD_LINK.sub(r"\1", t)
    t = _MD_LINE.sub("", t)
    t = re.sub(r"(?<!\w)_(\S[^_]*?\S|\S)_(?!\w)", r"\1", t)  # _italic_, never snake_case
    t = _MD_MARKS.sub("", t)
    return " ".join(t.split())


def clip_words(text: str, limit: int) -> str:
    """At most `limit` characters, cut after a whole word with "…" when it is longer."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-–—") + "…"


def caption_secs(text: str) -> float:
    """About 2.6 words a second (speaking pace), at least 2.5 s, at most 15 s."""
    return max(2.5, min(15.0, 1.0 + len(text.split()) / 2.6))


class Buddy:
    def __init__(self, exe: Path | None = None) -> None:
        self.exe = exe or binary()
        self.proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self.handlers: list = []  # called with each event dict the buddy sends (e.g. {"event": "stop_job", "id": …})
        self.caps: set[str] = set()  # what the running buddy knows, from its {"event":"hello","caps":[…]}
        self._hello = threading.Event()
        self._landed: dict[str, threading.Event] = {}
        self._skipped: set[str] = set()  # ids the buddy answered with "skipped" (did not fly)
        self._seq = 0
        self.level = Throttle(self._send_level)  # call b.level(0..1) as often as you like: ≤ 30 sends a second
        self.last_flight: dict = {}  # {"id", "status": landed|timeout|legacy|skipped, "seconds"} of the last fly_before_act
        self.feed = TaskFeed(self._feed_send)  # the menu-bar panel's live step list (spacedive/pointer/feed.py)

    @property
    def available(self) -> bool:
        return self.exe.is_file() and os.access(self.exe, os.X_OK) and os.environ.get("SPACEDIVE_BUDDY_OFF", "0") != "1"

    def _ensure(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        if not self.available:
            return False
        self.caps, self._hello = set(), threading.Event()  # a new process says hello again
        self.level.reset()
        self.proc = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1, env=_buddy_env())
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="buddy-events").start()
        return True

    def _read(self, proc: subprocess.Popen[str]) -> None:
        for line in proc.stdout or []:
            self.dispatch(line)

    def dispatch(self, line: str) -> None:
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if isinstance(ev, dict) and ev.get("event"):
            if ev["event"] == "hello":
                self.caps = {str(c) for c in ev.get("caps") or []}
                self._hello.set()
            elif ev["event"] == "landed":
                pid = str(ev.get("id"))
                waiting = self._landed.get(pid)
                if waiting is not None:
                    if ev.get("skipped"):
                        self._skipped.add(pid)
                    waiting.set()
            elif ev["event"] == "circle":
                self._on_circle(ev)
            elif ev["event"] == "typed":
                self.feed.typed()  # the panel's first step says "Typed …", not "Heard …"
            for h in list(self.handlers):
                try:
                    h(ev)
                except Exception as e:  # noqa: BLE001
                    print(f"  ! buddy event: {e}")

    def send(self, **msg: object) -> bool:
        with self._lock:
            if not self._ensure():
                return False
            try:
                assert self.proc and self.proc.stdin
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()
                return True
            except (BrokenPipeError, OSError):
                self.proc = None
                return False

    def point(self, x: float, y: float, label: str = "", pid: str | None = None, rect: dict | None = None) -> bool:
        """Fly to (x, y) in top-left global coordinates. With `pid`, the buddy answers {"event":"landed","id":pid}.
        With `rect` (the control, {"x","y","w","h"}), a soft outline pulses around it while the companion is there."""
        extra: dict = {"id": pid} if pid is not None else {}
        if rect:
            extra["rect"] = [float(rect["x"]), float(rect["y"]), float(rect["w"]), float(rect["h"])]
        return self.send(cmd="show") and self.send(cmd="point", x=x, y=y, label=label, **extra)

    def wait_hello(self, timeout: float = HELLO_WAIT_S) -> bool:
        """True once the running buddy said which messages it knows (self.caps)."""
        return self._hello.wait(timeout)

    def _send_level(self, value: float) -> None:
        """Voice level 0..1 for the waveform. Never starts the buddy: only a running one gets it."""
        if self.proc is not None and self.proc.poll() is None:
            self.send(cmd="level", value=value)

    def fly_and_wait(self, x: float, y: float, label: str = "", timeout: float | None = None,
                     rect: dict | None = None) -> dict:
        """Point and return when the buddy has landed (its ack), at the latest after `timeout` seconds.

        Returns {"id", "status", "seconds"}; status is landed, skipped (buddy busy with its welcome, did not fly),
        timeout (no ack in time), legacy (old buddy without acks: fixed AUTODO_ACT_FLY_S wait) or off (not shown).
        """
        return self.land(self.take_off(x, y, label, rect=rect), timeout)

    def take_off(self, x: float, y: float, label: str = "", rect: dict | None = None) -> dict:
        """Start a flight and return at once: the handle for `land`. Nothing is clicked by flying."""
        self._seq += 1
        pid = f"f{os.getpid()}-{self._seq}"
        done = threading.Event()
        self._landed[pid] = done
        sent = self.point(x, y, label, pid=pid, rect=rect)
        return {"id": pid, "done": done, "sent": sent, "t0": time.monotonic(), "at": (round(x), round(y))}

    def land(self, flight: dict, timeout: float | None = None) -> dict:
        """Wait until the flight `take_off` started has landed (or `timeout`); `last_flight` says how it ended."""
        if timeout is None:
            timeout = float(os.environ.get("AUTODO_LAND_TIMEOUT_S", LAND_TIMEOUT_S))
        pid, done = flight["id"], flight["done"]
        try:
            if not flight["sent"]:
                status = "off"
            elif not (self._hello.wait(HELLO_WAIT_S) and "landed" in self.caps):
                self._warn_old()
                left = float(os.environ.get("AUTODO_ACT_FLY_S", "0.45")) - (time.monotonic() - flight["t0"])
                time.sleep(max(0.0, left))
                status = "legacy"
            elif done.is_set() or done.wait(max(0.0, timeout - (time.monotonic() - flight["t0"]))):
                status = "skipped" if pid in self._skipped else "landed"
            else:
                status = "timeout"
        finally:
            self._landed.pop(pid, None)
            self._skipped.discard(pid)
        self.last_flight = {"id": pid, "status": status, "seconds": round(time.monotonic() - flight["t0"], 3)}
        return self.last_flight

    _warned_old = False

    def _warn_old(self) -> None:
        """Once: the running buddy never said hello, so it is older than this Spacedive (no landing ack)."""
        if self._warned_old:
            return
        self._warned_old = True
        from spacedive import config

        newer = stale_sources(self.exe, config.ROOT / "apps" / "mac" / "buddy")
        print(f"  ! buddy {self.exe} is an old build{' (' + ', '.join(newer[:3]) + ' changed)' if newer else ''}: "
              f"pointing waits fixed times. Rebuild: {config.ROOT}/apps/mac/scripts/build-buddy.sh", flush=True)

    def ring(self, rect: dict, secs: float = 4.0, label: str = "") -> bool:
        """Highlight ring around a control (rect in top-left global coordinates, like Accessibility frames).
        `label`: a few words drawn next to the ring (the step)."""
        extra = {"label": label[:48]} if label else {}
        return self.send(cmd="ring", x=rect["x"], y=rect["y"], w=rect["w"], h=rect["h"], secs=secs, **extra)

    def arrow(self, x1: float, y1: float, x2: float, y2: float, secs: float = 4.0) -> bool:
        return self.send(cmd="arrow", x1=x1, y1=y1, x2=x2, y2=y2, secs=secs)

    def caption(self, text: str, secs: float | None = None) -> bool:
        """Caption above the Dock; stays about as long as it takes to read (or say) it."""
        if os.environ.get("AUTODO_CAPTIONS", "1") == "0":
            return False
        shown = clip_words(plain(text), 240)  # never cut mid-word, never raw ** or # on screen
        if not shown:
            return False
        return self.send(cmd="caption", text=shown, secs=secs if secs is not None else caption_secs(shown))

    def clear_marks(self) -> bool:
        return self.send(cmd="marks_clear")


    # ---------------------------------------------------------------- listening bubble + working bar
    # listen_start → partial/level … → listen_end → working(text) … → done/error (or dismiss). The Swift side
    # (apps/mac/buddy/Bubble.swift) morphs one pill through those phases; its × sends {"event": "stop"}.

    phase = "hidden"  # hidden | listening | pending (released, nothing started yet) | working
    _heard = ""
    _task_pending = False  # a task started mid-sentence (still holding): the bar takes over on release

    def listen_start(self) -> bool:
        self.phase, self._heard, self._task_pending = "listening", "", False
        return self.send(cmd="listen_start")

    def partial(self, text: str) -> bool:
        text = (text or "").strip()
        if not text or text in ("…", "...", "Listening…"):
            return False
        self._heard = text
        return self.send(cmd="partial", text=text[-300:])

    def listen_end(self) -> bool:
        if self.phase != "listening":
            return False
        self.phase = "working" if self._task_pending else "pending"
        return self.send(cmd="listen_end")

    def working(self, text: str = "", task: bool = True) -> bool:
        """What Spacedive does now ("Opening Gmail"). task=False: released, nothing started yet (it may never)."""
        if self.phase == "working" and not task:
            return False
        if self.phase == "listening":  # mid-sentence: Swift keeps the bubble and shows this on release
            self._task_pending = self._task_pending or task
        else:
            self.phase = "working" if task else "pending"
        return self.send(cmd="working", text=(text or doing(self._heard))[:120], task=task)

    def begin(self, utterance: str) -> bool:
        self.feed.task_start(utterance)  # the panel's "Now" card
        return self.working(doing(utterance), task=True)

    def _feed_send(self, **msg: object) -> bool:
        """Task feed → buddy, only to a buddy that is already running (feedback never starts one)."""
        if self.proc is None or self.proc.poll() is not None:
            return False
        return self.send(**msg)

    def step(self, step: dict) -> bool:
        """An agent step finished (spacedive/act/agent.py on_step): the panel gets it as a sentence with its time."""
        return self.feed.step(step)

    def panel_state(self, **extra: object) -> bool:
        """Mode, talk key and model for the panel (starts the buddy, like show)."""
        from spacedive.act import run_mode
        from spacedive.pointer import feed

        from spacedive import safety

        extra.setdefault("paused", safety.paused())  # pause everything is on (spacedive/safety.py)
        from spacedive import rules

        extra.setdefault("claps", rules.listening_for_claps())  # the microphone is open for claps (spacedive/rules.py)
        return self.send(cmd="panel_state", mode=run_mode.current(), talk_key=feed.talk_key_label(),
                         talk_combo=feed.talk_combo_label(), model=feed.model_label(), **extra)

    def redirected(self, text: str) -> bool:
        """A correction reached the running task (spoken or typed): the bar shows the new instruction, the task goes
        on from the current screen. "stop, open Safari instead" → "Open Safari"."""
        from spacedive import amend

        line = doing(amend.instruction(text))
        if not line:
            return False
        self._heard = text
        if self.phase == "listening":  # still holding the talk key: Swift shows it on release
            self._task_pending = True
        else:
            self.phase = "working"
        return self.send(cmd="working", text=line[:120], task=True)

    def open_typing(self) -> bool:
        """Open the pill's text field (menu bar "Type a command…"). The shortcut does the same inside the buddy."""
        return self.send(cmd="type")

    def _ended_while_listening(self) -> bool:
        """A mid-sentence task ended while the key is still held: the bubble stays, nothing to show."""
        if self.phase == "listening":
            self._task_pending = False
            return True
        return False

    def done(self, text: str = "") -> bool:
        if self._ended_while_listening():
            return self.send(cmd="working_clear")
        self.phase = "hidden"
        return self.send(cmd="done", text=text[:80])

    def error(self, text: str) -> bool:
        if self._ended_while_listening():
            return self.send(cmd="working_clear")
        self.phase = "hidden"
        return self.send(cmd="error", text=short_error(text))

    def dismiss(self) -> bool:
        if self._ended_while_listening():
            return self.send(cmd="working_clear")
        self.phase = "hidden"
        return self.send(cmd="dismiss")

    def finish(self, reply: str, failed: bool = False) -> bool:
        """End of a command: a check mark (the answer itself shows as the caption), a short error, or just away.
        Right after you took over, the companion stays paused (amber) instead of claiming done. A stopped command
        shows the same quiet pause with "Stopped" in the user's language, never the done burst."""
        took_over = self.recently_paused()
        status = "stopped" if took_over else status_for(reply, failed)
        self.feed.task_end(status, reply)
        if status == "stopped" and not took_over:
            from spacedive.lang import t

            gone = self.dismiss()  # the bar goes; the paused look lingers on its own and then rests
            self.companion("paused", t("Gestoppt", "Stopped"))
            return gone
        if not reply or reply == "__stop__" or reply.startswith(("ignored:", "[dry]")) or took_over:
            return self.dismiss()
        return self.error(reply) if failed else self.done()

    def settings(self) -> bool:
        return self.send(cmd="settings")

    # ---------------------------------------------------------------- companion states, countdown, circle
    # The companion (apps/mac/buddy/Companion.swift) reads most states from the messages above (listen_start,
    # level, working, done, error …). These set the rest. Messages: see apps/mac/buddy/CompanionBridge.swift.

    _paused_at = -1e9
    last_circle: dict | None = None  # {"x","y","w","h","points","length","at"} of the last circle you drew

    def companion(self, state: str, text: str = "") -> bool:
        """Any companion state by name: idle, listening, thinking, working, waiting, paused, error, done."""
        if state not in COMPANION_STATES:
            return False
        return self.send(cmd="companion", state=state, text=text[:40])

    def pause(self, text: str = "") -> bool:
        """You took the mouse back: amber and still for a moment (the task has stopped)."""
        from spacedive.lang import t

        self._paused_at = time.monotonic()
        return self.send(cmd="show") and self.companion("paused", text or t("Du hast übernommen", "You took over"))

    def recently_paused(self, within_s: float = 6.0) -> bool:
        return time.monotonic() - self._paused_at < within_s

    def confirm(self, cid: str, summary: str, secs: float, detail: dict | None = None) -> bool:
        """Countdown pill: "Send to Anna · in 10 s · Cancel · Now". Running out is no; it never sends by itself.
        `detail`: exactly what a risky step sends, {"app","to","subject","text"} (text ≤ 400 characters, secrets
        hidden), or {"app","injection"} when the screen tried to give orders."""
        extra: dict = {}
        if detail:
            from spacedive import scrub

            extra["detail"] = {str(k): scrub.text(v)[:400] for k, v in detail.items() if v}
        return self.send(cmd="show") and self.send(cmd="confirm", id=cid, summary=summary[:48], secs=float(secs), **extra)

    def confirm_end(self, cid: str) -> bool:
        """The question was answered another way (talk key, timeout): the pill goes."""
        if self.proc is None or self.proc.poll() is not None:
            return False
        return self.send(cmd="confirm_end", id=cid)

    def circle_start(self) -> bool:
        """Talk key down: circling something with the pointer now gives Spacedive that region."""
        if os.environ.get("SPACEDIVE_CIRCLE", "1") == "0" or self.proc is None or self.proc.poll() is not None:
            return False
        return self.send(cmd="circle_start")

    def circle_end(self) -> bool:
        """Talk key up: the buddy answers {"event":"circle",…} (a closed loop) or {"event":"circle","none":true}."""
        if self.proc is None or self.proc.poll() is not None:
            return False
        return self.send(cmd="circle_end")

    def circled(self, max_age_s: float = 30.0, consume: bool = True) -> dict | None:
        """The region you circled while talking, if it is fresh (global top-left points)."""
        c = self.last_circle
        if not c or time.monotonic() - c["at"] > max_age_s:
            return None
        if consume:
            self.last_circle = None
        return c

    def _on_circle(self, ev: dict) -> None:
        if ev.get("none"):
            self.last_circle = None
            return
        try:
            self.last_circle = {k: float(ev[k]) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            self.last_circle = None
            return
        self.last_circle.update(points=int(ev.get("points") or 0), length=int(ev.get("length") or 0), at=time.monotonic())

    def task_running(self) -> bool:
        """A command's working bar is up (begin … finish): only its finish takes it down."""
        return self.phase == "working" and self.feed.id is not None

    def state(self, pill_state: str, text: str = "") -> bool:
        """The pill's state (voice/overlay.py) drives the buddy cursor and the bubble."""
        s = STATE.get(pill_state, "idle")
        if pill_state == "idle" and self.task_running():
            return False  # an unrelated hide (a question answered, a pill timing out) mid-task: the bar stays
        self._bubble(pill_state, text)
        if s == "idle":  # the buddy leaves; its "hide" also takes rings and arrows along (main.swift)
            return self.send(cmd="state", state=s) and self.send(cmd="hide")
        return self.send(cmd="show") and self.send(cmd="state", state=s)

    def _bubble(self, pill_state: str, text: str) -> None:
        if pill_state == "listening":
            if self.phase != "listening":
                self.listen_start()
            self.partial(text)
        elif pill_state == "heard":
            if self.phase == "listening":
                self.partial(text)
            elif self.phase in ("pending", "hidden"):  # the final transcript, or a question to approve
                self._heard = text or self._heard
                # Only a running command holds the bar until its finish; a question outside one (a routine, a
                # helper) shows like a released sentence and leaves with the next idle.
                self.working(doing(self._heard) if self.phase == "pending" else text,
                             task=self.phase != "pending" and self.feed.id is not None)
        elif pill_state == "thinking":
            if self.phase == "listening":
                self.listen_end()
            meaningful = text and text.strip() not in ("…", "...")
            if self.phase == "working" and not meaningful:
                return
            self.working(text if meaningful else "", task=self.phase == "working" or bool(meaningful))
        elif pill_state == "done":
            if self.phase != "hidden":
                self.done(text)
        elif pill_state == "error":
            if self.phase == "listening":  # e.g. speech failed while holding: show it, not swallow it
                self.phase = "pending"
            self.error(text)
        elif pill_state == "idle":
            if self.phase == "listening":
                self.listen_end()
            elif self.phase == "pending" or (self.phase == "working" and self.feed.id is None):
                self.dismiss()  # nothing runs: the bar never stays up on its own

    def fly_ahead(self, action: dict, verb: str = "") -> None:
        """Start flying to the control the next step will use while the safety check decides on it: feedback only.
        Nothing is pressed by flying; the step still waits for its yes. `fly_before_act` for the same control then
        waits only for what is left of this flight, so a step that is asked about shows where it would act, and one
        that is allowed at once lands no later than before."""
        r = action.get("rect")
        if not r or not self.available:
            return
        from spacedive.lang import t

        x, y = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
        flight = self.take_off(x, y, f"{verb or t('Klick', 'Click')}: {str(action.get('label') or '')[:40]}", rect=r)
        self._ahead = flight

    def call_off(self) -> None:
        """The step was not allowed: forget the flight started ahead (the pointer stays where it landed)."""
        flight, self._ahead = getattr(self, "_ahead", None), None
        if flight is not None:
            self._landed.pop(flight["id"], None)

    def fly_before_act(self, action: dict, verb: str = "") -> None:
        """Fly to the control Spacedive is about to use, so you see what it does; the click follows on arrival."""
        r = action.get("rect")
        if not r or not self.available:
            return
        from spacedive.lang import t

        verb = verb or t("Klick", "Click")
        x, y = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
        ahead, self._ahead = getattr(self, "_ahead", None), None
        if ahead is not None and ahead["at"] == (round(x), round(y)):
            self.land(ahead)  # already on its way since the safety check started: wait only for the rest
            return
        # The flight takes 0.6–1.4 s; the click waits for the buddy's "landed" (timeout AUTODO_LAND_TIMEOUT_S).
        self.fly_and_wait(x, y, f"{verb}: {str(action.get('label') or '')[:40]}", rect=r)

    def input(self, on: bool) -> bool:
        """Our own click is going out ({"cmd":"input","on":…}): the buddy's pill and notch bar let clicks through, so a
        click under them reaches the app. Only to a buddy that already runs (never starts one); never raises."""
        try:
            if self.proc is None or self.proc.poll() is not None:
                return False
            return self.send(cmd="input", on=bool(on))
        except Exception:  # noqa: BLE001  (input must go out even when the buddy is gone)
            return False

    def close(self) -> None:
        with self._lock:
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.stdin.close()  # type: ignore[union-attr]
                    self.proc.wait(2)
                except Exception:  # noqa: BLE001
                    self.proc.kill()
            self.proc = None


# ---------------------------------------------------------------- labels for the working bar

_FILLER = re.compile(r"^(?:(?:hey|ok|okay)\s+spacedive[,\s]+|(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+)+", re.I)
_IRREGULAR = {"run": "Running", "put": "Putting", "get": "Getting", "set": "Setting", "stop": "Stopping",
              "plan": "Planning", "drop": "Dropping", "drag": "Dragging", "swap": "Swapping", "go": "Going",
              "see": "Seeing", "be": "Being", "dim": "Dimming", "jot": "Jotting", "chat": "Chatting",
              "shut": "Shutting", "skip": "Skipping", "pin": "Pinning", "tap": "Tapping", "map": "Mapping"}
_VERBS = {"open", "move", "draft", "write", "make", "play", "send", "find", "search", "show", "read", "create", "add",
          "delete", "remove", "close", "start", "change", "turn", "reply", "book", "schedule", "type", "click", "edit",
          "rename", "copy", "paste", "draw", "check", "look", "summarize", "summarise", "translate", "save", "share",
          "list", "mark", "archive", "call", "text", "message", "email", "build", "fix", "clean", "sort", "update",
          "cut", "trim", "record", "export", "import", "upload", "download", "join", "mute", "unmute", "pause",
          "resume", "zoom", "scroll", "select", "fill", "answer", "invite", "cancel", "order", "print", "convert",
          "model", "tell", "explain", "take", "use", "launch", "install", "compose", "forward", "reschedule", "file",
          "organize", "organise", "highlight", "color", "colour", "resize", "rotate", "crop"} | set(_IRREGULAR)


def _ing(verb: str) -> str:
    v = verb.lower()
    if v in _IRREGULAR:
        return _IRREGULAR[v]
    if v.endswith("ie"):
        v = v[:-2] + "y"
    elif v.endswith("e") and not v.endswith(("ee", "ye", "oe")):
        v = v[:-1]
    return v.capitalize() + "ing"


def doing(utterance: str) -> str:
    """The working bar's line: "open gmail" → "Opening gmail", "could you push the review to friday?" →
    "Pushing the review to friday". Other languages and non-verbs stay as said (first letter upper)."""
    t = _FILLER.sub("", (utterance or "").strip()).strip().rstrip("?.!").strip()
    if not t:
        return ""
    first, _, rest = t.partition(" ")
    if first.lower() in _VERBS:
        return f"{_ing(first)} {rest}".strip()
    return t[0].upper() + t[1:]


def short_error(text: str) -> str:
    """Error line for the bar: the first sentence, at most ~70 characters."""
    t = " ".join((text or "").split())
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    t = m.group(1) if m else t
    return t if len(t) <= 72 else t[:69].rstrip() + "…"


_BUDDY: Buddy | None = None


def mirror_overlay(overlay, b: "Buddy") -> None:  # noqa: ANN001
    """One caption on screen. While the buddy runs, its notch bubble (apps/mac/buddy/Bubble.swift) is the only place
    the live words and the final transcript show: the old top pill (spacedive/voice/overlay.py) sits on the same spot, so
    drawing both stacked one over the other. The pill draws only when the buddy is not running (it never started,
    or it quit), so there is always exactly one."""
    set_, hide_ = overlay.set, overlay.hide

    def live() -> bool:
        return b.proc is not None and b.proc.poll() is None

    def set_one(state: str, text: str, revert_after: float | None = None) -> None:
        b.state(state, text)  # starts the buddy if needed; a deliberate no-op (idle mid-task) still counts as shown
        if live():
            hide_()  # never a second copy behind the bubble
        else:
            set_(state, text, revert_after)

    def hide_one() -> None:
        hide_()
        b.state("idle")

    overlay.set, overlay.hide = set_one, hide_one
    overlay.pill_hide = hide_  # only the top pill: the companion keeps what it shows


def get() -> Buddy:
    global _BUDDY
    if _BUDDY is None:
        _BUDDY = Buddy()
        _BUDDY.handlers.append(_on_event)
        atexit.register(_BUDDY.close)
    return _BUDDY


def synthetic_input(on: bool) -> bool:
    """spacedive/act/synth.py calls this around each of our own clicks. No buddy yet: nothing to do (none is started)."""
    b = _BUDDY
    return b.input(on) if b is not None else False


def _buddy_env() -> dict[str, str]:
    """The buddy calls back into Python (Settings, onboarding key → Keychain): tell it where Python lives."""
    try:
        from spacedive import settings

        return settings.window_env()
    except Exception:  # noqa: BLE001
        return dict(os.environ)


def set_mode(mode: str) -> str:
    """The panel's mode switch: this process at once, and saved for the next start. Returns the mode or ""."""
    from spacedive.act import run_mode

    m = run_mode.normalise(mode)
    if not m:
        return ""
    os.environ[run_mode.ENV] = m
    try:
        from spacedive import settings

        settings.set_value("mode", m)
    except Exception as e:  # noqa: BLE001
        print(f"  ! mode not saved: {e}")
    return m




def _on_event(ev: dict) -> None:
    """× on the working bar or Stop in the panel: stop the running task (same as Control-Option-Esc). Settings opens
    its window. The panel's mode switch, Jobs and Quit land here too."""
    kind = ev.get("event")
    if kind == "stop":
        from spacedive import control

        control.cancel_task()
    elif kind in ("pause_all", "undo_last"):  # pause everything, the panel's Undo (spacedive/safety.py)
        from spacedive import safety

        safety.on_event(ev)
    elif kind == "claps_off":  # the menu's Stop Listening for Claps
        from spacedive import rules

        notice(rules.hear("stop listening for claps").say)
    elif kind == "open_settings":
        from spacedive import settings

        settings.open_window()
    elif kind == "mode":
        m = set_mode(str(ev.get("mode") or ""))
        if m:
            print(f"  · mode: {m}", flush=True)
    elif kind == "report":  # the menu's Report a Problem: a zip in ~/Downloads, shown in Finder, never uploaded
        from spacedive import trail

        notice(trail.report_and_show())
    elif kind == "quit":
        from spacedive import control

        threading.Thread(target=control.quit_now, daemon=True, name="panel-quit").start()
    elif kind == "permission":
        # The onboarding window saw a switch turn on (its own live check). After Input Monitoring: one restart, so
        # the talk key's event tap is made again (spacedive/setup.py; never more than once per 15 minutes).
        from spacedive import setup

        if setup.on_buddy_permission(str(ev.get("id") or ""), bool(ev.get("on"))) == "relaunch":
            from spacedive import control

            print("  · Input Monitoring is on: restarting once", flush=True)
            threading.Thread(target=control.quit_now, daemon=True, name="permission-restart").start()
    elif kind == "model_changed":
        # Onboarding saved a key or chose a model: the engine read its model at start, so it restarts once to use it.
        from spacedive import setup

        if setup.on_model_changed() == "relaunch":
            from spacedive import control

            print("  · new model chosen: restarting once", flush=True)
            threading.Thread(target=control.quit_now, daemon=True, name="model-restart").start()


def notice(text: str) -> bool:
    """A short confirmation ("Saved Spacedive-log-2026-12-15.csv in Downloads"). A buddy without the notice toast
    shows it as a caption."""
    b = get()
    sent = b.send(cmd="notice", text=text[:200])
    if "notice" not in b.caps:
        return b.caption(text)
    return sent


