"""Each action runs once: a retry, a reconnect or a repeated message never repeats a click or a keystroke
(spacedive/act/once.py, spacedive/live/session.py, spacedive/act/agent.py)."""
from __future__ import annotations

import asyncio
import json

from spacedive.act.once import Ledger, new_id
from spacedive.live import protocol
from spacedive.live.session import LiveSession
from spacedive.live.tools import ToolBox

from test_live import FakeHands, _connect, _serve


def test_ledger_takes_each_id_once_and_keeps_the_first_answer():
    led = Ledger(capacity=3)
    assert led.take("a") and not led.take("a") and led.repeats == 1
    led.keep("a", {"ok": True})
    assert led.answer("a") == {"ok": True}
    for x in "bcd":
        led.take(x)
    assert led.take("a")  # bounded: the oldest id was forgotten
    led.release("d")
    assert led.take("d")
    assert new_id() != new_id()


def test_a_tool_call_sent_again_after_a_resume_runs_once():
    """The server resumes the session and delivers the same click (same call id) again, then twice in one message.
    The click runs once; each repeat gets the first answer back, marked as a repeat."""
    setups: list[dict] = []
    answers: list[dict] = []
    click = {"id": "c1", "name": "click", "args": {"element": "e1", "label": "Today"}}

    async def handler(ws):  # noqa: ANN001
        setups.append(json.loads(await ws.recv())["setup"])
        await ws.send(json.dumps({"setupComplete": {}}))
        if len(setups) == 1:
            await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": "h-1", "resumable": True}}))
            await ws.send(json.dumps({"toolCall": {"functionCalls": [click]}}))
            answers.append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"goAway": {"timeLeft": "1s"}}))
            await ws.close()
            return
        await ws.send(json.dumps({"toolCall": {"functionCalls": [click, click]}}))
        for _ in range(2):
            answers.append(json.loads(await ws.recv()))
        await asyncio.sleep(0.2)

    hands = FakeHands()

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(hands), connect=_connect(url), timeout=10,
                        stop_when=lambda s: len(s.repeats) >= 2)
        await s.run()
        server.close()
        return s

    s = asyncio.run(main())
    assert hands.calls.count(("click_element", "e1")) == 1
    assert s.repeats == ["c1", "c1"]
    replies = [a["toolResponse"]["functionResponses"][0] for a in answers]
    assert all(r["id"] == "c1" for r in replies)
    assert replies[0]["response"].get("repeat") is None and replies[1]["response"]["repeat"] is True


def test_calls_without_an_id_still_run_each_time():
    hands = FakeHands()
    tb = ToolBox(hands)
    tb.run("key", {"combo": "down"})
    tb.run("key", {"combo": "down"})
    assert hands.calls.count(("key", "down")) == 2  # two presses meant: no ids, nothing to merge


def test_the_desktop_loop_never_acts_twice_on_one_decision(monkeypatch):
    """The same decision offered to act again (a retry after the act failed late) sends nothing the second time."""
    from spacedive.act import agent as loop

    a = loop.Agent.__new__(loop.Agent)
    acted = []
    screen = {"fingerprint": "fp", "app": "Notes", "actions": [{"id": "b1", "kind": "click", "label": "New", "node": "n1", "role": "button"}]}
    decision = {"choice": "b1", "operation": "CLICK", "confidence": 0.9, "probabilities": {"b1": 0.9}, "target": 0}
    a.state = {"goal": "new note", "screen": screen, "decision": decision, "history": [], "status": "predicted",
               "decisions": [], "text_calls": [], "started_at": None}
    a.last_decision = {"fingerprint": "fp", "history_len": 0, "decision": decision}

    class Boom(Exception):
        pass

    def fake_rest(*args, **kw):
        acted.append(1)
        raise Boom("read after the click failed")

    monkeypatch.setattr(loop.Agent, "_edit_again", lambda self, action: False, raising=False)
    monkeypatch.setattr(loop.Agent, "_approved", fake_rest)
    for _ in range(2):
        a.state["decision"] = decision  # the cached decision comes back (same screen, nothing recorded)
        try:
            a.command("act", {"fingerprint": "fp"})
        except Boom:
            pass
    assert acted == [1]  # the second offer was a repeat: nothing ran
    assert a.last_decision is None and a.state["status"] == "ready"  # it decides again instead
