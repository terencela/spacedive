"""The live loop over one websocket: mic + frames up, speech + tool calls down.

Tasks while connected:
- audio: mic chunks → realtimeInput. Echo gate (default on; SPACEDIVE_LIVE_ECHO=off with headphones): while the
  reply plays, the mic sends silence unless the user talks loudly over it (spacedive.voice.bargein.LoudRun), which stops
  playback at once (barge-in) and lets the voice through.
- frames: the front window at ≤ 1 fps, sent only when the picture changed, and right after every action.
- receive: audio → player as it streams; `interrupted` (server heard the user) → player.clear(); tool calls → queue.
- tools: one worker runs calls in order (thread, so the approval broker can block), answers each by id.
On goAway the session reconnects with the last resumption handle (Gemini), up to 5 times.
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
        self._go_away = False
        self.watcher = watcher  # spacedive/see/watch.py: a dialog, window or page load sends a fresh frame at once
        self.watch_frames = 0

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
        attempts = 0
        while not self._stop.is_set() and attempts < 6:
            attempts += 1
            self._go_away = False
            try:
                await asyncio.wait_for(self._connected(), self.timeout) if self.timeout else await self._connected()
            except asyncio.TimeoutError:
                self.errors.append("timeout")
                break
            except Exception as e:  # noqa: BLE001
                self.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
                break
            if not (self._go_away and self.resume_handle):
                break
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
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            tasks = [asyncio.create_task(self._recv(ws, queue)), asyncio.create_task(self._tools(ws, queue)),
                     asyncio.create_task(self._frames(ws))]
            if self.audio is not None and "audio_done" not in self.t:
                tasks.append(asyncio.create_task(self._audio(ws)))
            if self.watcher is not None:
                tasks.append(asyncio.create_task(self._watch()))
            stopper = asyncio.create_task(self._stop.wait())
            done, _ = await asyncio.wait([tasks[0], stopper], return_when=asyncio.FIRST_COMPLETED)
            for task in tasks + [stopper]:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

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
                    self.on_event({"type": "barge_in"})
                else:
                    chunk = b"\x00" * len(chunk)
            else:
                loud.run = 0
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
        last = ""
        text_sent = False
        while not self._stop.is_set():
            if self.frames is not None:
                try:
                    f = await asyncio.to_thread(self.frames.grab)
                except Exception as e:  # noqa: BLE001
                    f = None
                    self.on_event({"type": "frame_error", "message": str(e)[:200]})
                if f is not None and f.digest != last:
                    self.toolbox.geometry = f.geometry
                    await self._send(ws, self.adapter.frame(f.jpeg))
                    self.frames_sent += 1
                    last = f.digest
            if self.text and not text_sent:
                text_sent = True
                await self._send(ws, self.adapter.text(self.text))
                self.mark("input_end")
            self._frame_now.clear()
            try:
                await asyncio.wait_for(self._frame_now.wait(), 1.0 / self.fps)
                await asyncio.sleep(0.25)  # let the app redraw after an action before grabbing
            except asyncio.TimeoutError:
                pass

    async def _recv(self, ws: Any, queue: asyncio.Queue) -> None:
        async for raw in ws:
            for ev in self.adapter.parse(raw):
                kind = ev["type"]
                if kind == "audio":
                    self.mark("first_audio")
                    self.player.feed(ev["pcm"], ev["rate"])
                elif kind == "interrupted":
                    self.player.clear()
                elif kind == "tool_calls":
                    self.mark("first_tool")
                    for c in ev["calls"]:
                        self.calls.append(c)
                        queue.put_nowait(c)
                elif kind == "tool_cancel":
                    self._cancelled.update(ev["ids"])
                elif kind == "turn_complete":
                    self.turns += 1
                elif kind == "go_away":
                    self._go_away = True
                elif kind == "resume_handle":
                    self.resume_handle = ev["handle"]
                elif kind == "error":
                    self.errors.append(ev["message"])
                self.on_event(ev)
                if self.stop_when and self.stop_when(self):
                    self.stop()
            if self._stop.is_set():
                return

    async def _tools(self, ws: Any, queue: asyncio.Queue) -> None:
        while True:
            call = await queue.get()
            if call["id"] in self._cancelled:
                result = {"ok": False, "cancelled": True}
            else:
                result = await asyncio.to_thread(self.toolbox.run, call["name"], call["args"])
            self.results.append({"call": call, "result": result})
            self.on_event({"type": "tool_result", "call": call, "result": result})
            if call["id"] not in self._cancelled:
                await self._send(ws, self.adapter.tool_results([(call, result)]))
            self._frame_now.set()
            if self.stop_when and self.stop_when(self):
                self.stop()
