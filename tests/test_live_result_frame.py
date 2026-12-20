"""Live mode: the answer to a step carries the screen right after that step, so the model judges the step on the
picture it caused, not on a frame streamed before it (spacedive/live/session.py `_after_frame`, spacedive/live/protocol.py)."""
from __future__ import annotations

import asyncio
import base64
from typing import Any

from spacedive.live import protocol
from spacedive.live.session import LiveSession


class Shot:
    def __init__(self, jpeg: bytes, geometry: Any = "geo-after") -> None:
        self.jpeg, self.geometry = jpeg, geometry


class Frames:
    def __init__(self, shot: Shot | None) -> None:
        self.shot, self.grabs = shot, 0

    def grab(self) -> Shot | None:
        self.grabs += 1
        return self.shot


class Adapter:
    max_fps = 1.0

    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes | None]] = []

    def tool_results(self, results, frame=None):  # noqa: ANN001, ANN201
        for c, _ in results:
            self.sent.append((c["id"], frame))
        return [{"results": len(results)}]


class Box:
    def __init__(self, answers: dict[str, dict[str, Any]] | None = None) -> None:
        self.answers, self.ran, self.cancel, self.geometry = answers or {}, [], None, None
        self.mark = lambda: None

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.ran.append(name)
        return self.answers.get(name, {"ok": True})


class Socket:
    async def send(self, data: str) -> None:
        pass


def _session(box: Box, frames: Frames) -> tuple[LiveSession, Adapter]:
    a = Adapter()
    s = LiveSession(a, "k", box, frames=frames, echo_gate=False)
    s.result_settle_s = 0
    s._ws = Socket()
    s._conn = 1
    return s, a


async def _drive(s: LiveSession, calls: list[dict[str, Any]]) -> None:
    s._queue = asyncio.Queue()
    worker = asyncio.create_task(s._tools())
    for c in calls:
        s._queued_at[id(c)] = s.refusals
        s._queue.put_nowait(c)
    while s._queue.qsize() or s._running:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    worker.cancel()


def _calls(*names: str) -> list[dict[str, Any]]:
    return [{"id": f"c{i}", "name": n, "args": {}} for i, n in enumerate(names)]


def test_a_step_answer_carries_the_screen_after_it():
    box = Box()
    s, a = _session(box, Frames(Shot(b"after-click")))
    asyncio.run(_drive(s, _calls("click")))
    assert a.sent == [("c0", b"after-click")]
    assert s.result_frames == 1
    assert box.geometry == "geo-after"  # the next click is placed on that picture


def test_a_declined_step_and_the_ones_behind_it_get_no_picture():
    box = Box({"key": {"ok": False, "declined": True}})
    s, a = _session(box, Frames(Shot(b"x")))
    asyncio.run(_drive(s, _calls("key", "click")))
    assert a.sent == [("c0", None), ("c1", None)]


def test_no_picture_while_a_password_cannot_be_hidden():
    s, a = _session(Box(), Frames(None))  # the grab gives nothing while a password field is on screen
    asyncio.run(_drive(s, _calls("type_text")))
    assert a.sent == [("c0", None)]


def test_the_picture_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LIVE_RESULT_FRAME", "off")
    frames = Frames(Shot(b"x"))
    s, a = _session(Box(), frames)
    asyncio.run(_drive(s, _calls("click")))
    assert a.sent == [("c0", None)] and frames.grabs == 0


def test_gemini_puts_the_picture_inside_the_function_response():
    msgs = protocol.Gemini("gemini-4-live").tool_results([({"id": "1", "name": "click"}, {"ok": True})], frame=b"jpg")
    entry = msgs[0]["toolResponse"]["functionResponses"][0]
    assert entry["response"] == {"ok": True}
    assert entry["parts"][0]["inlineData"] == {"mimeType": "image/jpeg", "data": base64.b64encode(b"jpg").decode()}
    plain = protocol.Gemini("gemini-4-live").tool_results([({"id": "1", "name": "click"}, {"ok": True})])
    assert "parts" not in plain[0]["toolResponse"]["functionResponses"][0]


def test_openai_adds_the_picture_after_the_answer_and_before_the_next_response():
    o = protocol.OpenAI("gpt-realtime-2.1")
    msgs = o.tool_results([({"id": "a"}, {"ok": True})], frame=b"jpg")
    kinds = [m["type"] if m["type"] != "conversation.item.create" else m["item"]["type"] for m in msgs]
    assert kinds == ["function_call_output", "message", "response.create"]
    assert msgs[1]["item"]["content"][0]["type"] == "input_image"
