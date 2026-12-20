"""Live mode: after the user says "no" to a step (or stops it, or talks over it), the calls already queued behind it
do not run; each is answered "skipped". Calls the model sends after the answer run as usual (spacedive/live/session.py)."""
from __future__ import annotations

import asyncio
from typing import Any

from spacedive.live.session import SKIPPED_AFTER_NO, LiveSession


class Adapter:
    max_fps = 1.0

    def tool_results(self, results):  # noqa: ANN001, ANN201
        return [{"results": [(c.get("id"), r) for c, r in results]}]


class Box:
    """Answers per tool name; records what ran."""

    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers, self.ran = answers, []
        self.cancel = None

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.ran.append(name)
        return self.answers.get(name, {"ok": True})


def _session(box: Box) -> LiveSession:
    return LiveSession(Adapter(), "k", box, echo_gate=False)


async def _drive(s: LiveSession, batches: list[list[dict[str, Any]]], between=None) -> None:
    s._queue = asyncio.Queue()
    worker = asyncio.create_task(s._tools())
    for i, batch in enumerate(batches):
        for c in batch:
            s._queued_at[id(c)] = s.refusals  # as _recv does when a tool_calls message arrives
            s._queue.put_nowait(c)
        while s._queue.qsize() or s._running:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        if between:
            between(i)
    worker.cancel()


def _calls(*names: str, start: int = 0) -> list[dict[str, Any]]:
    return [{"id": f"c{start + i}", "name": n, "args": {}} for i, n in enumerate(names)]


def _results(s: LiveSession) -> dict[str, dict[str, Any]]:
    return {r["call"]["name"]: r["result"] for r in s.results}


def test_a_no_skips_what_was_queued_behind_it():
    box = Box({"key": {"ok": False, "declined": True, "message": "the user said no"}})
    s = _session(box)
    asyncio.run(_drive(s, [_calls("key", "type_text", "click")]))
    assert box.ran == ["key"]
    got = _results(s)
    assert got["type_text"]["skipped"] and got["click"]["skipped"]
    assert got["click"]["message"] == SKIPPED_AFTER_NO


def test_calls_sent_after_the_no_run():
    box = Box({"key": {"ok": False, "declined": True}})
    s = _session(box)
    asyncio.run(_drive(s, [_calls("key", "click"), _calls("scroll", start=5)]))
    assert box.ran == ["key", "scroll"]


def test_a_stopped_step_also_clears_the_queue():
    box = Box({"type_text": {"ok": False, "stopped": True}})
    s = _session(box)
    asyncio.run(_drive(s, [_calls("type_text", "key")]))
    assert box.ran == ["type_text"]


def test_a_yes_keeps_the_queue():
    box = Box({})
    s = _session(box)
    asyncio.run(_drive(s, [_calls("key", "type_text", "click")]))
    assert box.ran == ["key", "type_text", "click"]


def test_drop_queued_from_outside_skips_waiting_calls():
    box = Box({})
    s = _session(box)
    calls = _calls("click", "key")

    async def go() -> None:
        s._queue = asyncio.Queue()
        for c in calls:
            s._queued_at[id(c)] = s.refusals
            s._queue.put_nowait(c)
        s.drop_queued()  # the stop key or a spoken "cancel" before the worker took them
        worker = asyncio.create_task(s._tools())
        while s._queue.qsize():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        worker.cancel()

    asyncio.run(go())
    assert box.ran == []
    assert all(r["result"].get("skipped") for r in s.results)


def test_the_app_stop_drops_waiting_calls(monkeypatch):
    from spacedive import control

    box = Box({})
    s = _session(box)
    control.CANCEL.set()
    try:
        asyncio.run(_drive(s, [_calls("click", "key")]))
    finally:
        control.CANCEL.clear()
    assert box.ran == []
    assert s.refusals == 1  # counted once per press, not once per call
