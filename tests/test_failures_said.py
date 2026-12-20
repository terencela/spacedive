"""Failures are said in plain words, a stop is a stop (not a failure), and every reply leaves one log line."""
from __future__ import annotations

import httpx

from spacedive import applog, control, lang, main


def _http_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))


def test_no_network_is_named(monkeypatch):
    monkeypatch.setattr(lang, "current", lambda: "en")
    line = main.failure_line(httpx.ConnectError("no route"))
    assert line and "reach the model" in line


def test_busy_model_is_named(monkeypatch):
    monkeypatch.setattr(lang, "current", lambda: "en")
    assert "busy" in (main.failure_line(_http_error(429)) or "")


def test_refused_key_gets_the_key_line(monkeypatch):
    monkeypatch.setattr(main, "key_problem", lambda e, check=None: "OpenRouter key: out of credits.")
    assert main.failure_line(_http_error(402)) == "OpenRouter key: out of credits."


def test_unknown_errors_keep_the_generic_line():
    assert main.failure_line(ValueError("boom")) is None


class _Agent:
    def __init__(self, exc):
        self.exc, self.cancel = exc, __import__("threading").Event()
        self.state = {"status": "ready"}
        self.on_plan = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self):
        raise self.exc
        yield  # pragma: no cover


def _run_with(monkeypatch, exc):
    from spacedive import prep
    from spacedive.act import agent as agent_mod

    monkeypatch.setattr(main, "ding", lambda s: None)
    monkeypatch.setattr(main, "TASK_DRIVER", "desktop")
    monkeypatch.setattr(prep, "shared_desktop", lambda: object())
    monkeypatch.setattr(agent_mod, "Agent", lambda goal, desktop=None, on_step=None: _Agent(exc))
    monkeypatch.setattr(lang, "current", lambda: "en")
    control.new_task()
    return main._run_task("delete the old invoices")


def test_a_stop_mid_step_says_stopped_not_failed(monkeypatch):
    from spacedive.act import synth

    reply = _run_with(monkeypatch, synth.Stopped("stopped before this input event went out"))
    assert reply == "Stopped." and not main._failed(reply)


def test_no_network_mid_task_is_named(monkeypatch):
    reply = _run_with(monkeypatch, httpx.ConnectError("offline"))
    assert "reach the model" in reply


def test_every_reply_leaves_one_turn_line(monkeypatch):
    monkeypatch.setattr(main, "FEEDBACK", "ding")
    monkeypatch.setattr(main, "ding", lambda s: None)
    monkeypatch.setattr(main, "_caption", lambda s: None)
    main.deliver(None, "what time is it", "It is 7 o'clock.")
    log = applog.log_path().read_text()
    assert "turn: heard 'what time is it' -> \"It is 7 o'clock.\"" in log and "not spoken" in log


def test_stop_with_nothing_running_shows_nothing(monkeypatch):
    from spacedive.pointer import buddy

    shown, said = [], []
    monkeypatch.setattr(main.OVERLAY, "set", lambda *a, **k: shown.append(a), raising=False)

    class _Buddy:
        available = True

        def companion(self, state, text=""):
            said.append((state, text))
            return True

    monkeypatch.setattr(buddy, "get", lambda: _Buddy())
    monkeypatch.setattr(control, "cancel_task", lambda: 0)
    monkeypatch.setattr(control, "task_active", lambda: False)
    main.stop_task()
    assert shown == [] and said == []
    monkeypatch.setattr(control, "task_active", lambda: True)
    monkeypatch.setattr(lang, "current", lambda: "en")
    main.stop_task()
    assert said == [("paused", "Stopped")]  # the quiet paused look, never a red error
    assert shown == []


def test_esc_hushes_the_voice_and_every_stop_silences_it(monkeypatch):
    class _Speaker:
        def __init__(self):
            self.talking, self.hushed = True, 0

        def speaking(self):
            return self.talking

        def interrupt(self):
            self.hushed += 1
            self.talking = False

    sp = _Speaker()
    monkeypatch.setattr(main, "_SPEAKER", [sp])
    monkeypatch.setattr(control, "task_active", lambda: False)
    stops = []
    check = control.esc_stops(lambda: stops.append(1), running=lambda: False, speaking=main._speaking, hush=main._hush)
    assert check() is True and sp.hushed == 1 and stops == []  # only talking: Esc hushes, nothing stops
    assert check() is False  # quiet and idle: the Esc goes to the app in front
    main._SPEAKER[0] = None
    main._hush()  # no speaker yet: harmless
    assert main._speaking() is False


def test_a_stopped_command_says_nothing_after_the_stop():
    import inspect

    src = inspect.getsource(main.run_option_space)
    assert "if not control.cancelled():" in src  # a stopped command's reply is not spoken
    assert 'session["armed_until"] = 0.0' in src and "on_stop.append(_stopped)" in src  # Stop drops a pending sentence


def test_a_failed_transcription_keeps_the_loop_listening():
    class _Broken:
        def transcribe(self, pcm):
            raise ConnectionError("no network")

    class _Fine:
        def transcribe(self, pcm):
            return None

    assert main._transcribe(_Broken(), b"x") == ""
    assert main._transcribe(_Fine(), b"x") == ""


def test_provider_trouble_is_said_plainly_every_time(monkeypatch):
    from spacedive.brain import providers

    monkeypatch.setattr(lang, "current", lambda: "en")
    err = providers.ProviderError("Codex is not signed in. Run codex login.")
    assert main.failure_line(err) == "Codex is not signed in. Run codex login."
    assert main.failure_line(err) == "Codex is not signed in. Run codex login."  # the second command hears it too
    assert main.failure_line(ValueError("odd")) is None
