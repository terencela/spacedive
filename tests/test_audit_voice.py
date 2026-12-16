"""Voice audit fixes: sentence-streamed speech, text cleaned for the ear, 4 s cloud timeout with a session-wide
fallback, one app log + `spacedive log`, doctor voice advice, Whisper `-l auto` + ghost words, Esc twice never quits.

No sound is played, no microphone is opened, no permission is asked: afplay / say / whisper-server are fakes.
"""
from __future__ import annotations

import json
import re
import threading
import time

import httpx
import pytest

from spacedive import applog, control
from spacedive.voice import speech_text, stt, talk, tts


# ------------------------------------------------------------------ fakes


class Proc:
    """Stand-in for afplay / say. Ends when told to (or right away with auto_end)."""

    started: list["Proc"] = []
    auto_end = False

    def __init__(self, args, **kw):
        self.args = list(args)
        self.t = time.perf_counter()
        self.alive = not Proc.auto_end
        if args and args[0] in ("afplay", "say"):
            Proc.started.append(self)

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False

    def wait(self, timeout=None):
        self.alive = False
        return 0


@pytest.fixture
def quiet(monkeypatch, tmp_path):
    """No hosted key, no real engines, no real processes, cache in a temp folder."""
    for k in ("SPACEDIVE_TTS", "AUTODO_TTS", "SPACEDIVE_TTS", "TTS_ENGINE", "SPACEDIVE_VOICE", "AUTODO_VOICE", "SPACEDIVE_VOICE",
              "SPACEDIVE_TALK", "AUTODO_TALK", "SPACEDIVE_TALK", "TTS_VOICE", "TTS_VOICE_DE", "SPACEDIVE_LOCAL",
              "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "")
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(tts, "kokoro_available", lambda: False)
    monkeypatch.setattr(tts, "piper_bin", lambda: None)
    monkeypatch.setattr(tts.Speaker, "_prewarm", lambda self: None)
    monkeypatch.setattr(tts.Speaker, "_warm_kokoro", lambda self: None)
    monkeypatch.setattr(tts.subprocess, "Popen", Proc)
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Zoe (Premium)")
    monkeypatch.setattr(tts, "say_voice_for_lang", lambda lang: "Zoe (Premium)")
    Proc.started, Proc.auto_end = [], False
    talk.last_route = None
    return tmp_path


@pytest.fixture
def kokoro(quiet, monkeypatch):
    """Kokoro on: every sentence takes `delay[text]` seconds to make (default 0.01 s)."""
    made, delay = [], {}

    def fake(text, path, speed=1.0, lang="en"):
        time.sleep(delay.get(text, 0.01))
        made.append((text, time.perf_counter()))
        path.write_bytes(b"RIFF")
        return path

    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    monkeypatch.setattr(tts, "kokoro_synthesize", fake)
    return made, delay


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------------------ 1. sentence-streamed speech


def test_first_sentence_plays_while_the_rest_is_made(kokoro):
    made, delay = kokoro
    second = "The second sentence is long enough that it is never merged with the one after it."
    delay[second] = 0.6
    sp = tts.Speaker(enabled=True)
    t0 = time.perf_counter()
    est = sp.say(f"The weather is sunny. {second} And a third one here, also long enough to stand on its own feet.")
    took = time.perf_counter() - t0
    assert est > 0 and took < 0.4 and sp.first_sound_s < 0.4  # first sound well under 0.4 s
    assert [p.args[0] for p in Proc.started] == ["afplay"]  # sentence 1 is playing ...
    assert len(made) == 1  # ... before sentence 2 is made
    assert sp.speaking()
    assert wait_for(lambda: len(made) == 3)  # the rest is made while sentence 1 plays
    assert len(Proc.started) == 1  # nothing overlaps: sentence 2 waits for sentence 1 to end
    Proc.started[0].alive = False
    assert wait_for(lambda: len(Proc.started) == 2)
    Proc.started[1].alive = False
    assert wait_for(lambda: len(Proc.started) == 3)
    Proc.started[2].alive = False
    assert wait_for(lambda: not sp.speaking())


def test_interrupt_stops_the_rest_of_the_reply(kokoro):
    sp = tts.Speaker(enabled=True)
    sp.say("One sentence here. Two sentences here, a bit longer than that. Three sentences here, also longer.")
    sp.interrupt()
    assert Proc.started[0].alive is False
    time.sleep(0.15)
    assert len(Proc.started) == 1 and not sp.speaking()


def test_say_stream_starts_before_the_reply_is_written(kokoro):
    made, _ = kokoro
    sp = tts.Speaker(enabled=True)
    Proc.auto_end = True
    gate = threading.Event()
    seen = []

    def tokens():
        for t in ["The answer ", "is ", "forty two. ", "Here is ", "why: "]:
            yield t
        seen.append(len(Proc.started))  # how many clips had started before the model wrote the rest
        gate.wait(2)
        yield "it is a joke from a book."

    est = sp.say_stream(tokens())
    assert est > 0
    assert Proc.started[0].args[0] == "afplay"
    gate.set()
    assert wait_for(lambda: len(made) == 2 and len(Proc.started) == 2)
    assert seen == [1]
    assert [m[0] for m in made] == ["The answer is forty two.", "Here is why: it is a joke from a book."]


def test_say_stream_respects_the_talk_policy(kokoro):
    sp = tts.Speaker(enabled=True)
    assert sp.say_stream(iter(["Opening Safari."]), kind="chatter") == 0.0
    assert sp.say_stream(iter(["Working on it."]), kind="action") == 0.0
    assert Proc.started == []


def test_say_engine_speaks_the_whole_cleaned_reply_in_one_process(quiet):
    sp = tts.Speaker(enabled=True, engine="say")
    sp.say("**Done.** It is 5 km away. See https://maps.example.com/x 🎉")
    assert len(Proc.started) == 1
    args = Proc.started[0].args
    assert args[:3] == ["say", "-v", "Zoe (Premium)"]
    assert args[-1] == "Done. It is 5 kilometres away. See a link."


def test_talk_policy_unchanged(quiet):
    sp = tts.Speaker(enabled=True, engine="say")
    assert sp.say("Opening Safari.", kind="action") == 0.0
    assert sp.say("Ready.", kind="chatter") == 0.0
    assert sp.say("I couldn't find it.", kind="fail") > 0
    assert sp.say("Shall I send it?", kind="ask") > 0


def test_never_a_robotic_voice(quiet, monkeypatch):
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Daniel")
    sp = tts.Speaker(enabled=True, engine="say")
    assert sp.say("It is 7 o'clock. And sunny.", kind="answer") == 0.0
    assert Proc.started == []


# ------------------------------------------------------------------ 2. text cleaned for the ear


@pytest.mark.parametrize("raw,lang,heard", [
    ("## Weather\n**Sunny** and *warm*.", "en", "Weather. Sunny and warm."),
    ("Read [the guide](https://example.com/guide) first.", "en", "Read the guide first."),
    ("Details: https://example.com/a?b=1&c=2.", "en", "Details: a link."),
    ("Mehr unter www.sbb.ch/fahrplan.", "de", "Mehr unter ein Link."),
    ("All done 🎉✅👍", "en", "All done."),
    ("Run this:\n```bash\nrm -rf build\n```\nThen press `Enter`.", "en", "Run this: Then press Enter."),
    ("Type `git log --oneline -10 | head` now.", "en", "Type now."),
    ("Order 123456789 is shipped.", "en", "Order is shipped."),
    ("Ticket a1b2c3d4e5f6a7 and id 123e4567-e89b-12d3-a456-426614174000 closed.", "en", "Ticket and id closed."),
    ("It has 1,234,567 rows.", "en", "It has 1,234,567 rows."),
    ("Drive 12 km at 80 km/h, 3 h total, 21 °C, 40% chance.", "en",
     "Drive 12 kilometres at 80 kilometres per hour, 3 hours total, 21 degrees Celsius, 40 percent chance."),
    ("1 km and 5 min and 250 ms and 2 GB.", "en", "1 kilometre and 5 minutes and 250 milliseconds and 2 gigabytes."),
    ("Noch 3 h und 25 min, 1 km bis Bern, 21 °C.", "de", "Noch 3 Stunden und 25 Minuten, 1 Kilometer bis Bern, 21 Grad Celsius."),
    ("It costs $5 — cheap.", "en", "It costs 5 dollars, cheap."),
    ("- Mail\n- Notes\n1. Calendar", "en", "Mail. Notes. Calendar."),
    ("| a | b |\n|---|---|\n| 1 | 2 |", "en", "a b. 1 2."),
])
def test_clean_for_speech(raw, lang, heard):
    assert speech_text.clean(raw, lang) == heard


def test_nothing_to_say_is_silent(quiet):
    assert speech_text.clean("```\ncode only\n```", "en") == ""
    assert speech_text.clean("🎉🎉", "en") == ""
    sp = tts.Speaker(enabled=True, engine="say")
    assert sp.say("```py\nprint(1)\n```", kind="answer") == 0.0
    assert Proc.started == []


def test_sentences_first_is_short_and_abbreviations_hold():
    parts = speech_text.sentences("Yes. It is e.g. Dr. Smith at 3.5 km. Short. Also short. Fine.")
    assert parts[0] == "Yes."
    assert parts[1:] == ["It is e.g. Dr. Smith at 3.5 km. Short. Also short. Fine."]  # later short pieces merge
    long = "word " * 120
    assert all(len(p) <= speech_text.CHUNK for p in speech_text.sentences(long.strip() + "."))


def test_sentence_stream_waits_for_code_blocks_to_close():
    st = speech_text.SentenceStream("en")
    out = []
    for tok in ["Here. ", "Look ```", "a. b. c", "``` done. ", "End"]:
        out += st.feed(tok)
    out += st.close()
    assert out == ["Here.", "Look done.", "End."]


# ------------------------------------------------------------------ 3. cloud timeout → on-device for the session


def slow_client(delay: float, calls: list):
    def handler(req):
        calls.append(str(req.url))
        time.sleep(delay)
        return httpx.Response(200, content=b"ID3")

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_cloud_timeout_falls_back_for_that_sentence_then_rests(kokoro, monkeypatch):
    monkeypatch.setattr(tts, "CLOUD_TIMEOUT", 0.2)
    monkeypatch.setattr(tts, "CLOUD_STRIKES", 2)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-secret-key-123456")
    sp = tts.Speaker(enabled=False)
    assert sp.engines[:2] == ["elevenlabs", "kokoro"]
    calls = []
    sp.http = slow_client(2.0, calls)
    t0 = time.perf_counter()
    engine, path = sp.render("Hello there.", "en")
    assert time.perf_counter() - t0 < 1.0  # never hangs: 0.2 s + grace
    assert engine == "kokoro" and path is not None
    assert not sp.resting("elevenlabs")  # one slow sentence does not turn the voice off
    sp.render("Something else.", "en")
    assert len(calls) == 2  # tried again on the next sentence
    assert sp.resting("elevenlabs") and "elevenlabs" not in sp.failed  # two in a row: it rests, not off for good
    sp.render("And a third.", "en")
    assert len(calls) == 2
    log = applog.log_path().read_text()
    assert re.search(r"ERROR tts: elevenlabs timed out after 0.2 s; kokoro speaks this sentence", log)
    assert re.search(r"ERROR tts: elevenlabs timed out after 0.2 s 2 times in a row; using kokoro for 60 s", log)
    assert "xi-secret-key-123456" not in log


def test_cloud_voice_comes_back_after_its_rest(kokoro, monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "CLOUD_STRIKES", 1)
    monkeypatch.setattr(tts, "CLOUD_REST_S", 0.05)
    sp = tts.Speaker(enabled=False)
    state = {"ok": False}
    sp.http = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=b"ID3") if state["ok"] else httpx.Response(503, content=b"busy")))
    assert sp.render("One.", "en")[0] == "kokoro"
    assert sp.resting("elevenlabs")
    time.sleep(0.08)
    state["ok"] = True
    assert sp.render("Two.", "en")[0] == "elevenlabs"


def test_refused_key_turns_the_cloud_voice_off_for_the_session(kokoro, monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    sp = tts.Speaker(enabled=False)
    calls = []

    def handler(r):
        calls.append(1)
        return httpx.Response(401, content=b"bad key")

    sp.http = httpx.Client(transport=httpx.MockTransport(handler))
    assert sp.render("One.", "en")[0] == "kokoro"
    assert sp.render("Two.", "en")[0] == "kokoro"
    assert len(calls) == 1 and sp.failed == {"elevenlabs"}


def test_cloud_error_falls_back(kokoro, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-abcdefghijklmnop")
    sp = tts.Speaker(enabled=False, engine="openrouter")
    sp.engines = ["openrouter", "kokoro", "say"]
    sp.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, content=b"boom")))
    assert sp.render("Hallo", "en")[0] == "kokoro"
    assert sp.failed == set() and not sp.resting("openrouter")  # a server error: the next sentence tries it again
    out = capsys.readouterr().out
    assert "sk-or-v1-abcdefghijklmnop" not in out and "sk-or-v1-abcdefghijklmnop" not in applog.log_path().read_text()


def test_elevenlabs_uses_the_flash_stream_endpoint(quiet, monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    sp = tts.Speaker(enabled=False, engine="elevenlabs")
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, content=b"ID3-stream")

    sp.http = httpx.Client(transport=httpx.MockTransport(handler))
    engine, path = sp.render("Ciao a tutti.", "it")
    assert engine == "elevenlabs" and path.read_bytes() == b"ID3-stream"
    assert seen[0].url.path.endswith("/stream") and seen[0].url.params["output_format"] == "mp3_22050_32"
    assert json.loads(seen[0].content)["model_id"] == "eleven_flash_v2_5"


def test_cloud_timeout_with_only_robotic_voice_is_caption_and_chime(quiet, monkeypatch):
    from spacedive import main

    monkeypatch.setattr(tts, "CLOUD_TIMEOUT", 0.1)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Daniel")  # basic voice only
    sp = tts.Speaker(enabled=True)
    sp.http = slow_client(1.0, [])
    dings, captions = [], []
    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "flavor", lambda s: s)
    monkeypatch.setattr(main, "ding", lambda s: dings.append(s))
    monkeypatch.setattr(main, "_caption", lambda s: captions.append(s))
    t0 = time.perf_counter()
    main.deliver(sp, "what time is it", "It is 7 o'clock.")
    assert time.perf_counter() - t0 < 1.0
    assert captions == ["It is 7 o'clock."] and len(dings) == 1 and Proc.started == []


def test_deliver_survives_a_broken_speaker(monkeypatch):
    from spacedive import main

    class Broken:
        def say(self, text, **kw):
            raise RuntimeError("audio device gone")

    dings = []
    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "flavor", lambda s: s)
    monkeypatch.setattr(main, "ding", lambda s: dings.append(s))
    monkeypatch.setattr(main, "_caption", lambda s: None)
    main.deliver(Broken(), "what is this", "A chart.")
    assert len(dings) == 1
    assert "ERROR speak: reply not spoken (RuntimeError: audio device gone)" in applog.log_path().read_text()


# ------------------------------------------------------------------ 4. one app log + `spacedive log`


LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} (ERROR|WARNING|INFO ) [\w .-]+: .+$")


def test_log_lives_in_library_logs_by_default(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_LOG_DIR", raising=False)
    monkeypatch.delenv("AUTODO_LOG_DIR", raising=False)  # the public package mirrors SPACEDIVE_* into AUTODO_* at import
    from pathlib import Path

    assert applog.log_path() == Path.home() / "Library" / "Logs" / "Spacedive" / "spacedive.log"


def test_one_error_line_format_and_no_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "elevensecretvalue42")
    applog.error("tts", "elevenlabs failed", ValueError("bad key elevensecretvalue42\nheader xi-api-key: abcdefgh123"))
    applog.error("router", "call failed with Authorization: Bearer sk-or-v1-zzzzzzzzzzzz")
    applog.info("app", "start")
    lines = (tmp_path / "spacedive.log").read_text().splitlines()
    assert len(lines) == 3 and all(LINE.match(x) for x in lines), lines
    assert "elevensecretvalue42" not in lines[0] and "abcdefgh123" not in lines[0]
    assert lines[0].endswith("ERROR tts: elevenlabs failed (ValueError: bad key *** header xi-api-key: ***)")
    assert "sk-or-v1" not in lines[1]


def test_log_rotates(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(applog, "MAX_BYTES", 400)
    monkeypatch.setattr(applog, "_logger", None)
    monkeypatch.setattr(applog, "_rotates", True)  # the app process rotates (others never do)
    for i in range(40):
        applog.info("test", f"line {i} " + "x" * 40)
    assert (tmp_path / "spacedive.log.1").exists() and not (tmp_path / "spacedive.log.4").exists()
    monkeypatch.setattr(applog, "_logger", None)


def test_spacedive_log_command(monkeypatch, tmp_path, capsys):
    import io
    import sys

    from spacedive import main

    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    for i in range(5):
        applog.info("app", f"event {i}")
    applog.error("tts", "broke")
    out = io.StringIO()
    assert applog.main(["-n", "2", "--no-follow"], out=out) == 0
    got = out.getvalue().splitlines()
    assert len(got) == 2 and got[0].endswith("event 4") and got[1].endswith("ERROR tts: broke")
    out = io.StringIO()
    applog.main(["--errors"], out=out)
    assert out.getvalue().strip().endswith("ERROR tts: broke") and "event" not in out.getvalue()
    monkeypatch.setattr(sys, "argv", ["spacedive", "log", "--path"])
    main.main()
    assert capsys.readouterr().out.strip() == str(tmp_path / "spacedive.log")


def test_follow_prints_new_lines(tmp_path):
    import io

    p = tmp_path / "spacedive.log"
    p.write_text("old\n")
    out, stop = io.StringIO(), threading.Event()
    t = threading.Thread(target=applog.follow, args=(p, out, 0.02, stop.is_set), daemon=True)
    t.start()
    time.sleep(0.08)
    with p.open("a") as f:
        f.write("new line\n")
    assert wait_for(lambda: "new line" in out.getvalue())
    stop.set()
    assert "old" not in out.getvalue()


# ------------------------------------------------------------------ 5. doctor: robotic voices only


def test_doctor_points_to_premium_voice_or_spacedive_voice(monkeypatch):
    from spacedive import doctor

    monkeypatch.delenv("SPACEDIVE_TALK", raising=False)
    monkeypatch.delenv("TTS_VOICE", raising=False)
    c = doctor.voice_check(["en"], engines=["say"], say_voice=lambda lang: "Daniel")
    assert c.status == "optional" and not c.required
    assert "robotic" in c.detail and "English" in c.detail
    assert "Premium" in c.fix and "Manage Voices" in c.fix and "spacedive voice" in c.fix
    assert "spacedive voice install kokoro" in c.fix
    ok = doctor.voice_check(["en"], engines=["say"], say_voice=lambda lang: "Zoe (Premium)")
    assert ok.status == "ok" and "Zoe (Premium)" in ok.detail


def test_doctor_voice_per_language(monkeypatch):
    from spacedive import doctor

    monkeypatch.delenv("TTS_VOICE", raising=False)
    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    c = doctor.voice_check(["en", "de"], engines=["kokoro", "say"], say_voice=lambda lang: "Anna")
    assert c.status == "optional" and "German" in c.detail and "English" not in c.detail
    assert "spacedive voice install piper" in c.fix  # Kokoro has no German
    good = doctor.voice_check(["en", "de"], engines=["elevenlabs", "say"], say_voice=lambda lang: None)
    assert good.status == "ok"


def test_doctor_render_shows_the_fix():
    from spacedive import doctor

    c = doctor.voice_check(["en"], engines=["say"], say_voice=lambda lang: "Fred")
    text = doctor.render([c], "Spacedive")
    assert "Premium" in text and "spacedive voice" in text


# ------------------------------------------------------------------ 6. Whisper: -l auto, ghost words


@pytest.mark.parametrize("text", [
    "Thank you.", "thank you", "THANK YOU!", "Thank you!!", " Thank   you . ", "Thanks for watching!",
    "[BLANK_AUDIO]", "(Music)", "[ Silence ]", "you", "You.", "Bye.",
    "Untertitel im Auftrag des ZDF, 2017", "UNTERTITEL DER AMARA.ORG-COMMUNITY", "Untertitelung des ZDF für funk, 2017",
    "Vielen Dank.", "Danke fürs Zuschauen!", "Sous-titres réalisés par la communauté d'Amara.org",
    "Sottotitoli creati dalla comunità Amara.org", "Subtítulos realizados por la comunidad de Amara.org",
    "Merci d'avoir regardé.", ".", "",
])
def test_ghost_words_dropped_whatever_case_or_punctuation(text):
    assert stt.is_ghost(text)


@pytest.mark.parametrize("text", ["open Safari", "Thank you, now open Mail", "öffne die Untertitel-Einstellungen",
                                  "ouvre Safari", "Okay", "what is on my screen?"])
def test_real_commands_kept(text):
    assert not stt.is_ghost(text)


def test_whisper_language_is_auto_unless_set(monkeypatch):
    from pathlib import Path

    from spacedive import config

    for k in ("SPACEDIVE_LANG", "AUTODO_LANG", "SPACEDIVE_LANG", "SPACEDIVE_LISTEN_LOCALE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "WHISPER_MODEL", Path("/x/ggml-large-v3-turbo.bin"))
    assert stt._whisper_language() == "auto"
    monkeypatch.setenv("SPACEDIVE_LANG", "de")
    assert stt._whisper_language() == "de"
    monkeypatch.setattr(config, "WHISPER_MODEL", Path("/x/ggml-base.en.bin"))
    assert stt._whisper_language() == "en"


def test_whisper_server_starts_with_l_auto_and_filters_ghosts(monkeypatch, tmp_path):
    from spacedive import config

    model = tmp_path / "ggml-small.bin"
    model.write_bytes(b"x")
    monkeypatch.setattr(config, "WHISPER_MODEL", model)
    started = []

    class FakePopen:
        def __init__(self, args, **kw):
            started.append(args)

        def poll(self):
            return None

    monkeypatch.setattr(stt.shutil, "which", lambda name: "/fake/whisper-server")
    monkeypatch.setattr(stt.subprocess, "Popen", FakePopen)
    ws = stt.WhisperServer(port=1)
    alive = iter([False, True])
    monkeypatch.setattr(ws, "_alive", lambda: next(alive, True))
    monkeypatch.setattr(ws, "_warm_up", lambda: None)
    ws.start()
    args = started[0]
    assert args[args.index("-l") + 1] == "auto"

    replies = iter(["Untertitel im Auftrag des ZDF, 2017", "THANK YOU!", "Open Safari."])
    ws.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"text": next(replies)})))
    import numpy as np

    pcm = np.zeros(1600, dtype=np.float32)
    assert [ws.transcribe(pcm) for _ in range(3)] == ["", "", "Open Safari."]


# ------------------------------------------------------------------ 7. Esc twice never quits


def test_esc_twice_within_window_never_quits():
    """People press Esc twice in every app: Spacedive must not vanish. Quit is the menu or Control-Option-Esc twice."""
    t, quit_, stop = [0.0], threading.Event(), []
    key = control.StopKey(on_stop=lambda: stop.append(1), on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6)
    assert key.esc_pressed() is False
    t[0] = 0.5
    assert key.esc_pressed() is False
    assert not quit_.wait(0.05) and stop == []


def test_esc_slow_or_single_does_not_quit():
    t, quit_ = [0.0], threading.Event()
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6)
    key.esc_pressed()
    t[0] = 0.7
    assert key.esc_pressed() is False  # too slow: starts over
    t[0] = 5.0
    assert key.esc_pressed() is False
    t[0] = 9.0
    assert key.esc_pressed() is False
    assert not quit_.wait(0.05)


def test_old_double_tap_window_is_not_enough_any_more():
    """The talk key no longer quits (a double tap did); the Esc-twice window is a setting."""
    import inspect

    from spacedive import main

    src = inspect.getsource(main.run_option_space)
    assert "DoubleTap" not in src and "double_tap" not in src


def test_quit_window_setting(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_QUIT_WINDOW", raising=False)
    assert control.quit_window() == 0.6
    monkeypatch.setenv("SPACEDIVE_QUIT_WINDOW", "0.8")
    assert control.quit_window() == 0.8
    monkeypatch.setenv("SPACEDIVE_QUIT_WINDOW", "9")
    assert control.quit_window() == 2.0
    monkeypatch.setenv("SPACEDIVE_QUIT_WINDOW", "x")
    assert control.quit_window() == 0.6


def test_plain_esc_only():
    ctrl, opt, cmd, shift = 1 << 18, 1 << 19, 1 << 20, 1 << 17
    assert control.StopKey.plain_esc(53, 0) and control.StopKey.plain_esc(53, shift)
    assert not control.StopKey.plain_esc(53, ctrl | opt)  # that is the stop-task combination
    assert not control.StopKey.plain_esc(53, cmd | opt)  # Force Quit stays macOS's
    assert not control.StopKey.plain_esc(12, 0)


def test_a_remark_answered_out_loud_is_spoken_not_only_shown(monkeypatch):
    """Holding the talk key and saying a tongue twister (no question word): the answer is an answer, so the
    default mode speaks it."""
    from spacedive.brain import providers
    from spacedive.modes import answer
    from spacedive.voice import talk

    monkeypatch.delenv("SPACEDIVE_TALK", raising=False)
    monkeypatch.delenv("AUTODO_TALK", raising=False)
    monkeypatch.delenv("SPACEDIVE_TALK", raising=False)
    monkeypatch.setattr(providers, "chat", lambda *a, **k: ("Bless your tongue, that was quick.", {}, "m"))
    said = "Peter Piper picked a peck of pickled peppers"
    talk.last_route = "ignore"
    reply = answer.handle(said)
    assert reply == "Bless your tongue, that was quick."
    kind = talk.kind_for(said, reply)
    assert kind == "answer" and talk.allowed(kind)
