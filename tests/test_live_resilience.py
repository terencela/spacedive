"""Live mode keeps going and stays honest: reconnects after a drop, answers a call only with its real result, sends
the typed request once, streams the app's menus and dialogs, sends frames only for visible changes and only as often
as needed, stops a tool the user talks over, prints whole transcript lines, and asks with the pill, not a dialog.
Fake websockets, fake hands, fake frames: no network, no screen, no input."""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time

import numpy as np

from spacedive import broker
from spacedive.live import media, protocol, run
from spacedive.live.media import Frame, app_region, looks_changed, thumbs_differ
from spacedive.live.session import LiveSession
from spacedive.live.tools import Geometry, ToolBox

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from test_live import FakeHands, _connect, _serve  # noqa: E402


# ---------------------------------------------------------------- L1 reconnect after a drop without goAway


def test_a_dropped_socket_with_a_handle_reconnects_and_resumes():
    setups: list[dict] = []

    async def handler(ws):  # noqa: ANN001
        setups.append(json.loads(await ws.recv())["setup"])
        await ws.send(json.dumps({"setupComplete": {}}))
        await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": f"h-{len(setups)}", "resumable": True}}))
        if len(setups) == 1:
            await ws.close(code=1011)  # server error, no goAway
            return
        await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "k", "name": "key", "args": {"combo": "cmd+z"}}]}}))
        await ws.recv()
        await asyncio.sleep(0.2)

    hands = FakeHands()
    events: list[dict] = []

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(hands), connect=_connect(url), timeout=10,
                        on_event=events.append, stop_when=lambda s: len(s.results) >= 1)
        m = await s.run()
        server.close()
        return m

    m = asyncio.run(main())
    assert not m["errors"], m["errors"]
    assert len(setups) == 2 and setups[1]["sessionResumption"] == {"handle": "h-1"}
    assert ("key", "cmd+z") in hands.calls
    assert any(e["type"] == "reconnecting" and "1011" in e["message"] for e in events)


def test_a_drop_without_a_handle_says_how_the_connection_closed():
    async def handler(ws):  # noqa: ANN001
        await ws.recv()
        await ws.send(json.dumps({"setupComplete": {}}))
        await ws.close(code=1008, reason="policy")

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(FakeHands()), connect=_connect(url), timeout=5)
        m = await s.run()
        server.close()
        return m

    m = asyncio.run(main())
    assert m["errors"] and "connection closed (1008" in m["errors"][0]


def test_reconnects_give_up_after_six_tries_in_a_row():
    n = []

    async def handler(ws):  # noqa: ANN001
        n.append(1)
        await ws.recv()
        await ws.send(json.dumps({"setupComplete": {}}))
        await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": "h", "resumable": True}}))
        await ws.close(code=1011)

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(FakeHands()), connect=_connect(url), timeout=5)
        slept: list[float] = []

        async def fast(d):  # noqa: ANN001, ANN202
            slept.append(d)

        s.backoff = fast
        m = await s.run()
        server.close()
        return m, slept

    m, slept = asyncio.run(main())
    assert len(n) == 7  # the first connection plus six tries
    assert "gave up after 6 reconnects" in m["errors"][-1]
    assert slept == [0.5, 1.0, 2.0, 2.0, 2.0, 2.0]


# ---------------------------------------------------------------- L2 a call across a reconnect gets its real result


def test_a_call_running_across_a_reconnect_gets_its_real_result_on_the_new_socket():
    class Slow(FakeHands):
        def key(self, combo):  # noqa: ANN001
            time.sleep(0.5)
            super().key(combo)

    hands = Slow()
    got: list[list[dict]] = []
    n: list[int] = []

    async def handler(ws):  # noqa: ANN001
        n.append(1)
        await ws.recv()
        await ws.send(json.dumps({"setupComplete": {}}))
        await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": "h-1", "resumable": True}}))
        await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "k1", "name": "key", "args": {"combo": "cmd+z"}}]}}))
        if len(n) == 1:
            await asyncio.sleep(0.05)
            await ws.send(json.dumps({"goAway": {"timeLeft": "0s"}}))
            await ws.close()
            return
        try:
            async for raw in ws:
                m = json.loads(raw)
                if "toolResponse" in m:
                    got.append(m["toolResponse"]["functionResponses"])
        except Exception:  # noqa: BLE001
            pass

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(hands), connect=_connect(url), timeout=5)
        task = asyncio.create_task(s.run())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if got and len(n) >= 2:
                break
        await asyncio.sleep(0.3)
        s.stop()
        await task
        server.close()

    asyncio.run(main())
    assert hands.calls == [("key", "cmd+z")]  # ran once
    answers = [r for batch in got for r in batch]
    assert answers and answers[0]["id"] == "k1"
    assert answers[0]["response"] == {"ok": True, "pressed": "cmd+z"}  # the real result, not a bare ok
    assert len(answers) == 1  # one answer on this connection


def test_a_repeat_still_running_after_the_wait_says_so_and_never_ok():
    hold = threading.Event()

    class Stuck(FakeHands):
        def key(self, combo):  # noqa: ANN001
            hold.wait(3)
            super().key(combo)

    sent: list[dict] = []

    class WS:
        async def send(self, raw):  # noqa: ANN001
            sent.append(json.loads(raw))

    async def main():  # noqa: ANN202
        s = LiveSession(protocol.Gemini(), "k", ToolBox(Stuck()))
        s.repeat_wait_s = 0.2
        s._queue = asyncio.Queue()
        s._ws, s._conn = WS(), 1
        worker = asyncio.create_task(s._tools())
        call = {"id": "k9", "name": "key", "args": {"combo": "cmd+z"}}
        s._queue.put_nowait(call)
        await asyncio.sleep(0.05)
        assert s.ran.seen("k9")
        await s._answer_repeat(call)  # the server sent it again while it runs
        hold.set()
        for _ in range(60):
            await asyncio.sleep(0.05)
            if len(sent) >= 2:
                break
        worker.cancel()

    asyncio.run(main())
    responses = [m["toolResponse"]["functionResponses"][0]["response"] for m in sent]
    assert responses[0] == {"ok": False, "error": "still running"}
    assert responses[1] == {"ok": True, "pressed": "cmd+z"}  # the real result follows once it exists
    assert not any(r.get("ok") and "pressed" not in r for r in responses)


def test_results_finished_offline_wait_for_the_next_socket():
    sent: list[dict] = []

    class WS:
        async def send(self, raw):  # noqa: ANN001
            sent.append(json.loads(raw))

    async def main():  # noqa: ANN202
        s = LiveSession(protocol.Gemini(), "k", ToolBox(FakeHands()))
        s._ws = None
        await s._deliver({"id": "a", "name": "key"}, {"ok": True})
        assert not sent and len(s._outbox) == 1
        s._ws, s._conn = WS(), 2
        await s._flush()
        await s._deliver({"id": "a", "name": "key"}, {"ok": True, "repeat": True})  # same id, same socket: once
        return s

    asyncio.run(main())
    assert len(sent) == 1 and sent[0]["toolResponse"]["functionResponses"][0]["id"] == "a"


# ---------------------------------------------------------------- L3 the typed request goes out once


def test_the_text_request_is_sent_once_across_a_resume():
    texts: list[tuple[int, str]] = []
    n: list[int] = []

    async def handler(ws):  # noqa: ANN001
        n.append(1)
        await ws.recv()
        await ws.send(json.dumps({"setupComplete": {}}))
        if len(n) == 1:
            await ws.send(json.dumps({"sessionResumptionUpdate": {"newHandle": "h-1", "resumable": True}}))
        try:
            async for raw in ws:
                m = json.loads(raw)
                if "text" in m.get("realtimeInput", {}):
                    texts.append((len(n), m["realtimeInput"]["text"]))
                    if len(n) == 1:
                        await ws.send(json.dumps({"goAway": {"timeLeft": "0s"}}))
                        await ws.close()
                        return
        except Exception:  # noqa: BLE001
            pass

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(FakeHands()), connect=_connect(url), timeout=5,
                        text="open Notes")
        task = asyncio.create_task(s.run())
        for _ in range(40):
            await asyncio.sleep(0.05)
            if len(n) >= 2:
                break
        await asyncio.sleep(0.3)
        s.stop()
        await task
        server.close()

    asyncio.run(main())
    assert len(n) == 2 and texts == [(1, "open Notes")]


# ---------------------------------------------------------------- L5 menus, popovers and dialogs are in the frame


def _win(num, pid, layer, x, y, w, h, owner="Pages"):  # noqa: ANN001, ANN202
    return {"kCGWindowNumber": num, "kCGWindowOwnerPID": pid, "kCGWindowLayer": layer, "kCGWindowOwnerName": owner,
            "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}, "kCGWindowAlpha": 1}


def test_the_frame_covers_the_apps_menu_popover_and_sheet():
    windows = [  # front to back
        _win(9, 42, 101, 300, 40, 220, 400),            # an open menu, below the window's top edge
        _win(8, 42, 3, 900, 200, 400, 300),             # a popover sticking out to the right
        _win(7, 42, 0, 200, 80, 500, 200),              # a sheet over the document window
        _win(5, 77, 0, 0, 0, 1440, 900, "Finder"),      # another app
        _win(4, 42, 0, 100, 60, 800, 600),              # the document window
        _win(3, 42, 0, 1000, 700, 300, 150),            # another document window of the same app, elsewhere
        _win(2, 42, 0, 0, 0, 2, 2),                     # a 2 pt helper window
    ]
    ids, rect, owner = app_region(windows, 42)
    assert owner == "Pages"
    assert ids == [9, 8, 7, 4]  # menu, popover, sheet, front window; not Finder, not the far window
    assert rect == {"X": 100.0, "Y": 40.0, "Width": 1200.0, "Height": 620.0}


def test_no_window_of_the_app_means_no_region():
    assert app_region([_win(5, 77, 0, 0, 0, 800, 600)], 42) is None
    assert app_region([_win(9, 42, 101, 0, 0, 200, 300)], 42) is None  # a menu alone: no window to anchor


def test_window_frames_never_grab_without_screen_recording(monkeypatch):
    monkeypatch.setattr(media, "front_window", lambda: ([4], 42, {"X": 0, "Y": 0, "Width": 800, "Height": 600}, "Pages"))
    import spacedive.see.screen as screen

    monkeypatch.setattr(screen, "capture_allowed", lambda: False)
    import Quartz  # type: ignore

    def boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("grabbed without permission")

    monkeypatch.setattr(Quartz, "CGWindowListCreateImage", boom)
    assert media.WindowFrames().grab() is None


# ---------------------------------------------------------------- L6 missing Screen Recording is said, not silent


def _org_allows_live(monkeypatch) -> None:  # noqa: ANN001
    """The organisation policy (app build) allows Live and every provider."""


def test_live_without_screen_recording_names_the_app_and_exits_2(monkeypatch, capsys):
    from spacedive import local
    from spacedive.live import keys

    _org_allows_live(monkeypatch)
    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.setattr(keys, "pick", lambda p=None: ("gemini", "AIza-test"))
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    import spacedive.see.screen as screen

    monkeypatch.setattr(screen, "capture_allowed", lambda: False)
    assert run.main([]) == 2
    err = capsys.readouterr().err
    assert "Screen Recording" in err and "Terminal" in err


class Frames:
    """Fake frames: each grab is a new picture unless `same`; None while `blank`."""

    def __init__(self, blank: bool = False, same: bool = False) -> None:
        self.n, self.blank, self.same = 0, blank, same
        self.geometry = Geometry(0, 0, 100, 100, 100, 100)

    def grab(self):  # noqa: ANN201
        if self.blank:
            return None
        self.n += 1
        k = 0 if self.same else self.n
        small = np.zeros((10, 16), dtype=np.uint8)
        small[: min(10, k % 10 + 1)] = 200 if k % 2 else 40  # big visible changes every grab
        return Frame(f"jpeg-{k}".encode(), self.geometry, small=small)


class Fast(protocol.Gemini):
    max_fps = 20.0


class WS:
    def __init__(self) -> None:
        self.frames: list[float] = []
        self.sent: list[dict] = []

    async def send(self, raw):  # noqa: ANN001
        m = json.loads(raw)
        self.sent.append(m)
        if "video" in m.get("realtimeInput", {}):
            self.frames.append(time.monotonic())


async def _run_frames(s: LiveSession, ws: WS, secs: float, during=None) -> None:  # noqa: ANN001
    task = asyncio.create_task(s._frames(ws))
    if during:
        await during(s)
    await asyncio.sleep(secs)
    s.stop()
    s._frame_now.set()
    await asyncio.wait_for(task, 2)


def test_no_picture_for_a_while_gives_one_frame_error():
    events: list[dict] = []
    s = LiveSession(Fast(), "k", ToolBox(FakeHands()), frames=Frames(blank=True), fps=20, on_event=events.append)
    s.blank_s, s.idle_period_s = 0.2, 0.05
    asyncio.run(_run_frames(s, WS(), 0.6))
    errs = [e for e in events if e["type"] == "frame_error"]
    assert len(errs) == 1 and "Screen Recording" in errs[0]["message"]


# ---------------------------------------------------------------- L7 a caret or a clock is not a new frame


def test_a_blinking_caret_is_not_a_change_but_a_new_panel_is():
    a = np.full((100, 160), 240, dtype=np.uint8)
    caret = a.copy()
    caret[40:42, 80] = 0  # two cells: a caret
    panel = a.copy()
    panel[20:60, 30:90] = 60  # a panel opened
    assert not thumbs_differ(a, caret)
    assert thumbs_differ(a, panel)
    assert thumbs_differ(a, caret, strict=True)  # right after an action even a small change counts
    g = Geometry(0, 0, 1, 1, 1, 1)
    assert not looks_changed(Frame(b"x", g, small=a), Frame(b"y", g, small=caret))
    assert not looks_changed(Frame(b"x", g, small=a), Frame(b"x", g, small=panel))  # same bytes: same picture


def test_a_frame_from_jpeg_bytes_gets_a_thumbnail():
    from pathlib import Path

    f = media.FileFrames(Path(__file__).parent / "fixtures" / "live" / "calendar.jpg").grab()
    t = f.thumb()
    assert t.dtype == np.uint8 and t.shape[1] == media.THUMB_W and 50 < t.shape[0] < 160
    assert media.look(f) == media.look(f) and media.look(None) is None


# ---------------------------------------------------------------- L8 full rate only while something happens; L9 cap


def test_idle_frames_slow_down_and_speech_or_tools_speed_them_up():
    idle = WS()
    s = LiveSession(Fast(), "k", ToolBox(FakeHands()), frames=Frames(), fps=20)
    s.idle_period_s = 0.5
    asyncio.run(_run_frames(s, idle, 0.9))
    busy = WS()
    s2 = LiveSession(Fast(), "k", ToolBox(FakeHands()), frames=Frames(), fps=20)
    s2.idle_period_s = 0.5

    async def talk(sess):  # noqa: ANN001, ANN202
        sess.busy(5.0)

    asyncio.run(_run_frames(s2, busy, 0.9, talk))
    assert len(idle.frames) <= 3
    assert len(busy.frames) >= 8


def test_wakes_never_send_frames_faster_than_the_provider_allows():
    class Four(protocol.Gemini):
        max_fps = 4.0

    ws = WS()
    s = LiveSession(Four(), "k", ToolBox(FakeHands()), frames=Frames(), fps=4)

    async def poke(sess):  # noqa: ANN001, ANN202
        async def loop():  # noqa: ANN202
            for _ in range(40):
                sess._frame_now.set()
                await asyncio.sleep(0.02)

        asyncio.create_task(loop())

    asyncio.run(_run_frames(s, ws, 1.0, poke))
    gaps = [b - a for a, b in zip(ws.frames, ws.frames[1:])]
    assert gaps and min(gaps) >= 0.24


def test_geometry_follows_every_grab_even_without_a_new_frame():
    fr = Frames(same=True)
    s = LiveSession(Fast(), "k", ToolBox(FakeHands()), frames=fr, fps=20)
    s.idle_period_s = 0.05

    async def move(sess):  # noqa: ANN001, ANN202
        await asyncio.sleep(0.15)
        fr.geometry = Geometry(300, 200, 100, 100, 100, 100)  # the window moved; the picture is the same

    ws = WS()
    asyncio.run(_run_frames(s, ws, 0.4, move))
    assert len(ws.frames) == 1
    assert s.toolbox.geometry.x == 300


# ---------------------------------------------------------------- L10 low media resolution by default


def test_gemini_asks_for_low_media_resolution_by_default(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_LIVE_MEDIA_RES", raising=False)
    gen = protocol.Gemini().setup("s", [])[0]["setup"]["generationConfig"]
    assert gen["mediaResolution"] == "MEDIA_RESOLUTION_LOW"
    monkeypatch.setenv("SPACEDIVE_LIVE_MEDIA_RES", "MEDIA_RESOLUTION_MEDIUM")
    assert protocol.Gemini().setup("s", [])[0]["setup"]["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_MEDIUM"
    monkeypatch.setenv("SPACEDIVE_LIVE_MEDIA_RES", "default")
    assert "mediaResolution" not in protocol.Gemini().setup("s", [])[0]["setup"]["generationConfig"]


# ---------------------------------------------------------------- L11 OpenAI keeps only the newest frames; O14


def test_openai_deletes_all_but_the_newest_two_frames():
    o = protocol.OpenAI()
    out = [o.frame(b"\xff\xd8" + bytes([i])) for i in range(4)]
    assert [m["item"]["id"] for m in (o[0] for o in out)] == ["frame_1", "frame_2", "frame_3", "frame_4"]
    assert len(out[0]) == 1 and len(out[1]) == 1
    assert out[2][1] == {"type": "conversation.item.delete", "item_id": "frame_1"}
    assert out[3][1] == {"type": "conversation.item.delete", "item_id": "frame_2"}


def test_openai_two_calls_in_one_response_ask_for_one_next_response():
    o = protocol.OpenAI()
    o.parse(json.dumps({"type": "response.created"}))
    o.parse(json.dumps({"type": "response.function_call_arguments.done", "call_id": "a", "name": "key", "arguments": "{}"}))
    o.parse(json.dumps({"type": "response.function_call_arguments.done", "call_id": "b", "name": "key", "arguments": "{}"}))
    first = o.tool_results([({"id": "a"}, {"ok": True})])
    assert [m["type"] for m in first] == ["conversation.item.create"]
    second = o.tool_results([({"id": "b"}, {"ok": True})])
    assert [m["type"] for m in second] == ["conversation.item.create"]  # the response is still streaming
    done = o.parse(json.dumps({"type": "response.done", "response": {}}))
    assert {"type": "send", "msgs": [{"type": "response.create"}]} in done
    # answered after the response ended: asked for at once
    o.parse(json.dumps({"type": "response.function_call_arguments.done", "call_id": "c", "name": "key", "arguments": "{}"}))
    assert o.tool_results([({"id": "c"}, {"ok": True})])[-1] == {"type": "response.create"}


# ---------------------------------------------------------------- L12 a cancelled tool stops typing, dragging


def test_server_cancel_stops_the_running_tool_and_sends_no_result():
    started = threading.Event()

    class H(FakeHands):
        def type_text(self, text):  # noqa: ANN001
            started.set()
            time.sleep(0.05)
            super().type_text(text)

    h = H()
    responses: list = []

    async def handler(ws):  # noqa: ANN001
        await ws.recv()
        await ws.send(json.dumps({"setupComplete": {}}))
        await ws.send(json.dumps({"toolCall": {"functionCalls": [
            {"id": "t1", "name": "type_text", "args": {"text": "x" * 400}}]}}))
        await asyncio.to_thread(started.wait, 2)
        await ws.send(json.dumps({"toolCallCancellation": {"ids": ["t1"]}}))
        try:
            async for raw in ws:
                if "toolResponse" in json.loads(raw):
                    responses.append(raw)
        except Exception:  # noqa: BLE001
            pass

    async def main():  # noqa: ANN202
        server, url = await _serve(handler)
        s = LiveSession(protocol.Gemini(), "k" * 30, ToolBox(h), connect=_connect(url), timeout=5,
                        stop_when=lambda s: len(s.results) >= 1)
        task = asyncio.create_task(s.run())
        await asyncio.wait_for(task, 6)
        await asyncio.sleep(0.1)
        server.close()
        return s

    s = asyncio.run(main())
    typed = sum(len(c[1]) for c in h.calls if c[0] == "type")
    assert typed < 400
    assert s.results[0]["result"]["stopped"] is True
    assert responses == []


def test_a_barge_in_stops_the_running_tool_and_says_so():
    s = LiveSession(protocol.Gemini(), "k", ToolBox(FakeHands()))
    s._running = "c7"
    s._barge_in()
    assert s.toolbox.cancel.is_set() and "c7" in s._interrupted_calls


# ---------------------------------------------------------------- L13 one transcript line per turn


def test_transcript_pieces_print_as_one_line_per_turn():
    lines: list[str] = []
    t = run.Transcript(lines.append)
    for piece in ["Open", "ing No", "tes", " now."]:
        t.add("said", piece)
    t.flush()
    t.add("heard", "thanks", whole=True)
    t.add("heard", "and close it", whole=True)
    t.add("said", "Done.")
    t.flush()
    assert lines == ["  spacedive: Opening Notes now.", "  you: thanks and close it", "  spacedive: Done."]


def test_live_installs_the_countdown_pill_approver_without_a_terminal(monkeypatch):
    from spacedive.pointer import buddy

    class Pill:
        available = True
        handlers: list = []

    monkeypatch.setattr(buddy, "get", lambda: Pill())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.delenv("SPACEDIVE_APPROVE", raising=False)
    prev = broker._BROKER
    try:
        run._approver()
        assert isinstance(broker.get().approver, broker.KeyApprover)
        assert broker.get().approver.countdown is not None
    finally:
        broker._BROKER = prev


def test_live_without_accessibility_says_the_permission_line(monkeypatch, capsys, tmp_path):
    import spacedive.see.screen as screen
    from spacedive import control, local
    from spacedive.live import hands, keys

    _org_allows_live(monkeypatch)
    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.setattr(keys, "pick", lambda p=None: ("gemini", "AIza-test"))
    monkeypatch.setattr(screen, "capture_allowed", lambda: True)
    monkeypatch.setattr(control, "install_exit_handlers", lambda: None)
    monkeypatch.setattr(run, "_approver", lambda: None)
    monkeypatch.setenv("SPACEDIVE_SAFETY_FILE", str(tmp_path / "safety.json"))

    def no_access():  # noqa: ANN202
        raise PermissionError("Spacedive needs Accessibility: System Settings → Privacy & Security → Accessibility")

    monkeypatch.setattr(hands, "MacHands", no_access)
    assert run.main([]) == 2
    assert "Accessibility" in capsys.readouterr().err
