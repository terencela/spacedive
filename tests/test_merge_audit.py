"""Seams between the six branches merged on 15 Dec 2026 (adversarial audit). Fakes only: no mic, no audio,
no UI, no real app, no key."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from spacedive import amend, applog, broker, control, settings
from spacedive.act import drag

# ------------------------------------------------------------------ Esc: the agent's own Esc never stops the task


def test_agent_escape_via_system_events_does_not_count_as_the_persons_esc(monkeypatch):
    """actions.press('escape') goes through System Events, so the tap sees System Events' pid, not ours.
    Those presses must not stop the task the agent itself is running."""
    from spacedive.act import actions

    monkeypatch.setattr(actions, "_osascript", lambda script: "")
    quit_, stopped = threading.Event(), threading.Event()
    t = [100.0]
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6,
                          on_esc=control.esc_stops(stopped.set, running=lambda: True))
    system_events_pid = 4242
    actions.press("escape", times=2)  # the agent dismisses two popups
    assert key.plain_esc_event(system_events_pid, repeat=False) is False
    t[0] += 0.1
    assert key.plain_esc_event(system_events_pid, repeat=False) is False
    assert not stopped.wait(0.05)
    # The user's own Esc still stops the task; Esc twice stops it too and never quits.
    time.sleep(control.OWN_ESC_S + 0.05)
    t[0] += 5
    assert key.plain_esc_event(system_events_pid, repeat=False) is True
    assert stopped.wait(1)
    t[0] += 0.2
    assert key.plain_esc_event(system_events_pid, repeat=False) is True
    assert not quit_.wait(0.05)


# ------------------------------------------------------------------ drag: the button is never left held down


def test_drag_releases_the_button_when_the_gesture_breaks():
    class Breaks(drag.RecordingSink):
        def post(self, kind, x, y):  # noqa: ANN001
            super().post(kind, x, y)
            if kind == "drag" and sum(1 for k, *_ in self.events if k == "drag") == 5:
                raise RuntimeError("event post failed")

    sink = Breaks()
    with pytest.raises(RuntimeError):
        drag.perform((0, 0), (100, 0), sink=sink, sleep=lambda s: None, mark=lambda x, y: None)
    kinds = [k for k, *_ in sink.events]
    assert kinds[1] == "down" and kinds[-1] == "up"  # released where it broke off


def test_drag_releases_the_button_on_ctrl_c():
    sink = drag.RecordingSink()
    calls = [0]

    def sleep(s):  # noqa: ANN001
        calls[0] += 1
        if calls[0] == 4:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        drag.perform((0, 0), (100, 0), sink=sink, sleep=sleep, mark=lambda x, y: None)
    assert sink.events[-1][0] == "up"


# ------------------------------------------------------------------ TTS: interrupt vs the sentence pipeline


class _Proc:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self):  # noqa: ANN201
        return 0 if self.terminated else None

    def wait(self):  # noqa: ANN201
        return 0

    def terminate(self) -> None:
        self.terminated = True


def _speaker(monkeypatch):
    from spacedive.voice import talk, tts

    monkeypatch.setattr(talk, "allowed", lambda kind: True)
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.enabled, sp.rate, sp.proc, sp.last_engine, sp.level_sink = True, 180, None, "kokoro", None
    sp.failed, sp.first_sound_s, sp._errors, sp._gen, sp._pipe, sp._pipe_gen = set(), None, {}, 0, None, -1
    sp._lock = threading.Lock()
    return sp


def test_barge_in_while_the_first_sentence_is_being_made_keeps_it_quiet(monkeypatch, tmp_path):
    """A hosted voice takes up to 4 s for the first sentence. The talk key pressed meanwhile (interrupt) must win:
    the reply may not start playing over the user's next sentence."""
    from spacedive.voice import tts

    sp = _speaker(monkeypatch)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")

    def slow_clip(text, lang):  # noqa: ANN001
        sp.interrupt()  # the user pressed the talk key while this was being made
        return tts.Clip("kokoro", wav, "", text)

    sp.clip = slow_clip  # type: ignore[method-assign]
    started = []
    monkeypatch.setattr(tts.subprocess, "Popen", lambda *a, **k: started.append(a[0]) or _Proc())
    sp.say("The file is saved.", wait=True)
    assert started == []


def test_interrupt_racing_the_next_sentence_start_stops_it(monkeypatch, tmp_path):
    """The pipeline checked the generation, then started afplay; an interrupt() between the two terminated the old
    process only, and the next sentence played on after the barge-in."""
    from spacedive.voice import tts

    sp = _speaker(monkeypatch)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    gen = sp._gen
    entered, release = threading.Event(), threading.Event()
    procs: list[_Proc] = []

    def popen(*a, **k):  # noqa: ANN001, ANN202
        entered.set()
        release.wait(2)  # afplay is starting …
        p = _Proc()
        procs.append(p)
        return p

    monkeypatch.setattr(tts.subprocess, "Popen", popen)
    player = threading.Thread(target=sp._play, args=(tts.Clip("kokoro", wav, "", "Next."), gen))
    player.start()
    assert entered.wait(2)
    barge = threading.Thread(target=sp.interrupt)  # … and the user talks over it right then
    barge.start()
    time.sleep(0.1)
    release.set()
    player.join(2)
    barge.join(2)
    assert all(p.terminated for p in procs), "a sentence kept playing after interrupt()"


def test_streamed_reply_whose_first_sentence_cleans_to_nothing_is_still_spoken(monkeypatch):
    sp = _speaker(monkeypatch)
    spoken: list[str] = []

    def fake_speak(first, rest, lang, wait, whole, start=None):  # noqa: ANN001
        spoken.extend([first, *rest])
        return 1.0

    sp._speak = fake_speak  # type: ignore[method-assign]
    sp.say_stream(iter(["👍. ", "The file is saved. ", "Anything else?"]))
    assert "The file is saved." in spoken and "Anything else?" in spoken


# ------------------------------------------------------------------ amend: a correction is never silently dropped


def test_correction_arriving_while_done_is_decided_is_not_lost(monkeypatch):
    from spacedive.act import agent as loop
    from tests.test_amend import compose, decision, make_agent

    amend.reset()
    try:
        monkeypatch.setattr(loop, "choose", Mock(return_value=decision("DONE", "DONE", target=None)))
        screen = compose()
        a = make_agent("draft a new email", [screen, screen])
        a.command("predict")
        said: list = []

        def fresh(*_a, **_k):  # the listener thread delivers a sentence right after the waiting() check
            if not said:
                said.append(amend.intercept("write it to Andrew"))
            return True

        a.desktop.fresh = Mock(side_effect=fresh)
        a.command("act", {"fingerprint": screen["fingerprint"]})
        if said[0] == "amended":  # it was told it was passed on: then the task must not end without it
            assert a.state["status"] == "ready"
            a.desktop.fresh = Mock(return_value=True)
            a.command("predict")
            assert "write it to Andrew" in a.state["goal"]
        else:  # or it was not taken, and runs as a new command
            assert said[0] is None
    finally:
        amend.reset()


# ------------------------------------------------------------------ settings: concurrent writers


def test_concurrent_settings_writes_do_not_lose_changes(tmp_path, monkeypatch):
    """The Settings window runs one `settings set` process per change; two quick changes ran at once and the
    later write dropped the earlier one."""
    env = tmp_path / ".env"
    env.write_text("# Spacedive\n")
    real = Path.read_text

    def slow_read(self, *a, **k):  # noqa: ANN001, ANN202
        out = real(self, *a, **k)
        if self == env:
            time.sleep(0.05)  # widen the read → write window
        return out

    monkeypatch.setattr(Path, "read_text", slow_read)
    names = [f"SPACEDIVE_T{i}" for i in range(6)]
    threads = [threading.Thread(target=settings.write_env, args=({n: "1"}, env)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    monkeypatch.setattr(Path, "read_text", real)
    got = settings.read_env(env)
    assert all(got.get(n) == "1" for n in names), got
    assert (env.stat().st_mode & 0o777) == 0o600


# ------------------------------------------------------------------ live mode: a drag onto the Trash asks


def test_live_drag_onto_the_trash_asks_first():
    from spacedive.live.tools import ToolBox

    hands = Mock()
    hands.front_app.return_value = "Finder"
    hands.element_center.side_effect = lambda eid: (900.0, 900.0) if eid == "trash" else (100.0, 100.0)
    hands.describe_at.side_effect = lambda x, y: "Trash" if x > 500 else "Report.pdf"
    asked: list[broker.Request] = []

    class Rec:
        def ask(self, req):  # noqa: ANN001
            asked.append(req)
            return False

    broker.use(broker.Broker(Rec(), None, policy="risky"))
    try:
        out = ToolBox(hands).run("drag", {"from_element": "file", "to_element": "trash"})
    finally:
        broker.use(broker.Broker(broker.AutoApprover(True), None, policy="risky"))
    assert asked and asked[0].kind == "drag"
    assert out.get("declined") and not hands.drag.called, out


# ------------------------------------------------------------------ the app log hides ElevenLabs keys


def test_log_hides_an_elevenlabs_key_that_is_not_in_the_environment(monkeypatch):
    key = "sk_" + "0123456789abcdef" * 3
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert key not in applog.redact(f"elevenlabs said 401 for key {key}")
    assert key not in applog.line("tts", "failed", ValueError(f"bad key {key}"))
