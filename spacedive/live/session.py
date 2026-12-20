"""The live loop over one websocket: mic + frames up, speech + tool calls down.

Tasks while connected:
- audio: mic chunks → realtimeInput. Echo gate (default on; SPACEDIVE_LIVE_ECHO=off with headphones): while the
  reply plays, the mic sends silence unless the user talks loudly over it (spacedive.voice.bargein.LoudRun), which stops
  playback at once (barge-in), stops a tool that is still typing or dragging, and lets the voice through.
- frames: what the front app shows, sent only when the picture changed visibly (a small grey thumbnail, so a blinking
  caret or a ticking clock sends nothing), and right after every action. Full rate (≤ 1 fps) only around speech
  (~1 s) and tool calls (~4 s); otherwise one frame every 3 s. Never two frames closer than the provider allows.
- receive: audio → player as it streams; `interrupted` (server heard the user) → player.clear(); tool calls → queue.
The tool queue and its worker live for the whole run, across reconnects: one worker runs calls in order (thread, so
the approval broker can block) and answers each by id. A result that finishes while the socket is down is sent once
the next session is set up. A "no" to a step, a stop, or the user talking over a running step drops every call that
was already waiting behind it (planned before the answer): each gets "skipped" and nothing runs; calls the model sends
after that run as usual. Each call id runs once (spacedive/act/once.py): a call the server delivers again runs nothing;
it gets the first real answer (waiting up to 10 s while that call still runs), never an "ok" without a result.
Reconnects: on goAway at once; on a dropped socket with backoff 0.5 / 1 / 2 s, at most 6 tries in a row, both only
with a resumption handle (Gemini). Without one, the close is recorded ("connection closed (code)") and the run ends.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Callable

import numpy as np

from spacedive.live.tools import SYSTEM_PROMPT, ToolBox


def _default_connect(url: str, headers: dict[str, str]):  # noqa: ANN202
    from websockets.asyncio.client import connect

    return connect(url, additional_headers=headers, max_size=None, ping_interval=20, open_timeout=15)


class LiveSession:
    def __init__(self, adapter: Any, key: str, toolbox: ToolBox, *, audio: Any = None, frames: Any = None,
                 player: Any = None, system: str = SYSTEM_PROMPT, fps: float | None = None, text: str | None = None,
                 timeout: float | None = None, stop_when: Callable[["LiveSession"], bool] | None = None,
                 connect: Callable[..., Any] | None = None, on_event: Callable[[dict[str, Any]], None] | None = None,
                 echo_gate: bool | None = None, tools: list[dict[str, Any]] | None = None, watcher: Any = None) -> None:
        from spacedive.live.media import NullPlayer
        from spacedive.live.tools import DECLARATIONS

        self.adapter, self.key, self.toolbox = adapter, key, toolbox
        self.audio, self.frames, self.player = audio, frames, player or NullPlayer()
        if frames is not None and getattr(toolbox, "mark", None) is None:
            from spacedive.live.media import look

            toolbox.mark = lambda: look(frames.grab())  # did a click change the picture? (thumbnail, not bytes)
        self.system, self.text, self.timeout, self.stop_when = system, text, timeout, stop_when
        want = fps if fps is not None else float(os.environ.get("SPACEDIVE_LIVE_FPS", "1"))
        self.fps = max(0.1, min(want, adapter.max_fps))
        self.connect = connect or _default_connect
        self.on_event = on_event or (lambda ev: None)
        self.echo_gate = (os.environ.get("SPACEDIVE_LIVE_ECHO", "gate") != "off") if echo_gate is None else echo_gate
        self.tools = tools if tools is not None else DECLARATIONS
        self.resume_handle: str | None = None
        self.calls: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.turns = 0
        self.errors: list[str] = []
        self.frames_sent = 0
        self.t: dict[str, float] = {}
        self._stop = asyncio.Event()
        self._frame_now = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._cancelled: set[str] = set()
        self._interrupted_calls: set[str] = set()  # stopped by the user talking over them
        self.refusals = 0  # bumped by a "no", a stop or a talk-over: calls queued before it do not run
        self._queued_at: dict[int, int] = {}  # id(call) → self.refusals when the call was queued
        self._stop_seen = False  # the app's Stop was already counted
        from spacedive.act.once import Ledger

        self.ran = Ledger()  # tool call ids already run, kept across reconnects
        self.repeats: list[str] = []  # call ids that came again and were not run again
        self._go_away = False
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._ws: Any = None          # the socket results go to; None between connections
        self._conn = 0                # connection number (1, 2, …)
        self._outbox: list[tuple[dict[str, Any], dict[str, Any]]] = []  # results finished while offline
        self._answered: dict[str, int] = {}  # call id → connection it was answered on
        self._running: str | None = None  # call id the worker runs now
        self._text_sent = False       # the --text request goes out once per run, not once per connection
        self._busy_until = 0.0        # full frame rate until then (speech, tool calls)
        self.closed: str = ""          # how the last socket ended
        self.repeat_wait_s = 10.0      # a call sent again waits this long for the first run's real answer
        self.blank_s = 3.0             # no picture this long → one frame_error (Screen Recording, no window)
        self.idle_period_s = 3.0       # one frame per this many seconds when nothing happens
        self.backoff = asyncio.sleep   # waits between reconnects (tests pass a fake)
        self.watcher = watcher  # spacedive/see/watch.py: a dialog, window or page load sends a fresh frame at once
        self.watch_frames = 0
        self.result_frames = 0          # answers that carried the screen right after their step
        self.result_settle_s = 0.3      # the app redraws this long after a step before the picture is taken
        self._result_frame: Any = None  # the last frame sent inside an answer: the frame loop counts it as sent

    # ---------- metrics

    def mark(self, name: str, when: float | None = None) -> None:
        self.t.setdefault(name, when if when is not None else time.perf_counter())

    def metrics(self) -> dict[str, Any]:
        t = self.t
        base = t.get("input_end")
        rel = {k: round(v - base, 3) for k, v in t.items() if base is not None and k in ("first_tool", "first_audio")}
        return {"connect_s": round(t["ready"] - t["start"], 3) if "ready" in t and "start" in t else None,
                "after_input_end_s": rel, "tool_calls": [c["name"] for c in self.calls], "turns": self.turns,
                "frames_sent": self.frames_sent, "audio_bytes": len(getattr(self.player, "received", b"")),
                "errors": self.errors}

    def stop(self) -> None:
        self._stop.set()

    # ---------- plumbing

    async def _send(self, ws: Any, msgs: list[dict[str, Any]]) -> None:
        async with self._send_lock:
            for m in msgs:
                await ws.send(json.dumps(m))

    async def run(self) -> dict[str, Any]:
        self.mark("start")
        self._queue = asyncio.Queue()
        worker = asyncio.create_task(self._tools())
        tries = 0  # reconnects in a row after a drop
        try:
            while not self._stop.is_set():
                self._go_away = False
                self.closed = ""
                began = time.monotonic()
                try:
                    if self.timeout:
                        await asyncio.wait_for(self._connected(), self.timeout)
                    else:
                        await self._connected()
                except asyncio.TimeoutError:
                    self.errors.append("timeout")
                    break
                except Exception as e:  # noqa: BLE001  (connect refused, socket dropped during setup …)
                    if not (self.resume_handle and self._conn):
                        self.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
                        break
                    self.closed = self.closed or f"{type(e).__name__}: {str(e)[:120]}"
                if self._stop.is_set():
                    break
                if not self.resume_handle:
                    self.errors.append(self.closed or "connection closed")
                    break
                if self._go_away:
                    tries = 0
                    continue  # the server asked us to move: reconnect at once
                if time.monotonic() - began > 20:
                    tries = 0  # it ran well for a while: a fresh drop gets fresh tries
                tries += 1
                if tries > 6:
                    self.errors.append(f"{self.closed or 'connection closed'}; gave up after 6 reconnects")
                    break
                self.on_event({"type": "reconnecting", "message": self.closed, "try": tries})
                await self.backoff(min(2.0, 0.5 * 2 ** (tries - 1)))
        finally:
            self.toolbox_cancel()
            worker.cancel()
            try:
                await worker
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            try:
                self.player.close()
            except Exception:  # noqa: BLE001
                pass
        return self.metrics()

    async def _connected(self) -> None:
        a = self.adapter
        async with self.connect(a.url(), a.headers(self.key)) as ws:
            await self._send(ws, a.setup(self.system, self.tools, self.resume_handle))
            ready = False
            while not ready:
                evs = a.parse(await asyncio.wait_for(ws.recv(), 20))
                for ev in evs:
                    if ev["type"] == "error":
                        raise RuntimeError(ev["message"])
                ready = any(ev["type"] == "ready" for ev in evs)
            self.mark("ready")
            self._conn += 1
            self._ws = ws
            await self._flush()  # results that finished while the socket was down
            tasks = [asyncio.create_task(self._recv(ws)), asyncio.create_task(self._frames(ws))]
            if self.audio is not None and "audio_done" not in self.t:
                tasks.append(asyncio.create_task(self._audio(ws)))
            if self.watcher is not None:
                tasks.append(asyncio.create_task(self._watch()))
            stopper = asyncio.create_task(self._stop.wait())
            for name, task in zip(("receive", "frames", "audio", "watch"), tasks):
                task.add_done_callback(lambda t, n=name: self._task_ended(n, t))
            try:
                await asyncio.wait([tasks[0], stopper], return_when=asyncio.FIRST_COMPLETED)
            finally:
                self._ws = None
                for task in tasks + [stopper]:
                    task.cancel()
                for task in tasks:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001
                        pass
            code = getattr(ws, "close_code", None)
            reason = getattr(ws, "close_reason", "") or ""
            if code is not None:
                self.closed = f"connection closed ({code}{': ' + reason[:80] if reason else ''})"
            elif tasks[0].done() and not tasks[0].cancelled() and tasks[0].exception() is not None:
                e = tasks[0].exception()
                self.closed = f"{type(e).__name__}: {str(e)[:120]}"
            else:
                self.closed = "connection closed"

    # ---------- results: one answer per call and connection, kept while offline

    async def _deliver(self, call: dict[str, Any], result: dict[str, Any], frame: Any = None) -> None:
        """`frame`: the screen right after this call ran (media.Frame); it goes inside the answer, or is dropped
        when the answer has to wait for a new connection (it would be old by then)."""
        cid = str(call.get("id") or "")
        ws = self._ws
        if ws is None:
            self._outbox.append((call, result))
            return
        if cid and self._answered.get(cid) == self._conn:
            return
        conn = self._conn
        if cid:
            self._answered[cid] = conn  # taken before the await: a repeat's answer racing this one stays out
        try:
            if frame is not None:
                await self._send(ws, self.adapter.tool_results([(call, result)], frame=frame.jpeg))
                self.result_frames += 1
                self._result_frame = frame
            else:
                await self._send(ws, self.adapter.tool_results([(call, result)]))
        except Exception:  # noqa: BLE001  (the socket went away under us: send it on the next one)
            if cid and self._answered.get(cid) == conn:
                del self._answered[cid]
            self._outbox.append((call, result))

    async def _flush(self) -> None:
        waiting, self._outbox = self._outbox, []
        for call, result in waiting:
            await self._deliver(call, result)

    async def _answer_repeat(self, call: dict[str, Any]) -> None:
        """The server sent a call again that already ran or is running: give it the real answer, never a bare ok."""
        cid = str(call.get("id") or "")
        end = time.monotonic() + self.repeat_wait_s
        first = self.ran.answer(cid)
        while first is None and time.monotonic() < end and not self._stop.is_set():
            await asyncio.sleep(0.05)
            first = self.ran.answer(cid)
        if cid in self._cancelled:
            return
        if isinstance(first, dict):
            await self._deliver(call, {**first, "repeat": True})
        else:
            # Not answered on this connection: say so, and the real result follows when the call ends.
            ws = self._ws
            if ws is not None:
                try:
                    await self._send(ws, self.adapter.tool_results([(call, {"ok": False, "error": "still running"})]))
                except Exception:  # noqa: BLE001
                    pass

    def _task_ended(self, name: str, task: "asyncio.Task[Any]") -> None:
        """A frames, audio or watch task that fails stops the session with its error (receive ends a connection)."""
        if task.cancelled() or name == "receive":
            return
        e = task.exception()
        if e is not None and not type(e).__name__.startswith("ConnectionClosed"):  # a drop: receive reconnects
            self.errors.append(f"{name}: {type(e).__name__}: {str(e)[:160]}")
            self.stop()

    def toolbox_cancel(self) -> None:
        stop = getattr(self.toolbox, "cancel", None)
        if stop is not None:
            stop.set()

    def busy(self, secs: float) -> None:
        """Full frame rate for the next `secs` (speech, a tool call)."""
        self._busy_until = max(self._busy_until, time.monotonic() + secs)

    # ---------- tasks

    async def _audio(self, ws: Any) -> None:
        from spacedive.voice.bargein import LoudRun

        loud = LoudRun()
        async for chunk in self.audio.chunks():
            if self._stop.is_set():
                return
            self.mark("audio_first")
            if self.echo_gate and self.player.playing():
                frame = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                if loud.feed(frame):
                    self.player.clear()
                    self._barge_in()
                    self.on_event({"type": "barge_in"})
                else:
                    chunk = b"\x00" * len(chunk)
            else:
                loud.run = 0
            if _voiced(chunk):
                self.busy(1.0)
            await self._send(ws, self.adapter.audio(chunk))
        done_at = getattr(self.audio, "done_at", None)
        self.mark("input_end", done_at)
        self.mark("audio_done")
        await self._send(ws, self.adapter.end_audio())

    async def _watch(self) -> None:
        """Between frames: a MAJOR screen change (dialog, window, app, menu, page loaded) grabs a frame now."""
        from spacedive.see.watch import MAJOR

        after = self.watcher.clock()
        while not self._stop.is_set():
            ev = await asyncio.to_thread(self.watcher.wait_change, after, 0.5, MAJOR)
            if ev is not None:
                after = ev.t
                self.watch_frames += 1
                self.on_event({"type": "screen_change", "message": ev.describe()})
                self._frame_now.set()

    async def _frames(self, ws: Any) -> None:
        from spacedive.live.media import looks_changed

        last: Any = None
        last_sent = 0.0
        blank_since: float | None = None
        blank_told = False
        min_gap = 1.0 / max(0.1, float(getattr(self.adapter, "max_fps", 1.0)))
        forced = True
        while not self._stop.is_set():
            if self._result_frame is not None:  # an answer just carried this picture: it counts as sent
                last, last_sent, self._result_frame = self._result_frame, time.monotonic(), None
            if self.frames is not None:
                wait = min_gap - (time.monotonic() - last_sent)
                if last_sent and wait > 0:
                    await asyncio.sleep(wait)  # a wake right after a frame: never above the provider's rate
                try:
                    f = await asyncio.to_thread(self.frames.grab)
                except Exception as e:  # noqa: BLE001
                    f = None
                    self.on_event({"type": "frame_error", "message": str(e)[:200]})
                if f is None:
                    blank_since = blank_since or time.monotonic()
                    if getattr(self.frames, "held", False) is True:
                        # A password field cannot be hidden: nothing is sent, and the old picture is not sent again.
                        last = None
                        if not blank_told:
                            blank_told = True
                            self.on_event({"type": "frame_error", "message": _HELD})
                    elif not blank_told and time.monotonic() - blank_since >= self.blank_s:
                        blank_told = True
                        self.on_event({"type": "frame_error", "message": _NO_PICTURE})
                else:
                    blank_since, blank_told = None, False
                    # Every grab: a window that moved (same picture, new place) gets clicks at its new place.
                    self.toolbox.geometry = f.geometry
                    if last is not None and f.geometry != last.geometry:
                        forced = True  # moved or resized: worth a fresh frame if anything at all differs
                    if last is None or looks_changed(last, f, strict=forced):
                        await self._send(ws, self.adapter.frame(f.jpeg))
                        self.frames_sent += 1
                        last, last_sent = f, time.monotonic()
            if self.text and not self._text_sent:
                self._text_sent = True
                self.busy(4.0)
                await self._send(ws, self.adapter.text(self.text))
                self.mark("input_end")
            self._frame_now.clear()
            period = 1.0 / self.fps if time.monotonic() < self._busy_until else max(self.idle_period_s, 1.0 / self.fps)
            try:
                await asyncio.wait_for(self._frame_now.wait(), period)
                forced = True
                await asyncio.sleep(0.25)  # let the app redraw after an action before grabbing
            except asyncio.TimeoutError:
                forced = False

    def _barge_in(self) -> None:
        """The user talked over the reply: a tool still typing or dragging stops where it is, and the calls queued
        behind it do not run (they were planned before the user spoke)."""
        if self._running:
            self._interrupted_calls.add(self._running)
            self.toolbox_cancel()
            self.refusals += 1

    def _stop_key_check(self) -> None:
        """The app's Stop (Stop button, Esc twice: spacedive/control.CANCEL) was pressed since the last call: what waits
        in the queue was planned before it and does not run. Counted once per press."""
        try:
            from spacedive import control

            on = control.CANCEL.is_set()
        except Exception:  # noqa: BLE001
            return
        if on and not self._stop_seen:
            self.drop_queued()
        self._stop_seen = on

    def drop_queued(self) -> None:
        """A "no" or a stop from outside the tool worker (the stop key, a spoken "cancel"): every call waiting now
        is answered "skipped" and does not run."""
        self.refusals += 1

    async def _recv(self, ws: Any) -> None:
        queue = self._queue
        assert queue is not None
        async for raw in ws:
            for ev in self.adapter.parse(raw):
                kind = ev["type"]
                if kind == "audio":
                    self.mark("first_audio")
                    self.player.feed(ev["pcm"], ev["rate"])
                elif kind == "interrupted":
                    self.player.clear()
                elif kind == "heard":
                    self.busy(1.0)
                elif kind == "tool_calls":
                    self.mark("first_tool")
                    self.busy(4.0)
                    for c in ev["calls"]:
                        self.calls.append(c)
                        cid = str(c.get("id") or "")
                        if cid and self.ran.seen(cid):
                            # Sent again (a resumed session) while it ran or after: answer it, never run it twice.
                            self.repeats.append(cid)
                            self.on_event({"type": "tool_repeat", "call": c})
                            asyncio.create_task(self._answer_repeat(c))
                        else:
                            self._queued_at[id(c)] = self.refusals
                            queue.put_nowait(c)
                elif kind == "tool_cancel":
                    self._cancelled.update(str(i) for i in ev["ids"])
                    if self._running and self._running in self._cancelled:
                        self.toolbox_cancel()
                elif kind == "turn_complete":
                    self.turns += 1
                elif kind == "go_away":
                    self._go_away = True
                elif kind == "resume_handle":
                    self.resume_handle = ev["handle"]
                elif kind == "error":
                    self.errors.append(ev["message"])
                elif kind == "send":
                    await self._send(ws, ev["msgs"])
                self.on_event(ev)
                if self.stop_when and self.stop_when(self):
                    self.stop()
            if self._stop.is_set():
                return

    async def _tools(self) -> None:
        queue = self._queue
        assert queue is not None
        while True:
            call = await queue.get()
            cid = str(call.get("id") or "")
            if cid and not self.ran.take(cid):
                # Twice in one message: it already ran (the worker runs in order), so its answer exists.
                self.repeats.append(cid)
                self.on_event({"type": "tool_repeat", "call": call})
                await self._answer_repeat(call)
                continue
            self._stop_key_check()
            behind_no = self._queued_at.pop(id(call), self.refusals) != self.refusals
            if cid in self._cancelled:
                result: dict[str, Any] = {"ok": False, "cancelled": True}
            elif behind_no:
                result = {"ok": False, "skipped": True, "message": SKIPPED_AFTER_NO}
            else:
                stop = getattr(self.toolbox, "cancel", None)
                if stop is not None:
                    stop.clear()
                self._running = cid or None
                try:
                    result = await asyncio.to_thread(self.toolbox.run, call["name"], call["args"])
                finally:
                    self._running = None
                if cid and cid in self._interrupted_calls and cid not in self._cancelled:
                    result = {**result, "ok": False, "stopped": True,
                              "message": "the user talked over it, so it stopped part way"}
                if not behind_no and _refused(result) and not self._interrupted_calls.intersection({cid} - {""}):
                    self.refusals += 1  # the user said no or stopped: what was planned with this step is dropped
            if cid:
                self.ran.keep(cid, result)
            self.results.append({"call": call, "result": result})
            self.on_event({"type": "tool_result", "call": call, "result": result})
            shot = None
            if cid not in self._cancelled:
                if not behind_no and not result.get("cancelled") and not _refused(result):
                    shot = await self._after_frame()
                await self._deliver(call, result, shot)
            self.busy(4.0)
            if shot is None:
                self._frame_now.set()
            if self.stop_when and self.stop_when(self):
                self.stop()


    async def _after_frame(self) -> Any:
        """The screen right after a step ran, for its answer. None without frames, while a password field cannot be
        hidden (the grab gives nothing then), on a failed grab, or with SPACEDIVE_LIVE_RESULT_FRAME=off."""
        if self.frames is None or self._ws is None:
            return None
        if os.environ.get("SPACEDIVE_LIVE_RESULT_FRAME", "on").strip().lower() in ("0", "off", "false", "no"):
            return None
        if self.result_settle_s > 0:
            await asyncio.sleep(self.result_settle_s)  # let the app redraw what the step changed
        try:
            f = await asyncio.to_thread(self.frames.grab)
        except Exception:  # noqa: BLE001  (the frame loop reports grab errors; the answer goes out without one)
            return None
        if f is None or not getattr(f, "jpeg", None):
            return None
        geometry = getattr(f, "geometry", None)
        if geometry is not None:
            self.toolbox.geometry = geometry  # the next click's coordinates belong to this picture
        return f


SKIPPED_AFTER_NO = "not run: the user said no to (or stopped) an earlier step, so the steps planned with it were dropped"


def _refused(result: dict[str, Any]) -> bool:
    """The step did not go ahead because of the user: a "no" to its question, or a stop while it ran."""
    return bool(result.get("declined") or result.get("stopped") or result.get("paused"))


_NO_PICTURE = ("no picture of the front window for 3 s: Screen Recording is off for the app running Spacedive, "
               "or no window is in front")
_HELD = "No picture is sent while a password field on screen cannot be hidden."


def _voiced(chunk: bytes, level: float = 600.0) -> bool:
    """A mic chunk with speech in it (RMS of 16-bit PCM above `level`)."""
    if not chunk:
        return False
    a = np.frombuffer(chunk[: len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float32)
    return bool(a.size) and float(np.sqrt(np.mean(a * a))) > level
