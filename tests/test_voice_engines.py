"""How Spacedive talks back: engine choice, local-mode block, language routing, cache, install, CLI.

Stand-ins for macOS `say`/`afplay` and for the models. Two LIVE checks at the end: OpenRouter speech
(skipped without OPENROUTER_API_KEY) and Kokoro on this Mac (skipped without the model files).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

from spacedive.voice import manage, tts

ENGINE_VARS = ("SPACEDIVE_TTS", "AUTODO_TTS", "SPACEDIVE_TTS", "TTS_ENGINE", "SPACEDIVE_VOICE", "AUTODO_VOICE", "SPACEDIVE_VOICE",
               "SPACEDIVE_LOCAL", "AUTODO_LOCAL", "SPACEDIVE_OPENROUTER_VOICE", "SPACEDIVE_TALK", "AUTODO_TALK", "SPACEDIVE_TALK",
               "TTS_VOICE", "TTS_VOICE_DE")


@pytest.fixture
def clean(monkeypatch, tmp_path):
    """No engine set, not local, no keys, nothing installed, cache in a temp folder."""
    for v in ENGINE_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "")
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(tts, "KOKORO_DIR", tmp_path / "kokoro")
    monkeypatch.setattr(tts, "PIPER_DIR", tmp_path / "piper")
    monkeypatch.setattr(tts, "PIPER_TOOLS", tmp_path / "tools")
    monkeypatch.setattr(tts, "kokoro_available", lambda: False)
    monkeypatch.setattr(tts, "piper_bin", lambda: None)
    monkeypatch.setattr(tts.Speaker, "_prewarm", lambda self: None)
    monkeypatch.setattr(tts.Speaker, "_warm_kokoro", lambda self: None)
    return tmp_path


def piper_with(monkeypatch, tmp_path, langs):
    d = tmp_path / "piper"
    d.mkdir(exist_ok=True)
    for lang in langs:
        name = tts.PIPER_BY_LANG[lang]
        (d / f"{name}.onnx").write_bytes(b"x")
        (d / f"{name}.onnx.json").write_text("{}")
    monkeypatch.setattr(tts, "piper_bin", lambda: "/fake/piper")


# ------------------------------------------------------------------ which engine


def test_setting_names_and_priority(clean, monkeypatch):
    assert tts.configured() == "auto"
    monkeypatch.setenv("TTS_ENGINE", "say")
    assert tts.configured() == "say"
    monkeypatch.setenv("SPACEDIVE_TTS", "kokoro")
    assert tts.configured() == "kokoro"  # SPACEDIVE_TTS wins over TTS_ENGINE
    monkeypatch.delenv("SPACEDIVE_TTS")
    monkeypatch.delenv("TTS_ENGINE")
    monkeypatch.setenv("SPACEDIVE_VOICE", "on")  # on/off is about spoken replies, not the engine
    assert tts.configured() == "auto"
    monkeypatch.setenv("SPACEDIVE_VOICE", "piper")
    assert tts.configured() == "piper"
    monkeypatch.setenv("TTS_ENGINE", "nonsense")
    assert tts.configured() == "piper"


def test_auto_without_anything_is_say(clean):
    assert tts.chain() == ["say"]
    assert tts.Speaker(enabled=False).engine == "say"


def test_auto_prefers_elevenlabs_then_kokoro_then_piper(clean, monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi")
    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    piper_with(monkeypatch, clean, ["de"])
    assert tts.chain() == ["elevenlabs", "kokoro", "piper", "say"]
    monkeypatch.setattr(tts, "ELEVEN_KEY", "")
    assert tts.chain() == ["kokoro", "piper", "say"]


def test_auto_never_picks_openrouter_on_its_own(clean, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    assert tts.chain() == ["say"]  # hosted voice only when chosen: replies would leave the Mac
    assert tts.chain("openrouter") == ["openrouter", "say"]


def test_explicit_engine_missing_falls_back_to_say(clean, capsys):
    assert tts.chain("kokoro") == ["say"]
    assert tts.chain("openrouter") == ["say"]  # no key
    assert tts.chain("elevenlabs") == ["say"]
    assert "not installed" in capsys.readouterr().out


# ------------------------------------------------------------------ local mode


def test_local_mode_blocks_hosted_engines(clean, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi")
    assert tts.chain() == ["say"]
    assert tts.chain("openrouter") == ["say"]
    assert tts.chain("elevenlabs") == ["say"]
    assert tts.available("openrouter") == (False, "off in local mode (replies stay on this Mac)")
    sp = tts.Speaker(enabled=False, engine="openrouter")
    assert sp.engines == ["say"]


def test_local_mode_keeps_kokoro_and_piper(clean, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi")
    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    piper_with(monkeypatch, clean, ["de"])
    assert tts.chain() == ["kokoro", "piper", "say"]


def test_local_mode_http_is_refused_even_if_called_directly(clean, monkeypatch):
    sent = []
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    sp = tts.Speaker(enabled=False)
    sp.http = httpx.Client(transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, content=b"mp3")))
    assert sp._synthesize("Hallo", "openrouter", "de") is None
    assert sp._synthesize("Hallo", "elevenlabs", "de") is None
    assert sent == []


def test_local_apply_env_keeps_auto_for_local_voices(monkeypatch):
    from spacedive import local

    for value, expect in (("", "auto"), ("elevenlabs", "say"), ("openrouter", "say"), ("kokoro", "kokoro"), ("piper", "piper")):
        monkeypatch.setenv("TTS_ENGINE", value)
        local.apply_env()
        assert os.environ["TTS_ENGINE"] == expect, value


# ------------------------------------------------------------------ language


def test_language_of():
    assert tts.language_of("Ich öffne Google Chrome.") == "de"
    assert tts.language_of("Opening Safari.") == "en"
    assert tts.language_of("Done.") == "en"
    assert tts.language_of("anything", "de-CH") == "de"
    assert tts.language_of("anything", "fr_FR") == "fr"
    assert tts.language_of("anything", "Italian") == "it"


def test_neutral_text_follows_a_third_session_language(monkeypatch):
    from spacedive import lang

    monkeypatch.setattr(lang, "current", lambda: "fr")
    assert tts.language_of("Google Chrome.") == "fr"
    monkeypatch.setattr(lang, "current", lambda: "de")
    assert tts.language_of("Google Chrome.") == "en"  # fixed English replies in main.py stay English


def test_routing_per_language(clean, monkeypatch):
    piper_with(monkeypatch, clean, ["de"])
    engines = ["kokoro", "piper", "say"]
    assert tts.pick("en", engines) == "kokoro"
    assert tts.pick("fr", engines) == "kokoro"
    assert tts.pick("it", engines) == "kokoro"
    assert tts.pick("de", engines) == "piper"  # Kokoro has no German
    assert tts.pick("de", ["kokoro", "say"]) == "say"
    assert tts.pick("ja", ["piper", "say"]) == "say"
    assert tts.pick("de", ["openrouter", "say"]) == "openrouter"


def test_openrouter_voice_per_language(clean):
    sp = tts.Speaker(enabled=False)
    assert sp.voice_for("openrouter", "de") == "de-DE-Klaus:MAI-Voice-2.1-Flash"
    assert sp.voice_for("openrouter", "fr") == "fr-FR-Marc:MAI-Voice-2.1-Flash"
    assert sp.voice_for("openrouter", "it") == "it-IT-Luca:MAI-Voice-2.1-Flash"
    assert sp.voice_for("kokoro", "fr") == "ff_siwis"
    assert tts.kokoro_voice("it") == ("it", "if_sara")
    assert tts.kokoro_voice("en")[0] in ("en-us", "en-gb")


FAKE_SAY = (("Daniel", "en_GB"), ("Samantha", "en_US"), ("Bells", "en_US"), ("Anna", "de_DE"),
            ("Eddy (German (Germany))", "de_DE"), ("Jacques", "fr_FR"), ("Thomas", "fr_FR"), ("Amélie", "fr_CA"), ("Alice", "it_IT"))


def test_say_voice_choice(monkeypatch):
    for v in ("TTS_VOICE", "TTS_VOICE_DE", "TTS_VOICE_EN", "TTS_VOICE_FR"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(tts, "say_voices", lambda: FAKE_SAY)
    assert tts.say_voice_for_lang("de") == "Anna"
    assert tts.say_voice_for_lang("fr") == "Thomas"
    assert tts.say_voice_for_lang("it") == "Alice"
    assert tts.say_voice_for_lang("en") == "Daniel"
    assert tts.say_voice_for_lang("ja") is None
    monkeypatch.setattr(tts, "say_voices", lambda: FAKE_SAY + (("Anna (Premium)", "de_DE"), ("Petra (Enhanced)", "de_CH")))
    assert tts.say_voice_for_lang("de") == "Anna (Premium)"
    monkeypatch.setenv("TTS_VOICE_DE", "Yannick")
    assert tts.say_voice_for_lang("de") == "Yannick"


def test_say_line_parser_handles_long_names():
    lines = ["Anna                de_DE    # Hallo! Ich heiße Anna.",
             "Eddy (German (Germany)) de_DE    # Hallo! Ich heiße Eddy.",
             "Flo (English (UK))  en_GB    # Hello! My name is Flo."]
    got = [(m.group("name"), m.group("loc")) for m in map(tts._SAY_LINE.match, lines)]
    assert got == [("Anna", "de_DE"), ("Eddy (German (Germany))", "de_DE"), ("Flo (English (UK))", "en_GB")]


# ------------------------------------------------------------------ render, cache, playback


@pytest.fixture
def fake_local_engines(clean, monkeypatch):
    calls = []

    def fake_kokoro(text, path, speed=1.0, lang="en"):
        calls.append(("kokoro", lang, text))
        path.write_bytes(b"RIFF-kokoro")
        return path

    def fake_piper(text, path, lang):
        calls.append(("piper", lang, text))
        path.write_bytes(b"RIFF-piper")
        return path

    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    monkeypatch.setattr(tts, "kokoro_synthesize", fake_kokoro)
    monkeypatch.setattr(tts, "piper_synthesize", fake_piper)
    piper_with(monkeypatch, clean, ["de"])
    return calls


def test_render_routes_and_caches(fake_local_engines):
    sp = tts.Speaker(enabled=False)
    assert sp.engines == ["kokoro", "piper", "say"]
    e1, p1 = sp.render("Opening Safari.", "en")
    e2, p2 = sp.render("Ich öffne Safari.", "de")
    e3, p3 = sp.render("Ouvre Safari.", "ja")
    assert (e1, e2, e3) == ("kokoro", "piper", "say") and p3 is None
    assert p1.read_bytes() == b"RIFF-kokoro" and p2.read_bytes() == b"RIFF-piper"
    sp.render("Opening Safari.", "en")  # second time: from disk, no synthesis
    assert [c[0] for c in fake_local_engines] == ["kokoro", "piper"]
    assert sp._key("Done.", "kokoro", "en") != sp._key("Done.", "kokoro", "fr")  # language is part of the key
    assert sp._key("Done.", "kokoro", "en") != sp._key("Done.", "piper", "en")


def test_failed_engine_falls_through(clean, monkeypatch):
    monkeypatch.setattr(tts, "kokoro_available", lambda: True)
    monkeypatch.setattr(tts, "kokoro_synthesize", lambda *a, **k: None)
    sp = tts.Speaker(enabled=False)
    assert sp.render("Opening Safari.", "en") == ("say", None)


class FakeProc:
    """Stand-in for afplay / say. Popen is patched on the shared subprocess module, so keep only those two."""

    def __init__(self, args, **kw):
        self.args = args
        self.alive = True
        if args and args[0] in ("afplay", "say"):
            FakeProc.started.append(self)

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False

    def wait(self):
        self.alive = False


def test_say_plays_file_or_speaks_live_and_barge_in_stops_it(fake_local_engines, monkeypatch):
    from spacedive import lang

    FakeProc.started = []
    monkeypatch.setattr(lang, "current", lambda: "en")
    monkeypatch.setattr(tts.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(tts, "say_voice_for_lang", lambda lang: {"de": "Anna", "en": "Daniel", "ja": "Kyoko"}.get(lang))
    sp = tts.Speaker(enabled=True)
    sp.say("Opening Safari.")
    assert FakeProc.started[-1].args[0] == "afplay" and sp.last_engine == "kokoro"
    assert sp.speaking()
    monkeypatch.setenv("SPACEDIVE_TALK", "all")  # Kyoko is a basic voice: speak it anyway for this check
    sp.say("こんにちは", lang="ja")  # no engine speaks Japanese well → say, with the Japanese voice
    assert FakeProc.started[0].alive is False  # the previous reply was cut off
    assert FakeProc.started[-1].args[:3] == ["say", "-v", "Kyoko"]
    sp.interrupt()
    assert not sp.speaking()


def test_module_speak_uses_language(fake_local_engines, monkeypatch):
    FakeProc.started = []
    monkeypatch.setattr(tts.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(tts, "_default", None)
    tts.speak("Hallo zusammen", lang="de")
    assert fake_local_engines[-1][:2] == ("piper", "de")


def test_disabled_speaker_is_silent(clean, monkeypatch):
    FakeProc.started = []
    monkeypatch.setattr(tts.subprocess, "Popen", FakeProc)
    assert tts.Speaker(enabled=False).say("Hello") == 0.0
    assert FakeProc.started == []


# ------------------------------------------------------------------ hosted engines (fake HTTP)


def mock_http(sp, status=200, content=b"ID3-audio"):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(status, content=content)

    sp.http = httpx.Client(transport=httpx.MockTransport(handler))
    return seen


def test_openrouter_request_shape(clean, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    sp = tts.Speaker(enabled=False, engine="openrouter")
    seen = mock_http(sp)
    engine, path = sp.render("Ich öffne Safari.", "de")
    assert engine == "openrouter" and path.read_bytes() == b"ID3-audio" and path.suffix == ".mp3"
    req = seen[0]
    body = json.loads(req.content)
    assert str(req.url) == "https://openrouter.ai/api/v1/audio/speech"
    assert req.headers["authorization"] == "Bearer sk-or-test"
    assert body == {"model": "microsoft/mai-voice-2.1-flash", "input": "Ich öffne Safari.",
                    "voice": "de-DE-Klaus:MAI-Voice-2.1-Flash", "response_format": "mp3"}
    sp.render("Ich öffne Safari.", "de")
    assert len(seen) == 1  # cached


def test_openrouter_error_falls_back_to_say(clean, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    sp = tts.Speaker(enabled=False, engine="openrouter")
    mock_http(sp, status=402, content=b'{"error":"no credits"}')
    assert sp.render("Hallo", "de") == ("say", None)
    assert "openrouter failed" in capsys.readouterr().out
    assert not list((clean / "cache").glob("*.mp3"))  # no broken file left in the cache


def test_elevenlabs_sends_language_hint(clean, monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    sp = tts.Speaker(enabled=False, engine="elevenlabs")
    seen = mock_http(sp)
    assert sp.render("Ciao", "it")[0] == "elevenlabs"
    body = json.loads(seen[0].content)
    assert body["language_code"] == "it" and body["model_id"] == "eleven_flash_v2_5"
    assert seen[0].headers["xi-api-key"] == "xi-key"


# ------------------------------------------------------------------ install / download


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_download_checks_size_and_checksum(tmp_path, capsys):
    data = b"model-bytes" * 1000
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=data)))
    dest = tmp_path / "m.onnx"
    manage.download("https://x/m.onnx", dest, len(data), sha(data), client)
    assert dest.read_bytes() == data
    manage.download("https://x/m.onnx", dest, len(data), sha(data), client)
    assert "already there" in capsys.readouterr().out
    bad = tmp_path / "bad.onnx"
    with pytest.raises(manage.ChecksumError):
        manage.download("https://x/m.onnx", bad, len(data), "0" * 64, client)
    assert not bad.exists() and not list(tmp_path.glob("*.part"))
    with pytest.raises(manage.ChecksumError):
        manage.download("https://x/m.onnx", bad, len(data) + 1, None, client)


def test_install_kokoro_fetches_both_files(tmp_path, monkeypatch):
    blobs = {name: f"fake-{name}".encode() for name in manage.KOKORO_FILES}
    monkeypatch.setattr(manage, "KOKORO_FILES", {n: (len(b), sha(b)) for n, b in blobs.items()})
    urls = []

    def handler(req):
        urls.append(str(req.url))
        return httpx.Response(200, content=blobs[str(req.url).rsplit("/", 1)[1]])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert manage.install_kokoro(client=client, folder=tmp_path / "kokoro") == 0
    assert sorted(p.name for p in (tmp_path / "kokoro").iterdir()) == sorted(blobs)
    assert all(u.startswith(manage.KOKORO_BASE) for u in urls)


def test_kokoro_pins_are_complete():
    assert set(manage.KOKORO_FILES) == {tts.KOKORO_MODEL, tts.KOKORO_VOICES_FILE}
    for size, digest in manage.KOKORO_FILES.values():
        assert size > 1_000_000 and len(digest) == 64
    assert set(manage.PIPER_FILES) == set(tts.PIPER_BY_LANG.values())


def test_install_piper_uses_its_own_tool_folder(clean, monkeypatch):
    blob = b"voice"
    monkeypatch.setattr(manage, "PIPER_FILES", {k: (p, len(blob), sha(blob)) for k, (p, _s, _h) in manage.PIPER_FILES.items()})
    monkeypatch.setattr(manage, "_uv", lambda: "/fake/uv")
    ran = []

    def fake_run(cmd, env=None, **kw):
        ran.append((cmd, env))
        return type("R", (), {"returncode": 0, "stderr": ""})()

    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=b"{}" if str(r.url).endswith(".json") else blob)))
    assert manage.install_piper(["de", "fr"], client=client, run=fake_run) == 0
    cmd, env = ran[0]
    assert cmd == ["/fake/uv", "tool", "install", "--force", manage.PIPER_VERSION]
    assert env["UV_TOOL_BIN_DIR"] == str(clean / "tools" / "bin")
    assert (clean / "piper" / "de_DE-thorsten-medium.onnx").exists()
    assert (clean / "piper" / "fr_FR-siwis-medium.onnx.json").exists()
    assert manage.install_piper(["xx"], client=client, run=fake_run) == 1


def test_use_writes_the_setting(clean, monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=keep-me\nTTS_ENGINE=elevenlabs\n")
    monkeypatch.setattr(manage, "env_file", lambda: env)
    assert manage.use("say") == 0
    assert env.read_text() == "OPENROUTER_API_KEY=keep-me\nSPACEDIVE_TTS=say\n"
    assert manage.use("kokoro") == 0  # not installed yet: still saved, with a note
    assert env.read_text().count("SPACEDIVE_TTS") == 1
    assert manage.use("bogus") == 1


def test_voice_list_json(clean, capsys, monkeypatch):
    piper_with(monkeypatch, clean, ["de"])
    assert manage.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["chain"] == ["piper", "say"]
    assert out["per_language"]["de"] == "piper" and out["per_language"]["en"] == "say"
    assert {r["engine"] for r in out["engines"]} == set(tts.ENGINES)


def test_voice_test_writes_a_file(fake_local_engines, tmp_path, capsys):
    out = tmp_path / "reply.wav"
    assert manage.main(["test", "Hallo, ich bin bereit.", "--lang", "de", "--out", str(out)]) == 0
    assert out.read_bytes() == b"RIFF-piper"
    assert "piper (de_DE-thorsten-medium), German" in capsys.readouterr().out


def test_main_dispatches_voice(clean, monkeypatch, capsys):
    from spacedive import main as jmain

    monkeypatch.setattr(sys, "argv", ["spacedive", "voice", "--json"])
    assert jmain.main() == 0
    assert json.loads(capsys.readouterr().out)["configured"] == "auto"


# ------------------------------------------------------------------ LIVE (real models)


_REAL_OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "")  # read at collection: other tests swap in fakes


@pytest.mark.skipif(not os.environ.get("OPENROUTER_API_KEY") or os.environ.get("SPACEDIVE_LOCAL") == "1",
                    reason="LIVE: needs OPENROUTER_API_KEY (costs about $0.0005)")
def test_live_openrouter_german(monkeypatch, tmp_path):
    key = _REAL_OPENROUTER_KEY
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", key)
    sp = tts.Speaker(enabled=False, engine="openrouter")
    engine, path = sp.render("Ich öffne Google Chrome. Fertig.", "de")
    assert engine == "openrouter", "OpenRouter speech failed (see output)"
    data = path.read_bytes()
    assert len(data) > 5000 and (data[:3] == b"ID3" or data[0] == 0xFF)


def _kokoro_dir() -> Path | None:
    for d in (os.environ.get("KOKORO_TEST_DIR"), str(tts.KOKORO_DIR)):
        if d and (Path(d) / tts.KOKORO_MODEL).exists() and (Path(d) / tts.KOKORO_VOICES_FILE).exists():
            return Path(d)
    return None


@pytest.mark.skipif(_kokoro_dir() is None, reason="LIVE: Kokoro model files not installed (spacedive voice install kokoro)")
def test_live_kokoro_english_and_french(monkeypatch, tmp_path):
    import soundfile as sf

    monkeypatch.setattr(tts, "KOKORO_DIR", _kokoro_dir())
    for lang, text in (("en", "Opening Google Chrome."), ("fr", "J'ouvre Google Chrome.")):
        out = tts.kokoro_synthesize(text, tmp_path / f"{lang}.wav", lang=lang)
        assert out is not None
        audio, rate = sf.read(str(out))
        assert rate == 24000 and 0.8 < len(audio) / rate < 4.0


def test_install_refused_in_local_mode(clean, monkeypatch, capsys):
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    assert manage.main(["install", "kokoro"]) == 1
    assert "Local mode blocks downloads" in capsys.readouterr().out


def test_install_network_error_is_plain(clean, monkeypatch, capsys):
    def boom(*a, **k):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(manage, "install_kokoro", boom)
    assert manage.main(["install", "kokoro"]) == 1
    assert "Download failed: offline" in capsys.readouterr().out


def test_reply_that_falls_to_a_basic_say_voice_stays_silent(clean, monkeypatch):
    """Piper speaks German; an English reply falls through to `say` and a basic voice there stays quiet (talk.py)."""
    piper_with(monkeypatch, clean, ["de"])
    monkeypatch.setattr(tts, "piper_synthesize", lambda text, path, lang: (path.write_bytes(b"RIFF"), path)[1])
    monkeypatch.setattr(tts, "say_voice_for_lang", lambda lang: {"de": "Anna", "en": "Daniel"}.get(lang))
    FakeProc.started = []
    monkeypatch.setattr(tts.subprocess, "Popen", FakeProc)
    sp = tts.Speaker(enabled=True)
    assert sp.engine == "piper"
    assert sp.say("I opened the file.", kind="answer") == 0.0 and FakeProc.started == []
    assert sp.say("Ich habe die Datei geöffnet.", kind="answer") > 0
    assert FakeProc.started[-1].args[0] == "afplay" and sp.last_engine == "piper"
    assert sp.say("Ich habe die Datei geöffnet.", kind="chatter") == 0.0  # chatter is never spoken by default


@pytest.mark.parametrize("text,lang", [
    ("J'ai ouvert le fichier et je l'ai enregistré.", "fr"),
    ("Le fichier est ouvert, c'est prêt.", "fr"),
    ("Ho aperto il file e l'ho salvato.", "it"),
    ("Il file è pronto.", "it"),
    ("El archivo está abierto y guardado.", "es"),
    ("Opening La Repubblica.", "en"),
    ("Searching google for la casa de papel.", "en"),
    ("Done.", "en"),
    ("Ich habe die Datei geöffnet.", "de"),
])
def test_french_italian_spanish_replies_are_recognised(monkeypatch, text, lang):
    """Replies with no lang= given still reach Kokoro/Piper's French, Italian or Spanish voice."""
    from spacedive import lang as jlang

    monkeypatch.setattr(jlang, "current", lambda: "en")
    assert tts.language_of(text) == lang


def test_gradium_joins_auto_after_elevenlabs_when_its_key_is_set(monkeypatch):
    from spacedive.voice import tts

    monkeypatch.setattr(tts, "GRADIUM_KEY", "gd_test")
    monkeypatch.setattr(tts, "ELEVEN_KEY", "")
    monkeypatch.setattr(tts, "_local", lambda: False)
    monkeypatch.setattr(tts, "kokoro_available", lambda: False)
    monkeypatch.setattr(tts, "piper_available", lambda: False)
    monkeypatch.setattr(tts, "configured", lambda: "auto")
    assert tts.chain() == ["gradium", "say"]
    assert tts.supports("gradium", "de") and not tts.supports("gradium", "zh")
    monkeypatch.setattr(tts, "_local", lambda: True)
    assert tts.chain() == ["say"]  # local mode: never a hosted voice
