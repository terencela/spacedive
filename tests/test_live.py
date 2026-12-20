"""Live mode without the screen, mic, speakers or network: a fake websocket server replays a realtime session."""
from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from spacedive import broker
from spacedive.live import keys, protocol
from spacedive.live.media import FileAudio, FileFrames, NullPlayer
from spacedive.live.session import LiveSession
from spacedive.live.tools import DECLARATIONS, Geometry, ToolBox, key_label, normalize_combo

FIX = Path(__file__).parent / "fixtures" / "live"


class FakeHands:
    def __init__(self, front: str = "Calendar") -> None:
        self.calls: list[tuple] = []
        self.front = front

    def front_app(self) -> str:
        return self.front

    def elements(self) -> list[dict[str, Any]]:
        return [{"id": "e1", "kind": "click", "role": "button", "label": "Today", "cx": 640.0, "cy": 30.0}]

    def element_center(self, eid: str) -> tuple[float, float]:
        if eid != "e1":
            raise ValueError(f"no element {eid}")
        return 640.0, 30.0

    def click_element(self, eid: str) -> None:
        self.calls.append(("click_element", eid))

    def fill_element(self, eid: str, text: str) -> None:
        self.calls.append(("fill_element", eid, text))

    def describe_at(self, x: float, y: float) -> str:
        return "Send" if y > 700 else ""

    def click(self, x, y, button="left", count=1) -> None:  # noqa: ANN001
        self.calls.append(("click", round(x), round(y), button, count))

    def type_text(self, text: str) -> None:
        self.calls.append(("type", text))

    def key(self, combo: str) -> None:
        self.calls.append(("key", combo))

    def drag(self, x1, y1, x2, y2) -> None:  # noqa: ANN001
        self.calls.append(("drag", round(x1), round(y1), round(x2), round(y2)))

    def scroll(self, direction, amount, x, y) -> None:  # noqa: ANN001
        self.calls.append(("scroll", direction, amount))

    def open_app(self, name: str) -> None:
        self.calls.append(("open_app", name))

    def run_script(self, script: str) -> str:
        self.calls.append(("script", script))
        return "ok"


class Bytes:
    """Audio source: fixed chunks, no pacing."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.done_at = None

    async def chunks(self):  # noqa: ANN201
        for c in self._chunks:
            yield c
            await asyncio.sleep(0)


def _pcm(ms: int = 40, amp: int = 0) -> bytes:
    n = 16000 * ms // 1000
    return (np.ones(n, dtype="<i2") * amp).tobytes()


def _risky_broker(answer: bool) -> broker.Broker:
    return broker.use(broker.Broker(broker.AutoApprover(answer), None, policy="risky"))


async def _serve(handler):  # noqa: ANN001, ANN202
    from websockets.asyncio.server import serve

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}"


def _connect(url: str):  # noqa: ANN202
    from websockets.asyncio.client import connect

    return lambda _u, headers: connect(url, additional_headers=headers)


# ---------------------------------------------------------------- the full loop against a fake Gemini server

def test_gemini_session_replay_drag_audio_bargein_and_broker():
    _risky_broker(False)  # risky steps are refused; ordinary drags run by themselves
    seen: dict[str, Any] = {"setup": None, "video": 0, "audio": 0, "responses": [], "headers": None}
    audio_out = base64.b64encode(_pcm(100, 1000)).decode()

    async def handler(ws):  # noqa: ANN001
        seen["headers"] = dict(ws.request.headers)
        seen["setup"] = json.loads(await ws.recv())["setup"]
        await ws.send(json.dumps({"setupComplete": {}}))
        while seen["video"] < 1 or seen["audio"] < 3:
            m = json.loads(await ws.recv())
            ri = m.get("realtimeInput", {})
            seen["video"] += "video" in ri
            seen["audio"] += "audio" in ri
        # Binary frame, like the real server sends.
        await ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [
            {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": audio_out}}]},
            "outputTranscription": {"text": "Moving the crit."}}}).encode())
        await ws.send(json.dumps({"toolCall": {"functionCalls": [
            {"id": "c1", "name": "drag", "args": {"from_x": 346.4, "from_y": 377.6, "to_x": 540, "to_y": 377.6,
                                                   "label": "Crit event"}}]}}))
        await ws.send(json.dumps({"serverContent": {"interrupted": True}}))
        await ws.send(json.dumps({"toolCall": {"functionCalls": [
            {"id": "c2", "name": "click", "args": {"x": 500, "y": 620, "label": "button"}}]}}))
        while len(seen["responses"]) < 2:
            m = json.loads(await ws.recv())
            if "toolResponse" in m:
                seen["responses"] += m["toolResponse"]["functionResponses"]
        await ws.send(json.dumps({"serverContent": {"turnComplete": True}}))
        await asyncio.sleep(0.2)

    hands = FakeHands()
    player = NullPlayer()

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini("gemini-4-live"), "test-key-123", ToolBox(hands),
                        audio=Bytes([_pcm(40, 0)] * 6), frames=FileFrames(FIX / "calendar.jpg", points=(1280, 800)),
                        player=player, connect=_connect(url), timeout=10,
                        stop_when=lambda s: s.turns >= 1 and len(s.results) >= 2)
        m = await s.run()
        server.close()
        return s, m

    s, m = asyncio.run(main())
    assert not m["errors"], m["errors"]
    setup = seen["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
    assert {"click", "type_text", "key", "drag", "scroll", "open_app", "run_script", "read_screen_elements"} <= names
    assert setup["tools"][0]["functionDeclarations"][1]["parameters"]["type"] == "OBJECT"
    assert "contextWindowCompression" in setup
    assert seen["headers"]["x-goog-api-key"] == "test-key-123"
    # The frame is 1024x640 for a 1280x800-point window: model pixels × 1.25 = screen points.
    assert ("drag", 433, 472, 675, 472) in hands.calls
    # The click lands on "Send" (AX under the point) → risky → the broker said no → nothing clicked.
    assert not any(c[0] == "click" for c in hands.calls)
    by_id = {r["id"]: r["response"] for r in seen["responses"]}
    assert by_id["c1"]["ok"] is True
    assert by_id["c2"].get("declined") is True
    assert len(player.received) == len(_pcm(100, 1000))
    assert player.clears == 1  # interrupted → playback cleared
    assert m["tool_calls"] == ["drag", "click"]
    assert m["frames_sent"] >= 1


def test_gemini_session_resumes_after_go_away():
    setups: list[dict] = []

    async def handler(ws):  # noqa: ANN001
        setups.append(json.loads(await ws.recv())["setup"])
        await ws.send(json.dumps({"setupComplete": {}}))
        if len(setups) == 1:
            await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": "h-1", "resumable": True}}))
            await ws.send(json.dumps({"goAway": {"timeLeft": "1s"}}))
            await ws.close()
            return
        await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "k", "name": "key", "args": {"combo": "cmd+z"}}]}}))
        await ws.recv()
        await asyncio.sleep(0.2)

    hands = FakeHands()

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(hands), connect=_connect(url), timeout=10,
                        stop_when=lambda s: len(s.results) >= 1)
        m = await s.run()
        server.close()
        return m

    m = asyncio.run(main())
    assert not m["errors"]
    assert setups[0]["sessionResumption"] == {}
    assert setups[1]["sessionResumption"] == {"handle": "h-1"}
    assert ("key", "cmd+z") in hands.calls


def test_openai_session_replay():
    got: dict[str, Any] = {"types": [], "outputs": []}

    async def handler(ws):  # noqa: ANN001
        upd = json.loads(await ws.recv())
        got["session"] = upd["session"]
        await ws.send(json.dumps({"type": "session.updated", "session": {}}))
        while "conversation.item.create" not in got["types"] or got["types"].count("input_audio_buffer.append") < 2:
            got["types"].append(json.loads(await ws.recv())["type"])
        await ws.send(json.dumps({"type": "response.output_audio.delta",
                                  "delta": base64.b64encode(_pcm(20, 5)).decode()}))
        await ws.send(json.dumps({"type": "response.function_call_arguments.done", "call_id": "call_1",
                                  "name": "click", "arguments": json.dumps({"element": "e1", "label": "Today"})}))
        while len(got["outputs"]) < 1:
            m = json.loads(await ws.recv())
            if m["type"] == "conversation.item.create" and m["item"]["type"] == "function_call_output":
                got["outputs"].append(m["item"])
        m = json.loads(await ws.recv())
        if m["type"] == "conversation.item.create" and m["item"].get("role") == "user":  # the screen after the click
            got["image"] = m["item"]["content"][0]["type"]
            m = json.loads(await ws.recv())
        got["after"] = m["type"]
        await ws.send(json.dumps({"type": "response.done", "response": {"usage": {"total_tokens": 5}}}))
        await asyncio.sleep(0.2)

    hands = FakeHands()

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.OpenAI("gpt-realtime-2.1"), "sk-test-123456789012345", ToolBox(hands),
                        audio=Bytes([_pcm()] * 4), frames=FileFrames(FIX / "calendar.jpg"),
                        connect=_connect(url), timeout=10, stop_when=lambda s: s.turns >= 1)
        m = await s.run()
        server.close()
        return m

    m = asyncio.run(main())
    assert not m["errors"]
    assert got["session"]["type"] == "realtime"
    assert got["session"]["audio"]["input"]["format"]["rate"] == 24000
    assert {t["name"] for t in got["session"]["tools"]} >= {"drag", "click"}
    assert got["outputs"][0]["call_id"] == "call_1"
    assert json.loads(got["outputs"][0]["output"])["ok"] is True
    assert got["after"] == "response.create"
    assert got.get("image") == "input_image"  # the answer is followed by the picture it caused
    assert ("click_element", "e1") in hands.calls


# ---------------------------------------------------------------- echo gate / barge-in

class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


class PlayingPlayer(NullPlayer):
    def playing(self) -> bool:
        return True


def test_echo_gate_silences_mic_while_speaking_and_loud_voice_barges_in():
    quiet, loud = _pcm(40, 200), _pcm(40, 8000)
    player = PlayingPlayer()
    s = LiveSession(protocol.Gemini(), "k", ToolBox(FakeHands()), audio=Bytes([quiet] * 3 + [loud] * 6),
                    player=player, echo_gate=True)
    ws = FakeWS()
    asyncio.run(s._audio(ws))
    sent = [base64.b64decode(m["realtimeInput"]["audio"]["data"]) for m in ws.sent if "audio" in m.get("realtimeInput", {})]
    assert sent[0] == b"\x00" * len(quiet)  # echo of our own voice is not sent
    assert player.clears >= 1               # sustained loud speech stopped playback
    assert sent[-1] == loud                  # and the user's voice goes through
    assert ws.sent[-1] == {"realtimeInput": {"audioStreamEnd": True}}


# ---------------------------------------------------------------- tools

def test_geometry_maps_frame_pixels_to_screen_points():
    g = Geometry(100, 50, 1280, 800, 1024, 640)
    assert g.to_screen(512, 320) == (740.0, 450.0)
    assert g.to_image(740, 450) == (512, 320)
    with pytest.raises(ValueError):
        g.to_screen(2000, 10)


def test_toolbox_errors_go_back_to_the_model():
    tb = ToolBox(FakeHands())
    assert "screen has not been read" in tb.run("click", {"x": 1, "y": 2, "label": "x"})["error"]
    assert "unknown tool" in tb.run("format_disk", {})["error"]
    tb.geometry = Geometry(0, 0, 100, 100, 100, 100)
    assert tb.run("click", {"x": 10, "y": 20, "label": "ok"})["ok"]
    assert tb.run("read_screen_elements", {})["elements"][0]["id"] == "e1"


def test_keys_and_labels():
    assert normalize_combo("Command+Shift+T") == "cmd+shift+t"
    assert normalize_combo("shift+cmd+z") == "cmd+shift+z"
    assert normalize_combo("Return") == "enter"
    assert normalize_combo("cmd+-") == "cmd+-"
    assert "send" in key_label("enter", "Messages")
    assert "send" not in key_label("enter", "TextEdit")
    assert "delete" in key_label("cmd+delete", "Finder")


def test_risky_keys_and_typing_ask_the_broker():
    _risky_broker(False)
    h = FakeHands(front="Messages")
    tb = ToolBox(h)
    assert tb.run("key", {"combo": "enter"}).get("declined")
    assert tb.run("key", {"combo": "cmd+z"})["ok"]
    assert tb.run("type_text", {"text": "hi", "submit": True}).get("declined")
    assert tb.run("type_text", {"text": "hi"})["ok"]
    assert h.calls == [("key", "cmd+z"), ("type", "hi")]


def test_run_script_is_checked_and_writes_are_approved():
    _risky_broker(False)
    h = FakeHands()
    tb = ToolBox(h)
    assert "not allowed" in tb.run("run_script", {"app": "Calendar", "script": 'do shell script "rm -rf ~"',
                                                  "label": "x"})["error"]
    assert "not allowed" in tb.run("run_script", {"app": "Calendar", "label": "x",
                                                  "script": 'tell application "Mail" to get name'})["error"]
    deleted = tb.run("run_script", {"app": "Calendar", "label": "Remove event",
                                    "script": 'tell application "Calendar" to delete (every event of calendar 1)'})
    assert deleted.get("declined")
    read = tb.run("run_script", {"app": "Calendar", "label": "Read",
                                 "script": 'tell application "Calendar" to get name of every calendar'})
    assert read == {"ok": True, "result": "ok"}
    assert len(h.calls) == 1


# ---------------------------------------------------------------- protocol, media, keys, command

def test_protocol_parse_gemini_messages():
    g = protocol.Gemini()
    ev = g.parse(json.dumps({"toolCallCancellation": {"ids": ["a"]}, "usageMetadata": {"totalTokenCount": 3}}))
    assert {"type": "tool_cancel", "ids": ["a"]} in ev
    assert any(e["type"] == "usage" for e in ev)
    assert g.parse(json.dumps({"serverContent": {"inputTranscription": {"text": "move it"}}}))[0] == \
        {"type": "heard", "text": "move it"}
    assert g.frame(b"\xff\xd8")[0]["realtimeInput"]["video"]["mimeType"] == "image/jpeg"


def test_resample_16k_to_24k_length():
    assert len(protocol.resample(_pcm(1000), 16000, 24000)) == 24000 * 2


def test_media_fixtures_load_without_screen():
    f = FileFrames(FIX / "calendar.jpg").grab()
    assert f.jpeg[:2] == b"\xff\xd8"
    assert (f.geometry.img_w, f.geometry.img_h) == (1024, 640)
    a = FileAudio(FIX / "crit.wav")
    assert 1.0 < len(a.pcm) / 32000 < 5.0  # "Can you move the crit to tomorrow?" ≈ 2 s


def test_keys_pick_env_keychain_and_missing(monkeypatch):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "SPACEDIVE_LIVE_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(keys.MissingKey) as e:
        keys.pick()
    assert keys.GEMINI_KEY_URL in str(e.value)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-abc")
    assert keys.pick() == ("openai", "sk-abc")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-x")
    assert keys.pick() == ("gemini", "AIza-x")
    assert keys.pick("openai") == ("openai", "sk-abc")
    monkeypatch.delenv("SPACEDIVE_NO_KEYCHAIN")
    monkeypatch.delenv("GEMINI_API_KEY")

    class R:
        returncode, stdout = 0, "AIzaSyKeychainKey_0123456789abcdef\n"

    seen = []
    assert keys.from_keychain("gemini", run=lambda cmd, **kw: seen.append(cmd) or R()) == R.stdout.strip()
    assert seen[0][seen[0].index("-a") + 1] == "gemini"


def test_spacedive_live_without_key_explains_where_to_get_one(monkeypatch, capsys):
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "SPACEDIVE_LIVE_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(sys, "argv", ["spacedive", "live"])
    from spacedive import main

    assert main.main() == 2
    assert "aistudio.google.com/apikey" in capsys.readouterr().err


def test_declarations_are_valid_schemas():
    for d in DECLARATIONS:
        assert d["parameters"]["type"] == "object"
        for r in d["parameters"].get("required", []):
            assert r in d["parameters"]["properties"]
