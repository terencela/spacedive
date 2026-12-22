"""Talk without holding the key, and say one prompt after another.

Two pieces, both free of audio and models so they can be tested with fake transcripts:

* `Endpointer` decides when a spoken prompt is finished. It combines how long it has been quiet (the audio level and
  the live words both count as speech) with how finished the words look. The quiet it needs adapts: about 0.6 s when
  the model says the sentence is complete, about 1.0 s when it is unsure, longer when the speaker's own pauses
  are long, and it keeps listening (up to HOLD_S) after a trailing "and", "um" or "the".
* `PromptStream` is one continuous listen (key held, or tapped on). Each finished prompt is cut off the live text and
  runs at once. While a task runs, a correction ("no, not that", "stop", "also add …") goes to that task
  straight away (spacedive/amend.py); any other prompt waits its turn and runs when the task before it is done. Listening
  never stops for this. Key up hands over the last words too, even half a sentence. A second tap ends a tap listen
  and runs the words said so far; quiet ends it by itself.

A press shorter than TAP_S is a tap: listening stays on until the speaker is done (and, with conversation mode, for
FOLLOW_S after the reply for a follow-up). A longer press is push-to-talk as before: key up ends it.
"""
from __future__ import annotations

import os
import queue
import threading
import time
from typing import Any, Callable

TAP_S = 0.35  # a press shorter than this is a tap (listen on), longer is a hold (push-to-talk)
MIN_QUIET_S = 0.6  # quiet needed after a sentence the model calls complete
MAX_QUIET_S = 1.0  # quiet needed when it is unsure
HOLD_S = 3.0  # quiet allowed after a trailing "and…", "um", "the" before the words still go
IDLE_S = 5.0  # tap mode: this long with nothing said, listening ends
FOLLOW_S = 6.0  # conversation mode: listening after a reply for a follow-up without pressing
COMPLETE_HIGH = 0.75
COMPLETE_LOW = 0.3  # the model thinks more is coming: wait longer (UNSURE_S)
UNSURE_S = 1.8
ASK_AFTER_S = 0.3  # quiet before the scorer is asked
SPEECH_LEVEL = 0.08  # mic level 0..1 above which a frame counts as voice
ABOVE_ROOM = 0.12  # and this much louder than the room's own steady noise (a fan, a street, music)
NOISE_EXTRA_S = 0.7  # sound without new words holds a finished prompt back by this much at most


def conversation_on() -> bool:
    return (os.environ.get("SPACEDIVE_FOLLOW_UP") or "on").strip().lower() not in ("0", "off", "false", "no")


def tap_on() -> bool:
    return (os.environ.get("SPACEDIVE_TAP_TO_TALK") or "on").strip().lower() not in ("0", "off", "false", "no")


def stream_on() -> bool:
    return (os.environ.get("SPACEDIVE_PROMPT_STREAM") or "on").strip().lower() not in ("0", "off", "false", "no")


def level_hook(other: Callable[[float], Any] | None, prompts: "PromptStream") -> Callable[[float], None]:
    """The mic level goes to the listening bubble (when there is one) and to the endpointer."""
    def feed(level: float) -> None:
        if other is not None:
            try:
                other(level)
            except Exception:  # noqa: BLE001  (feedback only)
                pass
        prompts.level(level)

    return feed


def is_tap(pressed_s: float) -> bool:
    return 0.0 <= pressed_s < TAP_S


def _default_complete(text: str) -> float:
    """How finished the words look, 0..1. The grammar check only ever lowers it (a trailing "and" or "um")."""
    from spacedive.voice.partials import judge

    j = judge(text)
    return 0.9 if j == "complete" else -1.0 if j == "filler" else 0.0


class Endpointer:
    """When has the speaker finished this prompt? Feed words and levels; ask `done(now)`."""

    def __init__(self, complete: Callable[[str], float] | None = None) -> None:
        self.complete = complete or _default_complete
        self.room: float | None = None  # the quietest recent level: kept between prompts
        self.reset()

    def reset(self) -> None:
        self.text = ""
        self.changed_at = 0.0
        self.began_at = 0.0  # when this prompt's first word came
        self.voice_at = 0.0
        self.gaps: list[float] = []
        self._score: tuple[str, float] | None = None

    def words(self, text: str, now: float) -> None:
        text = " ".join((text or "").split())
        if text == self.text:
            return
        if self.text and self.changed_at:
            self.gaps.append(now - self.changed_at)
        if not self.text:
            self.began_at = now
        self.text, self.changed_at = text, now
        self.voice_at = max(self.voice_at, now)

    def level(self, level: float, now: float) -> None:
        # The room level drops at once and rises slowly, so the gaps between words show how loud the room itself is.
        self.room = level if self.room is None or level < self.room else self.room + (level - self.room) * 0.01
        if level >= max(SPEECH_LEVEL, self.room + ABOVE_ROOM):
            self.voice_at = now

    def score(self) -> float:
        """0..1 from the scorer; None from it means "not known yet" (unsure for now, asked again next time)."""
        if self._score is None or self._score[0] != self.text:
            try:
                got = self.complete(self.text)
            except Exception:  # noqa: BLE001  (unsure: the longer quiet decides)
                got = 0.5
            if got is None:
                return 0.5
            self._score = (self.text, float(got))
        return self._score[1]

    def quiet_needed(self) -> float:
        """Adaptive: short for a clear sentence, longer when unsure or when this speaker pauses long between words."""
        s = self.score()
        if s < 0:
            return float("inf")  # "um" alone: never a prompt by itself, it joins what comes next (or key up)
        if s <= 0.05:
            return HOLD_S  # "open Safari and…", "um": keep listening
        if s < COMPLETE_LOW:
            return UNSURE_S  # the words make sense but the model expects more
        base = MIN_QUIET_S if s >= COMPLETE_HIGH else MAX_QUIET_S
        if self.gaps:
            g = sorted(self.gaps)[int(0.9 * (len(self.gaps) - 1))]
            base = max(base, min(MAX_QUIET_S, 1.3 * g))
        return base

    def done(self, now: float) -> bool:
        if not self.text:
            return False
        last = max(self.changed_at, self.voice_at)
        if now - last < ASK_AFTER_S and now - self.changed_at < ASK_AFTER_S + NOISE_EXTRA_S:  # still talking: the scorer (maybe a model) is not asked on every word
            return False
        need = self.quiet_needed()
        return now - last >= need or now - self.changed_at >= need + NOISE_EXTRA_S


class PromptStream:
    """One continuous listen: finished prompts run at once, later ones queue behind a running task.

    run(text, token)  runs one prompt to the end (the app's normal final path; it starts the task). `token` is what
                      `on_cut` returned for it (the app's own note: the clip job, the stop count), or None.
    on_cut(text)      the prompt was cut off the live text: the engine starts its text over. Returns a token, or
                      False when the engine is already ending (its own final will carry these words).
    busy()            a task is running now.
    is_correction(t)  the prompt changes the running task (amend) instead of being a new one.
    muted()           Spacedive is speaking: what the mic hears now is its own voice, never a prompt.
    on_discard()      the words heard while it spoke are thrown away (the engine starts over).
    on_end()          a tap listen ended by itself (quiet).
    asked()           an approval question waits for the words said now.
    answer(t, token)  those words; True when they answered it (they are not a prompt then).
    """

    def __init__(self, run: Callable[[str, Any], Any], *, busy: Callable[[], bool] | None = None,
                 is_correction: Callable[[str], bool] | None = None, complete: Callable[[str], float] | None = None,
                 on_cut: Callable[[str], Any] | None = None, muted: Callable[[], bool] | None = None,
                 on_discard: Callable[[], Any] | None = None, on_end: Callable[[], Any] | None = None,
                 asked: Callable[[], bool] | None = None, answer: Callable[[str, Any], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic, tick_s: float = 0.05) -> None:
        self.run = run
        self.busy = busy or _busy
        self.is_correction = is_correction or correction
        self.end = Endpointer(complete)
        self.on_cut = on_cut
        self.muted = muted or (lambda: False)
        self.on_discard = on_discard
        self.on_end = on_end
        self.asked, self.answer = asked, answer
        self.clock = clock
        self.tick_s = tick_s
        self._lock = threading.Lock()
        self._q: "queue.Queue[tuple[str, Any] | None]" = queue.Queue()
        self.listening = False
        self.mode = ""  # hold | tap
        self.cuts = 0  # prompts cut in this listen
        self.heard_at = 0.0
        self.began_at = 0.0  # when the newest finished prompt began
        self.sent: list[str] = []  # every prompt handed over, in order (for tests and the log)
        self._echo = False
        self._worker = threading.Thread(target=self._work, daemon=True, name="spacedive-prompts")
        self._worker.start()
        self._ticker: threading.Thread | None = None

    # -- listening

    def start(self, mode: str = "hold") -> None:
        with self._lock:
            self.listening, self.mode, self.cuts, self._echo = True, mode, 0, False
            self.heard_at = self.clock()
            self.end.reset()
        self._spin()

    def _spin(self) -> None:
        if self._ticker is None or not self._ticker.is_alive():
            self._ticker = threading.Thread(target=self._tick_loop, daemon=True, name="spacedive-endpoint")
            self._ticker.start()

    def latch(self) -> None:
        """The press was a tap: listening goes on after key up until the speaker is done."""
        with self._lock:
            self.mode = "tap"
            self.heard_at = max(self.heard_at, self.clock())

    def words(self, full: str) -> None:
        """The engine's live text since the last cut."""
        discard = False
        with self._lock:
            if not self.listening:
                return
            if self.muted():
                self._echo = True  # our own reply through the speakers
                self.end.reset()
                return
            if self._echo:  # it stopped speaking: what the engine holds so far is the echo, start over
                self._echo, discard = False, True
                self.end.reset()
            else:
                now = self.clock()
                self.end.words(full, now)
                if self.end.text:
                    self.heard_at = now
        if discard and self.on_discard is not None:
            try:
                self.on_discard()
            except Exception:  # noqa: BLE001
                pass

    def level(self, level: float) -> None:
        with self._lock:
            if self.listening and not self.muted():
                now = self.clock()
                self.end.level(level, now)
                if level >= SPEECH_LEVEL and self.end.text:
                    self.heard_at = now

    def idle_s(self) -> float:
        if self.cuts == 0:
            return IDLE_S
        return FOLLOW_S if conversation_on() else 0.0

    def tick(self) -> str | None:
        """Called often: cuts a finished prompt (returned), or ends a quiet tap listen."""
        cut, ended = None, False
        with self._lock:
            if not self.listening:
                return None
            now = self.clock()
            if self.mode == "tap" and (self.muted() or (self.cuts and self.busy())):
                self.heard_at = now  # the follow-up window starts after the task and its reply
            if self.end.done(now):
                cut, self.began_at = self.end.text, self.end.began_at
                self.end.reset()
                self.heard_at = now
            elif self.mode == "tap" and not self.end.text and now - self.heard_at >= self.idle_s():
                self.listening, ended = False, True
        if cut:
            if self._hand(cut):
                with self._lock:
                    self.cuts += 1
                    if self.mode == "tap" and not conversation_on():
                        self.listening, ended = False, True
        if ended and self.on_end is not None:
            try:
                self.on_end()
            except Exception as e:  # noqa: BLE001
                print(f"  ! listen end: {e}", flush=True)
        return cut

    def stop(self, *, cancel: bool = False) -> str | None:
        """Listening ends here (key up, a second tap). The words still open go as one more prompt, unless `cancel`
        (the app with an engine lets the engine's own final carry them instead)."""
        with self._lock:
            if not self.listening:
                return None
            self.listening = False
            rest, self.began_at = self.end.text, self.end.began_at
            self.end.reset()
        if rest and not cancel:
            self.submit(rest)
            return rest
        return None

    # -- running prompts

    def _hand(self, text: str) -> bool:
        token = None
        if self.on_cut is not None:
            try:
                token = self.on_cut(text)
            except Exception as e:  # noqa: BLE001
                print(f"  ! cut: {e}", flush=True)
                token = None
            if token is False:
                return False  # the engine is ending: its final has these words
        self.submit(text, token)
        return True

    def submit(self, text: str, token: Any = None) -> None:
        """One prompt: a correction of the running task goes to it now; anything else runs in order."""
        self.sent.append(text)
        print(f"  ⇢ prompt {len(self.sent)}: {text!r}", flush=True)
        if self.asked is not None and self.answer is not None and self.asked():
            # The running task waits for this answer: it must never queue behind that task.
            threading.Thread(target=self._answered, args=(text, token), daemon=True, name="spacedive-answer").start()
            return
        self._enqueue(text, token)

    def _answered(self, text: str, token: Any) -> None:
        try:
            if self.answer(text, token):
                return
        except Exception as e:  # noqa: BLE001
            print(f"  ! answer: {e}", flush=True)
        self._enqueue(text, token)

    def _enqueue(self, text: str, token: Any) -> None:
        if self.busy() and self.is_correction(text):
            threading.Thread(target=self._safe_run, args=(text, token), daemon=True, name="spacedive-amend").start()
            return
        self._q.put((text, token))

    def _safe_run(self, text: str, token: Any) -> None:
        try:
            self.run(text, token)
        except Exception as e:  # noqa: BLE001
            print(f"  ! prompt failed: {e}", flush=True)

    def _work(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                while self.busy():  # the task before it finishes first
                    time.sleep(self.tick_s)
                self._safe_run(*item)
            finally:
                self._q.task_done()

    def _tick_loop(self) -> None:
        while self.listening:
            self.tick()
            time.sleep(self.tick_s)

    def drain(self, timeout: float = 5.0) -> bool:
        """Tests: wait until every queued prompt has run."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self._q.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return False

    def clear(self) -> None:
        """A stop: prompts still waiting are dropped."""
        while True:
            try:
                self._q.get_nowait()
                self._q.task_done()
            except queue.Empty:
                return


def _busy() -> bool:
    from spacedive import amend, control

    return control.task_active() or amend.running() is not None


def correction(text: str) -> bool:
    """Changes the running task rather than being a new one: stop, wait, "no, not that", "also …", "instead",
    "send it to Mia"."""
    from spacedive import amend

    t = text or ""
    return (amend.is_stop(t) or amend.is_pause(t) or amend.is_hand_back(t) or amend.kind(t) != "change"
            or bool(amend.FOLLOW_UP.search(t)))
