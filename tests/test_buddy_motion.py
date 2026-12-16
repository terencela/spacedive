"""Buddy pointer motion: the click waits for the buddy's "landed" ack (with a timeout), voice level is throttled."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from spacedive.pointer import buddy, level

ROOT = Path(__file__).resolve().parents[1]

# A stand-in for bin/spacedive-buddy: says hello (unless HELLO is None) and answers each point with an id after DELAY s.
FAKE = """#!{py}
import json, sys, time
HELLO, DELAY, ACK = {hello!r}, {delay!r}, {ack!r}
if HELLO is not None:
    print(json.dumps({{"event": "hello", "caps": HELLO}}), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("cmd") == "point" and "id" in msg and ACK:
        time.sleep(DELAY)
        print(json.dumps({{"event": "landed", "id": "someone-else"}}), flush=True)  # must not release the wait
        ev = {{"event": "landed", "id": msg["id"]}}
        if ACK == "skipped":
            ev["skipped"] = True
        print(json.dumps(ev), flush=True)
"""


def fake_buddy(tmp_path: Path, monkeypatch, hello=("landed", "level"), delay=0.15, ack="landed", warm=False) -> buddy.Buddy:
    monkeypatch.delenv("SPACEDIVE_BUDDY_OFF", raising=False)
    exe = tmp_path / "fake-buddy"
    exe.write_text(FAKE.format(py=sys.executable, hello=list(hello) if hello is not None else None, delay=delay, ack=ack))
    exe.chmod(0o755)
    b = buddy.Buddy(exe)
    assert b.available
    if warm:
        # A cold Python fake can take > HELLO_WAIT_S to say hello in a busy suite (the real buddy is already up when
        # Spacedive flies): start it first, like a warm buddy, so these tests check the ack and not the start-up time.
        b.send(cmd="noop")
        assert b._hello.wait(5)
    return b


# ---------------------------------------------------------------- landed ack
def test_click_waits_for_the_landed_ack(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=0.15, warm=True)
    try:
        r = b.fly_and_wait(100, 200, "Senden", timeout=2.0)
        assert r["status"] == "landed"
        assert 0.15 <= r["seconds"] < 1.0  # waited for the ack, not for the timeout, not for a fixed sleep
    finally:
        b.close()


def test_no_ack_falls_back_after_the_timeout(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, ack=None, warm=True)
    try:
        t0 = time.monotonic()
        r = b.fly_and_wait(1, 2, timeout=0.25)
        assert r["status"] == "timeout"
        assert 0.25 <= time.monotonic() - t0 < 1.0
        assert b._landed == {}  # nothing left waiting
    finally:
        b.close()


def test_timeout_comes_from_the_environment(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, ack=None, warm=True)
    monkeypatch.setenv("AUTODO_LAND_TIMEOUT_S", "0.2")
    try:
        r = b.fly_and_wait(1, 2)
        assert r["status"] == "timeout" and 0.2 <= r["seconds"] < 0.8
    finally:
        b.close()


def test_buddy_that_did_not_fly_answers_skipped(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=0.0, ack="skipped", warm=True)
    try:
        r = b.fly_and_wait(1, 2, timeout=2.0)
        assert r["status"] == "skipped" and r["seconds"] < 0.5
    finally:
        b.close()


def test_old_buddy_without_acks_keeps_the_fixed_wait(tmp_path, monkeypatch):
    """A buddy binary built before the ack (no hello) is not waited on for the full timeout."""
    b = fake_buddy(tmp_path, monkeypatch, hello=None, ack=None)
    monkeypatch.setenv("AUTODO_ACT_FLY_S", "0.05")
    try:
        r = b.fly_and_wait(1, 2, timeout=5.0)
        assert r["status"] == "legacy"
        assert r["seconds"] < buddy.HELLO_WAIT_S + 0.5
    finally:
        b.close()


def test_fly_before_act_points_with_an_id_and_waits(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch, delay=0.1)
    b.send(cmd="noop")  # a cold Python fake can take >0.3 s to say hello in a busy suite: start it like a warm buddy
    assert b._hello.wait(5)
    sent = []
    real_send = b.send
    b.send = lambda **m: sent.append(m) or real_send(**m)  # type: ignore[method-assign]
    try:
        b.fly_before_act({"rect": {"x": 10, "y": 20, "w": 40, "h": 20}, "label": "OK"}, "Click")
        assert b.last_flight["status"] == "landed"
        point = [m for m in sent if m["cmd"] == "point"][0]
        assert (point["x"], point["y"], point["label"]) == (30, 30, "Click: OK") and point["id"] == b.last_flight["id"]
    finally:
        b.close()


def test_plain_point_sends_no_id():
    b = buddy.Buddy(exe=Path("/nonexistent"))
    sent = []
    b.send = lambda **m: sent.append(m) or True  # type: ignore[method-assign]
    b.point(1, 2, "x")
    assert sent[-1] == {"cmd": "point", "x": 1, "y": 2, "label": "x"}


def test_hello_and_landed_events_still_reach_handlers():
    b = buddy.Buddy(exe=Path("/nonexistent"))
    got = []
    b.handlers.append(got.append)
    b.dispatch('{"event": "hello", "caps": ["landed"]}')
    assert b.caps == {"landed"} and b._hello.is_set()
    b.dispatch('{"event": "landed", "id": "nobody-waits"}')
    assert [e["event"] for e in got] == ["hello", "landed"]


# ---------------------------------------------------------------- level throttling
class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_level_is_throttled_to_about_30_hz():
    clock, sent = Clock(), []
    th = level.Throttle(sent.append, hz=30, clock=clock)
    for i in range(200):  # 1 s of levels at 200 Hz, always changing
        clock.t = i / 200
        th(0.2 + 0.6 * ((i * 7) % 10) / 10)
    assert 25 <= len(sent) <= 31


def test_level_drop_to_zero_always_goes_through_and_repeats_are_dropped():
    clock, sent = Clock(), []
    th = level.Throttle(sent.append, hz=30, clock=clock)
    th(0.5)
    clock.t = 0.001
    th(0.0)  # inside the rate limit, but the waveform must settle
    clock.t = 0.5
    th(0.0)  # a second zero: nothing new
    assert sent == [0.5, 0.0]


def test_held_level_is_repeated_as_keepalive_but_not_faster():
    clock, sent = Clock(), []
    th = level.Throttle(sent.append, hz=30, clock=clock)
    for i in range(100):  # 1 s of the same level at 100 Hz
        clock.t = i / 100
        th(0.6)
    assert 8 <= len(sent) <= 11  # every ~0.1 s, so the buddy never lets it fall to 0


def test_level_is_clamped():
    sent = []
    th = level.Throttle(sent.append)
    th(7.0)
    assert sent == [1.0]


def test_buddy_level_never_starts_the_buddy(tmp_path, monkeypatch):
    b = fake_buddy(tmp_path, monkeypatch)
    b.level(0.5)
    assert b.proc is None


def test_buddy_level_sends_level_messages(tmp_path, monkeypatch):
    monkeypatch.delenv("SPACEDIVE_BUDDY_OFF", raising=False)
    out = tmp_path / "got.jsonl"
    exe = tmp_path / "cat-buddy"
    exe.write_text(f"#!/bin/sh\ncat > {out}\n")
    exe.chmod(0o755)
    b = buddy.Buddy(exe)
    b.send(cmd="show")
    b.level(0.42)
    b.level(0.0)
    b.close()
    got = [json.loads(line) for line in out.read_text().splitlines()]
    assert got == [{"cmd": "show"}, {"cmd": "level", "value": 0.42}, {"cmd": "level", "value": 0.0}]


def test_rms_to_level_scale():
    assert level.rms_to_level(0.0) == 0.0
    assert level.rms_to_level(1e-4) == 0.0  # -80 dB: silence
    assert level.rms_to_level(1.0) == 1.0
    assert 0.4 < level.rms_to_level(0.05) < 0.6  # ordinary speech
    assert level.rms_to_level(float("nan")) == 0.0


def test_mic_listener_reports_level_and_settles(monkeypatch):
    from spacedive.voice import audio

    lst = audio.Listener.__new__(audio.Listener)  # no PortAudio stream (never opens the microphone)
    lst.vad, lst.noise, lst.paused_until, lst.on_speech_start = audio.VADConfig(), 0.001, 0.0, None
    import queue

    lst.q = queue.Queue()
    got = []
    lst.on_level = got.append
    loud = np.full(audio.FRAME, 0.1, dtype=np.float32)
    quiet = np.zeros(audio.FRAME, dtype=np.float32)
    for f in [quiet] * 5 + [loud] * 20 + [quiet] * 35:  # 35 x 30 ms: past the 800 ms end-of-sentence pause
        lst.q.put(f)
    lst.next_utterance()
    assert max(got) > 0.5 and got[-1] == 0.0


def test_tap_buffer_rms_reads_avaudio_buffer():
    pytest.importorskip("AVFoundation")
    from AVFoundation import AVAudioFormat, AVAudioPCMBuffer

    fmt = AVAudioFormat.alloc().initStandardFormatWithSampleRate_channels_(48000.0, 1)
    buf = AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(fmt, 480)
    buf.setFrameLength_(480)
    ch = buf.floatChannelData()[0]
    for i in range(480):
        ch[i] = 0.5 if i % 2 else -0.5
    assert abs(level.buffer_rms(buf) - 0.5) < 1e-6


# ---------------------------------------------------------------- reply level
def _wav(path: Path, seconds: float, amp: float, rate: int = 16000) -> Path:
    n = int(seconds * rate)
    a = (np.sin(np.arange(n) * 2 * np.pi * 220 / rate) * amp * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a.tobytes())
    return path


def test_wav_envelope_follows_the_reply(tmp_path):
    env = level.wav_envelope(_wav(tmp_path / "r.wav", 1.0, 0.3))
    assert env is not None and 29 <= len(env) <= 31 and min(env) > 0.6
    assert level.wav_envelope(tmp_path / "missing.wav") is None


def test_follow_playback_sends_levels_then_zero(tmp_path):
    proc = subprocess.Popen(["sleep", "0.3"])
    got = []
    th = level.follow_playback(proc, _wav(tmp_path / "r.wav", 1.0, 0.3), got.append)
    th.join(3)
    assert len(got) >= 5 and max(got) > 0.6 and got[-1] == 0.0


def test_speaker_feeds_the_level_sink(tmp_path, monkeypatch):
    from spacedive.voice import talk, tts

    monkeypatch.setattr(talk, "allowed", lambda kind: True)
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.enabled, sp.rate, sp.proc, sp.last_engine = True, 180, None, "kokoro"
    sp.failed, sp.first_sound_s, sp._errors, sp._gen, sp._pipe, sp._pipe_gen = set(), None, {}, 0, None, -1
    import threading

    sp._lock = threading.Lock()
    wav = _wav(tmp_path / "r.wav", 0.5, 0.3)
    sp.render = lambda text, lang, to_file=False: ("kokoro", wav)  # type: ignore[method-assign]
    started = []
    monkeypatch.setattr(tts.subprocess, "Popen", lambda *a, **k: started.append(a[0]) or _Done())  # never plays audio
    got = []
    sp.level_sink = got.append
    sp.say("Hello there.", wait=True)
    time.sleep(0.2)
    assert started == [["afplay", str(wav)]] and got and got[-1] == 0.0


class _Done:
    def poll(self):
        return 0

    def wait(self):
        return 0

    def terminate(self):
        pass


# ---------------------------------------------------------------- Swift side
def test_swift_overlay_runs_on_a_display_link_in_common_modes():
    clock = (ROOT / "apps/mac/buddy/FrameClock.swift").read_text()
    assert "displayLink(target:" in clock and "forMode: .common" in clock and "#available(macOS 14.0, *)" in clock
    overlay = (ROOT / "apps/mac/buddy/OverlayWindow.swift").read_text()
    assert "Timer.scheduledTimer" not in overlay  # default-mode timers froze the buddy while menus were open
    assert "FrameClock(screen:" in overlay and "reportLanded()" in overlay
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert '"hello"' in main and '"landed"' in main and 'id: msg["id"]' in main


# ---------------------------------------------------------------- companion states (the blue spark)
# A stand-in buddy that writes every command it gets to LOG and answers "confirm" the way a click on the
# countdown pill would: ANSWER True/False → {"event":"confirm","approved":…}; "hold" → hovers first, then Now.
FAKE_PILL = """#!{py}
import json, sys, time
LOG, ANSWER = {log!r}, {answer!r}
print(json.dumps({{"event": "hello", "caps": ["landed", "level", "companion", "confirm", "circle"]}}), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    with open(LOG, "a") as f:
        f.write(line)
    if msg.get("cmd") == "confirm" and ANSWER is not None:
        cid = msg["id"]
        print(json.dumps({{"event": "confirm", "id": "someone-else", "approved": True}}), flush=True)  # not ours
        if ANSWER == "hold":
            print(json.dumps({{"event": "confirm_hold", "id": cid, "hold": True}}), flush=True)
            time.sleep(0.6)  # longer than the approver's timeout: the hover must hold its clock
            print(json.dumps({{"event": "confirm_hold", "id": cid, "hold": False}}), flush=True)
            print(json.dumps({{"event": "confirm", "id": cid, "approved": True}}), flush=True)
        else:
            time.sleep(0.05)
            print(json.dumps({{"event": "confirm", "id": cid, "approved": ANSWER}}), flush=True)
    if msg.get("cmd") == "circle_end":
        print(json.dumps({{"event": "circle", "x": 300, "y": 200, "w": 160, "h": 90, "points": 64, "length": 420}}), flush=True)
"""


def pill_buddy(tmp_path: Path, monkeypatch, answer) -> tuple[buddy.Buddy, Path]:
    monkeypatch.delenv("SPACEDIVE_BUDDY_OFF", raising=False)
    log = tmp_path / "sent.jsonl"
    exe = tmp_path / "fake-pill-buddy"
    exe.write_text(FAKE_PILL.format(py=sys.executable, log=str(log), answer=answer))
    exe.chmod(0o755)
    b = buddy.Buddy(exe)
    b.send(cmd="noop")
    assert b._hello.wait(5) and "confirm" in b.caps
    return b, log


def sent(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def recorder(monkeypatch) -> tuple[buddy.Buddy, list[dict]]:
    b = buddy.Buddy(exe=Path("/nonexistent"))
    out: list[dict] = []
    monkeypatch.setattr(b, "send", lambda **m: out.append(m) or True)
    return b, out


def test_countdown_pill_now_is_yes(tmp_path, monkeypatch):
    from spacedive import broker

    b, log = pill_buddy(tmp_path, monkeypatch, True)
    try:
        ap = broker.KeyApprover(lambda t: None, lambda: None, timeout_s=3, countdown=b)
        t0 = time.monotonic()
        assert ap.ask(broker.Request("click", "Send")) is True
        assert time.monotonic() - t0 < 2  # answered by the pill, not by the timeout
        time.sleep(0.1)
        msgs = sent(log)
        ask = next(m for m in msgs if m.get("cmd") == "confirm")
        assert ask["summary"] == "Click: Send" and ask["secs"] == 3.0
        assert {"cmd": "confirm_end", "id": ask["id"]} in msgs  # the pill goes when the question is answered
    finally:
        b.close()


def test_countdown_pill_cancel_is_no(tmp_path, monkeypatch):
    from spacedive import broker

    b, _ = pill_buddy(tmp_path, monkeypatch, False)
    try:
        ap = broker.KeyApprover(lambda t: None, lambda: None, timeout_s=3, countdown=b)
        assert ap.ask(broker.Request("click", "Delete")) is False
    finally:
        b.close()


def test_countdown_running_out_never_says_yes(tmp_path, monkeypatch):
    from spacedive import broker

    b, log = pill_buddy(tmp_path, monkeypatch, None)  # nobody clicks
    try:
        ap = broker.KeyApprover(lambda t: None, lambda: None, timeout_s=0.3, countdown=b)
        t0 = time.monotonic()
        assert ap.ask(broker.Request("click", "Send")) is False
        assert 0.3 <= time.monotonic() - t0 < 1.5
        time.sleep(0.1)
        assert any(m.get("cmd") == "confirm_end" for m in sent(log))
    finally:
        b.close()


def test_hovering_the_pill_holds_the_clock(tmp_path, monkeypatch):
    from spacedive import broker

    b, _ = pill_buddy(tmp_path, monkeypatch, "hold")
    try:
        ap = broker.KeyApprover(lambda t: None, lambda: None, timeout_s=0.3, countdown=b)
        assert ap.ask(broker.Request("click", "Send")) is True  # Now came after 0.6 s, the hover kept it open
    finally:
        b.close()


def test_talk_key_still_answers_while_the_pill_is_up(tmp_path, monkeypatch):
    import threading

    from spacedive import broker

    b, log = pill_buddy(tmp_path, monkeypatch, None)
    try:
        ap = broker.KeyApprover(lambda t: None, lambda: None, timeout_s=3, countdown=b)
        threading.Timer(0.2, lambda: ap.answer_pending(True)).start()
        assert ap.ask(broker.Request("click", "Send")) is True
        time.sleep(0.1)
        assert any(m.get("cmd") == "confirm_end" for m in sent(log))  # the pill is withdrawn, not answered
    finally:
        b.close()


def test_point_sends_the_control_rect_for_the_outline(monkeypatch):
    b, out = recorder(monkeypatch)
    b.point(120, 60, "Click: Send", pid="f1", rect={"x": 100, "y": 50, "w": 40, "h": 20})
    assert out[-1] == {"cmd": "point", "x": 120, "y": 60, "label": "Click: Send", "id": "f1",
                       "rect": [100.0, 50.0, 40.0, 20.0]}
    b.point(1, 2)
    assert "rect" not in out[-1]


def test_companion_states_by_name(monkeypatch):
    b, out = recorder(monkeypatch)
    for s in buddy.COMPANION_STATES:
        assert b.companion(s, "x") is True
    assert [m["state"] for m in out] == list(buddy.COMPANION_STATES)
    assert b.companion("dancing") is False and len(out) == len(buddy.COMPANION_STATES)


def test_took_over_stays_paused_instead_of_done(monkeypatch):
    b, out = recorder(monkeypatch)
    b.phase = "working"
    b.pause()
    assert any(m.get("cmd") == "companion" and m["state"] == "paused" and m["text"] for m in out)
    b.finish("You took over.")
    assert out[-1] == {"cmd": "dismiss"}  # no green check mark right after you took the mouse back
    b._paused_at = -1e9
    b.phase = "working"
    b.finish("Sent.")
    assert out[-1]["cmd"] == "done"


def test_state_messages_follow_listen_think_work_done(monkeypatch):
    """The stream the companion reads its states from (CompanionBridge.swift)."""
    b, out = recorder(monkeypatch)
    b.state("listening", "open gm")
    b.state("thinking")
    b.begin("open gmail")
    b.finish("Done.")
    cmds = [m["cmd"] for m in out]
    assert cmds.index("listen_start") < cmds.index("listen_end") < cmds.index("working") < cmds.index("done")
    assert {"cmd": "state", "state": "listening"} in out and {"cmd": "state", "state": "processing"} in out
    assert any(m["cmd"] == "working" and m["task"] and m["text"] == "Opening gmail" for m in out)
    b2, out2 = recorder(monkeypatch)
    b2.phase = "working"
    b2.finish("Couldn't find the Send button. Tried twice.", failed=True)
    assert out2[-1] == {"cmd": "error", "text": "Couldn't find the Send button."}


def test_circle_while_talking_becomes_task_context(tmp_path, monkeypatch):
    monkeypatch.delenv("SPACEDIVE_CIRCLE", raising=False)
    b, log = pill_buddy(tmp_path, monkeypatch, None)
    try:
        assert b.circle_start() is True and b.circle_end() is True
        for _ in range(100):
            if b.last_circle:
                break
            time.sleep(0.02)
        c = b.circled()
        assert c and (c["x"], c["y"], c["w"], c["h"]) == (300.0, 200.0, 160.0, 90.0) and c["points"] == 64
        assert b.circled() is None  # used once
        assert "x=300, y=200, width=160, height=90" in buddy.circle_note(c)
        assert [m["cmd"] for m in sent(log) if m["cmd"].startswith("circle")] == ["circle_start", "circle_end"]
    finally:
        b.close()


def test_no_loop_and_stale_circles_give_nothing():
    b = buddy.Buddy(exe=Path("/nonexistent"))
    b.dispatch(json.dumps({"event": "circle", "x": 1, "y": 2, "w": 30, "h": 40}))
    assert b.circled(consume=False)
    b.dispatch(json.dumps({"event": "circle", "none": True}))  # released without a closed loop
    assert b.circled() is None
    b.dispatch(json.dumps({"event": "circle", "x": 1, "y": 2, "w": 30, "h": 40}))
    b.last_circle["at"] -= 60
    assert b.circled() is None
    assert buddy.circle_note(None) == ""


def test_circle_select_can_be_turned_off(monkeypatch):
    b, out = recorder(monkeypatch)
    b.proc = type("P", (), {"poll": lambda self: None})()
    monkeypatch.setenv("SPACEDIVE_CIRCLE", "0")
    assert b.circle_start() is False and out == []
    b.proc = None


def test_task_goal_carries_the_circled_region(monkeypatch):
    from spacedive import main as jmain

    class B:
        def circled(self):
            return {"x": 10, "y": 20, "w": 30, "h": 40, "at": time.monotonic()}

    monkeypatch.setattr(buddy, "get", lambda: B())
    g = jmain._with_circle("summarize this")
    assert g.startswith("summarize this\n(") and "x=10, y=20, width=30, height=40" in g
    monkeypatch.setattr(buddy, "get", lambda: type("N", (), {"circled": lambda self: None})())
    assert jmain._with_circle("summarize this") == "summarize this"


def test_swift_companion_hears_every_message():
    bridge = (ROOT / "apps/mac/buddy/CompanionBridge.swift").read_text()
    for cmd in ("point", "listen_start", "level", "listen_end", "state", "working", "working_clear", "done", "error",
                "dismiss", "companion", "confirm", "confirm_end", "circle_start", "circle_end"):
        assert f'case "{cmd}"' in bridge, cmd
    main = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert "companionObserve(cmd, msg, manager: manager)" in main and '"confirm", "circle"' in main
    model = (ROOT / "apps/mac/buddy/Companion.swift").read_text()
    for s in buddy.COMPANION_STATES:
        assert f'= "{s}"' in model, s  # Swift names its own cases; the raw value is the name Python sends
    assert "answerConfirm(false) }  // running out means no" in model  # never yes by itself
    views = (ROOT / "apps/mac/buddy/CompanionViews.swift").read_text()
    assert "design: .monospaced" not in views  # digits are tabular, not a mono face
